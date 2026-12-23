"""专属范围、三求解器约束及业务配置接口回归。"""
import json
from pathlib import Path
from time import monotonic

import pytest
from pydantic import ValidationError

from apps.warehouse_data import prepare
from core.business_settings import BusinessSettings, ShelfRule, apply_rules, read_settings, save_settings
from core.warehouse_layout import WarehouseLayout
from tools.generate_inbound_test_data import row
from test_inbound_copt import engine  # COPT 无许可时复用现有独立引擎适配器

# 7.2：SKU规格须提供主单位及箱装换算。
UNITS = dict(主单位="瓶", 转换前单位1="瓶", 转换比="1", 转换后单位1="箱")


def rule(kind="sku", code="A", rack=15, column=1, level=2, **extra):
    return dict(warehouse_code="WH", kind=kind, code=code, rack_start=rack, rack_end=rack,
                column_start=column, column_end=column, level_start=level, level_end=level, **extra)


CASE_DATA = json.loads((Path(__file__).resolve().parents[1] / "data/testing/business_rule_cases.json").read_text(encoding="utf-8"))
CASES = [(r["id"], r["rules"], r["sku"], r["owner"], r["warehouse"], set(r["expected_slots"])) for r in CASE_DATA]


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
@pytest.mark.parametrize("name,rules,sku,owner,warehouse,expected", CASES, ids=[c[0] for c in CASES])
def test_solver_ranges(engine, backend, name, rules, sku, owner, warehouse, expected):
    layout = WarehouseLayout()
    orders = [dict(row(sku=sku, qty="40", owner=owner), warehouse_code=warehouse)]
    stock, orders, caps = prepare([], orders, [dict(编码=sku, 货品名称=sku, 托含量="40", **UNITS)], layout, "slotting")
    layout.slots = {s: layout.slots[s] for s in ("C15-1-2", "C16-1-2")}
    apply_rules(layout, orders, BusinessSettings(rules=rules))
    assert layout.business_allowed[warehouse, owner, sku] == expected
    if backend == "heuristic":
        from solvers.warehouse_inbound_heuristic import solve
        result = solve(stock, orders, caps, layout, {}, monotonic() + 10)
    else:
        from solvers import warehouse_inbound_ortools, warehouse_inbound_copt
        solver = warehouse_inbound_copt if backend == "copt" else warehouse_inbound_ortools
        result = solver.solve(stock, orders, caps, layout, {}, dict(time_limit_s=10, threads=1, mip_gap=0))
    assert bool(result["assignments"]) == bool(expected)
    assert all(r["slot_id"] in expected for r in result["assignments"])
    assert len(result["unassigned"]) == (0 if expected else 1)


@pytest.mark.parametrize("backend", ["heuristic", "ortools", "copt"])
@pytest.mark.parametrize("occupied", [False, True])
def test_mixing_cannot_bypass_exclusive_sku(engine, backend, occupied):
    layout = WarehouseLayout()
    layout.slots = {"C15-1-1": layout.slots["C15-1-1"]}
    specs = [dict(编码=sku, 货品名称=sku, 托含量="40", **UNITS) for sku in ("A", "B")]
    stock, orders, caps = prepare([row(qty="1")] if occupied else [],
                                  [row("B", "1")] if occupied else [row("A", "1"), row("B", "1")],
                                  specs, layout, "slotting")
    apply_rules(layout, orders, BusinessSettings(rules=[rule(level=1)]))
    if backend == "heuristic":
        from solvers.warehouse_inbound_heuristic import solve
        result = solve(stock, orders, caps, layout, {}, monotonic() + 10)
    else:
        from solvers import warehouse_inbound_copt, warehouse_inbound_ortools
        solver = warehouse_inbound_copt if backend == "copt" else warehouse_inbound_ortools
        result = solver.solve(stock, orders, caps, layout, {}, dict(time_limit_s=10, threads=1, mip_gap=0))
    assert all(r["sku_id"] == "A" for r in result["assignments"])
    assert any(r["sku_id"] == "B" for r in result["unassigned"])
    assert result["remaining_inventory"][:len(stock)] == stock


@pytest.mark.parametrize("changes", [dict(rack_end=14), dict(column_start=0), dict(level_end=6),
                                         dict(column_start=20, column_end=22, level_start=1, level_end=2),
                                         dict(kind="other"), dict(code=" "), dict(rack_start=15.5)])
def test_invalid_ranges(changes):
    with pytest.raises(ValidationError):
        ShelfRule(**(rule() | changes))


def test_save_reload(tmp_path):
    path = tmp_path / "business.json"
    assert read_settings(path).rules == []
    assert read_settings(path).prefer_existing_tail is False
    path.write_text('{"rules": []}', encoding="utf-8")
    assert read_settings(path).prefer_existing_tail is False
    values = BusinessSettings(rules=[rule()], prefer_existing_tail=True)
    save_settings(values, path)
    assert read_settings(path) == values
    save_settings(BusinessSettings(), path)
    assert read_settings(path).rules == []


@pytest.mark.parametrize('method', ['PUT', 'POST'])
def test_api_and_owner_catalog(tmp_path, monkeypatch, method):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from apps import business_settings_api as api
    path = tmp_path / "business.json"
    monkeypatch.setattr(api, "read_settings", lambda: read_settings(path))
    monkeypatch.setattr(api, "save_settings", lambda values: save_settings(values, path))
    app = FastAPI(); app.include_router(api.router)
    from apps.settings_scope import get_scope
    app.dependency_overrides[get_scope] = lambda: dict(org_code="12", warehouse_code="WH01", project_code="12")
    client = TestClient(app)
    client.params = dict(org_code="12", warehouse_code="WH01")
    saved = rule() | dict(warehouse_code="WH01")
    assert client.get('/api/business-settings').json() == {"rules": [], "prefer_existing_tail": False}
    assert client.request(method, '/api/business-settings', json={"rules": [], "prefer_existing_tail": True}).status_code == 200
    assert client.get('/api/business-settings').json()["prefer_existing_tail"] is True
    assert client.request(method, '/api/business-settings', json={"prefer_existing_tail": "false"}).status_code == 422
    assert client.request(method, '/api/business-settings', json={"rules": [saved]}).status_code == 200
    assert client.get('/api/business-settings').json()["rules"] == [saved]
    assert client.request(method, '/api/business-settings', json={"rules": [saved | {"level_end": 0}]}).status_code == 422
    assert client.get('/api/business-settings').json()["rules"] == [saved]
    catalog = client.get('/api/business-settings/catalog')
    assert catalog.status_code == 200
    assert catalog.json()["skus"] and catalog.json()["owners"]
    assert catalog.json()["racks"] == ["C14", "C15", "C16"]


def test_planning_snapshot_and_conflict_reason(monkeypatch):
    from modules.slotting import planning_service
    import core.business_settings as settings
    monkeypatch.setattr(settings, 'read_settings', lambda: BusinessSettings(rules=[rule(), rule('owner', 'O', rack=16)]))
    layout = WarehouseLayout()
    stock, orders, caps = prepare([], [row(qty='40')], [dict(编码='A', 货品名称='A', 托含量='40', **UNITS)], layout, 'slotting')
    result = planning_service.plan(stock, orders, caps, layout, {}, dict(backend='heuristic', time_limit_s=10))
    assert result['status'] == 'partial'
    assert '交集' in result['unassigned'][0]['reason']
    assert len(result['business_settings']['rules']) == 2
