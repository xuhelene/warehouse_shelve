"""立体库入库任务：周转等级准备及入库求解调度。"""
from datetime import datetime
from time import monotonic

from core.paths import default_input_path, runtime_path
from core.settings_scope import scoped_path, current_scope
from solvers.warehouse_inbound_heuristic import solve


def plan(inventory, orders, capacities, layout, payload, config):
    from core.business_settings import apply_rules, read_settings
    business = read_settings()
    apply_rules(layout, orders, business)
    from core.sku_turnover import calculate, read_latest
    path = default_input_path("data/slotting/orders.csv")
    latest = read_latest()
    end_date = None
    if latest:
        source_dir = scoped_path("results/sku_turnover", runtime_path("results/sku_turnover")) / latest["run_id"]
        path = source_dir / ("orders.xlsx" if latest["filename"].lower().endswith(".xlsx") else "orders.csv")
        end_date = datetime.fromisoformat(latest["end_date"]).date()
    # 每次从完整历史重算已确认的入库+出库累计贡献等级。
    grades = calculate(path.read_bytes(), path.name, end_date)["rows"] if latest or current_scope() is None else []
    grade_map = {(r["warehouse_code"], r["owner_code"], r["sku_id"]): r["grade"] for r in grades}
    if config["backend"] == "copt":
        from solvers.warehouse_inbound_runtime import solve as solve_copt
        result = solve_copt(inventory, orders, capacities, layout, grade_map, config)
    elif config["backend"] == "ortools":
        from solvers.warehouse_inbound_ortools_runtime import solve as solve_ortools
        result = solve_ortools(inventory, orders, capacities, layout, grade_map, config)
    elif config["backend"] == "heuristic":
        result = solve(inventory, orders, capacities, layout, grade_map, monotonic() + config["time_limit_s"])
    else:
        raise ValueError("立体库入库支持启发式、COPT和OR-Tools")
    result["turnover"] = grades
    result["business_settings"] = business.model_dump()
    if business.rules:
        for row in result["unassigned"]:
            key = (row["warehouse_code"], row["owner_code"], row["sku_id"])
            row["reason"] = ("业务规则无可用交集（含专属区域冲突）" if not layout.business_allowed[key]
                             else "业务规则及现有存放约束下可用货位不足，需要调整规则或移库")
        if result["unassigned"]:
            result["message"] = "部分货物未分配，请查看业务规则及未分配原因"
    return result
