from copy import deepcopy
from decimal import Decimal

from modules.picking_path.presentation import summarize_picks


def test_request_summary_preserves_sources_and_exact_totals():
    picks = [dict(warehouse_code="WH", project_name="项目", owner_code="O", sku_id="A", slot_id="S",
                  location_code="S", base_unit="瓶", conversion_ratio="8", base_quantity=str(q * 8), boxes=str(q),
                  order_no=order, trip=trip, timestamp=stamp)
             for q, order, trip, stamp in [(3, "SO1", 1, "2026-01-01"), (2, "SO2", 1, "2026-01-02"), (5, "SO2", 2, "2026-01-02")]]
    original = deepcopy(picks)
    summary = summarize_picks(picks, within_trip=False)
    assert len(summary) == 1
    assert Decimal(summary[0]["boxes"]) == 10
    assert Decimal(summary[0]["base_quantity"]) == 80
    assert summary[0]["order_no"] == "SO1、SO2"
    assert summary[0]["trip"] == "1、2"
    assert summary[0]["timestamp"] == "2026-01-01、2026-01-02"
    assert picks == original
    assert len(summarize_picks(picks, within_trip=True)) == 3
    assert len(summarize_picks(picks + [dict(picks[0], owner_code="P")], within_trip=False)) == 2


def test_fractional_boxes_are_not_rounded():
    row = dict(sku_id="A", slot_id="S", base_quantity="1", boxes="0.125")
    result = summarize_picks([row] * 3, within_trip=False)
    assert result[0]["boxes"] == "0.375"


def test_saved_run_and_excel_share_summary(tmp_path, monkeypatch):
    import json
    from io import BytesIO
    from openpyxl import load_workbook
    from apps import warehouse_service as service
    picks = [dict(owner_code="O", sku_id="A", slot_id="S", name="商品", base_quantity=str(q * 8),
                  base_unit="瓶", boxes=str(q), trip=trip, order_no=order)
             for q, trip, order in [(3, 1, "SO1"), (2, 1, "SO2"), (5, 2, "SO2")]]
    run_id = "a" * 32
    source = tmp_path / "result.json"
    source.write_text(json.dumps(dict(operation="picking_path", picks=picks)), encoding="utf-8")
    original = source.read_bytes()
    monkeypatch.setattr(service, "runtime_path", lambda _: source)
    result = service.read_run(run_id)
    assert len(result["picks"]) == 3 and len(result["pick_summary"]) == 1
    sheet = load_workbook(BytesIO(service.download_result_excel(run_id).body)).active
    assert sheet.max_row == 2
    assert sheet.cell(2, 10).value == 10
    assert sheet.cell(2, 1).value == "SO1、SO2"
    assert sheet.cell(2, 15).value == "1、2"
    assert source.read_bytes() == original
