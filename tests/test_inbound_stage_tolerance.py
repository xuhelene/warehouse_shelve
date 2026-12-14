"""R-09：分阶段求解固定前一阶段目标时留极小余量，求解器目标值有浮点误差也不会让后续阶段不可行。"""
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from core.warehouse_layout import WarehouseLayout
from solvers import warehouse_inbound_copt
from tests.test_inbound_copt import Model, engine  # noqa: F401


class NoisyModel(Model):
    """可行性容差收紧到1e-9，并把目标值向不利方向偏5e-7（模拟浮点误差）。"""
    def __init__(self):
        super().__init__()
        self.solver.SetSolverSpecificParametersAsString("numerics/feastol = 1e-9\n")

    def setObjective(self, expr, sense):
        self.sense = sense
        super().setObjective(expr, sense)

    @property
    def objval(self):
        value = self.solver.Objective().Value()
        return value + self.sense * 5e-7 * max(1, abs(value))


def order(sku, base, ratio):
    return dict(order_no="1", warehouse_code="WH01", project_name="P", owner_code="O", sku_id=sku,
                base_quantity=D(base), conversion_ratio=D(ratio), boxes=D(base) / D(ratio), base_unit="瓶",
                timestamp="2026-01-01T00:00:00")


def test_noisy_stage_values_keep_later_stages_feasible(engine, monkeypatch):
    monkeypatch.setattr(warehouse_inbound_copt, "create_env",
                        lambda cp: SimpleNamespace(createModel=lambda name: NoisyModel(), close=lambda: None))
    orders = [order("A", 7, 6), order("B", 250, 7), order("C", 13, 12)]
    caps = {("O", sku): D(40) for sku in "ABC"}
    layout = WarehouseLayout()
    layout.inbound_allowed = {"C14-1-1", "C14-2-3", "C14-5-4"}
    result = warehouse_inbound_copt.solve([], orders, caps, layout, {}, dict(time_limit_s=10, threads=1, mip_gap=0,
                                                                              copt_objectives="sequential"))
    assert not [w for w in result["warnings"] if "阶段" in w], result["warnings"]
    assert [s["name"] for s in result["solver_stages"]] == ["quantity", "preference", "distance"]
    assert result["optimality"] == "optimal"
