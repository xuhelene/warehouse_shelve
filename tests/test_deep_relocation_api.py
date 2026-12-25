"""真实接口落盘与逐段Excel流转，不覆盖快速移库导出格式。"""
from io import BytesIO
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pytest

from apps import relocation_api as api
from core.business_settings import BusinessSettings
from core.location_borrowing import BorrowingSettings
from core.warehouse_layout import WarehouseLayout
from modules.relocation.export import workbook_bytes
from tests.test_acceptance_requirements import OLD, SCOPE, item, specs


@pytest.mark.parametrize('backend', ['heuristic', 'ortools'])
def test_plan_save_read_and_export_floor_to_original_high(tmp_path, monkeypatch, backend):
    monkeypatch.setattr('apps.warehouse_data.find_owner', lambda r: dict(name=r['owner_code'], aliases=[]))
    monkeypatch.setattr('core.settings_scope.migrate_legacy', lambda: None)
    rows = [item('A', 6, 'C15-2-2'), item('A', 4, 'C15-1-1'), item('B', 3, 'C15-3-2', owner='P')]
    layout = WarehouseLayout()
    layout.slots = {s: dict(v, project_name=OLD) for s, v in layout.slots.items() if s in {r['slot_id'] for r in rows}}
    data = [dict(s, 每层箱数='5', 每托最大叠放层数='2') for s in specs({('O','A'):10, ('P','B'):10})]
    monkeypatch.setattr(api, 'WarehouseLayout', lambda weight: layout)
    monkeypatch.setattr(api, 'load_specs', lambda: dict(rows=data))
    monkeypatch.setattr(api, 'read_borrowing', lambda: BorrowingSettings())
    monkeypatch.setattr(api, 'read_settings', lambda: BusinessSettings())
    monkeypatch.setattr(api, 'warehouse_snapshot', lambda: dict(warehouse_name='测试仓库', layout_revision='test'))
    monkeypatch.setattr(api, 'runtime_path', lambda _: tmp_path)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    response = client.post('/api/relocation/deep/plan', json=dict(inventory=rows, settings_scope=SCOPE,
                                                               options=dict(backend=backend, time_limit_s=2 if backend == 'ortools' else .15, threads=1)))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == 'feasible', result
    assert result['mode'] == 'deep' and result['summary']['down_count'] == 1
    folder = tmp_path / result['run_id']
    assert json.loads((folder / 'result.json').read_text(encoding='utf-8')) == result
    saved_input = json.loads((folder / 'input.json').read_text(encoding='utf-8'))
    assert saved_input['specs'] == data and 'max_distance_m' not in saved_input['effective_options']
    assert saved_input['effective_options']['backend'] == backend
    assert client.get('/api/relocation/runs/' + result['run_id']).json() == result
    sheet = load_workbook(BytesIO(workbook_bytes(result))).active
    header, *details = list(sheet.values)
    assert header[-2:] == ('步骤号','初始货位')
    returning = [r for r in details if r[12] == 1 and r[14] == 2]
    assert len(returning) == 2
    assert all(r[3] == result['tasks'][0]['floor_location'] and r[11] == result['tasks'][0]['source_location'] for r in returning)
    assert returning[0][15] != returning[1][15]
    assert client.get('/api/relocation/runs/' + result['run_id'] + '/download').status_code == 200
    assert client.get('/relocation-results/' + result['run_id']).status_code == 200
    rejected = client.post('/api/relocation/deep/plan', json=dict(inventory=rows, settings_scope=SCOPE, options=dict(backend='copt')))
    assert rejected.status_code == 422
