"""同数据、同时间预算、相同随机种子比较ALNS和VNS；逐次保存完整结果。"""
import argparse
from collections import defaultdict
from datetime import datetime
from fractions import Fraction as F
from functools import partial
import hashlib
import json
from itertools import permutations
from math import isfinite
from pathlib import Path
from statistics import mean, median, pstdev
from time import monotonic, perf_counter
import traceback

from apps.warehouse_data import prepare
from core.warehouse_layout import WarehouseLayout
from solvers.warehouse_outbound_heuristic import solve as shared_solve
from solvers.warehouse_outbound_vns import search as vns_search
from solvers.warehouse_outbound_alns import solve as alns_solve
from tools.benchmark_outbound_routes import SAMPLES
from tools.compare_outbound_vns import selected
from tools.generate_outbound_test_data import row


def validate(result, stock, orders, caps, layout):
    """每次试验核对精确数量、货主、载货量、路线连续性及距离。"""
    taken, fulfilled, requested = defaultdict(F), defaultdict(F), defaultdict(F)
    for row in orders:
        requested[row["order_no"], row["owner_code"], row["sku_id"]] += F(row["base_quantity"])
    for row in result["picks"]:
        source = stock[row["inventory_index"]]
        assert all(row[k] == source[k] for k in ("owner_code", "sku_id", "slot_id", "timestamp"))
        assert row["base_quantity"] > 0
        taken[row["inventory_index"]] += F(row["base_quantity"])
        fulfilled[row["order_no"], row["owner_code"], row["sku_id"]] += F(row["base_quantity"])
    for row in result["shortages"]:
        fulfilled[row["order_no"], row["owner_code"], row["sku_code"]] += F(row["shortage_quantity"])
    assert {k: v for k, v in requested.items() if v} == {k: v for k, v in fulfilled.items() if v}
    for i, (before, after) in enumerate(zip(stock, result["remaining_inventory"])):
        assert F(before["base_quantity"]) - taken[i] == F(after["base_quantity"]) >= 0
        assert taken[i] <= F(before.get("available_base", 0))
    for i, trip in enumerate(result["trips"], 1):
        assert trip["legs"][0]["start"] == "STAGING" and trip["legs"][-1]["end"] == "STAGING"
        load, limit, current = F(0), None, "STAGING"
        details = iter(r for r in result["picks"] if r["trip"] == i)
        for leg in trip["legs"]:
            assert leg["owner_code"] == trip["owner_code"] and leg["start"] == current
            assert abs(leg["distance"] - layout.leg(current, leg["end"])["distance"]) < 1e-9
            if leg["action"] == "pick":
                row = next(details)
                assert row["slot_id"] == leg["end"]
                cap = F(caps[row["owner_code"], row["sku_id"]])
                limit = cap if limit is None else min(limit, cap)
                load += F(row["base_quantity"]) / F(row["conversion_ratio"])
                assert load <= limit
            else:
                assert leg["action"] == "unload" and leg["load_after"] == 0
            current = leg["end"]
    assert abs(result["total_distance"] - sum(l["distance"] for l in result["legs"])) < 1e-8


def run_case(case, algorithm, seed, budget):
    layout = WarehouseLayout(case.get("layer_weight", 1))
    stock, orders, caps = prepare(case["inventory"], case["orders"], case["specs"], layout, "picking_path")
    started = perf_counter()
    deadline = monotonic() + budget
    if algorithm == "ALNS":
        result = alns_solve(stock, orders, caps, layout, case["storeBatchFlag"], deadline, seed=seed)
    else:
        result = shared_solve(stock, orders, caps, layout, case["storeBatchFlag"], deadline,
                              search_method=partial(vns_search, seed=seed))
    elapsed = perf_counter() - started
    record = dict(algorithm=algorithm, seed=seed, seconds=elapsed, distance=result["total_distance"],
                trips=len(result["trips"]), time_limit_reached=result["search"]["time_limit_reached"],
                evaluations=result["search"]["evaluations"], status=result["status"], valid=True, result=result)
    try:
        validate(result, stock, orders, caps, layout)
    except AssertionError:
        record.update(valid=False, validation_error=traceback.format_exc())
    return record


def summarize(cases):
    summary = {}
    for suite in dict.fromkeys(case["suite"] for case in cases):
        sample = [case for case in cases if case["suite"] == suite]
        means = [{name: mean(r["distance"] for r in case["runs"] if r["algorithm"] == name) for name in ("VNS", "ALNS")}
                 for case in sample]
        section = dict(cases=len(sample), alns_better=sum(r["ALNS"] < r["VNS"] - 1e-9 for r in means),
                       equal=sum(abs(r["ALNS"] - r["VNS"]) <= 1e-9 for r in means),
                       alns_worse=sum(r["ALNS"] > r["VNS"] + 1e-9 for r in means))
        for name in ("VNS", "ALNS"):
            runs = [r for case in sample for r in case["runs"] if r["algorithm"] == name]
            times = sorted(r["seconds"] for r in runs)
            deviations = [pstdev(r["distance"] for r in case["runs"] if r["algorithm"] == name) for case in sample]
            spreads = [max(r["distance"] for r in case["runs"] if r["algorithm"] == name)
                       - min(r["distance"] for r in case["runs"] if r["algorithm"] == name) for case in sample]
            section[name] = dict(runs=len(runs), sum_case_mean_distance=sum(r[name] for r in means),
                                 mean_seconds=mean(times), median_seconds=median(times), p95_seconds=times[max(0, (95 * len(times) + 99) // 100 - 1)],
                                 max_seconds=max(times), mean_trips=mean(r["trips"] for r in runs),
                                 time_limit_runs=sum(r["time_limit_reached"] for r in runs),
                                 valid_runs=sum(r["valid"] for r in runs), mean_evaluations=mean(r["evaluations"] for r in runs),
                                 mean_within_case_distance_std=mean(deviations), max_within_case_distance_spread=max(spreads))
            if suite == "quality":
                section[name]["optimal_runs"] = sum(abs(r["distance"] - case["optimal_distance"]) < 1e-9
                                                     for case in sample for r in case["runs"] if r["algorithm"] == name)
        summary[suite] = section
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--time-limit", type=float, default=10)
    parser.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    args = parser.parse_args()
    if not isfinite(args.time_limit) or args.time_limit <= 0 or not args.seeds or len(set(args.seeds)) != len(args.seeds):
        parser.error("时间限制须为正数，随机种子不可重复")
    root = Path(__file__).resolve().parents[1]
    folder = root / "results/testing/alns_comparison" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    folder.mkdir(parents=True)
    paths = ["data/testing/outbound_requirement_cases.json", "data/testing/outbound_distribution_cases.json"]
    cases = [case for path in paths for case in json.loads((root / path).read_text(encoding="utf-8"))]
    for i, slots in enumerate(SAMPLES):
        layout = WarehouseLayout()
        def exact_distance(sequence):
            points = ["STAGING", *sequence, "STAGING"]
            return sum(layout.leg(a, b)["distance"] for a, b in zip(points, points[1:]))
        optimum = min(exact_distance(sequence) for sequence in permutations(slots))
        cases.append(dict(id=f"exact_route_{i + 1:02}", suite="quality", optimal_distance=optimum,
                          inventory=[row(qty=1, slot=s) for s in slots], orders=[row(qty=len(slots))],
                          specs=[dict(编码="A", 所属客户="O", 托含量="40", 主单位="瓶", 转换前单位1="瓶", 转换比="1", 转换后单位1="箱")],
                          storeBatchFlag=1))
    sources = paths + ["solvers/warehouse_outbound_alns.py", "solvers/warehouse_outbound_vns.py", "solvers/warehouse_outbound_heuristic.py",
                       "core/warehouse_layout.py", "apps/warehouse_data.py", "tools/compare_outbound_alns.py", "tools/benchmark_outbound_routes.py"]
    manifest = dict(time_limit_s=args.time_limit, seeds=args.seeds, cases=len(cases),
                    hashes={p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in sources})
    (folder / "experiment.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    rows = []
    for index, case in enumerate(cases):
        if index % 50 == 0 or case.get("suite") == "multi_sku_multi_pallet":
            print(f"Comparing {index + 1}/{len(cases)}: {case['id']}", flush=True)
        target = folder / case["id"]
        target.mkdir()
        (target / "input.json").write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
        records = []
        for seed in args.seeds:
            pair = {}
            for algorithm in (("VNS", "ALNS") if (index + seed) % 2 == 0 else ("ALNS", "VNS")):
                record = run_case(case, algorithm, seed, args.time_limit)
                pair[algorithm] = record["result"]
                filename = f"{algorithm}_seed{seed}.json"
                (target / filename).write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                assert record["valid"], f"数量/容量验证失败，完整结果已保存：{target / filename}"
                records.append({k: v for k, v in record.items() if k != "result"} | {"file": f"{case['id']}/{filename}"})
            assert selected(pair["VNS"]) == selected(pair["ALNS"]), case["id"]
            assert pair["VNS"]["shortages"] == pair["ALNS"]["shortages"], case["id"]
            assert pair["VNS"]["remaining_inventory"] == pair["ALNS"]["remaining_inventory"], case["id"]
        rows.append(dict(id=case["id"], suite=case.get("suite", "business"), optimal_distance=case.get("optimal_distance"), runs=records))
    report = dict(manifest, summary=summarize(rows), results=rows)
    (folder / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(folder)


if __name__ == "__main__":
    main()
