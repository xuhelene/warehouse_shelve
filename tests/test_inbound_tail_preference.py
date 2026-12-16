"""入库已有尾托偏好：三后端、COPT合并目标及非法追加回退。"""
from copy import deepcopy
from time import monotonic

import pytest

from apps.warehouse_data import prepare
from core.business_settings import BusinessSettings, apply_rules
from core.warehouse_layout import WarehouseLayout
from tests.test_acceptance_requirements import env, item, run, specs
from tests.test_inbound_copt import engine


BACKENDS = ["heuristic", "ortools", "copt", "copt_combined"]


@pytest.fixture(autouse=True)
def owner_catalog(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))


def solve_case(backend, enabled, inventory, orders, slots, threads=1):
    layout = WarehouseLayout()
    caps = {("O", s): 40 for s in "ABC"} | {("P", "A"): 40}
    stock, orders, capacities = prepare(inventory, orders, specs(caps), layout, "slotting")
    layout.slots = {s: layout.slots[s] for s in slots}
    apply_rules(layout, orders, BusinessSettings(prefer_existing_tail=enabled))
    original = deepcopy((stock, orders))
    if backend == "heuristic":
        from solvers.warehouse_inbound_heuristic import solve
        result = solve(stock, orders, capacities, layout, {}, monotonic() + 10)
    else:
        from solvers import warehouse_inbound_copt, warehouse_inbound_ortools
        solver = warehouse_inbound_ortools if backend == "ortools" else warehouse_inbound_copt
        result = solver.solve(stock, orders, capacities, layout, {},
                              dict(time_limit_s=10, threads=threads, mip_gap=0,
                                   copt_objectives="combined" if backend == "copt_combined" else "sequential"))
        assert result["optimality"] == "optimal"
    assert original == (stock, orders)
    assert result["remaining_inventory"][:len(stock)] == stock
    return result


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("existing,empty", [("C15-1-1", "C15-10-1"), ("C15-10-1", "C15-1-1")])
def test_preference_over_distance(engine, backend, enabled, existing, empty):
    result = solve_case(backend, enabled, [item("A", 10, existing)], [item("B", 5)], [existing, empty])
    assert not result["unassigned"]
    assert result["assignments"][0]["slot_id"] == (existing if enabled else empty)
    assert result["assignments"][0]["appended"] == enabled


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("stock", [item("A", 40, "C15-1-1"), item("A", 38, "C15-1-1"),
                                  item("A", 5, "C15-1-1", owner="P"),
                                  item("A", 5, "C15-1-1", project="其他项目"),
                                  item("A", 5, "C15-1-2")])
def test_illegal_append_falls_back_to_empty(engine, backend, stock):
    result = solve_case(backend, True, [stock], [item("B", 5)], [stock["slot_id"], "C15-10-1"])
    assert not result["unassigned"]
    assert result["assignments"][0]["slot_id"] == "C15-10-1"
    assert not result["assignments"][0]["appended"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_multiple_appends_respect_remaining_capacity(engine, backend):
    result = solve_case(backend, True, [item("A", 30, "C15-10-1")],
                        [item("A", 6), item("A", 6, order="SO2")],
                        ["C15-10-1", "C15-1-1", "C15-2-1"])
    assert not result["unassigned"]
    assert sum(a["appended"] for a in result["assignments"]) == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_enabled_does_not_merge_new_tails_when_empty_sufficient(engine, backend):
    result = solve_case(backend, True, [], [item("A", 5), item("B", 5)], ["C15-1-1", "C15-2-1"])
    assert len({a["slot_id"] for a in result["assignments"]}) == 2


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
def test_service_uses_and_saves_preference(env, monkeypatch, backend):
    from core import business_settings
    monkeypatch.setattr(business_settings, "read_settings", lambda: BusinessSettings(prefer_existing_tail=True))
    env.slots = {"C15-1-1", "C15-10-1"}
    result = run(env, "slotting", [item("A", 10, "C15-10-1")], [item("B", 5)],
                 {("O", "A"): 40, ("O", "B"): 40}, backend)
    assert result["status"] == "feasible", result["message"]
    assert result["assignments"][0]["appended"]
    assert result["business_settings"]["prefer_existing_tail"] is True


def test_ortools_ignores_threads(engine, monkeypatch):
    """SCIP多线程并发模式会在首次同步时中断，入库OR-Tools固定单线程。"""
    from ortools.linear_solver import pywraplp

    def forbidden(*args):
        raise AssertionError("入库OR-Tools不应启用SCIP多线程")
    monkeypatch.setattr(pywraplp.Solver, "SetNumThreads", forbidden)
    result = solve_case("ortools", True, [item("A", 10, "C15-1-1")], [item("B", 5)],
                        ["C15-1-1", "C15-10-1"], threads=8)
    assert result["assignments"][0]["appended"]
