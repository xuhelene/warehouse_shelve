"""跨项目配置、原项目优先、占用隔离和关闭后的库存生命周期。"""
from copy import deepcopy
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps import warehouse_service as service
from core import business_settings, location_borrowing as borrowing, location_catalog, settings_scope, sku_turnover
from core.location_borrowing import BorrowingSettings
from tests.test_inbound_copt import engine
from tests.test_project_locations import OLD, NEW, item


SCOPE = dict(org_code="12", warehouse_code="WH01", project_code="12")


def area(rack=16, column=1, level=5):
    return dict(rack_start=rack, rack_end=rack, column_start=column, column_end=column,
                level_start=level, level_end=level)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name="O", aliases=[]))
    monkeypatch.setattr(settings_scope, "runtime_path", lambda relative: tmp_path / relative)
    monkeypatch.setattr(settings_scope, "migrate_legacy", lambda: None)
    monkeypatch.setattr(business_settings, "read_settings", lambda: business_settings.BusinessSettings())
    monkeypatch.setattr(sku_turnover, "read_settings", lambda: sku_turnover.TurnoverSettings(enabled=False))
    rows = [r for r in location_catalog.read_catalog()["rows"]
            if r["slot_id"] in {"C15-45-2", "C16-1-5", "C16-2-5", "C15-45-1", "C16-1-1"}]
    rows += [{**r, "warehouse_code": "WH02"} for r in rows]
    monkeypatch.setattr(location_catalog, "read_catalog", lambda: dict(rows=rows))
    monkeypatch.setattr(borrowing, "read_catalog", lambda: dict(rows=rows))
    # 使用同一建模实现验证COPT入口，避免测试依赖本机许可证和持久工作线程。
    from solvers import warehouse_inbound_copt, warehouse_inbound_runtime
    from modules.slotting.inbound_objectives import ExactDistanceCache
    monkeypatch.setattr(warehouse_inbound_runtime, "solve",
                        lambda *args: warehouse_inbound_copt.solve(*args, distance_cache=ExactDistanceCache()))
    return tmp_path


def configure(enabled=True, ranges=None):
    with settings_scope.use_scope(SCOPE):
        return borrowing.save_settings(BorrowingSettings(enabled=enabled, ranges=ranges or [area()]), SCOPE)


def run(tmp_path, backend="heuristic", quantity=40, inventory=None, operation="slotting"):
    payload = dict(settings_scope=SCOPE, inventory=inventory or [], orders=[item(qty=str(quantity))],
                   specs=[dict(编码="A", 货品名称="A", 托含量="40", 主单位="瓶",
                               转换前单位1="瓶", 转换比="1", 转换后单位1="箱")])
    original = deepcopy(payload)
    config = {k: dict(backend=backend, time_limit_s=10, threads=1, mip_gap=0)
              for k in ("slotting", "picking_path")}
    result = service.plan(operation, payload, output_root=tmp_path / "runs", settings=config)
    assert payload == original
    saved = json.loads((tmp_path / "runs" / result["run_id"] / "result.json").read_text(encoding="utf-8"))
    assert saved == result
    return result


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
@pytest.mark.parametrize("quantity,expected", [(40, {"C15-45-2"}), (80, {"C15-45-2", "C16-1-5"})])
def test_native_before_preferred_and_nearer_borrowed(isolated, engine, backend, quantity, expected):
    configure()
    result = run(isolated, backend, quantity)
    assert result["status"] == "feasible", result["message"]
    assert {r["slot_id"] for r in result["assignments"]} == expected
    assert all(r["project_name"] == OLD for r in result["assignments"] + result["remaining_inventory"])
    assert all(r["project_code"] == "ZWLWH-XM009" for r in result["assignments"])
    if backend != "heuristic":
        assert [s["name"] for s in result["solver_stages"]] == ["quantity", "project", "preference", "distance"]
        assert result["optimality"] == "optimal"
    snapshot = json.loads((isolated / "runs" / result["run_id"] / "input.json").read_text(encoding="utf-8"))
    assert snapshot["location_borrowing"]["enabled"]


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
def test_disabled_shortage_fails_whole_run(isolated, engine, backend):
    result = run(isolated, backend, 80)
    assert result["status"] == "failed", result["message"]
    assert result["assignments"] == result["remaining_inventory"] == result["legs"] == []
    assert result["total_distance"] == 0
    assert result["message"] == "入库失败：货位不足或存放条件不满足，请调整货位或借用范围后重试。"
    assert all("现有占用、容量" in row["reason"] for row in result["unassigned"])
    assert all("设置页面" in row["reason"] and "货位信息管理" in row["reason"] for row in result["unassigned"])
    assert sum(float(r["base_quantity"]) for r in result["unassigned"]) == 80


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
def test_cannot_use_unselected_foreign_slots(isolated, engine, backend):
    configure()
    result = run(isolated, backend, 120)
    assert result["status"] == "failed", result["message"]
    assert result["assignments"] == result["legs"] == result["remaining_inventory"] == []
    assert result["total_distance"] == 0
    assert "借用范围" in result["message"]
    assert sum(float(r["base_quantity"]) for r in result["unassigned"]) == 120


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
@pytest.mark.parametrize("slot", ["C16-1-1", "C15-45-1"])
def test_other_project_stock_blocks_even_same_owner_sku_tail(isolated, engine, backend, slot):
    configure(ranges=[area(level=1)])
    # 禁用另一空的一层货位，强制验证占用货位不能追加，二层仍可回退。
    business = business_settings.BusinessSettings(rules=[dict(warehouse_code="WH01", kind="sku", code="A",
        **area(rack=int(slot[1:3]), column=int(slot.split('-')[1]), level=1))])
    from unittest.mock import patch
    stock = [item(NEW, slot, "1")]
    with patch.object(business_settings, "read_settings", lambda: business):
        result = run(isolated, backend, 1, stock)
    assert not result["assignments"]
    assert result["remaining_inventory"] == stock


def test_existing_borrowed_inventory_survives_closing_and_can_pick(isolated):
    configure()
    inbound = run(isolated, quantity=80)
    assert inbound["status"] == "feasible"
    configure(False)
    stock = inbound["remaining_inventory"]
    for row in stock:
        row["available_base_quantity"] = row["base_quantity"]
    # 后续入库仅使用原项目货位，保留范围外借用库存的数量与项目。
    next_inbound = run(isolated, quantity=1, inventory=stock)
    assert next_inbound["status"] == "feasible", next_inbound["message"]  # 原项目一层仍空，可接收尾板
    borrowed = [r for r in next_inbound["remaining_inventory"] if r["slot_id"] == "C16-1-5"]
    assert len(borrowed) == 1 and borrowed[0]["project_name"] == OLD
    result = run(isolated, quantity=80, inventory=stock, operation="picking_path")
    assert result["status"] == "feasible", result["message"]
    assert {r["slot_id"] for r in result["picks"]} == {"C15-45-2", "C16-1-5"}
    assert all(r["project_name"] == OLD for r in result["picks"])
    assert not result["shortages"]


def test_existing_mixed_project_inventory_rejected(isolated):
    result = run(isolated, inventory=[item(OLD, "C16-1-1"), item(NEW, "C16-1-1")])
    assert result["status"] == "failed"
    assert "不同项目" in result["message"]


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
def test_borrowing_does_not_bypass_sku_reserved_ranges(isolated, engine, backend, monkeypatch):
    configure()
    rules = business_settings.BusinessSettings(rules=[dict(warehouse_code="WH01", kind="sku", code="B", **area())])
    monkeypatch.setattr(business_settings, "read_settings", lambda: rules)
    result = run(isolated, backend, 40, [item(OLD, "C15-45-2", "40")])
    assert result["status"] == "failed", result["message"]
    assert result["assignments"] == []


@pytest.mark.parametrize('method', ['PUT', 'POST'])
def test_api_isolation_persistence_and_invalid_save_keeps_previous(isolated, method):
    app = FastAPI(); app.include_router(service.router)
    client = TestClient(app)
    url = "/api/warehouse/locations/borrowing"
    assert client.get(url, params=SCOPE).json()["enabled"] is False
    values = dict(enabled=True, ranges=[area(), area(column=2)])
    assert client.request(method, url, params=SCOPE, json=values).json() == values
    data = client.get(url, params=SCOPE).json()
    assert data["project_name"] == OLD and data["ranges"] == values["ranges"]
    assert {r["project_name"] for r in data["locations"]} == {NEW}
    assert client.get(url, params=SCOPE | dict(project_code=NEW)).json()["enabled"] is False
    for scope in [SCOPE | dict(org_code="other"), SCOPE | dict(warehouse_code="WH02")]:
        response = client.get(url, params=scope)  # 其他仓库不能套用本仓库的布局
        assert response.status_code == 422 and "尚未导入布局" in response.json()["detail"]
    for invalid in [dict(enabled=True, ranges=[]), dict(enabled=True, ranges=[area(rack=15)]),
                    dict(enabled=True, ranges=[area() | dict(level_start=6)]),
                    dict(enabled=True, ranges=[area() | dict(column_start=20, column_end=22, level_start=1, level_end=2)]),
                    dict(enabled="false", ranges=[]), dict(enabled=True, ranges=[area() | dict(rack_start=15.5)])]:
        assert client.request(method, url, params=SCOPE, json=invalid).status_code == 422
        assert client.get(url, params=SCOPE).json()["ranges"] == values["ranges"]
    assert client.get(url, params=SCOPE | dict(project_code="ALL")).status_code == 422
