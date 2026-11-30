from collections import defaultdict
from copy import deepcopy
from decimal import Decimal as D
from time import monotonic
from types import SimpleNamespace

import pytest

from solvers import warehouse_outbound_heuristic as heuristic
from solvers import warehouse_outbound_alns as alns
from solvers import warehouse_outbound_copt as copt
from solvers import warehouse_outbound_ortools as ortools


@pytest.mark.parametrize("backend", [heuristic, alns, copt, ortools])
@pytest.mark.parametrize("same_sku", [False, True])
def test_full_pallet_direct_and_loose_combined(monkeypatch, backend, same_sku):
    if backend is copt:
        from ortools.linear_solver import pywraplp
        from tests.test_inbound_copt import Model

        class RoutingModel(Model):
            def addVar(self, vtype=None, lb=0, ub=1):
                return self.solver.BoolVar("") if vtype == "B" else self.solver.NumVar(lb, ub, "")

        monkeypatch.setattr(pywraplp.Variable, "x", property(lambda v: v.solution_value()), raising=False)
        constants = SimpleNamespace(BINARY="B", MINIMIZE=-1, OPTIMAL=0, TIMEOUT=8,
                                    Param=SimpleNamespace(Threads="threads", RelGap="gap", TimeLimit="time"))
        monkeypatch.setattr(copt, "load_copt", lambda: (SimpleNamespace(quicksum=sum), constants))
        monkeypatch.setattr(copt, "create_env", lambda cp: SimpleNamespace(createModel=lambda _: RoutingModel(), close=lambda: None))
    positions = dict(STAGING=0, A=10, B=11, C=12)
    layout = SimpleNamespace(slots={s: {"level": 1} for s in "ABC"},
                             leg=lambda a, b: dict(start=a, end=b, distance=abs(positions[a] - positions[b])))
    stock = [dict(slot_id=s, sku_id="X" if same_sku else s, owner_code="O", base_unit="箱", timestamp=0,
                  base_quantity=D(q), available_base=D(q), conversion_ratio=D(1))
             for s, q in zip("ABC", [5, 10, 1])]
    orders = [{**r, "order_no": "SO"} for r in stock]
    capacities = {("O", r["sku_id"]): D(10) for r in stock}
    original = deepcopy(stock)
    if backend in (heuristic, alns):
        result = backend.solve(stock, orders, capacities, layout, 0, monotonic() + 5)
    else:
        result = backend.solve(stock, orders, capacities, layout, 0, dict(time_limit_s=5, threads=1))
    assert stock == original
    assert len(result["trips"]) == 2
    full = [r for r in result["picks"] if r["slot_id"] == "B"]
    assert sum(r["boxes"] for r in full) == 10
    assert len({r["trip"] for r in full}) == 1
    grouped = defaultdict(list)
    for r in result["picks"]:
        grouped[r["trip"]].append(r["slot_id"])
    assert sorted(sorted(set(slots)) for slots in grouped.values()) == [["A", "C"], ["B"]]
    assert sorted(t["loaded_boxes"] for t in result["trips"]) == [6, 10]
    assert result["total_distance"] == 46
    assert all(r["base_quantity"] == 0 for r in result["remaining_inventory"])


def test_full_pallet_keeps_source_records_and_remainder():
    rows = [dict(slot_id="A", sku_id="X", owner_code="O", base_quantity=D(q),
                 conversion_ratio=D(8), order_no=order)
            for q, order in [(24, "SO1"), (56, "SO2"), (8, "SO3")]]
    full, loose = heuristic._separate_full_pallets(rows, {("O", "X"): D(10)})
    assert [[r["base_quantity"] for r in pallet] for pallet in full] == [[24, 56]]
    assert [r["base_quantity"] for r in loose] == [8]
    assert [r["order_no"] for r in full[0]] == ["SO1", "SO2"]
    assert [r["base_quantity"] for r in rows] == [24, 56, 8]
