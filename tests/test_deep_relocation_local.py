from copy import deepcopy
from time import monotonic

import pytest

from core.warehouse_layout import WarehouseLayout
from modules.relocation.quick_model import prepare_inventory
from modules.relocation.deep_model import prepare, summarize
from modules.relocation.deep_planning import evaluator, decode, replay
from solvers.warehouse_deep_relocation_local import neighborhoods, expanded_neighborhoods, residual, repair
from tests.test_acceptance_requirements import OLD, item, specs


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr('apps.warehouse_data.find_owner',lambda r:dict(name=r['owner_code'],aliases=[]))
    def make(rows, empty):
        layout=WarehouseLayout()
        slots={r['slot_id'] for r in rows}|set(empty)
        layout.slots={s:dict(v,project_name=OLD) for s,v in layout.slots.items() if s in slots}
        data=[dict(s,每层箱数='5',每托最大叠放层数='2')
              for s in specs({(r['owner_code'],r['sku_id']):10 for r in rows})]
        stock=prepare_inventory(rows,data,layout,OLD)
        sources,floors,targets,_=prepare(stock,layout,OLD)
        evaluate=evaluator(stock,layout,sources,floors,targets,float('inf'))
        return stock,layout,sources,floors,targets,evaluate
    return make


def test_local_cp_improves_quantity_preserves_fixed_group_and_replays(case,monkeypatch):
    from solvers import warehouse_deep_relocation_ortools as backend, warehouse_relocation_vns as vns
    from solvers import warehouse_deep_relocation_local as local
    rows=[item('A',q,f'C15-{i}-2') for i,q in enumerate((4,4,1,1,9,9),1)]
    stock,layout,sources,floors,targets,evaluate=case(rows,[f'C15-{i}-1' for i in range(1,6)])
    state=tuple((f'C15-{i}-1',(f'C15-{i}-2',)) for i in range(1,5))+ (('C15-5-1',('C15-6-2',)),)
    initial=evaluate(state)
    saved=deepcopy(initial)
    monkeypatch.setattr(backend,'independent_moves',lambda *a:(state,False,0))
    monkeypatch.setattr(backend,'merge_initial',lambda e,*a:(state,e(state),0))
    monkeypatch.setattr(vns,'solve',lambda e,*a,**k:(e(state),{}))
    monkeypatch.setattr(local,'expanded_neighborhoods',lambda *a:iter(()))
    result,optimality,host=backend.solve(stock,layout,sources,floors,targets,dict(threads=1,seed=0,mip_gap=0),
                                        monotonic()+8)
    value,stats=evaluate(result),host['local_repair']
    assert optimality=='not_proven' and host['incumbent_source']=='cp_sat_local'
    assert host['phases']==[dict(name='down_count',status='upper_bound',value=-6,bound=-6,proven=True)]
    assert initial==saved and -value['score'][0]==6 and stats['improvements']
    first=stats['neighborhoods'][0]
    assert 2<=len(first['released'])<=4 and first['fixed_groups']>=1
    assert ('C15-5-1',('C15-6-2',)) in result
    assert first['source_count']<len(sources)
    assert all(not p['proven'] for n in stats['neighborhoods'] for p in n['phases'])
    assert all(p['hint']['valid'] for n in stats['neighborhoods'] for p in n['phases'])
    tasks=deepcopy(value['tasks']); decode(tasks,stock)
    _,checked=replay(stock,tasks,layout)
    assert checked==value['score']


def test_predecessor_successor_release_is_closed(case):
    rows=[item('A',4,'C15-1-1'),item('A',6,'C15-2-2'),item('B',3,'C15-3-2'),
          item('C',2,'C15-4-2'),item('D',2,'C15-5-2')]
    stock,layout,sources,floors,targets,evaluate=case(rows,['C15-4-1','C15-5-1'])
    state=(('C15-1-1',('C15-2-2',)),('C15-1-1',('C15-3-2',)),
           ('C15-4-1',('C15-4-2',)),('C15-5-1',('C15-5-2',)))
    tasks=evaluate(state)['tasks']
    with pytest.raises(ValueError,match='闭包'):
        residual(tasks,[0],sources,floors,targets,evaluate.source_targets)
    fixed,pool,original,available,initial=residual(tasks,[0,1],sources,floors,targets,evaluate.source_targets)
    assert 'C15-1-1' in original and len(initial)==2
    assert 'C15-4-1' not in available and 'C15-5-1' not in available
    assert set(pool)=={'C15-2-2','C15-3-2'} and len(fixed)==2
    from ortools.sat.python import cp_model
    from modules.relocation.deep_ortools_model import build
    from solvers.warehouse_deep_relocation_ortools import add_hints
    local_evaluate=evaluator(stock,layout,pool,original,available,float('inf'))
    model,groups,_,_,_=build(stock,layout,pool,original,available,monotonic()+5)
    assert add_hints(model,groups,local_evaluate(initial)['tasks'],pool)['valid']
    solver=cp_model.CpSolver(); solver.parameters.num_search_workers=1
    solver.parameters.fix_variables_to_their_hinted_value=True
    assert solver.solve(model)==cp_model.OPTIMAL
    summary={s:summarize(ids,stock) for s,ids in sources.items()}
    for plan in neighborhoods(tasks,sources,summary,evaluate.source_targets):
        assert (0 in plan['released'])==(1 in plan['released'])
    for plan in expanded_neighborhoods(tasks,sources,summary,evaluate.source_targets,0,monotonic()+1):
        assert (0 in plan['released'])==(1 in plan['released'])
        assert 2<=len(plan['released'])<=4


def test_fixed_return_predecessor_keeps_freed_floor_without_original_inventory(case):
    rows=[item('A',4,'C15-1-1'),item('A',6,'C15-2-2'),item('B',2,'C15-3-2'),
          item('C',2,'C15-4-2'),item('D',3,'C15-5-2')]
    _,_,sources,floors,targets,evaluate=case(rows,['C15-3-1','C15-4-1'])
    state=(('C15-1-1',('C15-2-2',)),('C15-3-1',('C15-3-2',)),('C15-4-1',('C15-4-2',)))
    tasks=evaluate(state)['tasks']
    fixed,pool,original,available,_=residual(tasks,[1,2],sources,floors,targets,evaluate.source_targets)
    assert fixed==state[:1] and 'C15-1-1' in available and 'C15-1-1' not in original
    assert 'C15-2-2' not in pool
    assert evaluate(fixed+(('C15-1-1',('C15-5-2',)),)) is not None


def test_expired_budget_returns_identical_incumbent_without_solve(case,monkeypatch):
    from ortools.sat.python import cp_model
    rows=[item('A',q,f'C15-{i}-2') for i,q in enumerate((4,4,1),1)]
    stock,layout,sources,floors,targets,evaluate=case(rows,['C15-1-1','C15-2-1'])
    state=(('C15-1-1',('C15-1-2',)),('C15-2-1',('C15-2-2',)))
    initial=evaluate(state)
    monkeypatch.setattr(cp_model.CpSolver,'solve',lambda *a,**k:pytest.fail('预算耗尽不应求解'))
    result,value,stats=repair(stock,layout,sources,floors,targets,dict(threads=1,seed=0,mip_gap=0),
                              0,state,initial,evaluate)
    assert result==state and value==initial and stats['solve_calls']==0


def test_expanded_coverage_has_two_three_four_groups_and_shared_floor_owners(case):
    rows=[item('A',q,f'C15-{i}-2') for i,q in enumerate((4,4,1,1,9),1)] + [item('B',9,'C15-6-2',owner='P')]
    stock,_,sources,_,_,evaluate=case(rows,[f'C15-{i}-1' for i in range(1,6)])
    state=tuple((f'C15-{i}-1',(f'C15-{i}-2',)) for i in range(1,5))+(('C15-5-1',('C15-6-2',)),)
    tasks=evaluate(state)['tasks']; summary={s:summarize(ids,stock) for s,ids in sources.items()}
    plans=list(expanded_neighborhoods(tasks,sources,summary,evaluate.source_targets,0,monotonic()+2))
    assert {len(p['released']) for p in plans}=={2,3,4}
    assert any(4 in p['released'] for p in plans)
    assert not list(expanded_neighborhoods(tasks,sources,summary,evaluate.source_targets,0,0))


def test_repair_continues_past_four_without_repeating_unchanged_neighborhood(case,monkeypatch):
    from solvers import warehouse_deep_relocation_local as local
    from ortools.sat.python import cp_model
    rows=[item('A',1,f'C15-{i}-2') for i in range(1,8)]
    stock,layout,sources,floors,targets,evaluate=case(rows,[f'C15-{i}-1' for i in range(1,7)])
    state=tuple((f'C15-{i}-1',(f'C15-{i}-2',)) for i in range(1,7))
    initial=evaluate(state)
    selections=([0,1],[0,2],[0,3],[0,4],[0,5],[1,2])
    monkeypatch.setattr(local,'neighborhoods',lambda *a:[dict(focus='C15-7-2',released=list(s)) for s in selections])
    monkeypatch.setattr(local,'expanded_neighborhoods',lambda *a:iter([dict(focus='C15-7-2',released=list(s)) for s in selections]))
    def timeout(*a,**k):
        raise TimeoutError('test skip build')
    monkeypatch.setattr(local,'build',timeout)
    monkeypatch.setattr(cp_model.CpSolver,'solve',lambda *a,**k:pytest.fail('不应求解'))
    result,value,stats=repair(stock,layout,sources,floors,targets,dict(threads=1,seed=0,mip_gap=0),
                              monotonic()+2,state,initial,evaluate)
    assert result==state and value==initial and len(stats['neighborhoods'])==6
    assert stats['stop_reason']=='neighborhoods_exhausted'
    assert stats['four_neighborhood_state']==state
    assert stats['duplicate_candidates']>=4


def test_repair_uses_remaining_budget_for_fees_after_quantity_upper_bound(case):
    rows=[item('A',q,f'C15-{i}-2') for i,q in enumerate((4,4,1,1),1)]
    stock,layout,sources,floors,targets,evaluate=case(rows,['C15-1-1','C15-2-1'])
    state=(('C15-1-1',('C15-1-2','C15-2-2')),('C15-2-1',('C15-3-2','C15-4-2')))
    initial=evaluate(state)
    result,value,stats=repair(stock,layout,sources,floors,targets,dict(threads=1,seed=0,mip_gap=0),
                              monotonic()+4,state,initial,evaluate)
    assert value['score'][0]==initial['score'][0]==-4
    assert value['score'][1]==2 < initial['score'][1]==5
    assert stats['neighborhoods'][0]['policy']=='expanded'
    assert stats['improvements'] and all(not p['proven'] for n in stats['neighborhoods'] for p in n['phases'])
