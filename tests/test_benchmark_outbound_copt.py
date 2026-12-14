from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from types import SimpleNamespace

from ortools.linear_solver import pywraplp
import pytest

from solvers import warehouse_outbound_copt as backend
from solvers.warehouse_inbound_copt import CoptEnvironmentSession
from tests.test_inbound_copt import Model
from tools import benchmark_outbound_copt as benchmark
from tools import outbound_customer_cases as customer
from tools.generate_outbound_test_data import scenarios


@pytest.fixture
def routing_engine(monkeypatch):
    class RoutingModel(Model):
        def addVar(self, vtype=None, lb=0, ub=1):
            return self.solver.BoolVar("") if vtype == "B" else self.solver.NumVar(lb, ub, "")
    constants = SimpleNamespace(BINARY="B", MINIMIZE=-1, OPTIMAL=0, TIMEOUT=8,
                                Param=SimpleNamespace(Threads="threads", RelGap="gap", TimeLimit="time"))
    monkeypatch.setattr(pywraplp.Variable, "x", property(lambda v: v.solution_value()), raising=False)
    monkeypatch.setattr(backend, "load_copt", lambda: (SimpleNamespace(quicksum=sum), constants))
    monkeypatch.setattr("solvers.warehouse_inbound_copt.create_env",
                        lambda cp: SimpleNamespace(createModel=lambda name: RoutingModel(), close=lambda: None))


@pytest.mark.parametrize("flag", [0, 1])
@pytest.mark.parametrize("variant", ["baseline", "capacity_cuts", "minimum_capacity"])
@pytest.mark.parametrize("case", scenarios(), ids=lambda c: c["id"])
def test_requirement_cases_in_both_modes(routing_engine, tmp_path, case, flag, variant):
    original = deepcopy(case)
    session = CoptEnvironmentSession()
    try:
        value = benchmark.run(case, flag, dict(backend="copt", time_limit_s=10, threads=1,
                              outbound_model_variant=variant), tmp_path, session)
    finally:
        session.close()
    if flag == 0 and case["id"] == "wave_same_order_owners_isolated":
        assert value["skipped"] and "seconds" not in value
        assert benchmark.summarize([value], 5)["failed"] == 0
    else:
        assert value["passed"], value
    assert case == original
    assert value.get("seconds", 0) >= 0
    assert (tmp_path / "result.json").exists()


def test_full_driver_reuses_environment_and_keeps_modes_separate(routing_engine, tmp_path, monkeypatch):
    case = next(c for c in scenarios() if c["id"] == "order_boundary_1")
    source = tmp_path / "input.json"
    source.write_text(json.dumps(case), encoding="utf-8")
    def execute(command, log):
        log.write_text("test engine; not a performance measurement", encoding="utf-8")
        return benchmark.main(command[4:])
    monkeypatch.setattr(benchmark, "execute", execute)
    output = tmp_path / "report"
    assert benchmark.main(["--suite", "scenarios", "--input", str(source), "--output", str(output)]) == 0
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert summary["config"]["time_limit_s"] == 10 and summary["config"]["threads"] == 8
    for mode in ("order", "wave"):
        folder = output / f"scenarios_{mode}"
        rows = json.loads((folder / "runs.json").read_text(encoding="utf-8"))
        assert len(rows) == 3 and [r["environment_reused"] for r in rows] == [False, True, True]
        assert all(r["trips"] == (2 if mode == "order" else 1) for r in rows)
        assert summary["suites"][f"scenarios_{mode}"]["complete_copt_within_target"] == 3
        assert (folder / "comparison.csv").exists()
        assert len(list(folder.glob("000/*/metrics.json"))) == 3
    assert (output / "summary.csv").exists()


def test_missing_license_is_failed_and_is_not_a_fast_success(routing_engine, monkeypatch, tmp_path):
    monkeypatch.setattr(backend, "load_copt", lambda: (_ for _ in ()).throw(RuntimeError("license unavailable")))
    session = CoptEnvironmentSession()
    value = benchmark.run(scenarios()[0], 1, dict(time_limit_s=10, threads=1), tmp_path, session)
    session.close()
    assert not value["passed"] and "license unavailable" in value["error"] and "seconds" in value
    report = benchmark.summarize([value], 5)
    assert report["accepted_within_target"] == 0 and report["failed"] == 1


@pytest.mark.parametrize("fallback", [False, True])
def test_unproven_or_fallback_route_is_not_counted_as_optimal(routing_engine, monkeypatch, tmp_path, fallback):
    original = backend.solve
    def solve(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result["solver_stages"]
        result["solver_stages"][0].update(status=8, mip_gap=.5, used_baseline=fallback)
        result["search"]["time_limit_reached"] = True
        return result
    monkeypatch.setattr(backend, "solve", solve)
    session = CoptEnvironmentSession()
    case = next(c for c in scenarios() if c["id"] == "vertical_same_column")
    value = benchmark.run(case, 1, dict(time_limit_s=10, threads=1), tmp_path, session)
    session.close()
    assert value["passed"] and value["accepted"] == (not fallback)
    report = benchmark.summarize([value], 5)
    assert report["timeout_runs"] == 1 and report["submodels_optimal_runs"] == 0
    assert report["fallback_runs"] == int(fallback)
    assert report["accepted_within_target"] == int(not fallback)


def test_daily_pairing_splits_projects_and_retains_missing_stock_error(tmp_path, monkeypatch):
    for name in ("出库订单", "库存快照"):
        (tmp_path / name).mkdir()
    for day in (1, 2, 3):
        (tmp_path / "出库订单" / f"orders_2026-09-{day:02d}.xlsx").write_bytes(b"test")
    (tmp_path / "库存快照/stock_2026-09-01.xlsx").write_bytes(b"test")
    specs = tmp_path / "specs.xlsx"
    specs.write_bytes(b"test")
    monkeypatch.setattr(customer, "load_specs", lambda *a: dict(rows=[]))
    def load(kind, content, filename, **kwargs):
        if "09-02" in filename:
            raise ValueError("文件中没有数据")
        return dict(rows=[dict(warehouse_code="WH01", project_name=p) for p in ("P1", "P2")])
    monkeypatch.setattr(customer, "load_input", load)
    cases, report = customer.load_cases(tmp_path, specs)
    assert len(cases) == 3
    assert {c["project_name"] for c in cases[:2]} == {"P1", "P2"}
    assert all(len(c["orders"]) == 1 for c in cases[:2])
    assert "缺少" in cases[2]["_input_error"]
    assert [d["status"] for d in report["dates"]] == ["loaded", "skipped_empty_orders", "input_failed"]
    cases, _ = customer.load_cases(tmp_path, specs, date(2026, 9, 3), date(2026, 9, 3))
    assert len(cases) == 1 and cases[0]["date"] == "2026-09-03"


def test_project_prepare_excludes_foreign_stock_and_keeps_own_borrowed_stock(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    case = deepcopy(scenarios()[0])
    own, foreign = "老窖城配项目", "泸州荆楚项目"
    order = dict(case["orders"][0], warehouse_code="WH01", project_name=own)
    case.update(orders=[order], inventory=[dict(order, slot_id="C16-1-1", base_quantity="10", quantity="10", available_base_quantity="10"),
                                         dict(order, project_name=foreign, slot_id="C16-2-1", base_quantity="10", quantity="10", available_base_quantity="10")])
    original = deepcopy(case)
    stock, orders, caps, layout, other = customer.prepare_case(case)
    assert len(stock) == len(other) == 1
    assert stock[0]["project_name"] == own and stock[0]["slot_id"] == "C16-1-1"
    assert "C16-1-1" in layout.slots and "C16-2-1" not in layout.slots
    assert case == original


def test_parent_continues_all_four_batches_after_worker_failure(tmp_path, monkeypatch):
    commands = []
    def execute(command, log):
        commands.append(command)
        log.write_text("failure", encoding="utf-8")
        return 2
    monkeypatch.setattr(benchmark, "execute", execute)
    output = tmp_path / "failed"
    assert benchmark.main(["--output", str(output)]) == 1
    assert len(commands) == 4
    assert all(c[c.index("--scenarios") + 1] == "all" for c in commands)
    report = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert set(report["suites"]) == {"scenarios_order", "scenarios_wave", "daily_order", "daily_wave"}


@pytest.mark.parametrize("comparison, variants", [
    ("both", ["baseline", "capacity_cuts"]), ("capacity_compare", ["capacity_cuts", "minimum_capacity"]),
])
def test_wave_ab_driver_records_actual_variant_and_cut_counts(routing_engine, tmp_path, monkeypatch, comparison, variants):
    source = tmp_path / "case.json"
    source.write_text(json.dumps(next(c for c in scenarios() if c["id"] == "order_boundary_1")), encoding="utf-8")
    monkeypatch.setattr(benchmark, "execute", lambda command, log: benchmark.main(command[4:]))
    output = tmp_path / "ab"
    assert benchmark.main(["--suite", "scenarios", "--mode", "wave", "--model-variant", comparison,
                           "--input", str(source), "--repeats", "1", "--output", str(output)]) == 0
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert summary["model_variants"] == variants
    for variant in summary["model_variants"]:
        folder = output / f"scenarios_wave_{variant}"
        row = json.loads((folder / "runs.json").read_text(encoding="utf-8"))[0]
        assert row["model_variant"] == variant
        assert (row["capacity_cuts"] > 0) == (variant != "baseline")
        assert row["max_task_nodes"] == 2 and row["max_task_arcs"] == 6
        assert row["modeling_s"] >= 0 and row["optimizer_s"] >= 0
        env = json.loads((folder / "environment.json").read_text(encoding="utf-8"))
        assert env["config"]["outbound_model_variant"] == variant


def test_daily_selected_dates_are_forwarded_and_filtered(routing_engine, tmp_path, monkeypatch):
    def load(*args):
        assert args[2:] == (date(2026, 9, 11), date(2026, 9, 16))
        days = ["2026-09-11", "2026-09-12", "2026-09-16"]
        return [dict(deepcopy(scenarios()[0]), id=day, date=day, suite="daily") for day in days], dict(dates=[dict(date=day, status="loaded") for day in days])
    monkeypatch.setattr(benchmark, "load_cases", load)
    monkeypatch.setattr(benchmark, "execute", lambda command, log: benchmark.main(command[4:]))
    output = tmp_path / "dates"
    assert benchmark.main(["--suite", "daily", "--mode", "wave", "--model-variant", "both", "--dates",
                           "2026-09-11", "2026-09-16", "--repeats", "1", "--output", str(output)]) == 0
    for variant in ("baseline", "capacity_cuts"):
        rows = json.loads((output / f"daily_wave_{variant}/runs.json").read_text(encoding="utf-8"))
        assert [r["date"] for r in rows] == ["2026-09-11", "2026-09-16"]


@pytest.mark.parametrize("arguments", [["--time-limit", "0"], ["--threads", "0"], ["--repeats", "0"], ["--target-seconds", "inf"],
                                      ["--dates", "2026-09-11", "--start-date", "2026-09-11"]])
def test_invalid_arguments_do_not_launch(arguments, tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "execute", lambda *a: pytest.fail("invalid arguments launched solver"))
    with pytest.raises(SystemExit) as exc:
        benchmark.main(arguments + ["--output", str(tmp_path / "invalid")])
    assert exc.value.code == 2
