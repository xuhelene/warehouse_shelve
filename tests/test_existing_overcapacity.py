from decimal import Decimal
from time import monotonic

import pytest

from apps.warehouse_data import prepare
from core.warehouse_layout import WarehouseLayout
from solvers.warehouse_inbound_heuristic import solve as inbound
from solvers.warehouse_outbound_heuristic import solve as outbound
from tools.generate_outbound_test_data import row


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
def test_missing_stock_capacity_preserves_occupied_slot(backend):
    layout = WarehouseLayout()
    layout.slots = {s: layout.slots[s] for s in ("C15-1-1", "C15-2-1")}
    spec = dict(编码="B", 所属客户="O", 托含量="40", 主单位="瓶",
                转换前单位1="瓶", 转换后单位1="箱", 转换比="1")
    stock, orders, caps = prepare([row(sku="A")], [row(sku="B", qty=1), row(sku="B", qty=1)],
                                 [spec], layout, "slotting")
    if backend == "heuristic":
        result = inbound(stock, orders, caps, layout, {}, monotonic() + 10)
    else:
        if backend == "ortools":
            from solvers.warehouse_inbound_ortools import solve
        else:
            from solvers.warehouse_inbound_copt import solve
        try:
            result = solve(stock, orders, caps, layout, {}, dict(time_limit_s=10, threads=1, mip_gap=0))
        except RuntimeError as error:
            if backend == "copt" and "(LICENSE)" in str(error):
                pytest.skip(str(error))
            raise
    assert all(r["slot_id"] == "C15-2-1" for r in result["assignments"])
    assert len(result["assignments"]) == 1
    assert len(result["unassigned"]) == 1
    assert result["remaining_inventory"][0]["base_quantity"] == 10


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt", "outbound"])
def test_overcapacity_preserves_stock_and_prevents_appending(backend):
    layout = WarehouseLayout()
    layout.slots = {"C15-1-1": layout.slots["C15-1-1"]}
    warnings = []
    spec = dict(编码="A", 所属客户="O", 托含量="40", 每层箱数="10", 每托最大叠放层数="4", 主单位="瓶",
                转换前单位1="瓶", 转换后单位1="箱", 转换比="1")
    stock, orders, caps = prepare(
        [row(qty=41)], [row(qty=1)], [spec], layout,
        "picking_path" if backend == "outbound" else "slotting", warnings=warnings)
    assert stock[0]["base_quantity"] == Decimal(41)
    assert len(warnings) == 1 and "C15-1-1" in warnings[0]
    if backend == "outbound":
        result = outbound(stock, orders, caps, layout, 1, monotonic() + 10)
        assert sum(r["base_quantity"] for r in result["picks"]) == 1
        assert sum(r["base_quantity"] for r in result["remaining_inventory"]) == 40
        return
    if backend == "heuristic":
        result = inbound(stock, orders, caps, layout, {}, monotonic() + 10)
    else:
        if backend == "ortools":
            from solvers.warehouse_inbound_ortools import solve
        else:
            from solvers.warehouse_inbound_copt import solve
        try:
            result = solve(stock, orders, caps, layout, {},
                           dict(time_limit_s=10, threads=1, mip_gap=0))
        except RuntimeError as error:
            if backend == "copt" and "(LICENSE)" in str(error):
                pytest.skip(str(error))
            raise
    assert result["assignments"] == []
    assert len(result["unassigned"]) == 1
    assert result["remaining_inventory"][0]["base_quantity"] == 41
