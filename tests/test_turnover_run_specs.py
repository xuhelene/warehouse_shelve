"""R-10：规划时周转按本次规格换算箱数，与规划口径一致。"""
from types import SimpleNamespace

import pytest

from core import sku_turnover
from modules.slotting import planning_service

CSV = ("操作类型,操作时间,仓库编码,货主编码,货品编码,订单单位数量,订单单位\n"
       "出库,2026-09-01,WH,O,ZZ-R10,24,瓶\n").encode()


@pytest.fixture(autouse=True)
def no_owner_lookup(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name="O", aliases=[]))


def spec(ratio):
    return dict(编码="ZZ-R10", 主单位="瓶", 转换前单位1="瓶", 转换比=ratio, 转换后单位1="箱", 托含量="40")


def test_calculate_uses_supplied_specs():
    with pytest.raises(ValueError):  # 默认 sku.xlsx 中没有该SKU
        sku_turnover.calculate(CSV, "orders.csv", None)
    assert sku_turnover.calculate(CSV, "orders.csv", None, specs=[spec("6")])["rows"][0]["movement_boxes"] == "4"
    assert sku_turnover.calculate(CSV, "orders.csv", None, specs=[spec("12")])["rows"][0]["movement_boxes"] == "2"


def test_inbound_planning_passes_run_specs(monkeypatch):
    received = []
    monkeypatch.setattr(sku_turnover, "read_settings", lambda: sku_turnover.TurnoverSettings(enabled=True))
    monkeypatch.setattr(sku_turnover, "calculate_selected",
                        lambda settings, specs=None: received.append(specs) or dict(rows=[], start_date="", end_date="", sku_count=0))
    monkeypatch.setattr("core.business_settings.read_settings", lambda: SimpleNamespace(rules=[], model_dump=dict))
    monkeypatch.setattr("core.business_settings.apply_rules", lambda *args: None)
    monkeypatch.setattr(planning_service, "solve", lambda *args: dict(unassigned=[], warnings=[]))
    specs = [spec("6")]
    planning_service.plan([], [], {}, None, dict(specs=specs), dict(backend="heuristic", time_limit_s=1))
    assert received == [specs]
