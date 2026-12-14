"""精确整数费用的一托一位匹配。"""
from fractions import Fraction
from math import lcm

from modules.slotting.inbound_objectives import integer_distance_costs
from core.business_settings import slot_allowed
from modules.slotting.inbound_distance_cache import ScopedDistanceCaches

from modules.slotting.inbound_model import check_deadline, is_subbox, preferred_levels


_distance_caches = ScopedDistanceCaches()


def match(groups, empty, layout, deadline):
    from ortools.graph.python import min_cost_flow

    has_tail = any(group["tail"] for group in groups)
    slots = [slot for slot, info in layout.slots.items()
             if slot in empty and (has_tail or info["level"] != 1)]
    # 同一进程跨请求复用；检查签名和读写缓存必须在同一临界区内。
    with _distance_caches.acquire() as cache:
        distance_costs, metadata = integer_distance_costs(
            layout, slots, len(groups), deadline, cache=cache,
        )
    if distance_costs is None:
        return None
    distance_unit = Fraction(metadata["distance_unit"])

    quantities = [Fraction(g["row"]["boxes"]) for g in groups]
    quantity_scale = lcm(*(q.denominator for q in quantities))
    count = len(groups)
    preference_weight = metadata["preference_weight"]
    maximum = max(distance_costs.values(), default=0)
    # 一单位箱数 > 一个不足一箱尾板未进第1层 > 一次偏好违背 > 全部距离变化，逐级严格优先。
    subbox_weight = count * (preference_weight + maximum) + 1
    quantity_weight = count * (subbox_weight + preference_weight + maximum) + 1
    skipped_costs = [int(q * quantity_scale) * quantity_weight for q in quantities]
    # OR-Tools 的弧费用和总费用使用有符号 64 位整数。
    if sum(skipped_costs) + quantity_weight >= 1 << 60:
        return None

    flow = min_cost_flow.SimpleMinCostFlow()
    sink = count + len(slots)
    assignment_arcs = {}
    for i, group in enumerate(groups):
        check_deadline(deadline)
        # 每组供应1单位流，必须在“分配一货位”和“不上架”中二选一。
        # 不上架按损失箱数计高额费用，从而优先最大化上架箱数。
        flow.set_node_supply(i, 1)
        flow.add_arc_with_capacity_and_unit_cost(i, sink, 1, skipped_costs[i])
        preferred = preferred_levels(group)
        for j, slot in enumerate(slots, count):
            # 只有合法空货位才建弧；整托禁止第1层，尾托可去其他层但计偏好费用。
            if not slot_allowed(layout, group["row"], slot):
                continue
            level = layout.slots[slot]["level"]
            if group["tail"] or level != 1:
                cost = ((is_subbox(group) and level != 1) * subbox_weight
                        + (level not in preferred) * preference_weight + distance_costs[slot])
                arc = flow.add_arc_with_capacity_and_unit_cost(i, j, 1, cost)
                assignment_arcs[arc] = (i, slot)
    # 货位到汇点容量为1，保证一托一位；汇点接收全部流，包括未上架组。
    for j in range(count, sink):
        flow.add_arc_with_capacity_and_unit_cost(j, sink, 1, 0)
    flow.set_node_supply(sink, -count)
    check_deadline(deadline)
    status = flow.solve()
    if status != flow.OPTIMAL:
        return None
    selected = [key for arc, key in assignment_arcs.items() if flow.flow(arc)]
    values = (
        sum((groups[i]["row"]["boxes"] for i, _ in selected), 0),
        sum(layout.slots[s]["level"] not in preferred_levels(groups[i]) for i, s in selected),
        float(sum((distance_costs[s] * distance_unit for _, s in selected), Fraction(0))),
    )
    names = ["quantity", "preference", "distance"]
    if any(is_subbox(g) for g in groups):
        names.insert(1, "subbox")
        values = (values[0], sum(is_subbox(groups[i]) and layout.slots[s]["level"] == 1 for i, s in selected), *values[1:])
    stages = [dict(name=name, status=0, objective=float(value), best_bound=float(value), mip_gap=0, proven_optimal=True)
              for name, value in zip(names, values)]
    return selected, stages
