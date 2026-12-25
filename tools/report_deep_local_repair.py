"""离线重放三例初解及每个邻域，核验冻结与闭包，不调用Solve。"""
from copy import deepcopy
from fractions import Fraction
import json
from statistics import mean

from core.business_settings import BusinessSettings, apply_rules
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.quick_model import prepare_inventory
from modules.relocation import deep_planning
from tools.benchmark_deep_relocation import ROOT
from tools.compare_deep_relocation import write

OUTPUT=ROOT/'results/testing/deep-cpsat-local-repair-20261224/runs_30s'


def state(value):
    return tuple((floor,tuple(members)) for floor,members in value)


def main(output=OUTPUT):
    rows=[]
    for row in json.loads((output/'records.json').read_text(encoding='utf-8')):
        day=row['date']; folder=output/day/'runs/ortools'/row['run_id']
        payload=json.loads((folder/'input.json').read_text(encoding='utf-8'))
        result=json.loads((folder/'result.json').read_text(encoding='utf-8'))
        search=row['search_stats']; local=search['local_repair']
        with use_scope(payload['settings_scope']):
            project=result['project_name']; layout=WarehouseLayout(payload['effective_options']['layer_weight'])
            validate_projects(payload['inventory'],[r for r in payload['inventory'] if r['project_name']==project][:1],layout)
            borrowing=BorrowingSettings.model_validate(payload['location_borrowing'])
            layout.borrowed_slots={s for s,v in layout.slots.items() if v['project_name']!=project and borrowing.enabled
                                   and any(r.contains(v) for r in borrowing.ranges)}
            layout.inbound_allowed={s for s,v in layout.slots.items() if v['project_name']==project}|layout.borrowed_slots
            stock=prepare_inventory(payload['inventory'],payload['specs'],layout,project)
            apply_rules(layout,[r for r in stock if r['project_name']==project],BusinessSettings.model_validate(payload['business_settings']))
            sources,floors,targets,_=deep_planning.prepare(stock,layout,project)
            evaluate=deep_planning.evaluator(stock,layout,sources,floors,targets,float('inf'))
            replay_cache = {}
            def replay(value):
                key=tuple((t['floor_slot'],tuple(t['source_slots'])) for t in value['tasks'])
                if key in replay_cache:
                    return replay_cache[key]
                tasks=deepcopy(value['tasks']); deep_planning.decode(tasks,stock)
                after,score=deep_planning.replay(stock,tasks,layout)
                assert score==value['score']
                occupied=lambda x:len({r['slot_id'] for r in x if r['base_quantity'] and r['slot_id'] in layout.slots})
                metrics=dict(down=-score[0],saved=occupied(stock)-occupied(after),manual=float(score[1]),
                             manual_exact=str(score[1]),regroupings=score[2],distance_mm=score[4])
                replay_cache[key]=metrics
                return metrics
            current=state(search['pre_cp_state']); initial=evaluate(current); before=replay(initial)
            checks=[]; checkpoint=before
            for entry in local['neighborhoods']:
                released={i-1 for i in entry['released']}
                assert 2<=len(released)<=4
                touched={current[i][0] for i in released}
                assert all(i in released for i,pair in enumerate(current) if pair[0] in touched)
                frozen=tuple(pair for i,pair in enumerate(current) if i not in released)
                assert frozen==state(entry['fixed_state'])
                changed=state(entry['after_state'])
                positions=[changed.index(pair) for pair in frozen]
                assert positions==sorted(positions)
                after=evaluate(changed); assert after is not None and after['score']<=evaluate(current)['score']
                metrics=replay(after)
                checks.append(dict(attempt=entry['attempt'],released=len(released),fixed=len(frozen),
                                   closure=True,frozen_unchanged=True,replay=True,metrics=metrics))
                if entry['attempt']<=4:
                    checkpoint=metrics
                current=changed
        final=replay(evaluate(current))
        assert final['down']==row['down_count'] and final['saved']==row['saved_slots']
        assert final['manual_exact']==row['validation']['exact_manual_boxes']
        phases=[p for n in local['neighborhoods'] for p in n['phases']]
        assert all(not p['proven'] for p in phases)
        assert all(n['workers']==1 for n in row['native'])
        assert all(p['hint']['valid'] for p in phases)
        rows.append(dict(date=day,before=before,after=final,delta_down=final['down']-before['down'],
                         delta_saved=final['saved']-before['saved'],
                         delta_manual_exact=str(Fraction(final['manual_exact'])-Fraction(before['manual_exact'])),
                         improved=evaluate(current)['score']<initial['score'],
                         checkpoint_four=checkpoint,delta_after_four_down=final['down']-checkpoint['down'],
                         delta_after_four_manual_exact=str(Fraction(final['manual_exact'])-Fraction(checkpoint['manual_exact'])),
                         stop_reason=local.get('stop_reason'),
                         final_source=search['incumbent_source'],neighborhoods=checks,
                         models=[{k:n.get(k) for k in ('attempt','released','focus','source_count','fixed_groups','variables','constraints','build_s','policy')}
                                 for n in local['neighborhoods']],
                         model_s=local['model_s'],repair_s=local['elapsed_s'],vns_s=search['vns_s'],
                         native_s=sum(p['solve_s'] for p in phases),native_calls=len(row['native']),
                         plan_s=row['algorithm_s'],total_s=row['total_s'],improvements=search['cp_improvements'],
                         down_proven=row['down_count_proven'],quantity_bound=row['down_count_bound'],
                         optimality=row['optimality']))
    summary=dict(rows=rows,improved_cases=sum(r['improved'] for r in rows),
                 native_calls=sum(r['native_calls'] for r in rows),additional_solve_calls=0,
                 means={k:mean(r[k] for r in rows) for k in ('repair_s','model_s','native_s','vns_s','plan_s','total_s')},
                 before_means={k:mean(r['before'][k] for r in rows) for k in ('down','saved','manual')},
                 after_means={k:mean(r['after'][k] for r in rows) for k in ('down','saved','manual')})
    write(output/'summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
