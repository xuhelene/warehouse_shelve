from decimal import Decimal

import pytest

from apps.warehouse_data import load_input, normalize_order, prepare
from core.warehouse_layout import WarehouseLayout


@pytest.fixture(autouse=True)
def synthetic_owner(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name="货主", aliases=[]))


def spec(project="老窖", factor="8"):
    return {"编码": "A", "所属项目": project, "所属客户": "货主", "主单位": "瓶",
            "转换前单位1": "瓶", "转换比": "1", "转换后单位1": "瓶",
            "转换前单位2": "瓶", "转换比.1": factor, "转换后单位2": "件", "托含量": "28"}


@pytest.mark.parametrize("operation", ["入库", "出库"])
def test_orders_need_no_operation_quantity_or_units(operation):
    content = ("操作类型,操作时间,货品编码,货品名称,订单单位数量,订单单位,项目名称,货主名称,货主编码,仓库编码,关联单号\n"
               f"{operation},2026-09-09,A,货品,0.5,件,老窖,货主,O,WH,SO\n").encode()
    order = load_input("orders", content, "orders.csv", operation=operation)["rows"][0]
    assert order["quantity"] == "0.5"
    assert "base_quantity" not in order
    _, orders, capacities = prepare([], [order], [spec(), spec("泸州", "1")], WarehouseLayout(), "slotting")
    assert orders[0]["base_quantity"] == Decimal(4)
    assert orders[0]["conversion_ratio"] == Decimal(8)
    assert orders[0]["boxes"] == Decimal("0.5")
    assert capacities["O", "A"] == 28


@pytest.mark.parametrize("unit,quantity,expected", [("件", "0.5", "4"), ("箱", "0.5", "4"), ("瓶", "3", "3")])
def test_order_unit_conversion(unit, quantity, expected):
    order = dict(sku_id="A", project_name="老窖", owner_name="货主", unit=unit, quantity=quantity)
    normalize_order(order, [spec()])
    assert order["base_quantity"] == Decimal(expected)
    assert order["conversion_ratio"] == 8


@pytest.mark.parametrize("quantity", [0, "0", "0.000", "-0", "0e3"])
def test_zero_order_quantity_is_rejected_before_sku_lookup(quantity):
    with pytest.raises(ValueError, match="A订单单位数量必须大于 0"):
        normalize_order(dict(sku_id="A", unit="件", quantity=quantity), [])


def test_small_positive_order_quantity_is_preserved():
    order = dict(sku_id="A", unit="件", quantity="0.0001")
    normalize_order(order, [spec()])
    assert order["base_quantity"] == Decimal("0.0008")


def test_missing_or_conflicting_conversion_is_explicit():
    order = dict(sku_id="A", project_name="老窖", owner_name="货主", unit="件", quantity="1")
    with pytest.raises(ValueError, match="缺少唯一有效"):
        normalize_order(order, [])
    with pytest.raises(ValueError, match="缺少唯一有效"):
        normalize_order(order, [spec(), spec(factor="6")])
    with pytest.raises(ValueError, match="缺少唯一有效"):
        normalize_order(dict(order, project_name="其他项目"), [spec()])


def test_owner_alias_requires_unique_project_sku_conversion():
    order = dict(sku_id="A", project_name="老窖", owner_name="城配-国窖", unit="件", quantity="105")
    normalize_order(order, [spec(factor="6"), dict(spec(factor="6"), 所属客户="另一公司")])
    assert order["base_quantity"] == 630
    assert order["conversion_ratio"] == 6
    with pytest.raises(ValueError, match="缺少唯一有效"):
        normalize_order(order, [spec(factor="6"), dict(spec(factor="8"), 所属客户="另一公司")])


def test_operation_columns_are_ignored_even_if_invalid():
    content = ("操作类型,操作时间,货品编码,货品名称,订单单位数量,订单单位,项目名称,实际操作数量,实际操作单位,货主编码\n"
               "出库,2026-09-09,A,货品,0.5,件,老窖,invalid,invalid,O\n").encode()
    order = load_input("orders", content, "orders.csv", operation="出库")["rows"][0]
    normalize_order(order, [spec()])
    assert order["base_quantity"] == 4


def test_direct_request_cannot_bypass_sku_conversion():
    order = dict(sku_id="A", project_name="老窖", owner_name="货主", owner_code="O", warehouse_code="WH",
                 unit="件", quantity="0.5", base_quantity="4", conversion_ratio="8", base_unit="瓶",
                 timestamp="2026-09-09", order_no="SO")
    _, orders, _ = prepare([], [order], [spec()], WarehouseLayout(), "slotting")
    assert orders[0]["base_quantity"] == 4
    assert orders[0]["boxes"] == Decimal("0.5")
    with pytest.raises(ValueError, match="转换率与SKU规格不一致"):
        prepare([], [dict(order, conversion_ratio="1")], [spec()], WarehouseLayout(), "slotting")
    with pytest.raises(ValueError, match="主单位数量与订单单位数量不一致"):
        prepare([], [dict(order, base_quantity="999")], [spec()], WarehouseLayout(), "slotting")
    with pytest.raises(ValueError, match="主单位与SKU规格不一致"):
        prepare([], [dict(order, base_unit="错误")], [spec()], WarehouseLayout(), "slotting")
    with pytest.raises(ValueError, match="订单单位数量"):
        prepare([], [dict(order, quantity=None)], [spec()], WarehouseLayout(), "slotting")


def test_turnover_uses_order_quantity_and_sku_conversion(monkeypatch):
    from apps import warehouse_data
    from core.sku_turnover import calculate
    monkeypatch.setattr(warehouse_data, "load_specs", lambda: {"rows": [spec()]})
    content = ("操作类型,操作时间,仓库编码,货主编码,货品编码,项目名称,货主名称,订单单位数量,订单单位,主单位数量,转换率\n"
               "入库,2026-09-09,WH,O,A,老窖,货主,0.5,件,999,1\n"
               "出库,2026-09-09,WH,O,A,老窖,货主,2,瓶,999,1\n").encode()
    result = calculate(content, "orders.csv", None)
    assert Decimal(result["rows"][0]["movement_boxes"]) == Decimal("0.75")
    assert Decimal(result["rows"][0]["outbound_boxes"]) == Decimal("0.25")


@pytest.mark.parametrize("quantity,consistent", [("0.167", True), ("0.165", True),
                                                ("0.164", False), ("0.175", False)])
def test_rounding_compares_in_order_units_and_preserves_exact_base(quantity, consistent):
    order = dict(sku_id="A", unit="箱", quantity=quantity, base_quantity="1",
                 conversion_ratio="6", base_unit="瓶")
    if not consistent:
        with pytest.raises(ValueError, match="主单位数量与订单单位数量不一致"):
            normalize_order(order, [spec(factor="6")])
    else:
        normalize_order(order, [spec(factor="6")])
        assert order["quantity"] == quantity
        assert order["base_quantity"] == 1
        assert order["conversion_ratio"] == 6


@pytest.mark.parametrize("unit,ratio", [("箱", "6"), ("件", "6"), ("瓶", "1")])
def test_supplied_ratio_matches_selected_order_unit(unit, ratio):
    order = dict(sku_id="A", unit=unit, quantity="1", conversion_ratio=ratio)
    normalize_order(order, [spec(factor="6")])
    assert order["base_quantity"] == Decimal(ratio)
    # 求解器的内部容量和箱数计算仍统一使用每箱主单位数量。
    assert order["conversion_ratio"] == 6


@pytest.mark.parametrize("unit", [None, "", "  ", "临时单位"])
def test_order_unit_cannot_be_inferred(unit):
    with pytest.raises(ValueError, match="订单单位|订单单位不能为空|缺少唯一有效"):
        normalize_order(dict(sku_id="A", quantity="1", unit=unit), [spec()])


@pytest.mark.parametrize("extension", ["csv", "xlsx"])
@pytest.mark.parametrize("operation", ["入库", "出库"])
@pytest.mark.parametrize("field,value", [("主单位数量", "NaN"), ("主单位数量", "-1"),
    ("主单位数量", "Infinity"), ("主单位数量", "bad"), ("转换率", "NaN"),
    ("转换率", "-1"), ("转换率", "Infinity"), ("转换率", "bad"), ("转换率", "0")])
def test_upload_rejects_explicit_invalid_optional_numbers(extension, operation, field, value):
    from io import BytesIO
    import pandas as pd
    row = dict(操作类型=operation, 操作时间="2026-09-09", 货品编码="A", 货品名称="货品",
               订单单位数量="0.167", 订单单位="箱", 项目名称="老窖", 主单位数量="1", 转换率="6")
    row[field] = value
    frame = pd.DataFrame([row])
    stream = BytesIO()
    if extension == "xlsx":
        frame.to_excel(stream, index=False)
    else:
        stream.write(frame.to_csv(index=False).encode())
    with pytest.raises(ValueError, match=field + "数值无效"):
        load_input("orders", stream.getvalue(), "orders." + extension, operation=operation)


@pytest.mark.parametrize("extension", ["csv", "xlsx"])
def test_uploaded_optional_numbers_reach_sku_consistency_check(extension):
    from io import BytesIO
    import pandas as pd
    frame = pd.DataFrame([dict(操作类型="入库", 操作时间="2026-09-09", 货品编码="A", 货品名称="货品",
        订单单位数量="0.167", 订单单位="箱", 项目名称="老窖", 主单位数量="1", 主单位="瓶", 转换率="6", 货主编码="O")])
    stream = BytesIO()
    if extension == "xlsx":
        frame.to_excel(stream, index=False)
    else:
        stream.write(frame.to_csv(index=False).encode())
    order = load_input("orders", stream.getvalue(), "orders." + extension)["rows"][0]
    assert order["base_quantity"] == "1" and order["conversion_ratio"] == "6"
    normalize_order(order, [spec(factor="6")])
    assert order["base_quantity"] == 1
    with pytest.raises(ValueError, match="转换率与SKU规格不一致"):
        normalize_order(dict(order, conversion_ratio="1"), [spec(factor="6")])


@pytest.mark.parametrize("whitespace", [" ", "\t", "\u3000", "\u00a0"])
def test_direct_order_and_inventory_strip_text_without_losing_identity(whitespace):
    from copy import deepcopy
    inventory = dict(sku_id="001A 02", owner_code="O", warehouse_code="WH", project_name="老窖",
        owner_name="货主", order_no="SO", slot_id="C15-1-1", unit="件", base_unit="瓶",
        timestamp="2026-09-09", base_quantity="8", conversion_ratio="8", quantity="1", staging=False)
    order = dict(inventory)
    for record in (inventory, order):
        for key, value in record.items():
            if isinstance(value, str):
                record[key] = whitespace + value + whitespace
    original = deepcopy((inventory, order))
    specs = [dict(spec(), 编码="001A 02")]
    stock, orders, caps = prepare([inventory], [order], specs, WarehouseLayout(), "slotting")
    assert (inventory, order) == original
    assert stock[0]["sku_id"] == orders[0]["sku_id"] == "001A 02"
    assert stock[0]["owner_code"] == orders[0]["owner_code"] == "O"
    assert orders[0]["base_quantity"] == 8
    assert caps["O", "001A 02"] == 28
    normalize_order(order, specs)
    assert order["sku_id"] == "001A 02"


def test_missing_spec_is_a_distinct_error_type(monkeypatch):
    # R-06：主数据提示按异常类型识别，不依赖报错文本。
    from apps import warehouse_data
    order = dict(sku_id="A", quantity="1", unit="件", project_name="老窖", owner_code="O", warehouse_code="WH")
    with pytest.raises(warehouse_data.MissingSpecError):
        normalize_order(dict(order, sku_id="B"), [spec()])
    with pytest.raises(ValueError) as error:
        normalize_order(dict(order, unit="托"), [spec()])  # 有规格但没有该单位换算
    assert type(error.value) is ValueError
    original = ValueError.__init__
    monkeypatch.setattr(warehouse_data.MissingSpecError, "__init__", lambda self, *a: original(self, "改写后的报错"))
    with pytest.raises(ValueError, match="请先维护该sku主数据信息"):
        prepare([], [dict(order, sku_id="B", name="货品B")], [spec()], WarehouseLayout(), "slotting")
