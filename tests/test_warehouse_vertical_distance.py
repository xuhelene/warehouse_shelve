from decimal import Decimal
from time import monotonic
from types import SimpleNamespace

import pytest

from core.warehouse_layout import WarehouseLayout
from solvers import warehouse_outbound_heuristic, warehouse_outbound_ortools, warehouse_outbound_copt


@pytest.mark.parametrize("weight", [0, 0.5, 1, 3])
@pytest.mark.parametrize("levels", [(5, 5), (5, 2), (1, 5), (1, 1)])
def test_cross_column_counts_descent_and_ascent(weight, levels):
    layout = WarehouseLayout(weight)
    start, end = f"C15-1-{levels[0]}", f"C15-2-{levels[1]}"
    vertical = ((levels[0] - 1) + (levels[1] - 1)) * 1.7 * weight
    for a, b in ((start, end), (end, start)):
        leg = layout.leg(a, b)
        assert leg["horizontal_distance"] == pytest.approx(1.15)
        assert leg["vertical_distance"] == pytest.approx(vertical)
        assert leg["distance"] == pytest.approx(1.15 + vertical)


@pytest.mark.parametrize("weight", [0, 0.5, 1, 3])
@pytest.mark.parametrize("start,end,vertical", [
    ("C15-1-5", "C16-1-5", 13.6),
    ("C15-1-5", "C16-1-2", 8.5),
    ("C14-1-5", "C15-1-5", 13.6),
    ("C15-1-5", "C15-1-2", 5.1),
    ("C15-1-5", "C15-1-5", 0),
    ("STAGING", "C15-1-5", 6.8),
    ("C15-1-5", "STAGING", 6.8),
    ("C15-1-5", "E001", 6.8),
    ("E001", "E001", 0),
    ("STAGING", "STAGING", 0),
])
def test_racks_same_column_and_depot_boundaries(weight, start, end, vertical):
    layout = WarehouseLayout(weight)
    layout.slots["E001"] = dict(rack="E001", column=0, level=1, node="STAGING")
    leg = layout.leg(start, end)
    assert leg["vertical_distance"] == pytest.approx(vertical * weight)
    assert leg["distance"] == pytest.approx(leg["horizontal_distance"] + vertical * weight)
    assert layout.leg(end, start)["distance"] == pytest.approx(leg["distance"])


@pytest.mark.parametrize("backend", [warehouse_outbound_heuristic, warehouse_outbound_ortools, warehouse_outbound_copt])
def test_outbound_route_includes_both_high_slot_lifts(backend, monkeypatch):
    if backend is warehouse_outbound_copt:
        from ortools.linear_solver import pywraplp
        from tests.test_inbound_copt import Model

        class RoutingModel(Model):
            def addVar(self, vtype=None, lb=0, ub=1):
                return self.solver.BoolVar("") if vtype == "B" else self.solver.NumVar(lb, ub, "")

        monkeypatch.setattr(pywraplp.Variable, "x", property(lambda v: v.solution_value()), raising=False)
        constants = SimpleNamespace(BINARY="B", MINIMIZE=-1, OPTIMAL=0, TIMEOUT=8,
                                    Param=SimpleNamespace(Threads="threads", RelGap="gap", TimeLimit="time"))
        monkeypatch.setattr(backend, "load_copt", lambda: (SimpleNamespace(quicksum=sum), constants))
        monkeypatch.setattr(backend, "create_env", lambda cp: SimpleNamespace(createModel=lambda _: RoutingModel(), close=lambda: None))
    layout = WarehouseLayout()
    slots = ["C15-1-5", "C15-2-5"]
    stock = [dict(slot_id=slot, sku_id="A", owner_code="O", base_unit="箱", timestamp="2026-09-05",
                  base_quantity=Decimal(1), available_base=Decimal(1), conversion_ratio=Decimal(1))
             for slot in slots]
    orders = [dict(stock[0], order_no="SO", base_quantity=Decimal(2))]
    caps = {("O", "A"): Decimal(40)}
    if backend is warehouse_outbound_heuristic:
        result = backend.solve(stock, orders, caps, layout, 1, monotonic() + 5)
    else:
        result = backend.solve(stock, orders, caps, layout, 1, dict(time_limit_s=5, threads=1))
    assert len(result["trips"]) == 1
    assert sum(leg["vertical_distance"] for leg in result["legs"]) == pytest.approx(27.2)
    assert result["total_distance"] == pytest.approx(43.4)
    assert result["total_distance"] == pytest.approx(sum(leg["distance"] for leg in result["legs"]))
