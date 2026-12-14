"""COPT波次慢例独立实验：默认19个合成慢例与9月8日真实波次。"""
import argparse
from copy import deepcopy
from datetime import date, datetime
from importlib.metadata import version
import json
import math
from pathlib import Path
import platform
import sys
from time import perf_counter

from core.algorithm_settings import SolverSettings
from solvers import outbound_copt_experiments as backend
from solvers.warehouse_inbound_copt import CoptEnvironmentSession
from tools.benchmark_inbound_copt import statistics
from tools.benchmark_outbound_copt import boxes, save, table
from tools.outbound_benchmark_validation import validate
from tools.outbound_customer_cases import load_cases, prepare_case


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'data/testing/outbound_copt_slow_case_ids.json'


def selected_cases(args):
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    cases = []
    if args.suite in ('all', 'scenarios'):
        paths = [args.input] if args.input else [ROOT / f'data/testing/outbound_{kind}_cases.json'
                                               for kind in ('requirement', 'distribution')]
        synthetic = []
        for path in paths:
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            synthetic.extend(value if isinstance(value, list) else [value])
        wanted = set(args.case_ids or ([] if args.input else manifest['scenario_ids']))
        if wanted - {c['id'] for c in synthetic}:
            raise ValueError('找不到场景：' + ', '.join(sorted(wanted - {c['id'] for c in synthetic})))
        cases.extend(c for c in synthetic if not wanted or c['id'] in wanted)
    if args.suite in ('all', 'daily'):
        dates = args.dates or list(map(date.fromisoformat, manifest['daily_dates']))
        daily, _ = load_cases(args.data_dir, args.specs, min(dates), max(dates))
        wanted = set(map(str, dates))
        selected = [c for c in daily if c.get('date') in wanted]
        if wanted - {c['date'] for c in selected}:
            raise ValueError('所选日期没有可测试波次：' + ', '.join(sorted(wanted - {c['date'] for c in selected})))
        cases.extend(selected)
    if not cases or len({c['id'] for c in cases}) != len(cases):
        raise ValueError('测试场景为空或存在重复ID')
    return cases


def run(case, args, config, variant, target, session):
    metrics = dict(passed=False, applicable=True, variant=variant, environment_reused=session.env is not None)
    result = None
    try:
        tick = perf_counter()
        stock, orders, caps, layout, other = prepare_case(case)
        metrics['prepare_s'] = perf_counter() - tick
        original = deepcopy((stock, orders, caps))
        tick = perf_counter()
        try:
            result = backend.solve(stock, orders, caps, layout, config, variant=variant, session=session,
                                   route_node_limit=args.route_node_limit, route_column_limit=args.route_column_limit)
        finally:
            metrics['seconds'] = perf_counter() - tick
        if (stock, orders, caps) != original:
            raise ValueError('实验修改了输入快照')
        validate(stock, orders, caps, layout, 1, result)
        stages = result['solver_stages']
        ratios = {(r['owner_code'], r['sku_id']): r['conversion_ratio'] for r in orders}
        metrics.update(passed=True, status=result['status'], distance=result['total_distance'],
                       initial_distance=result['search']['initial_distance'],
                       fulfilled_boxes=boxes(result['picks']),
                       shortage_boxes=boxes(result['shortages'], 'shortage_quantity', 'sku_code', ratios),
                       model_stages=len(stages), no_model=not stages,
                       all_submodels_proven=bool(stages) and all(s['proven'] for s in stages),
                       fallback=any(s['used_baseline'] for s in stages),
                       timeout=bool(result['search']['time_limit_reached']),
                       applicable=not any(s['status'] == 'experiment_limit' for s in stages),
                       modeling_s=sum(s['modeling_s'] for s in stages), optimizer_s=sum(s['optimizer_s'] for s in stages),
                       dynamic_cuts=sum(s['dynamic_cuts'] for s in stages),
                       max_task_nodes=max((s['pick_nodes'] for s in stages), default=0),
                       limit_reasons=[s['limit_reason'] for s in stages if 'limit_reason' in s], stages=stages,
                       checkpoints=backend.checkpoints(result, metrics['seconds'], args.checkpoints))
        result['remaining_inventory'].extend(deepcopy(other))
    except Exception as error:
        metrics['error'] = f'{type(error).__name__}: {error}'
        session.invalidate()
    save(target / 'result.json', result or dict(status='failed', error=metrics.get('error')))
    save(target / 'metrics.json', metrics)
    return metrics


def summarize(rows):
    summaries = {}
    for variant in dict.fromkeys(r['variant'] for r in rows):
        group = [r for r in rows if r['variant'] == variant]
        valid = [r for r in group if r['passed'] and r['applicable']]
        summaries[variant] = dict(requested=len(group), business_passed=sum(r['passed'] for r in group),
            experiment_limited=sum(not r['applicable'] for r in group), errors=sum(not r['passed'] for r in group),
            comparable_calls=statistics([r['seconds'] for r in valid]), within_5_s=sum(r['seconds'] <= 5 for r in valid),
            proven=sum(r['all_submodels_proven'] for r in valid), fallback=sum(r['fallback'] for r in valid),
            timeout=sum(r['timeout'] for r in valid))
    return summaries


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', choices=('all', 'daily', 'scenarios'), default='all')
    parser.add_argument('--variants', choices=backend.VARIANTS, nargs='+', default=list(backend.VARIANTS[:-1]))
    parser.add_argument('--case-ids', nargs='+')
    parser.add_argument('--dates', type=date.fromisoformat, nargs='+')
    parser.add_argument('--input', type=Path)
    parser.add_argument('--data-dir', type=Path, default=ROOT / 'data/武汉联众_20260901-20261009_每日库存与订单')
    parser.add_argument('--specs', type=Path, default=ROOT / 'data/sku.xlsx')
    parser.add_argument('--time-limit', type=float, default=10)
    parser.add_argument('--threads', type=int, default=8)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--checkpoints', type=float, nargs='+', default=[1, 3, 5])
    parser.add_argument('--route-node-limit', type=int, default=14)
    parser.add_argument('--route-column-limit', type=int, default=20000)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--list-cases', action='store_true', help='仅核对输入清单，不创建COPT环境')
    args = parser.parse_args(argv)
    try:
        config = SolverSettings(backend='copt', time_limit_s=args.time_limit, threads=args.threads, mip_gap=0).model_dump()
        if args.repeats < 1 or not 1 <= args.route_node_limit <= 20 or args.route_column_limit < 1:
            raise ValueError('重复次数/候选上限须为正，路线节点上限须为1—20')
        if any(not math.isfinite(t) or t <= 0 for t in args.checkpoints):
            raise ValueError('采样时刻必须为有限正数')
        if len(set(args.variants)) != len(args.variants):
            raise ValueError('实验版本不能重复')
        cases = selected_cases(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    if args.list_cases:
        print(json.dumps(dict(cases=len(cases), ids=[c['id'] for c in cases], variants=args.variants), ensure_ascii=False, indent=2))
        return 0
    folder = args.output or ROOT / 'results/testing' / datetime.now().strftime('copt_outbound_experiments_%Y%m%d_%H%M%S_%f')
    folder.mkdir(parents=True, exist_ok=False)
    environment = dict(python=sys.version, platform=platform.platform(), coptpy=version('coptpy'),
        config=config, repeats=args.repeats, variants=args.variants, checkpoints=args.checkpoints,
        route_node_limit=args.route_node_limit, route_column_limit=args.route_column_limit,
        timing_scope='entire business backend call, including model construction and callback overhead; excludes input IO and independent validation',
        checkpoint_scope='same-run latest solver observation at or before checkpoint; candidate not independently validated until final result',
        business_mode='wave; same date, warehouse and project, owners isolated')
    save(folder / 'environment.json', environment)
    rows, checkpoint_rows, comparisons = [], [], []
    session = CoptEnvironmentSession()
    print(f'Results: {folder}', flush=True)
    try:
        tick = perf_counter()
        try:
            session.acquire(backend.load_copt()[0])
        except Exception as error:
            save(folder / 'startup_error.json', dict(error=f'{type(error).__name__}: {error}'))
            print(f'COPT environment failed: {error}', flush=True)
            return 2
        environment['environment_init_s'] = perf_counter() - tick
        save(folder / 'environment.json', environment)
        for index, case in enumerate(cases):
            home = folder / f'{index:03d}'
            home.mkdir()
            save(home / 'input.json', case)
            for repeat in range(1, args.repeats + 1):
                # 轮换执行顺序，避免所有版本始终处在相同的预热/负载位置。
                offset = (index + repeat - 1) % len(args.variants)
                sequence = args.variants[offset:] + args.variants[:offset]
                paired = {}
                for variant in sequence:
                    target = home / f'{repeat:02d}_{variant}'
                    target.mkdir()
                    row = run(case, args, config, variant, target, session)
                    row.update(id=case['id'], case_index=index, repeat=repeat)
                    paired[variant] = row
                    rows.append(row)
                    for sample in row.get('checkpoints', []):
                        checkpoint_rows.append(dict(id=case['id'], repeat=repeat, variant=variant, **sample))
                    label = 'ERROR' if not row['passed'] else 'LIMIT' if not row['applicable'] else 'PASS'
                    print(f"{label} {case['id']} #{repeat} {variant}: {row.get('seconds', 0):.4f}s "
                          f"distance={row.get('distance', '-')} proven={row.get('all_submodels_proven', False)} "
                          f"fallback={row.get('fallback', False)} {row.get('error', '')} {'; '.join(row.get('limit_reasons', []))}", flush=True)
                    save(folder / 'runs.json', rows)
                    save(folder / 'summary.json', summarize(rows))
                    table(folder / 'comparison.csv', rows)
                    table(folder / 'checkpoints.csv', checkpoint_rows)
                    if not row['passed']:
                        return 1
                current = paired.get('current')
                if current and current['passed']:
                    for variant, row in paired.items():
                        if row['passed']:
                            match = all(row[k] == current[k] for k in ('fulfilled_boxes', 'shortage_boxes'))
                            comparisons.append(dict(id=case['id'], repeat=repeat, variant=variant, quantities_match=match,
                                comparable=row['applicable'] and current['applicable'], current_s=current['seconds'], experiment_s=row['seconds'],
                                distance_delta=row['distance'] - current['distance']))
                            if not match:
                                raise ValueError('实验与当前模型的选货/缺货量不一致')
                    table(folder / 'paired_comparison.csv', comparisons)
    finally:
        try:
            session.close()
        finally:
            save(folder / 'copt_environment.json', session.stats)
    print(f'Summary: {folder / "summary.json"}', flush=True)
    return int(any(not row['passed'] for row in rows) or bool(session.stats['cleanup_errors']))


if __name__ == '__main__':
    raise SystemExit(main())
