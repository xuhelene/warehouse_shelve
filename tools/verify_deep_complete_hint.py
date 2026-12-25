"""原三份库存各运行一次30秒单线程，区分hint装载与CP实际改善。"""
from argparse import Namespace
from datetime import datetime
import gc
import importlib.metadata
import json
import platform
import re
from time import perf_counter
from unittest.mock import patch

from ortools.sat.python import cp_model
from tools.benchmark_deep_relocation import ROOT, HISTORY, digest
from tools.compare_deep_relocation import CODE, run_case, write

OUTPUT = ROOT/'results/testing/deep-cpsat-complete-hint-20261224'
DATES = ('2026-09-01','2026-09-06','2026-09-12')
NativeSolver = cp_model.CpSolver


def main(output=OUTPUT, *, extra_code=(), hypotheses=None, baseline='previous three-case diagnosis; not rerun',
         backend='ortools', mip_gap=.005):
    root=output/'runs_30s'
    root.mkdir(parents=True,exist_ok=False)
    files=CODE+['tools/verify_deep_complete_hint.py',*extra_code]
    fingerprints={p:digest((ROOT/p).read_bytes()) for p in files}
    for p in files:
        target=root/'code'/p
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes((ROOT/p).read_bytes())
    manifest=dict(started_at=datetime.now().astimezone().isoformat(),dates=DATES,expected_runs=3,
                  shared_time_limit_s=30,threads=1,seed=0,repeats=1,concurrent_runs=1,
                  python=platform.python_version(),ortools=importlib.metadata.version('ortools'),
                  code_sha256=fingerprints,baseline=baseline,
                  backend=backend,mip_gap=mip_gap,standalone_vns='not rerun',
                  hypotheses=hypotheses or ['complete feasible hint accepted','basic presolve retained, probing disabled',
                                           'actual search starts; CP business improvement measured separately'])
    write(root/'manifest.json',manifest)
    archive={r['date']:r for r in json.loads((HISTORY['heuristic']/'summary.json').read_text(encoding='utf-8'))['records']}
    records=[]
    for day in DATES:
        if any(digest((ROOT/p).read_bytes())!=h for p,h in fingerprints.items()):
            raise RuntimeError('源代码发生变化，停止混用版本')
        captures=[]

        class CaptureSolver(NativeSolver):
            def solve(self,model,solution_callback=None):
                self.parameters.log_search_progress=True
                self.parameters.log_to_stdout=False
                self.parameters.log_to_response=True
                begin=perf_counter()
                status=NativeSolver.solve(self,model,solution_callback)
                outer=perf_counter()-begin
                response=self.response_proto
                log=response.solve_log
                search=re.search(r'Starting search at ([\d.]+)s',log)
                native=dict(status=self.status_name(status),native_wall_s=self.wall_time,outer_s=outer,
                            requested_s=self.parameters.max_time_in_seconds,workers=self.parameters.num_search_workers,
                            complete_feasible_hint='The solution hint is complete and is feasible.' in log,
                            search_started=bool(search),search_start_s=float(search[1]) if search else None,
                            stopped_after_presolve='Stopped after presolve.' in log,
                            probe_lines=[line for line in log.splitlines() if 'CpModelPresolver::Probe]' in line],
                            branches=self.num_branches,conflicts=self.num_conflicts,
                            solution_info=response.solution_info,solution_variables=len(response.solution))
                captures.append(dict(info=native,log=log,model=model.proto.SerializeToString(),
                                     response=response.SerializeToString(),parameters=str(self.parameters)))
                return status

        gc.collect()
        args=Namespace(output=root/day,input=ROOT/'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照',
                       time_limit=30,threads=1,mip_gap=mip_gap)
        with patch.object(cp_model,'CpSolver',CaptureSolver):
            row=run_case(archive[day],backend,1,args)
        row['native']=[c['info'] for c in captures]
        for index,capture in enumerate(captures):
            folder=root/day/f'native_{index+1}'
            folder.mkdir(parents=True,exist_ok=False)
            (folder/'search.log').write_text(capture['log'],encoding='utf-8')
            (folder/'model.pb').write_bytes(capture['model'])
            (folder/'response.pb').write_bytes(capture['response'])
            (folder/'parameters.txt').write_text(capture['parameters'],encoding='utf-8')
            write(folder/'native.json',capture['info'])
        records.append(row)
        write(root/'records.json',records)
        print(json.dumps(dict(date=day,status=row['status'],down=row.get('down_count'),saved=row.get('saved_slots'),
                              manual=row.get('exact_manual_boxes'),plan_s=row.get('algorithm_s'),
                              pre_cp=row.get('search_stats',{}).get('pre_cp_score'),
                              cp_improvements=row.get('search_stats',{}).get('cp_improvements'),native=row['native']),
                         ensure_ascii=False),flush=True)
    manifest.update(finished_at=datetime.now().astimezone().isoformat(),completed_runs=len(records),
                    native_calls=sum(len(r['native']) for r in records),
                    code_unchanged=all(digest((ROOT/p).read_bytes())==h for p,h in fingerprints.items()))
    write(root/'manifest.json',manifest)
    return int(any(r['status']!='feasible' for r in records))


if __name__=='__main__':
    raise SystemExit(main())
