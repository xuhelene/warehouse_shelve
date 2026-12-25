"""深度移库VNS：五级词典序、多起点、换组/交换与拆组重装。"""
from itertools import combinations
from random import Random
from time import monotonic


def solve(evaluate, sources, targets, deadline, *, seed=0, source_orders=None, source_targets=None,
          initial_state=(), stop_down_count=None):
    started = monotonic()
    random = Random(seed)
    sources, targets = tuple(sorted(sources)), tuple(sorted(targets))
    stats = dict(seed=seed, evaluations=0, checks=0, improvements=0, restarts=0, best_trace=[],
                 neighborhoods={k: 0 for k in ('insert', 'relocate', 'swap', 'position', 'rebuild')},
                 neighborhood_improvements={k: 0 for k in ('insert', 'relocate', 'swap', 'position', 'rebuild')})
    best = evaluate(initial_state)
    if best is None:
        raise ValueError('VNS初始方案不可执行')
    stats['evaluations'] = 1
    stats['target_reached'] = False

    class TargetReached(Exception):
        pass

    def check(state):
        nonlocal best
        if monotonic() >= deadline:
            raise TimeoutError
        stats['checks'] += 1
        stats['evaluations'] += 1
        value = evaluate(state)
        if value is not None and value['score'] < best['score']:
            best = value
            stats['improvements'] += 1
            stats['best_trace'].append(dict(elapsed_s=monotonic()-started, score=value['score']))
            if stop_down_count is not None and -best['score'][0] >= stop_down_count:
                raise TargetReached
        return value

    def insertions(state, pending):
        for source in pending:
            for i, (floor, members) in enumerate(state):
                if source_targets is not None and floor not in source_targets[source]:
                    continue
                yield state[:i] + ((floor, members + (source,)),) + state[i + 1:]
            for floor in targets if source_targets is None else source_targets[source]:
                yield state + ((floor, (source,)),)

    def repair(state, order, until=None, current=None):
        current = check(state) if current is None else current
        if current is None:
            return None
        while True:
            if until is not None and monotonic() >= until:
                return state, current
            used = {s for _, members in state for s in members}
            pending = [s for s in order if s not in used]
            chosen, value = state, current
            for source in pending:
                for candidate in insertions(state, [source]):
                    trial = check(candidate)
                    if trial is not None and trial['score'] < value['score']:
                        chosen, value = candidate, trial
                        # 构造先得到完整可行初解；零增量搬箱的下移先接受，后续邻域再改距离。
                        if trial['score'][0] < current['score'][0] and trial['score'][1] <= current['score'][1]:
                            break
                    if until is not None and monotonic() >= until:
                        return chosen, value
                if chosen != state:
                    break
            if chosen == state:
                return state, current
            state, current = chosen, value

    def neighbors(state, kind):
        if kind == 'insert':
            pending = [s for s in sources if all(s not in members for _, members in state)]
            yield from insertions(state, pending)
        elif kind == 'relocate':
            for i, (floor, members) in enumerate(state):
                for source in members:
                    rest = tuple(s for s in members if s != source)
                    reduced = state[:i] + (((floor, rest),) if rest else ()) + state[i + 1:]
                    yield from insertions(reduced, [source])
                    yield reduced  # 修复时可以一托换多托。
        elif kind == 'swap':
            for i, j in combinations(range(len(state)), 2):
                for a in state[i][1]:
                    for b in state[j][1]:
                        changed = list(state)
                        changed[i] = (state[i][0], tuple(b if s == a else s for s in state[i][1]))
                        changed[j] = (state[j][0], tuple(a if s == b else s for s in state[j][1]))
                        yield tuple(changed)
        elif kind == 'position':
            for i, (_, members) in enumerate(state):
                for floor in targets:
                    yield state[:i] + ((floor, members),) + state[i + 1:]
            for i, j in combinations(range(len(state)), 2):
                changed = list(state)
                changed[i], changed[j] = changed[j], changed[i]
                yield tuple(changed)
        else:
            # 整组撤销时包含所有后继，恢复原一层占用，避免保留虚构空位。
            for i in range(len(state)):
                yield state[:i]

    timed_out = False
    try:
        if stop_down_count is not None and -best['score'][0] >= stop_down_count:
            stats.update(target_reached=True, time_limit_reached=False)
            return best, stats
        if not sources or not targets:
            stats['time_limit_reached'] = monotonic() >= deadline
            return best, stats
        orders = list(source_orders or []) + [sources, tuple(reversed(sources))]
        # 一次重启的构造顺序打破并列；评价始终使用完整五级目标。
        while monotonic() < deadline:
            order = list(orders[stats['restarts']]) if stats['restarts'] < len(orders) else list(sources)
            if stats['restarts'] >= len(orders):
                random.shuffle(order)
            stats['restarts'] += 1
            # 初解最多使用剩余预算的四分之一，给实际邻域搜索保留时间。
            start_state = initial_state if stats['restarts'] == 1 else ()
            repaired = repair(start_state, order, monotonic() + (deadline - monotonic()) * .25)
            state, current = repaired
            kinds = tuple(stats['neighborhoods'])
            k = 0
            while k < len(kinds):
                kind = kinds[k]
                stats['neighborhoods'][kind] += 1
                improved = False
                for candidate in neighbors(state, kind):
                    trial = check(candidate)
                    if trial is None:
                        continue
                    # 包括零贡献的整托回高层动作，修复后再比较整个方案。
                    repair_order = list(order)
                    if kind == 'rebuild':
                        random.shuffle(repair_order)
                    repaired = repair(candidate, repair_order, monotonic() + (deadline - monotonic()) * .1, current=trial)
                    if repaired and repaired[1]['score'] < current['score']:
                        state, current = repaired
                        stats['neighborhood_improvements'][kind] += 1
                        improved = True
                        break
                if improved:
                    k = 0
                else:
                    k += 1
            # 扰动源托次序及整组边界后重装，不改动现场库存。
            if state:
                cut = random.randrange(len(state))
                random.shuffle(order)
                repair(state[:cut], order, monotonic() + (deadline - monotonic()) * .1)
            if len(sources) == 1:
                break
    except TargetReached:
        stats['target_reached'] = True
    except TimeoutError:
        timed_out = True
    stats['time_limit_reached'] = timed_out or monotonic() >= deadline
    return best, stats
