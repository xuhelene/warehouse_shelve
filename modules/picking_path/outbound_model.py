"""按货主和任务构建带托盘容量的闭合路径模型。"""
from fractions import Fraction
from itertools import chain, combinations, islice
from math import ceil
from time import monotonic


CAPACITY_CUT_LIMIT = 255
ROUTE_NODE_LIMIT = 14
ROUTE_COLUMN_LIMIT = 20000


class RouteEnumerationLimit(RuntimeError):
    """完整枚举未完成；不得以受限候选集证明原问题最优。"""


def add_capacity_cuts(cp, model, arcs, slots, boxes, limits, deadline, stats, *, minimum_capacity=True):
    """最小容量节点所在路线受其容量限制，其余路线至多装最大容量；不改变整数可行路线。"""
    groups = {}
    for i, slot in enumerate(slots):
        groups.setdefault(slot, []).append(i)
    parts = list(groups.values())
    count = len(parts)
    # 总集合优先，保证最低发车趟数；小集合全枚举，大集合只取单货位和双货位。
    candidates = (chain.from_iterable(combinations(range(count), size) for size in range(1, count)) if count <= 8 else
                  chain(combinations(range(count), 1), combinations(range(count), 2)))
    quantities, capacities = list(map(Fraction, boxes)), list(map(Fraction, limits))
    stats.update(capacity_cuts=0, minimum_capacity_cuts=0, capacity_cut_limit=CAPACITY_CUT_LIMIT,
                 capacity_cut_scope="all_slot_subsets" if count <= 8 else "singletons_pairs_bounded")
    for selected in islice(chain([range(count)], candidates), CAPACITY_CUT_LIMIT):
        if monotonic() >= deadline:
            raise TimeoutError("出库COPT容量切割建模达到时间上限")
        subset = {i for group in selected for i in parts[group]}
        total = sum(quantities[i] for i in subset)
        maximum = max(capacities[i] for i in subset)
        lower = ceil(total / maximum)
        if minimum_capacity:
            # m条访问路线的总容量至多为 min(Q) + (m-1)*max(Q)。
            strengthened = max(1, 1 + ceil((total - min(capacities[i] for i in subset)) / maximum))
            stats["minimum_capacity_cuts"] += strengthened > lower
            lower = strengthened
        model.addConstr(cp.quicksum(arc for (i, j), arc in arcs.items() if i in subset and j not in subset) >= lower)
        stats["capacity_cuts"] += 1


def build_model(cp, copt, model, picks, boxes, limits, distance, deadline, *, capacity_cuts=False,
                minimum_capacity=True, stats=None):
    # -1 为备货区。拣货点各有一条入弧和出弧，备货区允许多次进出。
    slots = [row["slot_id"] for row in picks]
    depot = -1
    nodes = range(len(slots))
    locations = {**dict(enumerate(slots)), depot: "STAGING"}
    arcs = {}
    maximum = float(max(limits))
    # load为到达节点后的累计箱数，capacity为该趟容量上限，position为托内访问序号。
    # 每个节点的变量上下界将其SKU容量纳入限制，整趟最终受最小SKU容量约束。
    load = [model.addVar(lb=float(boxes[i]), ub=float(limits[i])) for i in nodes]
    capacity = [model.addVar(lb=float(boxes[i]), ub=float(limits[i])) for i in nodes]
    position = [model.addVar(lb=1, ub=len(slots)) for i in nodes]
    incoming = [[] for i in nodes]
    outgoing = [[] for i in nodes]
    for i in locations:
        for j in locations:
            if monotonic() >= deadline:
                raise TimeoutError("出库COPT建模达到时间上限")
            if i == j:
                continue
            # 两点箱数之和已超出任一SKU容量时，不可能同托，直接禁用连接弧。
            if i != depot and j != depot and boxes[i] + boxes[j] > min(limits[i], limits[j]):
                continue
            # arc=1表示选中i到j的运输段；备货区可连接多条独立闭合路线。
            arc = arcs[i, j] = model.addVar(vtype=copt.BINARY)
            if i != depot:
                outgoing[i].append(arc)
            if j != depot:
                incoming[j].append(arc)
                if i != depot:
                    # 选弧时累计载量至少增加j的箱数、容量不能增加；未选时用大M放松。
                    model.addConstr(load[j] >= load[i] + float(boxes[j]) - maximum * (1 - arc))
                    model.addConstr(capacity[j] <= capacity[i] + maximum * (1 - arc))
                    # 访问序号严格递增，排除脱离备货区的子回路，包括零距离子回路。
                    model.addConstr(position[j] >= position[i] + 1 - len(slots) * (1 - arc))
    for i in nodes:
        # 不得超载；每条拣货明细恰有一条入弧和出弧，必须且只能访问一次。
        model.addConstr(load[i] <= capacity[i])
        model.addConstr(cp.quicksum(incoming[i]) == 1)
        model.addConstr(cp.quicksum(outgoing[i]) == 1)
    if stats is None:
        stats = {}
    stats.update(pick_nodes=len(slots), physical_slots=len(set(slots)), binary_arcs=len(arcs),
                 capacity_cuts=0, minimum_capacity_cuts=0)
    if capacity_cuts:
        add_capacity_cuts(cp, model, arcs, slots, boxes, limits, deadline, stats, minimum_capacity=minimum_capacity)
    # 目标：最小化全部选中运输段的总距离，包含每托从备货区出发及返回的路段。
    model.setObjective(cp.quicksum(distance(locations[i], locations[j]) * arc
                                  for (i, j), arc in arcs.items()), copt.MINIMIZE)
    return arcs

def build_ortools_model(model, slots, boxes, limits, distance, deadline, *, prune=True):
    """用备货区作为公共起终点，每条闭合路径对应一托。"""
    locations = ["STAGING", *slots]
    # 箱数和容量已由调用方同比例整数化；变量上界保留每个SKU的容量限制。
    loads = [None] + [model.new_int_var(q, cap, "") for q, cap in zip(boxes, limits)]
    capacities = [None] + [model.new_int_var(q, cap, "") for q, cap in zip(boxes, limits)]
    arcs, costs = {}, []
    for i, start in enumerate(locations):
        for j, end in enumerate(locations):
            if monotonic() >= deadline:
                raise TimeoutError
            if i == j:
                continue
            # 剪去两点合计箱数超过最小SKU容量的弧，不排除任何可行同托路线。
            if prune and i and j and boxes[i - 1] + boxes[j - 1] > min(limits[i - 1], limits[j - 1]):
                continue
            arc = arcs[i, j] = model.new_bool_var("")
            costs.append(distance(start, end) * arc)
            if j and i:
                # 仅在选弧时生效：载量精确累加，容量沿路线不增。
                model.add(loads[j] == loads[i] + boxes[j - 1]).only_enforce_if(arc)
                model.add(capacities[j] <= capacities[i]).only_enforce_if(arc)
            elif j:
                # 每次从备货区出发重新计载量，首站载量等于该站拣货箱数。
                model.add(loads[j] == boxes[j - 1]).only_enforce_if(arc)
    for load, cap in zip(loads[1:], capacities[1:]):
        # 每个访问点的累计箱数均不得超过所在托的容量。
        model.add(load <= cap)
    # 节点0为备货区：其他节点各访问一次，所有回路必须经过0，允许多托往返。
    model.add_multiple_circuit([(i, j, arc) for (i, j), arc in arcs.items()])
    # 托数下界：每托装载不超过托内最小容量节点k的有效容量（c_k与容量≥c_k节点箱数之和取小），
    # 各托的k互不相同且必有一托含全局最小容量节点；取最大的有效容量累加，不排除任何可行解。
    effective = [min(cap, sum(q for q, other in zip(boxes, limits) if other >= cap)) for cap in limits]
    smallest = limits.index(min(limits))
    covered, trips = effective[smallest], 1
    for value in sorted(effective[:smallest] + effective[smallest + 1:], reverse=True):
        if covered >= sum(boxes):
            break
        covered, trips = covered + value, trips + 1
    model.add(sum(arc for (i, j), arc in arcs.items() if i == 0) >= trips)
    # 与COPT一致：最小化含出发、拣货间移动及回库卸货的完整运输距离。
    model.minimize(sum(costs))
    return arcs


def enumerate_routes(slots, boxes, limits, distance, deadline, max_nodes=ROUTE_NODE_LIMIT, max_columns=ROUTE_COLUMN_LIMIT):
    """对全部容量可行节点子集计算精确最短闭合路线，保留原节点及方向距离。"""
    n = len(slots)
    if n > max_nodes:
        raise RouteEnumerationLimit(f"{n}节点超过完整路线枚举上限{max_nodes}")
    if any(q <= 0 or q > c for q, c in zip(boxes, limits)):
        raise ValueError("路线节点必须为正且不超过自身托盘容量")
    costs, previous, columns = {}, {}, []
    amounts, capacities = {0: Fraction(0)}, {}
    edge = {(i, j): distance('STAGING' if i == -1 else slots[i], 'STAGING' if j == -1 else slots[j])
            for i in range(-1, n) for j in range(-1, n) if i != j}
    for mask in range(1, 1 << n):
        if monotonic() >= deadline:
            raise RouteEnumerationLimit("完整路线枚举达到请求时限")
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
            raise RouteEnumerationLimit(f"完整路线候选数超过{max_columns}，本次不求解部分候选集")
    return columns


def build_partition(cp, copt, model, columns, n):
    """每个节点恰好被一条选中路线覆盖；候选集完整时与弧模型同解空间。"""
    variables = [model.addVar(vtype=copt.BINARY) for _ in columns]
    for i in range(n):
        model.addConstr(cp.quicksum(v for c, v in zip(columns, variables) if c['mask'] & (1 << i)) == 1)
    model.setObjective(cp.quicksum(c['cost'] * v for c, v in zip(columns, variables)), copt.MINIMIZE)
    return variables
