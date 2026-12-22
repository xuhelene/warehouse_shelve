"""设置 HTTP 接口，不修改现有规划任务参数。"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import ValidationError

from core.algorithm_settings import SolverSettings, PickingSettings, read_settings, save_settings
from apps.settings_scope import get_scope
from core.settings_scope import use_scope

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
def get_settings(scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            return {**read_settings(), "scope": scope}
    except (OSError, ValueError, ValidationError) as error:
        raise HTTPException(500, "读取配置失败，请检查配置文件，未回退覆盖现有配置。") from error


@router.put("/{module}")
@router.post("/{module}")
def update_settings(module: str, values: PickingSettings | SolverSettings, scope: dict = Depends(get_scope)):
    if module not in {"slotting", "picking_path", "relocation"}:
        raise HTTPException(404, "未知算法模块")
    if module != "picking_path":
        values = SolverSettings.model_validate(values.model_dump(exclude={"heuristic_algorithm"}))
    try:
        with use_scope(scope):
            return {**save_settings(module, values), "scope": scope}
    except (OSError, ValueError, ValidationError) as error:
        raise HTTPException(500, "保存配置失败，未替换现有配置。") from error
