"""独立有理数核对基线累加，避免以放宽比较掩盖基线距离丢失。"""
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

import pytest

from solvers.warehouse_outbound_heuristic import _route, solve


def exact_float_sum(values):
    return float(sum((Fraction.from_float(v) for v in values), Fraction(0)))


@pytest.mark.parametrize('scale', [1e-12, 1, 1e12])
@pytest.mark.parametrize('emit', [False, True])
def test_baseline_keeps_short_legs_between_long_legs(scale, emit):
    slots = 'ABCD'
    def leg(a, b):
        value = 1e16 * scale if 'STAGING' in (a, b) else abs(slots.index(a) - slots.index(b)) * scale
        return dict(start=a, end=b, distance=value)
    layout = SimpleNamespace(slots={s: dict(level=1) for s in slots}, leg=leg)
    rows = [dict(slot_id=s, sku_id=s, owner_code='O', order_no='SO',
                 base_quantity=Decimal(1), conversion_ratio=Decimal(1)) for s in slots]
    route = _route(rows, {('O', s): Decimal(10) for s in slots}, layout, 'WAVE',
                   lambda a, b: leg(a, b)['distance'], emit=emit)
    expected = exact_float_sum([1e16 * scale, scale, scale, scale, 1e16 * scale])
    assert route['distance'] == expected
    if emit:
        assert route['trips'][0]['distance'] == expected
        assert exact_float_sum(l['distance'] for l in route['legs']) == expected


def test_direct_delivery_total_uses_all_leg_values():
    slots = ['A', 'B', 'C', 'D']
    values = dict(A=1e16, B=1., C=1., D=1.)
    layout = SimpleNamespace(slots={s: dict(level=1) for s in slots},
        leg=lambda a, b: dict(start=a, end=b, distance=values[b if a == 'STAGING' else a]))
    stock = [dict(slot_id=s, sku_id=s, owner_code='O', base_unit='箱', timestamp=0,
                  base_quantity=Decimal(1), available_base=Decimal(1), conversion_ratio=Decimal(1)) for s in slots]
    result = solve(stock, [dict(r, order_no='SO') for r in stock],
                   {('O', s): Decimal(1) for s in slots}, layout, 1, float('inf'))
    expected = exact_float_sum(l['distance'] for l in result['legs'])
    assert result['search']['initial_distance'] == expected
    assert result['total_distance'] == expected
    assert all(trip['distance'] == exact_float_sum(l['distance'] for l in trip['legs']) for trip in result['trips'])
