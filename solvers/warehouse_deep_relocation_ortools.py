"""OR-Tools CP-SAT深度移库：共享预算的五级词典序，逐阶段证明。"""
from math import floor
from time import monotonic

from ortools.sat.python import cp_model
from ortools.graph.python import min_cost_flow

from modules.relocation.deep_model import allowed, packing
from modules.relocation.deep_ortools_model import build
from modules.relocation.deep_ortools_hint import audit_hint, put_complete_hint


class SolutionTrace(cp_model.CpSolverSolutionCallback):
    """记录原生解接收；业务改善仍以独立评价的完整五级目标为准。"""
    def __init__(self):
        super().__init__()
        self.solutions = []

    def on_solution_callback(self):
        self.solutions.append(dict(solve_s=self.wall_time, value=self.objective_value,
                                   bound=self.best_objective_bound,
                                   source=self.response_proto.solution_info))


def independent_moves(stock, layout, sources, targets, deadline):
    """零搬箱独立下移的最大流最小费用匹配；也是CP-SAT的合法初解。"""
    occupied = {r['slot_id'] for r in stock if r['base_quantity']}
    empty = [t for t in targets if t not in occupied]
    flow = min_cost_flow.SimpleMinCostFlow()
    names, arcs = list(sources), {}
    start, finish = len(names) + len(empty), len(names) + len(empty) + 1
    for i, source in enumerate(names):
        if packing([sources[source]], stock) is None:
            continue
        flow.add_arc_with_capacity_and_unit_cost(start, i, 1, 0)
        for j, target in enumerate(empty):
            if monotonic() >= deadline:
                return (), False, 0
            if allowed(stock, sources[source], target, layout):
                arc = flow.add_arc_with_capacity_and_unit_cost(i, len(names) + j, 1,
                                                              round(layout.leg(source, target)['distance'] * 1000))
                arcs[arc] = (target, (source,))
    for j in range(len(empty)):
        flow.add_arc_with_capacity_and_unit_cost(len(names) + j, finish, 1, 0)
    flow.set_node_supply(start, len(names))
    flow.set_node_supply(finish, -len(names))
    if flow.solve_max_flow_with_min_cost() != flow.OPTIMAL:
        raise RuntimeError('深度移库OR-Tools独立下移匹配失败')
    state = tuple(pair for arc, pair in arcs.items() if flow.flow(arc))
    return state, len(state) == len(names), flow.optimal_cost()


def merge_initial(evaluate, stock, sources, floors, initial, deadline):
    """先利用合法追加/合并，再占空位；只构造初解，不替代CP-SAT证明。"""
    best_state, best = initial, evaluate(initial)
    order = sorted(sources, key=lambda s: (sum(stock[i]['boxes'] for i in sources[s]), s))
    checks = 0
    for state in dict.fromkeys(((), initial)):
        current = evaluate(state)
        while True:
            used = {s for _, members in state for s in members}
            changed = False
            for source in (s for s in order if s not in used):
                closed = {t['floor_slot'] for t in current['tasks'] if not t['returns_full_pallet']}
                permitted = evaluate.source_targets[source]
                merged = [state[:i] + ((floor, members + (source,)),) + state[i + 1:]
                          for i, (floor, members) in enumerate(state)
                          if floor in permitted and not current['tasks'][i]['returns_full_pallet']]
                merged += [state + ((t, (source,)),) for t in permitted if t in floors and t not in closed]
                empty = [state + ((t, (source,)),) for t in permitted if t not in floors and t not in closed]
                chosen, value, returning = None, None, None
                for candidates in (merged, empty):
                    for candidate in candidates:
                        if monotonic() >= deadline:
                            return best_state, best, checks
                        trial = evaluate(candidate)
                        checks += 1
                        if trial is None:
                            continue
                        if trial['score'][0] < current['score'][0]:
                            if value is None or trial['score'] < value['score']:
                                chosen, value = candidate, trial
                        elif (trial['score'][0] == current['score'][0] and len(candidate) > len(state)
                              and trial['tasks'][-1]['returns_full_pallet']
                              and trial['tasks'][-1]['original_floor_indices']):
                            if returning is None or trial['score'] < returning[1]['score']:
                                returning = candidate, trial
                    if chosen is not None:
                        break
                if chosen is None and returning is not None:
                    chosen, value = returning
                if chosen is not None:
                    state, current, changed = chosen, value, True
                    if current['score'] < best['score']:
                        best_state, best = state, current
                    if -best['score'][0] == len(sources):
                        return best_state, best, checks
            if not changed:
                break
    return best_state, best, checks


def add_hints(model, groups, tasks, sources, deadline=float('inf')):
    """数量模型的等价空位提示按最小源托序号排列，实际incumbent不变。"""
    initial = {}
    for task in tasks:
        initial.setdefault(task['floor_slot'], []).append(task)
    buckets = {}
    ranks = {s: i for i, s in enumerate(sources)}
    for group in groups:
        if 'symmetry_key' in group:
            buckets.setdefault(group['symmetry_key'], []).append(group)
    for chain in buckets.values():
        pool = [t for g in chain for t in initial.get(g['floor'], [])]
        pool.sort(key=lambda t: min(ranks[s] for s in t['source_slots']))
        for i, group in enumerate(chain):
            initial[group['floor']] = [pool[i]] if i < len(pool) else []
    model.clear_hints()
    for group in groups:
        queue = initial.get(group['floor'], [])
        task = queue.pop(0) if queue else None
        members = task['source_slots'] if task else ()
        model.add_hint(group['active'], int(bool(members)))
        if not isinstance(group['returning'], int):
            model.add_hint(group['returning'], int(bool(task and task['returns_full_pallet'])))
        for s, x in group['choices'].items():
            model.add_hint(x, int(s in members))
        for s, x in group['origins'].items():
            model.add_hint(x, int(bool(task and task['returns_full_pallet'] and s == members[0])))
        if 'first_source' in group:
            model.add_hint(group['first_source'], min((ranks[s] for s in members), default=len(sources)))
    values, info = audit_hint(model, deadline)
    if not info['valid']:
        raise ValueError('深度移库完整hint未通过约束核验：' + str(info['violations']))
    put_complete_hint(model, values, deadline)
    return info


def solve(stock, layout, sources, floors, targets, options, deadline):
    from modules.relocation.deep_planning import evaluator
    started = monotonic()
    stats = dict(engine='CP-SAT', threads=options['threads'], phases=[], down_count_bound=len(sources),
                 model_s=0, model_stages=[])
    state, complete, distance = independent_moves(stock, layout, sources, targets, deadline)
    stats.update(initial_down_count=len(state), matching_s=monotonic() - started)
    optimality = 'not_proven'
    if complete:
        stats.update(engine='min-cost-flow', down_count_bound=len(sources), elapsed_s=monotonic() - started,
                     phases=[dict(name=name, status='OPTIMAL', value=value, bound=value, proven=True)
                             for name, value in zip(('down_count', 'manual_boxes', 'regroupings', 'temporary_transfers', 'distance_mm'),
                                                    (-len(sources), 0, 0, 0, distance))])
        return state, 'optimal', stats
    evaluate = evaluator(stock, layout, sources, floors, targets, float('inf'))
    incumbent = evaluate(state)
    stats['incumbent_source'] = 'matching'
    warm_started = monotonic()
    warm_deadline = min(deadline, warm_started + min(3, max(0, deadline - warm_started) * .1))
    warm_state, warm, checks = merge_initial(evaluate, stock, sources, floors, state, warm_deadline)
    if warm['score'] < incumbent['score']:
        state, incumbent = warm_state, warm
        stats['incumbent_source'] = 'greedy_merge'
    stats.update(warm_start_s=monotonic() - warm_started, warm_start_checks=checks,
                 warm_start_engine='greedy_merge', warm_start_down_count=-incumbent['score'][0],
                 warm_start_score=incumbent['score'])
    stats['greedy_score'] = incumbent['score']
    vns_started = monotonic()
    vns_budget = min(15, max(0, deadline - vns_started) * .5)
    stats.update(vns_s=0, vns_budget_s=vns_budget, vns_score=None, vns_used=False, cp_improvements=[])
    if -incumbent['score'][0] < len(sources) and vns_budget > 0 and any(evaluate.source_targets.values()):
        from solvers.warehouse_relocation_vns import solve as vns_solve
        order = sorted(sources, key=lambda s: (sum(stock[i]['boxes'] for i in sources[s]), s))
        vns_result, vns_stats = vns_solve(evaluate, sources, targets, vns_started + vns_budget,
                                          seed=options['seed'], source_orders=[order],
                                          source_targets=evaluate.source_targets, initial_state=state,
                                          stop_down_count=len(sources))
        # 空位上的合满返回动作无下移/腾位收益，模型中已删去；移除后仍按原快照核验。
        vns_state = tuple((t['floor_slot'], tuple(t['source_slots'])) for t in vns_result['tasks']
                          if not t['returns_full_pallet'] or t['original_floor_indices'])
        vns_result = evaluate(vns_state)
        if vns_result is None:
            raise RuntimeError('VNS初解无法映射至深度移库分组')
        stats.update(vns_s=monotonic() - vns_started, vns_score=vns_result['score'], vns_stats=vns_stats)
        if vns_result['score'] < incumbent['score']:
            state, incumbent = vns_state, vns_result
            stats.update(incumbent_source='vns', vns_used=True)
    stats['pre_cp_score'] = incumbent['score']
    if len(incumbent['tasks']) > 4 and -incumbent['score'][0] < len(sources):
        from solvers.warehouse_deep_relocation_local import repair
        stats['pre_cp_state'] = state
        state, incumbent, local = repair(stock, layout, sources, floors, targets, options, deadline,
                                         state, incumbent, evaluate)
        stats.update(engine='CP-SAT local repair', local_repair=local, model_s=local['model_s'],
                     stop_reason=local.get('stop_reason','local_repair_finished'))
        stats['cp_improvements'] = local['improvements']
        if local['improvements']:
            stats['incumbent_source'] = 'cp_sat_local'
        if -incumbent['score'][0] == len(sources):
            stats['phases'].append(dict(name='down_count',status='upper_bound',value=-len(sources),
                                        bound=-len(sources),proven=True))
        stats['elapsed_s'] = monotonic()-started
        return state, optimality, stats
    down_proven = -incumbent['score'][0] == len(sources)
    if down_proven:
        stats['down_count_bound'] = len(sources)
        stats['phases'].append(dict(name='down_count', status='upper_bound', value=-len(sources),
                                    bound=-len(sources), proven=True))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = options['threads']
    solver.parameters.random_seed = options['seed'] % (2**31 - 1)
    solver.parameters.relative_gap_limit = options['mip_gap']
    # 保留基本预处理，禁止短预算中昂贵的探测与子句扩张。
    solver.parameters.cp_model_presolve = True
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.probing_deterministic_time_limit = 0
    solver.parameters.presolve_probing_deterministic_time_limit = 0
    stats['presolve'] = dict(enabled=True, probing_level=0, probing_deterministic_time_limit=0)
    model = None
    names = ('down_count', 'manual_boxes', 'regroupings', 'temporary_transfers', 'distance_mm')
    for phase_index, name in enumerate(names):
        if phase_index == 0 and down_proven:
            continue
        if model is None or phase_index == 1:
            model_started = monotonic()
            try:
                model, groups, decisions, objectives, scale = build(stock, layout, sources, floors, targets, deadline,
                                                                   costs=phase_index > 0)
            except TimeoutError:
                stats['model_s'] += monotonic() - model_started
                stats['stop_reason'] = 'model_timeout'
                break
            build_s = monotonic() - model_started
            stats['model_s'] += build_s
            stage = dict(phase=name, costs=phase_index > 0, build_s=build_s,
                         variables=len(model.proto.variables), constraints=len(model.proto.constraints),
                         pruned_groups=len(targets) + sum(t in floors for t in targets) - len(groups),
                         symmetry_groups=sum('symmetry_key' in g for g in groups))
            stats['model_stages'].append(stage)
            if len(stats['model_stages']) == 1:
                stats.update(variables=stage['variables'], constraints=stage['constraints'])
            stats['quantity_scale'] = scale
            if phase_index == 0:
                model.add(objectives[0] <= incumbent['score'][0])
            else:
                model.add(objectives[0] == incumbent['score'][0])
            error = model.validate()
            if error:
                raise ValueError('深度移库OR-Tools模型无效：' + error)
        objective = objectives[phase_index]
        if isinstance(objective, int):
            stats['phases'].append(dict(name=name, status='constant', value=objective, proven=True))
            if name == 'down_count':
                stats['down_count_bound'] = 0
            continue
        model.minimize(objective)
        hint_started = monotonic()
        try:
            hint_info = add_hints(model, groups, incumbent['tasks'], sources, deadline)
        except (TimeoutError, ValueError) as error:
            stats.update(stop_reason='hint_timeout' if isinstance(error, TimeoutError) else 'hint_invalid',
                         hint_error=str(error))
            break
        hint_s = monotonic() - hint_started
        remaining = deadline - monotonic()
        if remaining <= 0:
            stats['stop_reason'] = 'time_limit'
            break
        solver.parameters.max_time_in_seconds = remaining
        trace = SolutionTrace()
        status = solver.solve(model, trace)
        phase = dict(name=name, status=solver.status_name(status), solve_s=solver.wall_time, proven=False,
                     hint_s=hint_s, hint=hint_info, native_budget_s=remaining,
                     solutions=trace.solutions, branches=solver.num_branches, conflicts=solver.num_conflicts,
                     hint_accepted=any('hint' in s['source'] for s in trace.solutions),
                     first_solution_s=trace.solutions[0]['solve_s'] if trace.solutions else None,
                     native_objective_improvements=sum(s['value'] < hint_info['objective'] for s in trace.solutions))
        stats['phases'].append(phase)
        if status == cp_model.MODEL_INVALID:
            raise ValueError('深度移库OR-Tools模型无效：' + solver.solution_info())
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if status == cp_model.INFEASIBLE:
                raise RuntimeError('深度移库模型不可行，已验证的匹配初解应始终可行')
            stats['stop_reason'] = 'no_incumbent'
            break  # 保留上一阶段可行解；首阶段无解时保留OR-Tools匹配初解。
        value, bound = solver.value(objective), solver.best_objective_bound
        phase.update(value=value, bound=bound, proven=abs(value - bound) < 1e-6)
        if name == 'down_count':
            stats['down_count_bound'] = min(len(sources), floor(-bound + 1e-6))
        decoded = []
        for group in groups:
            members = [s for s, x in group['choices'].items() if solver.value(x)]
            if members:
                origin = next((s for s, x in group['origins'].items() if solver.value(x)), members[0])
                members.remove(origin)
                decoded.append((group['floor'], (origin, *members)))
        candidate = tuple(decoded)
        value_state = evaluate(candidate)
        if value_state is None:
            raise RuntimeError('深度移库模型解不符合组合与执行顺序')
        if value_state['score'] <= incumbent['score']:
            if value_state['score'] < incumbent['score']:
                stats['cp_improvements'].append(dict(phase=name, before=incumbent['score'],
                                                      after=value_state['score'], elapsed_s=monotonic()-started))
                stats['incumbent_source'] = 'cp_sat'
            state, incumbent = candidate, value_state
        checked = incumbent['score']
        stats['objective_values'] = [checked[0], int(checked[1] * scale), *checked[2:]]
        if not phase['proven']:
            stats['stop_reason'] = 'unproven_phase'
            break
        expected = checked[phase_index] * scale if phase_index == 1 else checked[phase_index]
        if expected != value:
            raise RuntimeError('模型最优值与已验证可行初解矛盾')
        model.add(objective == value)
    else:
        optimality = 'optimal'
    stats['elapsed_s'] = monotonic() - started
    return state, optimality, stats
