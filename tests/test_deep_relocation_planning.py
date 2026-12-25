"""深度VNS的端到端规划、流转、腾位、重排和动作篡改检查。"""
from copy import deepcopy

import pytest

from core.warehouse_layout import WarehouseLayout
from modules.relocation.deep_planning import plan, replay, evaluator, prepare
from time import monotonic
from modules.relocation.quick_model import prepare_inventory
from tests.test_acceptance_requirements import OLD, item, specs


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr('apps.warehouse_data.find_owner', lambda r: dict(name=r['owner_code'], aliases=[]))

    def run(rows, cap=40, per_layer=10, height=4, **options):
        layout = WarehouseLayout()
        slots = {r['slot_id'] for r in rows} | {'C15-1-1'}
        layout.slots = {s: dict(v, project_name=OLD) for s, v in layout.slots.items() if s in slots}
        data = [dict(s, 每层箱数=str(per_layer), 每托最大叠放层数=str(height))
                for s in specs({(r['owner_code'], r['sku_id']): cap for r in rows})]
        original = deepcopy(rows)
        result = plan(rows, data, layout, OLD, dict(time_limit_s=.12, **options))
        assert rows == original
        stock = prepare_inventory(rows, data, layout, OLD)
        after, score = replay(stock, result['tasks'], layout)
        assert after == result['remaining_inventory']
        assert -score[0] == result['summary']['down_count']
        return result, stock, layout

    return run


def test_three_sources_into_one_new_floor(setup):
    result, _, _ = setup([item('A', 10, f'C15-{i}-2') for i in range(1, 4)])
    s = result['summary']
    assert (s['down_count'], s['net_saved_slots'], s['manual_boxes']) == (3, 2, 20)
    assert len(result['tasks']) == 1 and s['regroupings'] == 0


def test_independent_down_has_no_saved_slot_or_box_moves(setup):
    result, _, _ = setup([item('A', 3, 'C15-1-2')])
    s = result['summary']
    assert (s['down_count'], s['net_saved_slots'], s['manual_boxes']) == (1, 0, 0)


def test_do_not_fill_pallet_if_it_reduces_final_floor_source_count(setup):
    result, _, _ = setup([item('A', q, f'C15-{i}-2') for i, q in enumerate((4, 3, 3, 3), 1)],
                          cap=10, per_layer=5, height=2)
    assert result['summary']['down_count'] == 3
    assert not result['tasks'][0]['returns_full_pallet']
    assert sum(r['boxes'] for r in result['tasks'][0]['details']) == 9


def test_repack_is_allowed_and_box_moves_are_real(setup):
    result, _, _ = setup([item(s, 1, f'C15-{i}-2') for i, s in enumerate('ABC', 1)],
                          cap=20, per_layer=6, height=2)
    s = result['summary']
    assert (s['down_count'], s['manual_boxes'], s['regroupings'], s['temporary_transfers']) == (3, 3, 1, 0)
    assert s['aisle_pallets'] == 4


def test_direct_append_to_existing_mixed_sku_floor_keeps_original_pallet_boundaries(setup):
    result, _, _ = setup([item('A', 4, 'C15-1-1'), item('B', 1, 'C15-2-2')],
                          cap=20, per_layer=6, height=2)
    assert result['summary']['down_count'] == 1
    assert result['summary']['regroupings'] == 0
    assert result['summary']['manual_boxes'] == 1


def test_return_to_original_high_then_reuse_floor_for_other_owner(setup):
    result, _, _ = setup([item('A', 6, 'C15-2-2'), item('A', 4, 'C15-1-1'),
                          item('B', 3, 'C15-3-2', owner='P')], cap=10, per_layer=5, height=2)
    assert result['summary']['down_count'] == 1
    assert result['summary']['returned_full_pallets'] == 1
    task = result['tasks'][0]
    assert task['destination_slot'] == 'C15-2-2'
    assert [(f['source_slot'], f['destination_slot']) for f in task['flows']] == [
        ('C15-2-2', 'C15-1-1'), ('C15-1-1', 'C15-2-2')]
    assert len(task['flows'][1]['details']) == 2
    assert result['tasks'][1]['floor_slot'] == 'C15-1-1'


def test_replay_rejects_missing_or_forged_movement(setup):
    result, stock, layout = setup([item('A', 3, 'C15-1-2')])
    tasks = deepcopy(result['tasks'])
    tasks[0]['events'][0]['source'] = 'C15-2-2'
    with pytest.raises(RuntimeError, match='源位置'):
        replay(stock, tasks, layout)


def test_nonpositive_time_limit_is_rejected():
    from modules.relocation.deep_planning import DeepOptions
    with pytest.raises(ValueError):
        DeepOptions(time_limit_s=0)


def test_cached_prefix_does_not_reuse_freed_floor_after_predecessor_removed(setup):
    _, stock, layout = setup([item('A', 6, 'C15-2-2'), item('A', 4, 'C15-1-1'),
                              item('B', 3, 'C15-3-2', owner='P')], cap=10, per_layer=5, height=2)
    sources, floors, targets, _ = prepare(stock, layout, OLD)
    cached = evaluator(stock,layout,sources,floors,targets,monotonic()+10)
    plain = evaluator(stock,layout,sources,floors,targets,monotonic()+10,group_cache_size=0,prefix_cache_size=0)
    full = (('C15-1-1',('C15-2-2',)),('C15-1-1',('C15-3-2',)))
    assert cached(full) == plain(full)
    assert cached(full[1:]) is None  # 去掉先回高层的任务后，一层不再空闲。
    assert cached(full) == plain(full)


def test_group_cache_preserves_source_order_and_original_return_slot(setup):
    _, stock, layout = setup([item('A', 6, 'C15-2-2'),item('A', 4, 'C15-3-2')],cap=10,per_layer=5,height=2)
    sources, floors, targets, _ = prepare(stock,layout,OLD)
    evaluate = evaluator(stock,layout,sources,floors,targets,monotonic()+10)
    a = evaluate((('C15-1-1',('C15-2-2','C15-3-2')),))
    b = evaluate((('C15-1-1',('C15-3-2','C15-2-2')),))
    assert a['tasks'][0]['destination_slot'] == 'C15-2-2'
    assert b['tasks'][0]['destination_slot'] == 'C15-3-2'


def test_cached_evaluation_still_respects_deadline(setup,monkeypatch):
    _, stock, layout = setup([item('A', 3, 'C15-1-2')])
    sources,floors,targets,_ = prepare(stock,layout,OLD)
    deadline = monotonic()+10
    evaluate = evaluator(stock,layout,sources,floors,targets,deadline)
    state = (('C15-1-1',('C15-1-2',)),)
    assert evaluate(state)
    monkeypatch.setattr('modules.relocation.deep_planning.monotonic',lambda:deadline+1)
    with pytest.raises(TimeoutError):
        evaluate(state)


def test_new_planning_request_does_not_reuse_old_weight_or_authorization(setup):
    _,stock,layout = setup([item('A',3,'C15-1-2')])
    sources,floors,targets,_ = prepare(stock,layout,OLD)
    state = (('C15-1-1',('C15-1-2',)),)
    first = evaluator(stock,layout,sources,floors,targets,monotonic()+10)(state)
    layout.layer_weight = 3
    second = evaluator(stock,layout,sources,floors,targets,monotonic()+10)(state)
    assert second['score'][4] > first['score'][4]
    layout.inbound_allowed = set()
    third = evaluator(stock,layout,sources,floors,targets,monotonic()+10)
    assert third(state) is None
    assert third.source_targets['C15-1-2'] == ()


def test_cache_eviction_keeps_results_correct_and_memory_bounded(setup):
    _,stock,layout = setup([item(s,1,f'C15-{i}-2') for i,s in enumerate('ABC',1)])
    sources,floors,targets,_ = prepare(stock,layout,OLD)
    evaluate = evaluator(stock,layout,sources,floors,targets,monotonic()+10,group_cache_size=2,prefix_cache_size=2)
    first = None
    for source in sources:
        value = evaluate((('C15-1-1',(source,)),))
        first = value if first is None else first
    assert evaluate((('C15-1-1',(next(iter(sources)),)),)) == first
    assert evaluate.cache_stats()['group_cache']['currsize'] <= 2
    assert evaluate.cache_stats()['prefix_size'] <= 2
