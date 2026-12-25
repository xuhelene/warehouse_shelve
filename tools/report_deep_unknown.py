"""只读取三例诊断留档，独立重放映射方案并汇总；不再调用Solve。"""
from copy import deepcopy
from fractions import Fraction
import json
import re

from core.business_settings import BusinessSettings, apply_rules
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation import deep_planning
from modules.relocation.quick_model import prepare_inventory
from tools.compare_deep_relocation import write
from tools.diagnose_deep_unknown import OUTPUT


def main():
    records=json.loads((OUTPUT/'records.json').read_text(encoding='utf-8'))
    summary=[]
    for record in records:
        day,row=record['date'],record['production']
        folder=OUTPUT/day
        payload=json.loads((folder/'runs/ortools'/row['run_id']/'input.json').read_text(encoding='utf-8'))
        original=json.loads((folder/'runs/ortools'/row['run_id']/'result.json').read_text(encoding='utf-8'))
        mapping=json.loads((folder/'mapping.json').read_text(encoding='utf-8'))
        with use_scope(payload['settings_scope']):
            project=original['project_name']
            layout=WarehouseLayout(payload['effective_options']['layer_weight'])
            validate_projects(payload['inventory'],[r for r in payload['inventory'] if r['project_name']==project][:1],layout)
            borrowing=BorrowingSettings.model_validate(payload['location_borrowing'])
            layout.borrowed_slots={s for s,v in layout.slots.items() if v['project_name']!=project and borrowing.enabled
                                   and any(r.contains(v) for r in borrowing.ranges)}
            layout.inbound_allowed={s for s,v in layout.slots.items() if v['project_name']==project}|layout.borrowed_slots
            stock=prepare_inventory(payload['inventory'],payload['specs'],layout,project)
            apply_rules(layout,[r for r in stock if r['project_name']==project],BusinessSettings.model_validate(payload['business_settings']))
            sources,floors,targets,_=deep_planning.prepare(stock,layout,project)
            state=tuple((t['floor_slot'],tuple(t['source_slots'])) for t in mapping['mapped_tasks'])
            mapped=deep_planning.evaluator(stock,layout,sources,floors,targets,float('inf'))(state)
            deep_planning.decode(mapped['tasks'],stock)
            after,score=deep_planning.replay(stock,mapped['tasks'],layout)
        original_members=[s for t in mapping['original_tasks'] for s in t['source_slots']]
        mapped_members=[s for t in mapped['tasks'] for s in t['source_slots']]
        occupied=lambda stock:len({r['slot_id'] for r in stock if r['base_quantity']})
        check=dict(independent_action_replay=True,source_set_equal=set(original_members)==set(mapped_members),
                   unique_sources=len(mapped_members)==len(set(mapped_members)),down_count=-score[0],
                   manual_exact=str(score[1]),regroupings=score[2],distance_mm=score[4],
                   saved_slots=occupied(stock)-occupied(after),original_distance_mm=row['distance_mm'],
                   manual_equal=score[1]==Fraction(row['validation']['exact_manual_boxes']))
        assert all(check[k] for k in ('source_set_equal','unique_sources','manual_equal'))
        assert check['down_count']==row['down_count'] and check['saved_slots']==row['saved_slots']
        write(folder/'replay_audit.json',check)
        modes=deepcopy(record['modes'])
        for mode,info in modes.items():
            log=(folder/mode/'search.log').read_text(encoding='utf-8')
            info['probe_s']=sum(float(x) for x in re.findall(r'([\d.e+-]+)s\s+[\d.e+-]+d\s+\*?\[operations_research::sat::CpModelPresolver::Probe\]',log))
            info['probe_calls']=log.count('CpModelPresolver::Probe]')
            info['probe_binary_clauses']=re.findall(r"#new_binary_clauses=([\d']+)",log)
            info['first_solution_s']=re.findall(r'#1\s+([\d.]+)s.*complete_hint',log)
        summary.append(dict(date=day,source_count=row['source_count'],down=row['down_count'],saved=row['saved_slots'],
                            manual=row['exact_manual_boxes'],plan_s=row['algorithm_s'],total_s=row['total_s'],
                            model_s=row['search_stats']['model_s'],vns_s=row['search_stats']['vns_s'],
                            coverage=record['audit']['original_coverage'],mapping=check,modes=modes))
    write(OUTPUT/'summary.json',dict(records=summary,additional_solve_calls=0))
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
