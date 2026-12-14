from copy import deepcopy
from fractions import Fraction as F
from itertools import combinations, permutations
from time import monotonic
from types import SimpleNamespace

from ortools.linear_solver import pywraplp
import pytest

from modules.picking_path import outbound_experiment_model as model
from solvers import outbound_copt_experiments as backend
from tests.test_outbound_capacity_cuts import CASES, feasible_routes
from tools.outbound_benchmark_validation import validate
from tools.outbound_customer_cases import prepare_case
from tools.generate_outbound_test_data import scenarios


@pytest.mark.parametrize('boxes,limits,slots', CASES)
def test_experimental_cuts_preserve_every_feasible_partition(boxes, limits, slots):
    boxes, limits = list(map(F, boxes)), list(map(F, limits))
    subsets = [frozenset(s) for size in range(1, len(boxes) + 1) for s in combinations(range(len(boxes)), size)]
    for routes in feasible_routes(boxes, limits):
        arcs = {(i, j) for route in routes for i, j in zip([-1, *route], [*route, -1])}
        for subset in subsets:
            assert sum(i in subset and j not in subset for i, j in arcs) >= model.route_lower(subset, boxes, limits)
    tiers = list(model.tier_subsets(slots, limits))
    assert len(tiers) == len(set(tiers)) and all(tiers)


@pytest.mark.parametrize('boxes,limits,slots', CASES)
def test_all_route_columns_match_asymmetric_brute_force(boxes, limits, slots):
    boxes, limits = list(map(F, boxes)), list(map(F, limits))
    positions = {slot: i + 1 for i, slot in enumerate(dict.fromkeys(slots))}
    positions['STAGING'] = 0
    distance = lambda a, b: 0 if a == b else 1 + (positions[a] * 7 + positions[b] * 3) % 11
    columns = model.enumerate_routes(slots, boxes, limits, distance, monotonic() + 10)
    expected = {}
    for size in range(1, len(slots) + 1):
        for subset in combinations(range(len(slots)), size):
            if sum(boxes[i] for i in subset) <= min(limits[i] for i in subset):
                def cost(route):
                    seq = ['STAGING', *(slots[i] for i in route), 'STAGING']
                    return sum(distance(a, b) for a, b in zip(seq, seq[1:]))
                expected[sum(1 << i for i in subset)] = min(cost(route) for route in permutations(subset))
    assert {c['mask']: c['cost'] for c in columns} == expected
    for column in columns:
        assert sum(1 << i for i in column['nodes']) == column['mask']


def test_partial_enumeration_is_never_returned_as_complete():
    args = (['A', 'B'], [F(1)] * 2, [F(10)] * 2, lambda a, b: float(a != b))
    with pytest.raises(model.ExperimentLimit, match='节点'):
        model.enumerate_routes(*args, monotonic() + 1, max_nodes=1)
    with pytest.raises(model.ExperimentLimit, match='候选数'):
        model.enumerate_routes(*args, monotonic() + 1, max_columns=1)
    with pytest.raises(model.ExperimentLimit, match='时限'):
        model.enumerate_routes(*args, monotonic() - 1)


def test_separation_detects_capacity_violation():
    values = {(-1, 0): 1., (0, 1): 1., (1, -1): 1.}
    found = model.violated_cuts(values, [F(6), F(6)], [F(10), F(10)], set(), monotonic() + 1)
    assert (frozenset({0, 1}), 2) in found
    assert not model.violated_cuts(values, [F(1), F(1)], [F(10), F(10)], set(), monotonic() + 1)


@pytest.fixture
def independent_engine(monkeypatch):
    """验证实验模型与业务输出；不是原生COPT性能测量。"""
    monkeypatch.setattr(pywraplp.Variable, 'x', property(lambda v: v.solution_value()), raising=False)
    constants = SimpleNamespace(BINARY='B', MINIMIZE=-1, OPTIMAL=0, TIMEOUT=8,
        Param=SimpleNamespace(Threads='threads', RelGap='gap', TimeLimit='time'),
        CbInfo=SimpleNamespace(BestObj='obj', BestBnd='bound', HasIncumbent='has'),
        CBCONTEXT_INCUMBENT=8, CBCONTEXT_MIPNODE=4, CBCONTEXT_MIPRELAX=1)

    class Callback:
        def getInfo(self, key):
            return dict(obj=self.model.objval, bound=self.model.bestbnd, has=self.model.hasmipsol)[key]
        def where(self):
            return constants.CBCONTEXT_INCUMBENT
        def interrupt(self):
            self.model.solver.InterruptSolve()

    class Model:
        def __init__(self):
            self.solver = pywraplp.Solver.CreateSolver('SCIP')
            self.callback = None
            self.status = None
        def addVar(self, vtype=None, lb=0, ub=1):
            return self.solver.BoolVar('') if vtype == 'B' else self.solver.NumVar(lb, ub, '')
        def addConstr(self, expression):
            return self.solver.Add(expression)
        def setObjective(self, expression, sense):
            self.solver.Minimize(expression)
        def getVars(self):
            return self.solver.variables()
        def getConstrs(self):
            return self.solver.constraints()
        def setMipStart(self, variables, values):
            for constraint in self.solver.constraints():
                activity = sum(constraint.GetCoefficient(v) * x for v, x in zip(variables, values))
                assert constraint.lb() - 1e-8 <= activity <= constraint.ub() + 1e-8
            self.solver.SetHint(variables, values)
        def loadMipStart(self):
            pass
        def setCallback(self, callback, contexts):
            self.callback = callback
            callback.model = self
        def setParam(self, name, value):
            if name == 'time':
                self.solver.SetTimeLimit(max(1, int(value * 1000)))
        def solve(self):
            self.status = self.solver.Solve()
            if self.callback:
                self.callback.callback()
        def clear(self):
            self.solver.Clear()
        hasmipsol = property(lambda s: s.status in (0, 1))
        objval = property(lambda s: s.solver.Objective().Value())
        bestbnd = property(lambda s: s.solver.Objective().BestBound())
        bestgap = property(lambda s: 0 if s.status == 0 else 1)

    cp = SimpleNamespace(quicksum=sum, CallbackBase=Callback)
    monkeypatch.setattr(backend, 'load_copt', lambda: (cp, constants))
    monkeypatch.setattr(backend, 'create_env', lambda cp: SimpleNamespace(createModel=lambda name: Model(), close=lambda: None))
    return cp, constants, Model


@pytest.mark.parametrize('variant', backend.VARIANTS)
def test_experiments_keep_fifo_quantities_capacity_and_exact_objective(independent_engine, variant):
    case = next(c for c in scenarios() if c['id'] == 'vertical_same_column')
    stock, orders, caps, layout, _ = prepare_case(case)
    original = deepcopy((stock, orders, caps))
    result = backend.solve(stock, orders, caps, layout, dict(time_limit_s=10, threads=1), variant=variant)
    validate(stock, orders, caps, layout, 1, result)
    assert (stock, orders, caps) == original
    assert result['solver_stages'] and all(s['proven'] and not s['used_baseline'] for s in result['solver_stages'])
    current = backend.solve(stock, orders, caps, layout, dict(time_limit_s=10, threads=1))
    assert result['total_distance'] == pytest.approx(current['total_distance'])


def test_route_limit_keeps_legal_baseline_without_claiming_optimal(independent_engine):
    case = next(c for c in scenarios() if c['id'] == 'vertical_same_column')
    stock, orders, caps, layout, _ = prepare_case(case)
    result = backend.solve(stock, orders, caps, layout, dict(time_limit_s=10, threads=1),
                           variant='route_partition', route_node_limit=1)
    validate(stock, orders, caps, layout, 1, result)
    assert any(s['status'] == 'experiment_limit' and not s['proven'] for s in result['solver_stages'])


def test_checkpoint_never_uses_future_solver_observations():
    result = dict(search=dict(initial_distance=100), solver_stages=[dict(start_s=.2, end_s=4, baseline_distance=100,
        published_distance=80, best_bound=80, proven=True, progress=[
            dict(elapsed_s=.5, objective=95, best_bound=40), dict(elapsed_s=2, objective=90, best_bound=60),
            dict(elapsed_s=4, objective=80, best_bound=80)])])
    first, third, fifth = backend.checkpoints(result, 4.1)
    assert (first['candidate_distance'], first['best_bound'], first['last_solver_observation_s']) == (95, 40, .5)
    assert (third['candidate_distance'], third['best_bound']) == (90, 60)
    assert fifth['all_submodels_proven'] and fifth['complete_call'] and fifth['relative_gap'] == 0
    assert not first['checkpoint_route_validated']


def test_driver_persists_pairing_and_checkpoints(independent_engine, tmp_path):
    import json
    from tools import experiment_outbound_copt as driver
    cp = independent_engine[0]
    monkey_env = SimpleNamespace(createModel=lambda name: independent_engine[2](), close=lambda: None)
    cp.Envr = lambda: monkey_env
    case = next(c for c in scenarios() if c['id'] == 'vertical_same_column')
    source = tmp_path / 'input.json'
    source.write_text(json.dumps(case), encoding='utf-8')
    target = tmp_path / 'results'
    code = driver.main(['--suite', 'scenarios', '--input', str(source), '--variants', 'current', 'route_partition',
                        '--repeats', '1', '--threads', '1', '--output', str(target)])
    assert code == 0
    assert len(json.loads((target / 'runs.json').read_text(encoding='utf-8'))) == 2
    assert (target / 'checkpoints.csv').exists() and (target / 'paired_comparison.csv').exists()


@pytest.mark.parametrize('boxes,limits,slots', CASES)
def test_symmetry_and_tiers_keep_bruteforce_optimum(independent_engine, boxes, limits, slots):
    from modules.picking_path.outbound_model import build_model
    cp, copt, Model = independent_engine
    boxes, limits = list(map(F, boxes)), list(map(F, limits))
    locations = dict(STAGING=0, A=10, B=-7, C=15)
    distance = lambda a, b: abs(locations[a] - locations[b])
    expected = min(sum(distance('STAGING', slots[r[0]]) + distance(slots[r[-1]], 'STAGING') +
        sum(distance(slots[a], slots[b]) for a, b in zip(r, r[1:])) for r in routes)
        for routes in feasible_routes(boxes, limits))
    solver = Model()
    picks = [dict(slot_id=s, sku_id='SKU') for s in slots]
    arcs = build_model(cp, copt, solver, picks, boxes, limits, distance, monotonic() + 10,
                       capacity_cuts=True, minimum_capacity=True)
    model.add_tier_cuts(cp, solver, arcs, slots, boxes, limits, monotonic() + 10)
    model.add_symmetry(solver, picks, boxes, limits)
    solver.solve()
    assert solver.status == 0 and solver.objval == pytest.approx(expected)


def test_combined_start_is_canonical_and_satisfies_every_constraint(independent_engine):
    from modules.picking_path.outbound_model import build_model
    cp, copt, Model = independent_engine
    picks = [dict(slot_id=s, sku_id=s, trip=trip) for s, trip in [('B', 1), ('A', 1), ('A', 1), ('A', 2)]]
    boxes, limits = list(map(F, [3, 1, 1, 1])), [F(10)] * 4
    solver = Model()
    arcs = build_model(cp, copt, solver, picks, boxes, limits, lambda a, b: float(a != b), monotonic() + 10,
                       capacity_cuts=True, minimum_capacity=True)
    assert model.add_symmetry(solver, picks, boxes, limits) == 2
    with pytest.raises(AssertionError):
        model.set_arc_start(solver, arcs, picks, boxes, limits)
    model.set_arc_start(solver, arcs, picks, boxes, limits, canonical=True)


def test_dynamic_callback_adds_violated_cuts_and_surfaces_errors():
    constants = SimpleNamespace(CbInfo=SimpleNamespace(BestObj='obj', BestBnd='bound', HasIncumbent='has'), CBCONTEXT_MIPRELAX=1)
    class Callback:
        def getInfo(self, key):
            return 0
        def where(self):
            return 1
        def getRelaxSol(self, variables):
            return [1.] * len(variables)
        def addUserCut(self, expression):
            self.added.append(expression)
        def interrupt(self):
            self.interrupted = True
    cp = SimpleNamespace(CallbackBase=Callback, quicksum=sum)
    stage = dict(progress=[], separation_s=0.)
    started = monotonic()
    callback = backend.observer(cp, constants, stage, {(-1, 0): 1., (0, 1): 1., (1, -1): 1.},
                                [F(6), F(6)], [F(10), F(10)], started, started + 10, True)
    callback.added = []
    callback.callback()
    assert stage['dynamic_cuts'] > 0 and callback.added and 'callback_error' not in stage
    callback.getInfo = lambda key: (_ for _ in ()).throw(RuntimeError('unsupported callback'))
    callback.callback()
    assert callback.interrupted and 'unsupported callback' in stage['callback_error']


@pytest.mark.parametrize('case_id,expected', [
    ('multi_WHCP01_2sku_60boxes_mode0_tails', 398.4),
    ('multi_WHCP01_4sku_60boxes_mode1_pallets', 228.),
    ('multi_WHCP03_3sku_60boxes_mode1_tails', 243.),
    ('multi_WHCP03_4sku_105boxes_mode1_pallets', 225.8),
])
def test_partition_on_four_archived_slow_examples(independent_engine, case_id, expected):
    import json
    from pathlib import Path
    source = Path('data/testing/outbound_distribution_cases.json')
    case = next(c for c in json.loads(source.read_text(encoding='utf-8-sig')) if c['id'] == case_id)
    stock, orders, caps, layout, _ = prepare_case(case)
    result = backend.solve(stock, orders, caps, layout, dict(time_limit_s=10, threads=1), variant='route_partition')
    validate(stock, orders, caps, layout, 1, result)
    assert all(s['enumeration_complete'] and s['proven'] and not s['used_baseline'] for s in result['solver_stages'])
    # 历史慢例清单的目标仅指待优化散货子模型；整托直送距离仍计入完整业务结果。
    assert sum(s['objective'] for s in result['solver_stages']) == pytest.approx(expected)
