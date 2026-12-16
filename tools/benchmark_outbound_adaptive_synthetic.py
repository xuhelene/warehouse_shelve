"""按规模选择精确出库模型的分布压力测试；独立实验，不修改正式后端。"""
import argparse
from copy import deepcopy
from fractions import Fraction as F
import hashlib
import importlib.util
import json
from math import lcm
from pathlib import Path
import platform
import random
from statistics import mean
import sys
from time import monotonic, perf_counter
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('exact_probe', ROOT / 'results/testing/outbound_ortools_exact_probe_20261215/probe_exact.py')
e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e)
from ortools.sat.python import cp_model
import ortools

DATA = ROOT / 'data/testing/outbound_adaptive_distributions_20261215.json'
OUT = ROOT / 'results/testing/outbound_adaptive_distributions_20261215'
BUILDERS = dict(current=e.original, capacity_cuts=e.strengthened, adaptive=e.adaptive)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def make_case(name, group, q, cap, geometry='grid', slots=None):
    n = len(q)
    slots = slots or [f'S{i:02d}' for i in range(n)]
    unique = list(dict.fromkeys(slots))
    rng = random.Random(20261215)
    points = {'STAGING': (0, 0)}
    for i, slot in enumerate(unique):
        points[slot] = ((i + 1, 0) if geometry == 'line' else
                        (10 + i % 3, 10 + i // 3) if geometry == 'cluster' else
                        (rng.randint(1, 50), rng.randint(1, 50)) if geometry == 'random' else
                        (2 + 7 * (i % 4), 3 + 9 * (i // 4)))
    locations = list(points)
    def cost(a, b):
        if a == b:
            return 0
        if geometry == 'plateau':
            return 10
        return sum(abs(x - y) for x, y in zip(points[a], points[b]))
    return dict(id=name, group=group, slots=slots, boxes=list(map(str, q)),
                limits=list(map(str, cap if isinstance(cap, list) else [cap] * n)),
                geometry=geometry, distances={a: {b: cost(a, b) for b in locations} for a in locations})


def generate():
    cases = []
    add = lambda *a, **kw: cases.append(make_case(*a, **kw))
    for n in (2, 4):
        add(f'tiny_{n}', 'tiny', [1] * n, 10)
    for n in (8, 9, 10, 12, 14, 15):
        add(f'loose_{n}', 'loose', [1] * n, n + 1, geometry='line')
    for n in (12, 14, 15, 32):
        add(f'singletons_{n}', 'tight', [6] * n, 10)
    for q, cap, name in ((4, 10, 'pairs'), (3, 10, 'triples'), (2, 9, 'four_per_trip')):
        add(name, 'fill_ratio', [q] * 12, cap)
    for cap in (999, 1000, 1001):
        add(f'columns_{cap}', 'column_boundary', [2 ** i for i in range(10)], cap)
    for geometry in ('plateau', 'cluster', 'random'):
        add(f'geometry_{geometry}', 'distance', [2] * 12, 9, geometry=geometry)
    add('same_slot', 'symmetry', [2] * 12, 9, slots=['S'] * 12)
    add('two_slots', 'symmetry', [2] * 12, 9, slots=['A', 'B'] * 6)
    add('mixed_capacity', 'heterogeneous', [1, 2, 3, 4] * 3, [4, 8, 12, 20] * 3)
    add('one_low_capacity', 'heterogeneous', [1] * 12, [2] + [20] * 11)
    add('mixed_quantity', 'heterogeneous', [1, 1, 1, 2, 2, 3, 5, 7, 8, 9, 11, 13], 20)
    add('fractional_thirds', 'precision', [F(1, 3)] * 10, F(4, 3))
    add('fractional_near_limit', 'precision', [F(1, 3)] * 9 + [F(1, 3) + F(1, 10**6)], F(4, 3))
    for order in ('reverse', 'shuffle'):
        indices = list(range(10))
        if order == 'reverse':
            indices.reverse()
        else:
            random.Random(42).shuffle(indices)
        base = deepcopy(next(c for c in cases if c['id'] == 'columns_1000'))
        base.update(id=f'boundary_order_{order}', group='enumeration_order',
                    slots=[base['slots'][i] for i in indices], boxes=[base['boxes'][i] for i in indices],
                    limits=[base['limits'][i] for i in indices])
        cases.append(base)
    save(DATA, dict(seed=20261215, node_limit=14, route_column_limit=1000, model_cases=cases))
    print(f'Generated {len(cases)} fixed-node model cases: {DATA}', flush=True)


def integer_quantities(case):
    q, caps = [list(map(F, case[k])) for k in ('boxes', 'limits')]
    scale = lcm(*(v.denominator for v in q + caps))
    return [int(v * scale) for v in q], [int(v * scale) for v in caps]


def reference(case):
    """独立Held-Karp及集合分割DP，不调用被测枚举实现或CP-SAT。"""
    q, caps = integer_quantities(case)
    slots, matrix = case['slots'], case['distances']
    n, size = len(q), 1 << len(q)
    d = lambda i, j: matrix['STAGING' if i < 0 else slots[i]]['STAGING' if j < 0 else slots[j]]
    if all(q[i] + q[j] > min(caps[i], caps[j]) for i in range(n) for j in range(i)):
        return dict(columns=n, optimum=sum(d(-1, i) + d(i, -1) for i in range(n)), method='incompatible_pairs')
    if n > 14:
        assert case['geometry'] == 'line' and sum(q) <= min(caps)
        return dict(columns=size - 1, optimum=2 * max(matrix['STAGING'].values()), method='line_all_fit')
    total, minimum = [0] * size, [max(caps)] * size
    feasible, route_cost, paths = [], {}, {}
    for mask in range(1, size):
        bit = mask & -mask
        i, rest = bit.bit_length() - 1, mask ^ bit
        total[mask] = total[rest] + q[i]
        minimum[mask] = min(minimum[rest], caps[i])
        if total[mask] > minimum[mask]:
            continue
        feasible.append(mask)
        nodes = [j for j in range(n) if mask & (1 << j)]
        for j in nodes:
            smaller = mask ^ (1 << j)
            paths[mask, j] = d(-1, j) if not smaller else min(paths[smaller, k] + d(k, j) for k in nodes if k != j)
        route_cost[mask] = min(paths[mask, j] + d(j, -1) for j in nodes)
    if len(feasible) == size - 1:
        # 测试距离均为度量距离；全部能装一托时，多托不会优于最短单托。
        optimum = route_cost[size - 1]
    else:
        best = [0] + [float('inf')] * (size - 1)
        for mask in range(1, size):
            anchor, sub = mask & -mask, mask
            while sub:
                if sub & anchor and sub in route_cost:
                    best[mask] = min(best[mask], route_cost[sub] + best[mask ^ sub])
                sub = (sub - 1) & mask
        optimum = best[-1]
    return dict(columns=len(feasible), optimum=optimum, method='independent_subset_dp')


def greedy(case, q, caps):
    routes = []
    for i in range(len(q)):
        for route in routes:
            if sum(q[j] for j in route) + q[i] <= min([caps[i]] + [caps[j] for j in route]):
                route.append(i)
                break
        else:
            routes.append([i])
    return routes


def check_routes(routes, case, q, caps):
    assert sorted(i for r in routes for i in r) == list(range(len(q)))
    total = 0
    for r in routes:
        assert sum(q[i] for i in r) <= min(caps[i] for i in r)
        locations = ['STAGING'] + [case['slots'][i] for i in r] + ['STAGING']
        total += sum(case['distances'][a][b] for a, b in zip(locations, locations[1:]))
    return total


def run_model(case, variant, repeat, oracle):
    q, caps = integer_quantities(case)
    baseline = greedy(case, q, caps)
    base_cost = check_routes(baseline, case, q, caps)
    matrix = case['distances']
    distance = lambda a, b: matrix[a][b]
    e.details.clear()
    record = dict(id=case['id'], group=case['group'], variant=variant, repeat=repeat,
                  n=len(q), distinct_slots=len(set(case['slots'])), reference=oracle,
                  baseline_distance=base_cost, validated=False, optimal=False)
    started = perf_counter()
    deadline = monotonic() + 10
    model, solver = cp_model.CpModel(), cp_model.CpSolver()
    try:
        arcs = BUILDERS[variant](model, case['slots'], q, caps, distance, deadline)
        selected = {(a, b) for r in baseline for a, b in zip([0, *[i + 1 for i in r]], [*[i + 1 for i in r], 0])}
        for edge, arc in arcs.items():
            model.add_hint(arc, int(edge in selected))
        record['build_seconds'] = perf_counter() - started
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError('model construction consumed shared budget')
        solver.parameters.max_time_in_seconds = remaining
        solver.parameters.num_search_workers = 8
        status = solver.solve(model)
        assert status != cp_model.MODEL_INVALID, solver.solution_info()
        record.update(status=solver.status_name(status), solve_seconds=solver.wall_time)
        routes = baseline
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            edges = [edge for edge, arc in arcs.items() if solver.boolean_value(arc)]
            successor = {a: b for a, b in edges if a}
            routes = []
            for a, b in edges:
                if a:
                    continue
                route = []
                while b:
                    assert b - 1 not in route and len(route) < len(q)
                    route.append(b - 1)
                    b = successor[b]
                routes.append(route)
            raw = check_routes(routes, case, q, caps)
            record.update(objective=solver.objective_value, bound=solver.best_objective_bound,
                          raw_distance=raw, optimal=status == cp_model.OPTIMAL)
            if raw > base_cost + 1e-7:
                routes = baseline
                record['used_baseline'] = True
            assert abs(raw - solver.objective_value) <= 1e-6
        else:
            record['used_baseline'] = True
        record.update(distance=check_routes(routes, case, q, caps), routes=routes)
    except TimeoutError as error:
        record.update(status='BUILD_LIMIT', reason=str(error), used_baseline=True, distance=base_cost, routes=baseline)
    record['seconds'] = perf_counter() - started
    record['model_details'] = deepcopy(e.details)
    assert record['distance'] >= oracle['optimum'] - 1e-6
    if record['optimal']:
        assert abs(record['distance'] - oracle['optimum']) <= 1e-6, record
    if 'bound' in record:
        assert record['bound'] <= oracle['optimum'] + 1e-6
    record['validated'] = True
    folder = OUT / 'models' / case['id'] / f'{repeat:02d}_{variant}'
    save(folder / 'metrics.json', record)
    print(f"{case['id']} {repeat} {variant} {record['seconds']:.3f}s {record['status']} d={record['distance']} opt={oracle['optimum']}", flush=True)
    return record


def model_bench(repeats, case_ids=None):
    cases = json.loads(DATA.read_text(encoding='utf-8'))['model_cases']
    if case_ids:
        cases = [c for c in cases if c['id'] in case_ids]
    previous = json.loads((OUT / 'model_runs.json').read_text(encoding='utf-8')) if (OUT / 'model_runs.json').exists() else []
    rows = previous
    references = json.loads((OUT / 'references.json').read_text(encoding='utf-8')) if (OUT / 'references.json').exists() else {}
    for case in cases:
        references[case['id']] = reference(case)
        save(OUT / 'references.json', references)
        for repeat in range(1, repeats + 1):
            variants = list(BUILDERS)
            variants = variants[(repeat - 1) % 3:] + variants[:(repeat - 1) % 3]
            for variant in variants:
                if any(r['id'] == case['id'] and r['variant'] == variant and r['repeat'] == repeat for r in rows):
                    continue
                record = run_model(case, variant, repeat, references[case['id']])
                rows.append(record)
                save(OUT / 'model_runs.json', rows)


def business_bench(repeats, case_ids=None):
    original_case = json.loads((ROOT / 'data/testing/outbound_requirement_cases.json').read_text(encoding='utf-8'))[0]
    layout = e.p.WarehouseLayout()
    normal = [s for s, v in layout.slots.items() if v['level'] == 1 and v.get('location_type', 'normal') == 'normal']
    configs = [
        ('wave_single_owner', [([2] * 12, 9)], 1, False),
        ('wave_binary_boundary', [([2 ** i for i in range(10)], 1000)], 1, False),
        ('wave_three_owners', [([2] * 12, 9), ([1] * 10, 20), ([6] * 8, 10)], 1, False),
        ('wave_many_small_owners', [([1, 2], 10)] * 12, 1, False),
        ('wave_many_orders', [([1] * 24, 10)], 1, True),
        ('per_order_many_orders', [([1] * 24, 10)], 0, True),
        ('wave_budget_pressure', [([1] * 24, 10)] * 3 + [([1, 2], 10)] * 3, 1, False),
    ]
    rows = json.loads((OUT / 'business_runs.json').read_text(encoding='utf-8')) if (OUT / 'business_runs.json').exists() else []
    for name, owners, flag, many_orders in configs:
        if case_ids and name not in case_ids:
            continue
        inventory, orders, specs = [], [], []
        for owner_index, (quantities, capacity) in enumerate(owners):
            owner = f'SYN-{owner_index:02d}'
            offset = sum(max(13, len(previous_q)) for previous_q, _ in owners[:owner_index])
            for i, q in enumerate(quantities):
                sku = f'{owner}-SKU-{i:02d}'
                row = deepcopy(original_case['inventory'][0])
                row.update(sku_id=sku, name=sku, owner_code=owner, owner_name=owner,
                           base_quantity=str(q), available_base_quantity=str(q), quantity=str(q),
                           slot_id=normal[(offset + i) % len(normal)],
                           order_no=f'SO-{i // 2:02d}' if many_orders else f'SO-{owner_index:02d}')
                inventory.append(row)
                orders.append(deepcopy(row))
                spec_row = deepcopy(original_case['specs'][0])
                spec_row.update(编码=sku, 所属客户=owner, 货品名称=sku, 托含量=str(capacity))
                specs.append(spec_row)
        payload = dict(id=name, inventory=inventory, orders=orders, specs=specs, storeBatchFlag=flag)
        save(ROOT / 'data/testing/outbound_adaptive_business_20261215' / f'{name}.json', payload)
        prepared = e.p.prepare(inventory, orders, specs, layout, 'picking_path')
        for repeat in range(1, repeats + 1):
            variants = list(BUILDERS)
            variants = variants[(repeat - 1) % 3:] + variants[:(repeat - 1) % 3]
            for variant in variants:
                if any(r['id'] == name and r['repeat'] == repeat and r['variant'] == variant for r in rows):
                    continue
                e.details.clear()
                e.p.original_builder = BUILDERS[variant]
                e.p.OUT = OUT / 'business' / variant
                record = e.p.run(name, 'threads8', repeat, prepared, layout,
                                 dict(org_code='12', warehouse_code='WH', project_code='12'), flag)
                record.update(id=name, variant=variant, model_details=deepcopy(e.details))
                rows.append(record)
                save(OUT / 'business_runs.json', rows)
                assert record['checked'], record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['generate', 'models', 'business'])
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--case-ids', nargs='+')
    args = parser.parse_args()
    if args.action == 'generate':
        generate()
        save(OUT / 'environment.json', dict(python=sys.version, platform=platform.platform(),
             processor=platform.processor(), ortools=ortools.__version__, threads=8, time_limit_s=10,
             repeats=args.repeats, scope='Model microbenchmarks and separate full business calls',
             production_changed=False, node_limit=14, route_column_limit=1000,
             source_hashes={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in
                 [Path(__file__), ROOT / 'modules/picking_path/outbound_model.py',
                  ROOT / 'modules/picking_path/outbound_experiment_model.py',
                  ROOT / 'results/testing/outbound_ortools_exact_probe_20261215/probe_exact.py']}))
    elif args.action == 'models':
        model_bench(args.repeats, args.case_ids)
    else:
        business_bench(args.repeats, args.case_ids)


if __name__ == '__main__':
    main()
