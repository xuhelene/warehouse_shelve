"""HTTP 冒烟测试；仅对测试实例运行，会创建两次规划及结果文件。"""
import argparse
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8010/whshelve")
    parser.add_argument("--solvers", action="store_true", help="Also verify installed OR-Tools backends inside the application environment")
    args = parser.parse_args()

    def call(path, payload=None, method=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(args.url.rstrip("/") + path, data=data, method=method,
                          headers={"Content-Type": "application/json"} if data else {})
        with urlopen(request, timeout=90) as response:
            assert response.status == 200, path
            content = response.read()
            return json.loads(content) if "application/json" in response.headers.get("Content-Type", "") else content

    for path in ["/", "/modules/slotting", "/modules/picking-path", "/modules/relocation", "/settings",
                 "/static/warehouse-preview.js", "/openapi.json"]:
        call(path)
    assert b'/modules/relocation' in call("/")
    assert b'data-module="relocation"' in call("/settings")
    for name in ("inventory", "inbound", "outbound"):
        assert call("/templates/" + name).startswith(b"PK")
    print("PASS visible relocation entries and three input templates")
    options = call("/api/warehouse/config-options")
    query = "?" + urlencode(dict(org_code=options["selected"]["orgCode"],
                                 warehouse_code=options["selected"]["warehouseCode"],
                                 project_code=options["selected"]["erpId"]))
    for path in ("/api/settings", "/api/business-settings", "/api/sku-turnover", "/warehouse-preview",
                 "/api/sku-turnover/settings", "/api/warehouse/locations/borrowing", "/api/warehouse/locations"):
        call(path + query)
    print("PASS pages and settings of the selected warehouse")
    owners = call("/api/warehouse/owners" + query)["rows"]
    owner = next(row for row in owners if row["project_name"] == options["selected"]["erpName"])
    settings = call("/api/settings" + query)
    assert all(settings[key]["backend"] == "heuristic" for key in ("slotting", "picking_path")), "Use a fresh heuristic test instance"
    for key in ("slotting", "picking_path"):
        call("/api/settings/" + key + query, {**settings[key], "threads": 2}, method="POST")
    assert all(call("/api/settings" + query)[key]["threads"] == 2 for key in ("slotting", "picking_path"))
    bounds = dict(rack_start=14, rack_end=16, column_start=1, column_end=45, level_start=1, level_end=5)
    configurations = {
        "/api/business-settings": dict(rules=[dict(warehouse_code=owner["warehouse_code"], kind="owner", code=owner["code"], **bounds)], prefer_existing_tail=False),
        "/api/sku-turnover/settings": dict(enabled=False, source="history"),
        "/api/warehouse/locations/borrowing": dict(enabled=False, ranges=[bounds]),
    }
    for path, values in configurations.items():
        assert call(path + query, values, method="POST") == values
        saved = call(path + query)
        assert all(saved[key] == value for key, value in values.items()), path
    print("PASS POST save and reload for algorithm, business, turnover and borrowing settings")
    for module in ("slotting", "picking-path"):
        for kind in ("inventory", "orders"):
            assert call(f"/api/{module}/inputs/{kind}/sample" + query)["count"] > 0
    row = dict(sku_id=owner["sku_id"], name=owner["sku_name"], owner_code=owner["code"],
               owner_name=owner["name"], warehouse_code=owner["warehouse_code"],
               project_name=owner["project_name"], project_code=owner["project_code"],
               timestamp="2026-01-01", order_no="SO", base_quantity="10", base_unit="瓶",
               conversion_ratio="1", quantity="10", unit="箱", slot_id="C15-1-1",
               staging=False, available_base_quantity="10")
    specs = [{"编码": owner["sku_id"], "货主id": owner["code"], "货品名称": owner["sku_name"],
              "托含量": "40", "主单位": "瓶", "转换前单位1": "瓶", "转换比": "1", "转换后单位1": "箱"}]
    for module, inventory in [("slotting", []), ("picking-path", [row])]:
        result = call(f"/api/{module}/plan", dict(
            settings_scope=dict(org_code=options["selected"]["orgCode"], warehouse_code=options["selected"]["warehouseCode"],
                                project_code=options["selected"]["erpId"]), inventory=inventory, orders=[row], specs=specs))
        assert result["status"] == "feasible", result
        assert call("/api/warehouse/runs/" + result["run_id"]) == result
        call("/warehouse-results/" + result["run_id"])
        assert call("/api/warehouse/runs/" + result["run_id"] + "/excel").startswith(b"PK")
        print(f"PASS {module}: {result['run_id']}")
    print("PASS pages, static assets, sample data, heuristic planning, saved results")
    if args.solvers:
        from decimal import Decimal as D
        from core.warehouse_layout import WarehouseLayout
        from solvers import warehouse_inbound_ortools, warehouse_outbound_ortools
        item = dict(order_no="SO", warehouse_code="WH01", project_name="P", owner_code="O", sku_id="A",
                    base_unit="瓶", conversion_ratio=D(1), timestamp="2026-01-01T00:00:00", unit="箱")
        caps, config = {("O", "A"): D(10)}, dict(time_limit_s=5, threads=1)
        inbound = warehouse_inbound_ortools.solve([], [dict(item, base_quantity=D(10), boxes=D(10))], caps,
                                                  WarehouseLayout(), {}, config)
        assert len(inbound["assignments"]) == 1 and not inbound["unassigned"], inbound
        stock = [dict(item, slot_id="C15-1-2", base_quantity=D(15), available_base=D(15))]
        outbound = warehouse_outbound_ortools.solve(stock, [dict(item, base_quantity=D(15))], caps,
                                                    WarehouseLayout(), 0, config)
        assert not outbound["shortages"] and len(outbound["trips"]) == 2, outbound
        print("PASS OR-Tools slotting and picking backends")


if __name__ == "__main__":
    main()
