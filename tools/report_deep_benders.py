"""离线核对原三例的筛选证书、每轮割、返回解和新旧距离模型，无求解调用。"""
from time import monotonic
from types import SimpleNamespace

from ortools.sat import cp_model_pb2

from core.business_settings import BusinessSettings, apply_rules
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.deep_model import prepare
from modules.relocation.deep_ortools_hint import audit_hint
from modules.relocation.deep_packing_model import generate, Pattern
from modules.relocation.quick_model import prepare_inventory
from tools.benchmark_deep_relocation import digest, validate
from tools.compare_deep_relocation import write, score
from tools.report_deep_packing import ROOT, read, DATES


def assignment(model, values):
    assert len(values) == len(model.variables)
    model.ClearField('solution_hint')
    model.solution_hint.vars.extend(range(len(values)))
    model.solution_hint.values.extend(values)
    _, info = audit_hint(SimpleNamespace(proto=model))
    assert info['valid']
    return info['objective']


def check_day(old, new, a, b):
    day = a['date']
    assert a['case_sha256'] == b['case_sha256'] and a['date'] == b['date']
    assert a['time_limit_s'] == b['time_limit_s'] == 30 and a['threads'] == b['threads'] == 1
    assert score(a)[:4] == score(b)[:4] and b['saved_slots'] == a['saved_slots']
    folder = new/day/'runs/ortools_packing'/b['run_id']
    payload, result = read(folder/'input.json'), read(folder/'result.json')
    assert validate(payload, result, result['warehouse']['layout_revision']) == b['validation']
    project = result['project_name']
    with use_scope(payload['settings_scope']):
        layout = WarehouseLayout(payload['effective_options']['layer_weight'])
        inventory = payload['inventory']
        validate_projects(inventory, [r for r in inventory if r['project_name'] == project][:1], layout)
        borrowing = BorrowingSettings.model_validate(payload['location_borrowing'])
        layout.borrowed_slots = {s for s, v in layout.slots.items() if v['project_name'] != project
                                 and borrowing.enabled and any(r.contains(v) for r in borrowing.ranges)}
        layout.inbound_allowed = {s for s,v in layout.slots.items() if v['project_name'] == project} | layout.borrowed_slots
        stock = prepare_inventory(inventory, payload['specs'], layout, project)
        apply_rules(layout, [r for r in stock if r['project_name'] == project],
                    BusinessSettings.model_validate(payload['business_settings']))
        sources, floors, targets, _ = prepare(stock, layout, project)
        patterns, empty = generate(stock, layout, sources, floors, targets, monotonic()+30)
    stats = b['search_stats']
    phase = stats['phases'][-1]
    assert b['down_count'] == len(sources) and b['regroupings'] == b['temporary_transfers'] == 0
    assert len(patterns) == stats['patterns']
    # 三份均为零余量。每个合并非负余量、未用价格之和为零，因此严格正余量列均可排除。
    cert = phase['screen_certificate']
    w, u, f = cert['weights'], cert['unit'], cert['factor']
    assert min(w.values()) >= 0 and f > 0
    assert (len(sources)-len(empty))*u - sum(w.values()) == score(b)[1]*stats['quantity_scale']*f
    kept = []
    for p in patterns:
        if p.repack:
            continue
        keys = p.members if p.floor is None else (*p.members, p.floor)
        reduced = p.manual*stats['quantity_scale']*f + sum(w[s] for s in keys) - (len(keys)-1)*u
        assert reduced >= 0
        if not reduced:
            kept.append(p)
    kept += [Pattern(None, (s,), 0, 0) for s in sources if not w.get(s, 0)]
    assert len(kept) == phase['patterns']
    # 在旧距离模型里还原新解，验证旧模型也允许同一方案。
    old_model = cp_model_pb2.CpModelProto.FromString((old/day/'native_4/model.pb').read_bytes())
    groups = {t['floor_slot']:tuple(t['source_slots']) for t in result['tasks']}
    selected = {(None if t in empty else t, g) for t, g in groups.items()}
    values = [int((p.floor, p.members) in selected) for p in patterns]
    values.append(sum(len(groups[t]) == 1 for t in empty))
    for s in sources:
        bits = [int(s in groups[t]) for t in empty]
        values.extend(bits)
        values.extend(int(groups[t][0] == s) for t in empty)
        values.append(sum(i*x for i,x in enumerate(bits, 1)))
    assert assignment(old_model, values) == b['distance_mm']
    # 逐条核对归档主问题的原始线性割，包括本轮未选中的所有候选。
    def cost(p, t):
        return sum(round(layout.leg(s, t)['distance']*1000) for s in p.members)

    cuts = []
    prev = phase['initial_mm']
    assert len(b['native']) == 3 + len(phase['iterations'])
    for i, native in enumerate(b['native'], 1):
        path = new/day/f'native_{i}'
        raw = (path/'model.pb').read_bytes()
        model = cp_model_pb2.CpModelProto.FromString(raw)
        response = cp_model_pb2.CpSolverResponse.FromString((path/'response.pb').read_bytes())
        assert native['workers'] == 1 and response.status == cp_model_pb2.OPTIMAL
        assert response.objective_value == response.best_objective_bound
        hint = list(model.solution_hint.values)
        if i <= 3:
            assert raw == (old/day/f'native_{i}'/'model.pb').read_bytes()
        else:
            step = phase['iterations'][i-4]
            assert step['master_mm'] == step['bound'] == response.objective_value
            if i == 4:
                previous = hint
            for prices in step['prices']:
                assert len(prices) == len(empty) and max(prices) <= 0
                coefficients = [cost(p, p.floor) if p.floor else
                                min(cost(p,t)-v for t,v in zip(empty, prices)) for p in kept]
                assert sum(prices)+sum(c*x for c,x in zip(coefficients, previous)) == prev
                cuts.append((sum(prices), coefficients))
            for constraint, (constant, coefficients) in zip(model.constraints[-len(cuts):], cuts, strict=True):
                linear = constraint.linear
                assert not constraint.enforcement_literal and list(linear.domain) == [constant, 2**63-1]
                weights = dict(zip(linear.vars, linear.coeffs))
                assert weights[len(kept)] == 1
                assert all(weights.get(j,0) == -c for j,c in enumerate(coefficients))
            if 'state' in step:
                chosen = {(p.floor,p.members) for p,x in zip(kept,response.solution) if x}
                assert chosen == {(None if t in empty else t,tuple(g)) for t,g in step['state']}
                prev = sum(round(layout.leg(s,t)['distance']*1000) for t,g in step['state'] for s in g)
                assert prev == step['matched_mm']
                previous = response.solution
        assert assignment(model, response.solution) == response.objective_value
    assert phase['bound'] == response.best_objective_bound == b['distance_mm'] == phase['value']
    assert b['optimality'] == 'optimal' and len(cuts) == phase['cuts']
    return dict(date=day, case_sha256=b['case_sha256'], old_run=a['run_id'], new_run=b['run_id'],
                unchanged_first_three_protos=True, first_four_equal=True, old_model_valid=True,
                screen_verified=True, cuts_checked=len(cuts), native_checked=len(b['native']),
                previous_mm=a['distance_mm'], initial_mm=phase['initial_mm'], final_mm=b['distance_mm'],
                lower_mm=phase['bound'], saved_mm=a['distance_mm']-b['distance_mm'],
                shared_s=b['prepare_inventory_s']+b['prepare_s']+b['solver_dispatch_s'],
                distance_s=phase['elapsed_s'], iterations=len(phase['iterations']))


if __name__ == '__main__':
    old, new = [ROOT/'results/testing'/name/'runs_30s' for name in ('deep-set-packing-20261225','deep-benders-20261225')]
    manifest = read(new/'manifest.json')
    assert manifest['code_unchanged'] and all(digest((ROOT/f).read_bytes()) == h for f,h in manifest['code_sha256'].items())
    cases = [check_day(old, new, a, b) for a,b in zip(read(old/'records.json'),read(new/'records.json'),strict=True)]
    assert tuple(r['date'] for r in cases) == DATES
    write(new/'comparison.json', cases)
    print(cases)
