"""ALNS使用与VNS相同的独立FIFO、精确容量、分布及小实例校验。"""
from copy import deepcopy
import itertools
from time import monotonic

import pytest

import test_outbound_requirements as requirements
from test_outbound_distribution import CASES as DISTRIBUTION
from solvers import warehouse_outbound_alns as alns
from tools.benchmark_outbound_routes import SAMPLES, evaluate


@pytest.fixture(autouse=True)
def use_alns(monkeypatch):
    monkeypatch.setattr(requirements, "solve", alns.solve)


@pytest.mark.parametrize("case", requirements.CASES + DISTRIBUTION, ids=lambda c: c["id"])
def test_business_and_distribution(case):
    result = requirements.execute(case)
    assert result["route_strategy"] == "ALNS"
    if "min_trips" in case.get("metadata", {}):
        assert len(result["trips"]) >= case["metadata"]["min_trips"]


@pytest.mark.parametrize("values", list(itertools.product([0, 2, 5], [0, 2, 5], range(4),
    [1, 4, 5, 6, 10, 11], [-1, 0, 1], [0, 1])))
def test_fifo_and_available_combinations(values):
    requirements.test_fifo_availability_combinations(*values)


@pytest.mark.parametrize("values", requirements.CAPACITY_COMBINATIONS)
def test_capacities_and_owner_combinations(values):
    requirements.test_two_sku_capacity_and_owner_combinations(*values)


@pytest.mark.parametrize("ratio,need", list(itertools.product([3, 6, 7], [1, 2, 5, 7, 40, 41, 119])))
def test_exact_main_units(ratio, need):
    requirements.test_exact_base_units_across_multiple_sources(ratio, need)


@pytest.mark.parametrize("slots", SAMPLES)
def test_current_small_exact_benchmarks(slots):
    result = evaluate(slots, solver=alns.solve)
    assert result["heuristic_distance"] == pytest.approx(result["optimal_distance"])


def test_search_is_deterministic_updates_weights_and_keeps_permutation():
    initial = [3, 1, 2, 0]
    def cost(sequence):
        return sum(abs(a - b) for a, b in zip([0, *sequence], [*sequence, 0]))
    first = alns.search(cost, initial, cost(initial), monotonic() + 10, tuple, seed=4)
    second = alns.search(cost, initial, cost(initial), monotonic() + 10, tuple, seed=4)
    assert first == second
    sequence, value, stats = first
    assert initial == [3, 1, 2, 0]
    assert sorted(sequence) == sorted(initial) and value == cost(sequence)
    assert value <= cost(initial)
    assert all(weight["weight"] > 0 for weight in stats["operators"].values())
    assert sum(stats["operators"][name]["uses"] for name in ("random", "worst", "segment")) == stats["iterations"]
    assert all(a >= b - 1e-9 for a, b in zip(stats["best_trace"], stats["best_trace"][1:]))


def test_expired_search_never_publishes_partially_repaired_solution(monkeypatch):
    clock = iter([0, 0, 0, 2])
    monkeypatch.setattr(alns, "monotonic", lambda: next(clock, 2))
    initial = [0, 1, 2, 3]
    before = deepcopy(initial)
    result, value, stats = alns.search(lambda sequence: len(sequence), initial, 4, 1, tuple)
    assert initial == before and sorted(result) == initial and value == 4
    assert stats["time_limit_reached"]
