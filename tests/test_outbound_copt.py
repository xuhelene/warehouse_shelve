"""用独立 MIP 引擎验证出库分托和路径模型，无需 COPT 许可。"""
from decimal import Decimal
from math import ulp
from types import SimpleNamespace

from ortools.linear_solver import pywraplp
import pytest

from solvers import warehouse_outbound_copt as backend
from solvers import warehouse_outbound_ortools
from tests.test_inbound_copt import Model


@pytest.mark.parametrize("solver, strategy", [(backend, "COPT"), (warehouse_outbound_ortools, "OR-Tools")])
def test_repartitions_trips_to_reduce_complete_distance(monkeypatch, solver, strategy):
    class RoutingModel(Model):
        def addVar(self, vtype=None, lb=0, ub=1):
            if vtype == "B":
                return self.solver.BoolVar("")
            return self.solver.NumVar(lb, ub, "")

    monkeypatch.setattr(pywraplp.Variable, "x", property(lambda v: v.solution_value()), raising=False)
    constants = SimpleNamespace(BINARY="B", MINIMIZE=-1, OPTIMAL=0, TIMEOUT=8,
                                Param=SimpleNamespace(Threads="threads", RelGap="gap", TimeLimit="time"))
    env = SimpleNamespace(createModel=lambda name: RoutingModel(), close=lambda: None)
    monkeypatch.setattr(backend, "load_copt", lambda: (SimpleNamespace(quicksum=sum), constants))
    monkeypatch.setattr(backend, "create_env", lambda cp: env)
    positions = dict(STAGING=0, A=10, B=-10, C=11, D=-11)
    layout = SimpleNamespace(
        slots={slot: {"level": 1} for slot in "ABCD"},
        leg=lambda start, end: dict(start=start, end=end, distance=abs(positions[start] - positions[end])),
    )
    stock = [dict(slot_id=slot, sku_id=slot, owner_code="O", base_unit="箱", timestamp=0,
                  base_quantity=Decimal(5), available_base=Decimal(5), conversion_ratio=Decimal(1))
             for slot in "ABCD"]
    orders = [{**row, "order_no": "SO"} for row in stock]
    capacities = {("O", slot): Decimal(10) for slot in "ABCD"}
    result = solver.solve(stock, orders, capacities, layout, 0, dict(time_limit_s=10, threads=1))
    assert result["route_strategy"] == strategy
    assert result["search"]["initial_distance"] == 84
    assert result["total_distance"] == 44
    assert not result["solver_stages"][0].get("used_baseline", False)
    assert [trip["loaded_boxes"] for trip in result["trips"]] == [10, 10]
    assert sorted(row["sku_id"] for row in result["picks"]) == list("ABCD")
    assert all(row["available_base"] == 0 for row in result["remaining_inventory"])


@pytest.mark.parametrize("flag, override, expected", [
    (1, None, "route_partition"), (0, None, "route_partition"), (1, "baseline", "baseline"),
    (1, "capacity_cuts", "capacity_cuts"), (1, "minimum_capacity", "minimum_capacity"),
])
def test_production_plan_uses_and_saves_capacity_cut_default(tmp_path, monkeypatch, flag, override, expected):
    from apps import warehouse_service
    from modules.picking_path import planning_service
    from solvers import warehouse_inbound_copt
    from solvers.warehouse_inbound_runtime import InboundCoptRuntime
    from tests.test_outbound_whole_units import stub_copt
    from tools.generate_outbound_test_data import scenarios

    stub_copt(monkeypatch)
    monkeypatch.setattr(warehouse_inbound_copt, "create_env", backend.create_env)
    monkeypatch.setattr(warehouse_service, "runtime_path", lambda name: tmp_path / name)
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    config = dict(backend="copt", time_limit_s=10, threads=1)
    if override is not None:
        config["outbound_model_variant"] = override
    case = next(c for c in scenarios() if c["id"] == "vertical_same_column")
    case["settings_scope"] = dict(org_code="12", warehouse_code="WH01", project_code="12")
    case["storeBatchFlag"] = flag
    for row in case["inventory"] + case["orders"]:
        row.update(warehouse_code="WH01", project_name="老窖城配项目")
    runtime = InboundCoptRuntime()
    monkeypatch.setattr(planning_service, "solve_copt", lambda *args: runtime.submit_outbound(*args).result())
    try:
        result = warehouse_service.plan("picking_path", case, settings=dict(picking_path=config))
    finally:
        runtime.close()
    assert result["status"] == "feasible", result
    assert result["model_variant"] == expected
    assert result["solver_stages"]
    assert all(s["model_type"] == ("route_partition" if expected == "route_partition" else "arc")
               for s in result["solver_stages"])
    assert all((s["capacity_cuts"] > 0) == (expected in ("capacity_cuts", "minimum_capacity"))
               for s in result["solver_stages"])
    assert all(not s.get("used_baseline") for s in result["solver_stages"])
    assert result["copt_runtime"]["environment_created"] == 1
    assert warehouse_service.read_run(result["run_id"]) == result


@pytest.mark.parametrize("scale", [1e-6, 1, 1e6])
@pytest.mark.parametrize("extra_ulps, fallback", [(1, False), (64, True)])
@pytest.mark.parametrize("solver", [backend, warehouse_outbound_ortools], ids=["copt", "ortools"])
def test_distance_guard_ignores_roundoff_but_rejects_worse_routes(monkeypatch, scale, extra_ulps, fallback, solver):
    from tests.test_outbound_whole_units import stub_copt

    stub_copt(monkeypatch)
    positions = dict(STAGING=0, A=10 * scale, B=11 * scale)
    layout = SimpleNamespace(slots={s: {"level": 1} for s in "AB"},
                             leg=lambda a, b: dict(start=a, end=b, distance=abs(positions[a] - positions[b])))
    stock = [dict(slot_id=s, sku_id=s, owner_code="O", base_unit="箱", timestamp=0,
                  base_quantity=Decimal(5), available_base=Decimal(5), conversion_ratio=Decimal(1)) for s in "AB"]
    orders = [dict(row, order_no="SO") for row in stock]
    original_route = solver._route

    def roundoff(*args, **kwargs):
        route = original_route(*args, **kwargs)
        route["distance"] += extra_ulps * ulp(route["distance"])
        return route

    monkeypatch.setattr(solver, "_route", roundoff)
    result = solver.solve(stock, orders, {("O", s): Decimal(10) for s in "AB"}, layout, 1,
                           dict(time_limit_s=10, threads=1))
    stage = result["solver_stages"][0]
    assert stage.get("used_baseline", False) == fallback
    if solver is backend:
        assert stage.get("used_incumbent", False) != fallback
    assert (stage["distance_delta"] > stage["distance_tolerance"]) == fallback
    if fallback:
        assert stage["reason"] == "distance_worse_than_baseline"
    assert sum(row["base_quantity"] for row in result["picks"]) == 10


@pytest.mark.parametrize("limited", [False, True])
def test_route_partition_falls_back_to_arc_model_only_when_enumeration_is_incomplete(monkeypatch, limited):
    from modules.picking_path.outbound_model import RouteEnumerationLimit
    from tests.test_outbound_whole_units import stub_copt

    stub_copt(monkeypatch)
    if limited:
        def limit(*args):
            raise RouteEnumerationLimit("4节点超过完整路线枚举上限1")
        monkeypatch.setattr(backend, "enumerate_routes", limit)
    positions = dict(STAGING=0, A=10, B=-10, C=11, D=-11)
    layout = SimpleNamespace(slots={s: {"level": 1} for s in "ABCD"},
                             leg=lambda a, b: dict(start=a, end=b, distance=abs(positions[a] - positions[b])))
    stock = [dict(slot_id=s, sku_id=s, owner_code="O", base_unit="箱", timestamp=0,
                  base_quantity=Decimal(5), available_base=Decimal(5), conversion_ratio=Decimal(1)) for s in "ABCD"]
    orders = [dict(row, order_no="SO") for row in stock]
    result = backend.solve(stock, orders, {("O", s): Decimal(10) for s in "ABCD"}, layout, 1,
                           dict(time_limit_s=10, threads=1))
    stage = result["solver_stages"][0]
    assert result["model_variant"] == "route_partition"
    assert stage["model_type"] == ("arc" if limited else "route_partition")
    assert ("route_partition_fallback" in stage) == limited
    assert (stage["minimum_capacity_cuts"] >= 0 and stage["capacity_cuts"] > 0) == limited
    assert stage["used_incumbent"] and result["total_distance"] == 44
    assert [trip["loaded_boxes"] for trip in result["trips"]] == [10, 10]
