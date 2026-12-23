"""联合优化出库托盘分组及托内路径。"""
from fractions import Fraction
from math import isclose, ulp
from time import monotonic, perf_counter

from modules.picking_path.outbound_model import RouteEnumerationLimit, build_model, build_partition, enumerate_routes
from solvers.copt_runtime import create_env, load_copt
from solvers.warehouse_outbound_heuristic import _merge_trip_rows, _route, solve as solve_outbound


def release_model(model):
    """与入库一致：有 dispose 时释放，否则清空模型。"""
    dispose = getattr(type(model), "dispose", None)
    if dispose is not None:
        dispose(model)
    else:
        model.clear()


def solve(inventory, orders, capacities, layout, flag, config, *, session=None):
    """默认用完整路线划分模型，无法完整枚举时改用最小容量弧模型；session 为 Web 线程共用环境，未提供时新建并关闭。"""
    deadline = monotonic() + config["time_limit_s"]
    variant = config.get("outbound_model_variant", "route_partition")
    if variant not in {"baseline", "capacity_cuts", "minimum_capacity", "route_partition"}:
        raise ValueError("出库COPT模型版本必须为baseline、capacity_cuts、minimum_capacity或route_partition")
    cp, copt = load_copt()
    stages = []

    def optimize(task, distance, baseline):
        picks = baseline["picks"]
        if len(picks) < 2:
            return [baseline]
        boxes = [Fraction(row["base_quantity"]) / Fraction(row["conversion_ratio"]) for row in picks]
        limits = [Fraction(capacities[row["owner_code"], row["sku_id"]]) for row in picks]
        stage = dict(task=task, owner_code=picks[0]["owner_code"], used_incumbent=False,
                     model_variant=variant, baseline_distance=baseline["distance"],
                     pick_nodes=len(picks), physical_slots=len({p["slot_id"] for p in picks}),
                     capacity_cuts=0, minimum_capacity_cuts=0,
                     modeling_s=0.0, optimizer_s=0.0, model_release_s=0.0)
        stages.append(stage)
        if monotonic() >= deadline:
            stage.update(status="time_limit", used_baseline=True)
            return [baseline]
        model = env.createModel("warehouse_outbound")
        try:
            tick = perf_counter()
            try:
                columns = None
                if variant == "route_partition":
                    try:
                        columns = enumerate_routes([p["slot_id"] for p in picks], boxes, limits, distance, deadline)
                    except RouteEnumerationLimit as error:
                        if monotonic() >= deadline:
                            raise TimeoutError from error
                        # 无法完整枚举时改用最小容量弧模型，不以部分候选集求解。
                        stage["route_partition_fallback"] = str(error)
                if columns is not None:
                    stage.update(model_type="route_partition", route_columns=len(columns))
                    variables = build_partition(cp, copt, model, columns, len(picks))
                else:
                    stage["model_type"] = "arc"
                    arcs = build_model(cp, copt, model, picks, boxes, limits, distance, deadline,
                                       capacity_cuts=variant != "baseline",
                                       minimum_capacity=variant in ("minimum_capacity", "route_partition"), stats=stage)
            except TimeoutError:
                stage.update(status="time_limit", used_baseline=True)
                return [baseline]
            finally:
                stage["modeling_s"] = perf_counter() - tick
            remaining = deadline - monotonic()
            if remaining <= 0:
                stage.update(status="time_limit", used_baseline=True)
                return [baseline]
            model.setParam(copt.Param.Threads, config["threads"])
            model.setParam(copt.Param.RelGap, 0)
            model.setParam(copt.Param.TimeLimit, remaining)
            stage["time_limit_s"] = remaining
            tick = perf_counter()
            try:
                model.solve()
            finally:
                stage["optimizer_s"] = perf_counter() - tick
            stage["status"] = model.status
            if not model.hasmipsol:
                stage["used_baseline"] = True
                return [baseline]
            stage.update(objective=model.objval, best_bound=model.bestbnd, mip_gap=model.bestgap)
            if columns is not None:
                groups, successors = [list(c["nodes"]) for c, v in zip(columns, variables) if v.x > 0.5], {}
            else:
                chosen = [(i, j) for (i, j), arc in arcs.items() if arc.x > 0.5]
                successors = {i: j for i, j in chosen if i != -1}
                groups = []
                for i, start in chosen:
                    if i != -1:
                        continue
                    indices = []
                    while start != -1:
                        indices.append(start)
                        start = successors.pop(start)
                    groups.append(indices)
            routes, visited = [], 0
            for indices in groups:
                # 用精确数量复核，避免浮点求解容差造成超载。
                if sum(boxes[j] for j in indices) > min(limits[j] for j in indices):
                    stage.update(used_baseline=True, reason="capacity_validation")
                    return [baseline]
                visited += len(indices)
                routes.append(_route(_merge_trip_rows([picks[j] for j in indices]), capacities, layout, task, distance, emit=True))
            if successors or visited != len(picks):
                stage.update(used_baseline=True, reason="route_validation")
                return [baseline]
            rebuilt_distance = sum(route["distance"] for route in routes)
            # 两条路线各至多2*n段，仅容忍随累加次数和浮点精度缩放的舍入误差。
            tolerance = 4 * len(picks) * max(ulp(rebuilt_distance), ulp(baseline["distance"]))
            stage.update(reconstructed_distance=rebuilt_distance, distance_delta=rebuilt_distance - baseline["distance"],
                         distance_tolerance=tolerance)
            if rebuilt_distance > baseline["distance"] and not isclose(
                    rebuilt_distance, baseline["distance"], rel_tol=0, abs_tol=tolerance):
                stage.update(used_baseline=True, reason="distance_worse_than_baseline")
                return [baseline]
            stage["used_incumbent"] = True
            return routes
        finally:
            tick = perf_counter()
            try:
                release_model(model)  # 环境可能跨请求复用，模型须逐任务释放
            finally:
                stage["model_release_s"] = perf_counter() - tick

    env = create_env(cp) if session is None else session.acquire(cp)[0]
    try:
        result = solve_outbound(inventory, orders, capacities, layout, flag, deadline,
                                route_optimizer=optimize, route_strategy="COPT")
    except (ValueError, TimeoutError):
        raise
    except Exception as error:
        raise RuntimeError(f"出库COPT求解失败：{error}") from error
    finally:
        if session is None:
            env.close()
    result["solver_stages"] = stages
    result["model_variant"] = variant
    result["search"]["time_limit_reached"] = any(
        stage["status"] in ("time_limit", copt.TIMEOUT) for stage in stages
    )
    if any(stage.get("used_baseline") or stage["status"] != copt.OPTIMAL or stage.get("mip_gap", 0) > 1e-8
           for stage in stages):
        result["warnings"].append("部分出库任务未证明模型最优，已返回完整可行路径。")
    return result
