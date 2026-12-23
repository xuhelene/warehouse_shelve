"""出库路径实验模型；不接入正式页面，所有容量运算使用精确分数。"""
from collections import defaultdict
from fractions import Fraction as F
from itertools import combinations
from math import ceil
from time import monotonic

from modules.picking_path.outbound_model import (  # noqa: F401 实验链沿用正式枚举实现
    RouteEnumerationLimit as ExperimentLimit, build_partition, enumerate_routes,
)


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
