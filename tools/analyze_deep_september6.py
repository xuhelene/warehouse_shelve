"""原三份日志归因；9月6日静态核验最多4组重排反例，新增Solve为0。"""
from collections import Counter
from copy import deepcopy
from fractions import Fraction
from itertools import combinations, permutations
import json
from time import monotonic

from core.business_settings import BusinessSettings, apply_rules
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.quick_model import prepare_inventory
from modules.relocation.deep_model import prepare, summarize, packing_summaries
from modules.relocation.deep_planning import evaluator, decode, replay
from modules.relocation.deep_ortools_model import build
from solvers.warehouse_deep_relocation_local import residual
from solvers.warehouse_deep_relocation_ortools import add_hints
from tools.benchmark_deep_relocation import ROOT, digest, validate
from tools.compare_deep_relocation import CODE, write

RUNS=ROOT/'results/testing/deep-cpsat-local-iterative-20261225/runs_30s'
OUTPUT=ROOT/'results/testing/deep-cpsat-sep06-diagnosis-20261225/static_v2'


def as_state(value):
    return tuple((floor,tuple(members)) for floor,members in value)


def main():
    OUTPUT.mkdir(parents=True,exist_ok=False)
    files=CODE+['tools/analyze_deep_september6.py']
    hashes={p:digest((ROOT/p).read_bytes()) for p in files}
    manifest=json.loads((RUNS/'manifest.json').read_text(encoding='utf-8'))
    assert all(hashes[p]==h for p,h in manifest['code_sha256'].items() if p in hashes)
    write(OUTPUT/'contract.json',dict(solver_calls=0,new_vns_calls=0,dates=manifest['dates'],
                                    code_sha256=hashes,source_runs=str(RUNS.relative_to(ROOT)),
                                    checks='log attribution and bounded static rearrangement feasibility; no optimization run'))
    records=json.loads((RUNS/'records.json').read_text(encoding='utf-8'))
    timing=[]
    for row in records:
        local=row['search_stats']['local_repair']; phases=[p for n in local['neighborhoods'] for p in n['phases']]
        phase_s={name:sum(p['solve_s'] for p in phases if p['name']==name)
                 for name in ('down_count','manual_boxes','regroupings','distance_mm')}
        timing.append(dict(date=row['date'],neighborhoods=len(local['neighborhoods']),
                           phase_s=phase_s,repair_s=local['elapsed_s'],model_s=local['model_s'],
                           hint_s_by_phase={name:sum(p['hint_s'] for p in phases if p['name']==name) for name in phase_s},
                           focuses=dict(Counter(n['focus'] for n in local['neighborhoods'])),
                           quantity_proven=sum(p.get('local_proven',False) for p in phases if p['name']=='down_count'),
                           quantity_calls=sum(p['name']=='down_count' for p in phases)))
    write(OUTPUT/'timing.json',timing)
    row=next(r for r in records if r['date']=='2026-09-06')
    folder=RUNS/row['date']/'runs/ortools'/row['run_id']
    payload=json.loads((folder/'input.json').read_text(encoding='utf-8'))
    result=json.loads((folder/'result.json').read_text(encoding='utf-8'))
    historical_root=ROOT/'results/testing/deep-ortools-vns-warm-20261224/runs_30s'
    old=next(r for r in json.loads((historical_root/'records.json').read_text(encoding='utf-8'))
             if r['date']==row['date'] and r['variant']=='VNS')
    assert old['case_sha256']==row['case_sha256']
    historical=json.loads((historical_root/'VNS/runs/heuristic'/old['run_id']/'result.json').read_text(encoding='utf-8'))
    history_validation=validate(payload,historical,result['warehouse']['layout_revision'])
    with use_scope(payload['settings_scope']):
        project=result['project_name']; layout=WarehouseLayout(payload['effective_options']['layer_weight'])
        validate_projects(payload['inventory'],[r for r in payload['inventory'] if r['project_name']==project][:1],layout)
        borrowing=BorrowingSettings.model_validate(payload['location_borrowing'])
        layout.borrowed_slots={s for s,v in layout.slots.items() if v['project_name']!=project and borrowing.enabled
                               and any(r.contains(v) for r in borrowing.ranges)}
        layout.inbound_allowed={s for s,v in layout.slots.items() if v['project_name']==project}|layout.borrowed_slots
        stock=prepare_inventory(payload['inventory'],payload['specs'],layout,project)
        apply_rules(layout,[r for r in stock if r['project_name']==project],BusinessSettings.model_validate(payload['business_settings']))
        sources,floors,targets,_=prepare(stock,layout,project)
        evaluate=evaluator(stock,layout,sources,floors,targets,float('inf'))
        current=as_state(row['search_stats']['local_repair']['neighborhoods'][-1]['after_state'])
        base=evaluate(current); tasks=base['tasks']
        summaries={s:summarize(ids,stock) for s,ids in sources.items()}
        settled={s for t in tasks if not t['returns_full_pallet'] for s in t['source_slots']}
        old_settled={s for t in historical['tasks'] if not t['returns_full_pallet'] for s in t['source_slots']}
        wanted=sorted(old_settled-settled); extra=sorted(settled-old_settled)
        pending=[s for s in sources if s not in settled]
        coverage=[]; previous=as_state(row['search_stats']['pre_cp_state'])
        for entry in row['search_stats']['local_repair']['neighborhoods']:
            released={i-1 for i in entry['released']}
            coverage.append(dict(attempt=entry['attempt'],focus=entry['focus'],released=entry['released'],
                                 released_floors=entry['released_floors'],released_members=[s for _,ss in entry['initial_local_state'] for s in ss],
                                 pending=[s for s in sources if s not in {x for t in evaluate(previous)['tasks']
                                                                         if not t['returns_full_pallet'] for x in t['source_slots']}],
                                 quantity=[{k:p.get(k) for k in ('status','value','bound','local_proven','solve_s')}
                                           for p in entry['phases'] if p['name']=='down_count'],
                                 fee_s=sum(p['solve_s'] for p in entry['phases'] if p['name']!='down_count')))
            previous=as_state(entry['after_state'])
        witness=None
        counts=dict(pair_checks=0,pair_mergeable=0,triple_checks=0,bipartitions=0,candidate_checks=0)
        cache={}; until=monotonic()+30
        def tail(members):
            key=tuple(sorted(members))
            if key not in cache:
                shape=packing_summaries([summaries[s] for s in key])
                cache[key]=shape is not None and not shape['returns_full_pallet']
            return cache[key]
        def partitions(members):
            # 不可同托关系的二着色只作必要剪枝，最终仍用原业务函数核验。
            adjacency={s:[v for v in members if v!=s and not tail((s,v))] for s in members}
            colors={}; components=[]
            for s in members:
                if s in colors:
                    continue
                colors[s]=0; stack=[s]; component=[]
                while stack:
                    a=stack.pop(); component.append(a)
                    for b in adjacency[a]:
                        if b in colors and colors[b]==colors[a]:
                            return
                        if b not in colors:
                            colors[b]=1-colors[a]; stack.append(b)
                components.append(([s for s in component if colors[s]==0],[s for s in component if colors[s]==1]))
            for flips in range(1<<max(0,len(components)-1)):
                left=[];right=[]
                for i,(a,b) in enumerate(components):
                    x,y=(b,a) if i and (flips>>(i-1))&1 else (a,b)
                    left+=x;right+=y
                if left and right and tail(left) and tail(right):
                    yield tuple(left),tuple(right)
        def consider(drop, selected, parts):
            fixed=tuple(pair for i,pair in enumerate(current) if i not in selected)
            members=(*parts,(wanted[0],),(wanted[1],))
            for places in permutations([tasks[i]['floor_slot'] for i in sorted(selected)]):
                proposal=tuple(zip(places,members))
                if any(f not in evaluate.source_targets[s] for f,ss in proposal for s in ss):
                    continue
                counts['candidate_checks']+=1
                value=evaluate(fixed+proposal)
                if value is None or value['score'][0]>=base['score'][0]:
                    continue
                proposed=deepcopy(value['tasks']); decode(proposed,stock)
                after,checked=replay(stock,proposed,layout)
                assert checked==value['score']
                _,pool,original,available,initial=residual(tasks,selected,sources,floors,targets,evaluate.source_targets)
                local_evaluate=evaluator(stock,layout,pool,original,available,float('inf'))
                model,groups,_,objectives,scale=build(stock,layout,pool,original,available,monotonic()+30)
                model.add(objectives[0]<=local_evaluate(initial)['score'][0]);model.minimize(objectives[0])
                hint=add_hints(model,groups,local_evaluate(proposal)['tasks'],pool,monotonic()+30)
                assert hint['valid']
                signature=tuple(sorted(current[i] for i in selected))
                matching=[n['attempt'] for n in row['search_stats']['local_repair']['neighborhoods']
                          if tuple(sorted(as_state(n['initial_local_state'])))==signature]
                occupied=lambda x:len({r['slot_id'] for r in x if r['base_quantity'] and r['slot_id'] in layout.slots})
                found=dict(released_indices=[i+1 for i in sorted(selected)],
                           released_state=[current[i] for i in sorted(selected)],replacement=proposal,
                           dropped_source=tasks[drop]['source_slots'],added_sources=wanted,
                           before_score=base['score'],after_score=checked,
                           saved_slots=occupied(stock)-occupied(after),replay=True,model_hint_valid=True,
                           hint_variables=hint['completed'],model_variables=len(model.proto.variables),
                           matching_observed_neighborhoods=matching)
                write(OUTPUT/'witness-state.json',dict(state=fixed+proposal,tasks=proposed,summary=found))
                return found
        pure=[i for i,t in enumerate(tasks) if not t['original_floor_indices'] and not t['returns_full_pallet']]
        for drop in pure:
            if len(tasks[drop]['source_slots'])!=1 or tasks[drop]['source_slots'][0] not in extra:
                continue
            for a,b in combinations([i for i in pure if i!=drop],2):
                counts['pair_checks']+=1
                members=tuple(tasks[a]['source_slots']+tasks[b]['source_slots'])
                if not tail(members) or len(wanted)!=2:
                    continue
                counts['pair_mergeable']+=1
                witness=consider(drop,{drop,a,b},(members,))
                if witness:
                    break
            if witness:
                break
            # 释放4组：撤回1个大尾托，将另3组的成员重排为2托，再纳入历史新增2托。
            related=[i for i in pure if i!=drop]
            for trio in combinations(related,3):
                if monotonic()>=until:
                    break
                members=tuple(s for i in trio for s in tasks[i]['source_slots'])
                if len(set().union(*(summaries[s]['owners'] for s in members)))!=1:
                    continue
                counts['triple_checks']+=1
                for parts in partitions(members):
                    counts['bipartitions']+=1
                    witness=consider(drop,{drop,*trio},parts)
                    if witness:
                        break
                if witness:
                    break
            if witness:
                break
        write(OUTPUT/'september6.json',dict(pending={s:{k:str(summaries[s][k]) for k in ('boxes','capacity','per_layer','height','owners')}
                                                   for s in pending},historical_validation=history_validation,
                                          historical_added_sources=wanted,historical_omitted_sources=extra,
                                          coverage=coverage,witness=witness,static_checks=counts,
                                          static_budget_exhausted=monotonic()>=until))
    write(OUTPUT/'decision.json',dict(production_sources_unchanged=all(digest((ROOT/p).read_bytes())==h for p,h in hashes.items()),
                                    solver_calls=0,new_vns_calls=0,static_witness_found=witness is not None))
    print(json.dumps(dict(witness=witness,static_checks=counts),ensure_ascii=False,indent=2,default=str))


if __name__=='__main__':
    main()
