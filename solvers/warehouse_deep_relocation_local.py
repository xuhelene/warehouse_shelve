"""围绕未下移托的2–4组CP修复；冻结其余任务，不提供全局最优证明。"""
from itertools import combinations, zip_longest
from time import monotonic

from ortools.sat.python import cp_model
from modules.relocation.deep_model import packing_summaries, summarize
from modules.relocation.deep_ortools_model import build


def neighborhoods(tasks, sources, summaries, source_targets, offset=0, deadline=float('inf')):
    """同货位任务作为闭包；优先释放能够合并腾位的同货主组。"""
    units = {}
    settled = {s for t in tasks if not t['returns_full_pallet'] for s in t['source_slots']}
    pending = sorted((s for s in sources if s not in settled), key=lambda s: (-summaries[s]['boxes'], s))
    for i, task in enumerate(tasks):
        units.setdefault(task['floor_slot'], []).append(i)
    plans = []
    for focus in pending[offset % len(pending):] + pending[:offset % len(pending)] if pending else []:
        owner = summaries[focus]['owners']
        related = [f for f, ids in units.items() if f in source_targets[focus]
                   and any(summaries[s]['owners'] == owner for i in ids for s in tasks[i]['source_slots'])]
        forced = {f for f, ids in units.items() if any(focus in tasks[i]['source_slots'] for i in ids)}
        pairs = []
        for a, b in combinations(related, 2):
            if monotonic() >= deadline:
                return plans
            ids = units[a] + units[b]
            if len(ids) > 4 or not forced <= {a, b}:
                continue
            members = [s for i in ids for s in tasks[i]['source_slots']]
            shape = packing_summaries([summaries[s] for s in members])
            movable = all(not tasks[i]['original_floor_indices'] for i in ids)
            pairs.append(((not (movable and shape and not shape['returns_full_pallet']),
                           sum(summaries[s]['boxes'] for s in members), a, b), ids))
        for _, selected in sorted(pairs):
            selected = set(selected)
            others = sorted(related, key=lambda f: (sum(summaries[s]['boxes'] for i in units[f]
                                                        for s in tasks[i]['source_slots']), f))
            for f in others:
                if not selected.intersection(units[f]) and len(selected) + len(units[f]) <= 4:
                    selected.update(units[f])
            if 2 <= len(selected) <= 4 and selected not in [set(p['released']) for p in plans]:
                plans.append(dict(focus=focus, released=sorted(selected)))
            if len(plans) >= 16:
                return plans
    return plans


def residual(tasks, released, sources, floors, targets, source_targets):
    """冻结任务先执行；已返回高层的原一层托不再进入残余一层库存。"""
    released = set(released)
    touched = {tasks[i]['floor_slot'] for i in released}
    if any(i not in released and t['floor_slot'] in touched for i, t in enumerate(tasks)):
        raise ValueError('局部修复未包含完整腾位前驱/后继闭包')
    fixed = [t for i, t in enumerate(tasks) if i not in released]
    fixed_state = tuple((t['floor_slot'], tuple(t['source_slots'])) for t in fixed)
    used = {s for t in fixed for s in t['source_slots']}
    pool = {s: ids for s, ids in sources.items() if s not in used}
    closed = {t['floor_slot'] for t in fixed if not t['returns_full_pallet']}
    consumed = {t['floor_slot'] for t in fixed}
    available = tuple(t for t in targets if t not in closed and any(t in source_targets[s] for s in pool))
    original = {t: ids for t, ids in floors.items() if t not in consumed and t in available}
    initial = tuple((t['floor_slot'], tuple(t['source_slots'])) for i, t in enumerate(tasks) if i in released)
    return fixed_state, pool, original, available, initial


def expanded_neighborhoods(tasks, sources, summaries, source_targets, offset, deadline):
    """交错覆盖2/3/4组；共享空位的其他货主组也可参与腾位，原硬约束不变。"""
    units = {}
    for i, task in enumerate(tasks):
        units.setdefault(task['floor_slot'], []).append(i)
    settled = {s for t in tasks if not t['returns_full_pallet'] for s in t['source_slots']}
    focuses = sorted((s for s in sources if s not in settled), key=lambda s: (-summaries[s]['boxes'], s))
    if not focuses:
        focuses = list(dict.fromkeys(s for t in sorted(tasks, key=lambda t: (-t['manual_boxes'], -t['distance_mm']))
                                    for s in t['source_slots']))
    streams = []
    for focus in focuses:
        if monotonic() >= deadline:
            return
        forced = tuple(f for f, ids in units.items() if any(focus in tasks[i]['source_slots'] for i in ids))
        related = sorted((f for f in units if f in source_targets[focus] and f not in forced),
                         key=lambda f: (not any(summaries[s]['owners'] == summaries[focus]['owners']
                                                for i in units[f] for s in tasks[i]['source_slots']),
                                        sum(summaries[s]['boxes'] for i in units[f] for s in tasks[i]['source_slots']),f))
        shift = offset % max(1,len(related))
        related = related[shift:]+related[:shift]
        for size in (2,3,4):
            streams.append((focus,forced,combinations(related,size-len(forced))))
    for batch in zip_longest(*(stream for _,_,stream in streams)):
        for (focus,forced,_), chosen in zip(streams,batch):
            if monotonic() >= deadline:
                return
            if chosen is None:
                continue
            released = sorted(i for f in (*forced,*chosen) for i in units[f])
            if 2 <= len(released) <= 4:
                yield dict(focus=focus,released=released)


def repair(stock, layout, sources, floors, targets, options, deadline, state, incumbent, evaluate):
    from modules.relocation.deep_planning import evaluator
    from solvers.warehouse_deep_relocation_ortools import add_hints, SolutionTrace
    started = monotonic()
    summaries = {s: summarize(ids, stock) for s, ids in sources.items()}
    stats = dict(neighborhoods=[], improvements=[], before=incumbent['score'], model_s=0, solve_calls=0,
                 duplicate_candidates=0)
    seen = set()
    iterator, iterator_context, expansion_started = None, None, False
    while monotonic() < deadline:
        attempt = len(stats['neighborhoods'])
        context = tuple(sorted((t['floor_slot'],tuple(t['source_slots'])) for t in incumbent['tasks']))
        extended = expansion_started or attempt >= 4 or -incumbent['score'][0] == len(sources)
        if extended:
            if iterator_context != context:
                iterator = expanded_neighborhoods(incumbent['tasks'],sources,summaries,evaluate.source_targets,
                                                   attempt,deadline)
                iterator_context = context
            plans = iterator
        else:
            plans = iter(neighborhoods(incumbent['tasks'], sources, summaries, evaluate.source_targets, attempt,deadline))
        chosen = None
        for plan in plans:
            key = (context,tuple(sorted((incumbent['tasks'][i]['floor_slot'],
                                         tuple(incumbent['tasks'][i]['source_slots'])) for i in plan['released'])))
            if key not in seen:
                chosen = plan
                seen.add(key)
                break
            stats['duplicate_candidates'] += 1
        if chosen is None:
            if not extended:
                expansion_started = True
                continue
            stats['stop_reason'] = 'time_limit' if monotonic() >= deadline else 'neighborhoods_exhausted'
            break
        if monotonic() >= deadline:
            break
        until = min(deadline, monotonic() + (1.0 if extended else max(0,deadline-monotonic())/(4-attempt)))
        tasks = incumbent['tasks']
        fixed, pool, original, available, local_state = residual(tasks, chosen['released'], sources, floors,
                                                               targets, evaluate.source_targets)
        if evaluate(fixed) is None:
            raise RuntimeError('局部修复冻结任务无法独立执行')
        local_evaluate = evaluator(stock, layout, pool, original, available, float('inf'))
        local_best = local_evaluate(local_state)
        if local_best is None or evaluate(fixed + local_state)['score'] != incumbent['score']:
            raise RuntimeError('局部修复无法还原完整初解')
        entry = dict(attempt=attempt+1, focus=chosen['focus'], released=[i+1 for i in chosen['released']],
                     released_floors=sorted({tasks[i]['floor_slot'] for i in chosen['released']}),
                     fixed_groups=len(fixed), source_count=len(pool), targets=len(available), phases=[],
                     before=incumbent['score'], fixed_state=fixed, initial_local_state=local_state,
                     policy='expanded' if extended else 'first_four',
                     scope='local', global_proven=False)
        stats['neighborhoods'].append(entry)
        build_started = monotonic()
        try:
            model, groups, _, objectives, scale = build(stock, layout, pool, original, available, until, costs=True)
            entry.update(build_s=monotonic()-build_started, variables=len(model.proto.variables),
                         constraints=len(model.proto.constraints), scale=scale)
            stats['model_s'] += entry['build_s']
            model.add(objectives[0] <= local_best['score'][0])
            error = model.validate()
            if error:
                raise ValueError(error)
            solver = cp_model.CpSolver()
            solver.parameters.num_search_workers = options['threads']
            solver.parameters.random_seed = options['seed'] % (2**31-1)
            solver.parameters.relative_gap_limit = options['mip_gap']
            solver.parameters.cp_model_presolve = True
            solver.parameters.cp_model_probing_level = 0
            solver.parameters.probing_deterministic_time_limit = 0
            solver.parameters.presolve_probing_deterministic_time_limit = 0
            for index, name in enumerate(('down_count','manual_boxes','regroupings','temporary_transfers','distance_mm')):
                objective = objectives[index]
                if isinstance(objective, int):
                    continue
                model.minimize(objective)
                hint_started = monotonic()
                hint = add_hints(model, groups, local_best['tasks'], pool, until)
                hint_s = monotonic()-hint_started
                remaining = until-monotonic()
                if remaining <= 0:
                    raise TimeoutError('局部修复阶段预算耗尽')
                solver.parameters.max_time_in_seconds = remaining
                trace = SolutionTrace()
                status = solver.solve(model, trace)
                stats['solve_calls'] += 1
                phase = dict(name=name, status=solver.status_name(status), solve_s=solver.wall_time,
                             native_budget_s=remaining, hint_s=hint_s, hint=hint, solutions=trace.solutions,
                             branches=solver.num_branches, conflicts=solver.num_conflicts, proven=False)
                entry['phases'].append(phase)
                if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    if status in (cp_model.INFEASIBLE, cp_model.MODEL_INVALID):
                        raise RuntimeError('局部CP模型与已核验初解矛盾：'+solver.status_name(status))
                    break
                decoded = []
                for group in groups:
                    members = [s for s, x in group['choices'].items() if solver.value(x)]
                    if members:
                        origin = next((s for s,x in group['origins'].items() if solver.value(x)), members[0])
                        members.remove(origin)
                        decoded.append((group['floor'], (origin,*members)))
                candidate = tuple(decoded)
                value = local_evaluate(candidate)
                complete = evaluate(fixed+candidate)
                if value is None or complete is None:
                    raise RuntimeError('局部CP解无法拼回完整业务方案')
                if complete['score'] < incumbent['score']:
                    stats['improvements'].append(dict(attempt=attempt+1, phase=name, before=incumbent['score'],
                                                       after=complete['score'],elapsed_s=monotonic()-started))
                    state, incumbent = fixed+candidate, complete
                if value['score'] <= local_best['score']:
                    local_state, local_best = candidate, value
                objective_value, bound = solver.value(objective), solver.best_objective_bound
                phase.update(value=objective_value,bound=bound,local_proven=abs(objective_value-bound)<1e-6)
                if not phase['local_proven']:
                    break
                expected = local_best['score'][index] * (scale if index==1 else 1)
                if expected != objective_value:
                    raise RuntimeError('局部模型目标与业务评价不一致')
                model.add(objective == objective_value)
        except TimeoutError as error:
            entry['stop_reason'] = str(error)
            if 'build_s' not in entry:
                entry.update(build_s=monotonic()-build_started,build_timed_out=True)
                stats['model_s'] += entry['build_s']
        entry.update(after=incumbent['score'],after_state=state)
        if len(stats['neighborhoods']) == 4:
            stats.update(four_neighborhood_score=incumbent['score'],four_neighborhood_state=state,
                         four_neighborhood_s=monotonic()-started)
    stats.setdefault('stop_reason','time_limit')
    stats.setdefault('four_neighborhood_score',incumbent['score'])
    stats.setdefault('four_neighborhood_state',state)
    stats.update(after=incumbent['score'],elapsed_s=monotonic()-started)
    return state, incumbent, stats
