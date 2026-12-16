"""使用 OR-Tools 的 SCIP 后端逐阶段求解立体库入库模型。"""
from time import monotonic, perf_counter

from modules.slotting.inbound_model import (
    build_assignment_model, build_result, is_subbox, preferred_levels, prepare_groups,
    aggregate_groups, expand_selection, model_statistics,
)
from solvers.warehouse_inbound_matching import match


def solve(inventory, orders, capacities, layout, grades, config, *, use_matching=True):
    try:
        from ortools.linear_solver import linear_solver_pb2, pywraplp
    except (ImportError, OSError) as error:
        if getattr(error, "winerror", None) == 127:
            raise RuntimeError(
                "OR-Tools 的 Windows DLL 加载失败（WinError 127）。"
                "请用仅安装本项目 requirements.txt 依赖的独立 Python 环境重启服务。"
            ) from error
        raise RuntimeError(f"无法加载 OR-Tools 线性求解器：{error}") from error

    started = monotonic()
    deadline = started + config["time_limit_s"]
    groups, occupied, empty, allow_mix = prepare_groups(
        inventory, orders, capacities, layout, grades, deadline,
    )
    if use_matching and groups and not allow_mix and not getattr(layout, "prefer_existing_tail", False) and not getattr(layout, "borrowed_slots", set()):
        matched = match(groups, empty, layout, deadline)
        if matched is not None:
            selected, stages = matched
            warnings = ["匹配求解超过时间上限，已返回最优方案"] if monotonic() >= deadline else []
            result = build_result(inventory, layout, groups, occupied, allow_mix, selected, stages, warnings, started, "OR-Tools")
            result["solver_method"] = "min_cost_flow"
            return result
    original_groups = groups
    groups = aggregate_groups(groups, empty, layout, config.get("aggregate_full", False), deadline)
    model = pywraplp.Solver.CreateSolver("SCIP")
    threads = config["threads"]
    if model is None:
        raise RuntimeError("OR-Tools SCIP 初始化或线程设置失败")
    x, distance = build_assignment_model(
        model.BoolVar, model.Add, model.Sum, groups, occupied, empty,
        allow_mix, capacities, layout, deadline,
    )
    # 上架量按箱数计；偏好惩罚按偏离推荐层位的组数计，不按箱数加权。
    quantity = model.Sum(float(groups[i]["row"]["boxes"]) * v for (i, s), v in x.items())
    penalty = model.Sum(v for (i, s), v in x.items()
                        if layout.slots[s]["level"] not in preferred_levels(groups[i]))
    selected, stages, warnings = [], [], []
    params = pywraplp.MPSolverParameters()
    # 字典序与COPT一致：箱数最大 → 借位最少（可选）→ 不足一箱尾板进第1层最多（可选）
    # → 已有尾托追加最多（若开启）→ 层位偏好违背最少 → 距离最短。
    objectives = [("quantity", quantity), ("preference", penalty), ("distance", distance)]
    if getattr(layout, "borrowed_slots", set()):
        borrowed = model.Sum(v for (i, s), v in x.items() if s in layout.borrowed_slots)
        objectives.insert(1, ("project", borrowed))
    if any(is_subbox(g) for g in groups):
        # 5.4严格优先：先让尽可能多的不足一箱尾板进第1层，再看其他层位偏好。
        on_floor = model.Sum(v for (i, s), v in x.items() if is_subbox(groups[i]) and layout.slots[s]["level"] == 1)
        objectives.insert(len(objectives) - 2, ("subbox", on_floor))
    if getattr(layout, "prefer_existing_tail", False):
        append = model.Sum(v for (i, s), v in x.items() if groups[i]["tail"] and s in occupied)
        objectives.insert(len(objectives) - 2, ("append", append))
    for name, objective in objectives:
        if not x:
            stages.append(dict(name=name, status=model.OPTIMAL, objective=0, best_bound=0, mip_gap=0, trivial=True, proven_optimal=True, solve_time_s=0))
            continue
        if name in {"quantity", "subbox", "append"}:
            model.Maximize(objective)
        else:
            model.Minimize(objective)
        stage_model = model
        stage_variables = x
        if threads > 1:
            # SCIP 并行求解后复用原实例，下一阶段可能在预求解时中断。
            proto = linear_solver_pb2.MPModelProto()
            model.ExportModelToProto(proto)
            stage_model = pywraplp.Solver.CreateSolver("SCIP")
            if (stage_model is None or stage_model.LoadModelFromProto(proto)
                    or not stage_model.SetNumThreads(threads)):
                if not stages:
                    raise RuntimeError("OR-Tools SCIP 初始化或线程设置失败")
                warnings.append("后续阶段初始化失败，保留前一阶段方案")
                break
            variables = stage_model.variables()
            stage_variables = {key: variables[var.index()] for key, var in x.items()}
        if stages:
            chosen = set(selected)
            stage_model.SetHint(list(stage_variables.values()), [int(key in chosen) for key in stage_variables])
        remaining = deadline - monotonic()
        if remaining <= 0:
            warnings.append("达到时间上限，保留前一阶段可行方案")
            break
        stage_model.SetTimeLimit(max(1, int(remaining * 1000)))
        params.SetDoubleParam(params.RELATIVE_MIP_GAP, config.get("mip_gap", 0.005) if name == "distance" else 0)
        solve_started = perf_counter()
        status = stage_model.Solve(params)
        stage_seconds = perf_counter() - solve_started
        if status not in (model.OPTIMAL, model.FEASIBLE):
            if stages:
                warnings.append("后续阶段未找到可行解，保留前一阶段方案")
                break
            raise RuntimeError(f"OR-Tools未找到可行解，状态={status}")
        selected = [key for key, var in stage_variables.items() if var.solution_value() > 0.5]
        value = stage_model.Objective().Value()
        bound = stage_model.Objective().BestBound()
        if threads > 1:
            del stage_variables, stage_model
        gap = abs(value - bound) / max(abs(value), 1e-10)
        stages.append(dict(name=name, status=status, objective=value, best_bound=bound, mip_gap=gap, solve_time_s=stage_seconds,
                           proven_optimal=status == model.OPTIMAL and gap <= 1e-8))
        if status != model.OPTIMAL or gap > 1e-8:
            warnings.append(f"{name}阶段未证明最优，返回当前可行方案")
            break
        if name != "distance":
            # 把已证明最优的本阶段目标作为后续硬约束，保护高优先级目标。
            # 箱数为小数时浮点等式可能因容差不可行；按方向留极小余量固定前一阶段目标。
            tolerance = 1e-6 * max(1, abs(value))
            model.Add(objective >= value - tolerance if name in {"quantity", "subbox", "append"} else objective <= value + tolerance)
    if not stages:
        raise TimeoutError("入库建模达到时间上限，未生成可行方案")
    result = build_result(inventory, layout, original_groups, occupied, allow_mix,
                          expand_selection(selected, groups), stages, warnings, started, "OR-Tools")
    result["model_stats"] = model_statistics(original_groups, groups, x, config.get("aggregate_full", False))
    result["solver_method"] = "scip"
    return result
