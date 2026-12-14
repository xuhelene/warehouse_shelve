from copy import deepcopy
from decimal import Decimal
import pytest

from modules.picking_path.presentation import summarize_picks


def test_request_summary_preserves_sources_and_exact_totals():
    picks = [dict(warehouse_code="WH", project_name="项目", owner_code="O", sku_id="A", slot_id="S",
                  location_code="S", base_unit="瓶", conversion_ratio="8", base_quantity=str(q * 8), boxes=str(q),
                  order_no=order, trip=trip, timestamp=stamp)
             for q, order, trip, stamp in [(3, "SO1", 1, "2026-01-01"), (2, "SO2", 1, "2026-01-02"), (5, "SO2", 2, "2026-01-02")]]
    original = deepcopy(picks)
    summary = summarize_picks(picks, within_trip=False)
    assert len(summary) == 2
    assert Decimal(summary[0]["boxes"]) == 5
    assert Decimal(summary[0]["base_quantity"]) == 40
    assert summary[0]["order_no"] == "SO1、SO2"
    assert summary[0]["trip"] == "1"
    assert summary[0]["timestamp"] == "2026-01-01、2026-01-02"
    assert picks == original
    assert len(summarize_picks(picks, within_trip=True)) == 3
    assert len(summarize_picks(picks + [dict(picks[0], owner_code="P")], within_trip=False)) == 3


def test_fractional_boxes_are_not_rounded():
    row = dict(sku_id="A", slot_id="S", base_quantity="1", boxes="0.125")
    result = summarize_picks([row] * 3, within_trip=False)
    assert result[0]["boxes"] == "0.375"


@pytest.mark.parametrize("flag", [0, 1, None])
def test_saved_run_and_excel_share_summary(tmp_path, monkeypatch, flag):
    import json
    from io import BytesIO
    from openpyxl import load_workbook
    from apps import warehouse_service as service
    picks = [dict(owner_code="O", sku_id="A", slot_id="S", name="商品", base_quantity=str(q * 8),
                  base_unit="瓶", boxes=str(q), trip=trip, order_no=order)
             for q, trip, order in [(3, 1, "SO1"), (2, 1, "SO2"), (5, 2, "SO2")]]
    run_id = "a" * 32
    source = tmp_path / "result.json"
    data = dict(operation="picking_path", picks=picks)
    if flag is not None:
        data["storeBatchFlag"] = flag
    source.write_text(json.dumps(data), encoding="utf-8")
    original = source.read_bytes()
    monkeypatch.setattr(service, "runtime_path", lambda _: source)
    result = service.read_run(run_id)
    assert len(result["picks"]) == 3
    assert len(result["pick_summary"]) == (2 if flag == 1 else 3)
    sheet = load_workbook(BytesIO(service.download_result_excel(run_id).body)).active
    if flag == 1:
        assert sheet.max_row == 3
        assert sheet.cell(2, 10).value == 5
        assert sheet.cell(2, 1).value == "SO1、SO2"
        assert sheet.cell(2, 15).value == "1"
    else:
        assert sheet.max_row == 4
        assert [(r[0], r[14], r[9]) for r in list(sheet.values)[1:]] == [
            ("SO1", "1", 3), ("SO2", "1", 2), ("SO2", "2", 5)]
    assert source.read_bytes() == original


def test_summary_keeps_trip_and_route_order_instead_of_order_numbers():
    picks = [dict(order_no=order, trip=trip, slot_id=slot, sku_id="A", boxes="1", base_quantity="1")
             for order, trip, slot in [("SO10", 1, "Z"), ("SO2", 2, "Z"), ("SO1", 2, "A"), ("SO10", 10, "Z")]]
    for mode in (True, False):
        summary = summarize_picks(picks, within_trip=mode)
        assert [(r["order_no"], r["trip"], r["slot_id"]) for r in summary] == [
            (r["order_no"], str(r["trip"]), r["slot_id"]) for r in picks]


def test_per_order_trips_follow_first_appearance_in_upload():
    from time import monotonic
    from core.warehouse_layout import WarehouseLayout
    from solvers.warehouse_outbound_heuristic import solve
    from tools.generate_outbound_test_data import row

    layout = WarehouseLayout()
    stock = [row(qty=80)]
    orders = [row(qty=45, order="SO10"), row(qty=2, order="SO2"), row(qty=1, order="SO10")]
    for detail in stock + orders:
        for field in ("base_quantity", "conversion_ratio", "available_base_quantity"):
            detail[field] = Decimal(detail[field])
        detail["available_base"] = detail["available_base_quantity"]
    caps = {("O", "A"): Decimal(40)}
    result = solve(stock, orders, caps, layout, 0, monotonic() + 10)
    summary = summarize_picks(result["picks"], within_trip=True)
    assert [(r["order_no"], r["trip"]) for r in summary] == [
        ("SO10", "1"), ("SO10", "2"), ("SO2", "3")]


def test_summary_quantity_matches_boxes():
    row = dict(sku_id="A", slot_id="S", trip=1, base_quantity="96", boxes="12", quantity="12")
    result = summarize_picks([row, dict(row, base_quantity="24", boxes="3", quantity="3")], within_trip=False)
    assert (result[0]["base_quantity"], result[0]["boxes"], result[0]["quantity"]) == ("120", "15", "15")
