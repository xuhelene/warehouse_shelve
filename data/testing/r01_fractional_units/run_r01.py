"""R-01复现：用页面同样的入口加载CSV，按三种出库算法、两种模式规划并打印拣货明细。"""
import sys, tempfile
from pathlib import Path
from apps.warehouse_data import load_input
from apps.warehouse_service import plan
from core.algorithm_settings import SettingsDocument
D = Path("data/testing/r01_fractional_units")
inv = load_input("inventory", (D/"inventory.csv").read_bytes(), "inventory.csv", operation="出库")
orders = load_input("orders", (D/"orders.csv").read_bytes(), "orders.csv", operation="出库")
for backend, algo in (("heuristic","VNS"),("heuristic","ALNS"),("ortools","VNS")):
    for flag in (0, 1):
        settings = SettingsDocument().model_dump()
        settings["picking_path"].update(backend=backend, heuristic_algorithm=algo, time_limit_s=10, threads=1)
        r = plan("picking_path", dict(inventory=inv["rows"], orders=orders["rows"], storeBatchFlag=flag,
                 settings_scope=dict(org_code="12", warehouse_code="WH01", project_code="12")),
                 output_root=Path(tempfile.mkdtemp()), settings=settings)
        print(f"== {backend}/{algo} storeBatchFlag={flag} status={r['status']} {r.get('message','')}")
        for p in r.get("picks", []):
            print("  趟次", p["trip"], p["sku_id"], p["location_code"], "主单位", p["base_quantity"], "箱", p["boxes"])
