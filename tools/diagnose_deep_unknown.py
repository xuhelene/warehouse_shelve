"""三份原样本的UNKNOWN诊断；生产调用不改hint，离线重放隔离hint与预处理。"""
from argparse import Namespace
from datetime import datetime
import json
import platform
from time import perf_counter
from unittest.mock import patch

from ortools.sat.python import cp_model
from solvers import warehouse_deep_relocation_ortools as runtime
from modules.relocation.deep_planning import evaluator, decode, replay
from tools.compare_deep_relocation import CODE, run_case, write
from tools.benchmark_deep_relocation import ROOT, HISTORY, digest
from tools.deep_hint_audit import audit_hint, put_complete_hint

OUTPUT = ROOT / 'results/testing/deep-cpsat-unknown-diagnosis-20261224'
DATES = ('2026-09-01', '2026-09-06', '2026-09-12')
NativeSolver = cp_model.CpSolver


def logged_solve(solver, model, folder):
    solver.parameters.log_search_progress = True
    solver.parameters.log_to_stdout = False
    solver.parameters.log_to_response = True
    start = perf_counter()
    status = NativeSolver.solve(solver, model)
    outer = perf_counter()-start
    response = solver.response_proto
    folder.mkdir(parents=True, exist_ok=True)
    (folder/'search.log').write_text(response.solve_log, encoding='utf-8')
    (folder/'model.pb').write_bytes(model.proto.SerializeToString())
    (folder/'parameters.txt').write_text(str(solver.parameters), encoding='utf-8')
    info = dict(status=solver.status_name(status), requested_s=solver.parameters.max_time_in_seconds,
                workers=solver.parameters.num_search_workers, native_wall_s=solver.wall_time,
                outer_s=outer, branches=solver.num_branches, conflicts=solver.num_conflicts,
                solution_variables=len(response.solution), solution_info=response.solution_info,
                objective=solver.objective_value, bound=solver.best_objective_bound,
                deterministic_time=response.deterministic_time,
                search_started='Starting search at' in response.solve_log,
                stopped_after_presolve='Stopped after presolve' in response.solve_log)
    write(folder/'native.json',info)
    return status, info


def main():
    OUTPUT.mkdir(parents=True, exist_ok=False)
    files=CODE+['tools/deep_hint_audit.py','tools/diagnose_deep_unknown.py']
    fingerprints={p:digest((ROOT/p).read_bytes()) for p in files}
    for p in files:
        target=OUTPUT/'code'/p
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes((ROOT/p).read_bytes())
    manifest=dict(started_at=datetime.now().astimezone().isoformat(), dates=DATES,
                  python=platform.python_version(), time_limit_s=30, threads=1, seed=0,
                  max_native_calls=12, code_sha256=fingerprints,
                  replay='same captured model and native budget; cached initializer/model, not end-to-end comparison',
                  modes=['production_partial','complete','fixed_complete','complete_no_presolve'])
    write(OUTPUT/'manifest.json',manifest)
    reference={r['date']:r for r in json.loads((HISTORY['heuristic']/'summary.json').read_text(encoding='utf-8'))['records']}
    records=[]
    for day in DATES:
        folder=OUTPUT/day
        captured=[]
        context={}
        original_build, original_hints=runtime.build,runtime.add_hints

        def build(*args,**kwargs):
            result=original_build(*args,**kwargs)
            context.update(stock=args[0],layout=args[1],sources=args[2],floors=args[3],targets=args[4],groups=result[1])
            return result

        def hints(model,groups,tasks,sources):
            original_hints(model,groups,tasks,sources)
            context['tasks']=tasks

        class CaptureSolver(NativeSolver):
            def solve(self,model,solution_callback=None):
                if len(captured):
                    raise RuntimeError('意外增加求解阶段，停止超出诊断预算')
                captured.append((model.clone(),str(self.parameters)))
                status,info=logged_solve(self,model,folder/'production_partial')
                context['native']=info
                return status

        args=Namespace(output=folder,input=ROOT/'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照',time_limit=30,threads=1)
        with patch.object(runtime,'build',build),patch.object(runtime,'add_hints',hints),patch.object(cp_model,'CpSolver',CaptureSolver):
            row=run_case(reference[day],'ortools',1,args)
        write(folder/'production.json',row)
        if row['status']!='feasible' or not captured:
            raise RuntimeError(f'{day}生产路径失败：{row.get("error")}')
        model,parameters=captured[0]
        values,audit=audit_hint(model)
        write(folder/'hint_audit.json',audit)
        if not audit['valid']:
            raise RuntimeError(f'{day}补全hint不满足原始模型，保留证据并停止重放')
        state=[]
        for group in context['groups']:
            members=[s for s,x in group['choices'].items() if values[x.index]]
            if members:
                origin=next((s for s,x in group['origins'].items() if values[x.index]),members[0])
                members.remove(origin)
                state.append((group['floor'],(origin,*members)))
        evaluate=evaluator(context['stock'],context['layout'],context['sources'],context['floors'],context['targets'],float('inf'))
        mapped=evaluate(tuple(state))
        if mapped is None:
            raise RuntimeError('hint还原业务方案失败')
        decode(mapped['tasks'],context['stock'])
        _,replayed_score=replay(context['stock'],mapped['tasks'],context['layout'])
        if replayed_score!=mapped['score']:
            raise RuntimeError('hint还原方案与独立动作重放不一致')
        mapping=dict(original_score=row['search_stats']['pre_cp_score'],mapped_score=mapped['score'],
                     mapped_down=-mapped['score'][0],model_down=-audit['objective'],
                     source_selections=sum(len(s) for _,s in state),groups=len(state),
                     original_tasks=context['tasks'],mapped_tasks=mapped['tasks'],physical_replay=True)
        write(folder/'mapping.json',mapping)
        if -mapped['score'][0]!=-audit['objective'] or str(mapped['score'][0])!=str(row['search_stats']['pre_cp_score'][0]):
            raise RuntimeError('数量映射不一致')
        modes={'production_partial':context['native']}
        from google.protobuf import text_format
        for mode in ('complete','fixed_complete','complete_no_presolve'):
            replay=model.clone()
            put_complete_hint(replay,values)
            solver=NativeSolver()
            text_format.Parse(parameters,solver.parameters)
            if mode=='fixed_complete':
                solver.parameters.fix_variables_to_their_hinted_value=True
            if mode=='complete_no_presolve':
                solver.parameters.cp_model_presolve=False
            _,info=logged_solve(solver,replay,folder/mode)
            modes[mode]=info
            print(json.dumps(dict(date=day,mode=mode,**info),ensure_ascii=False),flush=True)
        records.append(dict(date=day,production=row,audit=audit,modes=modes))
        write(OUTPUT/'records.json',records)
        print(json.dumps(dict(date=day,audit=audit,mapping_down=mapping['mapped_down']),ensure_ascii=False),flush=True)
    manifest.update(finished_at=datetime.now().astimezone().isoformat(),completed_native_calls=sum(len(r['modes']) for r in records),
                    code_unchanged=all(digest((ROOT/p).read_bytes())==h for p,h in fingerprints.items()))
    write(OUTPUT/'manifest.json',manifest)


if __name__=='__main__':
    main()
