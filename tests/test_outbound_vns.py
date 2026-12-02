"""VNS质量、完整解超时退让以及共同解码器的容量回归。"""
from copy import deepcopy
from fractions import Fraction as F
from time import monotonic

import pytest

from apps.warehouse_data import prepare
from core.warehouse_layout import WarehouseLayout
from solvers.warehouse_outbound_heuristic import _route
from solvers.warehouse_outbound_heuristic import solve
from solvers import warehouse_outbound_vns as vns
from tools.benchmark_outbound_routes import SAMPLES, evaluate
from tools.generate_outbound_test_data import row, scenarios, with_units


@pytest.mark.parametrize("slots", SAMPLES)
def test_vns_reaches_exact_optimum_on_current_small_benchmarks(slots):
    quality = evaluate(slots)
    assert quality["heuristic_distance"] == pytest.approx(quality["optimal_distance"])
    assert quality["result"]["route_strategy"] == "VNS"


def test_decoder_rechecks_capacity_when_third_sku_is_added():
    case = next(c for c in scenarios() if c["id"] == "third_sku_lowers_capacity")
    layout = WarehouseLayout()
    stock, orders, caps = prepare(case["inventory"], case["orders"], case["specs"], layout, "picking_path")
    before = deepcopy(stock)
    result = _route(stock, caps, layout, "WAVE", lambda a, b: layout.leg(a, b)["distance"], emit=True)
    assert stock == before
    assert [trip["loaded_boxes"] for trip in result["trips"]] == [20, 1]
    assert result["legs"][2]["action"] == "unload"
    assert result["legs"][3]["load_before"] == 0


def test_expired_search_returns_the_complete_initial_solution(monkeypatch):
    monkeypatch.setattr(vns, "monotonic", lambda: 2)
    result, distance, stats = vns.search(lambda seq: len(seq), [0, 1, 2], 3, 1, tuple)
    assert result == [0, 1, 2] and distance == 3
    assert stats["time_limit_reached"] and stats["evaluations"] == 0


def test_vns_is_deterministic_and_does_not_modify_initial_sequence():
    initial = [0, 1, 2, 3]
    def cost(sequence):
        return sum(abs(a - b) for a, b in zip([0, *sequence], [*sequence, 0]))
    first = vns.search(cost, initial, cost(initial), monotonic() + 10, tuple)
    second = vns.search(cost, initial, cost(initial), monotonic() + 10, tuple)
    assert first == second
    assert initial == [0, 1, 2, 3]
    assert first[1] <= cost(initial)


def test_search_timeout_keeps_complete_quantities_and_reports_warning(monkeypatch):
    layout = WarehouseLayout()
    stock, orders, caps = prepare([row(qty=2), row(qty=3, slot="C15-2-1")],
                                 [row(qty=5)], scenarios()[0]["specs"], layout, "picking_path")
    monkeypatch.setattr(vns, "monotonic", lambda: float("inf"))
    result = solve(stock, orders, caps, layout, 1, monotonic() + 10)
    assert result["status"] == "feasible"
    assert sum(p["base_quantity"] for p in result["picks"]) == 5
    assert not result["shortages"]
    assert result["search"]["time_limit_reached"]
    assert any("已有完整可行方案" in w for w in result["warnings"])
    assert result["legs"][-1]["end"] == "STAGING"


def test_decoder_keeps_all_main_units_after_repeating_fraction_split():
    layout = WarehouseLayout()
    stock = [dict(row(qty=1), conversion_ratio="5"), dict(row("B", 19, "C15-2-1"), conversion_ratio="24"),
             dict(row(qty=5, slot="C15-3-1"), conversion_ratio="5")]
    orders = [dict(row(qty=6), conversion_ratio="5"), dict(row("B", 19), conversion_ratio="24")]
    case = with_units(dict(inventory=stock, orders=orders, specs=[dict(编码=sku, 所属客户="O", 托含量="1") for sku in ("A", "B")]))
    inventory, demand, caps = prepare(stock, orders, case["specs"], layout, "picking_path")
    result = _route(inventory, caps, layout, "WAVE", lambda a, b: layout.leg(a, b)["distance"], emit=True)
    assert sum(F(p["base_quantity"]) for p in result["picks"] if p["sku_id"] == "A") == 6
    assert sum(F(p["base_quantity"]) for p in result["picks"] if p["sku_id"] == "B") == 19
