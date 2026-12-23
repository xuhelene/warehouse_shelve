"""本地货位主数据；项目名称用于关联，平台项目编码原样保留。"""
from io import BytesIO
from decimal import Decimal, InvalidOperation
import json
import re
import threading

import pandas as pd

from core.paths import default_input_path, runtime_path
from core.settings_scope import current_scope, packaged_path, warehouse_relative
from core.warehouse_layout import WarehouseLayout, slot_codes

_lock = threading.Lock()


def special_locations(catalog=None):
    """货位主数据中的临时货位（货位类型“临时货位”）：{(仓库编码, 货位编号): 行}。"""
    catalog = read_catalog() if catalog is None else catalog
    return {(r["warehouse_code"], r["location_code"]): r for r in catalog.get("special_locations", [])}


def _with_defaults(document):
    for row in document["rows"]:
        row.setdefault("location_type", "normal")
    document.setdefault("special_locations", [])
    return document


def location_code(slot_id, codes=None):
    """批量换算时传入 slot_codes()，避免逐货位重复读取布局。"""
    code = (slot_codes() if codes is None else codes).get(slot_id)
    if code:
        return code
    # 旧布局未保存货位编号，沿用原仓库的编号规则。
    match = re.fullmatch(r"C(\d+)-(\d+)-(\d+)", str(slot_id))
    if not match:
        return slot_id
    rack, column, level = map(int, match.groups())
    return f"01406-03-C-{rack:02}-{level:02}-{column:03}"


def parse_catalog(content, slots=None):
    """slots 为 {货位编号: 内部货位标识}，默认取当前布局。"""
    frame = pd.read_excel(BytesIO(content), header=1, dtype=str).fillna("")
    required = {"仓库编码", "项目名称", "货位编号"}
    if required - set(frame.columns):
        raise ValueError("货位表缺少字段：" + "、".join(sorted(required - set(frame.columns))))
    codes = slot_codes()
    slots = slots or {location_code(slot, codes): slot for slot in WarehouseLayout().slots}
    rows, specials, seen = [], [], set()
    for index, row in frame.iterrows():
        if not any(str(v).strip() for v in row):
            continue
        warehouse, project, code = (str(row[k]).strip() for k in ("仓库编码", "项目名称", "货位编号"))
        key = (warehouse, code)
        if key in seen:
            raise ValueError(f"第{index + 3}行：重复货位{code}")
        seen.add(key)
        record = dict(warehouse_code=warehouse, project_name=project,
                      project_code=str(row.get("项目编码", "")).strip(), location_code=code)
        if str(row.get("货位类型", "")).strip() == "临时货位":
            # 临时货位由客户提供，不属于任何项目，不可入库；封锁的不可出库。
            if not warehouse or not code:
                raise ValueError(f"第{index + 3}行：仓库或货位编号无效")
            blocked = str(row.get("货位状态及（启用/停用/封锁）", "")).strip() == "封锁"
            specials.append(dict(record, slot_id=code, location_type="blocked" if blocked else "temporary",
                                 inbound_allowed=False, outbound_allowed=not blocked))
            continue
        if not warehouse or not project or not code:
            raise ValueError(f"第{index + 3}行：仓库、项目或货位编号无效")
        if code not in slots:
            raise ValueError(f"第{index + 3}行：货位{code}属于通道或超出当前布局")
        rows.append(dict(record, slot_id=slots[code]))
    if not rows:
        raise ValueError("货位表没有数据")
    for warehouse in sorted({row["warehouse_code"] for row in rows}):
        imported = {row["location_code"] for row in rows if row["warehouse_code"] == warehouse}
        missing = slots.keys() - imported
        if missing:
            examples = "、".join(sorted(missing)[:10]) + ("等" if len(missing) > 10 else "")
            raise ValueError(f"仓库{warehouse}的正常货位与当前布局不一致：布局{len(slots)}个，导入{len(imported)}个，"
                             f"缺少{len(missing)}个正常货位：{examples}。请上传包含全部正常货位的完整货架表。")
    return _with_defaults(dict(version=1, rows=rows, special_locations=specials))


def read_catalog():
    path = default_input_path(warehouse_relative("location_catalog.json"))
    if not path.exists():
        return parse_catalog(packaged_path("data/货架.xlsx").read_bytes())
    return _with_defaults(json.loads(path.read_text(encoding="utf-8")))


def save_catalog(content):
    document = parse_catalog(content)
    scope = current_scope()
    others = {r["warehouse_code"] for r in document["rows"] + document["special_locations"]} - {scope and scope["warehouse_code"]}
    if scope and others:
        raise ValueError(f"货架表包含其他仓库{'、'.join(sorted(others))}的货位，请切换到对应仓库后上传")
    with _lock:
        path = runtime_path(warehouse_relative("location_catalog.json"))
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    return document


def project_scope(project):
    # 老项目沿用已有配置目录；新项目暂以名称作本地标识，不冒充平台编码。
    # 离线版临时映射，前后端唯一来源（前端经仓库配置下拉选项取得）；平台项目编码确定后改由货位主数据“项目编码”列提供，并同步迁移 config/scopes 下已保存的设置。
    return "12" if project == "老窖城配项目" else project


def validate_projects(inventory, orders, layout):
    document = read_catalog()
    catalog = {(r["warehouse_code"], r["slot_id"]): r for r in document["rows"]}
    specials = {r["location_code"] for r in document.get("special_locations", [])}
    projects = {r["project_name"] for r in catalog.values()}
    for row in inventory + orders:
        if not str(row.get("project_name", "")).strip():
            raise ValueError("库存或订单缺少项目名称")
        if row["project_name"] not in projects:
            raise ValueError(f"未维护项目货位：{row['project_name']}")
    occupied_projects = {}
    for row in inventory:
        if row.get("location_code") in specials or row.get("slot_id") in specials:
            continue
        if row.get("staging") or not row.get("slot_id"):
            continue
        record = catalog.get((row["warehouse_code"], row["slot_id"]))
        if not record:
            raise ValueError(f"库存货位未维护：{row.get('location_code', row['slot_id'])}")
        # 已借用库存不受当前借用开关影响；正常货位始终禁止跨项目混托。
        try:
            quantity = Decimal(str(row.get("base_quantity", 0)))
            if not quantity.is_finite() or quantity < 0:
                raise ValueError("库存主单位数量必须为非负有限数值")
        except InvalidOperation:
            raise ValueError("库存主单位数量无效") from None
        if quantity > 0:
            key = (row["warehouse_code"], row["slot_id"])
            occupied_projects.setdefault(key, set()).add(row["project_name"])
            if len(occupied_projects[key]) > 1:
                raise ValueError(f"货位{row['slot_id']}包含不同项目，禁止跨项目混托")
    for slot, info in layout.slots.items():
        record = catalog.get((orders[0]["warehouse_code"], slot))
        if record:
            info.update(project_name=record["project_name"], location_code=record["location_code"])
