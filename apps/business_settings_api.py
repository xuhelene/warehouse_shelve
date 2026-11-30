"""业务配置与离线基础资料接口。"""
import pandas as pd
from fastapi import APIRouter, HTTPException, Depends

from apps.warehouse_data import load_specs
from core.business_settings import BusinessSettings, read_settings, save_settings
from core.paths import default_input_path
from core.warehouse_layout import WarehouseLayout
from apps.settings_scope import get_scope
from core.owner_catalog import read_catalog as read_owners
from core.settings_scope import use_scope

router = APIRouter(prefix="/api/business-settings", tags=["settings"])


def owners_from_orders(path=None):
    path = path or default_input_path("data/slotting/orders.csv")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            frame = pd.read_csv(path, dtype=str, encoding=encoding).fillna("")
            break
        except UnicodeDecodeError:
            continue
    frame.columns = frame.columns.str.strip()
    records = {}
    for row in frame.to_dict("records"):
        warehouse, code = str(row.get("仓库编码", "")).strip(), str(row.get("货主编码", "")).strip()
        if warehouse and code:
            records[warehouse, code] = dict(warehouse_code=warehouse, code=code, name=str(row.get("货主名称", "")).strip())
    return sorted(records.values(), key=lambda r: (r["warehouse_code"], r["code"]))


@router.get("")
def get_settings(scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            return read_settings().model_dump()
    except (OSError, ValueError) as error:
        raise HTTPException(500, "读取业务配置失败：" + str(error)) from error


@router.put("")
def put_settings(values: BusinessSettings, scope: dict = Depends(get_scope)):
    try:
        if any(rule.warehouse_code != scope["warehouse_code"] for rule in values.rules):
            raise HTTPException(422, "规则仓库必须与当前选择一致")
        with use_scope(scope):
            return save_settings(values).model_dump()
    except (OSError, ValueError) as error:
        raise HTTPException(500, "保存业务配置失败：" + str(error)) from error


@router.get("/catalog")
def catalog():
    try:
        skus = {str(r["编码"]).strip(): str(r["货品名称"]).strip() for r in load_specs()["rows"] if str(r["编码"]).strip()}
        records = {(r["warehouse_code"], r["code"]): dict(warehouse_code=r["warehouse_code"], code=r["code"],
                   name=r["name"], aliases=r["aliases"]) for r in read_owners()["rows"]}
        owners = sorted(records.values(), key=lambda r: (r["warehouse_code"], r["code"]))
        return dict(skus=[dict(code=k, name=v) for k, v in sorted(skus.items())], owners=owners,
                    warehouses=sorted({r["warehouse_code"] for r in owners}),
                    racks=sorted({r["rack"] for r in WarehouseLayout().slots.values()}))
    except (OSError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
