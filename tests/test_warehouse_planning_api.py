import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps import warehouse_service as service
from core import sku_turnover
from test_warehouse_heuristic import row as base_row


def row(*args, **kwargs):
    return dict(base_row(*args, **kwargs), warehouse_code="WH01", project_name="老窖城配项目")


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings = {key: dict(backend="heuristic", time_limit_s=10, threads=8) for key in ("slotting", "picking_path")}
    monkeypatch.setattr(service, "read_settings", lambda: settings)
    monkeypatch.setattr(service, "runtime_path", lambda name: tmp_path / name)
    monkeypatch.setattr(sku_turnover, "read_latest", lambda: None)
    app = FastAPI()
    app.include_router(service.router)
    return TestClient(app)


def test_plan_save_read_result_and_input_validation(client):
    payload = dict(inventory=[row()], orders=[row(qty=15)],
                   specs=[dict(编码="A", 所属客户="O", 货品名称="A", 托含量="40")])
    result = client.post("/api/picking-path/plan", json=payload)
    assert result.status_code == 200
    data = result.json()
    assert data["status"] == "partial"
    assert data["shortages"][0]["shortage_quantity"] == "5"
    assert client.get("/api/warehouse/runs/" + data["run_id"]).json() == data
    from io import BytesIO
    from openpyxl import load_workbook

    page = client.get("/warehouse-results/" + data["run_id"])
    assert "下载 Excel 表格" in page.text
    assert "下载完整结果 JSON" not in page.text
    assert f'/api/warehouse/runs/{data["run_id"]}/excel' in page.text
    response = client.get("/api/warehouse/runs/" + data["run_id"] + "/excel")
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.content)).active
    assert sheet.title == "出库拣货明细"
    assert sheet.max_row == len(data["picks"]) + 1
    assert sheet.cell(1, 15).value == "送出口趟次"
    assert sheet.cell(2, 15).value == data["picks"][0]["trip"]
    assert "warehouse-result.js" in client.get("/warehouse-results/" + data["run_id"]).text
    assert client.get("/api/warehouse/runs/invalid").status_code == 404
    assert client.post("/api/slotting/plan", json={}).status_code == 422
    payload["storeBatchFlag"] = 2
    assert client.post("/api/picking-path/plan", json=payload).json()["status"] == "failed"


def test_inbound_plan_and_upload_specs(client):
    content = "编码,货品名称,所属客户,托含量\nA,A,O,40\n".encode()
    response = client.post("/api/warehouse/specs", files={"file": ("sku.csv", content, "text/csv")})
    assert response.status_code == 200
    specs = response.json()["rows"]
    response = client.post("/api/slotting/plan", json=dict(inventory=[], orders=[row(qty=40)], specs=specs))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "feasible"
    assert result["assignments"][0]["level"] == 5
    page = client.get("/warehouse-results/" + result["run_id"])
    assert "下载 Excel 表格" in page.text
    assert "下载完整结果 JSON" not in page.text
    assert f'/api/warehouse/runs/{result["run_id"]}/excel' in page.text
    assert "warehouse-result.js?v=" in page.text
    assert page.headers["cache-control"] == "no-cache"
    from io import BytesIO
    from openpyxl import load_workbook

    response = client.get("/api/warehouse/runs/" + result["run_id"] + "/excel")
    assert response.status_code == 200
    assert result["run_id"] + ".xlsx" in response.headers["content-disposition"]
    sheet = load_workbook(BytesIO(response.content)).active
    assert list(next(sheet.values)) == ["关联单号", "货主", "SKU", "名称", "货位", "层", "入库时间",
                                       "主单位数量", "主单位", "箱数", "尾板", "混托", "追加", "周转等级", "送出口趟次", "项目"]
    assert sheet.max_row == len(result["assignments"]) + 1
    assert sheet.cell(2, 3).value == "A"
    assert sheet.cell(2, 10).value == 40
    assert sheet.cell(2, 13).value == "否"
    assert sheet.cell(2, 15).value == "—"
    assert client.get("/api/warehouse/runs/invalid/excel").status_code == 404


def test_inputs_are_received_by_unified_router(client):
    inventory = client.get("/api/slotting/inputs/inventory/sample")
    outbound = client.get("/api/picking-path/inputs/orders/sample")
    inbound = client.get("/api/slotting/inputs/orders/sample")
    assert inventory.status_code == outbound.status_code == inbound.status_code == 200
    assert inventory.json()["count"] == 274
    assert all(r["operation"] == "入库" for r in inbound.json()["rows"])
    assert all(r["operation"] == "出库" for r in outbound.json()["rows"])
    assert client.get("/api/unknown/inputs/orders/sample").status_code == 404
    assert client.post("/api/slotting/inputs/orders", files={"file": ("bad.csv", b"bad\n1")}).status_code == 422


def test_platform_uses_same_post_and_refreshes_data_each_time(client, monkeypatch):
    snapshots = iter([[row(qty=10)], [row(qty=2)]])
    calls = []

    def inventory_get(request):
        calls.append("inventory")
        return next(snapshots)

    def sku_get(ids, request):
        calls.append(("specs", ids))
        assert request["inventory"][0]["base_quantity"] in {"10", "2"}
        return [dict(编码="A", 所属客户="O", 货品名称="A", 托含量="40")]

    monkeypatch.setattr(service, "get_inventory_snapshot", inventory_get)
    monkeypatch.setattr(service, "get_sku_master_data", sku_get)
    payload = dict(source="platform", orders=[row(qty=5)], inventory=[row(qty=999)])
    first = client.post("/api/picking-path/plan", json=payload).json()
    second = client.post("/api/picking-path/plan", json=payload).json()
    assert first["status"] == "feasible"
    assert second["status"] == "partial"
    assert second["shortages"][0]["shortage_quantity"] == "3"
    assert calls == ["inventory", ("specs", ["A"]), "inventory", ("specs", ["A"])]
    assert first["source"] == second["source"] == "platform"


def test_platform_not_configured_fails_without_file_fallback(client):
    result = client.post("/api/slotting/plan", json=dict(source="platform", orders=[row()])).json()
    assert result["status"] == "failed"
    assert "尚未联调" in result["message"]
    assert "assignments" not in result
