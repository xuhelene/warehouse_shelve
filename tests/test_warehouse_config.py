import pytest
from fastapi.testclient import TestClient

from apps.web_portal import app
from core import paths, warehouse_config

client = TestClient(app)
API = "/whshelve/api/warehouse"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "RUNTIME_ROOT", tmp_path)
    return tmp_path


def test_default_warehouse_options():
    result = client.get(API + "/config-options").json()
    assert {r["erpName"] for r in result["warehouses"]} == {"全部", "老窖城配项目", "泸州荆楚项目"}
    assert {(r["orgCode"], r["warehouseCode"], r["warehouseId"]) for r in result["warehouses"]} == {("12", "WH01", None)}
    assert result["selected"]["erpName"] == "老窖城配项目" and result["supportedOrgCodes"] == ["12"]


def test_previous_global_selection_only_names_default_warehouse(isolated):
    (isolated / "config").mkdir()
    (isolated / "config/warehouse_config.json").write_text(
        '{"orgCode":"88","orgName":"武汉组织","warehouseCode":"WH01","warehouseName":"武汉仓","warehouseId":null,'
        '"erpId":"泸州荆楚项目","erpName":"泸州荆楚项目"}', encoding="utf-8")
    result = client.get(API + "/config-options").json()
    assert all((r["orgName"], r["warehouseName"]) == ("武汉组织", "武汉仓") for r in result["warehouses"])
    assert result["supportedOrgCodes"] == ["88"] and result["selected"]["erpId"] == "泸州荆楚项目"
    assert warehouse_config.is_default_warehouse(dict(org_code="88", warehouse_code="WH01"))


def test_server_keeps_no_global_selection():
    for method, path in [("POST", "/selection"), ("PUT", "/config")]:
        assert client.request(method, API + path, json={}).status_code in {404, 405}


@pytest.mark.parametrize("path", ["/api/warehouse/locations", "/api/warehouse/owners", "/api/warehouse/specs", "/api/slotting/inputs/orders/sample",
                                  "/api/picking-path/inputs/inventory/sample", "/api/business-settings/catalog",
                                  "/warehouse-preview", "/api/settings", "/api/warehouse/locations/borrowing"])
def test_requests_must_name_the_warehouse(path):
    response = client.get("/whshelve" + path)
    assert response.status_code == 422 and "必须同时指定组织" in response.json()["detail"]


def test_plan_must_name_the_warehouse():
    for module in ("slotting", "picking-path"):
        response = client.post(f"/whshelve/api/{module}/plan", json=dict(inventory=[], orders=[{}]))
        assert response.status_code == 422 and "settings_scope" in response.json()["detail"]
