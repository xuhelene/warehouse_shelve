"""周转等级手动更新入口。"""
from zipfile import BadZipFile
from fastapi import APIRouter, File, HTTPException, UploadFile, Depends
from apps.uploads import read_upload
from starlette.concurrency import run_in_threadpool
from core.sku_turnover import read_latest, update, TurnoverSettings, read_settings, save_settings
from apps.settings_scope import get_scope
from core.settings_scope import use_scope

router = APIRouter(prefix="/api/sku-turnover", tags=["sku-turnover"])


# 与其他设置接口一致：配置或结果文件损坏时给出中文提示，不覆盖现有文件（ValidationError、JSON错误均属ValueError）。
@router.get("/settings")
def settings(scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            return read_settings()
    except (OSError, ValueError) as error:
        raise HTTPException(500, "读取周转设置失败，请检查配置文件，未回退覆盖现有配置。") from error


@router.put("/settings")
@router.post("/settings")
def configure(values: TurnoverSettings, scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            return save_settings(values)
    except (OSError, ValueError) as error:
        raise HTTPException(500, "保存周转设置失败，未替换现有配置。") from error


@router.get("")
def latest(scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            return read_latest(read_settings().source)
    except (OSError, ValueError) as error:
        raise HTTPException(500, "读取周转结果失败，请检查周转设置及结果文件。") from error


async def _update(scope, *args, **kwargs):
    try:
        with use_scope(scope):
            return await run_in_threadpool(update, *args, **kwargs)
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/sample")
async def sample(scope: dict = Depends(get_scope)):
    return await _update(scope)


@router.post("/update")
async def uploaded(file: UploadFile = File(...), scope: dict = Depends(get_scope)):
    return await _update(scope, await read_upload(file), file.filename or "")


@router.post("/recent")
async def recent(scope: dict = Depends(get_scope)):
    return await _update(scope, recent=True)
