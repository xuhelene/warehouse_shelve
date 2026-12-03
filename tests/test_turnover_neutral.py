from time import monotonic

import pytest

from apps.warehouse_data import prepare
from core import business_settings, sku_turnover
from core.warehouse_layout import WarehouseLayout
from modules.slotting.planning_service import plan
from solvers import warehouse_inbound_copt, warehouse_inbound_heuristic, warehouse_inbound_ortools
from tests.test_inbound_copt import engine
from tools.generate_inbound_test_data import scenarios, row


@pytest.mark.parametrize("method", ["heuristic", "scip", "min_cost_flow", "sequential", "combined"])
@pytest.mark.parametrize("quantity,weight,slots,expected", [
    (40, 1, ["C15-1-1", "C15-1-2", "C15-1-5"], "C15-1-2"),
    (40, 1, ["C15-45-2", "C15-1-5"], "C15-1-5"),
    (40, 20, ["C15-45-2", "C15-1-5"], "C15-45-2"),
    (1, 1, ["C15-45-1", "C15-1-2"], "C15-45-1"),
])
def test_no_turnover_grade_uses_distance_and_preserves_tail_rules(engine, method, quantity, weight, slots, expected):
    layout = WarehouseLayout(weight)
    stock, orders, caps = prepare([], [row(qty=quantity)], scenarios()[0]["specs"], layout, "slotting")
    layout.slots = {s: layout.slots[s] for s in slots}
    grades = {("WH", "O", "A"): "无"}
    config = dict(time_limit_s=10, threads=1, mip_gap=0, copt_objectives=method)
    if method == "heuristic":
        result = warehouse_inbound_heuristic.solve(stock, orders, caps, layout, grades, monotonic() + 10)
    elif method in {"scip", "min_cost_flow"}:
        result = warehouse_inbound_ortools.solve(stock, orders, caps, layout, grades, config,
                                                use_matching=method == "min_cost_flow")
        assert result["solver_method"] == method
    else:
        result = warehouse_inbound_copt.solve(stock, orders, caps, layout, grades, config)
        assert result["objective_strategy"]["actual"] == method
    assert len(result["assignments"]) == 1
    assert result["assignments"][0]["slot_id"] == expected
    assert result["assignments"][0]["grade"] == "无"


def test_disabled_planning_does_not_load_or_calculate_old_grades(monkeypatch):
    monkeypatch.setattr(sku_turnover, "read_settings", lambda: sku_turnover.TurnoverSettings())
    def forbidden(*args, **kwargs):
        raise AssertionError("关闭周转等级后不应读取历史或计算等级")
    monkeypatch.setattr(sku_turnover, "read_latest", forbidden)
    monkeypatch.setattr(sku_turnover, "calculate", forbidden)
    monkeypatch.setattr(business_settings, "read_settings", lambda: business_settings.BusinessSettings())
    layout = WarehouseLayout()
    stock, orders, caps = prepare([], [row(qty=40)], scenarios()[0]["specs"], layout, "slotting")
    layout.slots = {s: layout.slots[s] for s in ("C15-1-2", "C15-1-5")}
    result = plan(stock, orders, caps, layout, {}, dict(backend="heuristic", time_limit_s=10))
    assert result["assignments"][0]["slot_id"] == "C15-1-2"
    assert result["assignments"][0]["grade"] == "无"
    assert result["turnover"] == []
    assert result["turnover_settings"]["enabled"] is False


@pytest.mark.parametrize("source,grade,expected", [("recent", "高", "C15-1-2"), ("history", "低", "C15-1-5")])
def test_enabled_planning_passes_source_to_calculation(monkeypatch, source, grade, expected):
    monkeypatch.setattr(sku_turnover, "read_settings", lambda: sku_turnover.TurnoverSettings(enabled=True, source=source))
    def calculate_selected(settings, specs=None):
        assert settings.source == source
        return dict(start_date="2020-01-02", end_date="2020-01-31", sku_count=1,
                    rows=[dict(warehouse_code="WH", owner_code="O", sku_id="A", grade=grade)])
    monkeypatch.setattr(sku_turnover, "calculate_selected", calculate_selected)
    monkeypatch.setattr(business_settings, "read_settings", lambda: business_settings.BusinessSettings())
    layout = WarehouseLayout()
    stock, orders, caps = prepare([], [row(qty=40)], scenarios()[0]["specs"], layout, "slotting")
    layout.slots = {s: layout.slots[s] for s in ("C15-1-2", "C15-1-5")}
    result = plan(stock, orders, caps, layout, {}, dict(backend="heuristic", time_limit_s=10))
    assert result["assignments"][0]["slot_id"] == expected
    assert result["turnover_settings"]["source"] == source
    assert result["turnover_window"]["end_date"] == "2020-01-31"
