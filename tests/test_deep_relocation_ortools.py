"""CP-SAT与穷举五级目标对照，并核对可执行动作和超时语义。"""
from copy import deepcopy
from itertools import combinations, permutations

import pytest

from core.warehouse_layout import WarehouseLayout
from modules.relocation.deep_model import prepare
from modules.relocation.deep_planning import evaluator, plan, replay
from modules.relocation.quick_model import prepare_inventory
from tests.test_acceptance_requirements import OLD, NEW, item, specs


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr('apps.warehouse_data.find_owner', lambda r: dict(name=r['owner_code'], aliases=[]))

    def execute(rows, cap=40, per_layer=10, height=4, empty=('C15-1-1',), configure=None, specs_by_sku=None, **options):
        layout = WarehouseLayout()
        slots = {r['slot_id'] for r in rows} | set(empty)
        layout.slots = {s: dict(v, project_name=OLD) for s, v in layout.slots.items() if s in slots}
        if configure:
            configure(layout)
        data = [dict(s, 每层箱数=str(per_layer), 每托最大叠放层数=str(height))
                for s in specs({(r['owner_code'], r['sku_id']): cap for r in rows if r['project_name'] == OLD})]
        for spec in data:
            spec.update((specs_by_sku or {}).get(spec['编码'], {}))
        before = deepcopy(rows)
        result = plan(rows, data, layout, OLD, dict(backend='ortools', time_limit_s=3, threads=1, mip_gap=0, **options))
        assert rows == before
        stock = prepare_inventory(rows, data, layout, OLD)
        after, score = replay(stock, result['tasks'], layout)
        assert after == result['remaining_inventory']
        return result, stock, layout, score

    return execute


@pytest.mark.parametrize('rows,cap,per_layer,height,expected', [
    ([item('A', 10, f'C15-{i}-2') for i in range(1, 4)], 40, 10, 4, (3, 20, 0)),
    ([item('A', 3, 'C15-1-2')], 40, 10, 4, (1, 0, 0)),
    ([item('A', q, f'C15-{i}-2') for i, q in enumerate((4, 3, 3, 3), 1)], 10, 5, 2, (3, 6, 0)),
    ([item(s, 1, f'C15-{i}-2') for i, s in enumerate('ABC', 1)], 20, 6, 2, (3, 3, 1)),
    ([item('A', 4, 'C15-1-1'), item('B', 1, 'C15-2-2')], 20, 6, 2, (1, 1, 0)),
])
def test_deep_actions_and_objectives(run, rows, cap, per_layer, height, expected):
    result, _, _, _ = run(rows, cap, per_layer, height)
    summary = result['summary']
    assert (summary['down_count'], summary['manual_boxes'], summary['regroupings']) == expected
    assert result['optimality'] == 'optimal'
    assert summary['down_count_bound'] == summary['down_count'] and summary['down_count_proven']
    assert result['algorithm'].startswith('OR-Tools ')


def test_freed_floor_reused_only_after_full_return(run):
    result, _, _, _ = run([item('A', 6, 'C15-2-2'), item('A', 4, 'C15-1-1'),
                           item('B', 3, 'C15-3-2', owner='P')], cap=10, per_layer=5, height=2)
    first, second = result['tasks']
    assert first['returns_full_pallet'] and first['destination_slot'] == 'C15-2-2'
    assert first['floor_slot'] == second['floor_slot'] == 'C15-1-1'
    assert result['summary']['down_count'] == 1


def brute_force(stock, layout):
    sources, floors, targets, _ = prepare(stock, layout, OLD)
    evaluate = evaluator(stock, layout, sources, floors, targets, float('inf'))
    best = evaluate(())['score']

    def visit(state, pending):
        nonlocal best
        for count in range(1, len(pending) + 1):
            for members in combinations(pending, count):
                for ordered in permutations(members):
                    for target in targets:
                        candidate = state + ((target, ordered),)
                        value = evaluate(candidate)
                        if value is not None:
                            best = min(best, value['score'])
                            visit(candidate, tuple(s for s in pending if s not in members))

    visit((), tuple(sources))
    return best


@pytest.mark.parametrize('rows,cap,per_layer,height,empty', [
    ([item('A', q, f'C15-{i}-2') for i, q in enumerate((4, 3, 3), 1)], 10, 5, 2, ('C15-1-1', 'C15-2-1')),
    ([item(s, 1, f'C15-{i}-2') for i, s in enumerate('ABC', 1)], 20, 6, 2, ('C15-1-1',)),
    ([item('A', 6, 'C15-2-2'), item('A', 4, 'C15-1-1'), item('B', 3, 'C15-3-2', owner='P')], 10, 5, 2, ()),
    ([dict(item('A', 1, 'C15-1-2'), conversion_ratio='3'),
      dict(item('A', 1, 'C15-2-2'), conversion_ratio='3')], 10, 5, 2, ('C15-1-1',)),
    ([dict(item('A', 2, 'C15-1-2'), batch_no='L1'),
      dict(item('A', 2, 'C15-2-2'), batch_no='L2')], 10, 5, 2, ('C15-1-1',)),
])
def test_full_lexicographic_optimum_matches_exhaustive_search(run, rows, cap, per_layer, height, empty):
    result, stock, layout, score = run(rows, cap, per_layer, height, empty)
    assert result['optimality'] == 'optimal'
    assert score == brute_force(stock, layout)


def test_other_project_occupancy_and_borrowing_restrictions(run):
    rows = [item('A', 2, 'C15-1-2'), item('X', 1, 'C15-1-1', project=NEW)]
    result, _, _, _ = run(rows, empty=())
    assert result['summary']['down_count'] == 0 and result['optimality'] == 'optimal'
    result, _, _, _ = run(rows[:1], configure=lambda layout: setattr(layout, 'inbound_allowed', set()))
    assert result['summary']['down_count'] == 0


def test_unavailable_source_is_not_moved(run):
    result, _, _, _ = run([dict(item('A', 3, 'C15-1-2'), available_base_quantity='0')])
    assert result['tasks'] == [] and result['summary']['source_count'] == 0


def test_single_box_per_layer_cannot_mix(run):
    result, _, _, _ = run([item('A', 1, 'C15-1-2'), item('B', 1, 'C15-2-2')], per_layer=1, height=3)
    assert result['summary']['down_count'] == 1


@pytest.mark.parametrize('rows,overrides,down,regroup', [
    ([item('A', 7, 'C15-1-2'), item('B', 1, 'C15-2-2')],
     {'A': {'每层箱数': '8'}, 'B': {'每层箱数': '4'}}, 1, 0),
    ([item('A', 6, 'C15-1-2'), item('B', 3, 'C15-2-2')], {'B': {'托含量': '8'}}, 1, 0),
    ([item('A', 3, 'C15-1-2'), item('B', 1, 'C15-2-2')], {'A': {'每托最大叠放层数': '1'}}, 2, 1),
])
def test_common_specs_use_minimum_of_actual_selected_pallets(run, rows, overrides, down, regroup):
    result, stock, layout, score = run(rows, cap=20, per_layer=6, height=2, specs_by_sku=overrides)
    assert result['summary']['down_count'] == down
    assert result['summary']['regroupings'] == regroup
    assert score == brute_force(stock, layout)


def test_seven_skus_cannot_be_combined_into_one_pallet(run):
    result, _, _, _ = run([item(s, 1, f'C15-{i}-2') for i, s in enumerate('ABCDEFG', 1)],
                           cap=20, per_layer=14, height=4)
    assert result['summary']['down_count'] == 6
    assert result['optimality'] == 'optimal'


def test_existing_multiple_batches_are_kept_without_new_same_sku_mixing(run):
    rows = [dict(item('A', 1, 'C15-1-1'), batch_no='L1'), dict(item('A', 1, 'C15-1-1'), batch_no='L2'),
            item('B', 2, 'C15-2-2'), dict(item('A', 1, 'C15-3-2'), batch_no='L1')]
    result, stock, layout, score = run(rows, cap=20, per_layer=6, height=2)
    assert result['summary']['down_count'] == 1
    assert result['tasks'][0]['source_slots'] == ['C15-2-2']
    assert score == brute_force(stock, layout)


def test_unmoved_sources_explain_batch_and_space_limits(run):
    result, _, _, _ = run([dict(item('A', 1, 'C15-1-1'), batch_no='L1'),
                           dict(item('A', 2, 'C15-2-2'), batch_no='L2')], empty=())
    assert result['summary']['down_count'] == 0 and result['summary']['down_count_proven']
    assert any('同SKU不同批次' in r['reason'] for r in result['skipped'])
    assert '下移数上界为0托' in result['message']


def test_return_origin_must_allow_every_participating_row(run, monkeypatch):
    from modules.relocation import deep_model
    original = deep_model.allowed
    def permission(stock, ids, target, layout):
        return original(stock, ids, target, layout) and not (target == 'C15-2-2' and any(stock[i]['slot_id'] == 'C15-1-1' for i in ids))
    monkeypatch.setattr('modules.relocation.deep_ortools_model.allowed', permission)
    monkeypatch.setattr('modules.relocation.deep_planning.allowed', permission)
    result, _, _, _ = run([item('A', 6, 'C15-2-2'), item('A', 4, 'C15-1-1'), item('B', 3, 'C15-3-2', owner='P')],
                           cap=10, per_layer=5, height=2)
    assert result['summary']['down_count'] == 0 and result['tasks'] == []


def test_gap_status_does_not_fix_unproven_objective(run, monkeypatch):
    from ortools.sat.python import cp_model
    class GapSolver(cp_model.CpSolver):
        @property
        def best_objective_bound(self):
            return super().best_objective_bound - 1
    monkeypatch.setattr(cp_model, 'CpSolver', GapSolver)
    result, _, _, _ = run([item('A', 3, 'C15-1-2'), item('A', 3, 'C15-2-2')])
    assert result['summary']['down_count'] == 2
    assert result['optimality'] == 'not_proven' and result['summary']['down_count_proven']
    phases = result['search_stats']['phases']
    assert [p['name'] for p in phases] == ['down_count', 'manual_boxes']
    assert phases[0]['status'] == 'upper_bound' and not phases[1]['proven']


def test_model_timeout_preserves_merge_and_only_proves_quantity(run, monkeypatch):
    monkeypatch.setattr('modules.relocation.deep_ortools_model.monotonic', lambda: float('inf'))
    result, stock, _, _ = run([item('A', 3, 'C15-1-2'), item('A', 3, 'C15-2-2')])
    assert result['summary']['down_count'] == 2 and result['summary']['down_count_proven']
    assert result['optimality'] == 'not_proven'
    assert result['search_stats']['stop_reason'] == 'model_timeout'


def test_quantity_model_defers_costs_and_preserves_feasible_groups(run):
    from time import monotonic
    from modules.relocation.deep_ortools_model import build
    from ortools.sat.python import cp_model
    _, stock, layout, _ = run([item(s, 1, f'C15-{i}-2') for i, s in enumerate('ABC', 1)],
                              cap=20, per_layer=6, height=2)
    sources, floors, targets, _ = prepare(stock, layout, OLD)
    lean, _, _, objectives, _ = build(stock, layout, sources, floors, targets, monotonic()+10, costs=False)
    full, _, _, complete, _ = build(stock, layout, sources, floors, targets, monotonic()+10)
    assert len(lean.proto.variables) < len(full.proto.variables)
    assert objectives[1:] == [0, 0, 0, 0]
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    for model, objective in [(lean, objectives[0]), (full, complete[0])]:
        model.minimize(objective)
        assert solver.solve(model) == cp_model.OPTIMAL
        assert solver.value(objective) == -3


def test_merge_constructor_improves_matching_without_vns_or_cp(run, monkeypatch):
    monkeypatch.setattr('modules.relocation.deep_ortools_model.monotonic', lambda: float('inf'))
    result, _, _, _ = run([item('A', 10, f'C15-{i}-2') for i in range(1, 4)])
    stats = result['search_stats']
    assert stats['initial_down_count'] == 1 and stats['warm_start_down_count'] == 3
    assert stats['warm_start_engine'] == 'greedy_merge' and stats['incumbent_source'] == 'greedy_merge'
    assert result['summary']['net_saved_slots'] == 2
    assert result['optimality'] == 'not_proven'


def test_empty_symmetry_is_quantity_only_and_hints_are_canonical(run):
    from time import monotonic
    from ortools.sat.python import cp_model
    from modules.relocation.deep_ortools_model import build
    from solvers.warehouse_deep_relocation_ortools import add_hints
    _, stock, layout, _ = run([item('A', 3, 'C15-1-2'), item('B', 3, 'C15-2-2')],
                              empty=('C15-1-1', 'C15-2-1'))
    sources, floors, targets, _ = prepare(stock, layout, OLD)
    reversed_state = (('C15-1-1', ('C15-2-2',)), ('C15-2-1', ('C15-1-2',)))
    tasks = evaluator(stock, layout, sources, floors, targets, float('inf'))(reversed_state)['tasks']
    before = deepcopy(tasks)
    lean, groups, _, objective, _ = build(stock, layout, sources, floors, targets, monotonic()+10, costs=False)
    assert sum('symmetry_key' in g for g in groups) == 2
    hint = add_hints(lean, groups, tasks, sources)
    assert hint['valid'] and len(lean.proto.solution_hint.vars) == len(lean.proto.variables)
    assert tasks == before
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.fix_variables_to_their_hinted_value = True
    assert solver.solve(lean) == cp_model.OPTIMAL
    assert solver.value(objective[0]) == -2
    full, groups, _, _, _ = build(stock, layout, sources, floors, targets, monotonic()+10)
    assert not any('symmetry_key' in g for g in groups)
    for group in groups:
        for source, x in group['choices'].items():
            full.add(x == int((group['floor'], (source,)) in reversed_state))
    assert solver.solve(full) == cp_model.OPTIMAL


def test_unusable_groups_are_not_expanded(run):
    from time import monotonic
    from modules.relocation.deep_ortools_model import build
    _, stock, layout, _ = run([item('A', 2, 'C15-1-2')],
                              configure=lambda layout: setattr(layout, 'inbound_allowed', set()))
    sources, floors, targets, _ = prepare(stock, layout, OLD)
    model, groups, _, objective, _ = build(stock, layout, sources, floors, targets, monotonic()+10, costs=False)
    assert groups == [] and objective == [0, 0, 0, 0, 0]
    assert len(model.proto.variables) <= 1


def test_vns_upper_bound_skips_quantity_and_cp_improvement_is_separate(run, monkeypatch):
    from modules.relocation import deep_ortools_model
    from solvers import warehouse_deep_relocation_ortools as backend, warehouse_relocation_vns as vns
    stages = []
    original = deep_ortools_model.build
    def counted(*args, **kwargs):
        stages.append(kwargs['costs'])
        return original(*args, **kwargs)
    monkeypatch.setattr(backend, 'build', counted)
    monkeypatch.setattr(backend, 'merge_initial', lambda evaluate, stock, sources, floors, initial, deadline:
                        (initial, evaluate(initial), 0))
    def initial(evaluate, sources, targets, deadline, **kwargs):
        assert kwargs['initial_state'] and kwargs['stop_down_count'] == len(sources)
        return evaluate(((targets[0], tuple(sources)),)), dict(target_reached=True)
    monkeypatch.setattr(vns, 'solve', initial)
    result, _, _, _ = run([item('A', n, f'C15-{i}-2') for i, n in enumerate((1, 2, 3), 1)],
                           empty=('C15-1-1', 'C15-2-1'))
    stats = result['search_stats']
    assert stages == [True]  # 数量已达到源托总数，直接建立费用模型。
    assert stats['vns_used'] and stats['vns_score'][0] == -3
    assert stats['vns_score'][1] == 3 and stats['pre_cp_score'] == stats['vns_score']
    assert result['summary']['manual_boxes'] == 1
    assert stats['incumbent_source'] == 'cp_sat' and stats['cp_improvements']
    assert stats['cp_improvements'][0]['phase'] == 'manual_boxes'
    native = [p for p in stats['phases'] if 'hint' in p]
    assert all(p['hint']['valid'] and p['hint']['completed'] == p['hint']['variables'] for p in native)
    assert all(p['solutions'] for p in native)
    assert stats['presolve']['enabled'] and stats['presolve']['probing_level'] == 0


def test_worse_vns_result_cannot_replace_greedy(run, monkeypatch):
    from solvers import warehouse_relocation_vns as vns
    monkeypatch.setattr(vns, 'solve', lambda evaluate, *args, **kwargs: (evaluate(()), dict(target_reached=False)))
    monkeypatch.setattr('modules.relocation.deep_ortools_model.monotonic', lambda: float('inf'))
    result, _, _, _ = run([item('A', n, f'C15-{i}-2') for i, n in enumerate((4, 3, 3), 1)],
                           cap=10, per_layer=5, height=2)
    stats = result['search_stats']
    assert not stats['vns_used'] and stats['pre_cp_score'] == stats['greedy_score']
    assert result['summary']['down_count'] == 2


@pytest.mark.parametrize('error,reason', [(ValueError('invalid hint'), 'hint_invalid'),
                                        (TimeoutError('hint deadline'), 'hint_timeout')])
def test_unverified_hint_never_submitted_and_incumbent_preserved(run, monkeypatch, error, reason):
    from ortools.sat.python import cp_model
    from solvers import warehouse_deep_relocation_ortools as backend
    def reject(*args, **kwargs):
        raise error
    monkeypatch.setattr(backend, 'audit_hint', reject)
    monkeypatch.setattr(cp_model.CpSolver, 'solve', lambda *args, **kwargs: pytest.fail('不应提交未核验hint'))
    result, _, _, _ = run([item('A', n, f'C15-{i}-2') for i, n in enumerate((4, 3, 3), 1)],
                           cap=10, per_layer=5, height=2)
    stats = result['search_stats']
    assert stats['stop_reason'] == reason and stats['hint_error'] == str(error)
    assert result['summary']['down_count'] == -stats['pre_cp_score'][0] == 2
    assert not stats['cp_improvements'] and result['optimality'] == 'not_proven'
