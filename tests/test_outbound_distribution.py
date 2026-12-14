"""历史形状保真和刻意增强的多SKU、多托场景；共用独立FIFO/路线校验。"""
from collections import Counter
from decimal import Decimal as D
from fractions import Fraction as F
import json
from pathlib import Path

import pytest

from test_outbound_requirements import execute
from tools.generate_outbound_distribution import generate


ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "data/testing/outbound_distribution_cases.json").read_text(encoding="utf-8"))
PROFILE = json.loads((ROOT / "data/testing/outbound_order_profile.json").read_text(encoding="utf-8"))


def test_generated_distribution_is_current():
    profile, cases = generate()
    assert json.loads(json.dumps(profile, ensure_ascii=False)) == PROFILE
    assert cases == CASES


def test_historical_shape_preserves_all_orders_and_box_totals():
    cases = [c for c in CASES if c["suite"] == "history_shape"]
    assert len(cases) == PROFILE["order_count"] == 255
    assert dict(Counter(str(c["metadata"]["sku_count"]) for c in cases)) == PROFILE["sku_count_histogram"]
    assert sum(D(c["metadata"]["total_boxes"]) for c in cases) == sum(D(r["reported_boxes"]) for r in PROFILE["orders"])
    assert all(c["data_kind"] == "synthetic" and "sku_mapping" in c["metadata"] for c in cases)


def test_enhancement_covers_skus_quantities_modes_and_stock_shapes():
    cases = [c for c in CASES if c["suite"] == "multi_sku_multi_pallet"]
    assert len(cases) == 72
    # 计划箱数30/60/105；不足一托时生成脚本逐箱提高，实际箱数不低于计划。
    assert all(D(c["metadata"]["total_boxes"]) >= c["metadata"]["planned_boxes"] for c in cases)
    assert {(c["orders"][0]["owner_code"], c["metadata"]["sku_count"], D(c["metadata"]["planned_boxes"]),
             c["storeBatchFlag"], c["metadata"]["stock_style"]) for c in cases} == {
        (owner, skus, D(boxes), flag, style) for owner in ("WHCP01", "WHCP03") for skus in (2, 3, 4)
        for boxes in (30, 60, 105) for flag in (0, 1) for style in ("pallets", "tails")}
    assert all(F(c["metadata"]["pallet_equivalent"]) > 1 for c in cases)


def test_capacities_only_come_from_effective_real_specifications():
    allowed = {(owner, s["sku_id"]): D(s["cap"]) for owner, rows in PROFILE["effective_test_skus"].items() for s in rows}
    for case in CASES:
        for spec in case["specs"]:
            assert D(spec["托含量"]) == allowed[spec["货主编码"], spec["编码"]]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_distribution_scenario(case):
    result = execute(case)
    assert result["status"] == "feasible" and not result["shortages"]
    assert sum(F(r["base_quantity"]) / F(r["conversion_ratio"]) for r in case["orders"]) == F(case["metadata"]["total_boxes"])
    assert len({r["sku_id"] for r in result["picks"]}) == case["metadata"]["sku_count"]
    assert len(result["trips"]) >= case["metadata"].get("min_trips", 1)
