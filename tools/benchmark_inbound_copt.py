"""一键测试当前优化版 COPT 入库：需求场景及武汉联众每日独立快照。"""
import argparse
import csv
from datetime import date, datetime
from decimal import Decimal
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter

from core.algorithm_settings import SolverSettings


ROOT = Path(__file__).resolve().parents[1]


def statistics(values):
    values = sorted(values)
    return dict(samples=len(values), mean_s=sum(values) / len(values) if values else None,
                median_s=median(values) if values else None,
                p95_s=values[math.ceil(.95 * len(values)) - 1] if values else None,
                max_s=max(values) if values else None)


def target_summary(rows, target):
    passed = [r for r in rows if r["passed"]]
    complete = [r for r in passed if r["status"] == "feasible"]
    hits = [r for r in complete if r["seconds"] <= target]
    return dict(runs=len(rows), passed=len(passed), failed=len(rows) - len(passed),
                untimed_failures=sum(not r["passed"] and "seconds" not in r for r in rows),
                partial_runs=sum(r["status"] == "partial" for r in passed),
                not_proven_runs=sum(r["optimality"] != "optimal" for r in passed),
                target_s=target, complete_runs=len(complete), complete_within_target=len(hits),
                complete_target_rate=len(hits) / len(complete) if complete else None,
                optimal_complete_within_target=sum(r["optimality"] == "optimal" for r in hits),
                assigned_boxes=str(sum((Decimal(r["assigned_boxes"]) for r in passed), Decimal(0))),
                unassigned_boxes=str(sum((Decimal(r["unassigned_boxes"]) for r in passed), Decimal(0))),
                borrowed_boxes=str(sum((Decimal(r.get("borrowed_boxes", "0")) for r in passed), Decimal(0))),
                sum_borrowed_used_slots=sum(r.get("borrowed_used_slots", 0) for r in passed),
                all_timed_calls=statistics([r["seconds"] for r in rows if "seconds" in r]),
                passed_calls=statistics([r["seconds"] for r in passed]),
                cold_passed_calls=statistics([r["seconds"] for r in passed if not r.get("environment_reused")]),
                warm_passed_calls=statistics([r["seconds"] for r in passed if r.get("environment_reused")]))


def execute(command, log_path):
    """保留包含原生 COPT 输出的完整日志，控制台仅显示逐例进度。"""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        try:
            for line in process.stdout:
                log.write(line)
                log.flush()
                if line.startswith(("PASS ", "FAIL ", "Results:")):
                    print(line, end="", flush=True)
            return process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
            process.stdout.close()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def save_summary(folder, report):
    save(folder / "summary.json", report)
    rows = []
    for name, values in report["suites"].items():
        row = dict(batch=name, **{k: v for k, v in values.items() if not isinstance(v, (dict, list))})
        for group in ("passed_calls", "cold_passed_calls", "warm_passed_calls", "all_timed_calls"):
            row.update({f"{group}_{k}": v for k, v in values[group].items()})
        rows.append(row)
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with (folder / "summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("all", "scenarios", "daily"), default="all")
    parser.add_argument("--borrowing", choices=("both", "off", "all"), default="both")
    parser.add_argument("--scenario-project", default="老窖城配项目", help="合成场景的货位项目；不修改其货主、SKU 等字段")
    parser.add_argument("--input", type=Path, help="替换内置需求场景的 JSON 文件")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/武汉联众_20260901-20261009_每日库存与订单")
    parser.add_argument("--specs", type=Path, default=ROOT / "data/sku.xlsx")
    parser.add_argument("--start-date", type=date.fromisoformat)
    parser.add_argument("--end-date", type=date.fromisoformat)
    parser.add_argument("--time-limit", type=float, default=10)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--mip-gap", type=float, default=.005)
    parser.add_argument("--target-seconds", type=float, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        config = SolverSettings(backend="copt", time_limit_s=args.time_limit, threads=args.threads,
                                mip_gap=args.mip_gap).model_dump()
        if args.repeats < 1 or not math.isfinite(args.target_seconds) or args.target_seconds <= 0:
            raise ValueError("repeats 和 target-seconds 必须大于 0，目标时间须为有限值")
        if args.start_date and args.end_date and args.start_date > args.end_date:
            raise ValueError("开始日期不能晚于结束日期")
        # 所有用户指定路径在调用方目录解析；子进程固定在项目目录运行。
        args.data_dir, args.specs = args.data_dir.resolve(), args.specs.resolve()
        if args.input:
            args.input = args.input.resolve()
        folder = (args.output or ROOT / "results/testing" / datetime.now().strftime("copt_performance_%Y%m%d_%H%M%S_%f")).resolve()
        folder.mkdir(parents=True, exist_ok=False)
    except (ValueError, OSError) as error:
        parser.error(str(error))

    common = [sys.executable, "-u", "-m", "tools.compare_inbound_solvers", "--backends", "copt",
              "--model-variant", "aggregate", "--copt-env", "reuse", "--copt-read", "bulk",
              "--copt-objectives", "combined", "--copt-distance-cache", "batch",
              "--time-limit", str(args.time_limit), "--threads", str(args.threads),
              "--mip-gap", str(args.mip_gap), "--repeats", str(args.repeats)]
    report = dict(config=config, repeats=args.repeats, target_s=args.target_seconds,
                  timing_scope="COPT call including environment/model/read/cleanup; excludes input preparation and file IO",
                  profile=dict(aggregate_full=True, copt_env="reuse", copt_read="bulk",
                               copt_objectives="combined", copt_distance_cache="batch"),
                  borrowing_policy="all empty normal slots of other projects in same warehouse",
                  scenario_project=args.scenario_project, suites={})
    all_rows = []
    started = perf_counter()
    print(f"Results: {folder}\nCOPT: {args.time_limit}s, threads={args.threads}, repeats={args.repeats}; target={args.target_seconds}s", flush=True)
    jobs = [(suite, mode) for suite in ("scenarios", "daily") for mode in ("off", "all")
            if args.suite in ("all", suite) and args.borrowing in ("both", mode)]
    for suite, mode in jobs:
        name = f"{suite}_borrowing_{mode}"
        command = common + ["--output", str(folder / name), "--borrowing", mode,
                            "--scenario-project", args.scenario_project]
        if suite == "scenarios":
            if args.input:
                command += ["--input", str(args.input)]
        else:
            command += ["--data-dir", str(args.data_dir), "--specs", str(args.specs)]
            for date_field in ("start_date", "end_date"):
                if getattr(args, date_field):
                    command += ["--" + date_field.replace("_", "-"), str(getattr(args, date_field))]
        log = folder / f"{name}.log"
        print(f"Running {name}; log: {log}", flush=True)
        tick = perf_counter()
        try:
            code = execute(command, log)
            error = None
        except OSError as exc:
            code, error = 2, str(exc)
        wall = perf_counter() - tick
        runs_path = folder / name / "runs.json"
        rows = json.loads(runs_path.read_text(encoding="utf-8")) if runs_path.exists() else []
        for row in rows:
            row.update(suite=suite, borrowing=mode)
        values = target_summary(rows, args.target_seconds)
        values.update(returncode=code, suite=suite, borrowing=mode, suite_wall_s=wall, command=command, log=str(log))
        if error:
            values["error"] = error
        report["suites"][name] = values
        all_rows.extend(rows)
        report["overall"] = target_summary(all_rows, args.target_seconds)
        report["by_borrowing"] = {m: target_summary([r for r in all_rows if r["borrowing"] == m], args.target_seconds)
                                  for m in dict.fromkeys(job[1] for job in jobs)}
        report["wall_s"] = perf_counter() - started
        save_summary(folder, report)
        print(f"{name}: passed={values['passed']}/{values['runs']}, partial={values['partial_runs']}, "
              f"complete <= {args.target_seconds}s: {values['complete_within_target']}/{values['complete_runs']}; exit={code}", flush=True)
        if code:
            print(f"Check log: {log}", flush=True)
    print(f"Summary: {folder / 'summary.json'}", flush=True)
    return int(any(s["returncode"] or not s["runs"] for s in report["suites"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
