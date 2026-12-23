"""业务配置与离线基础资料接口。"""
from fastapi import APIRouter, HTTPException, Depends

from apps.warehouse_data import load_specs
from core.business_settings import BusinessSettings, read_settings, save_settings
from core.warehouse_layout import WarehouseLayout
from apps.settings_scope import get_scope, get_warehouse, validate_in_scope
from core.owner_catalog import read_catalog as read_owners
from core.settings_scope import use_scope

router = APIRouter(prefix="/api/business-settings", tags=["settings"])


@router.get("")
def get_settings(scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            return read_settings().model_dump()
    except (OSError, ValueError) as error:
        raise HTTPException(500, "读取业务配置失败：" + str(error)) from error


@router.put("")
@router.post("")
def put_settings(values: dict, scope: dict = Depends(get_scope)):
    values = validate_in_scope(BusinessSettings, values, scope)
    try:
        if any(rule.warehouse_code != scope["warehouse_code"] for rule in values.rules):
            raise HTTPException(422, "规则仓库必须与当前选择一致")
        with use_scope(scope):
            return save_settings(values).model_dump()
    except (OSError, ValueError) as error:
        raise HTTPException(500, "保存业务配置失败：" + str(error)) from error


@router.get("/catalog")
def catalog(scope: dict = Depends(get_warehouse)):
    try:
        with use_scope(scope):
            skus = {str(r["编码"]).strip(): str(r["货品名称"]).strip() for r in load_specs()["rows"] if str(r["编码"]).strip()}
            records = {(r["warehouse_code"], r["code"]): dict(warehouse_code=r["warehouse_code"], code=r["code"],
                       name=r["name"], aliases=r["aliases"]) for r in read_owners()["rows"]}
            racks = sorted({r["rack"] for r in WarehouseLayout().slots.values()})
        owners = sorted(records.values(), key=lambda r: (r["warehouse_code"], r["code"]))
        return dict(skus=[dict(code=k, name=v) for k, v in sorted(skus.items())], owners=owners,
                    warehouses=sorted({r["warehouse_code"] for r in owners}), racks=racks)
    except (OSError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
