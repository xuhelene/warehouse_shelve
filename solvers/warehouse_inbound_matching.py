"""精确整数费用的一托一位匹配。"""
from fractions import Fraction
from math import lcm

from modules.slotting.inbound_objectives import integer_distance_costs
from core.business_settings import slot_allowed
from modules.slotting.inbound_distance_cache import ScopedDistanceCaches

from modules.slotting.inbound_model import check_deadline, preferred_levels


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
    # 一单位箱数优先于全部层位和距离代价，一次偏好改善优先于全部距离变化。
    quantity_weight = count * (preference_weight + max(distance_costs.values(), default=0)) + 1
    skipped_costs = [int(q * quantity_scale) * quantity_weight for q in quantities]
    # OR-Tools 的弧费用和总费用使用有符号 64 位整数。
    if sum(skipped_costs) + quantity_weight >= 1 << 60:
        return None

    flow = min_cost_flow.SimpleMinCostFlow()
    sink = count + len(slots)
    assignment_arcs = {}
    for i, group in enumerate(groups):
        check_deadline(deadline)
        flow.set_node_supply(i, 1)
        flow.add_arc_with_capacity_and_unit_cost(i, sink, 1, skipped_costs[i])
        preferred = preferred_levels(group)
        for j, slot in enumerate(slots, count):
            if not slot_allowed(layout, group["row"], slot):
                continue
            level = layout.slots[slot]["level"]
            if group["tail"] or level != 1:
                cost = (level not in preferred) * preference_weight + distance_costs[slot]
                arc = flow.add_arc_with_capacity_and_unit_cost(i, j, 1, cost)
                assignment_arcs[arc] = (i, slot)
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
    stages = [dict(name=name, status=0, objective=float(value), best_bound=float(value), mip_gap=0, proven_optimal=True)
              for name, value in zip(("quantity", "preference", "distance"), values)]
    return selected, stages
