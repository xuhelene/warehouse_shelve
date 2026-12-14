import pytest

from apps.warehouse_data import prepare
from core.warehouse_layout import WarehouseLayout
from solvers import warehouse_inbound_copt, warehouse_inbound_ortools
from tests.test_inbound_copt import engine
from tools.generate_inbound_test_data import scenarios, row


@pytest.mark.parametrize("method", ["scip", "min_cost_flow", "sequential", "combined"])
@pytest.mark.parametrize("orders,grade,slots,expected", [
    ([row(qty=40)], "低", ["C15-1-2", "C15-1-5"], "C15-1-5"),
    ([row(qty=40)], "高", ["C15-45-2", "C15-1-3"], "C15-45-2"),
    ([row(qty=1)], "高", ["C15-45-1", "C15-1-2"], "C15-45-1"),
    ([row(qty=40)], "低", ["C15-1-2", "C15-1-3"], "C15-1-2"),
    ([row(qty=40)], "低", ["C15-45-5", "C15-1-5"], "C15-1-5"),
    ([row(qty=40), row("B", 60)], "低", ["C15-1-2"], "C15-1-2"),
], ids=["low_preference", "high_preference", "tail_preference", "fallback_distance",
        "preferred_distance", "quantity_first"])
def test_quantity_then_preference_then_distance(engine, method, orders, grade, slots, expected):
    layout = WarehouseLayout()
    stock, demand, caps = prepare([], orders, scenarios()[0]["specs"], layout, "slotting")
    layout.slots = {s: layout.slots[s] for s in slots}
    grades = {("WH", "O", "A"): grade}
    config = dict(time_limit_s=10, threads=1, mip_gap=0, copt_objectives=method)
    if method in {"scip", "min_cost_flow"}:
        result = warehouse_inbound_ortools.solve(stock, demand, caps, layout, grades, config,
                                                use_matching=method == "min_cost_flow")
        # 托数超过空位数时，OR-Tools按现有规则转入SCIP混托模型。
        assert result["solver_method"] == ("scip" if len(orders) == 2 else method)
    else:
        result = warehouse_inbound_copt.solve(stock, demand, caps, layout, grades, config)
        assert result["objective_strategy"]["actual"] == method
    assert [r["slot_id"] for r in result["assignments"]] == [expected]
    assert [s["name"] for s in result["solver_stages"]] == ["quantity", "preference", "distance"]
    assert result["optimality"] == "optimal"
    if len(orders) == 2:
        assert result["assignments"][0]["sku_id"] == "B"
        assert sum(r["boxes"] for r in result["assignments"]) == 60
