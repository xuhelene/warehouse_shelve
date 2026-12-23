"""COPT 出库一键性能测试：合成场景和每日快照，分别比较按单与按波次。"""
import argparse
from copy import deepcopy
import csv
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction as F
from importlib.metadata import PackageNotFoundError, version
import json
import math
import os
from pathlib import Path
import platform
import sys
from time import perf_counter

from core.algorithm_settings import SolverSettings
from solvers.warehouse_inbound_copt import CoptEnvironmentSession
from solvers import warehouse_outbound_copt as backend
from modules.picking_path.outbound_model import CAPACITY_CUT_LIMIT
from tools.benchmark_inbound_copt import execute, statistics
from tools.outbound_customer_cases import load_cases, prepare_case
from tools.outbound_benchmark_validation import validate


ROOT = Path(__file__).resolve().parents[1]


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def table(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k, v in r.items() if not isinstance(v, (dict, list))))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def boxes(rows, quantity="base_quantity", sku="sku_id", ratios=None):
    value = sum((F(r[quantity]) / F(ratios[r["owner_code"], r[sku]] if ratios else r["conversion_ratio"]) for r in rows), F(0))
    return str(Decimal(value.numerator) / Decimal(value.denominator))


def run(case, flag, config, target, session):
    metrics = dict(passed=False, accepted=False, storeBatchFlag=flag, environment_reused=session.env is not None)
    result = None
    try:
        if flag == 0 and case.get("storeBatchFlag") == 1 and case.get("suite") != "daily":
            owners = {}
            for order in case.get("orders", []):
                owners.setdefault(order["order_no"], set()).add(order["owner_code"])
            if any(len(values) > 1 for values in owners.values()):
                metrics.update(skipped=True, skip_reason="原波次场景含同单号跨货主，按单模式不适用")
                save(target / "result.json", dict(status="not_applicable", message=metrics["skip_reason"]))
                return metrics
        tick = perf_counter()
        stock, orders, caps, layout, other = prepare_case(case)
        metrics.update(prepare_s=perf_counter() - tick, inventory_rows=len(stock), order_rows=len(orders),
                       order_count=len({r["order_no"] for r in orders}), sku_count=len({(r["owner_code"], r["sku_id"]) for r in orders}))
        original = deepcopy((stock, orders, caps))
        tick = perf_counter()
        try:
            result = backend.solve(stock, orders, caps, layout, flag, config, session=session)
        except Exception:
            session.invalidate()
            raise
        finally:
            metrics["seconds"] = perf_counter() - tick
        tick = perf_counter()
        if original != (stock, orders, caps):
            raise ValueError("算法修改了输入快照")
        validate(stock, orders, caps, layout, flag, result)
        metrics["validation_s"] = perf_counter() - tick
        stages = result["solver_stages"]
        copt = backend.load_copt()[1]
        fallback = sum(bool(s.get("used_baseline")) for s in stages)
        proven = sum(s["status"] == copt.OPTIMAL and s.get("mip_gap", 1) <= 1e-8
                     and not s.get("used_baseline") for s in stages)
        ratios = {(r["owner_code"], r["sku_id"]): r["conversion_ratio"] for r in orders}
        classification = ("not_required" if not stages else "fallback" if fallback else
                          "submodels_optimal" if proven == len(stages) else "not_proven")
        metrics.update(passed=True, accepted=not fallback, status=result["status"],
                       model_variant=result["model_variant"],
                       max_task_nodes=max((s.get("pick_nodes", 0) for s in stages), default=0),
                       max_task_arcs=max((s.get("binary_arcs", 0) for s in stages), default=0),
                       capacity_cuts=sum(s.get("capacity_cuts", 0) for s in stages),
                       minimum_capacity_cuts=sum(s.get("minimum_capacity_cuts", 0) for s in stages),
                       modeling_s=sum(s.get("modeling_s", 0) for s in stages),
                       optimizer_s=sum(s.get("optimizer_s", 0) for s in stages),
                       model_release_s=sum(s.get("model_release_s", 0) for s in stages),
                       distance=result["total_distance"], initial_distance=result["search"]["initial_distance"],
                       distance_saved=result["search"]["initial_distance"] - result["total_distance"],
                       trips=len(result["trips"]), pick_rows=len(result["picks"]),
                       visited_slots=len({r["slot_id"] for r in result["picks"]}),
                       fulfilled_boxes=boxes(result["picks"]),
                       shortage_boxes=boxes(result["shortages"], "shortage_quantity", "sku_code", ratios),
                       shortage_rows=len(result["shortages"]), optimization=classification,
                       model_stages=len(stages), proven_stages=proven, fallback_stages=fallback,
                       route_partition_stages=sum(s.get("model_type") == "route_partition" for s in stages),
                       route_partition_fallbacks=sum("route_partition_fallback" in s for s in stages),
                       timeout=bool(result["search"]["time_limit_reached"]), stages=stages)
        result["benchmark"] = dict(project_name=case.get("project_name"), storeBatchFlag=flag,
                                   optimization=classification, environment_reused=metrics["environment_reused"])
        result["remaining_inventory"].extend(deepcopy(other))
    except Exception as error:
        metrics["error"] = f"{type(error).__name__}: {error}"
    save(target / "result.json", result if result is not None else dict(status="failed", message=metrics.get("error")))
    return metrics


def summarize(rows, target):
    requested = len(rows)
    rows = [r for r in rows if not r.get("skipped")]
    passed = [r for r in rows if r["passed"]]
    accepted = [r for r in passed if r["accepted"]]
    complete = [r for r in accepted if r["status"] == "feasible"]
    return dict(requested_runs=requested, skipped_runs=requested - len(rows), runs=len(rows), business_passed=len(passed), failed=len(rows) - len(passed),
                accepted=len(accepted), partial_runs=sum(r["status"] == "partial" for r in passed),
                fallback_runs=sum(r["fallback_stages"] > 0 for r in passed),
                timeout_runs=sum(r["timeout"] for r in passed),
                submodels_optimal_runs=sum(r["optimization"] == "submodels_optimal" for r in passed),
                no_model_runs=sum(r["optimization"] == "not_required" for r in passed),
                not_proven_runs=sum(r["optimization"] == "not_proven" for r in passed),
                target_s=target, complete_accepted_runs=len(complete),
                business_within_target=sum(r["seconds"] <= target for r in passed),
                business_over_target=sum(r["seconds"] > target for r in passed),
                complete_copt_within_target=sum(r["seconds"] <= target for r in complete),
                accepted_within_target=sum(r["seconds"] <= target for r in accepted),
                accepted_calls=statistics([r["seconds"] for r in accepted]),
                all_timed_calls=statistics([r["seconds"] for r in rows if "seconds" in r]),
                cold_accepted_calls=statistics([r["seconds"] for r in accepted if not r["environment_reused"]]),
                warm_accepted_calls=statistics([r["seconds"] for r in accepted if r["environment_reused"]]),
                mean_modeling_s=sum(r["modeling_s"] for r in passed) / len(passed) if passed else None,
                mean_optimizer_s=sum(r["optimizer_s"] for r in passed) / len(passed) if passed else None,
                sum_capacity_cuts=sum(r["capacity_cuts"] for r in passed),
                sum_minimum_capacity_cuts=sum(r.get("minimum_capacity_cuts", 0) for r in passed),
                sum_distance=sum(r["distance"] for r in passed), sum_trips=sum(r["trips"] for r in passed),
                sum_fulfilled_boxes=str(sum((Decimal(r["fulfilled_boxes"]) for r in passed), Decimal(0))),
                sum_shortage_boxes=str(sum((Decimal(r["shortage_boxes"]) for r in passed), Decimal(0))))


def worker(args, config):
    folder = args.output
    folder.mkdir(parents=True, exist_ok=False)
    rows, errors = [], []
    session = CoptEnvironmentSession()
    try:
        if args.suite == "daily":
            start = min(args.dates) if args.dates else args.start_date
            end = max(args.dates) if args.dates else args.end_date
            cases, dataset = load_cases(args.data_dir, args.specs, start, end)
            if args.dates:
                selected = {str(day) for day in args.dates}
                missing = selected - {d["date"] for d in dataset["dates"]}
                if missing:
                    raise ValueError("所选日期缺少出库订单文件：" + ", ".join(sorted(missing)))
                cases = [c for c in cases if c["date"] in selected]
                dataset.update(selected_dates=sorted(selected), dates=[d for d in dataset["dates"] if d["date"] in selected])
            save(folder / "dataset_report.json", dataset)
        else:
            sources = ([args.input] if args.input else [ROOT / f"data/testing/outbound_{kind}_cases.json"
                       for kind in ("requirement", "distribution") if args.scenarios in ("all", kind)])
            cases = []
            for source in sources:
                value = json.loads(source.read_text(encoding="utf-8-sig"))
                value = [value] if isinstance(value, dict) else value
                if not isinstance(value, list) or any(not isinstance(c, dict) for c in value):
                    raise ValueError(f"场景必须为对象或对象数组：{source}")
                cases.extend(value)
        if not cases:
            raise ValueError("没有可运行的场景")
        packages = {}
        for package in ("coptpy", "pandas", "numpy", "pydantic"):
            try:
                packages[package] = version(package)
            except PackageNotFoundError:
                packages[package] = None
        save(folder / "environment.json", dict(python=platform.python_version(), system=platform.platform(),
             machine=platform.machine(), processor=platform.processor(), logical_cpus=os.cpu_count(),
             packages=packages, config=config, mode=args.mode, repeats=args.repeats, copt_env="reuse",
             model_variant=args.model_variant, capacity_cut_limit=CAPACITY_CUT_LIMIT,
             timing_scope="backend call; excludes preparation, validation and file IO",
             optimality_scope="COPT routing submodels only; FIFO and full-pallet policy fixed"))
        flag = int(args.mode == "wave")
        print(f"Running {len(cases)} cases x {args.repeats} repeats; mode={args.mode}", flush=True)
        for index, case in enumerate(cases):
            parent = folder / f"{index:03d}"
            parent.mkdir()
            save(parent / "input.json", dict(case, benchmark_storeBatchFlag=flag))
            for repeat in range(1, args.repeats + 1):
                target = parent / f"{repeat:02d}_copt"
                target.mkdir()
                values = run(case, flag, config, target, session)
                values.update(id=case.get("id", str(index)), case_index=index, repeat=repeat,
                              suite=case.get("suite", "requirements"), mode=args.mode, date=case.get("date"))
                save(target / "metrics.json", values)
                rows.append(values)
                save(folder / "runs.json", rows)
                label = "SKIP" if values.get("skipped") else "PASS" if values["accepted"] else "FAIL"
                print(f"{label} {values['id']} #{repeat} {args.mode}: "
                      f"{values.get('seconds', 0):.4f}s distance={values.get('distance', '-')} "
                      f"optimization={values.get('optimization', '-')} {values.get('error', '')}", flush=True)
    except Exception as error:
        errors.append(f"{type(error).__name__}: {error}")
    finally:
        tick = perf_counter()
        try:
            session.close()
        except Exception as error:
            errors.append(f"环境关闭失败：{error}")
        close_s = perf_counter() - tick
        lifecycle = dict(session.stats, final_close_s=close_s)
        timed = [r["seconds"] for r in rows if "seconds" in r]
        lifecycle.update(sum_call_s=sum(timed), amortized_s=(sum(timed) + close_s) / len(timed) if timed else None)
        save(folder / "copt_environment.json", lifecycle)
        summary = summarize(rows, args.target_seconds)
        summary.update(errors=errors, cleanup_errors=lifecycle["cleanup_errors"], model_variant=args.model_variant,
                       by_source={s: summarize([r for r in rows if r["suite"] == s], args.target_seconds)
                                  for s in dict.fromkeys(r["suite"] for r in rows)})
        save(folder / "summary.json", summary)
        table(folder / "comparison.csv", rows)
    print(f"Results: {folder}", flush=True)
    return int(not summary["runs"] or bool(errors) or bool(lifecycle["cleanup_errors"])
               or any(not r["accepted"] for r in rows if not r.get("skipped")))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("all", "scenarios", "daily"), default="all")
    parser.add_argument("--mode", choices=("both", "order", "wave"), default="both")
    parser.add_argument("--model-variant", choices=("baseline", "capacity_cuts", "minimum_capacity", "route_partition", "both",
                                                      "capacity_compare", "partition_compare"),
                        default="minimum_capacity",
                        help="both比较原模型/第一轮；capacity_compare比较第一轮/最小容量推论；partition_compare比较最小容量推论/路线划分")
    parser.add_argument("--scenarios", choices=("all", "requirement", "distribution"), default="all")
    parser.add_argument("--input", type=Path, help="替换合成场景的 JSON 对象或对象数组")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/武汉联众_20260901-20261009_每日库存与订单")
    parser.add_argument("--specs", type=Path, default=ROOT / "data/sku.xlsx")
    parser.add_argument("--start-date", type=date.fromisoformat)
    parser.add_argument("--end-date", type=date.fromisoformat)
    parser.add_argument("--dates", type=date.fromisoformat, nargs="+", help="只测指定日期；不能与起止日期同时使用")
    parser.add_argument("--time-limit", type=float, default=10)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--target-seconds", type=float, default=5)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        config = SolverSettings(backend="copt", time_limit_s=args.time_limit, threads=args.threads, mip_gap=0).model_dump()
        if args.repeats < 1 or not math.isfinite(args.target_seconds) or args.target_seconds <= 0:
            raise ValueError("重复次数和目标秒数必须为正，目标秒数须为有限值")
        if args.start_date and args.end_date and args.start_date > args.end_date:
            raise ValueError("开始日期不能晚于结束日期")
        if args.dates and (args.start_date or args.end_date):
            raise ValueError("dates 不能与 start-date/end-date 同时使用")
        if args.worker and (args.mode == "both" or args.suite == "all" or args.model_variant in ("both", "capacity_compare", "partition_compare") or args.output is None):
            raise ValueError("worker 必须指定单一 suite/mode/model-variant 和 output")
        for field in ("input", "data_dir", "specs", "output"):
            if getattr(args, field):
                setattr(args, field, getattr(args, field).resolve())
    except ValueError as error:
        parser.error(str(error))
    if args.worker:
        config["outbound_model_variant"] = args.model_variant
        return worker(args, config)
    folder = args.output or ROOT / "results/testing" / datetime.now().strftime("copt_outbound_performance_%Y%m%d_%H%M%S_%f")
    try:
        folder.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))
    variants = {"both": ("baseline", "capacity_cuts"),
                "capacity_compare": ("capacity_cuts", "minimum_capacity"),
                "partition_compare": ("minimum_capacity", "route_partition")}.get(args.model_variant, (args.model_variant,))
    report = dict(config=config, repeats=args.repeats, target_s=args.target_seconds, model_variants=variants, suites={})
    started = perf_counter()
    common = [sys.executable, "-u", "-m", "tools.benchmark_outbound_copt", "--worker", "--time-limit", str(args.time_limit),
              "--threads", str(args.threads), "--repeats", str(args.repeats), "--target-seconds", str(args.target_seconds),
              "--scenarios", args.scenarios, "--data-dir", str(args.data_dir), "--specs", str(args.specs)]
    for field in ("input", "start_date", "end_date"):
        if getattr(args, field):
            common += ["--" + field.replace("_", "-"), str(getattr(args, field))]
    if args.dates:
        common += ["--dates", *map(str, args.dates)]
    print(f"Results: {folder}", flush=True)
    jobs = [(suite, mode, variant) for suite in ("scenarios", "daily") for mode in ("order", "wave") for variant in variants
            if args.suite in ("all", suite) and args.mode in ("both", mode)]
    for suite, mode, variant in jobs:
        name = f"{suite}_{mode}" + (f"_{variant}" if len(variants) > 1 else "")
        command = common + ["--suite", suite, "--mode", mode, "--model-variant", variant, "--output", str(folder / name)]
        print(f"Running {name}; log: {folder / (name + '.log')}", flush=True)
        tick = perf_counter()
        try:
            code = execute(command, folder / (name + ".log"))
            error = None
        except OSError as exc:
            code, error = 2, str(exc)
        path = folder / name / "summary.json"
        values = json.loads(path.read_text(encoding="utf-8")) if path.exists() else dict(runs=0)
        values.update(returncode=code, model_variant=variant, suite_wall_s=perf_counter() - tick,
                      command=command, log=str(folder / (name + ".log")))
        if error:
            values["launch_error"] = error
        report["suites"][name] = values
        report["wall_s"] = perf_counter() - started
        save(folder / "summary.json", report)
        summaries = []
        for batch, value in report["suites"].items():
            row = dict(batch=batch, **value)
            for group in ("accepted_calls", "all_timed_calls", "cold_accepted_calls", "warm_accepted_calls"):
                row.update({f"{group}_{k}": v for k, v in value.get(group, {}).items()})
            summaries.append(row)
        table(folder / "summary.csv", summaries)
        print(f"{name}: accepted={values.get('accepted', 0)}/{values['runs']}; skipped={values.get('skipped_runs', 0)}; exit={code}", flush=True)
    print(f"Summary: {folder / 'summary.json'}", flush=True)
    return int(any(s["returncode"] or not s["runs"] for s in report["suites"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
