"""验证服务器批测参数接入COPT模型、日期筛选、失败留档及退出码。"""
from copy import deepcopy
import json

import pytest

from core.algorithm_settings import SolverSettings
from core.business_settings import BusinessSettings
from core.location_borrowing import BorrowingSettings
from tests.test_acceptance_requirements import item, specs
from tests.test_inbound_copt import engine
from tools import benchmark_quick_relocation as benchmark


@pytest.mark.parametrize('failed', [False, True])
def test_copt_batch_parameters_results_and_failures(tmp_path, monkeypatch, engine, failed):
    from solvers import warehouse_relocation_copt as copt, warehouse_inbound_copt as adapter
    monkeypatch.setattr(copt, 'load_copt', adapter.load_copt)
    monkeypatch.setattr(copt, 'create_env', adapter.create_env)
    monkeypatch.setattr('core.settings_scope.migrate_legacy', lambda: None)
    monkeypatch.setattr('apps.warehouse_data.find_owner', lambda row: dict(name=row['owner_code'], aliases=[]))
    api = benchmark.relocation_api
    monkeypatch.setattr(api, 'read_settings', lambda: BusinessSettings())
    monkeypatch.setattr(api, 'read_borrowing', lambda: BorrowingSettings())
    data = [dict(row, 每层箱数='8', 每托最大叠放层数='5')
            for row in specs({('O', 'A'): 40, ('O', 'B'): 40})]
    monkeypatch.setattr(api, 'load_specs', lambda: dict(rows=data))
    stock = [item('A', 4, 'C15-1-2'), item('B', 20, 'C15-1-1')]
    monkeypatch.setattr(benchmark, 'load_input', lambda *args: dict(rows=deepcopy(stock), warnings=[]))
    original_config = dict(relocation=SolverSettings(backend='ortools', time_limit_s=17, threads=2).model_dump())
    monkeypatch.setattr(benchmark, 'read_settings', lambda: deepcopy(original_config))
    if failed:
        def unavailable(cp):
            raise RuntimeError('COPT license unavailable in test')
        monkeypatch.setattr(copt, 'create_env', unavailable)
    folder = tmp_path / 'snapshots'
    folder.mkdir()
    for day in (1, 2, 3):
        (folder / f'库存_2026-09-{day:02d}.xlsx').write_bytes(b'snapshot')
    output = tmp_path / 'output'
    code = benchmark.main(['--input', str(folder), '--output', str(output), '--backend', 'copt',
                           '--max-tasks', '20', '--max-columns', '5', '--time-limit', '60',
                           '--threads', '8', '--layer-weight', '1',
                           '--start-date', '2026-09-02', '--end-date', '2026-09-03'])
    assert code == int(failed)
    report = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    assert [row['date'] for row in report['records']] == ['2026-09-02', '2026-09-03']
    assert report['overall']['completed'] == report['overall']['expected'] == 2
    assert report['overall']['failed'] == (2 if failed else 0)
    assert report['overall']['algorithm_mean_s'] is None if failed else report['overall']['algorithm_mean_s'] > 0
    assert '节省货位' in (output / 'summary.csv').read_text(encoding='utf-8-sig')
    for row in report['records']:
        assert row['settings'] == SolverSettings(backend='copt', time_limit_s=60, threads=8).model_dump()
        result = json.loads((output / 'runs' / row['run_id'] / 'result.json').read_text(encoding='utf-8'))
        payload = json.loads((output / 'runs' / row['run_id'] / 'input.json').read_text(encoding='utf-8'))
        assert payload['effective_options']['max_distance_m'] == 5.75
        assert payload['effective_options']['max_tasks'] == 20
        if failed:
            assert result['status'] == 'failed' and 'COPT license unavailable' in result['message']
            assert row['saved_slots'] is None
        else:
            assert result['status'] == 'feasible' and row['optimality'] == 'optimal'
            assert row['occupied_before'] == 2 and row['occupied_after'] == row['saved_slots'] == 1
    assert original_config['relocation']['backend'] == 'ortools'
