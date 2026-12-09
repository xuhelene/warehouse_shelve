"""按日期加载出库订单和期初库存；每个仓库、项目单独测试，不滚动库存。"""
from collections import defaultdict
from datetime import date
from pathlib import Path
import re

from apps.warehouse_data import load_input, load_specs, prepare
from core.location_catalog import validate_projects
from core.warehouse_layout import WarehouseLayout


def load_cases(directory, specs_path, start=None, end=None):
    specs_path = Path(specs_path)
    specs = load_specs(specs_path.read_bytes(), specs_path.name)["rows"]
    def files(kind):
        folder = Path(directory) / kind
        if not folder.is_dir():
            raise ValueError(f"缺少数据目录：{folder}")
        found = {}
        for path in sorted(folder.iterdir()):
            match = re.search(r"\d{4}-\d{2}-\d{2}", path.name)
            if path.name.startswith("~$") or path.suffix.lower() not in {".xlsx", ".csv"} or not match:
                continue
            day = date.fromisoformat(match.group())
            if (start and day < start) or (end and day > end):
                continue
            if day in found:
                raise ValueError(f"{kind}同一天存在多个文件：{day}")
            found[day] = path
        return found
    orders, inventories = files("出库订单"), files("库存快照")
    if not orders:
        raise ValueError("所选范围没有出库订单文件")
    cases, dates = [], []
    for day, path in sorted(orders.items()):
        entry = dict(date=str(day), orders=str(path), inventory=str(inventories.get(day, "")))
        try:
            try:
                rows = load_input("orders", path.read_bytes(), path.name, operation="出库")["rows"]
            except ValueError as error:
                if str(error) in {"文件中没有数据", "没有符合条件的出库订单"}:
                    dates.append(dict(entry, status="skipped_empty_orders"))
                    continue
                raise
            if day not in inventories:
                raise ValueError("缺少同日期的期初库存")
            stock_path = inventories[day]
            stock = load_input("inventory", stock_path.read_bytes(), stock_path.name)["rows"]
            groups = defaultdict(list)
            for row in rows:
                groups[row["warehouse_code"], row["project_name"]].append(row)
            for (warehouse, project), group in groups.items():
                cases.append(dict(id=f"{day}/{warehouse}/{project}", date=str(day), suite="daily",
                                  project_name=project, inventory=[r for r in stock if r["warehouse_code"] == warehouse],
                                  orders=group, specs=specs))
            entry.update(status="loaded", project_cases=len(groups))
        except (ValueError, OSError) as error:
            entry.update(status="input_failed", error=str(error))
            cases.append(dict(id=str(day), date=str(day), suite="daily", _input_error=str(error)))
        dates.append(entry)
    return cases, dict(independent_daily_snapshots=True, wave_policy="same date, warehouse and project; owners isolated",
                       first_order_file=str(min(orders)), last_order_file=str(max(orders)), dates=dates)


def prepare_case(case):
    if case.get("_input_error"):
        raise ValueError(case["_input_error"])
    layout = WarehouseLayout(case.get("layer_weight", 1))
    inventory, other = case["inventory"], []
    projects = {r.get("project_name") for r in case["orders"]}
    if any(projects):
        if len(projects) != 1 or not all(projects):
            raise ValueError("一次测试必须只有一个订单项目")
        validate_projects(inventory, case["orders"], layout)
        project = next(iter(projects))
        other = [r for r in inventory if r["project_name"] != project]
        inventory = [r for r in inventory if r["project_name"] == project]
        occupied = {r.get("slot_id") for r in inventory}
        layout.slots = {s: info for s, info in layout.slots.items()
                        if info.get("project_name") == project or s in occupied}
    return (*prepare(inventory, case["orders"], case["specs"], layout, "picking_path"), layout, other)
