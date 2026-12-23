"""离线组织、仓库与项目选项；用户的选择由页面随每个请求提交，服务端不保存。"""

from fastapi import APIRouter, HTTPException
from core.location_catalog import project_scope, read_catalog
from core.settings_scope import use_scope
from core.warehouse_config import FIELDS, default_warehouse, list_warehouses

router = APIRouter(tags=["warehouse-config"])


def offline_options():
    default = default_warehouse()
    if (not isinstance(default, dict) or any(key not in default for key in (*FIELDS, "erpId", "erpName"))
            or any(not str(default[key] or "").strip() for key in ("orgCode", "warehouseCode", "erpId"))):
        raise HTTPException(status_code=422, detail="本地组织或仓库配置无效，请检查config/warehouse_config.json")
    warehouses = []
    for row in list_warehouses():
        code = str(row["warehouseCode"])
        with use_scope(dict(org_code=str(row["orgCode"]), warehouse_code=code)):
            projects = sorted({r["project_name"] for r in read_catalog()["rows"] if r["warehouse_code"] == code})
        warehouses += [{**row, "erpId": project_scope(name), "erpName": name} for name in projects]
        warehouses.append({**row, "erpId": "ALL", "erpName": "全部"})
    selected = next((r for r in warehouses if all(r[k] == default[k] for k in ("orgCode", "warehouseCode", "erpId"))), warehouses[0])
    return {"warehouses": warehouses, "supportedOrgCodes": sorted({str(r["orgCode"]) for r in warehouses}),
            "defaultOrgCode": selected["orgCode"], "selected": selected, "offline": True}


@router.get("/api/warehouse/config-options")
def warehouse_config_options():
    return offline_options()
