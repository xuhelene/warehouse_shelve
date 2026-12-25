"""只重建原三例结构、复核直接插入邻域及读取日志；不调用任何求解器。"""
from collections import Counter
from fractions import Fraction
from itertools import combinations
import json
import re
from time import monotonic, perf_counter

from ortools.sat import cp_model_pb2
from core.business_settings import BusinessSettings, apply_rules
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.quick_model import prepare_inventory
from modules.relocation.deep_model import prepare, summarize, packing_summaries
from modules.relocation.deep_ortools_model import build
from modules.relocation.deep_planning import evaluator
from solvers.warehouse_deep_relocation_ortools import add_hints
from tools.benchmark_deep_relocation import ROOT, digest, validate
from tools.compare_deep_relocation import CODE, write

RUNS=ROOT/'results/testing/deep-cpsat-complete-hint-20261224/runs_30s'
OUTPUT=ROOT/'results/testing/deep-cpsat-search-analysis-20261224/static_v3'


def main():
    OUTPUT.mkdir(parents=True,exist_ok=False)
    manifest=json.loads((RUNS/'manifest.json').read_text(encoding='utf-8'))
    files=CODE+['tools/analyze_deep_cp_search.py']
    hashes={p:digest((ROOT/p).read_bytes()) for p in files}
    assert all(hashes[p]==h for p,h in manifest['code_sha256'].items() if p in hashes)
    write(OUTPUT/'contract.json',dict(dates=manifest['dates'],solver_calls=0,new_vns_calls=0,
                                    source_runs=str(RUNS.relative_to(ROOT)),code_sha256=hashes,
                                    operation='static model rebuild and direct-insertion feasibility checks only'))
    records=[]
    historical_root=ROOT/'results/testing/deep-ortools-vns-warm-20261224/runs_30s'
    historical={r['date']:r for r in json.loads((historical_root/'records.json').read_text(encoding='utf-8')) if r['variant']=='VNS'}
    for row in json.loads((RUNS/'records.json').read_text(encoding='utf-8')):
        day=row['date']; folder=RUNS/day/'runs/ortools'/row['run_id']
        payload=json.loads((folder/'input.json').read_text(encoding='utf-8'))
        result=json.loads((folder/'result.json').read_text(encoding='utf-8'))
        start=perf_counter()
        with use_scope(payload['settings_scope']):
            project=result['project_name']
            layout=WarehouseLayout(payload['effective_options']['layer_weight'])
            validate_projects(payload['inventory'],[r for r in payload['inventory'] if r['project_name']==project][:1],layout)
            borrowing=BorrowingSettings.model_validate(payload['location_borrowing'])
            layout.borrowed_slots={s for s,v in layout.slots.items() if v['project_name']!=project and borrowing.enabled
                                   and any(r.contains(v) for r in borrowing.ranges)}
            layout.inbound_allowed={s for s,v in layout.slots.items() if v['project_name']==project}|layout.borrowed_slots
            stock=prepare_inventory(payload['inventory'],payload['specs'],layout,project)
            apply_rules(layout,[r for r in stock if r['project_name']==project],BusinessSettings.model_validate(payload['business_settings']))
            sources,floors,targets,_=prepare(stock,layout,project)
            model,groups,decisions,objectives,scale=build(stock,layout,sources,floors,targets,monotonic()+30,costs=False)
            frozen=cp_model_pb2.CpModelProto()
            frozen.ParseFromString((RUNS/day/'native_1/model.pb').read_bytes())
            assert frozen.variables==model.proto.variables and frozen.constraints[:-1]==model.proto.constraints
            summaries={s:summarize(ids,stock) for s,ids in {**sources,**floors}.items()}
            state=tuple((t['floor_slot'],tuple(t['source_slots'])) for t in result['tasks'])
            used={s for _,members in state for s in members}
            pending=[s for s in sources if s not in used]
            evaluate=evaluator(stock,layout,sources,floors,targets,float('inf'))
            before=evaluate(state)
            insertion=[]
            for source in pending:
                feasible=improving=checks=0
                for index,(floor,members) in enumerate(state):
                    candidate=state[:index]+((floor,members+(source,)),)+state[index+1:]
                    value=evaluate(candidate); checks+=1
                    feasible+=value is not None
                    improving+=value is not None and value['score'][0]<before['score'][0]
                for floor in evaluate.source_targets[source]:
                    value=evaluate(state+((floor,(source,)),)); checks+=1
                    feasible+=value is not None
                    improving+=value is not None and value['score'][0]<before['score'][0]
                insertion.append(dict(source=source,boxes=str(summaries[source]['boxes']),
                                       permitted_targets=len(evaluate.source_targets[source]),checks=checks,
                                       feasible=feasible,quantity_improving=improving))
            pair_cache={}; pair_reasons={}; reason_counts=Counter(); candidate_pairs=incompatible_pairs=0
            size_bounds=[]; per_domains=[]
            for group in groups:
                members=list(group['choices'])
                fixed=(group['floor'],) if group['include_floor'] else ()
                for a,b in combinations(members,2):
                    key=tuple(sorted((*fixed,a,b)))
                    if key not in pair_cache:
                        pallets=[summaries[s] for s in key]
                        pair_cache[key]=packing_summaries(pallets) is not None
                        if not pair_cache[key]:
                            if len(set().union(*(p['owners'] for p in pallets)))>1:
                                reason='owner'
                            elif any(len(a['batches'][sku]|b['batches'][sku])>1 for a,b in combinations(pallets,2)
                                     for sku in a['batches'].keys()&b['batches'].keys()):
                                reason='batch'
                            elif sum(p['boxes'] for p in pallets)>min(p['capacity'] for p in pallets):
                                reason='capacity'
                            elif len(set().union(*(p['quantities'] for p in pallets)))>6:
                                reason='sku_count'
                            else:
                                reason='stacking_or_half_layer'
                            pair_reasons[key]=reason
                    candidate_pairs+=1
                    incompatible_pairs+=not pair_cache[key]
                    if key in pair_reasons:
                        reason_counts[pair_reasons[key]]+=1
                # 仅容量松弛给出每组源托数安全上界，不作为实际可行性判定。
                cap=max(Fraction(summaries[s]['capacity']) for s in (*fixed,*members))
                remaining=cap-sum((summaries[s]['boxes'] for s in fixed),0)
                count=0
                for q in sorted(summaries[s]['boxes'] for s in members):
                    if q>remaining:
                        break
                    remaining-=q; count+=1
                size_bounds.append(count)
                per_domains.append(len({summaries[s]['per_layer'] for s in (*fixed,*members)}))
            repeats=Counter(tuple(g['choices']) for g in groups if g['floor'] not in floors)
            old=historical[day]
            assert old['case_sha256']==row['case_sha256']
            old_result=json.loads((historical_root/'VNS/runs/heuristic'/old['run_id']/'result.json').read_text(encoding='utf-8'))
            witness_replay=validate(payload,old_result,result['warehouse']['layout_revision'])
            model.add(objectives[0]<=-row['down_count']); model.minimize(objectives[0])
            assert frozen.constraints==model.proto.constraints
            witness_hint=add_hints(model,groups,[t for t in old_result['tasks'] if not t['returns_full_pallet'] or t['original_floor_indices']],sources)
            assert witness_hint['valid'] and witness_hint['objective']==-old['down_count']
            def membership(tasks):
                return {s:(tuple(sorted(t['source_slots'])),t['floor_slot'] if t['original_floor_indices'] else None,
                           t['returns_full_pallet'],t['return_origin'] if t['returns_full_pallet'] else None)
                        for t in tasks for s in t['source_slots']}
            current_members,old_members=membership(result['tasks']),membership(old_result['tasks'])
            changed=sum(current_members.get(s)!=old_members.get(s) for s in sources)
        log=(RUNS/day/'native_1/search.log').read_text(encoding='utf-8')
        presolved=log.split('Presolved optimization model',1)[1].split('Preloading model.',1)[0]
        bound_lines=[line for line in log.splitlines() if line.startswith('#Bound')]
        branches=row['native'][0]['branches']
        search_match=re.search(r"'main':\s+([\d']+)\s+([\d']+)\s+([\d']+)\s+([\d']+)\s+([\d']+)\s+([\d']+)\s*\n",log)
        counts=[int(v.replace("'",'')) for v in search_match.groups()]
        lp_match=re.search(r"Lp stats[^\n]*\n\s*'main':\s+1\s+([\d']+)\s+([\d']+)",log)
        record=dict(date=day,source_count=len(sources),targets=len(targets),floors=len(floors),groups=len(groups),
                    choices=sum(len(g['choices']) for g in groups),control_variables=len(decisions),
                    variables=len(model.proto.variables),constraints=len(frozen.constraints),
                    groups_in_solution=len(state),group_member_histogram=dict(Counter(len(v) for _,v in state)),
                    pending=insertion,owners=dict(Counter(next(iter(summaries[s]['owners'])) for s in sources)),
                    distinct_empty_signatures=len(repeats),empty_chain_sizes=list(repeats.values()),
                    pair_occurrences=candidate_pairs,incompatible_pair_occurrences=incompatible_pairs,
                    pair_conflict_reasons=dict(reason_counts),
                    unique_pair_checks=len(pair_cache),pair_conflict_ratio=incompatible_pairs/max(1,candidate_pairs),
                    capacity_count_bounds=dict(Counter(size_bounds)),per_layer_distinct_counts=dict(Counter(per_domains)),
                    hinted_nonfixed_controls=len(decisions),search_strategy_count=len(frozen.search_strategy),
                    quantity_scale=scale,denominator_raw_constraints=sum(c.WhichOneof('constraint')=='int_div' for c in model.proto.constraints),
                    presolved_model=presolved,bound_lines=bound_lines,
                    search_stats=dict(zip(('booleans','conflicts','branches','restarts','boolean_propagations','integer_propagations'),counts)),
                    integer_propagations_per_branch=counts[-1]/branches,
                    lp_iterations=int(lp_match[1].replace("'",'')),lp_cuts=int(lp_match[2].replace("'",'')),
                    final_down=row['down_count'],quantity_bound=row['down_count_bound'],
                    last_bound_s=float(re.search(r'#Bound\s+([\d.]+)s',bound_lines[-1])[1]),
                    search_start_s=row['native'][0]['search_start_s'],static_analysis_s=perf_counter()-start)
        record.update(historical_witness=dict(down=old['down_count'],same_business_fingerprint=True,
                                             replay=witness_replay,model_feasible_hint=witness_hint['valid'],
                                             source_group_changes=changed),
                      pending_summaries={s:dict(boxes=str(summaries[s]['boxes']),capacity=str(summaries[s]['capacity']),
                                               per_layer=summaries[s]['per_layer'],height=summaries[s]['height'],
                                               owner=next(iter(summaries[s]['owners']))) for s in pending})
        records.append(record)
        write(OUTPUT/'records.json',records)
        print(json.dumps({k:v for k,v in record.items() if k!='presolved_model'},ensure_ascii=False),flush=True)
    write(OUTPUT/'decision.json',dict(production_sources_unchanged=all(digest((ROOT/p).read_bytes())==h for p,h in hashes.items()),
                                    solver_calls=0,dates=len(records),interpretation='analysis only; no parameter or algorithm change'))


if __name__=='__main__':
    main()
