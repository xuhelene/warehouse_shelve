"""入出库共用的文件解析与标准化，不依赖 HTTP 或平台响应格式。"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
from io import BytesIO
import re
import pandas as pd
from core.paths import default_input_path
from core.owner_catalog import find_owner, normalized_name

SAMPLE_PATHS = {"inventory": "data/slotting/existing_inventory.csv", "orders": "data/slotting/orders.csv"}


def load_input(kind: str, content: bytes | None = None, filename: str = "", *, operation: str = "入库") -> dict:
    if operation not in {"入库", "出库"}:
        raise ValueError("未知操作类型")
    if kind not in SAMPLE_PATHS:
        raise ValueError("未知数据类型")
    sample = content is None
    if sample:
        path = default_input_path(SAMPLE_PATHS[kind])
        content, filename = path.read_bytes(), path.name
    if filename.lower().endswith(".xlsx"):
        frame = pd.read_excel(BytesIO(content), dtype=str).fillna("")
    elif filename.lower().endswith(".csv"):
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                frame = pd.read_csv(BytesIO(content), dtype=str, encoding=encoding).fillna("")
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("CSV 编码须为 UTF-8 或 GB18030")
    else:
        raise ValueError("仅支持 CSV、XLSX 文件")
    frame.columns = frame.columns.str.strip()
    fields = ({"货位编码", "货品编码", "货品名称", "入库日期", "库存总量(订单单位)", "订单单位", "转换比", "主单位数量", "主单位"}
              if kind == "inventory" else
              {"操作类型", "操作时间", "货品编码", "货品名称", "订单单位数量", "订单单位"})
    missing = fields - set(frame.columns)
    if missing:
        raise ValueError("缺少字段：" + "、".join(sorted(missing)))
    if frame.empty:
        raise ValueError("文件中没有数据")
    if kind == "orders":
        dates = pd.to_datetime(frame["操作时间"], errors="coerce")
        selected = frame["操作类型"].str.strip().eq(operation)
        sample_date = "2026-09-09" if operation == "出库" else "2026-09-22"
        if sample:
            selected &= dates.dt.strftime("%Y-%m-%d").eq(sample_date)
        frame = frame.loc[selected]
        if frame.empty:
            raise ValueError(f"没有符合条件的{operation}订单" + (f"（{sample_date}）" if sample else ""))
    rows, warnings = [], []
    for index, row in frame.iterrows():
        time_field = "入库日期" if kind == "inventory" else "操作时间"
        timestamp = pd.to_datetime(row[time_field], errors="coerce")
        if pd.isna(timestamp):
            raise ValueError(f"第 {index + 2} 行：{time_field}无效")
        quantity_field = "库存总量(订单单位)" if kind == "inventory" else "订单单位数量"
        ratio_field = "转换比"
        for field in ((quantity_field, ratio_field, "主单位数量") if kind == "inventory" else (quantity_field,)):
            value = pd.to_numeric(row[field], errors="coerce")
            if pd.isna(value) or not float("-inf") < float(value) < float("inf") or value < 0 or (field == ratio_field and value == 0):
                raise ValueError(f"第 {index + 2} 行：{field}数值无效")
        if not str(row["货品编码"]).strip():
            raise ValueError(f"第 {index + 2} 行：货品编码不能为空")
        item = dict(sku_id=row["货品编码"], name=row["货品名称"], timestamp=timestamp.isoformat(),
                    quantity=row[quantity_field], unit=str(row["订单单位"]).strip())
        if not item["unit"]:
            raise ValueError(f"第 {index + 2} 行：订单单位不能为空")
        if kind == "inventory":
            item.update(conversion_ratio=row[ratio_field], base_quantity=row["主单位数量"], base_unit=row["主单位"])
        else:
            item["quantity_basis"] = "order"
        item.update(owner_code=str(row.get("货主编码", "")).strip(),
                    project_code=str(row.get("项目编码", "")).strip(),
                    project_name=str(row.get("项目名称", "")).strip(),
                    owner_name=str(row.get("货主名称", "")).strip(),
                    warehouse_code=str(row.get("仓库编码", "")).strip(),
                    order_no=str(row.get("关联单号", "")).strip(),
                    batch_no=str(row.get("批次号", "")).strip())
        if not item["project_name"]:
            raise ValueError(f"第 {index + 2} 行：项目名称不能为空")
        if kind == "inventory":
            item["available_base_quantity"] = str(row.get("可用数量", "")).strip()
            item["available_quantity"] = str(row.get("可用量(订单单位)", "")).strip()
        if kind == "inventory":
            location = str(row["货位编码"]).strip()
            match = re.fullmatch(r"01406-03-C-(14|15|16)-(\d{2})-(\d{3})", location)
            slot_id = None
            if match:
                rack, level, column = map(int, match.groups())
            else:
                # 现有离线样例和历史快照仍使用旧编号。
                match = re.fullmatch(r"054-03-C-(14|15|16)-(\d{1,2})-(\d{1,2})-丙", location)
                if match:
                    rack, column, level = map(int, match.groups())
            if match:
                if 1 <= column <= 45 and 1 <= level <= 5 and not (20 <= column <= 22 and level <= 2):
                    slot_id = f"C{rack}-{column}-{level}"
            if location == "WH0302djhw":
                slot_id = location
            if location not in {"E001", "WH0302djhw"} and slot_id is None:
                warnings.append(f"第 {index + 2} 行：货位 {location} 无法映射到当前布局")
            item.update(location_code=location, slot_id=slot_id, staging=location == "E001")
        else:
            item["operation"] = row["操作类型"]
        rows.append(item)
    return {"kind": kind, "filename": filename, "source": "sample" if sample else "upload", "rows": rows,
            "count": len(rows), "warnings": warnings, "staging_count": sum(row.get("staging", False) for row in rows)}


def number(value, label, *, positive=False):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or (positive and result == 0):
            raise InvalidOperation
        return result
    except (InvalidOperation, ValueError):
        raise ValueError(f"{label}数值无效") from None


def load_specs(content=None, filename=""):
    if content is None:
        path = default_input_path("data/sku.xlsx")
        content, filename = path.read_bytes(), path.name
    if filename.lower().endswith(".xlsx"):
        book = pd.ExcelFile(BytesIO(content))
        frame = pd.read_excel(book, sheet_name="客户货品" if "客户货品" in book.sheet_names else 0, dtype=str).fillna("")
    elif filename.lower().endswith(".csv"):
        try:
            frame = pd.read_csv(BytesIO(content), dtype=str, encoding="utf-8-sig").fillna("")
        except UnicodeDecodeError:
            frame = pd.read_csv(BytesIO(content), dtype=str, encoding="gb18030").fillna("")
    else:
        raise ValueError("SKU规格仅支持 CSV、XLSX")
    frame.columns = frame.columns.str.strip()
    required = {"编码", "货品名称", "托含量"}
    if required - set(frame.columns):
        raise ValueError("SKU规格缺少字段：" + "、".join(sorted(required - set(frame.columns))))
    return dict(filename=filename, rows=frame.to_dict("records"), count=len(frame))


def _owner_name(value):
    return "".join(str(value).split()).replace("（", "(").replace("）", ")")


def matching_specs(row, specs):
    matches = [s for s in specs if str(s.get("编码", "")).strip() == row["sku_id"]]
    if row.get("project_name") and any(s.get("所属项目") for s in matches):
        matches = [s for s in matches if _owner_name(s.get("所属项目", "")) == _owner_name(row["project_name"])]
    if all(row.get(k) for k in ("warehouse_code", "project_name", "owner_code")):
        owner = find_owner(row)
        if any(s.get("货主id") or s.get("货主编码") for s in matches):
            return [s for s in matches if str(s.get("货主id") or s.get("货主编码", "")).strip() == row["owner_code"]]
        names = {normalized_name(n) for n in [owner["name"], *owner["aliases"]]}
        return [s for s in matches if not s.get("所属客户") or normalized_name(s["所属客户"]) in names]
    if row.get("owner_name"):
        exact = [s for s in matches if _owner_name(s.get("所属客户", "")) == _owner_name(row["owner_name"])]
        # 历史订单可能使用货主简称；未匹配时由后续唯一性校验决定能否采用。
        if exact:
            matches = exact
    return matches


def normalize_order(row, specs):
    conversions = set()
    for spec in matching_specs(row, specs):
        base = str(spec.get("主单位", "")).strip()
        units = {base: Decimal(1)} if base else {}
        for before, ratio, after in (("转换前单位1", "转换比", "转换后单位1"),
                                     ("转换前单位2", "转换比.1", "转换后单位2")):
            if base and str(spec.get(before, "")).strip() == base and str(spec.get(after, "")).strip():
                unit = str(spec[after]).strip()
                factor = number(spec.get(ratio), f"{row['sku_id']} {unit}转换比", positive=True)
                if unit in units and units[unit] != factor:
                    raise ValueError(f"{row['sku_id']} SKU单位换算冲突")
                units[unit] = factor
        # 本项目件、箱均表示箱装单位；明确的SKU换算关系优先。
        box = units.get("箱", units.get("件"))
        order_unit = str(row.get("unit", "")).strip()
        factor = units.get(order_unit, box if order_unit in {"件", "箱"} else None)
        if base and box is not None and factor is not None:
            conversions.add((base, box, factor))
    if len(conversions) != 1:
        raise ValueError(f"{row['sku_id']}订单单位{row.get('unit', '')}缺少唯一有效的SKU箱装换算关系")
    base, box, factor = conversions.pop()
    row.update(base_unit=base, conversion_ratio=box,
               base_quantity=number(row.get("quantity"), "订单单位数量") * factor)


def prepare(inventory, orders, specs, layout, operation, *, warnings=None):
    if not orders:
        raise ValueError("请先加载订单")
    inventory, orders = deepcopy(inventory), deepcopy(orders)
    for row in orders:
        normalize_order(row, specs)
    for row in inventory:
        code = row.get("location_code") or row.get("slot_id")
        if code in {"E001", "WH0302djhw"}:
            row.update(location_type="temporary" if code == "E001" else "blocked",
                       staging=code == "E001", blocked=code == "WH0302djhw")
            if operation == "picking_path" and code == "E001":
                row["slot_id"] = "E001"
    if operation == "picking_path":
        layout.slots["E001"] = dict(slot_id="E001", location_code="E001", location_type="temporary",
                                    rack="E001", column=0, level=1, node="STAGING")
    missing, capacities = {}, {}
    for row in inventory + orders:
        for key in ("warehouse_code", "owner_code", "sku_id", "timestamp", "base_unit"):
            if not str(row.get(key, "")).strip():
                raise ValueError(f"{row.get('sku_id', '')} 缺少 {key}")
        try:
            stamp = pd.Timestamp(row["timestamp"])
            if pd.isna(stamp) or stamp.tzinfo is not None:
                raise ValueError
            row["timestamp"] = stamp.isoformat()
        except (ValueError, TypeError):
            raise ValueError("库存或订单时间无效；请使用本地时间") from None
        row["base_quantity"] = number(row.get("base_quantity"), "主单位数量")
        row["conversion_ratio"] = number(row.get("conversion_ratio"), "转换比", positive=True)
        row["boxes"] = row["base_quantity"] / row["conversion_ratio"]
    warehouses = {r["warehouse_code"] for r in inventory + orders}
    if len(warehouses) != 1:
        raise ValueError("本次请求必须来自同一仓库")
    # 临时区出库须校验规格及可用量，但不按单托货架校验容量和货主。
    relevant = [r for r in inventory if r["base_quantity"] > 0 and not r.get("blocked")
                and (not r.get("staging") or operation == "picking_path")] + orders
    required_skus = {(r["owner_code"], r["sku_id"]) for r in orders}
    for row in inventory:
        if row["base_quantity"] > 0 and not row.get("staging") and not row.get("blocked") and row.get("slot_id") not in layout.slots:
            raise ValueError(f"库存货位无法映射：{row.get('location_code', row.get('slot_id'))}")
    for row in relevant:
        key = (row["owner_code"], row["sku_id"])
        if operation == "picking_path" and key not in required_skus:
            continue
        matches = (matching_specs(row, specs) if all(row.get(k) for k in ("warehouse_code", "project_name", "owner_code"))
                   else [s for s in specs if str(s.get("编码", "")).strip() == row["sku_id"]])
        values = set()
        for spec in matches:
            try:
                values.add(number(spec.get("托含量", ""), "托含量", positive=True))
            except ValueError:
                pass
        if len(values) != 1:
            if key in required_skus:
                missing[key] = [row["sku_id"], row.get("name", "")]
        else:
            capacities[key] = next(iter(values))
    if missing:
        prefix = "请先维护该sku主数据信息:" if operation == "slotting" else "无法计算出库容量，缺少有效SKU托含量:"
        raise ValueError(prefix + json.dumps(list(missing.values()), ensure_ascii=False))
    grouped = {}
    for row in inventory:
        if row.get("blocked") or (row.get("staging") and operation != "picking_path") or row["base_quantity"] == 0:
            continue
        row.update(layout.slots[row["slot_id"]])
        if not row.get("staging"):
            grouped.setdefault(row["slot_id"], []).append(row)
        available = row.get("available_base_quantity", "")
        if str(available).strip():
            row["available_base"] = number(available, "可用数量")
        elif str(row.get("available_quantity", "")).strip():
            # 原始箱数可能经舍入；全量可用时保留准确主单位数量。
            row["available_base"] = (row["base_quantity"] if number(row["available_quantity"], "可用量") == number(row["quantity"], "库存总量")
                                     else number(row["available_quantity"], "可用量") * row["conversion_ratio"])
        elif operation == "picking_path":
            raise ValueError(f"{row['sku_id']} 缺少可用库存数量")
        else:
            row["available_base"] = row["base_quantity"]
        if row["available_base"] > row["base_quantity"]:
            raise ValueError("可用数量超过在库数量")
    for slot, rows in grouped.items():
        if len({r["owner_code"] for r in rows}) != 1:
            raise ValueError(f"货位{slot}包含不同货主")
        limits = [capacities.get((r["owner_code"], r["sku_id"])) for r in rows]
        if all(limit is not None for limit in limits) and sum(Fraction(r["base_quantity"]) / Fraction(r["conversion_ratio"]) for r in rows) > min(limits):
            if warnings is not None:
                warnings.append(f"货位{slot}已有库存超过单托容量，保留实际数量，按满托占用且不追加货物")
    for row in orders:
        if not row.get("order_no"):
            raise ValueError("订单缺少关联单号")
    for key in capacities:
        rows = [r for r in relevant if (r["owner_code"], r["sku_id"]) == key]
        if len({(r["base_unit"], r["conversion_ratio"]) for r in rows}) != 1:
            raise ValueError(f"{key[1]}同货主SKU的主单位或转换比不一致")
    return inventory, orders, capacities


