"""算法配置持久化；立体库入库支持启发式及COPT。"""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.paths import runtime_path
from core.settings_scope import scoped_path


class SolverSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    backend: Literal["copt", "ortools", "heuristic"] = "heuristic"
    time_limit_s: float = Field(default=60, gt=0)
    threads: int = Field(default=8, gt=0, strict=True)
    mip_gap: float = Field(default=0.005, ge=0, le=1)
    layer_weight: float = Field(default=1, ge=1, le=10)


class PickingSettings(SolverSettings):
    heuristic_algorithm: Literal["VNS", "ALNS"] = "VNS"


class SettingsDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(default=0, ge=0)
    updated_at: str | None = None
    slotting: SolverSettings = Field(default_factory=lambda: SolverSettings(time_limit_s=10, threads=1))
    picking_path: PickingSettings = Field(default_factory=PickingSettings)
    relocation: SolverSettings = Field(default_factory=SolverSettings)


_lock = threading.Lock()


def _read(path: Path) -> SettingsDocument:
    if not path.exists():
        return SettingsDocument()
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or {"version", "updated_at", "slotting", "picking_path"} - raw.keys():
        raise ValueError("配置文件缺少必要字段")
    return SettingsDocument.model_validate(raw)


def read_settings(path: Path | None = None) -> dict:
    path = path or scoped_path("config/algorithm_config.json", runtime_path("config/algorithm_config.json"))
    with _lock:
        return {**_read(path).model_dump(), "persisted": path.exists(), "planning_connected": True}


def save_settings(module: str, values: SolverSettings, path: Path | None = None) -> dict:
    if module not in {"slotting", "picking_path", "relocation"}:
        raise ValueError("未知算法模块")
    path = path or scoped_path("config/algorithm_config.json", runtime_path("config/algorithm_config.json"))
    with _lock:
        document = _read(path)
        model = PickingSettings if module == "picking_path" else SolverSettings
        setattr(document, module, model.model_validate(values.model_dump()))
        document.version += 1
        document.updated_at = datetime.now(timezone.utc).isoformat()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        try:
            temporary.write_text(json.dumps(document.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return {**document.model_dump(), "persisted": True, "planning_connected": True}
