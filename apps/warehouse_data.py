"""入出库共用的文件解析与标准化，不依赖 HTTP 或平台响应格式。"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from datetime import datetime
import json
from io import BytesIO
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError
import re
import threading
import pandas as pd
from core.location_catalog import location_code, special_locations
from core.paths import default_input_path, runtime_path
from core.settings_scope import belongs_to_default, current_scope, warehouse_relative
from core.warehouse_layout import WarehouseLayout, slot_codes
from core.owner_catalog import find_owner, normalized_name

SAMPLE_PATHS = {"inventory": "data/slotting/existing_inventory.csv", "orders": "data/slotting/orders.csv"}


def _strip_text_fields(row):
    for key, value in row.items():
        if isinstance(value, str):
            row[key] = value.strip()


def _read_csv(content, *, keep_default_na=False):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return pd.read_csv(BytesIO(content), dtype=str, encoding=encoding,
                               keep_default_na=keep_default_na).fillna("")
        except UnicodeDecodeError:
            continue
        except pd.errors.EmptyDataError as error:
            raise ValueError("CSV 文件中没有数据，请上传包含表头和数据的文件") from error
        except pd.errors.ParserError as error:
            raise ValueError("CSV 文件无法解析，请检查分隔符、引号及每行列数") from error
    raise ValueError("CSV 编码须为 UTF-8 或 GB18030")


def _read_excel(content, *, specs=False):
    try:
        with pd.ExcelFile(BytesIO(content)) as book:
            sheet = "客户货品" if specs and "客户货品" in book.sheet_names else 0
            return pd.read_excel(book, sheet_name=sheet, dtype=str, keep_default_na=False).fillna("")
    except (BadZipFile, KeyError, ParseError, SyntaxError, ValueError, EOFError) as error:
        raise ValueError("Excel 文件无法解析，请检查文件是否损坏或重新另存为 XLSX") from error


def load_input(kind: str, content: bytes | None = None, filename: str = "", *, operation: str = "入库") -> dict:
    if operation not in {"入库", "出库"}:
        raise ValueError("未知操作类型")
    if kind not in SAMPLE_PATHS:
        raise ValueError("未知数据类型")
    sample = content is None
    if sample:
        path = default_input_path(SAMPLE_PATHS[kind])
        content, filename = path.read_bytes(), path.name
    if not content:
        raise ValueError("上传文件为空，请选择包含数据的 CSV 或 XLSX 文件")
    if filename.lower().endswith(".xlsx"):
        frame = _read_excel(content)
    elif filename.lower().endswith(".csv"):
        frame = _read_csv(content)
    else:
        raise ValueError("仅支持 CSV、XLSX 文件")
    frame.columns = [str(column).strip() for column in frame.columns]
    fields = ({"货位编码", "货品编码", "货品名称", "入库日期", "库存总量(订单单位)", "订单单位", "转换比", "主单位数量", "主单位"}
              if kind == "inventory" else
              {"操作类型", "操作时间", "货品编码", "货品名称", "订单单位数量", "订单单位"})
    missing = fields - set(frame.columns)
    if missing:
        raise ValueError("缺少字段：" + "、".join(sorted(missing)))
    if frame.empty:
        raise ValueError("文件中没有数据")
    if kind == "inventory":
        codes = slot_codes()
        layout_codes = {location_code(slot, codes): slot for slot in WarehouseLayout().slots}
        specials = special_locations()
    if kind == "orders":
        dates = pd.to_datetime(frame["操作时间"].str.strip(), errors="coerce")
        selected = frame["操作类型"].str.strip().eq(operation)
        sample_date = "2026-09-09" if operation == "出库" else "2026-09-22"
        if sample:
            selected &= dates.dt.strftime("%Y-%m-%d").eq(sample_date)
        frame = frame.loc[selected]
        if frame.empty:
            raise ValueError(f"没有符合条件的{operation}订单" + (f"（{sample_date}）" if sample else ""))
    scope = current_scope()
    if sample and scope and set(frame["仓库编码"].str.strip()) != {scope["warehouse_code"]}:
        raise ValueError(f"仓库{scope['warehouse_code']}没有样例数据，请上传文件")
    rows, warnings = [], []
    for index, row in frame.iterrows():
        _strip_text_fields(row)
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
            if kind == "orders" and value == 0:
                raise ValueError(f"第 {index + 2} 行：订单单位数量必须大于 0")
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
            item.update({key: str(value).strip() for key, value in (
                ("base_quantity", row.get("主单位数量", "")), ("base_unit", row.get("主单位", "")),
                ("conversion_ratio", row.get("转换率", row.get("转换比", "")))) if str(value).strip()})
            for field, label in (("base_quantity", "主单位数量"), ("conversion_ratio", "转换率")):
                if item.get(field):
                    number(item[field], f"第 {index + 2} 行：{label}", positive=field == "conversion_ratio")
        item.update(owner_code=str(row.get("货主编码", "")).strip(),
                    project_code=str(row.get("项目编码", "")).strip(),
                    project_name=str(row.get("项目名称", "")).strip(),
                    owner_name=str(row.get("货主名称", "")).strip(),
                    warehouse_code=str(row.get("仓库编码", "")).strip(),
                    order_no=str(row.get("关联单号", "")).strip(),
                    batch_no=str(row.get("批次号", "")).strip())
        if not item["owner_code"]:
            raise ValueError(f"第 {index + 2} 行：货主编码不能为空")
        if not item["project_name"]:
            raise ValueError(f"第 {index + 2} 行：项目名称不能为空")
        if kind == "inventory":
            item["warehouse_name"] = str(row.get("仓库名称", "")).strip()
            item["available_base_quantity"] = str(row.get("可用数量", "")).strip()
            item["available_quantity"] = str(row.get("可用量(订单单位)", "")).strip()
            for field, column in (("frozen_base_quantity", "冻结数量"), ("locked_base_quantity", "锁定数量"),
                                  ("unqualified_base_quantity", "不合格数量")):
                item[field] = str(row.get(column, "")).strip()
        if kind == "inventory":
            location = str(row["货位编码"]).strip()
            slot_id = layout_codes.get(location)
            # 现有离线样例和历史快照仍使用旧编号。
            match = re.fullmatch(r"054-03-C-(\d+)-(\d{1,2})-(\d{1,2})-丙", location)
            if slot_id is None and match:
                rack, column, level = map(int, match.groups())
                slot_id = layout_codes.get(location_code(f"C{rack}-{column}-{level}", codes))
            special = specials.get((item["warehouse_code"], location))
            if special and special["location_type"] == "blocked":
                slot_id = location
            if not special and slot_id is None:
                warnings.append(f"第 {index + 2} 行：货位 {location} 无法映射到当前布局")
            item.update(location_code=location, slot_id=slot_id,
                        staging=bool(special) and special["location_type"] == "temporary")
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


_specs_lock = threading.Lock()


def save_specs(content, filename):
    """整份替换当前仓库的SKU规格，之后该仓库的各项规划均使用。"""
    document = load_specs(content, filename)
    if not any(str(r["编码"]).strip() for r in document["rows"]):
        raise ValueError("SKU规格没有数据，未替换原有规格")
    document["saved_at"] = datetime.now().isoformat(timespec="seconds")
    with _specs_lock:
        path = runtime_path(warehouse_relative("sku_specs.json"))
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    return document


def load_specs(content=None, filename=""):
    """不传文件内容时，读取当前仓库已保存的规格。"""
    if content is None:
        saved = default_input_path(warehouse_relative("sku_specs.json"))
        if saved.exists():
            return json.loads(saved.read_text(encoding="utf-8"))
        if not belongs_to_default():  # 新仓库尚未上传规格
            return dict(filename="", rows=[], count=0)
        path = default_input_path("data/sku.xlsx")
        content, filename = path.read_bytes(), path.name
    if not content:
        raise ValueError("上传文件为空，请选择包含数据的 CSV 或 XLSX 文件")
    if filename.lower().endswith(".xlsx"):
        frame = _read_excel(content, specs=True)
    elif filename.lower().endswith(".csv"):
        frame = _read_csv(content, keep_default_na=True)
    else:
        raise ValueError("SKU规格仅支持 CSV、XLSX")
    frame.columns = [str(column).strip() for column in frame.columns]
    required = {"编码", "货品名称", "托含量"}
    if required - set(frame.columns):
        raise ValueError("SKU规格缺少字段：" + "、".join(sorted(required - set(frame.columns))))
    return dict(filename=filename, rows=frame.to_dict("records"), count=len(frame))


def _owner_name(value):
    return "".join(str(value).split()).replace("（", "(").replace("）", ")")


class MissingSpecError(ValueError):
    """规格中完全没有该SKU（与换算关系不唯一等错误区分，见7.4）。"""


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
    _strip_text_fields(row)
    label = f"{row['sku_id']}订单"
    supplied = {}
    for field, title in (("base_quantity", "主单位数量"), ("conversion_ratio", "转换率")):
        value = row.get(field)
        if value is not None and str(value).strip():
            supplied[field] = number(value, label + title, positive=field == "conversion_ratio")
    quantity = number(row.get("quantity"), label + "单位数量")
    if quantity == 0:
        raise ValueError(label + "单位数量必须大于 0")
    order_unit = str(row.get("unit") or "").strip()
    if not order_unit:
        raise ValueError(label + "单位不能为空，请确认订单单位")
    conversions, matches = set(), matching_specs(row, specs)
    for spec in matches:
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
        factor = units.get(order_unit, box if order_unit in {"件", "箱"} else None)
        if base and box is not None and factor is not None:
            conversions.add((base, box, factor))
    if len(conversions) != 1:
        error = MissingSpecError if row.get("sku_id") and not matches else ValueError
        raise error(f"{row['sku_id']}订单单位{row.get('unit', '')}缺少唯一有效的SKU箱装换算关系")
    base, box, factor = conversions.pop()
    if str(row.get("base_unit") or "").strip() not in {"", base}:
        raise ValueError(label + "主单位与SKU规格不一致")
    if "conversion_ratio" in supplied and supplied["conversion_ratio"] != factor:
        raise ValueError(label + "转换率与SKU规格不一致，请确认订单单位及转换率")
    base_quantity = supplied.get("base_quantity", quantity * factor)
    if "base_quantity" in supplied:
        try:
            consistent = ((base_quantity / factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                          == quantity.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        except InvalidOperation:
            raise ValueError(label + "数量过大，无法核对单位换算") from None
        if not consistent:
            raise ValueError(label + "主单位数量与订单单位数量不一致（按订单单位四舍五入至两位小数核对）")
    row.update(base_unit=base, conversion_ratio=box,
               base_quantity=base_quantity)


def prepare(inventory, orders, specs, layout, operation, *, warnings=None):
    if not orders:
        raise ValueError("请先加载订单")
    inventory, orders = deepcopy(inventory), deepcopy(orders)
    for row in inventory + orders:
        _strip_text_fields(row)
        if not str(row.get("owner_code") or "").strip():
            raise ValueError(f"{row.get('sku_id', '')} 缺少货主编码")
    prefix = "请先维护该sku主数据信息:" if operation == "slotting" else "无法计算出库容量，缺少有效SKU托含量:"
    absent = {}
    for row in orders:
        try:
            normalize_order(row, specs)
        except MissingSpecError:
            # 7.4：数量、单位等订单格式错误照常提示；规格中完全没有该SKU时改为主数据维护提示。
            absent[row["owner_code"], row["sku_id"]] = [row["sku_id"], row.get("name", "")]
    if absent:
        raise ValueError(prefix + json.dumps(list(absent.values()), ensure_ascii=False))
    specials = special_locations()
    for row in inventory:
        code = row.get("location_code") or row.get("slot_id")
        special = specials.get((row.get("warehouse_code"), code))
        if special:
            kind = special["location_type"]
            row.update(location_type=kind, staging=kind == "temporary", blocked=kind == "blocked")
            if operation == "picking_path" and kind == "temporary":
                row["slot_id"] = code
    if operation == "picking_path":
        # 临时货位位于备货区，出库时作为可拣货位（第8章）。
        for (warehouse, code), special in specials.items():
            if special["location_type"] == "temporary":
                layout.slots[code] = dict(slot_id=code, location_code=code, location_type="temporary",
                                          rack=code, column=0, level=1, node="STAGING")
    missing, capacities = {}, {}
    for row in inventory + orders:
        for key, title in (("warehouse_code", "仓库编码"), ("owner_code", "货主编码"),
                           ("sku_id", "货品编码"), ("timestamp", "库存或订单时间"), ("base_unit", "主单位")):
            if not str(row.get(key) or "").strip():
                raise ValueError(f"{row.get('sku_id', '')} 缺少{title}")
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
        if operation == "slotting":
            # 摆放规格只信任主数据；缺失、冲突或非正整数时禁止参与混托预估。
            for field, title in (("boxes_per_layer", "每层箱数"), ("max_stack_layers", "每托最大叠放层数")):
                layer_values = set()
                for spec in matches:
                    try:
                        value = number(spec.get(title, ""), title, positive=True)
                        layer_values.add(int(value) if value == value.to_integral_value() else None)
                    except ValueError:
                        layer_values.add(None)
                row[field] = next(iter(layer_values)) if len(layer_values) == 1 else None
    if operation == "slotting" and warnings is not None:
        unknown = sorted({r["sku_id"] for r in relevant
                          if not r.get("boxes_per_layer") or not r.get("max_stack_layers")})
        if unknown:
            warnings.append("以下SKU缺少有效每层箱数或每托最大叠放层数，不参与混托预估，可独立存放：" + "、".join(unknown))
    if missing:
        raise ValueError(prefix + json.dumps(list(missing.values()), ensure_ascii=False))
    grouped = {}
    for row in inventory:
        if row.get("blocked") or (row.get("staging") and operation != "picking_path") or row["base_quantity"] == 0:
            continue
        identity = {k: row[k] for k in ("project_name", "project_code") if k in row}
        row.update(layout.slots[row["slot_id"]])
        row.update(identity)
        if not row.get("staging"):
            grouped.setdefault(row["slot_id"], []).append(row)
        available = row.get("available_base_quantity", "")
        if str(available).strip():
            row["available_base"] = number(available, "可用数量")
        elif str(row.get("available_quantity", "")).strip():
            # 以可用量为准；原始箱数可能经舍入，提供库存总量且全量可用时保留准确主单位数量。
            total = str(row.get("quantity", "")).strip()
            row["available_base"] = (row["base_quantity"] if total and number(row["available_quantity"], "可用量") == number(total, "库存总量")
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


