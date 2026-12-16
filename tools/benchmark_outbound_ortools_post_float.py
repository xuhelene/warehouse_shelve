"""浮点修复后的配对复测：原模型、2秒货主预算、精确模型选择及两者叠加。"""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import platform
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import tools.benchmark_outbound_adaptive_synthetic as synth

e = synth.e
p = e.p
REAL_SOLVER = p.OriginalCpSolver
OUT = ROOT / 'results/testing/outbound_ortools_post_float_comparison_20261215'
SLOW = ['2026-09-08', '2026-09-10', '2026-09-15', '2026-09-16', '2026-09-24', '2026-10-09']
VARIANTS = ['baseline', 'budget2', 'adaptive', 'adaptive_budget2']


def save(path, value):
    p.save(path, value)


def read_rows():
    return json.loads((OUT / 'runs.json').read_text(encoding='utf-8')) if (OUT / 'runs.json').exists() else []


def solver_class(observations, capped=False):
    class ObservedSolver(REAL_SOLVER):
        def solve(self, model, solution_callback=None):
            if capped:
                self.parameters.max_time_in_seconds = min(self.parameters.max_time_in_seconds, 2.)
            observations.append(dict(time_limit_s=self.parameters.max_time_in_seconds,
                                     workers=self.parameters.num_search_workers))
            return super().solve(model, solution_callback)
    return ObservedSolver


def execute_business(suite, name, variant, repeat, prepared, layout, scope, flag):
    observations = []
    p.OriginalCpSolver = solver_class(observations)
    p.original_builder = e.adaptive if 'adaptive' in variant else e.original
    p.OUT = OUT / suite / variant
    e.details.clear()
    internal = 'fair2_8' if 'budget2' in variant else 'threads8'
    try:
        row = p.run(name, internal, repeat, prepared, layout, scope, flag)
    finally:
        p.OriginalCpSolver = REAL_SOLVER
    row.update(suite=suite, id=name, variant=variant, model_details=deepcopy(e.details),
               solver_limits=observations, owner_solver_limit_s=2 if 'budget2' in variant else None)
    save(OUT / suite / variant / 'runs' / name / internal / f'{repeat:02d}' / 'metrics.json', row)
    assert row['checked'], row
    assert all(o['workers'] == 8 and o['time_limit_s'] <= (2 if 'budget2' in variant else 10) for o in observations)
    return row


def order_for(repeat):
    k = (repeat - 1) % len(VARIANTS)
    return VARIANTS[k:] + VARIANTS[:k]


def already(rows, suite, name, variant, repeat):
    return any(r['suite'] == suite and r['id'] == name and r['variant'] == variant and r['repeat'] == repeat for r in rows)


def real_cases(repeats):
    rows = read_rows()
    candidates = [r for r in p.old_runs if r['dataset'] == 'customer' and r['mode'] == 'wave']
    rejections = []
    for day in dict.fromkeys(r['id'] for r in candidates):
        old = next(r for r in candidates if r['id'] == day)
        raw_path = p.PRIOR / 'customer' / day / 'wave/runs' / old['run_id'] / 'input.json'
        save(OUT / 'inputs/real_wave' / day / 'input.json', json.loads(raw_path.read_text(encoding='utf-8')))
        try:
            prepared, layout, scope = p.load(day)
        except ValueError as error:
            rejections.append(dict(suite='real_wave', id=day, error=str(error), input_rejected=True,
                                   attempts_per_variant=repeats, solver_called=False))
            save(OUT / 'input_rejections.json', rejections)
            print(f'INPUT REJECTED {day}: {error}', flush=True)
            continue
        save(OUT / 'inputs/real_wave' / day / 'effective_layout.json', dict(slots=layout.slots, nodes=layout.nodes, graph=layout.graph))
        for repeat in range(1, repeats + 1):
            for variant in order_for(repeat):
                if already(rows, 'real_wave', day, variant, repeat):
                    continue
                rows.append(execute_business('real_wave', day, variant, repeat, prepared, layout, scope, 1))
                save(OUT / 'runs.json', rows)
    save(OUT / 'input_rejections.json', rejections)


def business_cases(repeats):
    rows = read_rows()
    for raw_path in sorted((ROOT / 'data/testing/outbound_adaptive_business_20261215').glob('*.json')):
        payload = json.loads(raw_path.read_text(encoding='utf-8'))
        name = payload['id']
        layout = p.WarehouseLayout()
        prepared = p.prepare(payload['inventory'], payload['orders'], payload['specs'], layout, 'picking_path')
        scope = dict(org_code='12', warehouse_code='WH', project_code='12')
        save(OUT / 'inputs/synthetic_business' / name / 'input.json', payload)
        save(OUT / 'inputs/synthetic_business' / name / 'effective_layout.json', dict(slots=layout.slots, nodes=layout.nodes, graph=layout.graph))
        for repeat in range(1, repeats + 1):
            for variant in order_for(repeat):
                if already(rows, 'synthetic_business', name, variant, repeat):
                    continue
                rows.append(execute_business('synthetic_business', name, variant, repeat, prepared, layout, scope,
                                              payload['storeBatchFlag']))
                save(OUT / 'runs.json', rows)


def model_cases(repeats):
    rows = read_rows()
    cases = json.loads(synth.DATA.read_text(encoding='utf-8'))['model_cases']
    synth.OUT = OUT / 'synthetic_model'
    synth.BUILDERS = {v: e.adaptive if 'adaptive' in v else e.original for v in VARIANTS}
    save(OUT / 'inputs/synthetic_model.json', dict(model_cases=cases))
    references = {}
    for case in cases:
        name = case['id']
        oracle = synth.reference(case)
        references[name] = oracle
        save(OUT / 'references.json', references)
        for repeat in range(1, repeats + 1):
            for variant in order_for(repeat):
                if already(rows, 'synthetic_model', name, variant, repeat):
                    continue
                observations = []
                with patch.object(synth.cp_model, 'CpSolver', solver_class(observations, 'budget2' in variant)):
                    row = synth.run_model(case, variant, repeat, oracle)
                row.update(suite='synthetic_model', checked=row['validated'], solver_limits=observations,
                           stages=[], profiles=[])
                save(synth.OUT / 'models' / name / f'{repeat:02d}_{variant}' / 'metrics.json', row)
                rows.append(row)
                save(OUT / 'runs.json', rows)


def environment(real_repeats, synthetic_repeats):
    files = [Path(__file__), ROOT / 'tools/benchmark_outbound_adaptive_synthetic.py',
             ROOT / 'solvers/warehouse_outbound_heuristic.py', ROOT / 'solvers/warehouse_outbound_ortools.py',
             ROOT / 'modules/picking_path/outbound_model.py', ROOT / 'modules/picking_path/outbound_experiment_model.py',
             ROOT / 'results/testing/outbound_ortools_diagnosis_20261207/probe.py',
             ROOT / 'results/testing/outbound_ortools_exact_probe_20261215/probe_exact.py']
    current = dict(python=sys.version, platform=platform.platform(), processor=platform.processor(),
                   ortools=synth.ortools.__version__, request_time_limit_s=10, threads=8,
                   real_repeats=real_repeats, synthetic_repeats=synthetic_repeats, slow_dates=SLOW,
                   variants=VARIANTS, node_limit=14, route_column_limit=1000,
                   budget2='CP-SAT solve max 2 seconds per task, bounded by remaining shared request budget; build and decode share request budget',
                   timing='Entire backend call for real/business; build-hint-solve-decode for fixed-node models. Load, oracle, validation and writes excluded.',
                   source_hashes={str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files})
    path = OUT / 'environment.json'
    if path.exists():
        old = json.loads(path.read_text(encoding='utf-8'))
        assert old['source_hashes'] == current['source_hashes'], '源码发生变化，请使用新的结果目录'
    save(path, current)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--suites', nargs='+', choices=['real', 'business', 'models'], default=['real', 'business', 'models'])
    parser.add_argument('--real-repeats', type=int, default=10)
    parser.add_argument('--synthetic-repeats', type=int, default=3)
    args = parser.parse_args()
    environment(args.real_repeats, args.synthetic_repeats)
    for suite in args.suites:
        {'real': real_cases, 'business': business_cases, 'models': model_cases}[suite](
            args.real_repeats if suite == 'real' else args.synthetic_repeats)


if __name__ == '__main__':
    main()
