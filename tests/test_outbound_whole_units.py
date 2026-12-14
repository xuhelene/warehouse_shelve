"""R-01：因托盘容量拆分取货时，主单位不可拆；按件/箱下单只拆整箱。"""
from decimal import Decimal as D
from fractions import Fraction as F
from time import monotonic
from types import SimpleNamespace

from ortools.linear_solver import pywraplp
import pytest

from solvers import warehouse_outbound_alns as alns
from solvers import warehouse_outbound_copt as copt
from solvers import warehouse_outbound_heuristic as heuristic
from solvers import warehouse_outbound_ortools as ortools
from tests.test_inbound_copt import Model


@pytest.mark.parametrize("room, remaining, unit, expected", [
    (F(155, 12), 120, "件", 12),                # 15箱，剩余12又11/12件 → 12件
    (F(155, 12), 123, "件", F(99, 8)),          # 15箱3瓶，零散瓶装得下 → 12件+3瓶
    (F(97, 8), 123, "件", 12),                  # 15箱3瓶，零散瓶装不下 → 只取12件
    (F(155, 12), 120, "瓶", F(103, 8)),         # 按瓶下单 → 向下取整到103瓶
    (F(11, 12), 120, "箱", 0),                  # 不足一箱 → 先送出口
])
def test_split_boxes(room, remaining, unit, expected):
    assert heuristic._split_boxes(room, F(remaining), F(8), unit) == expected


def stub_copt(monkeypatch):
    """用 OR-Tools MIP 代替 COPT（本机无许可证），同 test_outbound_copt.py。"""
    class RoutingModel(Model):
        def addVar(self, vtype=None, lb=0, ub=1):
            return self.solver.BoolVar("") if vtype == "B" else self.solver.NumVar(lb, ub, "")

    monkeypatch.setattr(pywraplp.Variable, "x", property(lambda v: v.solution_value()), raising=False)
    constants = SimpleNamespace(BINARY="B", MINIMIZE=-1, OPTIMAL=0, TIMEOUT=8,
                                Param=SimpleNamespace(Threads="threads", RelGap="gap", TimeLimit="time"))
    env = SimpleNamespace(createModel=lambda name: RoutingModel(), close=lambda: None)
    monkeypatch.setattr(copt, "load_copt", lambda: (SimpleNamespace(quicksum=sum), constants))
    monkeypatch.setattr(copt, "create_env", lambda cp: env)


def test_merge_trip_rows_keeps_lots_and_orders_apart():
    row = dict(order_no="SO", slot_id="S", sku_id="B", timestamp=1, batch_no="L1", base_quantity=D(96))
    rows = [row, dict(row, sku_id="A"), dict(row, base_quantity=D(24)), dict(row, batch_no="L2"), dict(row, order_no="SO2")]
    merged = heuristic._merge_trip_rows(rows)
    assert [(r["order_no"], r["sku_id"], r["batch_no"], r["base_quantity"]) for r in merged] == [
        ("SO", "B", "L1", 120), ("SO", "A", "L1", 96), ("SO", "B", "L2", 96), ("SO2", "B", "L1", 96)]
    assert row["base_quantity"] == 96


@pytest.mark.parametrize("backend", [heuristic, alns, ortools, copt])
def test_capacity_split_keeps_whole_boxes(backend, monkeypatch):
    # 与 data/testing/r01_fractional_units 相同：A 12瓶/件、托含量60；B 8瓶/件、托含量28。
    positions = dict(STAGING=0, A=1, B1=2, B2=3)
    layout = SimpleNamespace(slots={s: {"level": 2} for s in ("A", "B1", "B2")},
                             leg=lambda a, b: dict(start=a, end=b, distance=abs(positions[a] - positions[b])))
    stock = [dict(slot_id=slot, sku_id=sku, owner_code="O", base_unit="瓶", timestamp=0, conversion_ratio=D(ratio),
                  base_quantity=D(quantity), available_base=D(quantity))
             for slot, sku, ratio, quantity in (("A", "A", 12, 12), ("B1", "B", 8, 120), ("B2", "B", 8, 120))]
    orders = [dict(order_no="SO", owner_code="O", sku_id=sku, base_unit="瓶", conversion_ratio=D(ratio),
                   base_quantity=D(quantity), unit="件") for sku, ratio, quantity in (("A", 12, 1), ("B", 8, 240))]
    capacities = {("O", "A"): D(60), ("O", "B"): D(28)}
    if backend is copt:
        stub_copt(monkeypatch)
    if backend in (ortools, copt):
        result = backend.solve(stock, orders, capacities, layout, 0, dict(time_limit_s=5, threads=1))
    else:
        result = backend.solve(stock, orders, capacities, layout, 0, monotonic() + 5)
    b_picks = [p for p in result["picks"] if p["sku_id"] == "B"]
    assert sum(p["base_quantity"] for p in b_picks) == 240
    assert all(p["base_quantity"] % 8 == 0 for p in b_picks)
    if backend in (ortools, copt):
        # 重排后同一趟内同货位的拆分段合并为一次拣货（R-01补充）。
        assert sorted(p["base_quantity"] for p in b_picks) == [120, 120]
    for trip in {p["trip"] for p in result["picks"]}:
        assert sum(F(p["boxes"]) for p in result["picks"] if p["trip"] == trip) <= 28
