"""离线组织、仓库与项目选项。"""

from fastapi import APIRouter, HTTPException
from core.warehouse_config import read_warehouse_config, save_warehouse_config
from core.settings_scope import migrate_legacy

router = APIRouter(tags=["warehouse-config"])
# 新仓库完成适配后，在此开放对应组织。
SUPPORTED_ORG_CODES = ["12"]


def offline_options():
    selected = read_warehouse_config() or dict(orgCode="12", orgName="中物流联众(武汉)",
        warehouseName="WH01", warehouseCode="WH01", warehouseId=None, erpId="12", erpName="老窖城配项目")
    fields = ("orgCode", "orgName", "warehouseName", "warehouseCode", "warehouseId", "erpId", "erpName")
    if (not isinstance(selected, dict) or any(key not in selected for key in fields)
            or any(not str(selected[key] or "").strip() for key in ("orgCode", "warehouseCode", "erpId"))
            or str(selected["orgCode"]) not in SUPPORTED_ORG_CODES):
        raise HTTPException(status_code=422, detail="本地组织或仓库配置无效，请检查config/warehouse_config.json")
    selected = {key: selected[key] for key in fields}
    from core.location_catalog import read_catalog, project_scope
    projects = sorted({r["project_name"] for r in read_catalog()["rows"]})
    warehouses = [{**selected, "erpId": project_scope(name), "erpName": name} for name in projects]
    warehouses.append({**selected, "erpId": "ALL", "erpName": "全部"})
    selected = next((r for r in warehouses if r["erpId"] == selected["erpId"]), warehouses[0])
    return {"warehouses": warehouses, "supportedOrgCodes": SUPPORTED_ORG_CODES,
            "defaultOrgCode": selected["orgCode"], "selected": selected, "offline": True}


@router.get("/api/warehouse/config-options")
def warehouse_config_options():
    return offline_options()


@router.put("/api/warehouse/config")
@router.post("/api/warehouse/selection")
def update_warehouse_config(selection: dict, offline: bool = False):
    options = offline_options() if offline else warehouse_config_options()
    for warehouse in options["warehouses"]:
        if (str(warehouse["orgCode"]) in SUPPORTED_ORG_CODES
                and warehouse == selection):
            if read_warehouse_config():
                migrate_legacy()
            saved = save_warehouse_config(warehouse)
            migrate_legacy()
            return {**saved, "offline": options.get("offline", False)}
    raise HTTPException(status_code=422, detail="所选仓库或项目不在当前支持范围内")
