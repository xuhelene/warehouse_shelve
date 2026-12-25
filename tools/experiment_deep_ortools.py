"""仅三份固定快照：原版、减少辅助变量、合并初解、VNS，30秒单线程。"""
from argparse import Namespace
from collections import Counter
from datetime import datetime
import gc
import importlib.util
import json
from pathlib import Path
import platform
import statistics
from unittest.mock import patch

from solvers import warehouse_deep_relocation_ortools as runtime
from tools.compare_deep_relocation import CODE, METRICS, run_case, score, write
from tools.benchmark_deep_relocation import HISTORY, ROOT, digest, stats


OUTPUT = ROOT / 'results/testing/deep-ortools-optimization-20261224'
DATES = ('2026-09-01', '2026-09-06', '2026-09-12')


def frozen(stage, filename):
    path = OUTPUT / stage / filename
    spec = importlib.util.spec_from_file_location(stage + '_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    root = OUTPUT / 'runs_30s'
    root.mkdir(exist_ok=False)
    functions = {}
    for stage in ('baseline', 'lean'):
        solver = frozen(stage, 'solvers/warehouse_deep_relocation_ortools.py')
        solver.build = frozen(stage, 'modules/relocation/deep_ortools_model.py').build
        functions[stage] = solver.solve
    functions['lean_merge'] = runtime.solve
    files = CODE + ['tools/experiment_deep_ortools.py']
    fingerprints = {p: digest((ROOT / p).read_bytes()) for p in files}
    for filename in files:
        target = root / 'code' / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / filename).read_bytes())
    archive = json.loads((HISTORY['heuristic'] / 'summary.json').read_text(encoding='utf-8'))['records']
    reference = {r['date']: r for r in archive}
    manifest = dict(started_at=datetime.now().astimezone().isoformat(), dates=DATES,
                    time_limit_s=30, threads=1, seed=0, expected_runs=12, repeats=1,
                    code_sha256=fingerprints, python=platform.python_version(),
                    variants=['baseline', 'lean', 'lean_merge', 'VNS'],
                    frozen_sha256={str(p.relative_to(OUTPUT)): digest(p.read_bytes())
                                   for stage in ('baseline', 'lean') for p in (OUTPUT / stage).rglob('*.py')})
    write(root / 'manifest.json', manifest)
    records = []
    for index, day in enumerate(DATES):
        variants = manifest['variants'][index:] + manifest['variants'][:index]
        for order, variant in enumerate(variants, 1):
            if any(digest((ROOT / p).read_bytes()) != value for p, value in fingerprints.items()):
                raise RuntimeError('运行中代码改变，停止混用版本')
            gc.collect()
            folder = root / variant
            folder.mkdir(exist_ok=True)
            args = Namespace(output=folder, input=ROOT / 'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照',
                             time_limit=30, threads=1)
            if variant == 'VNS':
                row = run_case(reference[day], 'heuristic', order, args)
            else:
                with patch.object(runtime, 'solve', functions[variant]):
                    row = run_case(reference[day], 'ortools', order, args)
            row['variant'] = variant
            records.append(row)
            write(root / 'records.json', records)
            print(json.dumps({k: row.get(k) for k in ('date','variant','status',*METRICS,'error')},ensure_ascii=False), flush=True)
    groups = {}
    for variant in manifest['variants']:
        rows = [r for r in records if r['variant'] == variant]
        good = [r for r in rows if r['status'] == 'feasible']
        groups[variant] = dict(passed=len(good), failed=len(rows)-len(good),
                               metrics={k: stats([r[k] for r in good]) for k in METRICS},
                               incumbent_sources=dict(Counter(r['search_stats'].get('incumbent_source','unknown') for r in good)))
    pairs = []
    for day in DATES:
        rows = {r['variant']:r for r in records if r['date']==day}
        if len({r.get('case_sha256') for r in rows.values()}) != 1:
            raise ValueError('配对业务输入不一致')
        if all(r['status']=='feasible' for r in rows.values()):
            pairs.append(dict(date=day, candidate_vs_baseline=score(rows['lean_merge'])<=score(rows['baseline']),
                              candidate_vs_vns='better' if score(rows['lean_merge'])<score(rows['VNS'])
                              else 'equal' if score(rows['lean_merge'])==score(rows['VNS']) else 'worse'))
    write(root / 'summary.json', dict(groups=groups,pairs=pairs))
    manifest.update(finished_at=datetime.now().astimezone().isoformat(), completed=len(records),
                    code_unchanged=all(digest((ROOT / p).read_bytes())==value for p,value in fingerprints.items()))
    write(root / 'manifest.json', manifest)
    return int(any(r['status']!='feasible' for r in records))


if __name__ == '__main__':
    raise SystemExit(main())
