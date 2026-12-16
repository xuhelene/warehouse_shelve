"""按仓库保存货架专属范围；同类范围取并集，两类规则取交集。"""
import json
import os
import threading

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.paths import runtime_path
from core.settings_scope import scoped_path
from core.warehouse_layout import slot_bounds


class ShelfRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    warehouse_code: str = Field(min_length=1)
    kind: str = Field(pattern="^(sku|owner)$")
    code: str = Field(min_length=1)
    rack_start: int = Field(strict=True)
    rack_end: int = Field(strict=True)
    column_start: int = Field(strict=True)
    column_end: int = Field(strict=True)
    level_start: int = Field(strict=True)
    level_end: int = Field(strict=True)

    @model_validator(mode="after")
    def check_ranges(self):
        for field in ("rack", "column", "level"):
            if getattr(self, field + "_start") > getattr(self, field + "_end"):
                raise ValueError("范围起点不能大于终点")
        for field, (low, high) in slot_bounds(_slots()).items():  # 上下限取自布局
            if not low <= getattr(self, field + "_start") <= getattr(self, field + "_end") <= high:
                raise ValueError(f"{dict(rack='排号', column='列', level='层')[field]}须在{low}—{high}之间")
        if not any(self.contains(info) for info in _slots().values()):
            raise ValueError("范围内没有可用货位（通道不属于货位）")
        return self

    def contains(self, info):
        return (self.rack_start <= int(info["rack"][1:]) <= self.rack_end
                and self.column_start <= info["column"] <= self.column_end
                and self.level_start <= info["level"] <= self.level_end)


def _slots():
    from core.warehouse_layout import WarehouseLayout
    return WarehouseLayout().slots


class BusinessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: list[ShelfRule] = Field(default_factory=list)
    prefer_existing_tail: bool = Field(default=False, strict=True)


_lock = threading.Lock()


def read_settings(path=None):
    path = path or scoped_path("config/business_config.json", runtime_path("config/business_config.json"))
    with _lock:
        return BusinessSettings.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else BusinessSettings()


def save_settings(values, path=None):
    path = path or scoped_path("config/business_config.json", runtime_path("config/business_config.json"))
    values = BusinessSettings.model_validate(values.model_dump())
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(values.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    return values


def apply_rules(layout, orders, settings):
    """预计算候选集合，三种求解器共享同一硬约束。"""
    allowed = {}
    for row in orders:
        key = (row["warehouse_code"], row["owner_code"], row["sku_id"])
        if key in allowed:
            continue
        candidates = set(layout.slots)
        for kind, code in (("sku", row["sku_id"]), ("owner", row["owner_code"])):
            own, reserved, specified = set(), set(), False
            for rule in settings.rules:
                if rule.warehouse_code != row["warehouse_code"] or rule.kind != kind:
                    continue
                slots = {s for s, info in layout.slots.items() if rule.contains(info)}
                if rule.code == code:
                    own.update(slots)
                    specified = True
                else:
                    reserved.update(slots)
            candidates &= (own if specified else set(layout.slots)) - reserved
        allowed[key] = candidates
    layout.business_allowed = allowed
    layout.prefer_existing_tail = settings.prefer_existing_tail


def slot_allowed(layout, row, slot):
    if slot not in layout.slots or layout.slots[slot].get("location_type", "normal") != "normal":  # 临时、封锁货位不可入库
        return False
    if hasattr(layout, "inbound_allowed") and slot not in layout.inbound_allowed:
        return False
    project = layout.slots[slot].get("project_name")
    if project and project != row.get("project_name") and slot not in getattr(layout, "borrowed_slots", set()):
        return False
    allowed = getattr(layout, "business_allowed", None)
    return allowed is None or slot in allowed[(row["warehouse_code"], row["owner_code"], row["sku_id"])]
