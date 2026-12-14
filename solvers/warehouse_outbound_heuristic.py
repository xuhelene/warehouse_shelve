"""先固定尾板/FIFO选货数量，再用后悔值插入和VNS优化完整运输路线。"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, localcontext
from fractions import Fraction
from functools import lru_cache
from time import monotonic

from solvers.warehouse_outbound_vns import search


def _decimal(value):
    return Decimal(value.numerator) / Decimal(value.denominator)


def _separate_full_pallets(rows, capacities):
    """同一货位同SKU凑足整托时保留原始明细，整托独立直送。"""
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["slot_id"], row["sku_id"]].append(dict(row))
    full, loose = [], []
    for group in grouped.values():
        first = group[0]
        capacity = capacities[first["owner_code"], first["sku_id"]] * first["conversion_ratio"]
        total = sum(row["base_quantity"] for row in group)
        index = 0
        while total >= capacity:
            remaining, pallet = capacity, []
            while remaining:
                row = group[index]
                take = min(remaining, row["base_quantity"])
                if take:
                    pallet.append({**row, "base_quantity": take, "boxes": take / row["conversion_ratio"]})
                    row["base_quantity"] -= take
                    remaining -= take
                if not row["base_quantity"]:
                    index += 1
            full.append(pallet)
            total -= capacity
        loose.extend({**row, "boxes": row["base_quantity"] / row["conversion_ratio"]}
                     for row in group[index:] if row["base_quantity"])
    return full, loose


def _split_boxes(room, remaining, ratio, order_unit):
    """因托盘容量拆分取货：主单位不可拆；按件/箱下单时只拆整箱，待拣的零散主单位能装下时一并带走。"""
    if order_unit in {"件", "箱"}:
        whole, loose = divmod(remaining, ratio)
        boxes = min(int(room), whole)
        return boxes + loose / ratio if loose and boxes + loose / ratio <= room else Fraction(boxes)
    return Fraction(int(room * ratio)) / ratio


def _merge_trip_rows(rows):
    """重排后同一趟内同订单、同货位、同货品、同批次的分段合并为一次拣货。"""
    merged = {}
    for row in rows:
        key = tuple(row.get(k) for k in ("order_no", "slot_id", "sku_id", "timestamp", "batch_no"))
        if key in merged:
            merged[key] = {**merged[key], "base_quantity": merged[key]["base_quantity"] + row["base_quantity"]}
        else:
            merged[key] = row
    return list(merged.values())


def _route(rows, capacities, layout, task, distance, deadline=None, emit=False):
    """按任务序列推演取货、分托和卸货；搜索与输出共用同一容量规则。"""
    legs, picks, trips = [], [], []
    current, load, limit = "STAGING", Fraction(0), None
    owner = rows[0]["owner_code"] if rows else None
    loaded_skus, total, trip_start = set(), 0., 0

    def unload():
        nonlocal current, load, limit, total, trip_start
        if load:
            # 返回备货区卸货的路段也计入目标，卸货后才重置载量和本托容量。
            total += distance(current, "STAGING")
            if emit:
                leg = layout.leg(current, "STAGING")
                leg.update(task=task, action="unload", owner_code=owner, load_before=_decimal(load), load_after=Decimal(0))
                legs.append(leg)
                trips.append(dict(task=task, owner_code=owner, loaded_boxes=_decimal(load),
                                  legs=deepcopy(legs[trip_start:]), distance=sum(l["distance"] for l in legs[trip_start:])))
        current, load, limit = "STAGING", Fraction(0), None
        loaded_skus.clear()
        trip_start = len(legs)

    for row in rows:
        remaining = row["base_quantity"]
        cap = Fraction(capacities[(owner, row["sku_id"])])
        ratio = Fraction(row["conversion_ratio"])
        while remaining:
            if deadline is not None and monotonic() >= deadline:
                raise TimeoutError("出库路径规划达到时间上限，未发布不完整方案")
            # 同托容量取已装SKU与当前SKU容量的最小值；本次最多取该SKU一托数量。
            new_limit = min(limit, cap) if limit is not None else cap
            take_boxes = min(Fraction(remaining) / ratio, cap)
            # 同SKU允许按整箱/主单位规则拆取以填满余量；无法取货时先回库卸货。
            if row["sku_id"] in loaded_skus and take_boxes > new_limit - load:
                take_boxes = _split_boxes(new_limit - load, Fraction(remaining), ratio, row.get("order_unit"))
                if not take_boxes:
                    unload()
                    continue
            # 不同SKU不能靠任意拆分塞满托盘；整段装不下时开启下一趟。
            if load and load + take_boxes > new_limit:
                unload()
                continue
            limit = new_limit
            full = load + take_boxes == limit
            take_base = take_boxes * ratio
            quantity = remaining if take_base == remaining else _decimal(take_base)
            if Fraction(quantity) > take_base:
                quantity = quantity.next_minus()
            actual_boxes = Fraction(quantity) / ratio
            total += distance(current, row["slot_id"])
            if emit:
                boxes = quantity / row["conversion_ratio"]
                detail = {**row, **layout.slots[row["slot_id"]], "task": task, "trip": len(trips) + 1,
                          **{k: row[k] for k in ("project_name", "project_code") if k in row},
                          "boxes": boxes, "base_quantity": quantity, "quantity": boxes, "unit": "箱"}
                picks.append(detail)
                leg = layout.leg(current, row["slot_id"])
                leg.update(task=task, action="pick", owner_code=owner, order_no=row["order_no"],
                           sku_id=row["sku_id"], boxes=boxes, load_before=_decimal(load),
                           load_after=_decimal(load + actual_boxes), capacity=_decimal(limit))
                legs.append(leg)
            load += actual_boxes
            loaded_skus.add(row["sku_id"])
            current = row["slot_id"]
            # quantity可能含28位循环小数近似；减法不能再次舍入并丢掉剩余主单位。
            with localcontext() as context:
                context.prec = max(context.prec, remaining.adjusted() - min(remaining.as_tuple().exponent, quantity.as_tuple().exponent) + 2)
                remaining -= quantity
            if full:
                unload()
    unload()
    return dict(distance=total, legs=legs, picks=picks, trips=trips)


def solve(inventory, orders, capacities, layout, flag, deadline, *, search_method=None, route_strategy="VNS",
          route_optimizer=None):
    search_method = search if search_method is None else search_method
    stock = deepcopy(inventory)
    slots = defaultdict(list)
    for index, row in enumerate(stock):
        row["inventory_index"] = index
        # 备货区库存仅在其临时货位已加入布局时可拣；封锁货位不可拣。
        if (not row.get("staging") or row.get("slot_id") in layout.slots) and not row.get("blocked") and row["base_quantity"] > 0:
            slots[row["slot_id"]].append(row)
    temporary = {slot for slot in slots if layout.slots[slot].get("location_type") == "temporary"}
    warnings = [f"现存混托货位{slot}不在第1层，按现存库存执行拣货；需另行移库处理"
                for slot, rows in slots.items()
                if slot not in temporary and len({r["sku_id"] for r in rows}) > 1 and layout.slots[slot]["level"] != 1]
    # 混托不判满；其中各SKU均参与尾板优先选择。
    required_skus = {(r["owner_code"], r["sku_id"]) for r in orders}
    tail = {slot: slot not in temporary and (len({r["sku_id"] for r in rows}) > 1 or
            sum(Fraction(r["base_quantity"]) / Fraction(r["conversion_ratio"]) for r in rows) < capacities[(rows[0]["owner_code"], rows[0]["sku_id"])])
            for slot, rows in slots.items()
            if any((r["owner_code"], r["sku_id"]) in required_skus for r in rows)}
    order_owners = defaultdict(set)
    for row in orders:
        order_owners[row["order_no"]].add(row["owner_code"])
    if flag == 0 and any(len(owners) > 1 for owners in order_owners.values()):
        raise ValueError("按单模式的同一订单必须属于同一货主")
    selected, shortages = [], []
    for order in orders:
        need = order["base_quantity"]
        # 只能从订单对应货主和SKU选货；选货在路线优化前固定，不能为缩短距离换批次。
        sources = [r for rows in slots.values() for r in rows if r["owner_code"] == order["owner_code"] and r["sku_id"] == order["sku_id"]]
        if any(r["base_unit"] != order["base_unit"] or r["conversion_ratio"] != order["conversion_ratio"] for r in sources):
            raise ValueError(f"{order['sku_id']}库存与订单的单位换算不一致")
        # 顺序：正常货位优先于临时货位、尾板优先、FIFO时间优先，再按距离和货位编码打破平局。
        sources.sort(key=lambda r: (r["slot_id"] in temporary, not tail[r["slot_id"]], r["timestamp"], layout.leg("STAGING", r["slot_id"])["distance"], r["slot_id"]))
        for row in sources:
            if monotonic() >= deadline:
                raise TimeoutError("出库库存选择达到时间上限")
            # 取货量不超过订单剩余需求和可用库存，逐次扣减避免重复占用。
            take = min(need, row["available_base"])
            if take <= 0:
                continue
            selected.append({**row, "order_no": order["order_no"], "order_unit": order.get("unit"), "base_quantity": take,
                             "boxes": take / row["conversion_ratio"], "tail": tail[row["slot_id"]]})
            row["available_base"] -= take
            row["base_quantity"] -= take
            need -= take
            if not need:
                break
        if need:
            shortages.append(dict(order_no=order["order_no"], owner_code=order["owner_code"], sku_code=order["sku_id"],
                                  sku_name=order.get("name", ""), requested_quantity=order["base_quantity"],
                                  fulfilled_quantity=order["base_quantity"] - need, shortage_quantity=need, unit=order["base_unit"]))
    tasks = defaultdict(list)
    for row in selected:
        # 按单模式隔离订单；按波次模式可合单，两种模式始终禁止跨货主同托。
        tasks[("WAVE" if flag else row["order_no"], row["owner_code"])].append(row)

    @lru_cache(maxsize=None)
    def distance(start, end):
        return layout.leg(start, end)["distance"]

    # 先构造全部任务的完整可行解，之后才在剩余时限内优化。
    plans = []
    initial_distance = 0.
    for (task, owner), rows in tasks.items():
        # 整托独立直送，不参与散货分托和路径重排；COPT、OR-Tools也共享此规则。
        full, loose = _separate_full_pallets(rows, capacities)
        for pallet in full:
            baseline = _route(pallet, capacities, layout, task, distance, deadline, emit=True)
            plans.append((task, pallet, None, baseline))
            initial_distance += baseline["distance"]
        rows = loose
        if not rows:
            continue
        initial = sorted(range(len(rows)), key=lambda i: (rows[i]["slot_id"], rows[i]["sku_id"], rows[i]["order_no"], i))
        baseline = _route([rows[i] for i in initial], capacities, layout, task, distance, deadline,
                          emit=route_optimizer is not None)
        plans.append((task, rows, initial, baseline))
        initial_distance += baseline["distance"]
    legs, picks, trips = [], [], []
    stats = dict(evaluations=0, improvements=0, perturbations=0, time_limit_reached=False)
    search_details = []
    def append_route(route):
        for detail in route["picks"]:
            detail["trip"] += len(trips)
        legs.extend(route["legs"])
        picks.extend(route["picks"])
        trips.extend(route["trips"])

    for task, rows, initial, baseline in plans:
        if initial is None:
            append_route(baseline)
            continue
        if route_optimizer is not None:
            for route in route_optimizer(task, distance, baseline):
                append_route(route)
            continue
        value = baseline["distance"]

        def evaluate(sequence):
            # 启发式目标为容量规则解码后的完整往返距离，包含超容触发的所有卸货往返。
            return _route([rows[i] for i in sequence], capacities, layout, task, distance, deadline)["distance"]

        def tie_key(sequence):
            return tuple((distance("STAGING", rows[i]["slot_id"]), rows[i]["slot_id"],
                          rows[i]["sku_id"], rows[i]["order_no"], i) for i in sequence)

        if len({(r["slot_id"], r["sku_id"]) for r in rows}) == 1:
            # 同货位同SKU只有一条物理路线，时间/批次明细的排列不会改善距离。
            sequence, info = initial, dict(evaluations=0, improvements=0, perturbations=0, time_limit_reached=False)
        else:
            sequence, value, info = search_method(evaluate, initial, value, deadline, tie_key)
        for key in stats:
            if key == "time_limit_reached":
                stats[key] = stats[key] or info[key]
            else:
                stats[key] += info[key]
        search_details.append(info)
        # 搜索耗尽时返回已有完整解；输出重建不再启动新的搜索。
        route = _route([rows[i] for i in sequence], capacities, layout, task, distance, emit=True)
        append_route(route)
    stats["initial_distance"] = initial_distance
    if route_strategy == "ALNS":
        stats["groups"] = search_details
        stats["iterations"] = sum(info.get("iterations", 0) for info in search_details)
    if stats["time_limit_reached"]:
        warnings.append(f"{route_strategy}达到搜索时间上限，返回已有完整可行方案，未证明全局最优")
    for row in stock:
        row["boxes"] = row["base_quantity"] / row["conversion_ratio"]
        row["quantity"] = row["boxes"]
        row["unit"] = "箱"
        if "available_base" in row:
            row["available_base_quantity"] = row["available_base"]
            row["available_quantity"] = row["available_base"] / row["conversion_ratio"]
    cleared = [slot for slot, rows in slots.items() if all(r["base_quantity"] == 0 for r in rows)]
    return dict(status="partial" if shortages else "feasible", storeBatchFlag=flag, strategy="FIFO",
                warnings=warnings, route_strategy=route_strategy, search=stats,
                picks=picks, trips=trips, legs=legs, shortages=shortages, remaining_inventory=stock,
                cleared_slots=cleared, total_distance=sum(l["distance"] for l in legs),
                message="存在缺货，已输出可满足部分" if shortages else
                f"出库{route_strategy}规划完成" if route_optimizer is not None else "出库启发式规划完成")
