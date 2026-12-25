"""同一批客户来源快照的深度VNS与快速移库基准；不修改模型或业务配置。"""
import argparse
import csv
from datetime import datetime
from fractions import Fraction
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
from time import perf_counter
from unittest.mock import patch

from apps import relocation_api as api
from apps.warehouse_data import load_input
from core.business_settings import BusinessSettings, apply_rules
from core.location_catalog import validate_projects
from core.location_borrowing import BorrowingSettings
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation import deep_planning
from modules.relocation.quick_model import prepare_inventory


ROOT = Path(__file__).resolve().parents[1]
HISTORY = {
    'heuristic': ROOT / 'results/testing/quick-relocation-heuristic-20261223-20tasks-5columns',
    'ortools': ROOT / 'results/testing/quick-relocation-ortools-20261223-20tasks-5columns',
    'copt': ROOT / 'results/testing/quick-relocation-comparison-20261223/server-results',
}


def digest(value):
    data = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def stats(values):
    values = sorted(values)
    if not values:
        return None
    return dict(mean=statistics.mean(values), median=statistics.median(values),
                p95=values[math.ceil(len(values) * .95) - 1], min=values[0], max=values[-1], total=sum(values))


def validate(payload, result, history_layout):
    """重建规格和范围，重放保存后的动作，并从预计库存独立计算占用和下移数。"""
    with use_scope(payload['settings_scope']):
        layout = WarehouseLayout(payload['effective_options']['layer_weight'])
        if result['warehouse']['layout_revision'] != history_layout:
            raise ValueError('当前布局版本与历史快速报告不一致')
        borrowing = BorrowingSettings.model_validate(payload['location_borrowing'])
        project = result['project_name']
        validate_projects(payload['inventory'], [r for r in payload['inventory'] if r['project_name'] == project][:1], layout)
        layout.borrowed_slots = {s for s, v in layout.slots.items() if v['project_name'] != project and borrowing.enabled
                                 and any(r.contains(v) for r in borrowing.ranges)}
        layout.inbound_allowed = {s for s, v in layout.slots.items() if v['project_name'] == project} | layout.borrowed_slots
        stock = prepare_inventory(payload['inventory'], payload['specs'], layout, project)
        apply_rules(layout, [r for r in stock if r['project_name'] == project], BusinessSettings.model_validate(payload['business_settings']))
        after = result['remaining_inventory']
        if len(stock) != len(after):
            raise ValueError('库存行数改变')
        for a, b in zip(stock, after):
            for key in ('sku_id', 'owner_code', 'project_name', 'batch_no', 'timestamp', 'base_unit'):
                if a.get(key) != b.get(key):
                    raise ValueError(f'库存身份改变：{key}')
            for key in ('base_quantity', 'conversion_ratio'):
                if Fraction(str(a[key])) != Fraction(str(b[key])):
                    raise ValueError(f'库存数量或单位改变：{key}')
        occupied = lambda rows: {r['slot_id'] for r in rows if Fraction(str(r['base_quantity'])) > 0
                                 and r.get('slot_id') in layout.slots and not r.get('staging') and not r.get('blocked')}
        before_slots, after_slots = occupied(stock), occupied(after)
        summary = result['summary']
        if len(before_slots) - len(after_slots) != summary['net_saved_slots']:
            raise ValueError('净节省货位核对失败')
        if (len(before_slots), len(after_slots)) != (summary['occupied_before'], summary['occupied_after']):
            raise ValueError('占用货位核对失败')
        if result['mode'] == 'deep':
            replayed, score = deep_planning.replay(stock, result['tasks'], layout)
            if [r.get('slot_id') for r in replayed] != [r.get('slot_id') for r in after]:
                raise ValueError('动作重放与预计库存不一致')
            sources, _, _, _ = deep_planning.prepare(stock, layout, project)
            down = sum(all(after[i].get('slot_id') in layout.slots and layout.slots[after[i]['slot_id']]['level'] == 1
                           for i in indices) for indices in sources.values())
            if down != summary['down_count'] or down != -score[0]:
                raise ValueError('最终完整下移数核对失败')
            if abs(score[1] - Fraction(str(summary['manual_boxes']))) > Fraction(1, 10**20):
                raise ValueError('人工搬箱量核对失败')
            return dict(down_count=down, exact_manual_boxes=str(score[1]), replay=True, inventory_conserved=True)
        return dict(down_count=sum(not t['returns_full_pallet'] for t in result['tasks']), inventory_conserved=True)


def save_summary(folder, records):
    groups = {}
    for mode in sorted({r['mode'] for r in records}):
        rows = [r for r in records if r['mode'] == mode]
        good = [r for r in rows if r['status'] == 'feasible' and r.get('validation', {}).get('inventory_conserved')]
        groups[mode] = dict(completed=len(rows), passed=len(good), failed=len(rows) - len(good),
                           metrics={key: stats([r[key] for r in good]) for key in
                                    ('algorithm_s', 'load_s', 'generate_s', 'total_s', 'saved_slots', 'down_count',
                                     'manual_boxes', 'distance_m', 'pallet_moves', 'occupied_before', 'occupied_after')})
    (folder / 'summary.json').write_text(json.dumps(dict(records=records, groups=groups), ensure_ascii=False, indent=2), encoding='utf-8')
    columns = ['mode', 'date', 'status', 'algorithm_s', 'generate_s', 'load_s', 'total_s', 'saved_slots', 'down_count',
               'manual_boxes', 'distance_m', 'pallet_moves', 'occupied_before', 'occupied_after', 'run_id', 'error']
    with (folder / 'summary.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(records)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=ROOT / 'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--modes', nargs='+', choices=['deep', 'quick_heuristic', 'quick_ortools'], default=['deep'])
    parser.add_argument('--time-limits', nargs='+', type=float, default=[10])
    parser.add_argument('--deep-backend', choices=['heuristic', 'ortools'], default='heuristic')
    parser.add_argument('--threads', type=int, default=1)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args(argv)
    for limit in args.time_limits:
        deep_planning.DeepOptions(backend=args.deep_backend, time_limit_s=limit, threads=args.threads)
    args.output.mkdir(parents=True, exist_ok=False)
    historical = {k: json.loads((v / 'summary.json').read_text(encoding='utf-8')) for k, v in HISTORY.items()}
    reference = historical['heuristic']['records'][:args.limit]
    code_files = ['apps/relocation_api.py', 'modules/relocation/deep_model.py', 'modules/relocation/deep_planning.py',
                  'solvers/warehouse_relocation_vns.py', 'modules/relocation/quick_model.py',
                  'modules/relocation/planning_service.py', 'solvers/warehouse_relocation_heuristic.py',
                  'solvers/warehouse_relocation_ortools.py', 'tools/benchmark_deep_relocation.py',
                  'modules/relocation/deep_ortools_model.py', 'solvers/warehouse_deep_relocation_ortools.py']
    manifest = dict(started_at=datetime.now().astimezone().isoformat(), command=vars(args),
                    python=platform.python_version(), platform=platform.platform(), processor=platform.processor(),
                    logical_cpus=os.cpu_count(), versions={p: importlib.metadata.version(p) for p in ('ortools', 'pandas', 'openpyxl')},
                    git_head=subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip(),
                    code_sha256={p: digest((ROOT / p).read_bytes()) for p in code_files},
                    history_sha256={k: digest((v / 'summary.json').read_bytes()) for k, v in HISTORY.items()},
                    contract=dict(independent_snapshots=True, repeats=1, seed=0, deep_threads=args.threads, deep_backend=args.deep_backend,
                                  quick_columns=5, quick_tasks=20, compare_to_historical=True, model_modified=False))
    (args.output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    (args.output / 'historical.json').write_text(json.dumps(historical, ensure_ascii=False, indent=2), encoding='utf-8')
    records = []
    original_deep, original_quick = api.plan_deep, api.plan
    jobs = [(m, t) for m in args.modes for t in (args.time_limits if m == 'deep' else [60])]
    for mode, limit in jobs:
        name = f'deep_{"ortools_" if args.deep_backend == "ortools" else ""}{limit:g}s' if mode == 'deep' else mode
        for old in reference:
            start = perf_counter()
            file = args.input / old['filename']
            content = file.read_bytes()
            if digest(content) != old['sha256']:
                raise ValueError(f'{file.name}与历史文件指纹不一致')
            data = load_input('inventory', content, file.name)
            load_s = perf_counter() - start
            old_folder = HISTORY['heuristic'] / 'runs' / old['run_id']
            old_input = json.loads((old_folder / 'input.json').read_text(encoding='utf-8'))
            old_result = json.loads((old_folder / 'result.json').read_text(encoding='utf-8'))
            if data['rows'] != old_input['inventory']:
                raise ValueError(f'{file.name}解析后的库存与历史输入不一致')
            timing = {}

            def timed(function, *values, **kwargs):
                begin = perf_counter()
                try:
                    return function(*values, **kwargs)
                finally:
                    timing['algorithm_s'] = perf_counter() - begin

            config = old_input['effective_options']
            if mode == 'deep':
                request = api.DeepRequest(inventory=data['rows'], settings_scope=old_input['settings_scope'],
                                          options=dict(backend=args.deep_backend, time_limit_s=limit, threads=args.threads, seed=0, layer_weight=config['layer_weight']))
            else:
                backend = mode.removeprefix('quick_')
                config = {k: v for k, v in config.items() if k not in ('max_distance_m','max_manual_boxes','max_tasks')}
                config['backend'] = backend
                request = api.Request(inventory=data['rows'], settings_scope=old_input['settings_scope'], options=old_input['options'])
            record = dict(mode=name, date=old['date'], sha256=old['sha256'], status='failed',
                          load_s=load_s, time_limit_s=limit, historical_input_match=True)
            begin = perf_counter()
            with patch.object(api, 'load_specs', return_value=dict(rows=old_input['specs'])), \
                    patch.object(api, 'read_borrowing', return_value=BorrowingSettings.model_validate(old_input['location_borrowing'])), \
                    patch.object(api, 'read_settings', return_value=BusinessSettings.model_validate(old_input['business_settings'])), \
                    patch.object(api, 'read_solver_settings', return_value={'relocation': config}), \
                    patch.object(api, 'plan_deep', side_effect=lambda *a, **k: timed(original_deep, *a, **k)), \
                    patch.object(api, 'plan', side_effect=lambda *a, **k: timed(original_quick, *a, **k)):
                result = api.generate(request, args.output / 'runs' / name)
            generate_s = perf_counter() - begin
            record.update(run_id=result['run_id'], status=result['status'], algorithm_s=timing.get('algorithm_s'),
                          generate_s=generate_s, total_s=load_s + generate_s, error=result.get('message') if result['status'] != 'feasible' else None)
            if result['status'] == 'feasible':
                summary = result['summary']
                payload = json.loads((args.output / 'runs' / name / result['run_id'] / 'input.json').read_text(encoding='utf-8'))
                try:
                    record['validation'] = validate(payload, result, old_result['warehouse']['layout_revision'])
                    record.update(saved_slots=summary['net_saved_slots'], down_count=record['validation']['down_count'],
                                  manual_boxes=float(summary['manual_boxes']), distance_m=summary['total_distance'],
                                  pallet_moves=summary['pallet_moves'], occupied_before=summary['occupied_before'], occupied_after=summary['occupied_after'],
                                  optimality=result['optimality'], search_stats=result.get('search_stats'),
                                  returned_full_pallets=summary['returned_full_pallets'], aisle_pallets=summary.get('aisle_pallets'),
                                  regroupings=summary.get('regroupings'))
                except (ValueError, RuntimeError, KeyError, TypeError) as error:
                    record.update(status='validation_failed', error=str(error))
            records.append(record)
            save_summary(args.output, records)
            print(json.dumps({k: record.get(k) for k in ('mode','date','status','algorithm_s','total_s','saved_slots','down_count','error')}, ensure_ascii=False), flush=True)
    return int(any(r['status'] != 'feasible' for r in records))


if __name__ == '__main__':
    raise SystemExit(main())
