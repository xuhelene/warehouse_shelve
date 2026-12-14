"""同托整理的保守估算：左右半层各一种SKU，余量不跨SKU共享。"""
from collections import defaultdict
from decimal import Decimal, ROUND_CEILING


def layer_spec(row):
    values = [row.get("boxes_per_layer"), row.get("max_stack_layers")]
    if any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in values):
        return None
    return (values[0] // 2, values[1]) if values[0] >= 2 else None


def estimate(rows):
    """返回预计摆放模板；缺规格或半层位置不足时不接受混托。"""
    quantities = defaultdict(Decimal)
    for row in rows:
        if row["boxes"] > 0:
            quantities[row["sku_id"]] += row["boxes"]
    if len(quantities) > 6:
        return None
    specs = [layer_spec(r) for r in rows if r["boxes"] > 0]
    if not specs or any(s is None for s in specs):
        return None
    capacity, layers = min(s[0] for s in specs), min(s[1] for s in specs)
    counts = {sku: int((q / capacity).to_integral_value(rounding=ROUND_CEILING))
              for sku, q in quantities.items()}
    if sum(counts.values()) > 2 * layers:
        return None
    positions = []
    for sku in sorted(quantities):
        remaining = quantities[sku]
        for _ in range(counts[sku]):
            index = len(positions)
            boxes = min(remaining, Decimal(capacity))
            positions.append(dict(layer=index // 2 + 1, side="左" if index % 2 == 0 else "右",
                                  sku_id=sku, boxes=boxes))
            remaining -= boxes
    return dict(method="左右半层保守预估", half_layer_capacity=capacity, max_stack_layers=layers,
                used_half_layers=len(positions), positions=positions)


def add_constraints(binary, add, sum_terms, groups, rows, indices, slot, x, used):
    """按选中SKU决定最小半层容量及层数，不让未选中的小规格收紧容量。"""
    old, by_sku = defaultdict(Decimal), defaultdict(list)
    representatives = {}
    for row in rows:
        sku = row["owner_code"], row["sku_id"]
        old[sku] += row["boxes"]
        representatives[sku] = row
    for i in indices:
        row = groups[i]["row"]
        sku = row["owner_code"], row["sku_id"]
        by_sku[sku].append(i)
        representatives[sku] = groups[i]["row"]
    present = {}
    for number, sku in enumerate(representatives):
        if sku in old:
            present[sku] = 1
        else:
            y = binary(f"sku_{slot}_{number}")
            terms = [x[i, slot] for i in by_sku[sku]]
            add(y <= sum_terms(terms))
            for v in terms:
                add(v <= y)
            present[sku] = y
    distinct = sum_terms(present.values())
    count = len(present)
    add(distinct <= 6 + count * (1 - used))
    mixed = binary(f"mixed_{slot}")
    add(mixed <= used)
    add(2 * mixed <= distinct)
    add(distinct <= 1 + count * mixed + count * (1 - used))
    specs = {sku: layer_spec(row) for sku, row in representatives.items()}
    for sku, spec in specs.items():
        if spec is None:
            add(present[sku] + mixed <= 1)
    max_spaces = 2 * max((s[1] for s in specs.values() if s), default=1)
    spaces = {}
    for number, sku in enumerate(present):
        # 仅用二进制变量表达整数半层数，兼容两个求解器的公共建模接口。
        spaces[sku] = sum_terms(2 ** bit * binary(f"half_{slot}_{number}_{bit}")
                               for bit in range(max_spaces.bit_length()))
        add(spaces[sku] <= max_spaces * mixed)
        add(spaces[sku] <= max_spaces * present[sku])
        quantity = float(old[sku]) + sum_terms(float(groups[i]["row"]["boxes"]) * x[i, slot]
                                              for i in by_sku[sku])
        bound = float(old[sku] + sum((groups[i]["row"]["boxes"] for i in by_sku[sku]), Decimal(0)))
        for other, spec in specs.items():
            if spec:
                add(quantity <= spec[0] * spaces[sku] + bound * (2 - mixed - present[other]))
    total_spaces = sum_terms(spaces.values())
    for sku, spec in specs.items():
        if spec:
            add(total_spaces <= 2 * spec[1] + max_spaces * (2 - mixed - present[sku]))


def result_estimates(inventory, assignments):
    """保留库存批次明细，单独输出含已有货物的预计摆放及同托整理提示。"""
    plans, warnings = [], []
    for slot in sorted({r["slot_id"] for r in assignments if r["mixed"]}):
        old = [r for r in inventory if r.get("slot_id") == slot and r["base_quantity"] > 0]
        rows = old + [r for r in assignments if r["slot_id"] == slot]
        plan = estimate(rows)
        if plan is None:
            raise RuntimeError(f"货位{slot}混托保守摆放预估未通过，未发布方案")
        plans.append(dict(slot_id=slot, requires_rearrangement=bool(old), **plan))
        warnings.append(f"货位{slot}为左右半层摆放的保守预估，每层最多两种SKU且标识朝向通道；"
                        + ("需在原托盘内整理已有货物后追加，不换货位。" if old else "请按预计分层明细组托。"))
    return plans, warnings
