"""独立的COPT出库实验求解链；正式页面和原求解器不调用本模块。"""
from fractions import Fraction as F
from math import isfinite, ulp
from time import monotonic, perf_counter

from modules.picking_path.outbound_model import build_model
from modules.picking_path.outbound_experiment_model import (
    ExperimentLimit, add_symmetry, add_tier_cuts, build_partition, enumerate_routes,
    set_arc_start, violated_cuts,
)
from solvers.copt_runtime import create_env, load_copt
from solvers.warehouse_outbound_copt import release_model
from solvers.warehouse_outbound_heuristic import _merge_trip_rows, _route, solve as business_solve


VARIANTS = ('current', 'route_partition', 'capacity_tiers', 'separated_cuts', 'symmetry', 'warm_start', 'combined')


def finite(value):
    return float(value) if value is not None and isfinite(value) and abs(value) < 1e25 else None


def record(stage, elapsed, objective, bound):
    item = dict(elapsed_s=elapsed, objective=finite(objective), best_bound=finite(bound))
    previous = stage['progress'][-1] if stage['progress'] else None
    if not previous or any(previous[k] != item[k] for k in ('objective', 'best_bound')) or elapsed - previous['elapsed_s'] >= .1:
        stage['progress'].append(item)


def observer(cp, copt, stage, arcs, boxes, limits, started, deadline, dynamic):
    class Callback(cp.CallbackBase):
        def __init__(self):
            super().__init__()
            self.excluded, self.rounds = set(), 0

        def callback(self):
            try:
                best = self.getInfo(copt.CbInfo.BestObj) if self.getInfo(copt.CbInfo.HasIncumbent) else None
                record(stage, monotonic() - started, best, self.getInfo(copt.CbInfo.BestBnd))
                if monotonic() >= deadline:
                    stage['deadline_reached'] = True
                    self.interrupt()
                    return
                if dynamic and self.where() == copt.CBCONTEXT_MIPRELAX and self.rounds < 8 and stage['separation_s'] < .2:
                    tick = perf_counter()
                    values = self.getRelaxSol(list(arcs.values()))
                    found = violated_cuts(dict(zip(arcs, values)), boxes, limits, self.excluded,
                                          min(deadline, monotonic() + .2 - stage['separation_s']))
                    for subset, lower in found:
                        self.addUserCut(cp.quicksum(v for (i, j), v in arcs.items() if i in subset and j not in subset) >= lower)
                        self.excluded.add(subset)
                    self.rounds += 1
                    stage.update(dynamic_cuts=len(self.excluded), separation_rounds=self.rounds)
                    stage['separation_s'] += perf_counter() - tick
            except Exception as error:
                stage['callback_error'] = f'{type(error).__name__}: {error}'
                self.interrupt()
    return Callback()


def solve(inventory, orders, capacities, layout, config, *, variant='current', session=None,
          route_node_limit=14, route_column_limit=20000):
    if variant not in VARIANTS:
        raise ValueError(f'未知实验版本：{variant}')
    started = monotonic()
    deadline = started + config['time_limit_s']
    cp, copt = load_copt()
    env = create_env(cp) if session is None else session.acquire(cp)[0]
    stages = []

    def optimize(task, distance, baseline):
        picks = baseline['picks']
        if len(picks) < 2:
            return [baseline]
        boxes = [F(p['base_quantity']) / F(p['conversion_ratio']) for p in picks]
        limits = [F(capacities[p['owner_code'], p['sku_id']]) for p in picks]
        stage = dict(task=task, owner_code=picks[0]['owner_code'], variant=variant, start_s=monotonic() - started,
                     baseline_distance=baseline['distance'], published_distance=baseline['distance'],
                     pick_nodes=len(picks), physical_slots=len({p['slot_id'] for p in picks}), progress=[],
                     modeling_s=0., optimizer_s=0., separation_s=0., dynamic_cuts=0, separation_rounds=0,
                     used_baseline=True, proven=False, status='budget_exhausted')
        stages.append(stage)
        if monotonic() >= deadline:
            stage['end_s'] = monotonic() - started
            return [baseline]
        model = env.createModel('outbound_experiment')
        try:
            tick = perf_counter()
            try:
                if variant == 'route_partition':
                    stage['enumeration_complete'] = False
                    columns = enumerate_routes([p['slot_id'] for p in picks], boxes, limits, distance, deadline,
                                               route_node_limit, route_column_limit)
                    stage.update(enumeration_complete=True, route_columns=len(columns))
                    variables = build_partition(cp, copt, model, columns, len(picks))
                    arcs = {}
                else:
                    arcs = build_model(cp, copt, model, picks, boxes, limits, distance, deadline,
                                       capacity_cuts=True, minimum_capacity=True, stats=stage)
                    if variant in ('capacity_tiers', 'combined'):
                        stage['tier_cuts'] = add_tier_cuts(cp, model, arcs, [p['slot_id'] for p in picks], boxes, limits, deadline)
                    if variant in ('symmetry', 'combined'):
                        stage['symmetry_constraints'] = add_symmetry(model, picks, boxes, limits)
                    if variant in ('warm_start', 'combined'):
                        set_arc_start(model, arcs, picks, boxes, limits, canonical=variant == 'combined')
                        stage['mip_start_submitted'] = True
            except (ExperimentLimit, TimeoutError) as error:
                stage.update(status='experiment_limit', limit_reason=str(error))
                return [baseline]
            finally:
                stage['modeling_s'] = perf_counter() - tick
            stage.update(variables=len(model.getVars()), constraints=len(model.getConstrs()))
            remaining = deadline - monotonic()
            if remaining <= 0:
                return [baseline]
            model.setParam(copt.Param.Threads, config['threads'])
            model.setParam(copt.Param.RelGap, 0)
            model.setParam(copt.Param.TimeLimit, remaining)
            dynamic = variant in ('separated_cuts', 'combined')
            callback = observer(cp, copt, stage, arcs, boxes, limits, started, deadline, dynamic)
            contexts = copt.CBCONTEXT_INCUMBENT | copt.CBCONTEXT_MIPNODE | copt.CBCONTEXT_MIPRELAX
            model.setCallback(callback, contexts)
            tick = perf_counter()
            try:
                model.solve()
            finally:
                stage['optimizer_s'] = perf_counter() - tick
            if stage.get('callback_error'):
                raise RuntimeError('COPT实验回调失败：' + stage['callback_error'])
            stage.update(status=model.status, best_bound=finite(model.bestbnd))
            record(stage, monotonic() - started, model.objval if model.hasmipsol else None, model.bestbnd)
            if not model.hasmipsol:
                stage['reason'] = 'no_mip_solution'
                return [baseline]
            stage.update(objective=finite(model.objval), mip_gap=finite(model.bestgap))
            if variant == 'route_partition':
                groups = [c['nodes'] for c, v in zip(columns, variables) if v.x > .5]
            else:
                chosen = [edge for edge, v in arcs.items() if v.x > .5]
                successors = {i: j for i, j in chosen if i != -1}
                groups = []
                for _, node in (edge for edge in chosen if edge[0] == -1):
                    group = []
                    while node != -1:
                        if node not in successors or node in group:
                            raise ValueError('实验路线含断路或子回路')
                        group.append(node)
                        node = successors.pop(node)
                    groups.append(group)
                if successors:
                    raise ValueError('实验路线包含脱离备货区的节点')
            if sorted(i for group in groups for i in group) != list(range(len(picks))):
                raise ValueError('实验路线未恰好覆盖每个原始节点一次')
            routes = []
            for group in groups:
                if sum((boxes[i] for i in group), F(0)) > min(limits[i] for i in group):
                    stage['reason'] = 'exact_capacity_validation'
                    return [baseline]
                routes.append(_route(_merge_trip_rows([picks[i] for i in group]), capacities, layout, task, distance, emit=True))
            value = sum(r['distance'] for r in routes)
            tolerance = 4 * len(picks) * max(ulp(value), ulp(baseline['distance']))
            if value > baseline['distance'] + tolerance:
                stage['reason'] = 'distance_worse_than_baseline'
                return [baseline]
            stage.update(used_baseline=False, published_distance=value,
                         proven=model.status == copt.OPTIMAL and model.bestgap <= 1e-8)
            return routes
        finally:
            stage['end_s'] = monotonic() - started
            release_model(model)

    try:
        result = business_solve(inventory, orders, capacities, layout, 1, deadline,
                                route_optimizer=optimize, route_strategy='COPT_EXPERIMENT')
    finally:
        if session is None:
            env.close()
    result.update(solver_stages=stages, model_variant=variant)
    result['search']['time_limit_reached'] = any(s.get('deadline_reached') or s['status'] in
        (copt.TIMEOUT, 'budget_exhausted', 'experiment_limit') for s in stages)
    if any(not s['proven'] for s in stages):
        result['warnings'].append('实验存在未证最优或受限任务，已保留完整可行路线；不得视为原问题最优。')
    return result


def checkpoints(result, elapsed, targets=(1, 3, 5)):
    """同一次运行的截至时刻最近观测；回调候选解未在采样时独立重建校验。"""
    stages = result['solver_stages']
    ready = min((s['start_s'] for s in stages), default=elapsed)
    fixed = result['search']['initial_distance'] - sum(s['baseline_distance'] for s in stages)
    rows = []
    for target in targets:
        upper, lower, observations, proven = fixed, fixed, [], True
        for s in stages:
            best = s['baseline_distance']
            bound = 0.
            seen = [v for v in s['progress'] if v['elapsed_s'] <= min(target, elapsed)]
            if seen:
                last = seen[-1]
                observations.append(last['elapsed_s'])
                best = min(best, last['objective']) if last['objective'] is not None else best
                bound = max(0., last['best_bound'] or 0.)
            ended = s['end_s'] <= target
            if ended:
                best = s['published_distance']
                bound = max(bound, s.get('best_bound') or 0.)
            upper += best
            lower += min(bound, best)
            proven = proven and ended and s['proven']
        available = target >= ready
        rows.append(dict(checkpoint_s=target, complete_call=elapsed <= target,
                         candidate_distance=upper if available else None, best_bound=lower if available else None,
                         relative_gap=max(0., upper - lower) / max(abs(upper), 1e-10) if available else None,
                         all_submodels_proven=available and bool(stages) and proven,
                         last_solver_observation_s=max(observations, default=None),
                         checkpoint_route_validated=elapsed <= target, observation_policy='latest_at_or_before_checkpoint'))
    return rows
