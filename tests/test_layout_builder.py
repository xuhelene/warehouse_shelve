from io import BytesIO

import pytest
from openpyxl import load_workbook

from core import warehouse_layout
from core.layout_builder import build_layout
from core.warehouse_layout import WarehouseLayout

SHELF, AISLES = "data/template/shelf_example.xlsx", "data/template/layout_example.xlsx"


def edited(path, *changes, delete=None):
    """changes: (工作表, 单元格, 值)；delete: (工作表, 行号)。"""
    book = load_workbook(path)
    for sheet, cell, value in changes:
        book[sheet][cell] = value
    if delete:
        book[delete[0]].delete_rows(delete[1])
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return stream


def test_example_reproduces_current_layout(monkeypatch):
    document, warnings = build_layout(SHELF, AISLES)
    current = WarehouseLayout()
    monkeypatch.setattr(warehouse_layout, "read_layout", lambda: document)
    built = WarehouseLayout()
    assert warnings == []
    assert built.slots.keys() == current.slots.keys()
    assert (len(built.nodes), len(document["aisles"])) == (94, 94)
    # 每个取货点只取一个代表货位，覆盖全部两两组合。
    points = list({s["node"]: k for k, s in current.slots.items()}.values()) + ["STAGING"]
    for i, a in enumerate(points):
        for b in points[i:]:
            assert built.leg(a, b)["distance"] == pytest.approx(current.leg(a, b)["distance"], abs=1e-9)
    for key, slot in current.slots.items():
        assert built.leg("STAGING", key)["distance"] == pytest.approx(current.leg("STAGING", key)["distance"], abs=1e-9)
        assert {k: built.slots[key][k] for k in ("rack", "column", "level")} == {k: slot[k] for k in ("rack", "column", "level")}
    drawn = [o["slot_id"] for o in document["visualization"]["objects"] if "slot_id" in o]
    assert sorted(drawn) == sorted(current.slots)


@pytest.mark.parametrize("changes,message", [
    ([("巷道", "B3", None)], "缺少“中心线x（米）”"),
    ([("巷道", "A4", "A1")], "巷道编号A1重复"),
    ([("货架排", "C3", 44)], "不在“货架排”的列范围内"),
    ([("货架排", "D3", "A9")], "“取货巷道”须为"),
    ([("货架排", "A4", 14)], "列范围与其他行重叠"),
    ([("货架排", "E5", "左")], "重叠"),
    ([("货架排", "I3", None)], "缺少“货架深度（米）”"),
    ([("货架排", "I3", 3)], "14排1—45列与15排1—45列重叠"),
    ([("层高", "C4", None)], "缺少“层高（米）”"),
    ([("层高", "B4", 1)], "重复"),
    ([("层高", "B7", 6)], "缺少14排第5层"),
    ([("横通道", "B4", 10)], "穿过第9列的底层货位"),
    ([("横通道", "B3", -9)], "不在巷道A1、A2的范围内"),
    ([("出入口", "C3", 9)], "无法垂直接入H1"),
    ([("出入口", "F3", "否")], "须且只能有一个默认口"),
    ([("货架排", "F5", 3)], "取货点超出巷道A2的范围"),
])
def test_invalid_aisle_book(changes, message):
    with pytest.raises(ValueError, match=message):
        build_layout(SHELF, edited(AISLES, *changes))


def test_unreachable_slots_are_listed():
    # 两条巷道都只能向里走，货物无法返回默认出口。
    book = edited(AISLES, ("巷道", "F3", "向里"), ("巷道", "F4", "向里"))
    with pytest.raises(ValueError, match="无法到达默认出口"):
        build_layout(SHELF, book)


def test_missing_cross_aisle_and_unsupported_features_warn():
    _, warnings = build_layout(SHELF, edited(AISLES, delete=("横通道", 4)))
    # 16排在最外侧，横通道不经过它，不提示。
    assert [w[:3] for w in warnings] == ["14排", "15排"] and all("第20—22列没有底层货位" in w for w in warnings)
    _, warnings = build_layout(SHELF, edited(AISLES, ("横通道", "F4", "向右")))
    assert warnings == ["包含单向通道：现有求解器仍按双向通行计算"]


def test_shelf_table_requires_rack_column_level():
    with pytest.raises(ValueError, match="缺少“排号”"):
        build_layout("data/货架.xlsx", AISLES)


def test_physical_size_comes_from_layout_book_only():
    # 货架表的有效宽度、有效高度是存放限值，改动后布局不变。
    book = load_workbook(SHELF)
    sheet = book.active
    for row in range(3, sheet.max_row + 1):
        if sheet.cell(row, 6).value:
            sheet.cell(row, 9).value = sheet.cell(row, 10).value = .5
    assert [sheet.cell(2, c).value for c in (9, 10)] == ["有效宽度（深度方向）（米）", "有效高度（米）"]
    stream = BytesIO()
    book.save(stream)
    assert build_layout(stream, AISLES) == build_layout(SHELF, AISLES)
    # 层高改动会改变上层货位的离地高度，并给出求解器限制提示。
    document, warnings = build_layout(SHELF, edited(AISLES, ("层高", "C3", 2)))
    boxes = {o["slot_id"]: o for o in document["visualization"]["objects"] if "slot_id" in o}
    assert boxes["C14-1-2"]["position"]["z"] == pytest.approx(2 + 1.7 / 2)
    assert boxes["C15-1-2"]["position"]["z"] == pytest.approx(1.7 + 1.7 / 2)
    assert len(warnings) == 1 and "层高不是1.7米" in warnings[0]


def test_column_number_can_increase_outward():
    book = edited(AISLES, ("货架排", "F5", 51.75), ("货架排", "H5", "向外递增"))
    document, _ = build_layout(SHELF, book)
    slots = {s["slot_id"]: s["node"] for s in document["slots"]}
    assert slots["C16-1-1"] == "2.3125:51.175" and slots["C16-45-1"] == "2.3125:0.575"
