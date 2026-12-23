"""立体库入库 MIP：拆托后整组指派，不拆分尾托、不移动已有库存。"""
from copy import deepcopy
from decimal import Decimal
from time import monotonic
from core.business_settings import slot_allowed
from modules.slotting.inbound_packing import add_constraints, estimate, result_estimates


def batch_key(row):
    """批次号优先；批次号为空时按入库日期（库存入库日期/订单操作时间的日期部分）区分批次。"""
    return row.get("batch_no") or str(row.get("timestamp", ""))[:10]


def mixes_batches(rows, row):
    """出库须先进先出：同SKU不同批次不放同一托盘，已有同SKU库存的批次须与新货一致。"""
    return any(r["sku_id"] == row["sku_id"] and batch_key(r) != batch_key(row) for r in rows)


def check_deadline(deadline):
    if monotonic() >= deadline:
        raise TimeoutError("入库建模达到时间上限，未生成可行方案")


def prepare_groups(inventory, orders, capacities, layout, grades, deadline=float("inf")):
    occupied = {}
    for row in inventory:
        if not row.get("staging") and not row.get("blocked") and row["base_quantity"] > 0:
            occupied.setdefault(row["slot_id"], []).append(row)
    groups = []
    for row in orders:
        cap = capacities[row["owner_code"], row["sku_id"]]
        remaining = row["base_quantity"]
        # 按SKU托盘容量预先拆成整托和尾托；模型只分配整组，不再拆分组内数量。
        while remaining:
            check_deadline(deadline)
            quantity = min(remaining, cap * row["conversion_ratio"])
            detail = {**row, "base_quantity": quantity, "boxes": quantity / row["conversion_ratio"]}
            grade = grades.get((row["warehouse_code"], row["owner_code"], row["sku_id"]), "低")
            groups.append(dict(row=detail, cap=cap, tail=detail["boxes"] < cap, grade=grade))
            remaining -= quantity
    empty = set(getattr(layout, "inbound_allowed", layout.slots)) - occupied.keys()
    primary_empty = empty & getattr(layout, "primary_slots", empty)
    # 本项目总空位不足，或第1层空位不足以放尾托时，才启用后续混托约束。
    allow_mix = len(groups) > len(primary_empty) or sum(g["tail"] for g in groups) > sum(layout.slots[s]["level"] == 1 for s in primary_empty)
    return groups, occupied, empty, allow_mix


def build_model(cp, COPT, model, groups, occupied, empty, allow_mix, capacities, layout, deadline=float("inf"), *, slot_usage=None):
    return build_assignment_model(
        lambda name: model.addVar(vtype=COPT.BINARY, name=name), model.addConstr,
        cp.quicksum, groups, occupied, empty, allow_mix, capacities, layout, deadline, slot_usage=slot_usage,
    )


def aggregate_groups(groups, empty, layout, enabled, deadline):
    """只聚合同货主同SKU且数量、容量、等级、候选完全相同的整托。"""
    classes, modeled, candidates = {}, [], {}
    for index, group in enumerate(groups):
        check_deadline(deadline)
        row = group["row"]
        key = None
        if enabled and not group["tail"]:
            identity = (row["warehouse_code"], row["owner_code"], row["sku_id"])
            if identity not in candidates:
                candidates[identity] = tuple(s for s, info in layout.slots.items()
                    if s in empty and info["level"] > 1 and slot_allowed(layout, row, s))
            key = (identity, row["base_quantity"], row["boxes"], row["conversion_ratio"], row["base_unit"],
                   group["cap"], group["grade"], candidates[identity])
        if key is not None and key in classes:
            modeled[classes[key]]["members"].append(index)
        else:
            if key is not None:
                classes[key] = len(modeled)
            modeled.append({**group, "members": [index]})
    return modeled


def expand_selection(selected, modeled):
    """将类的货位分配稳定展开回原始拆托；不改订单、批次、时间及数量。"""
    next_member, expanded = {}, []
    for index, slot in sorted(selected):
        position = next_member.get(index, 0)
        expanded.append((modeled[index]["members"][position], slot))
        next_member[index] = position + 1
    return expanded


def model_statistics(groups, modeled, x, enabled):
    before = sum(len(modeled[i]["members"]) for i, slot in x)
    return dict(aggregate_full=enabled, original_groups=len(groups), model_groups=len(modeled),
                aggregated_classes=sum(len(g["members"]) > 1 for g in modeled),
                assignment_variables=len(x), baseline_assignment_variables=before,
                removed_assignment_variables=before - len(x))


def build_assignment_model(binary, add, sum_terms, groups, occupied, empty, allow_mix,
                           capacities, layout, deadline, *, slot_usage=None):
    # x[i, slot]=1表示将组i放入该货位；未创建变量的组合即为禁止分配。
    x, by_slot = {}, {}
    for i, group in enumerate(groups):
        check_deadline(deadline)
        row = group["row"]
        candidates = []
        for slot, info in layout.slots.items():
            # 硬约束：货位须满足类型、入库范围、项目归属和SKU/货主专属区域规则。
            if not slot_allowed(layout, row, slot):
                continue
            rows = occupied.get(slot, [])
            if slot not in empty:
                # 已占用货位可接收尾托；允许同托整理，但不换货位。
                if not ((allow_mix or getattr(layout, "prefer_existing_tail", False)) and group["tail"] and info["level"] == 1 and rows
                        and all(r.get("project_name") == row.get("project_name") for r in rows)
                        and rows[0]["owner_code"] == row["owner_code"]
                        and not mixes_batches(rows, row)):
                    continue
                old_caps = [capacities.get((r["owner_code"], r["sku_id"])) for r in rows]
                # 已满托、超容或容量未知的现存货位禁止追加，不通过移库腾位。
                if any(c is None for c in old_caps) or sum(r["boxes"] for r in rows) >= min(old_caps):
                    continue
                if len({r["sku_id"] for r in rows + [row]}) > 1 and estimate(rows + [row]) is None:
                    continue
            # 整托禁止放第1层；尾托的第1层要求是偏好，仍可分配到其他层。
            if not group["tail"] and info["level"] == 1:
                continue
            x[i, slot] = binary(f"x_{i}_{slot}")
            candidates.append(x[i, slot])
            by_slot.setdefault(slot, []).append(i)
        # 单组至多分配一次；聚合类至多分配其成员数。允许不分配，由上架量目标尽量补足。
        add(sum_terms(candidates) <= len(group.get("members", [i])))
    distance_terms = []
    for slot, indices in by_slot.items():
        check_deadline(deadline)
        variables = [x[i, slot] for i in indices]
        slot_distance = layout.leg("STAGING", slot)["distance"]
        can_share = (allow_mix or slot in occupied and getattr(layout, "prefer_existing_tail", False)) and layout.slots[slot]["level"] == 1
        if not can_share:
            assigned = sum_terms(variables)
            if slot_usage is not None:
                slot_usage[slot] = assigned
            # 非共享货位至多接收一组，距离按一次备货区到货位的搬运计费。
            add(assigned <= 1)
            distance_terms.append(slot_distance * assigned)
            continue
        used = binary(f"used_{slot}")
        if slot_usage is not None:
            slot_usage[slot] = used
        # used与“至少有一组入位”等价，共享同一货位的多组只计一次搬运距离。
        add(used <= sum_terms(variables))
        for v in variables:
            add(v <= used)
        distance_terms.append(slot_distance * used)
        # 新组托保留不同SKU尾托合并规则；已有托盘只可接收同SKU同批次的多条新货。
        for pos, i in enumerate(indices):
            check_deadline(deadline)
            a = groups[i]["row"]
            for j in indices[pos + 1:]:
                b = groups[j]["row"]
                if (a.get("project_name") != b.get("project_name")
                        or a["owner_code"] != b["owner_code"]
                        or (a["sku_id"] == b["sku_id"] and (slot not in occupied or batch_key(a) != batch_key(b)))):
                    add(x[i, slot] + x[j, slot] <= 1)
        rows = occupied.get(slot, [])
        stock_boxes = sum((r["boxes"] for r in rows), Decimal(0))
        total = sum_terms(float(groups[i]["row"]["boxes"]) * x[i, slot] for i in indices)
        max_cap = max(groups[i]["cap"] for i in indices)
        if rows:
            # 所有已有SKU均参与限容，不能只读取第一种SKU。
            add(total <= float(min(capacities[r["owner_code"], r["sku_id"]] for r in rows) - stock_boxes))
        for i in indices:
            # 选中组i时，总箱数还须满足其SKU容量；未选中时用大M放松该式。
            # 因此混托总量受所有已选SKU中的最小容量限制。
            add(total <= float(groups[i]["cap"] - stock_boxes) + float(max_cap + stock_boxes) * (1 - x[i, slot]))
        add_constraints(binary, add, sum_terms, groups, rows, indices, slot, x, used)
    return x, sum_terms(distance_terms)



def is_subbox(group):
    """5.4：拆零后不足一箱的尾板，第1层优先给它们。"""
    return group["tail"] and group["row"]["boxes"] < 1


def preferred_levels(group):
    # 软偏好：偏离这些层位仍可入库，但会增加偏好目标中的惩罚次数。
    if group["tail"]:
        return {1}
    return {"高": {2}, "中": {2, 3, 4}, "无": {2, 3, 4, 5}}.get(group["grade"], {5})


def build_result(inventory, layout, groups, occupied, allow_mix, selected, stages, warnings, started, backend):
    assignments, legs = [], []
    for slot in sorted({s for i, s in selected}):
        indices = [i for i, s in selected if s == slot]
        mixed = len({groups[i]["row"]["sku_id"] for i in indices} | {r["sku_id"] for r in occupied.get(slot, [])}) > 1
        legs.append(layout.leg("STAGING", slot))
        for i in indices:
            group = groups[i]
            row = {**group["row"], **layout.slots[slot], "tail": group["tail"], "grade": group["grade"], "mixed": mixed,
                   **{k: group["row"][k] for k in ("project_name", "project_code") if k in group["row"]},
                   "appended": slot in occupied, "quantity": group["row"]["boxes"], "unit": "箱"}
            assignments.append(row)
    chosen = {i for i, s in selected}
    unassigned = [{**g["row"], "reason": "库位不足，需要移库"} for i, g in enumerate(groups) if i not in chosen]
    for slot, rows in occupied.items():
        if len({r["sku_id"] for r in rows}) > 1 and layout.slots[slot]["level"] != 1:
            warnings.append(f"现存混托货位{slot}不在第1层，保留占用且不追加货物；需另行移库处理")
    expected = 3 + bool(getattr(layout, "borrowed_slots", set())) + any(is_subbox(g) for g in groups) + bool(getattr(layout, "prefer_existing_tail", False))
    optimal = len(stages) == expected and all(stage.get("proven_optimal", False) for stage in stages)
    packing, packing_warnings = result_estimates(inventory, assignments)
    warnings.extend(packing_warnings)
    return dict(status="partial" if unassigned else "feasible",
                optimality="optimal" if optimal else "not_proven", assignments=assignments,
                remaining_inventory=deepcopy(inventory) + deepcopy(assignments), unassigned=unassigned,
                warnings=warnings, legs=legs, total_distance=sum(leg["distance"] for leg in legs),
                message="库位不足，需要移库" if unassigned else f"入库{backend}规划完成", solver_stages=stages,
                solve_time_s=monotonic() - started, allow_mix=allow_mix, packing_estimates=packing)
