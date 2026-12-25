"""在原三份集合打包归档上校验匹配价格和割，不启动求解。"""
import json

import pytest
from ortools.sat import cp_model_pb2

from modules.relocation.deep_packing_model import distance_cut
from solvers.warehouse_deep_relocation_benders import dual_prices
from tools.benchmark_deep_relocation import ROOT


@pytest.mark.parametrize('day', ['2026-09-01', '2026-09-06', '2026-09-12'])
def test_prices_support_archived_match(day):
    root = ROOT/'results/testing/deep-set-packing-20261225/runs_30s'
    if not (root/'records.json').exists():
        pytest.skip('需要原集合打包验证归档')
    row = next(r for r in json.loads((root/'records.json').read_text(encoding='utf8')) if r['date'] == day)
    folder = root/day/'runs/ortools_packing'/row['run_id']
    tasks = json.loads((folder/'result.json').read_text(encoding='utf8'))['tasks']
    empty = sorted(t['floor_slot'] for t in tasks if not t['original_floor_indices'])
    groups = {t['floor_slot']: t['source_slots'] for t in tasks}
    sources = sorted(s for g in groups.values() for s in g)
    model = cp_model_pb2.CpModelProto.FromString((root/day/'native_4/model.pb').read_bytes())
    weights = dict(zip(model.objective.vars, model.objective.coeffs))
    n = len(empty)
    start = row['search_stats']['variables']
    costs = {s: [weights.get(start+i*(2*n+1)+j, 0) for j in range(n)] for i,s in enumerate(sources)}
    rows = [[sum(costs[s][j] for s in groups[t]) for j in range(n)] for t in empty]
    fixed = sum(t['distance_mm'] for t in tasks if t['original_floor_indices'])
    for prices in dual_prices(rows):
        assert max(prices) <= 0
        coefficients = distance_cut(rows+[fixed], prices)
        assert sum(coefficients)+sum(prices) == row['distance_mm']
        for i, costs_i in enumerate(rows):
            assert coefficients[i]+prices[i] == costs_i[i]
            assert all(coefficients[i]+prices[j] <= cost for j,cost in enumerate(costs_i))
