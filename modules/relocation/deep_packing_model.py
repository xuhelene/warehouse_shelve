"""空位通用、无原一层腾位链时的深度移库集合打包模型。"""
from collections import defaultdict
from fractions import Fraction
from math import lcm
from time import monotonic
from typing import NamedTuple

from ortools.sat.python import cp_model

from modules.relocation.deep_model import allowed, packing_summaries, summarize


class Pattern(NamedTuple):
    floor: str | None
    members: tuple
    manual: Fraction
    repack: int


def generate(stock, layout, sources, floors, targets, deadline):
    pallets = {**sources, **floors}
    data = {s: summarize(ids, stock) for s, ids in pallets.items()}
    patterns, empty, occupied = [], [], {}

    def check():
        if monotonic() >= deadline:
            raise TimeoutError('合法组合枚举未完成')

    for s in sources:
        check()
        if packing_summaries([data[s]]) is None:
            raise ValueError('集合打包要求每个源托可独立摆放')
    for t in targets:
        check()
        permitted = tuple(s for s, ids in sources.items() if allowed(stock, ids, t, layout))
        if not permitted:
            continue
        if t in floors:
            if allowed(stock, floors[t], t, layout):
                occupied[t] = permitted
        elif len(permitted) == len(sources):
            empty.append(t)
        else:
            raise ValueError('集合打包要求可用空位对所有源托通用')

    # 两两兼容仅作必要剪枝。每次扩展仍按全组最小规格重算层数。
    neighbors = {}
    for s in sources:
        check()
        neighbors[s] = {v for v in sources if v > s and data[s]['owners'] == data[v]['owners']
                        and packing_summaries([data[s], data[v]]) is not None}

    def extend(floor, members, rest):
        check()
        for s in rest:
            group = members + (s,)
            keys = group if floor is None else (floor, *group)
            items = [data[k] for k in keys]
            shape = packing_summaries(items)
            if shape is None:
                continue
            if shape['returns_full_pallet']:
                if floor is not None and any(all(allowed(stock, pallets[k], origin, layout)
                                                 for k in keys) for origin in group):
                    raise ValueError('存在合满回高层腾位组合，需使用含腾位前驱的模型')
                continue
            if len(keys) > 1:
                boxes = [p['boxes'] for p in items]
                manual = sum(boxes) - (0 if shape['repack'] else max(boxes))
                patterns.append(Pattern(floor, group, manual, int(shape['repack'])))
            extend(floor, group, [v for v in rest if v in neighbors[s]])

    if empty:
        extend(None, (), sorted(sources))
    for t, candidates in occupied.items():
        extend(t, (), sorted(candidates))
    check()
    return patterns, empty


def build(patterns, sources, empty):
    model = cp_model.CpModel()
    selected = [model.new_bool_var('') for _ in patterns]
    singles = model.new_int_var(0, min(len(empty), len(sources)), 'singles')
    uses = defaultdict(list)
    for p, x in zip(patterns, selected):
        for s in p.members:
            uses[s].append(x)
        if p.floor is not None:
            uses[p.floor].append(x)
    for choices in uses.values():
        model.add_at_most_one(choices)
    # 有空位且数量未满时可再下一托。已全下移时，拆出一个成员独占空位严格减少搬箱量。
    model.add(singles + sum(x for p, x in zip(patterns, selected) if p.floor is None)
              == min(len(empty), len(sources)))
    down = singles + sum(len(p.members) * x for p, x in zip(patterns, selected))
    model.add(down <= len(sources))
    scale = lcm(*(p.manual.denominator for p in patterns))
    weights = [int(p.manual * scale) for p in patterns]
    if sum(weights) >= 2**50:
        raise ValueError('集合打包人工箱数精确整数化范围过大')
    manual = cp_model.LinearExpr.weighted_sum(selected, weights)
    repacks = sum(x for x, p in zip(selected, patterns) if p.repack)
    return model, selected, singles, [-down, manual, repacks, 0], scale


def distance_master(patterns, sources, empty, score, scale):
    """显式选择独立托。保持前四级目标值，允许改变成员及追加的原一层位。"""
    model = cp_model.CpModel()
    selected = [model.new_bool_var('') for _ in patterns]
    uses = defaultdict(list)
    for p, x in zip(patterns, selected):
        for s in p.members:
            uses[s].append(x)
        if p.floor is not None:
            uses[p.floor].append(x)
    for slot, choices in uses.items():
        if slot in sources and -score[0] == len(sources):
            model.add_exactly_one(choices)
        else:
            model.add_at_most_one(choices)
    model.add(sum(len(p.members) * x for p, x in zip(patterns, selected)) == -score[0])
    model.add(sum(x for p, x in zip(patterns, selected) if p.floor is None)
              == min(len(sources), len(empty)))
    model.add(sum(int(p.manual * scale) * x for p, x in zip(patterns, selected)) == score[1])
    if score[2]:  # 最优重组数为零时，重组候选已全部排除。
        model.add(sum(x for p, x in zip(patterns, selected) if p.repack) == score[2])
    # 原位费用直接并入每条割。中转次数在当前动作集内恒为零。
    total = model.new_int_var(0, score[4], 'distance_mm')
    model.minimize(total)
    return model, selected, total


def distance_cut(costs, prices):
    """费用行是空位成本向量，原位组合的费用是固定整数。"""
    return [row if isinstance(row, int) else min(c - v for c, v in zip(row, prices))
            for row in costs]
