"""离线核验每日配对记录、原生响应和距离割。不会调用求解器。"""
from collections import Counter
from fractions import Fraction
from math import ceil

from ortools.sat import cp_model_pb2 as pb

from core.business_settings import BusinessSettings, apply_rules
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.deep_model import prepare
from modules.relocation.deep_packing_model import generate, Pattern
from modules.relocation.quick_model import prepare_inventory
from tools.benchmark_deep_relocation import digest, stats
from tools.compare_deep_relocation import score, write
from tools.report_deep_benders import assignment, read
from tools.verify_deep_benders_daily import OUT, BACKENDS


def check_saved(r):
    directory = OUT/'runs'/r['backend']/r['run_id']
    for name in ('input', 'result'):
        assert digest((directory/f'{name}.json').read_bytes()) == r[name+'_sha256']
    payload, result = read(directory/'input.json'), read(directory/'result.json')
    assert r['validation']['replay'] and r['validation']['inventory_conserved']
    assert r['time_limit_s'] == 30 and r['threads'] == 1 and r['seed'] == 0
    assert result['search_stats'] == r['search_stats']
    for key in ('distance_mm', 'regroupings', 'temporary_transfers'):
        assert sum(t[key] for t in result['tasks']) == r[key]
    return payload, result


def check_screen(payload, result, s, phase):
    """按保存的业务范围重建组合。只用整数价格核对删列，允许非零余量。"""
    project = result['project_name']
    with use_scope(payload['settings_scope']):
        layout = WarehouseLayout(payload['effective_options']['layer_weight'])
        inv = payload['inventory']
        validate_projects(inv, [r for r in inv if r['project_name'] == project][:1], layout)
        borrow = BorrowingSettings.model_validate(payload['location_borrowing'])
        layout.borrowed_slots = {t for t,v in layout.slots.items() if v['project_name'] != project
                                 and borrow.enabled and any(b.contains(v) for b in borrow.ranges)}
        layout.inbound_allowed = {t for t,v in layout.slots.items() if v['project_name'] == project} | layout.borrowed_slots
        stock = prepare_inventory(inv, payload['specs'], layout, project)
        apply_rules(layout, [r for r in stock if r['project_name'] == project],
                    BusinessSettings.model_validate(payload['business_settings']))
        sources, floors, targets, _ = prepare(stock, layout, project)
        patterns, empty = generate(stock, layout, sources, floors, targets, float('inf'))
    assert len(patterns) == s['patterns'] and len(empty) == s['empty']
    neg_down, manual, repacks, _, _ = s['objective_values']
    gain = -neg_down - min(len(sources), len(empty))
    singles = [Pattern(None, (t,), 0, 0) for t in sources] if empty else []
    eligible = [p for p in patterns if p.repack <= repacks]
    assert len(eligible) + len(singles) == phase['before_screen']
    cert = phase.get('screen_certificate')
    if cert:
        w, u, f, slack = (cert[k] for k in ('weights','unit','factor','slack'))
        assert min(w.values()) >= 0 and f > 0 and slack >= 0 and set(w) <= set(sources) | set(floors)
        assert manual*f + sum(w.values()) - gain*u == slack
        kept = []
        for p in eligible + singles:
            keys = p.members if p.floor is None else (*p.members, p.floor)
            reduced = p.manual*s['quantity_scale']*f + sum(w.get(k,0) for k in keys) - (len(keys)-1)*u
            assert reduced >= 0
            if reduced <= slack:
                kept.append(p)
    else:
        kept = (eligible if gain else []) + singles
    assert len(kept) == phase['patterns']
    return layout, kept, empty


def check_native(b, payload, result):
    s = b['search_stats']
    phases = s['phases']
    d = next((p for p in phases if p['name'] == 'distance_mm'), None)
    main = [p for p in phases if p['name'] != 'distance_mm' and p['status'] != 'constant']
    steps = d['iterations'] if d else []
    assert len(main)+len(steps) == len(b['native'])
    assert (b['optimality'] == 'optimal') == (len(phases) == 5 and all(p['proven'] for p in phases))
    if 'objective_values' in s:
        a = score(b)
        assert s['objective_values'] == [a[0], a[1]*s['quantity_scale'], *a[2:]]
        for k,p in enumerate(phases):
            if p['proven']:
                assert p['value'] == p['bound'] == s['objective_values'][k]
    cuts = []
    if d:
        layout, kept, empty = check_screen(payload, result, s, d)
        def cost(members, t):
            return sum(round(layout.leg(x,t)['distance']*1000) for x in members)
        costs = [cost(p.members,p.floor) if p.floor else [cost(p.members,t) for t in empty] for p in kept]
        prior = best = d['initial_mm']
        lower = 0
    for i,(step,info) in enumerate(zip(main+steps, b['native'], strict=True), 1):
        path = OUT/b['date']/b['backend']/f'native_{i}'
        model = pb.CpModelProto.FromString((path/'model.pb').read_bytes())
        resp = pb.CpSolverResponse.FromString((path/'response.pb').read_bytes())
        assert info['workers'] == 1 and info['status'] == step['status'] == pb.CpSolverStatus.Name(resp.status)
        assert resp.best_objective_bound == info['bound'] == step.get('bound', info['bound'])
        hint = list(model.solution_hint.values)
        if resp.solution:
            assert assignment(model, resp.solution) == resp.objective_value == step.get('value', step.get('master_mm'))
        if i <= len(main):
            continue
        if i == len(main)+1:
            previous = hint
        for prices in step['prices']:
            assert len(prices) == len(empty) and all(v <= 0 for v in prices)
            coeff = [c if isinstance(c,int) else min(x-v for x,v in zip(c,prices)) for c in costs]
            assert sum(prices) + sum(x*y for x,y in zip(coeff,previous)) == prior
            cuts.append((sum(prices),coeff))
        for constraint,(constant,coeff) in zip(model.constraints[-len(cuts):], cuts, strict=True):
            linear = constraint.linear
            assert not constraint.enforcement_literal and list(linear.domain) == [constant, 2**63-1]
            weights = dict(zip(linear.vars, linear.coeffs))
            assert weights[len(kept)] == 1 and all(weights.get(j,0) == -c for j,c in enumerate(coeff))
        if resp.solution:
            lower = max(lower, ceil(resp.best_objective_bound - 1e-6))
        if 'state' in step:
            selected = {(p.floor,p.members) for p,x in zip(kept,resp.solution) if x}
            assert selected == {(None if t in empty else t,tuple(g)) for t,g in step['state']}
            assert len({t for t,g in step['state']}) == len(step['state']) == len(selected)
            prior = sum(cost(g,t) for t,g in step['state'])
            assert prior == step['matched_mm']
            previous = resp.solution
            best = min(best, prior)
        assert lower <= best == step['upper_mm']
    if d:
        assert best == d['value'] == b['distance_mm'] and lower == d['bound']
        assert d['proven'] == (lower == best) and len(cuts) == d['cuts']
    return dict(native=len(b['native']), cuts=len(cuts), screen=bool(d and d.get('screen_certificate')))


def metrics(r):
    common = ('down_count','saved_slots','manual_boxes','regroupings','temporary_transfers','load_s',
              'prepare_inventory_s','prepare_s','evaluator_s','solver_dispatch_s','decode_s','replay_s',
              'algorithm_s','outside_plan_s','total_s','validation_s')
    vns = r['backend'] == 'heuristic'
    shared = r['prepare_inventory_s'] + r['prepare_s'] + r['solver_dispatch_s'] + (r['evaluator_s'] if vns else 0)
    m = dict({k:r[k] for k in common}, distance_m=r['distance_mm']/1000, shared_s=shared)
    s = r['search_stats']
    if vns:
        trace = s['best_trace']
        assert -trace[-1]['score'][0] == r['down_count'] and trace[-1]['score'][4] == r['distance_mm']
        m.update(first_down_s=next(t['elapsed_s'] for t in trace if -t['score'][0] == r['down_count']),
                 final_best_s=trace[-1]['elapsed_s'], evaluations=s['evaluations'], improvements=s['improvements'])
    else:
        m.update({k:s[k] for k in ('patterns','empty','generation_s','solve_s','model_s','assignment_s') if k in s})
        m['base_build_s'] = s['model_s'] - s.get('distance_model_s',0)
        for p in s['phases']:
            if p['name'] != 'distance_mm':
                m[p['name']+'_s'] = p.get('solve_s',0)
                continue
            m.update(initial_m=p['initial_mm']/1000, lower_m=p['bound']/1000,
                     improved_m=(p['initial_mm']-p['value'])/1000, distance_s=p['elapsed_s'],
                     master_s=p['solve_s'], rounds=len(p['iterations']), cuts=p['cuts'],
                     before_screen=p['before_screen'], after_screen=p['patterns'],
                     base_match_s=s['assignment_s']-p['matching_s'],
                     **{k:p[k] for k in ('screen_s','build_s','cut_s','matching_s')})
    return m


def pairs(rows):
    by_day = {}
    for r in rows:
        by_day.setdefault(r['date'], {})[r['backend']] = r
    for day, group in by_day.items():
        if len(group) != 2 or any(r['status'] != 'feasible' for r in group.values()):
            continue
        b,v = (group[k] for k in BACKENDS)
        for key in ('case_sha256','source_count','sha256'):
            assert b[key] == v[key]
        a,z = score(b),score(v)
        yield dict(date=day, case=b['case_sha256'], source=b['source_count'], b=metrics(b), v=metrics(v),
                   winner='B' if a < z else 'V' if z < a else '=', equal_four=a[:4] == z[:4],
                   proof=[p['name'] for p in b['search_stats']['phases'] if p['proven']],
                   manual_delta=str(a[1]-z[1]))


def aggregate(days):
    result = {}
    for backend in ('b','v'):
        keys = sorted({k for d in days for k in d[backend]})
        result[backend] = {k:stats([d[backend][k] for d in days if k in d[backend]]) for k in keys}
    for field in ('down_count','saved_slots','manual_boxes','regroupings','distance_m','shared_s','algorithm_s','total_s'):
        delta = [float(Fraction(d['manual_delta'])) if field == 'manual_boxes'
                 else d['b'][field]-d['v'][field] for d in days]
        result[field] = dict(delta=stats(delta), more=sum(x>0 for x in delta), same=delta.count(0),
                             less=sum(x<0 for x in delta))
    result['days'] = len(days)
    result['wins'] = Counter(d['winner'] for d in days)
    return result


def main():
    assert __debug__, '请启用 Python 断言'
    manifest, rows = read(OUT/'manifest.json'), read(OUT/'records.json')
    assert len(rows) == manifest['completed_runs'] == 78 and manifest['code_unchanged']
    assert [r['date'] for r in rows[::2]] == manifest['dates']
    assert all(digest((OUT/'code'/k).read_bytes()) == h for k,h in manifest['code_sha256'].items())
    audit = {}
    for i,r in enumerate(rows):
        assert r['backend'] == BACKENDS[(i//2+i)%2] and r['date'] == manifest['dates'][i//2]
        assert r == read(OUT/r['date']/r['backend']/'record.json')
        if r['status'] != 'feasible':
            continue
        payload, result = check_saved(r)
        if r['backend'] == BACKENDS[0]:
            audit[r['date']] = check_native(r, payload, result)
            print(r['date'],audit[r['date']],flush=True)
    daily = list(pairs(rows))
    same = [d for d in daily if d['b']['down_count'] == d['v']['down_count']]
    write(OUT/'comparison.json', daily)
    write(OUT/'summary.json',dict(all=aggregate(daily), equal_down=aggregate(same), audit=audit,
                                 failed=[r for r in rows if r['status'] != 'feasible']))


if __name__ == '__main__':
    main()
