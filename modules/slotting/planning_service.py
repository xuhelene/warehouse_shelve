"""立体库入库任务：周转等级准备及入库求解调度。"""
from time import monotonic

from solvers.warehouse_inbound_heuristic import solve


def plan(inventory, orders, capacities, layout, payload, config):
    from core.business_settings import apply_rules, read_settings
    business = read_settings()
    apply_rules(layout, orders, business)
    from core.sku_turnover import calculate_selected, read_settings as read_turnover_settings
    turnover_settings = read_turnover_settings()
    grades = []
    calculation = None
    if turnover_settings.enabled:
        calculation = calculate_selected(turnover_settings, payload.get("specs"))
        grades = calculation["rows"]
    grade_map = ({(r["warehouse_code"], r["owner_code"], r["sku_id"]): r["grade"] for r in grades}
                 if turnover_settings.enabled else
                 {(r["warehouse_code"], r["owner_code"], r["sku_id"]): "无" for r in orders})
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
    result["turnover_settings"] = turnover_settings.model_dump()
    if calculation:
        result["turnover_window"] = {key: calculation[key] for key in ("start_date", "end_date", "sku_count")}
        if not grades:
            result.setdefault("warnings", []).append("过去30日没有作业记录，未获得周转等级；未评级货品按低周转规则处理，可上传历史订单重新计算")
    result["business_settings"] = business.model_dump()
    if business.rules:
        for row in result["unassigned"]:
            key = (row["warehouse_code"], row["owner_code"], row["sku_id"])
            row["reason"] = ("业务规则无可用交集（含专属区域冲突）" if not layout.business_allowed[key]
                             else "业务规则及现有存放约束下可用货位不足，需要调整规则或可用货位配置")
        if result["unassigned"]:
            result["message"] = "部分货物未分配，请查看业务规则及未分配原因"
    return result
