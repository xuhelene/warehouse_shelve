"""同快照、同预算、交替运行OR-Tools与VNS；只计量，不修改算法。"""
import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from fractions import Fraction
import gc
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
from time import perf_counter
from unittest.mock import patch

from apps import relocation_api as api
from apps.warehouse_data import load_input
from core.business_settings import BusinessSettings
from core.location_borrowing import BorrowingSettings
from modules.relocation import deep_planning
from solvers import warehouse_deep_relocation_ortools, warehouse_relocation_vns
from tools.benchmark_deep_relocation import ROOT, HISTORY, digest, stats, validate


CODE = ['apps/relocation_api.py', 'apps/warehouse_data.py', 'apps/warehouse_service.py',
        'modules/relocation/deep_model.py', 'modules/relocation/deep_ortools_model.py',
        'modules/relocation/deep_planning.py', 'modules/relocation/deep_ortools_hint.py', 'modules/relocation/quick_model.py',
        'modules/slotting/inbound_model.py', 'solvers/warehouse_deep_relocation_ortools.py',
        'solvers/warehouse_relocation_vns.py', 'solvers/warehouse_deep_relocation_local.py', 'core/warehouse_layout.py', 'core/business_settings.py',
        'core/location_borrowing.py', 'core/location_catalog.py', 'core/algorithm_settings.py',
        'core/settings_scope.py', 'tools/benchmark_deep_relocation.py', 'tools/compare_deep_relocation.py']
METRICS = ('down_count', 'saved_slots', 'manual_boxes', 'algorithm_s', 'total_s')


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def score(row):
    return (-row['down_count'], Fraction(row['exact_manual_boxes']), row['regroupings'],
            row['temporary_transfers'], row['distance_mm'])


def comparison(records):
    groups = {}
    for backend in ('ortools', 'heuristic'):
        rows = [r for r in records if r['backend'] == backend]
        good = [r for r in rows if r['status'] == 'feasible' and r.get('validation', {}).get('replay')]
        groups[backend] = dict(completed=len(rows), passed=len(good), failed=len(rows) - len(good),
                               metrics={k: stats([r[k] for r in good]) for k in METRICS},
                               optimality=dict(Counter(r['optimality'] for r in good)),
                               engines=dict(Counter(r['engine'] for r in good)),
                               all_down=sum(r['down_count'] == r['source_count'] for r in good))
    by_date = {}
    for row in records:
        by_date.setdefault(row['date'], {})[row['backend']] = row
    pairs, unpaired = [], []
    for day, rows in sorted(by_date.items()):
        if set(rows) != {'ortools', 'heuristic'} or any(r['status'] != 'feasible' for r in rows.values()):
            unpaired.append(dict(date=day, statuses={k: r['status'] for k, r in rows.items()}))
            continue
        a, b = rows['ortools'], rows['heuristic']
        if a['case_sha256'] != b['case_sha256'] or a['source_count'] != b['source_count']:
            raise ValueError(f'{day}两算法输入、规则或源托数不一致')
        sa, sb = score(a), score(b)
        pair = dict(date=day, source_count=a['source_count'],
                    winner='ortools' if sa < sb else 'heuristic' if sb < sa else 'equal')
        for key in METRICS:
            pair.update({f'ortools_{key}': a[key], f'vns_{key}': b[key], f'delta_{key}': a[key] - b[key]})
        pair['delta_manual_exact'] = str(Fraction(a['exact_manual_boxes']) - Fraction(b['exact_manual_boxes']))
        pair['delta_manual_boxes'] = float(Fraction(pair['delta_manual_exact']))
        pairs.append(pair)
    deltas = {k: dict(stats=stats([p['delta_' + k] for p in pairs]),
                      more=sum(p['delta_' + k] > 0 for p in pairs),
                      equal=sum(p['delta_' + k] == 0 for p in pairs),
                      less=sum(p['delta_' + k] < 0 for p in pairs)) for k in METRICS}
    equal_down = [p for p in pairs if p['delta_down_count'] == 0]
    return dict(groups=groups, pairs=pairs, unpaired=unpaired, deltas=deltas,
                lexicographic_wins=dict(Counter(p['winner'] for p in pairs)),
                equal_down_manual=dict(pairs=len(equal_down),
                    ortools_less=sum(Fraction(p['delta_manual_exact']) < 0 for p in equal_down),
                    equal=sum(Fraction(p['delta_manual_exact']) == 0 for p in equal_down),
                    ortools_more=sum(Fraction(p['delta_manual_exact']) > 0 for p in equal_down)))


def save(output, records):
    import csv
    write(output / 'records.json', records)
    write(output / 'comparison.json', comparison(records))
    if records:
        keys = ['date', 'backend', 'order_in_pair', 'status', *METRICS, 'exact_manual_boxes',
                'source_count', 'regroupings', 'engine', 'optimality', 'load_s', 'generate_s',
                'validation_s', 'run_id', 'error']
        with (output / 'records.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, keys, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(records)


def run_case(old, backend, order, args):
    folder = HISTORY['heuristic'] / 'runs' / old['run_id']
    original_input = json.loads((folder / 'input.json').read_text(encoding='utf-8'))
    original_result = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
    row = dict(date=old['date'], backend=backend, order_in_pair=order, status='failed',
               time_limit_s=args.time_limit, threads=args.threads, seed=0, sha256=old['sha256'])
    try:
        start = perf_counter()
        file = args.input / old['filename']
        content = file.read_bytes()
        if digest(content) != old['sha256']:
            raise ValueError('库存文件与历史指纹不一致')
        data = load_input('inventory', content, file.name)
        row['load_s'] = perf_counter() - start
        if data['rows'] != original_input['inventory']:
            raise ValueError('解析库存与历史留档不一致')
        case = dict(inventory=data['rows'], specs=original_input['specs'],
                    settings_scope=original_input['settings_scope'],
                    business_settings=original_input['business_settings'],
                    location_borrowing=original_input['location_borrowing'],
                    layer_weight=original_input['effective_options']['layer_weight'],
                    layout_revision=original_result['warehouse']['layout_revision'])
        row['case_sha256'] = digest(case)
        timing = {}

        def measure(name, function):
            def call(*values, **kwargs):
                begin = perf_counter()
                try:
                    return function(*values, **kwargs)
                finally:
                    timing[name] = timing.get(name, 0) + perf_counter() - begin
            return call

        options = dict(backend=backend, time_limit_s=args.time_limit, threads=args.threads, seed=0,
                       mip_gap=getattr(args, 'mip_gap', .005), layer_weight=case['layer_weight'])
        request = api.DeepRequest(inventory=data['rows'], settings_scope=case['settings_scope'], options=options)
        begin = perf_counter()
        with ExitStack() as stack:
            stack.enter_context(patch.object(api, 'load_specs', return_value=dict(rows=case['specs'])))
            stack.enter_context(patch.object(api, 'read_settings', return_value=BusinessSettings.model_validate(case['business_settings'])))
            stack.enter_context(patch.object(api, 'read_borrowing', return_value=BorrowingSettings.model_validate(case['location_borrowing'])))
            stack.enter_context(patch.object(api, 'plan_deep', side_effect=measure('algorithm_s', deep_planning.plan)))
            for name in ('prepare_inventory', 'prepare', 'evaluator', 'decode', 'replay'):
                stack.enter_context(patch.object(deep_planning, name, side_effect=measure(name + '_s', getattr(deep_planning, name))))
            solver = warehouse_deep_relocation_ortools if backend == 'ortools' else warehouse_relocation_vns
            if backend == 'ortools_packing':
                from solvers import warehouse_deep_relocation_packing as solver
            stack.enter_context(patch.object(solver, 'solve', side_effect=measure('solver_dispatch_s', solver.solve)))
            result = api.generate(request, args.output / 'runs' / backend)
        row.update(generate_s=perf_counter() - begin, **timing, status=result['status'], run_id=result['run_id'])
        row['total_s'] = row['load_s'] + row['generate_s']
        row['outside_plan_s'] = row['generate_s'] - row.get('algorithm_s', 0)
        if result['status'] != 'feasible':
            raise ValueError(result.get('message', '规划失败'))
        saved_folder = args.output / 'runs' / backend / result['run_id']
        payload = json.loads((saved_folder / 'input.json').read_text(encoding='utf-8'))
        if payload['effective_options'] != deep_planning.DeepOptions(**options).model_dump():
            raise ValueError('实际生效求解设置不一致')
        begin = perf_counter()
        row['validation'] = validate(payload, result, case['layout_revision'])
        row['validation_s'] = perf_counter() - begin
        s, search = result['summary'], result['search_stats']
        row.update(down_count=s['down_count'], saved_slots=s['net_saved_slots'], manual_boxes=float(s['manual_boxes']),
                   exact_manual_boxes=row['validation']['exact_manual_boxes'], source_count=s['source_count'],
                   regroupings=s['regroupings'], temporary_transfers=s['temporary_transfers'],
                   distance_mm=round(s['total_distance'] * 1000), engine=search.get('engine', 'VNS'),
                   optimality=result['optimality'], down_count_proven=s.get('down_count_proven'),
                   down_count_bound=s.get('down_count_bound'), search_stats=search,
                   input_sha256=digest((saved_folder / 'input.json').read_bytes()),
                   result_sha256=digest((saved_folder / 'result.json').read_bytes()))
    except (ValueError, RuntimeError, TypeError, KeyError, OSError, ImportError) as error:
        row.update(status='failed', error=str(error))
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=ROOT / 'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--time-limit', type=float, required=True)
    parser.add_argument('--threads', type=int, default=1)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args(argv)
    for backend in ('ortools', 'heuristic'):
        deep_planning.DeepOptions(backend=backend, time_limit_s=args.time_limit, threads=args.threads)
    args.output.mkdir(parents=True, exist_ok=False)
    reference = json.loads((HISTORY['heuristic'] / 'summary.json').read_text(encoding='utf-8'))['records'][:args.limit]
    fingerprints = {p: digest((ROOT / p).read_bytes()) for p in CODE}
    for p in CODE:
        target = args.output / 'code' / p
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / p).read_bytes())
    manifest = dict(started_at=datetime.now().astimezone().isoformat(), command=vars(args),
                    python=platform.python_version(), platform=platform.platform(), processor=platform.processor(),
                    logical_cpus=os.cpu_count(), versions={p: importlib.metadata.version(p) for p in ('ortools', 'pandas', 'openpyxl')},
                    git_head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    code_sha256=fingerprints, reference_sha256=digest((HISTORY['heuristic'] / 'summary.json').read_bytes()),
                    expected_runs=len(reference) * 2, dates=[r['date'] for r in reference],
                    contract=dict(independent_snapshots=True, repeats=1, seed=0, time_limit_s=args.time_limit,
                                  threads=args.threads, vns_actual_threads=1, alternating_order=True,
                                  concurrent_runs=1, model_modified=False, solver_modules_preloaded=True,
                                  timing='load+generate (includes plan and save); external validation excluded'))
    write(args.output / 'manifest.json', manifest)
    (args.output / 'working-tree.diff').write_bytes(subprocess.check_output(['git', 'diff', '--no-ext-diff', '--no-textconv'], cwd=ROOT))
    records = []
    for index, old in enumerate(reference):
        backends = ('ortools', 'heuristic') if index % 2 == 0 else ('heuristic', 'ortools')
        for order, backend in enumerate(backends, 1):
            if any(digest((ROOT / p).read_bytes()) != value for p, value in fingerprints.items()):
                raise RuntimeError('运行中源代码发生变化，停止混用版本')
            gc.collect()
            row = run_case(old, backend, order, args)
            records.append(row)
            save(args.output, records)
            print(json.dumps({k: row.get(k) for k in ('date', 'backend', 'status', *METRICS, 'error')}, ensure_ascii=False), flush=True)
    manifest.update(finished_at=datetime.now().astimezone().isoformat(), completed=len(records),
                    code_unchanged=all(digest((ROOT / p).read_bytes()) == value for p, value in fingerprints.items()))
    write(args.output / 'manifest.json', manifest)
    return int(any(r['status'] != 'feasible' for r in records))


if __name__ == '__main__':
    raise SystemExit(main())
