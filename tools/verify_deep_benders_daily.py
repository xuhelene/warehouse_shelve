"""39 份原库存逐日配对。一次只运行一个后端，按日期交替先后顺序。"""
from argparse import Namespace
from datetime import datetime
import gc
import json
import os
import platform
from time import perf_counter
import traceback
from unittest.mock import patch

import ortools
from ortools.sat.python import cp_model

from tools.benchmark_deep_relocation import ROOT, HISTORY, digest
from tools.compare_deep_relocation import CODE, run_case, write
from solvers import warehouse_deep_relocation_packing


OUT = ROOT/'results/testing/deep-benders-vns-daily-20261225'
DATA = ROOT/'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照'
FILES = CODE + ['modules/relocation/deep_packing_model.py', 'solvers/warehouse_deep_relocation_packing.py',
                'solvers/warehouse_deep_relocation_benders.py', 'tools/verify_deep_benders_daily.py']
BACKENDS = ('ortools_packing', 'heuristic')


def now():
    return datetime.now().astimezone().isoformat()


def main():
    archive = json.loads((HISTORY['heuristic']/'summary.json').read_text(encoding='utf8'))['records']
    assert len(archive) == len({r['date'] for r in archive}) == 39
    assert all(digest((DATA/r['filename']).read_bytes()) == r['sha256'] for r in archive)
    hashes = {f:digest((ROOT/f).read_bytes()) for f in FILES}
    args = Namespace(output=OUT, input=DATA, time_limit=30, threads=1, mip_gap=0)
    if (OUT/'manifest.json').exists():
        manifest = json.loads((OUT/'manifest.json').read_text(encoding='utf8'))
        assert hashes == manifest['code_sha256']
    else:
        manifest = dict(started_at=now(), expected_runs=78, repeats=1, seed=0, threads=1, shared_s=30,
                        concurrent_runs=1, mip_gap=0, alternating=True, code_sha256=hashes,
                        dates=[r['date'] for r in archive], python=platform.python_version(),
                        ortools=ortools.__version__, processor=platform.processor(), cpu_count=os.cpu_count())
        for f in FILES:
            target = OUT/'code'/f
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT/f).read_bytes())
        write(OUT/'manifest.json', manifest)
    rows = []
    for index, old in enumerate(archive):
        for order, backend in enumerate(BACKENDS if index%2 == 0 else BACKENDS[::-1], 1):
            day = old['date']
            folder = OUT/day/backend
            if (folder/'record.json').exists():
                rows.append(json.loads((folder/'record.json').read_text(encoding='utf8')))
                continue
            if not all(digest((ROOT/f).read_bytes()) == h for f,h in hashes.items()):
                raise RuntimeError('运行期间源码变化，停止混用版本')
            gc.collect()
            captures = []

            class Capture(cp_model.CpSolver):
                def solve(self, model, solution_callback=None):
                    self.parameters.log_search_progress = True
                    self.parameters.log_to_stdout = False
                    self.parameters.log_to_response = True
                    start = perf_counter()
                    status = super().solve(model, solution_callback)
                    info = dict(outer_s=perf_counter()-start, native_s=self.wall_time,
                                workers=self.parameters.num_search_workers, status=self.status_name(status),
                                value=self.objective_value, bound=self.best_objective_bound)
                    captures.append((info, model.proto.SerializeToString(), self.response_proto.SerializeToString(),
                                     self.response_proto.solve_log, str(self.parameters)))
                    return status

            start = now()
            try:
                with patch.object(cp_model, 'CpSolver', Capture):
                    row = run_case(old, backend, order, args)
            except Exception as exc:
                row = dict(date=day, backend=backend, status='failed', error=str(exc), trace=traceback.format_exc())
            row.update(started_at=start, finished_at=now(), native=[c[0] for c in captures])
            for n, (_, model, response, log, params) in enumerate(captures, 1):
                path = folder/f'native_{n}'
                path.mkdir(parents=True,exist_ok=True)
                (path/'model.pb').write_bytes(model)
                (path/'response.pb').write_bytes(response)
                (path/'search.log').write_text(log, encoding='utf8')
                (path/'parameters.txt').write_text(params, encoding='utf8')
            write(folder/'record.json', row)
            rows.append(row)
            write(OUT/'records.json', rows)
            print(now(), len(rows), day, backend, row['status'], row.get('down_count'), row.get('source_count'),
                  row.get('optimality'), row.get('algorithm_s'), row.get('error',''), flush=True)
    manifest.update(finished_at=now(), completed_runs=len(rows), native_calls=sum(len(r['native']) for r in rows),
                    code_unchanged=all(digest((ROOT/f).read_bytes())==h for f,h in hashes.items()))
    write(OUT/'manifest.json',manifest)
    return int(any(r['status']!='feasible' for r in rows))


if __name__ == '__main__':
    raise SystemExit(main())
