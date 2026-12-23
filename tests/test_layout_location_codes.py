from io import BytesIO
import json

import pandas as pd
import pytest
from openpyxl import load_workbook

from apps.warehouse_data import load_input
from core import location_catalog, warehouse_layout
from core.layout_builder import build_layout

AISLES = "data/template/layout_example.xlsx"


@pytest.fixture
def renamed(tmp_path, monkeypatch):
    """把示例仓库的编号换成另一种格式，返回新货架表内容。"""
    book = load_workbook("data/template/shelf_example.xlsx")
    sheet = book.active
    for row in range(3, sheet.max_row + 1):
        if sheet.cell(row, 23).value:
            sheet.cell(row, 6).value = "WZ/B2.{}.{}.{}".format(*(sheet.cell(row, c).value for c in (23, 24, 25)))
    stream = BytesIO()
    book.save(stream)
    document, _ = build_layout(BytesIO(stream.getvalue()), AISLES)
    path = tmp_path / "layout.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(warehouse_layout, "default_input_path", lambda _: path)
    return stream.getvalue()


def test_catalog_and_inventory_use_codes_from_layout(renamed):
    assert location_catalog.location_code("C16-45-5") == "WZ/B2.16.45.5"
    rows = location_catalog.parse_catalog(renamed)["rows"]
    assert len(rows) == 657 and {r["slot_id"] for r in rows} == warehouse_layout.WarehouseLayout().slots.keys()
    frame = pd.read_csv("data/slotting/existing_inventory.csv", dtype=str).head(1)
    frame["货位编码"] = "WZ/B2.16.45.5"
    result = load_input("inventory", frame.to_csv(index=False).encode(), "inventory.csv")
    assert result["rows"][0]["slot_id"] == "C16-45-5" and not result["warnings"]


def test_catalog_rejects_codes_of_another_warehouse(renamed):
    with open("data/货架.xlsx", "rb") as file, pytest.raises(ValueError, match="超出当前布局"):
        location_catalog.parse_catalog(file.read())


def test_layout_without_codes_keeps_original_format():
    assert location_catalog.location_code("C16-45-5") == "01406-03-C-16-05-045"
    assert location_catalog.location_code("E001") == "E001"
