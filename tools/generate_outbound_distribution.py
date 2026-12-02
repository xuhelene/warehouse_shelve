"""保留历史订单形状，并使用有效SKU规格构造明确标注的多SKU、多托合成测试。"""
from collections import Counter, defaultdict
from decimal import Decimal as D
from fractions import Fraction as F
import hashlib
import json
from pathlib import Path
from random import Random

import pandas as pd

from apps.warehouse_data import load_specs, number
from core.warehouse_layout import WarehouseLayout


ROOT = Path(__file__).resolve().parents[1]


def generate():
    path = ROOT / "data/slotting/orders.csv"
    frame = pd.read_csv(path, dtype=str).fillna("")
    source = frame.loc[frame["操作类型"].eq("出库")]
    if set(source["订单单位"]) != {"件"}:
        raise ValueError("历史箱数统计要求订单单位为件；其他单位须先确认")
    specs = load_specs()["rows"]
    pool, missing = defaultdict(list), []
    for (owner, sku), rows in source.groupby(["货主编码", "货品编码"], sort=False):
        # 规格按货主id匹配订单货主编码，与 apps.warehouse_data.matching_specs 一致。
        matches = [s for s in specs if str(s.get("编码", "")).strip() == sku
                   and str(s.get("货主id", "")).strip() == owner]
        capacities, ratios = set(), set()
        for spec in matches:
            try:
                capacities.add(number(spec.get("托含量"), "托含量", positive=True))
            except ValueError:
                pass
            for suffix in ("", ".1"):
                unit_key = "转换后单位1" if not suffix else "转换后单位2"
                if spec.get(unit_key) == "件":
                    ratios.add(number(spec["转换比" + suffix], "箱内转换比", positive=True))
        if not ratios:
            # 只使用同货主同SKU、实际操作单位为件的已观测换算，不从舍入箱数反推。
            ratios = {number(r, "箱内转换比", positive=True)
                      for r in rows.loc[rows["实际操作单位"].eq("件"), "转换率"]}
        if len(capacities) != 1 or len(ratios) != 1:
            missing.append(dict(owner_code=owner, sku_id=sku, capacity_missing=len(capacities) != 1,
                                case_conversion_missing=len(ratios) != 1))
            continue
        pool[owner].append(dict(sku_id=sku, name=rows.iloc[0]["货品名称"], owner_code=owner, owner_name=matches[0]["货主名称"],
                                warehouse_code=rows.iloc[0]["仓库编码"], base_unit=rows.iloc[0]["主单位"],
                                cap=next(iter(capacities)), ratio=next(iter(ratios))))
    for entries in pool.values():
        entries.sort(key=lambda r: (r["cap"], r["sku_id"]))
    ground, upper = [], []
    for slot, detail in WarehouseLayout().slots.items():
        (ground if detail["level"] == 1 else upper).append(slot)
    cases, historical = [], []

    def make_case(identifier, sku_rows, box_quantities, flag, stock_style, suite, metadata):
        random = Random(identifier)
        slots = {1: ground[:], 2: upper[:]}
        for candidates in slots.values():
            random.shuffle(candidates)
        inventory, orders, test_specs = [], [], []
        for sku, boxes in zip(sku_rows, box_quantities):
            base = boxes * sku["ratio"]
            common = dict(sku_id=sku["sku_id"], name=sku["name"], owner_code=sku["owner_code"],
                          owner_name=sku["owner_name"], warehouse_code=sku["warehouse_code"], base_unit=sku["base_unit"],
                          conversion_ratio=str(sku["ratio"]), unit="箱", staging=False)
            # 合成波次含3个关联单号，按主单位分配，避免用舍入后的箱数反算。
            parts = [base] if flag == 0 else [D(int(base // 3)), D(int(base // 3)), base - 2 * D(int(base // 3))]
            for index, quantity in enumerate(parts):
                if quantity:
                    orders.append(dict(common, order_no=f"{identifier}-SO{index + 1}", timestamp="2026-10-10T12:00:00",
                                       base_quantity=str(quantity), quantity=str(quantity / sku["ratio"])))
            remaining = base
            packet = sku["cap"] if stock_style == "pallets" else max(D(1), sku["cap"] // 3)
            index = 0
            while remaining:
                quantity = min(remaining, packet * sku["ratio"])
                full = quantity == sku["cap"] * sku["ratio"]
                slot = slots[2 if full else 1].pop()
                inventory.append(dict(common, slot_id=slot, order_no="STOCK", batch_no=f"B{index}",
                                      timestamp=f"2026-09-{1 + index % 28:02}T08:00:00", base_quantity=str(quantity),
                                      available_base_quantity=str(quantity), quantity=str(quantity / sku["ratio"])))
                remaining -= quantity
                index += 1
            test_specs.append(dict(编码=sku["sku_id"], 货主编码=sku["owner_code"], 所属客户=sku["owner_name"],
                                   货品名称=sku["name"], 托含量=str(sku["cap"]), 主单位=sku["base_unit"],
                                   转换前单位1=sku["base_unit"], 转换比=str(sku["ratio"]), 转换后单位1="箱"))
        cases.append(dict(id=identifier, suite=suite, data_kind="synthetic", inventory=inventory, orders=orders,
                          specs=test_specs, storeBatchFlag=flag, layer_weight=1, expected={"shortage": "0"},
                          metadata=dict(metadata, stock_style=stock_style, total_boxes=str(sum(box_quantities)),
                                        sku_count=len(sku_rows), pallet_equivalent=str(sum(F(q) / F(s["cap"]) for q, s in zip(box_quantities, sku_rows))))))

    for index, ((warehouse, owner, order), rows) in enumerate(source.groupby(["仓库编码", "货主编码", "关联单号"], sort=False)):
        quantities = defaultdict(D)
        for _, r in rows.iterrows():
            quantities[r["货品编码"]] += D(r["订单单位数量"])
        count = len(quantities)
        source_record = dict(order_no=order, owner_code=owner, warehouse_code=warehouse, sku_count=count,
                             reported_boxes=str(sum(quantities.values())), source_sku_boxes={k: str(v) for k, v in quantities.items()})
        historical.append(source_record)
        test_owner = owner if len(pool.get(owner, [])) >= count else max(pool, key=lambda key: len(pool[key]))
        candidates = pool[test_owner]
        # 只有标识匹配且规格有效时才沿用；否则明确记录合成SKU映射。
        used, mapped = set(), []
        for source_sku in quantities:
            match = next((s for s in candidates if s["sku_id"] == source_sku and s["sku_id"] not in used), None)
            if match is None:
                match = next(s for s in candidates if s["sku_id"] not in used)
            mapped.append(match)
            used.add(match["sku_id"])
        make_case(f"history_shape_{index + 1:03}", mapped, list(quantities.values()), 0, "pallets", "history_shape",
                  dict(source=source_record, test_owner_code=test_owner,
                       sku_mapping=dict(zip(quantities, [s["sku_id"] for s in mapped])),
                       quantity_basis="原订单单位数量（件/箱），保留源字段精度；不是原主单位数量回放"))
    # 两个实际货主各有至少4个有效SKU；取分散托含量，覆盖不同SKU降低合拣容量。
    for owner in ("WHCP01", "WHCP03"):
        candidates = pool[owner]
        for count in (2, 3, 4):
            if len(candidates) < count:
                raise ValueError(f"{owner}缺少{count}个不同的有效SKU，不能生成增强场景")
            chosen = [candidates[round(i * (len(candidates) - 1) / (count - 1))] for i in range(count)]
            for planned in (30, 60, 105):
                # 托含量较大时按需逐箱提高，取刚好超过一托等价需求的最小箱数。
                total = planned
                while True:
                    quantities = [D(total // count)] * count
                    quantities[-1] += total - sum(quantities)
                    if sum(F(q) / F(s["cap"]) for q, s in zip(quantities, chosen)) > 1:
                        break
                    total += 1
                for flag in (0, 1):
                    for style in ("pallets", "tails"):
                        identifier = f"multi_{owner}_{count}sku_{total}boxes_mode{flag}_{style}"
                        make_case(identifier, chosen, quantities, flag, style, "multi_sku_multi_pallet",
                                  dict(design="历史SKU数2/3/4、箱量P95=30及最大105，并加入60箱中间档；刻意增强多托，非历史频率",
                                       planned_boxes=planned, min_trips=2))
    totals = [float(x["reported_boxes"]) for x in historical]
    profile = dict(source_file="data/slotting/orders.csv", source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                   sku_spec_file="data/sku.xlsx", sku_spec_sha256=hashlib.sha256((ROOT / "data/sku.xlsx").read_bytes()).hexdigest(),
                   source_rows=len(source), order_count=len(historical), sku_count_histogram=dict(Counter(x["sku_count"] for x in historical)),
                   reported_box_quantiles=pd.Series(totals).quantile([0, .25, .5, .75, .9, .95, 1]).to_dict(),
                   box_quantity_basis="订单单位数量；全部订单单位为件。实际操作单位混合，不能把主单位数量/当前行转换率一律当作箱数。",
                   unmatched_specifications=missing, effective_test_skus={k: [{key: str(value) for key, value in s.items()} for s in v] for k, v in pool.items()},
                   synthetic_case_counts=dict(Counter(c["suite"] for c in cases)), orders=historical)
    return profile, cases


if __name__ == "__main__":
    profile, cases = generate()
    folder = ROOT / "data/testing"
    for name, content in (("outbound_order_profile.json", profile), ("outbound_distribution_cases.json", cases)):
        (folder / name).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: profile[k] for k in ("order_count", "sku_count_histogram", "reported_box_quantiles", "synthetic_case_counts")}, ensure_ascii=False))
