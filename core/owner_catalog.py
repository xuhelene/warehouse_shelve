"""货主ID、正式名称、别名及所属货品的本地主数据。"""
from functools import lru_cache
from io import BytesIO
import json
import re
import threading

import pandas as pd

from core.paths import default_input_path, runtime_path
from core.settings_scope import belongs_to_default, current_scope, warehouse_relative

_lock = threading.Lock()


def normalized_name(value):
    return "".join(str(value).split()).replace("（", "(").replace("）", ")")


def parse_catalog(content):
    frame = pd.read_excel(BytesIO(content), header=1, dtype=str).fillna("")
    frame.columns = frame.columns.str.strip()
    fields = {"仓库编码": "warehouse_code", "项目编码": "project_code", "项目名称": "project_name",
              "货主id": "code", "货主名称": "name", "别名": "aliases", "货品id": "sku_id", "货品名称": "sku_name"}
    if set(fields) - set(frame.columns):
        raise ValueError("货主表缺少字段：" + "、".join(sorted(set(fields) - set(frame.columns))))
    rows, seen, owners = [], set(), {}
    for index, source in frame.iterrows():
        if not any(str(v).strip() for v in source):
            continue
        row = {key: str(source[column]).strip() for column, key in fields.items()}
        row["aliases"] = list(dict.fromkeys(v.strip() for v in re.split(r"[、,，;；/\n]+", row["aliases"]) if v.strip()))
        if any(not row[k] for k in ("warehouse_code", "project_name", "code", "name", "sku_id", "sku_name")):
            raise ValueError(f"第{index + 3}行：仓库、项目、货主及货品信息不能为空")
        owner_key = row["warehouse_code"], row["project_name"], row["code"]
        identity = row["name"], tuple(sorted(row["aliases"])), row["project_code"]
        if owner_key in owners and owners[owner_key] != identity:
            raise ValueError(f"第{index + 3}行：货主{row['code']}名称、别名或项目编码不一致")
        owners[owner_key] = identity
        key = (*owner_key, row["sku_id"])
        if key in seen:
            raise ValueError(f"第{index + 3}行：重复货主货品关系{row['code']}/{row['sku_id']}")
        seen.add(key)
        rows.append(row)
    if not rows:
        raise ValueError("货主表没有数据")
    return dict(version=1, rows=rows)


@lru_cache(maxsize=16)
def _read(path, modified, size):
    content = path.read_bytes()
    return json.loads(content.decode("utf-8")) if path.suffix == ".json" else parse_catalog(content)


def read_catalog():
    path = default_input_path(warehouse_relative("owner_catalog.json"))
    if not path.exists():
        if not belongs_to_default():  # 新仓库尚未导入货主清单
            return dict(version=1, rows=[])
        path = default_input_path("data/货主清单.xlsx")
    stat = path.stat()
    return _read(path, stat.st_mtime_ns, stat.st_size)


def save_catalog(content):
    document = parse_catalog(content)
    scope = current_scope()
    others = {r["warehouse_code"] for r in document["rows"]} - {scope and scope["warehouse_code"]}
    if scope and others:
        raise ValueError(f"货主表包含其他仓库{'、'.join(sorted(others))}的数据，请切换到对应仓库后上传")
    with _lock:
        path = runtime_path(warehouse_relative("owner_catalog.json"))
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        _read.cache_clear()
    return document


def find_owner(row):
    matches = [r for r in read_catalog()["rows"] if r["warehouse_code"] == row["warehouse_code"]
               and r["project_name"] == row["project_name"] and r["code"] == row["owner_code"]]
    if not matches:
        raise ValueError(f"未维护货主ID：{row['owner_code']}（{row['warehouse_code']}/{row['project_name']}）")
    return matches[0]
