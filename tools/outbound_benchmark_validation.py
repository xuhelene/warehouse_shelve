"""独立检查选货、数量、库存、路线、项目/货主/订单隔离；不依赖 pytest。"""
from collections import defaultdict
from fractions import Fraction as F
from math import isclose


def check(condition, message):
    if not condition:
        raise ValueError(message)


def close(a, b):
    return abs(F(a) - F(b)) <= F("1e-24")


def validate(stock, orders, caps, layout, flag, result):
    check(result["status"] in {"feasible", "partial"}, "没有完整可行结果")
    check(result["storeBatchFlag"] == flag, "拣货模式不一致")
    physical = defaultdict(list)
    for i, row in enumerate(stock):
        if row["base_quantity"] > 0 and not row.get("blocked") and (not row.get("staging") or row.get("slot_id") in layout.slots):
            physical[row["slot_id"]].append(i)
    available = [F(r.get("available_base", 0)) for r in stock]
    expected, missing = defaultdict(F), defaultdict(F)
    for order in orders:
        key = order["order_no"], order["owner_code"], order["sku_id"]
        need = F(order["base_quantity"])
        def priority(i):
            row = stock[i]
            indices = physical[row["slot_id"]]
            temporary = layout.slots[row["slot_id"]].get("location_type") == "temporary"
            tail = not temporary and (len({stock[j]["sku_id"] for j in indices}) > 1 or
                   sum(F(stock[j]["base_quantity"]) / F(stock[j]["conversion_ratio"]) for j in indices) < F(caps[key[1:]]))
            return (temporary, not tail, row["timestamp"], layout.leg("STAGING", row["slot_id"])["distance"], row["slot_id"], i)
        candidates = [i for indices in physical.values() for i in indices
                      if (stock[i]["owner_code"], stock[i]["sku_id"]) == key[1:]]
        for i in sorted(candidates, key=priority):
            take = min(need, available[i])
            if take:
                expected[key + (i,)] += take
                available[i] -= take
                need -= take
        if need:
            missing[key] += need
    actual, shortages, by_source = defaultdict(F), defaultdict(F), defaultdict(F)
    for row in result["picks"]:
        source = stock[row["inventory_index"]]
        check(row["base_quantity"] > 0, "拣货数量无效")
        check(all(row.get(k) == source.get(k) for k in
                  ("warehouse_code", "project_name", "owner_code", "sku_id", "slot_id", "timestamp", "batch_no", "base_unit", "conversion_ratio")), "拣货身份或来源被修改")
        check(close(row["boxes"], F(row["base_quantity"]) / F(row["conversion_ratio"])), "箱数换算不一致")
        actual[row["order_no"], row["owner_code"], row["sku_id"], row["inventory_index"]] += F(row["base_quantity"])
        by_source[row["inventory_index"]] += F(row["base_quantity"])
    for row in result["shortages"]:
        check(row["shortage_quantity"] > 0 and close(row["requested_quantity"], F(row["fulfilled_quantity"]) + F(row["shortage_quantity"])), "缺货数量不守恒")
        shortages[row["order_no"], row["owner_code"], row["sku_code"]] += F(row["shortage_quantity"])
    check(dict(actual) == dict(expected), "选货不符合尾板优先/FIFO/可用库存规则")
    check(dict(shortages) == dict(missing), "订单满足量或缺货归属不一致")
    check(result["status"] == ("partial" if missing else "feasible"), "缺货状态不一致")
    check(len(stock) == len(result["remaining_inventory"]), "库存行数被修改")
    for i, (before, after) in enumerate(zip(stock, result["remaining_inventory"])):
        check(close(F(before["base_quantity"]) - by_source[i], after["base_quantity"]), "在库数量不守恒")
        check(close(F(before.get("available_base", 0)) - by_source[i], after.get("available_base", 0)), "可用数量不守恒")
        check(after["base_quantity"] >= 0 and 0 <= after.get("available_base", 0) <= after["base_quantity"], "库存为负或可用量超限")
        check(all(after.get(k) == before.get(k) for k in
                  ("warehouse_code", "project_name", "owner_code", "sku_id", "slot_id", "timestamp", "batch_no")), "库存身份被修改")
    flattened = []
    for number, trip in enumerate(result["trips"], 1):
        legs = trip["legs"]
        check(bool(legs) and legs[0]["start"] == legs[-1]["end"] == "STAGING" and legs[-1]["action"] == "unload", "趟次未闭合返回备货区")
        details = [p for p in result["picks"] if p["trip"] == number]
        check(len(details) == sum(l["action"] == "pick" for l in legs), "路线与拣货明细不一致")
        check(len({p.get("project_name") for p in details}) == 1 and {p["owner_code"] for p in details} == {trip["owner_code"]}, "跨项目或跨货主混托")
        check(flag == 1 or len({p["order_no"] for p in details}) == 1, "按单模式跨订单合托")
        current, load, capacity = "STAGING", F(0), None
        it = iter(details)
        for leg in legs:
            check(leg["start"] == current and leg["owner_code"] == trip["owner_code"], "路线不连续或货主不一致")
            geometry = layout.leg(current, leg["end"])
            check(isclose(leg["distance"], geometry["distance"], abs_tol=1e-7) and leg["path"] == geometry["path"], "路线几何不一致")
            check(close(leg["load_before"], load), "拣货前载量不一致")
            if leg["action"] == "pick":
                p = next(it)
                check((p["slot_id"], p["sku_id"], p["order_no"]) == (leg["end"], leg["sku_id"], leg["order_no"]), "路径与取货位置不一致")
                cap = F(caps[p["owner_code"], p["sku_id"]])
                capacity = min(capacity, cap) if capacity is not None else cap
                load += F(p["base_quantity"]) / F(p["conversion_ratio"])
                check(load <= capacity and close(leg["load_after"], load) and F(leg["capacity"]) == capacity, "趟次超载或载量不一致")
            else:
                check(leg["action"] == "unload" and leg["load_after"] == 0 and close(trip["loaded_boxes"], load), "卸货载量不一致")
            current = leg["end"]
        check(isclose(trip["distance"], sum(l["distance"] for l in legs), abs_tol=1e-7), "趟次距离不一致")
        flattened.extend(legs)
    check(flattened == result["legs"] and sum(len([p for p in result["picks"] if p["trip"] == i]) for i in range(1, len(result["trips"]) + 1)) == len(result["picks"]), "路线/趟次编号不一致")
    check(isclose(result["total_distance"], sum(l["distance"] for l in flattened), abs_tol=1e-7), "总距离不一致")
