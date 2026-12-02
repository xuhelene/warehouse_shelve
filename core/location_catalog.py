"""本地货位主数据；项目名称用于关联，平台项目编码原样保留。"""
from io import BytesIO
from decimal import Decimal, InvalidOperation
import json
import re
import threading

import pandas as pd

from core.paths import default_input_path, runtime_path

_lock = threading.Lock()


def special_locations(warehouse="WH01"):
    return [dict(warehouse_code=warehouse, location_code=code, slot_id=code,
                 project_name="", project_code="", location_type=kind,
                 inbound_allowed=False, outbound_allowed=allowed)
            for code, kind, allowed in (("E001", "temporary", True), ("WH0302djhw", "blocked", False))]


def _with_special_locations(document):
    for row in document["rows"]:
        row.setdefault("location_type", "normal")
    document["special_locations"] = [r for warehouse in sorted({r["warehouse_code"] for r in document["rows"]})
                                     for r in special_locations(warehouse)]
    return document


def location_code(slot_id):
    match = re.fullmatch(r"C(\d+)-(\d+)-(\d+)", str(slot_id))
    if not match:
        return slot_id
    rack, column, level = map(int, match.groups())
    return f"01406-03-C-{rack:02}-{level:02}-{column:03}"


def parse_catalog(content):
    frame = pd.read_excel(BytesIO(content), header=1, dtype=str).fillna("")
    required = {"仓库编码", "项目名称", "货位编号"}
    if required - set(frame.columns):
        raise ValueError("货位表缺少字段：" + "、".join(sorted(required - set(frame.columns))))
    rows, seen = [], set()
    for index, row in frame.iterrows():
        if not any(str(v).strip() for v in row):
            continue
        warehouse, project, code = (str(row[k]).strip() for k in ("仓库编码", "项目名称", "货位编号"))
        match = re.fullmatch(r"01406-03-C-(14|15|16)-(0[1-5])-(\d{3})", code)
        if not warehouse or not project or not match:
            raise ValueError(f"第{index + 3}行：仓库、项目或货位编号无效")
        rack, level, column = map(int, match.groups())
        if not 1 <= column <= 45 or (20 <= column <= 22 and level <= 2):
            raise ValueError(f"第{index + 3}行：货位属于通道或超出当前布局")
        key = (warehouse, code)
        if key in seen:
            raise ValueError(f"第{index + 3}行：重复货位{code}")
        seen.add(key)
        rows.append(dict(warehouse_code=warehouse, project_name=project,
                         project_code=str(row.get("项目编码", "")).strip(),
                         location_code=code, slot_id=f"C{rack}-{column}-{level}"))
    if not rows:
        raise ValueError("货位表没有数据")
    return _with_special_locations(dict(version=1, rows=rows))


def read_catalog():
    path = default_input_path("config/location_catalog.json")
    if not path.exists():
        return parse_catalog(default_input_path("data/货架.xlsx").read_bytes())
    return _with_special_locations(json.loads(path.read_text(encoding="utf-8")))


def save_catalog(content):
    document = parse_catalog(content)
    with _lock:
        path = runtime_path("config/location_catalog.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    return document


def project_scope(project):
    # 老项目沿用已有配置目录；新项目暂以名称作本地标识，不冒充平台编码。
    return "12" if project == "老窖城配项目" else project


def validate_projects(inventory, orders, layout):
    catalog = {(r["warehouse_code"], r["slot_id"]): r for r in read_catalog()["rows"]}
    projects = {r["project_name"] for r in catalog.values()}
    for row in inventory + orders:
        if not str(row.get("project_name", "")).strip():
            raise ValueError("库存或订单缺少项目名称")
        if row["project_name"] not in projects:
            raise ValueError(f"未维护项目货位：{row['project_name']}")
    occupied_projects = {}
    for row in inventory:
        if row.get("location_code") in {"E001", "WH0302djhw"} or row.get("slot_id") in {"E001", "WH0302djhw"}:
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
