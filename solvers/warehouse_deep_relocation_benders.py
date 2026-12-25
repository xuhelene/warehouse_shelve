"""深度移库第五阶段。集合打包主问题选择分组，最小费用流选择目标空位。"""
from math import ceil
from time import monotonic

from ortools.linear_solver import pywraplp
from ortools.sat.python import cp_model

from modules.relocation.deep_packing_model import Pattern, distance_cut, distance_master


def screen(patterns, sources, empty, score, scale, deadline, stats):
    """用搬箱量的必要条件缩小距离主问题。浮点 LP 仅建议价格，删列只用整数证书。"""
    gain = -score[0] - min(len(sources), len(empty))
    singles = [Pattern(None, (s,), 0, 0) for s in sources] if empty else []
    candidates = [p for p in patterns if p.repack <= score[2]]
    stats['before_screen'] = len(candidates) + len(singles)
    if gain == 0:
        return singles
    # 每次合并贡献 |成员| - 占用空位数。源托及原一层托都是至多用一次的资源。
    rows = [(int(p.manual * scale), len(p.members) - int(p.floor is None),
             p.members if p.floor is None else (*p.members, p.floor)) for p in candidates]
    lp = pywraplp.Solver.CreateSolver('GLOP')
    if not lp or not lp.SetSolverSpecificParametersAsString('num_omp_threads: 1'):
        return candidates + singles
    price = lp.NumVar(0, lp.infinity(), '')
    penalty = {s: lp.NumVar(0, lp.infinity(), '') for s in sorted({s for _, _, keys in rows for s in keys})}
    for cost, k, keys in rows:
        c = lp.RowConstraint(-lp.infinity(), cost, '')
        c.SetCoefficient(price, k)
        for s in keys:
            c.SetCoefficient(penalty[s], -1)
    lp.Maximize(gain * price - sum(penalty.values()))
    if deadline - monotonic() < .1:
        return candidates + singles
    lp.SetTimeLimit(int(1000 * min(1, deadline - monotonic())))
    if lp.Solve() != lp.OPTIMAL:
        return candidates + singles
    factor = 1000000
    weights = {s: max(0, round(x.solution_value() * factor)) for s, x in penalty.items()}
    adjusted = [(cost * factor + sum(weights[s] for s in keys), k) for cost, k, keys in rows]
    unit = min(cost // k for cost, k in adjusted)
    # slack = 所有入选合并的非负余量之和 + 未用于合并的资源价格之和。
    slack = score[1] * factor + sum(weights.values()) - gain * unit
    if slack < 0:
        raise RuntimeError('距离阶段的搬箱量证书与已知可行解矛盾')
    stats['screen_certificate'] = dict(weights=weights, unit=unit, factor=factor, slack=slack)
    kept = [p for p, (cost, k) in zip(candidates, adjusted) if cost - k * unit <= slack]
    return kept + [p for p in singles if weights.get(p.members[0], 0) <= slack]


def dual_prices(rows):
    """给定匹配，解差分约束 v[j]-v[i] <= c[i,j]-c[i,i]。未用空位价格为 0。"""
    n = len(rows)
    edges = [(i, j, c-row[i]) for i, row in enumerate(rows) if row is not None
             for j, c in enumerate(row) if i != j]

    def relax(arcs):
        v = [0] * n
        for _ in range(n):
            changed = False
            for i, j, d in arcs:
                if v[j] > v[i] + d:
                    v[j] = v[i] + d
                    changed = True
            if not changed:
                break
        return tuple(v)

    left = relax(edges)
    if not n or None in rows:
        return [left]
    # 方形匹配有多个最优对偶。正反两组价格及其中点给出互补的有效割。
    reverse = relax([(j, i, d) for i, j, d in edges])
    right = tuple(min(reverse)-w for w in reverse)
    middle = tuple((a+b)//2 for a, b in zip(left, right))
    return list(dict.fromkeys([left, right, middle]))


def optimize_distance(patterns, sources, empty, scale, solver, distance, assign, deadline, state, score):
    start = monotonic()
    phase = dict(name='distance_mm', status='FEASIBLE', proven=False, initial_mm=score[4],
                 value=score[4], bound=0, iterations=[], cuts=0, solve_s=0., matching_s=0., cut_s=0.)
    patterns = screen(patterns, sources, empty, score, scale, deadline, phase)
    phase['screen_s'] = monotonic() - start
    phase['patterns'] = len(patterns)
    model, selected, total = distance_master(patterns, sources, empty, score, scale)
    costs = []
    for p in patterns:
        if monotonic() >= deadline:
            raise TimeoutError('距离主问题建模超时')
        costs.append(sum(distance(s, p.floor) for s in p.members) if p.floor is not None else
                     [sum(distance(s, t) for s in p.members) for t in empty])
    phase.update(variables=len(model.proto.variables), build_s=monotonic()-start-phase['screen_s'])
    lookup = {(p.floor, p.members): i for i, p in enumerate(patterns)}
    current = [(t, lookup[None if t in empty else t, members]) for t, members in state]
    best = {i for _, i in current}
    current_cost = score[4]
    known = set()
    while deadline - monotonic() > .09:
        tick = monotonic()
        assigned = {t: costs[i] for t, i in current}
        rows = [assigned.get(t) for t in empty]
        new = []
        for prices in dual_prices(rows):
            if prices in known:
                continue
            coefficients = distance_cut(costs, prices)
            if sum(prices) + sum(coefficients[i] for _, i in current) != current_cost or any(v > 0 for v in prices):
                raise RuntimeError('距离对偶割在当前匹配上未取等')
            model.add(total >= sum(prices) + cp_model.LinearExpr.weighted_sum(selected, coefficients))
            known.add(prices)
            new.append(prices)
        if not new:
            raise RuntimeError('已定价分组仍有未闭合的主问题间隙')
        model.clear_hints()
        for i, x in enumerate(selected):
            model.add_hint(x, int(i in best))
        model.add_hint(total, phase['value'])
        phase['cut_s'] += monotonic()-tick
        phase['cuts'] = len(known)
        remaining = deadline - monotonic() - .09
        if remaining <= 0:
            break
        solver.parameters.max_time_in_seconds = remaining
        status = solver.solve(model)
        phase['solve_s'] += solver.wall_time
        step = dict(prices=new, status=solver.status_name(status), solve_s=solver.wall_time,
                    bound=solver.best_objective_bound, upper_mm=phase['value'])
        phase['iterations'].append(step)
        if status in (cp_model.INFEASIBLE, cp_model.MODEL_INVALID):
            raise RuntimeError('距离主问题与已知可行匹配矛盾：' + solver.response_stats())
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break
        phase['bound'] = max(phase['bound'], ceil(step['bound'] - 1e-6))
        step['master_mm'] = solver.value(total)
        if phase['bound'] == phase['value']:
            break
        tick = monotonic()
        chosen = [p for p, x in zip(patterns, selected) if solver.value(x)]
        # 独立下移托已由主问题显式选中，作为必配的单成员分组。
        candidate = assign(chosen, 0, sources, empty, distance, deadline)
        step['matching_s'] = monotonic() - tick
        phase['matching_s'] += step['matching_s']
        if monotonic() >= deadline:
            break
        current = [(t, lookup[None if t in empty else t, members]) for t, members in candidate]
        current_cost = sum(distance(s, t) for t, members in candidate for s in members)
        step.update(matched_mm=current_cost, state=candidate, elapsed_s=monotonic()-start)
        if current_cost < phase['value']:
            phase['value'] = current_cost
            phase.setdefault('first_improvement_s', step['elapsed_s'])
            state, best = candidate, {i for _, i in current}
        step['upper_mm'] = phase['value']
        if phase['bound'] > phase['value']:
            raise RuntimeError('距离主问题下界超过可行解')
        if phase['bound'] == phase['value'] or step['master_mm'] >= current_cost:
            break
    if phase['bound'] == phase['value']:
        phase.update(status='OPTIMAL', proven=True)
    phase['elapsed_s'] = monotonic()-start
    return state, phase
