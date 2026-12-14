from fractions import Fraction as F
from itertools import permutations
from math import inf
from time import monotonic
from types import SimpleNamespace

from ortools.linear_solver import pywraplp
import pytest

from modules.picking_path.outbound_model import CAPACITY_CUT_LIMIT, add_capacity_cuts, build_model
from modules.picking_path import outbound_model


CASES = [
    ([1, 1, 1], [10, 10, 10], ["A", "A", "A"]),
    ([6, 4, 2], [10, 10, 5], ["A", "B", "B"]),
    ([F(1, 3), F(2, 3), F(1, 2)], [1, 1, 1], ["A", "A", "B"]),
    ([4, 4, 4, 2], [8, 12, 8, 6], ["A", "A", "B", "C"]),
    ([F(1, 2), 12, 12], [24, 32, 32], ["A", "A", "A"]),
    ([1, 9], [2, 10], ["A", "B"]),
]


def feasible_routes(boxes, limits):
    n = len(boxes)
    for sequence in permutations(range(n)):
        for mask in range(1 << (n - 1)):
            routes, current = [], []
            for k, node in enumerate(sequence):
                current.append(node)
                if k == n - 1 or mask & (1 << k):
                    routes.append(current)
                    current = []
            if all(sum(boxes[i] for i in route) <= min(limits[i] for i in route) for route in routes):
                yield routes


@pytest.mark.parametrize("boxes,limits,slots", CASES)
def test_cuts_preserve_every_enumerated_feasible_route(boxes, limits, slots):
    count = 0
    for routes in feasible_routes(boxes, limits):
        used = {(i, j) for route in routes for i, j in zip([-1, *route], [*route, -1])}
        arcs = {(i, j): int((i, j) in used) for i in range(-1, len(boxes)) for j in range(-1, len(boxes))
                if i != j and (i == -1 or j == -1 or boxes[i] + boxes[j] <= min(limits[i], limits[j]))}
        added = []
        model = SimpleNamespace(addConstr=lambda expression: added.append(expression))
        stats = {}
        add_capacity_cuts(SimpleNamespace(quicksum=sum), model, arcs, slots, boxes, limits, monotonic() + 10, stats)
        assert added and all(added), (routes, stats)
        assert stats["capacity_cuts"] == (1 << len(set(slots))) - 1
        count += 1
    assert count


def make_model(boxes, limits, slots, strengthened, lp=False, minimum_capacity=True):
    solver = pywraplp.Solver.CreateSolver("GLOP" if lp else "SCIP")
    class Model:
        def addVar(self, vtype=None, lb=0, ub=1):
            return solver.BoolVar("") if vtype == "B" and not lp else solver.NumVar(lb, ub, "")
        def addConstr(self, expression):
            solver.Add(expression)
        def setObjective(self, expression, sense):
            solver.Minimize(expression)
    locations = dict(STAGING=0, A=10, B=-7, C=15)
    distance = lambda a, b: abs(locations[a] - locations[b])
    stats = {}
    build_model(SimpleNamespace(quicksum=sum), SimpleNamespace(BINARY="B", MINIMIZE=-1), Model(),
                [dict(slot_id=s) for s in slots], boxes, limits, distance, monotonic() + 10,
                capacity_cuts=strengthened, minimum_capacity=minimum_capacity, stats=stats)
    solver.SetTimeLimit(3000)
    assert solver.Solve() == pywraplp.Solver.OPTIMAL
    return solver.Objective().Value(), stats, distance


@pytest.mark.parametrize("boxes,limits,slots", CASES)
def test_baseline_and_enhanced_mip_match_independent_enumeration(boxes, limits, slots):
    a, old, distance = make_model(boxes, limits, slots, False)
    b, new, _ = make_model(boxes, limits, slots, True)
    optimum = inf
    for routes in feasible_routes(boxes, limits):
        value = sum(distance("STAGING" if i == -1 else slots[i], "STAGING" if j == -1 else slots[j])
                    for route in routes for i, j in zip([-1, *route], [*route, -1]))
        optimum = min(optimum, value)
    assert a == pytest.approx(optimum) and b == pytest.approx(optimum)
    assert old["capacity_cuts"] == 0 < new["capacity_cuts"]
    assert old["binary_arcs"] == new["binary_arcs"]


def test_strengthening_closes_zero_cost_relaxation_on_repeated_slot():
    boxes, limits, slots = CASES[0]
    before, _, _ = make_model(boxes, limits, slots, False, lp=True)
    after, _, _ = make_model(boxes, limits, slots, True, lp=True)
    assert before == pytest.approx(0) and after == pytest.approx(20)


def test_minimum_capacity_improves_lp_without_adding_rows_or_arcs():
    boxes, limits, slots = CASES[4]
    old, a, _ = make_model(boxes, limits, slots, True, lp=True, minimum_capacity=False)
    new, b, _ = make_model(boxes, limits, slots, True, lp=True)
    optimum, _, _ = make_model(boxes, limits, slots, True)
    assert old < new == pytest.approx(optimum)
    assert a["capacity_cuts"] == b["capacity_cuts"] == 1
    assert a["minimum_capacity_cuts"] == 0 and b["minimum_capacity_cuts"] == 1
    assert a["binary_arcs"] == b["binary_arcs"]


@pytest.mark.parametrize("extra, expected", [(F(0), True), (F(1, 10**18), False)])
def test_minimum_capacity_rounding_is_exact(extra, expected):
    # A single route with 24 boxes is allowed, but any exact positive excess requires two.
    added, stats = [], {}
    add_capacity_cuts(SimpleNamespace(quicksum=sum), SimpleNamespace(addConstr=added.append),
                      {(-1, 0): 1, (0, 1): 1, (1, 2): 1, (2, -1): 1}, ["A"] * 3,
                      [F(1, 2), F(47, 4), F(47, 4) + extra], [24, 32, 32], monotonic() + 10, stats)
    assert added == [expected]
    assert stats["minimum_capacity_cuts"] == int(not expected)


def test_cut_generation_is_bounded_and_total_set_is_first():
    n = 40
    slots = [str(i) for i in range(n)]
    # All self-contained single-node routes are feasible; total set must require 40 departures.
    arcs = {(i, j): int(i == -1 or j == -1) for i in range(-1, n) for j in range(-1, n) if i != j}
    expressions, stats = [], {}
    add_capacity_cuts(SimpleNamespace(quicksum=sum), SimpleNamespace(addConstr=expressions.append),
                      arcs, slots, [1] * n, [1] * n, monotonic() + 10, stats)
    assert len(expressions) == stats["capacity_cuts"] == CAPACITY_CUT_LIMIT
    assert all(expressions) and stats["capacity_cut_scope"] == "singletons_pairs_bounded"


def test_expired_deadline_does_not_add_cuts():
    added = []
    with pytest.raises(TimeoutError):
        add_capacity_cuts(SimpleNamespace(quicksum=sum), SimpleNamespace(addConstr=added.append),
                          {(-1, 0): 1, (0, -1): 1}, ["A"], [1], [10], monotonic() - 1, {})
    assert not added


def test_total_route_lower_bound_survives_cut_limit(monkeypatch):
    monkeypatch.setattr(outbound_model, "CAPACITY_CUT_LIMIT", 1)
    n = 12
    selected = {(-1, 0), (n - 1, -1)} | {(i, i + 1) for i in range(n - 1)}
    arcs = {(i, j): int((i, j) in selected) for i in range(-1, n) for j in range(-1, n) if i != j}
    added = []
    # One long route visits every singleton, but six trips are necessary for all twelve half-box nodes.
    add_capacity_cuts(SimpleNamespace(quicksum=sum), SimpleNamespace(addConstr=added.append),
                      arcs, list(map(str, range(n))), [F(1, 2)] * n, [1] * n, monotonic() + 10, {})
    assert added == [False]
