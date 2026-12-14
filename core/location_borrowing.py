"""按现有组织、仓库、入库项目保存跨项目货位范围。"""
import json
import threading

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.location_catalog import project_scope, read_catalog
from core.settings_scope import scoped_path
from core.warehouse_layout import WarehouseLayout, slot_bounds


class LocationRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rack_start: int = Field(strict=True)
    rack_end: int = Field(strict=True)
    column_start: int = Field(strict=True)
    column_end: int = Field(strict=True)
    level_start: int = Field(strict=True)
    level_end: int = Field(strict=True)

    @model_validator(mode="after")
    def check_ranges(self):
        if any(getattr(self, k + "_start") > getattr(self, k + "_end") for k in ("rack", "column", "level")):
            raise ValueError("范围起点不能大于终点")
        for field, (low, high) in slot_bounds(WarehouseLayout().slots).items():  # 上下限取自布局
            if not low <= getattr(self, field + "_start") <= getattr(self, field + "_end") <= high:
                raise ValueError(f"{dict(rack='排号', column='列', level='层')[field]}须在{low}—{high}之间")
        if not any(self.contains(info) for info in WarehouseLayout().slots.values()):
            raise ValueError("范围内没有可用货位（通道不属于货位）")
        return self

    def contains(self, info):
        return (self.rack_start <= int(info["rack"][1:]) <= self.rack_end
                and self.column_start <= info["column"] <= self.column_end
                and self.level_start <= info["level"] <= self.level_end)


class BorrowingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(default=False, strict=True)
    ranges: list[LocationRange] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_enabled(self):
        if self.enabled and not self.ranges:
            raise ValueError("允许跨项目使用时，请至少指定一段其他项目货位范围")
        return self


_lock = threading.Lock()


def read_settings():
    path = scoped_path("config/location_borrowing.json")
    with _lock:
        return BorrowingSettings.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else BorrowingSettings()


def other_locations(scope):
    rows = [r for r in read_catalog()["rows"] if r["warehouse_code"] == scope["warehouse_code"]]
    project = next((r["project_name"] for r in rows if project_scope(r["project_name"]) == scope["project_code"]), None)
    if project is None:
        raise ValueError("请先选择已维护货位的具体项目")
    slots = WarehouseLayout().slots
    return project, [{**r, **slots[r["slot_id"]]} for r in rows
                     if r["project_name"] != project and r["slot_id"] in slots]


def save_settings(values, scope):
    values = BorrowingSettings.model_validate(values.model_dump())
    _, locations = other_locations(scope)
    if values.enabled and any(not any(r.contains(info) for info in locations) for r in values.ranges):
        raise ValueError("每段范围必须包含当前仓库内其他项目的正常货位")
    path = scoped_path("config/location_borrowing.json")
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(values.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    return values
