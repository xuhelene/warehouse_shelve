"""《立体库项目需求文档》V0.14 第10章验收场景的端到端用例。

经统一入口 apps.warehouse_service.plan 运行三种后端；用例编号对应 doc/立体库项目测试用例.md。
需求9.3列明尚未实现的条目以 xfail(strict=True) 标记：实现后会报 XPASS，提醒移除标记。
无COPT许可时，入库COPT沿用 tests/test_inbound_copt.py 的MIP替代引擎验证同一模型。
"""
from collections import defaultdict
from decimal import Decimal as D
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps import warehouse_service as service
from core import business_settings, location_borrowing, location_catalog, settings_scope, sku_turnover
from core.location_catalog import location_code
from core.warehouse_layout import WarehouseLayout
from tests.test_inbound_copt import engine  # noqa: F401

OLD, NEW = "老窖城配项目", "泸州荆楚项目"
SCOPE = dict(org_code="12", warehouse_code="WH01", project_code="12")
FULL_CATALOG = location_catalog.read_catalog()["rows"]
SPECIAL_LOCATIONS = location_catalog.read_catalog()["special_locations"]  # R-05：E001等取自货位表
INBOUND_BACKENDS = ["heuristic", "ortools", "copt"]
OUTBOUND_BACKENDS = [("heuristic", "VNS"), ("heuristic", "ALNS"), ("ortools", "VNS")]
GAP_APPEND = pytest.mark.xfail(strict=True, reason="需求9.3：已有多SKU混托追加尚未实现")
GAP_SIX_SKU = pytest.mark.xfail(strict=True, reason="需求9.3：每托最多6种SKU上限尚未实现")
GAP_BORROW_FAIL = pytest.mark.xfail(strict=True, reason="需求9.3：开启借用后仍不足时整体失败尚未实现")


@pytest.fixture
def env(tmp_path, monkeypatch, engine):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    monkeypatch.setattr(settings_scope, "runtime_path", lambda relative: tmp_path / relative)
    monkeypatch.setattr(settings_scope, "migrate_legacy", lambda: None)
    state = SimpleNamespace(tmp=tmp_path, slots=None, rules=[])
    monkeypatch.setattr(business_settings, "read_settings", lambda: business_settings.BusinessSettings(rules=state.rules))
    monkeypatch.setattr(sku_turnover, "read_settings", lambda: sku_turnover.TurnoverSettings(enabled=False))

    def catalog():
        return dict(rows=[r for r in FULL_CATALOG if state.slots is None or r["slot_id"] in state.slots],
                    special_locations=SPECIAL_LOCATIONS)

    monkeypatch.setattr(location_catalog, "read_catalog", catalog)
    monkeypatch.setattr(location_borrowing, "read_catalog", catalog)
    from solvers import warehouse_inbound_copt, warehouse_inbound_runtime
    from modules.slotting.inbound_objectives import ExactDistanceCache
    monkeypatch.setattr(warehouse_inbound_runtime, "solve",
                        lambda *args: warehouse_inbound_copt.solve(*args, distance_cache=ExactDistanceCache()))
    return state


def item(sku="A", boxes=10, slot=None, owner="O", project=OLD, ts="2026-01-01", order="SO1", ratio=1, base=None):
    base = D(str(boxes)) * ratio if base is None else D(str(base))
    row = dict(project_name=project, project_code="", sku_id=sku, name=sku + "名称", owner_code=owner,
               owner_name=owner, warehouse_code="WH01", order_no=order, timestamp=ts,
               base_quantity=str(base), base_unit="瓶", conversion_ratio=str(ratio),
               quantity=str(round(base / ratio, 3)), unit="箱", available_base_quantity=str(base), staging=False)
    if slot:
        row.update(slot_id=slot, location_code=location_code(slot))
    return row


def specs(caps, ratios=None):
    ratios = ratios or {}
    return [dict(编码=sku, 货品名称=sku + "名称", 货主编码=owner, 托含量=str(cap), 主单位="瓶",
                 转换前单位1="瓶", 转换比=str(ratios.get(sku, 1)), 转换后单位1="箱")
            for (owner, sku), cap in caps.items()]


def run(env, operation, inventory, orders, caps, backend="heuristic", algorithm="VNS", ratios=None, **extra):
    payload = dict(settings_scope=SCOPE, inventory=inventory, orders=orders, specs=specs(caps, ratios), **extra)
    original = deepcopy(payload)
    settings = {k: dict(backend=backend, time_limit_s=10, threads=1, mip_gap=0, heuristic_algorithm=algorithm)
                for k in ("slotting", "picking_path")}
    result = service.plan(operation, payload, output_root=env.tmp / "runs", settings=settings)
    assert payload == original, "规划修改了调用方输入"
    saved = json.loads((env.tmp / "runs" / result["run_id"] / "result.json").read_text(encoding="utf-8"))
    assert saved == result, "保存结果与返回结果不一致"
    return result


def configure_borrowing(ranges):
    ranges = [location_borrowing.LocationRange(**r) for r in ranges]
    with settings_scope.use_scope(SCOPE):
        location_borrowing.save_settings(location_borrowing.BorrowingSettings(enabled=True, ranges=ranges), SCOPE)


def area(rack, column, level):
    return dict(rack_start=rack, rack_end=rack, column_start=column, column_end=column, level_start=level, level_end=level)


def leg(slot):
    return WarehouseLayout().leg("STAGING", slot)["distance"]


def check_inbound(result, inventory, caps):
    """BR-01/04/07/08、5.4：容量、混托层位、货主项目隔离、不搬动既有库存、逐托单程距离。"""
    layout = WarehouseLayout().slots
    stock = defaultdict(list)
    for row in result["remaining_inventory"]:
        if row.get("slot_id") in layout:
            stock[row["slot_id"]].append(row)
    for slot in {a["slot_id"] for a in result["assignments"]}:
        rows = stock[slot]
        assert len({r["owner_code"] for r in rows}) == 1, f"{slot}跨货主混放"
        assert len({r["project_name"] for r in rows}) == 1, f"{slot}跨项目混托"
        skus = {r["sku_id"] for r in rows}
        assert len(skus) <= 6, f"{slot}超过6种SKU"
        assert len(skus) == 1 or layout[slot]["level"] == 1, f"{slot}高层混托"
        limit = min(D(str(caps[r["owner_code"], r["sku_id"]])) for r in rows)
        assert sum(D(str(r["boxes"])) for r in rows) <= limit, f"{slot}超过单托容量"
    for a in result["assignments"]:
        assert a["project_name"] == result["project_name"]
        assert a["tail"] or a["level"] != 1, "第1层放了普通整托"
    remaining = [(r.get("slot_id"), r["sku_id"], r["owner_code"], D(str(r["base_quantity"]))) for r in result["remaining_inventory"]]
    for row in inventory:
        assert (row.get("slot_id"), row["sku_id"], row["owner_code"], D(row["base_quantity"])) in remaining, "搬动或改写了既有库存"
    assert all(l["start"] == "STAGING" for l in result["legs"])
    assert result["total_distance"] == pytest.approx(sum(leg(l["end"]) for l in result["legs"]))


# ---------------- 入库 ----------------

@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in01_full_pallet_without_grade_nearest_level_2_to_5(env, backend):
    result = run(env, "slotting", [], [item(boxes=40)], {("O", "A"): 40}, backend)
    assert result["status"] == "feasible", result["message"]
    (a,) = result["assignments"]
    own = [s for s in WarehouseLayout().slots if s[:3] in {"C14", "C15"} and int(s.rsplit("-", 1)[1]) >= 2
           and any(r["slot_id"] == s and r["project_name"] == OLD for r in FULL_CATALOG)]
    assert a["level"] in {2, 3, 4, 5} and a["project_name"] == OLD
    assert leg(a["slot_id"]) == pytest.approx(min(leg(s) for s in own)), "无周转等级时应按距离选最近合法货位，而非最高层"
    check_inbound(result, [], {("O", "A"): 40})


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in02_tail_prefers_floor_one(env, backend):
    result = run(env, "slotting", [], [item(boxes=10)], {("O", "A"): 40}, backend)
    assert result["status"] == "feasible", result["message"]
    assert [a["level"] for a in result["assignments"]] == [1]
    assert result["assignments"][0]["tail"] is True


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in03_split_case_below_one_box_gets_floor_one_first(env, backend):
    env.slots = {"C15-1-1", "C15-1-2", "C15-2-2"}
    orders = [item("A", 10, owner="P"), item("B", base=1, ratio=6)]  # B为拆零后不足一箱
    caps = {("P", "A"): 40, ("O", "B"): 40}
    result = run(env, "slotting", [], orders, caps, backend, ratios={"B": 6})
    assert result["status"] == "feasible", result["message"]
    levels = {a["sku_id"]: a["level"] for a in result["assignments"]}
    assert levels == {"B": 1, "A": 2}
    check_inbound(result, [], caps)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
@pytest.mark.parametrize("boxes,append", [(10, True), (15, False)])
def test_in04_mixed_capacity_uses_min_pallet_capacity(env, backend, boxes, append):
    """A 40箱/托已有30箱，B 60箱/托：追加10箱恰好40可行，15箱会形成45箱不可追加。"""
    env.slots = {"C15-1-1", "C15-1-2"}
    stock = [item("A", 30, "C15-1-1")]
    caps = {("O", "A"): 40, ("O", "B"): 60}
    result = run(env, "slotting", stock, [item("B", boxes)], caps, backend)
    assert result["status"] == "feasible", result["message"]
    (a,) = result["assignments"]
    assert (a["slot_id"] == "C15-1-1") is append
    assert a["appended"] is append and a["mixed"] is append
    check_inbound(result, stock, caps)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in05_owner_isolation_existing_and_new(env, backend):
    env.slots = {"C15-1-1", "C15-2-1", "C15-1-2", "C15-2-2"}
    stock = [item("A", 10, "C15-1-1", owner="P")]
    caps = {("O", "A"): 40, ("P", "A"): 40}
    result = run(env, "slotting", stock, [item("A", 5, owner="O"), item("A", 5, owner="P", order="SO2")], caps, backend)
    assert result["status"] == "feasible", result["message"]
    slots = {a["owner_code"]: a["slot_id"] for a in result["assignments"]}
    assert slots["O"] not in {"C15-1-1", slots["P"]}
    check_inbound(result, stock, caps)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in06_special_locations_are_not_inbound_targets(env, backend):
    stock = [dict(item("A", 5), slot_id="E001", location_code="E001"),
             dict(item("A", 5), slot_id="WH0302djhw", location_code="WH0302djhw")]
    result = run(env, "slotting", stock, [item("A", 5)], {("O", "A"): 40}, backend)
    assert result["status"] == "feasible", result["message"]
    assert {a["slot_id"] for a in result["assignments"]} & {"E001", "WH0302djhw"} == set()
    assert sum(r.get("location_code") in {"E001", "WH0302djhw"} for r in result["remaining_inventory"]) == 2


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in07_distance_is_sum_of_one_way_legs_per_pallet(env, backend):
    result = run(env, "slotting", [], [item(boxes=120)], {("O", "A"): 40}, backend)
    assert result["status"] == "feasible", result["message"]
    assert len(result["legs"]) == 3 and len({a["slot_id"] for a in result["assignments"]}) == 3
    assert result["total_distance"] == pytest.approx(sum(leg(a["slot_id"]) for a in result["assignments"]))
    check_inbound(result, [], {("O", "A"): 40})


def test_in08_missing_pallet_capacity_stops_with_sku_list(env):
    result = run(env, "slotting", [], [item("X")], {("O", "X"): ""})
    assert result["status"] == "failed"
    assert result["message"] == '请先维护该sku主数据信息:[["X", "X名称"]]'
    assert not result.get("assignments")


def test_in08b_sku_absent_from_master_data_uses_same_prompt(env):
    result = run(env, "slotting", [], [item("X")], {("O", "A"): 40})
    assert result["status"] == "failed"
    assert result["message"].startswith("请先维护该sku主数据信息"), result["message"]


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in09_shortage_without_borrowing_fails_whole_run(env, backend):
    env.slots = {"C15-1-2", "C16-1-2"}
    result = run(env, "slotting", [], [item(boxes=80)], {("O", "A"): 40}, backend)
    assert result["status"] == "failed"
    assert result["assignments"] == [] and result["total_distance"] == 0
    assert result["remaining_inventory"] == []
    assert "货位信息管理" in result["message"]


@GAP_BORROW_FAIL
@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in10_shortage_with_borrowing_still_fails_whole_run(env, backend):
    env.slots = {"C15-1-2", "C16-1-5", "C16-2-5"}
    configure_borrowing([area(16, 1, 5)])
    result = run(env, "slotting", [], [item(boxes=120)], {("O", "A"): 40}, backend)
    assert result["status"] == "failed"
    assert result["assignments"] == [] and result["total_distance"] == 0
    assert "借用" in result["message"] and "范围" in result["message"]


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in11_borrowing_stays_within_authorized_range(env, backend):
    env.slots = {"C15-45-2", "C16-1-2", "C16-1-5"}
    configure_borrowing([area(16, 1, 5)])
    result = run(env, "slotting", [], [item(boxes=80)], {("O", "A"): 40}, backend)
    assert result["status"] == "feasible", result["message"]
    assert {a["slot_id"] for a in result["assignments"]} == {"C15-45-2", "C16-1-5"}, "本项目优先且不得越界借用更近的C16-1-2"
    assert all(a["project_name"] == OLD for a in result["assignments"])


@GAP_APPEND
@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in12_append_to_existing_multi_sku_pallet(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    stock = [item("A", 5, "C15-1-1"), item("B", 5, "C15-1-1")]
    caps = {("O", s): 40 for s in "ABC"}
    result = run(env, "slotting", stock, [item("C", 5)], caps, backend)
    assert result["status"] == "feasible", result["message"]
    assert [(a["slot_id"], a["appended"]) for a in result["assignments"]] == [("C15-1-1", True)]
    check_inbound(result, stock, caps)


@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in13_no_seventh_sku_on_existing_six_sku_pallet(env, backend):
    env.slots = {"C15-1-1", "C15-1-2"}
    stock = [item(s, 1, "C15-1-1") for s in "ABCDEF"]
    caps = {("O", s): 40 for s in "ABCDEFG"}
    result = run(env, "slotting", stock, [item("G", 1)], caps, backend)
    assert result["status"] == "feasible", result["message"]
    assert result["assignments"][0]["slot_id"] != "C15-1-1"
    check_inbound(result, stock, caps)


@GAP_SIX_SKU
@pytest.mark.parametrize("backend", INBOUND_BACKENDS)
def test_in14_new_mixed_pallet_has_at_most_six_skus(env, backend):
    env.slots = {"C15-1-1"} | {f"C15-{c}-2" for c in range(2, 9)}
    caps = {("O", s): 40 for s in "ABCDEFG"}
    result = run(env, "slotting", [], [item(s, 1) for s in "ABCDEFG"], caps, backend)
    assert result["status"] == "feasible", result["message"]
    check_inbound(result, [], caps)


# ---------------- 出库 ----------------

OUT_CAPS = {("O", "A"): 40, ("O", "B"): 60, ("P", "A"): 40}
OUT_STOCK = [
    item("A", 10, "C15-3-1", ts="2026-01-02"), item("A", 8, "C14-5-1", ts="2026-01-01"),
    item("A", 40, "C15-10-3", ts="2025-12-01"), item("A", 40, "C14-2-2", ts="2026-02-01"),
    item("B", 30, "C15-4-1"), item("B", 60, "C15-12-4", ts="2025-11-01"),
    item("A", 20, "C14-8-1", owner="P"), item("A", 40, "C16-1-2", project=NEW),
]
OUT_ORDERS = [item("A", 50, order="SO1"), item("B", 35, order="SO1"), item("A", 10, order="SO2"),
              item("A", 15, owner="P", order="SO3")]


def check_outbound(result, flag):
    """BR-06/07、6.2/6.4：单托容量（最小托含量）、货主/订单分趟、路线连续且距离可加。"""
    trips = defaultdict(list)
    for p in result["picks"]:
        trips[p["trip"]].append(p)
    for rows in trips.values():
        assert len({r["owner_code"] for r in rows}) == 1, "一趟内跨货主混载"
        assert len({r["project_name"] for r in rows}) == 1
        if flag == 0:
            assert len({r["order_no"] for r in rows}) == 1, "按单模式跨订单合拣"
        limit = min(OUT_CAPS[r["owner_code"], r["sku_id"]] for r in rows)
        assert sum(D(str(r["boxes"])) for r in rows) <= limit, "超过一托容量"
    legs = result["legs"]
    assert legs[0]["start"] == legs[-1]["end"] == "STAGING"
    assert all(a["end"] == b["start"] for a, b in zip(legs, legs[1:])), "路线不连续"
    assert result["total_distance"] == pytest.approx(sum(l["distance"] for l in legs))


@pytest.mark.parametrize("backend,algorithm", OUTBOUND_BACKENDS)
@pytest.mark.parametrize("flag", [0, 1])
def test_out01_fifo_selection_isolation_capacity_and_route(env, backend, algorithm, flag):
    result = run(env, "picking_path", OUT_STOCK, OUT_ORDERS, OUT_CAPS, backend, algorithm, storeBatchFlag=flag)
    assert result["status"] == "feasible", result["message"]
    assert result["storeBatchFlag"] == flag and result["shortages"] == []
    taken = defaultdict(D)
    for p in result["picks"]:
        taken[p["owner_code"], p["sku_id"], p["slot_id"]] += D(str(p["base_quantity"]))
    # 尾板按时间FIFO→整托按时间（较远较早的C15-10-3先于较近较新的C14-2-2）；不跨货主、不跨项目。
    assert dict(taken) == {("O", "A", "C14-5-1"): 8, ("O", "A", "C15-3-1"): 10, ("O", "A", "C15-10-3"): 40,
                           ("O", "A", "C14-2-2"): 2, ("O", "B", "C15-4-1"): 30, ("O", "B", "C15-12-4"): 5,
                           ("P", "A", "C14-8-1"): 15}
    by_order = defaultdict(D)
    for p in result["picks"]:
        by_order[p["order_no"], p["sku_id"]] += D(str(p["base_quantity"]))
    assert dict(by_order) == {("SO1", "A"): 50, ("SO1", "B"): 35, ("SO2", "A"): 10, ("SO3", "A"): 15}
    before = sum(D(r["base_quantity"]) for r in OUT_STOCK)
    after = sum(D(str(r["base_quantity"])) for r in result["remaining_inventory"])
    assert before - after == sum(taken.values()), "库存数量不守恒"
    check_outbound(result, flag)


@pytest.mark.parametrize("backend,algorithm", OUTBOUND_BACKENDS)
def test_out02_shortage_returns_fulfilled_part_with_structured_fields(env, backend, algorithm):
    result = run(env, "picking_path", OUT_STOCK, [item("B", 100, order="SO9")], OUT_CAPS, backend, algorithm, storeBatchFlag=1)
    assert result["status"] == "partial"
    assert sum(D(str(p["base_quantity"])) for p in result["picks"]) == 90
    (s,) = result["shortages"]
    assert {k: str(v) for k, v in s.items() if k != "project_name"} == dict(
        order_no="SO9", owner_code="O", sku_code="B", sku_name="B名称", requested_quantity="100",
        fulfilled_quantity="90", shortage_quantity="10", unit="瓶")
    check_outbound(result, 1)


def test_out03_store_batch_flag_defaults_and_validation(env):
    result = run(env, "picking_path", OUT_STOCK, OUT_ORDERS, OUT_CAPS)
    assert result["storeBatchFlag"] == 0, "接口省略storeBatchFlag时应按单"
    page = Path("apps/static/picking-path.html").read_text(encoding="utf-8")
    assert 'id="batch" type="checkbox" role="switch" checked' in page, "页面按批次开关应默认开启"
    assert "storeBatchFlag:$('batch').checked?1:0" in Path("apps/static/slotting.js").read_text(encoding="utf-8")
    for flag in (2, "1", True):
        assert run(env, "picking_path", OUT_STOCK, OUT_ORDERS, OUT_CAPS, storeBatchFlag=flag)["status"] == "failed"


def test_out04_per_order_rejects_order_with_two_owners(env):
    orders = [item("A", 5, order="SO1"), item("A", 5, owner="P", order="SO1")]
    result = run(env, "picking_path", OUT_STOCK, orders, OUT_CAPS, storeBatchFlag=0)
    assert result["status"] == "failed" and "同一货主" in result["message"]
    assert run(env, "picking_path", OUT_STOCK, orders, OUT_CAPS, storeBatchFlag=1)["status"] == "feasible"


def test_out05_wave_summary_merges_only_within_trip(env):
    stock = [item("A", 30, "C15-3-1")]
    orders = [item("A", 10, order="SO1"), item("A", 10, order="SO2")]
    wave = run(env, "picking_path", stock, orders, {("O", "A"): 40}, storeBatchFlag=1)
    assert [(r["trip"], r["base_quantity"], r["order_no"]) for r in wave["pick_summary"]] == [("1", "20", "SO1、SO2")]
    single = run(env, "picking_path", stock, orders, {("O", "A"): 40}, storeBatchFlag=0)
    assert sorted((r["order_no"], r["base_quantity"]) for r in single["pick_summary"]) == [("SO1", "10"), ("SO2", "10")]
    assert len({r["trip"] for r in single["pick_summary"]}) == 2


def test_out06_copt_without_license_never_claims_optimal(env):
    try:
        import coptpy
        coptpy.Envr().close()
        pytest.skip("本机有COPT许可证，此用例仅验证无许可证时的状态")
    except Exception:
        pass
    result = run(env, "picking_path", OUT_STOCK, OUT_ORDERS, OUT_CAPS, "copt", storeBatchFlag=1)
    assert result.get("optimality") != "optimal"
    assert result["status"] == "failed" or any("COPT" in w or "许可" in w for w in result["warnings"]), result


# ---------------- 结果保存与追溯 ----------------

def test_sys01_each_run_saved_separately_with_inputs_and_parameters(env):
    first = run(env, "slotting", [], [item(boxes=10)], {("O", "A"): 40})
    second = run(env, "slotting", [], [item(boxes=20)], {("O", "A"): 40})
    assert first["run_id"] != second["run_id"]
    for result, boxes in ((first, "10"), (second, "20")):
        folder = env.tmp / "runs" / result["run_id"]
        request = json.loads((folder / "input.json").read_text(encoding="utf-8"))
        assert D(request["orders"][0]["quantity"]) == D(boxes)
        assert request["effective_solver_config"]["backend"] == "heuristic"
        assert request["settings_scope"]["project_code"] == SCOPE["project_code"]
        assert result["status"] in {"feasible", "partial", "failed"} and result["finished_at"]
