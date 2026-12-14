"""出库路径实验模型；不接入正式页面，所有容量运算使用精确分数。"""
from collections import defaultdict
from fractions import Fraction as F
from itertools import combinations
from math import ceil
from time import monotonic


class ExperimentLimit(RuntimeError):
    """完整枚举未完成；不得以受限候选集证明原问题最优。"""


def route_lower(subset, boxes, limits):
    total = sum((boxes[i] for i in subset), F(0))
    smallest, largest = min(limits[i] for i in subset), max(limits[i] for i in subset)
    # 任一合法单托均满足 sum(q_i / C_i) <= sum(q_i) / min(C_i) <= 1。
    normalized = ceil(sum((boxes[i] / limits[i] for i in subset), F(0)))
    return max(1, 1 + ceil((total - smallest) / largest), normalized)


def tier_subsets(slots, limits):
    groups = [frozenset(i for i, value in enumerate(slots) if value == slot) for slot in dict.fromkeys(slots)]
    sets = [frozenset(range(len(slots))), *groups]
    sets.extend(a | b for a, b in combinations(groups, 2))
    seen = set()
    for subset in sets:
        for level in sorted(set(limits)):
            selected = frozenset(i for i in subset if limits[i] <= level)
            if selected and selected not in seen:
                seen.add(selected)
                yield selected


def add_tier_cuts(cp, model, arcs, slots, boxes, limits, deadline):
    count = 0
    for subset in tier_subsets(slots, limits):
        if monotonic() >= deadline:
            raise TimeoutError("容量分级约束建模超时")
        model.addConstr(cp.quicksum(v for (i, j), v in arcs.items() if i in subset and j not in subset)
                        >= route_lower(subset, boxes, limits))
        count += 1
    return count


def violated_cuts(values, boxes, limits, excluded, deadline, limit=16):
    """按分数弧的连接强度增长节点集合；只返回确实违反的必要容量约束。"""
    nodes = set(range(len(boxes)))
    seen, found = set(), []
    for seed in sorted(nodes):
        selected = {seed}
        while selected:
            if monotonic() >= deadline:
                return found
            subset = frozenset(selected)
            if subset not in seen and subset not in excluded:
                seen.add(subset)
                lower = route_lower(subset, boxes, limits)
                outgoing = sum(v for (i, j), v in values.items() if i in subset and j not in subset)
                if outgoing < lower - 1e-6:
                    found.append((subset, lower))
                    if len(found) >= limit:
                        return found
            rest = nodes - selected
            if not rest:
                break
            selected.add(max(sorted(rest), key=lambda j: sum(values.get((i, j), 0) + values.get((j, i), 0)
                                                             for i in selected)))
    return found


def equivalent_groups(picks, boxes, limits):
    groups = defaultdict(list)
    for i, row in enumerate(picks):
        groups[row['slot_id'], row['sku_id'], row.get('order_unit'), boxes[i], limits[i]].append(i)
    return list(groups.values())


def add_symmetry(model, picks, boxes, limits):
    """等价节点按访问位置排序，仍保留所有原节点，可分属不同托盘。"""
    count, n = 0, len(picks)
    position = list(model.getVars())[2 * n:3 * n]
    for group in equivalent_groups(picks, boxes, limits):
        for a, b in zip(group, group[1:]):
            model.addConstr(position[a] <= position[b])
            count += 1
    return count


def baseline_groups(picks):
    trips = defaultdict(list)
    for i, row in enumerate(picks):
        trips[row['trip']].append(i)
    return list(trips.values())


def set_arc_start(model, arcs, picks, boxes, limits, *, canonical=False):
    """提供完整可行初解，避免让初解补全子MIP消耗实验时间。"""
    n, selected = len(picks), set()
    loads, caps, positions = [0.] * n, [0.] * n, [0.] * n
    groups = baseline_groups(picks)
    if canonical:
        ranks = {i: rank for group in groups for rank, i in enumerate(group)}
        rename = {old: new for group in equivalent_groups(picks, boxes, limits)
                  for old, new in zip(sorted(group, key=lambda i: (ranks[i], i)), group)}
        groups = [[rename[i] for i in group] for group in groups]
    for group in groups:
        total = F(0)
        capacity = min(limits[i] for i in group)
        if sum((boxes[i] for i in group), F(0)) > capacity:
            raise ValueError("初解托盘容量无效")
        for rank, i in enumerate(group, 1):
            total += boxes[i]
            loads[i], caps[i], positions[i] = float(total), float(capacity), rank
        selected.update(zip([-1, *group], [*group, -1]))
    if not selected <= arcs.keys():
        raise ValueError("初解不能映射到当前弧模型")
    variables = list(model.getVars())
    values = loads + caps + positions + [int(edge in selected) for edge in arcs]
    if len(variables) != len(values):
        raise ValueError("初解变量顺序与实验模型不一致")
    model.setMipStart(variables, values)
    model.loadMipStart()


def enumerate_routes(slots, boxes, limits, distance, deadline, max_nodes=14, max_columns=20000):
    """对全部容量可行节点子集计算精确最短闭合路线，保留原节点及方向距离。"""
    n = len(slots)
    if n > max_nodes:
        raise ExperimentLimit(f"{n}节点超过完整路线枚举上限{max_nodes}")
    if any(q <= 0 or q > c for q, c in zip(boxes, limits)):
        raise ValueError("路线节点必须为正且不超过自身托盘容量")
    costs, previous, columns = {}, {}, []
    amounts, capacities = {0: F(0)}, {}
    edge = {(i, j): distance('STAGING' if i == -1 else slots[i], 'STAGING' if j == -1 else slots[j])
            for i in range(-1, n) for j in range(-1, n) if i != j}
    for mask in range(1, 1 << n):
        if monotonic() >= deadline:
            raise ExperimentLimit("完整路线枚举达到请求时限")
        bit = mask & -mask
        i, rest = bit.bit_length() - 1, mask ^ bit
        if rest and rest not in capacities:
            continue
        amount = amounts[rest] + boxes[i]
        capacity = min(capacities[rest], limits[i]) if rest else limits[i]
        if amount > capacity:
            continue
        amounts[mask], capacities[mask] = amount, capacity
        nodes = [j for j in range(n) if mask & (1 << j)]
        for last in nodes:
            smaller = mask ^ (1 << last)
            if not smaller:
                value, parent = edge[-1, last], -1
            else:
                value, parent = min((costs[smaller, k] + edge[k, last], k) for k in nodes if k != last)
            costs[mask, last], previous[mask, last] = value, parent
        value, last = min((costs[mask, j] + edge[j, -1], j) for j in nodes)
        route, remaining = [], mask
        while last != -1:
            route.append(last)
            parent = previous[remaining, last]
            remaining ^= 1 << last
            last = parent
        columns.append(dict(mask=mask, nodes=tuple(reversed(route)), cost=value))
        if len(columns) > max_columns:
            raise ExperimentLimit(f"完整路线候选数超过{max_columns}，本次不求解部分候选集")
    return columns


def build_partition(cp, copt, model, columns, n):
    variables = [model.addVar(vtype=copt.BINARY) for _ in columns]
    for i in range(n):
        model.addConstr(cp.quicksum(v for c, v in zip(columns, variables) if c['mask'] & (1 << i)) == 1)
    model.setObjective(cp.quicksum(c['cost'] * v for c, v in zip(columns, variables)), copt.MINIMIZE)
    return variables
