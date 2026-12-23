"""先按层级偏好贪心分配；总空位或一层空位不足时考虑合法混托。"""
from copy import deepcopy
from time import monotonic
from core.business_settings import slot_allowed
from modules.slotting.inbound_model import mixes_batches
from modules.slotting.inbound_packing import estimate, result_estimates


def solve(inventory, orders, capacities, layout, grades, deadline):
    stock = deepcopy(inventory)
    occupied = {}
    for row in stock:
        if not row.get("staging") and not row.get("blocked") and row["base_quantity"] > 0:
            occupied.setdefault(row["slot_id"], []).append(row)
    empty = set(getattr(layout, "inbound_allowed", layout.slots)) - occupied.keys()
    groups = []
    for row in orders:
        remaining = row["base_quantity"]
        cap = capacities[(row["owner_code"], row["sku_id"])] * row["conversion_ratio"]
        while remaining:
            if monotonic() >= deadline:
                raise TimeoutError("入库规划达到时间上限，未发布不完整方案")
            quantity = min(remaining, cap)
            detail = {**row, "base_quantity": quantity, "boxes": quantity / row["conversion_ratio"]}
            grade = grades.get((row["warehouse_code"], row["owner_code"], row["sku_id"]), "低")
            groups.append(dict(details=[detail], boxes=detail["boxes"], cap=cap / row["conversion_ratio"],
                               tail=quantity < cap, grade=grade, target=None))
            remaining -= quantity
    # 贪心处理顺序：不足一箱尾板、其他尾板、整托；同类再按周转等级排序。
    groups.sort(key=lambda g: (0 if g["tail"] and g["boxes"] < 1 else 1 if g["tail"] else 2,
                               {"高": 0, "中": 1, "低": 2, "无": 2}[g["grade"]]))
    # 尾板先满足一层偏好；已有混托可在同托整理后追加。
    tail_required = sum(group["tail"] for group in groups)
    primary_empty = empty & getattr(layout, "primary_slots", empty)
    floor_empty = sum(layout.slots[s]["level"] == 1 for s in primary_empty)
    prefer_existing = getattr(layout, "prefer_existing_tail", False)
    if prefer_existing or len(groups) > len(primary_empty) or tail_required > floor_empty:
        retained = []
        required = len(groups)
        # 新混托组只能放第1层：每新建一组占用一个第1层空位，用完后不再新建混托组。
        floor_left = sum(layout.slots[s]["level"] == 1 for s in empty)
        for group in groups:
            if monotonic() >= deadline:
                raise TimeoutError("入库规划达到时间上限")
            row = group["details"][0]
            if group["tail"] and (prefer_existing or required > len(primary_empty) or tail_required > floor_empty):
                candidates = []
                for slot, rows in occupied.items():
                    # 追加硬约束：合法第1层货位、同货主同项目及保守摆放容量。
                    if not slot_allowed(layout, row, slot):
                        continue
                    if layout.slots[slot]["level"] != 1:
                        continue
                    if rows[0]["owner_code"] != row["owner_code"]:
                        continue
                    if any(r.get("project_name") != row.get("project_name") for r in rows):
                        continue
                    if mixes_batches(rows, row):
                        continue
                    if slot in getattr(layout, "borrowed_slots", set()) and any(
                            slot_allowed(layout, row, s) for s in primary_empty):
                        continue
                    total = sum(r["boxes"] for r in rows)
                    old_caps = [capacities.get((r["owner_code"], r["sku_id"])) for r in rows]
                    if any(c is None for c in old_caps):
                        continue
                    old_cap = min(old_caps)
                    combined = rows + group["details"]
                    if len({r["sku_id"] for r in combined}) > 1 and estimate(combined) is None:
                        continue
                    # 追加后总箱数不得超过原有SKU和新SKU中较小的托盘容量。
                    if total < old_cap and total + group["boxes"] <= min(old_cap, group["cap"]):
                        candidates.append(slot)
                if candidates:
                    # 追加位置先选非借用货位，再选搬运距离最短者；货位编码只用于平局排序。
                    target = min(candidates, key=lambda s: (s in getattr(layout, "borrowed_slots", set()), layout.leg("STAGING", s)["distance"], s))
                    group["target"] = target
                    occupied[target] = occupied[target] + deepcopy(group["details"])
                    retained.append(group)
                    required -= 1
                    tail_required -= 1
                    continue
                if required <= len(primary_empty) and tail_required <= floor_empty:
                    retained.append(group)
                    continue
                # 本次多个不同SKU尾板可以组托，不移动已有库存。
                merged = False
                for other in retained:
                    # 新尾板合并须存在共同合法的第1层空位，且同货主同项目、SKU互不重复。
                    if not any(layout.slots[s]["level"] == 1 and
                               all(slot_allowed(layout, r, s) for r in other["details"] + group["details"])
                               for s in empty):
                        continue
                    new_mix = len({r["sku_id"] for r in other["details"]}) == 1
                    if new_mix and floor_left == 0:
                        continue
                    if other["target"] or not other["tail"] or other["details"][0]["owner_code"] != row["owner_code"]:
                        continue
                    if other["details"][0].get("project_name") != row.get("project_name"):
                        continue
                    if any(r["sku_id"] == row["sku_id"] for r in other["details"]):
                        continue
                    limit = min(other["cap"], group["cap"])
                    # 混托容量取全部参与SKU的最小值，不能按各SKU容量相加。
                    if other["boxes"] + group["boxes"] <= limit and estimate(other["details"] + group["details"]) is not None:
                        other["details"].extend(group["details"])
                        other["boxes"] += group["boxes"]
                        other["cap"] = limit
                        floor_left -= new_mix
                        required -= 1
                        tail_required -= 1
                        merged = True
                        break
                if not merged:
                    retained.append(group)
                continue
            retained.append(group)
        # 混托组只能放第1层，先于单SKU尾板选位，避免第1层被可去其他层的尾板占满。
        groups = sorted(retained, key=lambda g: len({r["sku_id"] for r in g["details"]}) == 1)
    assignments, unassigned, warnings, legs = [], [], [], []
    for slot, rows in occupied.items():
        if len({r["sku_id"] for r in rows}) > 1 and layout.slots[slot]["level"] != 1:
            warnings.append(f"现存混托货位{slot}不在第1层，保留占用且不追加货物；需另行移库处理")
    for group in groups:
        if monotonic() >= deadline:
            raise TimeoutError("入库规划达到时间上限，未发布不完整方案")
        mixed = len({r["sku_id"] for r in group["details"]}) > 1
        # 合法候选是硬约束：混托只放第1层，整托只放第2层及以上，并满足区域规则。
        legal = [s for s in empty if all(slot_allowed(layout, r, s) for r in group["details"]) and
                 (not mixed or layout.slots[s]["level"] == 1) and
                 (group["tail"] or layout.slots[s]["level"] > 1)]
        preferred_levels = {1} if group["tail"] else {2} if group["grade"] == "高" else {2, 3, 4} if group["grade"] == "中" else {2, 3, 4, 5} if group["grade"] == "无" else {5}
        # 逐组贪心偏好：先用非借用货位，再满足推荐层位，最后取距离最短者；不保证全局最优。
        own_legal = [s for s in legal if s not in getattr(layout, "borrowed_slots", set())]
        legal = own_legal or legal
        preferred = [s for s in legal if layout.slots[s]["level"] in preferred_levels]
        candidates = preferred or legal
        slot = group["target"] or (min(candidates, key=lambda s: (layout.leg("STAGING", s)["distance"], s)) if candidates else None)
        if slot is None:
            unassigned.extend({**r, "reason": "库位不足，需要移库"} for r in group["details"])
            continue
        if slot in empty:
            empty.remove(slot)
        leg = layout.leg("STAGING", slot)
        if not any(previous["end"] == slot for previous in legs):
            legs.append(leg)
        for row in group["details"]:
            detail = {**row, **layout.slots[slot], "tail": group["tail"],
                      **{k: row[k] for k in ("project_name", "project_code") if k in row},
                      "grade": grades.get((row["warehouse_code"], row["owner_code"], row["sku_id"]), "低"),
                      "mixed": mixed or len({r["sku_id"] for r in occupied.get(slot, [])} | {row["sku_id"]}) > 1,
                      "appended": bool(group["target"])}
            detail["quantity"] = detail["boxes"]
            detail["unit"] = "箱"
            assignments.append(detail)
            stock.append(deepcopy(detail))
    packing, packing_warnings = result_estimates(inventory, assignments)
    warnings.extend(packing_warnings)
    return dict(status="partial" if unassigned else "feasible", optimality="not_proven", assignments=assignments,
                remaining_inventory=stock, unassigned=unassigned, warnings=warnings, legs=legs,
                total_distance=sum(leg["distance"] for leg in legs),
                message="库位不足，需要移库" if unassigned else "入库启发式规划完成", packing_estimates=packing)
