"""深度多托的整体容量、批次、重排及其他项目占用。"""
from copy import deepcopy

import pytest

from core.warehouse_layout import WarehouseLayout
from modules.relocation.deep_model import packing, prepare
from modules.relocation.quick_model import prepare_inventory
from tests.test_acceptance_requirements import OLD, NEW, item, specs


@pytest.fixture
def stock_factory(monkeypatch):
    monkeypatch.setattr('apps.warehouse_data.find_owner', lambda r: dict(name=r['owner_code'], aliases=[]))

    def make(rows, cap=20, per_layer=6, height=2):
        layout = WarehouseLayout()
        for info in layout.slots.values():
            info['project_name'] = OLD
        data = [dict(s, 每层箱数=str(per_layer), 每托最大叠放层数=str(height))
                for s in specs({(r['owner_code'], r['sku_id']): cap for r in rows if r['project_name'] == OLD})]
        return prepare_inventory(rows, data, layout, OLD), layout

    return make


def test_three_sources_can_require_repacking(stock_factory):
    stock, _ = stock_factory([item(s, 1, f'C15-{i}-2') for i, s in enumerate('ABC', 1)])
    before = deepcopy(stock)
    result = packing([(0,), (1,), (2,)], stock)
    assert (result['append_layers'], result['final_layers'], result['repack']) == (3, 2, True)
    assert stock == before


def test_pairwise_feasible_does_not_imply_whole_group_feasible(stock_factory):
    stock, _ = stock_factory([item('A', 4, f'C15-{i}-2') for i in range(1, 4)], cap=10, per_layer=5)
    assert packing([(0,), (1,)], stock)
    assert packing([(0,), (1,), (2,)], stock) is None


def test_full_pallet_and_tail_are_distinguished(stock_factory):
    stock, _ = stock_factory([item('A', n, f'C15-{i}-2') for i, n in enumerate((4, 3, 3, 3), 1)],
                              cap=10, per_layer=5)
    assert packing([(0,), (1,), (2,)], stock)['returns_full_pallet']
    assert not packing([(1,), (2,), (3,)], stock)['returns_full_pallet']


def test_cannot_introduce_same_sku_different_batch(stock_factory):
    stock, _ = stock_factory([dict(item('A', 2, 'C15-1-2'), batch_no='L1'),
                              dict(item('A', 2, 'C15-2-2'), batch_no='L2')])
    assert packing([(0,), (1,)], stock) is None


def test_other_project_and_unavailable_floor_remain_occupied(stock_factory):
    stock, layout = stock_factory([item('A', 2, 'C15-1-2'),
                                  item('X', 1, 'C15-1-1', project=NEW),
                                  dict(item('B', 2, 'C15-2-1'), available_base_quantity='0')])
    sources, floors, targets, skipped = prepare(stock, layout, OLD)
    assert list(sources) == ['C15-1-2']
    assert not floors
    assert 'C15-1-1' not in targets and 'C15-2-1' not in targets
    assert any(s['slot_id'] == 'C15-2-1' for s in skipped)


def test_mixed_projects_in_one_slot_fail(stock_factory):
    stock, layout = stock_factory([item('A', 1, 'C15-1-2'), item('B', 1, 'C15-1-2', project=NEW)])
    with pytest.raises(ValueError, match='不同项目'):
        prepare(stock, layout, OLD)


def test_single_box_per_layer_cannot_mix(stock_factory):
    stock, _ = stock_factory([item('A', 1, 'C15-1-2'), item('B', 1, 'C15-2-2')], per_layer=1)
    assert packing([(0,), (1,)], stock) is None


def test_unmapped_staging_inventory_does_not_break_slot_sorting(stock_factory):
    stock, layout = stock_factory([item('A', 2, 'C15-1-2'), dict(item('A', 1), slot_id=None, location_code='E001', staging=True),
                                  dict(item('X', 1, project=NEW), slot_id=None, location_code='E001', staging=True)])
    sources, _, _, skipped = prepare(stock, layout, OLD)
    assert list(sources) == ['C15-1-2']
    assert any(r['slot_id'] is None for r in skipped)


def test_new_sku_changes_common_half_layer_and_must_recheck_all_pallets(stock_factory):
    stock,_ = stock_factory([item('A',7,'C15-1-2'),item('B',1,'C15-2-2')],height=2)
    stock[0]['boxes_per_layer'],stock[1]['boxes_per_layer'] = 8,4
    assert packing([(0,)],stock)
    assert packing([(0,),(1,)],stock) is None  # 统一半层2箱，需3层，不能沿用A的旧半层。


def test_existing_multiple_batches_are_preserved_without_introducing_new_mixing(stock_factory):
    stock,_ = stock_factory([dict(item('A',1,'C15-1-1'),batch_no='L1'),
                             dict(item('A',1,'C15-1-1'),batch_no='L2'),item('B',1,'C15-2-2'),
                             dict(item('A',1,'C15-3-2'),batch_no='L1')])
    assert packing([(0,1),(2,)],stock)
    assert packing([(0,1),(3,)],stock) is None
