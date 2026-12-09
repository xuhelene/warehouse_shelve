"""固定输入借位对照：本项目优先，仅开放其他项目的空闲正常货位。"""
from decimal import Decimal

from core.location_catalog import read_catalog, validate_projects


def configure(case, layout, mode, scenario_project=None):
    inventory, orders = case["inventory"], case["orders"]
    if not orders:
        raise ValueError("没有入库订单")
    projects = {r.get("project_name") for r in orders}
    synthetic = projects == {None} or projects == {""}
    catalog = read_catalog()["rows"]
    if synthetic:
        if not scenario_project:
            raise ValueError("合成场景缺少项目名称，请指定 scenario-project")
        project = scenario_project
        warehouses = {r["warehouse_code"] for r in catalog if r["project_name"] == project}
        if len(warehouses) != 1:
            raise ValueError("合成场景项目必须在货位主数据中唯一对应一个仓库")
        warehouse = next(iter(warehouses))
    else:
        if len(projects) != 1 or not all(projects):
            raise ValueError("一次入库场景必须来自同一项目")
        project = next(iter(projects))
        warehouse = orders[0]["warehouse_code"]
        validate_projects(inventory, orders, layout)
    catalog = [r for r in catalog if r["warehouse_code"] == warehouse
               and r.get("location_type", "normal") == "normal" and r["slot_id"] in layout.slots]
    own = {r["slot_id"] for r in catalog if r["project_name"] == project}
    if not own:
        raise ValueError(f"项目没有正常货位：{project}")
    if "slots" in case:
        if set(case["slots"]) - own:
            raise ValueError("合成场景限制货位不全属于指定项目")
        own &= set(case["slots"])
    other_inventory = [r for r in inventory if not synthetic and r.get("project_name") != project]
    stock = [r for r in inventory if synthetic or r.get("project_name") == project]
    occupied = {r.get("slot_id") for r in inventory if Decimal(str(r["base_quantity"])) > 0}
    barriers = {r.get("slot_id") for r in other_inventory if Decimal(str(r["base_quantity"])) > 0}
    borrowed = ({r["slot_id"] for r in catalog if r["project_name"] != project} - occupied
                if mode == "all" else set())
    primary = own - barriers
    layout.primary_slots = primary
    layout.borrowed_slots = borrowed
    layout.inbound_allowed = primary | borrowed
    keep = layout.inbound_allowed | {r.get("slot_id") for r in stock}
    layout.slots = {s: info for s, info in layout.slots.items() if s in keep}
    metadata = dict(mode=mode, project_name=project, catalog_warehouse=warehouse,
                    primary_slots=sorted(primary), borrowed_slots=sorted(borrowed),
                    other_project_inventory_rows=len(other_inventory))
    return stock, other_inventory, metadata
