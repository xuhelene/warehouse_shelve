"""独立集合打包后端。数量阶段从空模型开始，不调用 VNS 或局部修复。"""
from functools import lru_cache
from math import floor
from time import monotonic

from ortools.graph.python import min_cost_flow
from ortools.sat.python import cp_model

from modules.relocation.deep_packing_model import build, generate
from solvers.warehouse_deep_relocation_benders import optimize_distance
from solvers.warehouse_deep_relocation_ortools import SolutionTrace


def assign(chosen, count, sources, empty, distance, deadline):
    """固定组合后的最小费用匹配，同时选择 count 个未参与合并的独立源托。"""
    fixed = [(p.floor, p.members) for p in chosen if p.floor is not None]
    groups = [p.members for p in chosen if p.floor is None]
    required = len(groups)
    if not required + count:
        return tuple(fixed)
    used = {s for p in chosen for s in p.members}
    if count:
        groups.extend((s,) for s in sources if s not in used)
    flow = min_cost_flow.SimpleMinCostFlow()
    start = len(groups) + len(empty)
    finish = start + 1
    arcs = {}
    for i, members in enumerate(groups):
        if monotonic() >= deadline:
            return tuple(fixed + list(zip(empty, groups[:required + count])))
        if i < required:
            flow.set_node_supply(i, 1)
        else:
            flow.add_arc_with_capacity_and_unit_cost(start, i, 1, 0)
        for j, t in enumerate(empty):
            cost = sum(distance(s, t) for s in members)
            arc = flow.add_arc_with_capacity_and_unit_cost(i, len(groups) + j, 1, cost)
            arcs[arc] = (t, members)
    for j in range(len(empty)):
        flow.add_arc_with_capacity_and_unit_cost(len(groups) + j, finish, 1, 0)
    flow.set_node_supply(start, count)
    flow.set_node_supply(finish, -required - count)
    if flow.solve() != flow.OPTIMAL:
        raise RuntimeError('集合打包空位匹配失败')
    return tuple(fixed + [pair for arc, pair in arcs.items() if flow.flow(arc)])


def solve(stock, layout, sources, floors, targets, options, deadline):
    start = monotonic()
    stats = dict(engine='CP-SAT set packing', threads=options['threads'], phases=[],
                 down_count_bound=len(sources), generation_s=0, model_s=0, solve_s=0, assignment_s=0)
    state, score = (), (0, 0, 0, 0, 0)
    optimality = 'not_proven'

    @lru_cache(None)
    def distance(s, t):
        return round(layout.leg(s, t)['distance'] * 1000)

    try:
        try:
            patterns, empty = generate(stock, layout, sources, floors, targets, deadline)
        finally:
            stats['generation_s'] = monotonic() - start
        tick = monotonic()
        model, selected, singles, objectives, scale = build(patterns, sources, empty)
        stats.update(model_s=monotonic()-tick, patterns=len(patterns), empty=len(empty),
                     quantity_scale=scale, variables=len(model.proto.variables), constraints=len(model.proto.constraints))
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = options['threads']
        solver.parameters.random_seed = options['seed'] % (2**31 - 1)
        solver.parameters.relative_gap_limit = options['mip_gap']
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.linearization_level = 2
        for index, name in enumerate(('down_count', 'manual_boxes', 'regroupings', 'temporary_transfers')):
            tick = monotonic()
            obj = objectives[index]
            if isinstance(obj, int):
                stats['phases'].append(dict(name=name, status='constant', value=obj, bound=obj, proven=True))
                continue
            model.minimize(obj)
            stats['model_s'] += monotonic() - tick
            remaining = deadline - monotonic() - 0.05
            if remaining <= 0:
                raise TimeoutError('集合打包达到共享时限')
            solver.parameters.max_time_in_seconds = remaining
            trace = SolutionTrace()
            status = solver.solve(model, trace)
            stats['solve_s'] += solver.wall_time
            phase = dict(name=name, status=solver.status_name(status), solve_s=solver.wall_time,
                         budget_s=remaining, solutions=trace.solutions, proven=False,
                         elapsed_s=monotonic()-start, variables=len(model.proto.variables))
            stats['phases'].append(phase)
            if status in (cp_model.MODEL_INVALID, cp_model.INFEASIBLE):
                raise RuntimeError('集合打包模型无效或与已验证解矛盾：' + solver.response_stats())
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                stats['stop_reason'] = 'no_solution_in_phase'
                break
            value, bound = solver.value(obj), solver.best_objective_bound
            phase.update(value=value, bound=bound, proven=abs(value-bound) < 1e-6)
            if index == 0:
                stats['down_count_bound'] = min(len(sources), floor(-bound + 1e-6))
            tick = monotonic()
            chosen = [p for p, x in zip(patterns, selected) if solver.value(x)]
            count = solver.value(singles)
            candidate = assign(chosen, count, sources, empty, distance, deadline)
            cost = sum(distance(s, t) for t, members in candidate for s in members)
            trial = (-count - sum(len(p.members) for p in chosen), int(sum(p.manual for p in chosen) * scale),
                     sum(p.repack for p in chosen), 0, cost)
            stats['assignment_s'] += monotonic() - tick
            if trial[index] != value or trial[:index] != score[:index]:
                raise RuntimeError('集合打包各阶段目标与还原方案不符')
            if trial < score:
                state, score = candidate, trial
            if not phase['proven']:
                stats['stop_reason'] = 'unproven_phase'
                break
            if score[index] != value:
                raise RuntimeError('集合打包最优证明与已有方案矛盾')
            tick = monotonic()
            model.add(obj == value)
            model.clear_hints()
            incumbent = {(t if t not in empty else None, group) for t, group in state}
            for p, x in zip(patterns, selected):
                model.add_hint(x, int((p.floor, p.members) in incumbent))
            model.add_hint(singles, sum(t in empty and len(group) == 1 for t, group in state))
            stats['model_s'] += monotonic() - tick
        else:
            if monotonic() >= deadline:
                raise TimeoutError('距离优化前已达到共享时限')
            state, phase = optimize_distance(patterns, sources, empty, scale, solver, distance,
                                             assign, deadline, state, score)
            stats['phases'].append(phase)
            stats['distance_model_s'] = phase['build_s'] + phase['cut_s']
            stats['model_s'] += stats['distance_model_s']
            stats['solve_s'] += phase['solve_s']
            stats['assignment_s'] += phase['matching_s']
            score = (*score[:4], phase['value'])
            if phase['proven']:
                optimality = 'optimal'
            else:
                stats['stop_reason'] = 'unproven_phase'
        stats['objective_values'] = score
    except TimeoutError as error:
        stats['stop_reason'] = str(error)
    stats['elapsed_s'] = monotonic() - start
    return state, optimality, stats
