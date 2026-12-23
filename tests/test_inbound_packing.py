"""保守半层估算及已有混托追加的三后端回归。"""
from collections import defaultdict
from decimal import Decimal as D

import pytest

from tests.test_acceptance_requirements import (
    INBOUND_BACKENDS, area, configure_borrowing, env, item, run, specs,
)
from tests.test_inbound_copt import engine


def check_positions(result, stock):
    for plan in result["packing_estimates"]:
        rows = [r for r in stock + result["assignments"] if r["slot_id"] == plan["slot_id"]]
        expected, packed = defaultdict(D), defaultdict(D)
        for row in rows:
            expected[row["sku_id"]] += D(str(row["boxes"] if "boxes" in row else row["quantity"]))
        places = set()
        for position in plan["positions"]:
            place = position["layer"], position["side"]
            assert place not in places
            places.add(place)
            assert 1 <= position["layer"] <= plan["max_stack_layers"]
            assert position["side"] in {"左", "右"}
            assert 0 < D(str(position["boxes"])) <= plan["half_layer_capacity"]
            packed[position["sku_id"]] += D(str(position["boxes"]))
        assert packed == expected
        assert len(packed) <= 6


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_multiple_appends_keep_batches_and_share_one_trip(env, backend):
    env.slots = {"C15-1-1"}
    stock = [item("A", 1, "C15-1-1", ts="2025-01-01"), item("B", 1, "C15-1-1")]
    orders = [item(s, 5) for s in "CDE"]
    result = run(env, "slotting", stock, orders, {("O", s): 40 for s in "ABCDE"}, backend)
    assert result["status"] == "feasible", result["message"]
    assert all(a["appended"] and a["mixed"] for a in result["assignments"])
    assert len(result["legs"]) == 1
    assert result["remaining_inventory"][0]["timestamp"].startswith("2025-01-01")
    assert result["packing_estimates"][0]["requires_rearrangement"] is True
    assert any("原托盘内整理" in w for w in result["warnings"])
    check_positions(result, stock)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_six_skus_accept_existing_sku_and_count_batches_once(env, backend):
    env.slots = {"C15-1-1"}
    stock = [item(s, 1, "C15-1-1") for s in "ABCDEF"]
    stock.append(item("A", 1, "C15-1-1", order="SO0"))  # 同批次（同入库日期）的两条库存
    result = run(env, "slotting", stock, [item("A", 1), item("A", 1, order="SO2")],
                 {("O", s): 40 for s in "ABCDEF"}, backend)
    assert result["status"] == "feasible", result["message"]
    assert result["packing_estimates"][0]["used_half_layers"] == 6
    assert len(result["assignments"]) == 2
    check_positions(result, stock)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_five_skus_cannot_accept_two_new_skus(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    stock = [item(s, 1, "C15-1-1") for s in "ABCDE"]
    result = run(env, "slotting", stock, [item("F", 1), item("G", 1)],
                 {("O", s): 40 for s in "ABCDEFG"}, backend)
    assert result["status"] == "feasible", result["message"]
    assert sum(a["appended"] for a in result["assignments"]) == 1
    check_positions(result, stock)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
@pytest.mark.parametrize("existing", [False, True])
def test_unused_half_layer_space_is_not_shared(env, backend, existing):
    env.slots = {"C15-1-1"}
    caps = {("O", s): 20 for s in "ABC"}
    data = [dict(s, 每托最大叠放层数="2") for s in specs(caps)]
    stock = [item(s, 6, "C15-1-1") for s in "AB"] if existing else []
    orders = [item("C", 6)] if existing else [item(s, 6) for s in "ABC"]
    # 总量18箱小于20箱，但每SKU占两个半层，共需6个，超过可用4个。
    result = run(env, "slotting", stock, orders, caps, backend, specs=data)
    assert result["status"] == "failed"
    assert result["assignments"] == result["legs"] == result["packing_estimates"] == []
    assert result["total_distance"] == 0
    assert len(result["remaining_inventory"]) == len(stock)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_unselected_small_sku_does_not_reduce_mixed_capacity(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    caps = {("O", s): 40 for s in "ABX"}
    data = [dict(s, 每层箱数="2", 每托最大叠放层数="1") if s["编码"] == "X" else s for s in specs(caps)]
    result = run(env, "slotting", [], [item("A", 6), item("B", 6), item("X", 1)], caps, backend, specs=data)
    assert result["status"] == "feasible", result["message"]
    assert {a["sku_id"] for a in result["assignments"] if a["level"] == 1} == {"A", "B"}
    assert result["packing_estimates"][0]["half_layer_capacity"] == 5
    check_positions(result, [])


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
@pytest.mark.parametrize("value", ["", "0", "-1", "1.5", "NaN", "Infinity"])
@pytest.mark.parametrize("field", ["每层箱数", "每托最大叠放层数"])
def test_invalid_layer_specs_allow_independent_storage_only(env, backend, value, field):
    env.slots = {"C15-1-1", "C15-1-2"}
    caps = {("O", s): 40 for s in "AB"}
    data = [dict(s, **{field: value}) if s["编码"] == "A" else s for s in specs(caps)]
    result = run(env, "slotting", [], [item("A", 1), item("B", 1)], caps, backend, specs=data)
    assert result["status"] == "feasible", result["message"]
    assert len({a["slot_id"] for a in result["assignments"]}) == 2
    assert not result["packing_estimates"]
    assert any("A" in w and "不参与混托" in w for w in result["warnings"])


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_existing_small_capacity_and_missing_specs_are_not_ignored(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    caps = {("O", "A"): 60, ("O", "B"): 20, ("O", "C"): 40}
    stock = [item("A", 5, "C15-1-1"), item("B", 10, "C15-1-1")]
    result = run(env, "slotting", stock, [item("C", 6)], caps, backend)
    assert result["status"] == "feasible", result["message"]
    assert result["assignments"][0]["appended"] is False
    data = [dict(s, 每层箱数="") if s["编码"] == "B" else s for s in specs(caps)]
    result = run(env, "slotting", stock, [item("C", 1)], caps, backend, specs=data)
    assert result["status"] == "feasible", result["message"]
    assert result["assignments"][0]["appended"] is False


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_borrowing_shortage_preserves_stock_and_rejects_all_orders(env, backend):
    env.slots = {"C15-1-1", "C15-1-2", "C16-1-2"}
    configure_borrowing([area(16, 1, 2)])
    stock = [item("B", 5, "C15-1-1")]
    result = run(env, "slotting", stock, [item("A", 120)], {("O", s): 40 for s in "AB"}, backend)
    assert result["status"] == "failed"
    assert result["assignments"] == result["legs"] == result["packing_estimates"] == []
    assert len(result["remaining_inventory"]) == 1
    assert result["remaining_inventory"][0]["base_quantity"] == "5"
    assert sum(D(r["base_quantity"]) for r in result["unassigned"]) == 120


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_odd_layer_capacity_rounds_down_and_partial_boxes_round_up(env, backend):
    env.slots = {"C15-1-1"}
    caps = {("O", s): 40 for s in "AB"}
    data = [dict(s, 每层箱数="9", 每托最大叠放层数="2") for s in specs(caps)]
    result = run(env, "slotting", [], [item("A", 4), item("B", base=1, ratio=6)], caps,
                 backend, ratios={"B": 6}, specs=[dict(s, 转换比="6") if s["编码"] == "B" else s for s in data])
    assert result["status"] == "feasible", result["message"]
    assert result["packing_estimates"][0]["half_layer_capacity"] == 4
    assert result["packing_estimates"][0]["used_half_layers"] == 2


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_conflicting_layer_specs_disable_mixing(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    caps = {("O", s): 40 for s in "AB"}
    data = specs(caps)
    data.append(dict(data[0], 每层箱数="8"))
    result = run(env, "slotting", [], [item("A", 1), item("B", 1)], caps, backend, specs=data)
    assert result["status"] == "feasible"
    assert len({a["slot_id"] for a in result["assignments"]}) == 2
    assert not result["packing_estimates"]


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_same_sku_other_owner_does_not_supply_packing_specs(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    caps = {("O", "A"): 40, ("O", "B"): 40, ("P", "A"): 40}
    data = [dict(s, 每层箱数="2", 每托最大叠放层数="1") if s["货主编码"] == "P" else s for s in specs(caps)]
    result = run(env, "slotting", [], [item("A", 6), item("B", 6), item("A", 1, owner="P")],
                 caps, backend, specs=data)
    assert result["status"] == "feasible", result["message"]
    assert {a["owner_code"] for a in result["assignments"] if a["level"] == 1} == {"O"}
    assert result["packing_estimates"][0]["half_layer_capacity"] == 5


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
@pytest.mark.parametrize("fallback", [False, True])
def test_selected_small_layer_limits_apply_to_all_skus(env, backend, fallback):
    env.slots = {"C15-1-1"} | ({"C15-1-2"} if fallback else set())
    caps = {("O", s): 40 for s in "ABX"}
    data = [dict(s, 每层箱数="2", 每托最大叠放层数="1") if s["编码"] == "X" else s for s in specs(caps)]
    stock = [item("X", 1, "C15-1-1")]
    result = run(env, "slotting", stock, [item("A", 1), item("B", 1)], caps, backend, specs=data)
    if fallback:
        assert result["status"] == "feasible", result["message"]
        assert sum(a["appended"] for a in result["assignments"]) == 1
        assert result["packing_estimates"][0]["half_layer_capacity"] == 1
        assert result["packing_estimates"][0]["max_stack_layers"] == 1
        check_positions(result, stock)
    else:
        assert result["status"] == "failed"
        assert not result["assignments"] and not result["packing_estimates"]
        assert not any("原托盘内整理" in w for w in result["warnings"])


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_new_mixed_groups_do_not_exceed_floor_one_slots(env, backend):
    # 每托仅2个半层、第1层仅1个空位：只能组1个混托，其余尾板放第2层，不能整单失败。
    env.slots = {"C15-1-1"} | {f"C15-{c}-2" for c in range(2, 8)}
    caps = {("O", s): 40 for s in "ABCDEF"}
    data = [dict(s, 每托最大叠放层数="1") for s in specs(caps)]
    result = run(env, "slotting", [], [item(s, 3) for s in "ABCDEF"], caps, backend, specs=data)
    assert result["status"] == "feasible", result["message"]
    assert len(result["assignments"]) == 6
    assert len(result["packing_estimates"]) == 1
    check_positions(result, [])


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
@pytest.mark.parametrize("stock_kind", ["single", "mixed_skus", "mixed_batches"])
@pytest.mark.parametrize("stock_extra,order_extra,same_batch", [
    (dict(ts="2026-01-01"), dict(ts="2026-01-01T15:30:00"), True),    # 批次号为空、同一入库日期
    (dict(ts="2025-12-01"), dict(ts="2026-01-01"), False),            # 批次号为空、入库日期不同
    (dict(batch_no="L1"), dict(batch_no="L2"), False),                # 同日但批次号不同
    (dict(batch_no="L1", ts="2025-12-01"), dict(batch_no="L1"), True),  # 批次号相同优先于日期
])
def test_same_sku_appends_only_same_batch(env, backend, stock_kind, stock_extra, order_extra, same_batch):
    """出库先进先出：同SKU不同批次不放同一托盘；原托盘已含该SKU其他批次时也不可追加。"""
    env.slots = {"C15-1-1", "C15-2-1"}
    caps = {("O", s): 40 for s in "AB"}
    stock = [dict(item("A", 5, "C15-1-1", ts=stock_extra.get("ts", "2026-01-01")), batch_no=stock_extra.get("batch_no", ""))]
    if stock_kind == "mixed_skus":
        stock.append(item("B", 5, "C15-1-1"))
    elif stock_kind == "mixed_batches":
        stock.append(dict(item("A", 2, "C15-1-1", ts="2025-11-01"), batch_no="OLDER"))
    order = dict(item("A", 5, ts=order_extra.get("ts", "2026-01-01")), batch_no=order_extra.get("batch_no", ""))
    # 占满另一个第1层货位，使追加成为唯一可行去处（若批次允许）。
    stock.append(item("B", 40, "C15-2-1"))
    result = run(env, "slotting", stock, [order], caps, backend)
    if not same_batch or stock_kind == "mixed_batches":
        assert result["status"] == "failed"
        assert not result["assignments"]
        return
    assert result["status"] == "feasible", result["message"]
    assert [(a["slot_id"], a["appended"]) for a in result["assignments"]] == [("C15-1-1", True)]
    from pandas import Timestamp
    assert len(result["remaining_inventory"]) == len(stock) + 1
    for actual, expected in zip(result["remaining_inventory"], stock + [order]):
        assert actual.get("batch_no", "") == expected.get("batch_no", "")
        assert actual["timestamp"] == Timestamp(expected["timestamp"]).isoformat()
        assert D(str(actual["base_quantity"])) == D(expected["base_quantity"])


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_two_new_batches_of_same_sku_never_share_a_pallet(env, backend):
    env.slots = {"C15-1-1", "C15-2-1"}
    caps = {("O", s): 40 for s in "AB"}
    stock = [item("B", 5, "C15-1-1")]
    orders = [dict(item("A", 3), batch_no="L1"), dict(item("A", 3, order="SO2"), batch_no="L2"), item("B", 2, order="SO3")]
    result = run(env, "slotting", stock, orders, caps, backend)
    assert result["status"] == "feasible", result["message"]
    assert len(result["assignments"]) == len(orders)
    for slot in {a["slot_id"] for a in result["assignments"]}:
        batches = {a["batch_no"] for a in result["assignments"] if a["slot_id"] == slot and a["sku_id"] == "A"}
        assert len(batches) <= 1, f"{slot}混放了A的多个批次"


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_new_batches_do_not_share_an_empty_pallet(env, backend):
    env.slots = {"C15-1-1"}
    orders = [dict(item("A", 3), batch_no="L1"), dict(item("A", 3, order="SO2"), batch_no="L2")]
    result = run(env, "slotting", [], orders, {("O", "A"): 40}, backend)
    assert result["status"] == "failed"
    assert not result["assignments"]


def test_export_contains_existing_and_new_packing_rows(env, monkeypatch):
    from io import BytesIO
    from openpyxl import load_workbook
    from apps import warehouse_service as service

    env.slots = {"C15-1-1"}
    stock = [item("A", 1, "C15-1-1"), item("B", 1, "C15-1-1")]
    result = run(env, "slotting", stock, [item("C", 2)], {("O", s): 40 for s in "ABC"})
    assert result["status"] == "feasible"
    monkeypatch.setattr(service, "read_run", lambda _: result)
    book = load_workbook(BytesIO(service.download_result_excel(result["run_id"]).body))
    sheet = book["混托预计摆放"]
    rows = list(sheet.values)[1:]
    assert [(r[1], r[2], r[3], r[4], r[5]) for r in rows] == [
        (1, "左", "A", 1, "是"), (1, "右", "B", 1, "是"), (2, "左", "C", 2, "是")]
