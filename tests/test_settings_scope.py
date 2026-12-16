"""三个设置页签的组合隔离、旧数据归属与规划快照。"""
import json
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import settings_scope as scope
from core.algorithm_settings import SettingsDocument, SolverSettings, read_settings, save_settings
from core.business_settings import BusinessSettings
from core import business_settings, sku_turnover


CURRENT = dict(org_code="12", warehouse_code="WH01", project_code="12")
# 转换率为1，主单位与订单单位两种统计口径结果相同；本文件只验证配置组合隔离。
HISTORY = ('操作类型,操作时间,仓库编码,货主编码,货品编码,主单位数量,转换率,订单单位数量,订单单位,项目名称\n'
           '入库,2026-11-01,WH01,O,A,40,1,40,箱,老窖城配项目\n'
           '出库,2026-11-01,WH02,O,B,20,1,20,箱,老窖城配项目\n').encode('utf-8-sig')
SPECS = [dict(编码=sku, 货品名称=sku, 托含量='40', 主单位='瓶', 转换前单位1='瓶', 转换比='1', 转换后单位1='箱')
         for sku in ('A', 'B')]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(scope, "runtime_path", lambda relative: tmp_path / relative)
    monkeypatch.setattr(scope, "read_warehouse_config", lambda: dict(orgCode="12", warehouseCode="WH01", erpId="12"))
    monkeypatch.setattr("apps.warehouse_data.load_specs", lambda *args: dict(rows=SPECS))
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    return tmp_path


def shelf(warehouse="WH01"):
    return dict(warehouse_code=warehouse, kind="sku", code="A", rack_start=15, rack_end=15,
                column_start=1, column_end=2, level_start=1, level_end=5)


def test_legacy_belongs_only_to_original_selection(isolated):
    old = isolated / 'config/algorithm_config.json'
    old.parent.mkdir(parents=True)
    old.write_text(SettingsDocument(version=3, slotting=SolverSettings(time_limit_s=77)).model_dump_json(), encoding='utf-8')
    business_settings.save_settings(BusinessSettings(rules=[shelf(), shelf('WH02')]), isolated / 'config/business_config.json')
    sku_turnover.update(HISTORY, 'orders.csv', date(2026, 11, 1), output_root=isolated / 'results/sku_turnover')
    other = CURRENT | dict(project_code='P2')
    # 首次访问其他组合，也必须把旧数据归入迁移前的当前组合。
    with scope.use_scope(other):
        assert read_settings()['slotting']['time_limit_s'] == 10
        assert business_settings.read_settings().rules == []
        assert sku_turnover.read_latest() is None
    with scope.use_scope(CURRENT):
        assert read_settings()['slotting']['time_limit_s'] == 77
        assert [r.warehouse_code for r in business_settings.read_settings().rules] == ['WH01']
        latest = sku_turnover.read_latest()
        assert [r['warehouse_code'] for r in latest['rows']] == ['WH01']
        save_settings('slotting', SolverSettings(time_limit_s=88))
    with scope.use_scope(CURRENT):
        assert read_settings()['slotting']['time_limit_s'] == 88  # 不重复迁移覆盖
    assert json.loads(old.read_text())['slotting']['time_limit_s'] == 77


def test_explicit_scope_before_warehouse_selection(isolated, monkeypatch):
    from apps.settings_api import router as algorithms
    from apps.business_settings_api import router as business
    from apps.turnover_api import router as turnover
    from apps.warehouse_service import router as warehouse
    monkeypatch.setattr(scope, "read_warehouse_config", lambda: None)
    old = isolated / 'config/algorithm_config.json'
    old.parent.mkdir(parents=True)
    old.write_text(SettingsDocument(slotting=SolverSettings(time_limit_s=77)).model_dump_json(), encoding='utf-8')
    app = FastAPI()
    for router in (algorithms, business, turnover, warehouse):
        app.include_router(router)
    client = TestClient(app)
    assert client.get('/api/settings').status_code == 422
    response = client.get('/api/settings', params=CURRENT)
    assert response.status_code == 200
    assert response.json()['slotting']['time_limit_s'] == 10
    assert client.get('/api/business-settings', params=CURRENT).json() == {'rules': [], 'prefer_existing_tail': False}
    for path in ('/api/sku-turnover', '/api/sku-turnover/settings', '/api/warehouse/locations/borrowing'):
        assert client.get(path, params=CURRENT).status_code == 200
    assert not (isolated / 'config/settings_legacy_scope.json').exists()
    assert json.loads(old.read_text())['slotting']['time_limit_s'] == 77
    # 保存全局仓库配置后，再按原有规则迁移历史配置。
    monkeypatch.setattr(scope, "read_warehouse_config", lambda: dict(orgCode="12", warehouseCode="WH01", erpId="12"))
    assert client.get('/api/settings', params=CURRENT).json()['slotting']['time_limit_s'] == 77


@pytest.mark.parametrize('changes', [dict(org_code='13'), dict(warehouse_code='WH02'), dict(project_code='P2')])
def test_each_scope_dimension_is_independent(isolated, changes):
    with scope.use_scope(CURRENT):
        save_settings('slotting', SolverSettings(time_limit_s=23))
        business_settings.save_settings(BusinessSettings(rules=[shelf()]))
        sku_turnover.update(HISTORY, 'orders.csv', date(2026, 11, 1))
    with scope.use_scope(CURRENT | changes):
        assert read_settings()['slotting']['time_limit_s'] == 10
        assert business_settings.read_settings().rules == []
        assert sku_turnover.read_latest() is None
        save_settings('picking_path', SolverSettings(time_limit_s=99))
    with scope.use_scope(CURRENT):
        assert read_settings()['picking_path']['time_limit_s'] == 60
        assert read_settings()['slotting']['time_limit_s'] == 23
        assert len(business_settings.read_settings().rules) == 1
        assert sku_turnover.read_latest()['sku_count'] == 1


@pytest.mark.parametrize('method', ['PUT', 'POST'])
def test_all_apis_use_explicit_scope_and_validate_warehouse(isolated, method):
    from apps.settings_api import router as algorithms
    from apps.business_settings_api import router as business
    from apps.turnover_api import router as turnover
    app = FastAPI()
    for router in (algorithms, business, turnover):
        app.include_router(router)
    client = TestClient(app)
    other = CURRENT | dict(project_code='P2')
    response = client.request(method, '/api/settings/slotting', params=CURRENT, json=SolverSettings(time_limit_s=31).model_dump())
    assert response.status_code == 200
    assert response.json()['scope'] == CURRENT
    assert client.get('/api/settings', params=other).json()['slotting']['time_limit_s'] == 10
    assert client.get('/api/settings', params=CURRENT).json()['slotting']['time_limit_s'] == 31
    assert client.request(method, '/api/settings/picking_path', params=CURRENT,
                          json=dict(heuristic_algorithm='ALNS', time_limit_s=23)).status_code == 200
    assert client.get('/api/settings', params=CURRENT).json()['picking_path']['heuristic_algorithm'] == 'ALNS'
    assert client.request(method, '/api/settings/slotting', params=CURRENT, json=dict(threads=0)).status_code == 422
    assert client.get('/api/settings', params=CURRENT).json()['slotting']['time_limit_s'] == 31
    assert client.request(method, '/api/business-settings', params=CURRENT, json={'rules': [shelf()], 'prefer_existing_tail': True}).status_code == 200
    assert client.get('/api/business-settings', params=CURRENT).json()['prefer_existing_tail'] is True
    assert client.get('/api/business-settings', params=other).json() == {'rules': [], 'prefer_existing_tail': False}
    assert client.request(method, '/api/business-settings', params=CURRENT, json={'rules': [shelf('WH02')]}).status_code == 422
    response = client.post('/api/sku-turnover/update', params=CURRENT,
                           files={'file': ('orders.csv', HISTORY, 'text/csv')}, data={'end_date': '2026-11-01'})
    assert response.status_code == 200
    assert response.json()['scope'] == CURRENT
    assert response.json()['outbound_rows'] == 0  # 其他仓库作业不进入当前统计
    assert client.get('/api/sku-turnover', params=other).json() is None
    assert client.get('/api/settings', params={'org_code': '12'}).status_code == 422


@pytest.mark.parametrize('operation', ['slotting', 'picking_path'])
@pytest.mark.parametrize('weight,nearest', [(1, 'C15-1-5'), (10, 'C15-10-2')])
def test_planning_uses_requested_combination(isolated, monkeypatch, operation, weight, nearest):
    from apps import warehouse_service
    from tools.generate_inbound_test_data import row
    with scope.use_scope(CURRENT):
        save_settings(operation, SolverSettings(time_limit_s=41, layer_weight=weight))
    seen = []
    def fake_plan(inventory, orders, capacities, layout, payload, config):
        seen.append((scope.current_scope(), config['time_limit_s'], layout.layer_weight))
        assert min(['C15-1-5', 'C15-10-2'], key=lambda slot: layout.leg('STAGING', slot)['distance']) == nearest
        return dict(status='feasible', assignments=[], warnings=[], message='done')
    task_service = warehouse_service.inbound_service if operation == 'slotting' else warehouse_service.outbound_service
    monkeypatch.setattr(task_service, 'plan', fake_plan)
    payload = dict(settings_scope=CURRENT, inventory=[], orders=[dict(row(qty='40'), warehouse_code='WH01', project_name='老窖城配项目')],
                   specs=SPECS)
    result = warehouse_service.plan(operation, payload, output_root=isolated / 'runs')
    assert result['status'] == 'feasible'
    assert seen == [(CURRENT, 41, weight)]
    assert result['layer_weight'] == weight
    saved_input = json.loads((isolated / 'runs' / result['run_id'] / 'input.json').read_text(encoding='utf-8'))
    assert saved_input['layer_weight'] == weight
    assert result['settings_scope'] == CURRENT
    payload['settings_scope'] = CURRENT | dict(warehouse_code='WH02')
    result = warehouse_service.plan(operation, payload, output_root=isolated / 'runs')
    assert result['status'] == 'failed'
    assert '仓库必须' in result['message']
    assert scope.current_scope() is None
