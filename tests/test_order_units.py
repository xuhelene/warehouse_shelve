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
    # 旧客户端传来的操作口径字段也不能覆盖订单口径。
    order.update(base_quantity="999", conversion_ratio="1", base_unit="错误")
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
    content = ("操作类型,操作时间,货品编码,货品名称,订单单位数量,订单单位,项目名称,实际操作数量,实际操作单位,主单位数量,转换率\n"
               "出库,2026-09-09,A,货品,0.5,件,老窖,invalid,invalid,invalid,invalid\n").encode()
    order = load_input("orders", content, "orders.csv", operation="出库")["rows"][0]
    normalize_order(order, [spec()])
    assert order["base_quantity"] == 4


def test_direct_request_cannot_bypass_sku_conversion():
    order = dict(sku_id="A", project_name="老窖", owner_name="货主", owner_code="O", warehouse_code="WH",
                 unit="件", quantity="0.5", base_quantity="999", conversion_ratio="1", base_unit="错误",
                 timestamp="2026-09-09", order_no="SO")
    _, orders, _ = prepare([], [order], [spec()], WarehouseLayout(), "slotting")
    assert orders[0]["base_quantity"] == 4
    assert orders[0]["boxes"] == Decimal("0.5")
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
