"""R-02：第1层不足时，拆零后不足一箱的尾板严格优先进第1层（5.4、Q-04）。"""
from decimal import Decimal as D
from time import monotonic

import pytest

from core.warehouse_layout import WarehouseLayout
from solvers import warehouse_inbound_copt, warehouse_inbound_heuristic, warehouse_inbound_ortools
from tests.test_inbound_copt import engine


def order(owner, sku, base):
    return dict(order_no="1", warehouse_code="WH01", project_name="P", owner_code=owner, sku_id=sku,
                base_quantity=D(base), conversion_ratio=D(6), boxes=D(base) / D(6), base_unit="瓶",
                timestamp="2026-01-01T00:00:00")


@pytest.mark.parametrize("method", ["heuristic", "scip", "sequential", "combined"])
@pytest.mark.parametrize("reverse", [False, True])
def test_subbox_tail_gets_floor_first(engine, method, reverse):
    # 不同货主不能混托；只有一个第1层空位，0.5箱尾板须优先于10箱尾板。
    orders = [order("O1", "A", 3), order("O2", "B", 60)]
    orders = orders[::-1] if reverse else orders
    caps = {("O1", "A"): D(40), ("O2", "B"): D(40)}
    layout = WarehouseLayout()
    layout.inbound_allowed = {"C14-1-1", "C14-1-2"}
    config = dict(time_limit_s=10, threads=1, mip_gap=0, copt_objectives=method)
    if method == "heuristic":
        result = warehouse_inbound_heuristic.solve([], orders, caps, layout, {}, monotonic() + 10)
    elif method == "scip":
        result = warehouse_inbound_ortools.solve([], orders, caps, layout, {}, config)
    else:
        result = warehouse_inbound_copt.solve([], orders, caps, layout, {}, config)
    levels = {r["sku_id"]: r["level"] for r in result["assignments"]}
    assert levels == {"A": 1, "B": 2}
    if method != "heuristic":
        assert [s["name"] for s in result["solver_stages"]][:2] == ["quantity", "subbox"]
        assert result["optimality"] == "optimal"
