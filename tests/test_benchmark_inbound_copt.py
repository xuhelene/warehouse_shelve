from copy import deepcopy
import json
from pathlib import Path

import pytest

from solvers.warehouse_inbound_runtime import optimized_config
from tests.test_inbound_copt import engine
from tools import benchmark_inbound_copt as benchmark
from tools.compare_inbound_solvers import main as compare_main
from tools.generate_inbound_test_data import scenarios
from tools.inbound_borrowing_cases import configure
from core.warehouse_layout import WarehouseLayout


def test_target_counts_keep_failures_partial_and_unproven_separate():
    base = dict(passed=True, status="feasible", optimality="optimal", seconds=4, environment_reused=True,
                assigned_boxes="40", unassigned_boxes="0")
    rows = [dict(base, environment_reused=False), dict(base, seconds=6),
            dict(base, optimality="not_proven"), dict(base, status="partial"),
            dict(passed=False, seconds=.1), dict(passed=False, error="invalid input")]
    result = benchmark.target_summary(rows, 5)
    assert (result["runs"], result["passed"], result["failed"], result["untimed_failures"]) == (6, 4, 2, 1)
    assert result["complete_within_target"] == 2 and result["complete_runs"] == 3
    assert result["optimal_complete_within_target"] == 1
    assert result["partial_runs"] == result["not_proven_runs"] == 1
    assert result["all_timed_calls"]["samples"] == 5
    assert result["cold_passed_calls"]["samples"] == 1
    assert result["warm_passed_calls"]["samples"] == 3
    assert result["passed_calls"]["p95_s"] == 6
    assert benchmark.target_summary([], 5)["complete_target_rate"] is None


def test_optimized_profile_runs_repeats_and_saves_details(tmp_path, monkeypatch, engine):
    # 仅在自动测试中替换 COPT 引擎；交付入口始终使用真实 coptpy。
    case = deepcopy(scenarios()[0])
    source = tmp_path / "case.json"
    source.write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "performance"

    def execute(command, log):
        log.write_text("test engine", encoding="utf-8")
        return compare_main(command[4:])

    monkeypatch.setattr(benchmark, "execute", execute)
    assert benchmark.main(["--suite", "scenarios", "--input", str(source), "--output", str(output)]) == 0
    report = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert report["config"]["time_limit_s"] == 10 and report["config"]["threads"] == 8
    assert report["overall"]["runs"] == 6 and report["target_s"] == 5
    config = json.loads((output / "scenarios_borrowing_all/environment.json").read_text(encoding="utf-8"))["config"]
    expected = optimized_config(report["config"])
    assert all(config[k] == v for k, v in expected.items())
    rows = json.loads((output / "scenarios_borrowing_all/runs.json").read_text(encoding="utf-8"))
    assert [r["environment_reused"] for r in rows] == [False, True, True]
    assert all(r["passed"] and r["copt_objectives_actual"] == "combined" for r in rows)
    assert all(r["copt_read_mode"] == "bulk" for r in rows)
    assert (output / "scenarios_borrowing_all/comparison.csv").exists()
    assert len(list(output.glob("scenarios_borrowing_all/000/*/result.json"))) == 3
    assert set(report["by_borrowing"]) == {"off", "all"}
    assert report["by_borrowing"]["off"]["runs"] == report["by_borrowing"]["all"]["runs"] == 3
    assert all(r["borrowed_candidate_count"] > 0 and r["borrowed_used_slots"] == 0 for r in rows)
    assert (output / "summary.csv").exists()


def test_daily_still_runs_after_scenario_setup_failure(tmp_path, monkeypatch):
    commands = []
    def execute(command, log):
        commands.append(command)
        log.write_text("input error", encoding="utf-8")
        return 2
    monkeypatch.setattr(benchmark, "execute", execute)
    output = tmp_path / "failed"
    assert benchmark.main(["--output", str(output), "--start-date", "2026-09-01", "--end-date", "2026-10-09"]) == 1
    assert len(commands) == 4
    daily = commands[2]
    assert Path(daily[daily.index("--data-dir") + 1]).name == "武汉联众_20260901-20261009_每日库存与订单"
    assert daily[daily.index("--start-date") + 1] == "2026-09-01"
    report = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert set(report["suites"]) == {"scenarios_borrowing_off", "scenarios_borrowing_all", "daily_borrowing_off", "daily_borrowing_all"}
    assert all(s["returncode"] == 2 and s["runs"] == 0 for s in report["suites"].values())


@pytest.mark.parametrize("arguments", [["--time-limit", "0"], ["--threads", "0"], ["--repeats", "0"],
                                      ["--target-seconds", "nan"], ["--mip-gap", "2"]])
def test_invalid_parameters_do_not_launch_solver(arguments, tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "execute", lambda *a: pytest.fail("invalid arguments launched COPT"))
    with pytest.raises(SystemExit) as exc:
        benchmark.main(arguments + ["--output", str(tmp_path / "invalid")])
    assert exc.value.code == 2
    assert not (tmp_path / "invalid").exists()


@pytest.mark.parametrize("mode", ["off", "all"])
def test_other_project_stock_blocks_borrowing_and_original_stock_is_preserved(mode, monkeypatch, engine, tmp_path):
    from tools.compare_inbound_solvers import run
    from modules.slotting.inbound_objectives import ExactDistanceCache
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    case = deepcopy(scenarios()[0])
    case.pop("slots")
    own, other = "老窖城配项目", "泸州荆楚项目"
    order = dict(case["orders"][0], warehouse_code="WH01", project_name=own)
    foreign = dict(order, project_name=other, slot_id="C16-1-5", base_quantity="40")
    case.update(orders=[order], inventory=[foreign], grades=[])
    original = deepcopy(case)
    layout = WarehouseLayout()
    stock, other_stock, info = configure(case, layout, mode)
    assert stock == [] and other_stock == [foreign]
    assert "C16-1-5" not in layout.inbound_allowed
    assert bool(layout.borrowed_slots) == (mode == "all")
    config = optimized_config(dict(backend="copt", time_limit_s=10, threads=1, mip_gap=.005))
    result = run(case, "copt", config, tmp_path, copt_distance_cache=ExactDistanceCache(), borrowing=mode)
    assert result["passed"], result
    saved = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert foreign in saved["remaining_inventory"]
    assert all(r["slot_id"] != "C16-1-5" for r in saved["assignments"])
    assert saved["benchmark_borrowing"]["mode"] == mode
    assert case == original


def test_borrowing_cures_synthetic_shortage_without_changing_primary_slots(tmp_path, engine):
    from tools.compare_inbound_solvers import run
    from modules.slotting.inbound_objectives import ExactDistanceCache
    case = next(c for c in scenarios() if c["id"] == "no_slots")
    config = optimized_config(dict(backend="copt", time_limit_s=10, threads=1, mip_gap=.005))
    outputs = {}
    for mode in ("off", "all"):
        target = tmp_path / mode
        target.mkdir()
        outputs[mode] = run(case, "copt", config, target, copt_distance_cache=ExactDistanceCache(),
                            borrowing=mode, scenario_project="老窖城配项目")
        assert outputs[mode]["passed"], outputs[mode]
        assert outputs[mode]["primary_slot_count"] == 0
    assert outputs["off"]["status"] == "partial" and outputs["off"]["borrowed_boxes"] == "0"
    assert outputs["all"]["status"] == "feasible" and outputs["all"]["borrowed_boxes"] == "41"
    assert outputs["all"]["borrowed_used_slots"] == 2
    assert any(s["name"] == "project" for s in outputs["all"]["stages"])
