"""原三份归档的离线交叉检查。独立按库存行枚举，不调用求解器。"""
from collections import defaultdict
from math import ceil
from time import monotonic

import pytest

from core.business_settings import BusinessSettings, apply_rules, slot_allowed
from core.location_borrowing import BorrowingSettings
from core.location_catalog import validate_projects
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.deep_model import prepare
from modules.relocation.deep_packing_model import generate
from modules.relocation.quick_model import prepare_inventory
from tools.report_deep_packing import DATES, ROOT, read


def independent_catalog(stock, sources, floors, targets, layout):
    pallets = {s: [stock[i] for i in ids] for s, ids in {**sources, **floors}.items()}
    boxes = {s: sum(r['boxes'] for r in rows) for s, rows in pallets.items()}
    catalog = {}

    def visit(floor, group, rest):
        for i, s in enumerate(rest):
            keys = group + (s,)
            rows = [r for k in keys for r in pallets[k]]
            total = sum(boxes[k] for k in keys)
            capacity = min(r['capacity'] for r in rows)
            if total > capacity or len({r['owner_code'] for r in rows}) > 1:
                continue
            by_sku, batches = defaultdict(int), defaultdict(set)
            for k in keys:
                for r in pallets[k]:
                    sku = r['sku_id']
                    by_sku[sku] += r['boxes']
                    batches[sku].add((k, r['batch_no'] or r['timestamp'][:10]))
            if len(by_sku) > 6 or any(len({k for k, _ in v}) > 1 and len({b for _, b in v}) > 1
                                      for v in batches.values()):
                continue
            per = min(r['boxes_per_layer'] for r in rows)
            height = min(r['max_stack_layers'] for r in rows)
            repack = False
            if len(by_sku) == 1:
                if ceil(total / per) > height:
                    continue
                if total == capacity:
                    if floor is not None:
                        assert not any(all(slot_allowed(layout, r, t) for r in rows) for t in keys[1:])
                    continue
            else:
                half = per // 2
                if not half or sum(ceil(q / half) for q in by_sku.values()) > 2 * height:
                    continue
                layers = 0
                for k in keys:
                    amounts = defaultdict(int)
                    for r in pallets[k]:
                        amounts[r['sku_id']] += r['boxes']
                    layers += (sum(ceil(q / half) for q in amounts.values()) + 1) // 2
                repack = layers > height
            if len(keys) > 1:
                catalog[frozenset(keys)] = (total if repack else total-max(boxes[k] for k in keys), int(repack))
            visit(floor, keys, rest[i+1:])

    empty = []
    for t in targets:
        permitted = [s for s in sources if all(slot_allowed(layout, r, t) for r in pallets[s])]
        if t in floors:
            if all(slot_allowed(layout, r, t) for r in pallets[t]):
                visit(t, (t,), permitted)
        elif permitted:
            assert len(permitted) == len(sources)
            empty.append(t)
    if empty:
        visit(None, (), list(sources))
    return catalog, empty


@pytest.mark.parametrize('day', DATES)
def test_archived_catalog_and_costs(day):
    root = ROOT/'results/testing/deep-set-packing-20261225/runs_30s'
    if not (root/'records.json').exists():
        pytest.skip('需要三份集合打包验证归档')
    row = next(r for r in read(root/'records.json') if r['date'] == day)
    folder = root/day/'runs/ortools_packing'/row['run_id']
    payload = read(folder/'input.json')
    project = read(folder/'result.json')['project_name']
    with use_scope(payload['settings_scope']):
        layout = WarehouseLayout(payload['effective_options']['layer_weight'])
        inventory = payload['inventory']
        validate_projects(inventory, [r for r in inventory if r['project_name'] == project][:1], layout)
        borrowing = BorrowingSettings.model_validate(payload['location_borrowing'])
        layout.borrowed_slots = {s for s, v in layout.slots.items() if v['project_name'] != project
                                 and borrowing.enabled and any(r.contains(v) for r in borrowing.ranges)}
        layout.inbound_allowed = {s for s,v in layout.slots.items() if v['project_name'] == project} | layout.borrowed_slots
        stock = prepare_inventory(inventory, payload['specs'], layout, project)
        apply_rules(layout, [r for r in stock if r['project_name'] == project],
                    BusinessSettings.model_validate(payload['business_settings']))
        sources, floors, targets, _ = prepare(stock, layout, project)
        patterns, empty = generate(stock, layout, sources, floors, targets, monotonic()+30)
        actual = {frozenset(p.members if p.floor is None else (*p.members, p.floor)): (p.manual, p.repack)
                  for p in patterns}
        assert len(actual) == len(patterns) == row['search_stats']['patterns']
        assert (actual, empty) == independent_catalog(stock, sources, floors, targets, layout)
