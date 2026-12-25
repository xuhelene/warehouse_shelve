"""深度移库的不可拆原托、容量及摆放检查；不改变输入库存。"""
from collections import Counter, defaultdict
from fractions import Fraction

from core.business_settings import slot_allowed
from modules.relocation.quick_model import ceil_fraction, movable
from modules.slotting.inbound_model import batch_key


def prepare(stock, layout, project):
    occupied = defaultdict(list)
    sources, floors, skipped = {}, {}, []
    for index, row in enumerate(stock):
        if row['base_quantity']:
            if row.get('slot_id') is None:
                if row['project_name'] == project:
                    skipped.append(dict(slot_id=None, location_code=row.get('location_code'), reason='备货或临时库存不参与深度移库'))
                continue
            occupied[row['slot_id']].append(index)
    for slot, indices in sorted(occupied.items(), key=lambda entry: str(entry[0] or '')):
        rows = [stock[i] for i in indices]
        projects = {r['project_name'] for r in rows}
        if len(projects) != 1:
            raise ValueError(f'货位{slot}存在不同项目库存')
        if project not in projects:
            continue
        reason = None
        if slot not in layout.slots or any(r.get('blocked') or r.get('staging') for r in rows):
            reason = '封锁、临时或无法对应布局的货位'
        elif len({r['owner_code'] for r in rows}) != 1:
            reason = '同货位跨货主'
        elif not movable(rows):
            reason = '库存非全部可用或缺少可用量依据'
        elif any(not r.get(k) for r in rows for k in ('capacity', 'boxes_per_layer', 'max_stack_layers')):
            reason = '缺少唯一有效托含量或叠放规格'
        elif sum(r['boxes'] for r in rows) >= min(r['capacity'] for r in rows):
            reason = '整托无需整理或库存超过托含量'
        elif layout.slots[slot]['level'] > 1 and len({r['sku_id'] for r in rows}) > 1:
            reason = '高层混托不作为源托'
        if reason:
            skipped.append(dict(slot_id=slot, reason=reason))
        elif layout.slots[slot]['level'] == 1:
            floors[slot] = tuple(indices)
        else:
            sources[slot] = tuple(indices)
    targets = tuple(sorted(s for s, info in layout.slots.items()
                           if info['level'] == 1 and info.get('location_type', 'normal') == 'normal'
                           and (s not in occupied or s in floors)))
    return sources, floors, targets, skipped


def packing(pallets, stock):
    """返回可用的追加/重排模式；全体SKU共同规格，每个原源托不拆分。"""
    return packing_summaries([summarize(p,stock) for p in pallets if p])


def summarize(indices, stock):
    rows = [stock[i] for i in indices]
    quantities, batches = defaultdict(Fraction), defaultdict(set)
    for row in rows:
        quantities[row['sku_id']] += row['boxes']
        batches[row['sku_id']].add(batch_key(row))
    return dict(boxes=sum(quantities.values(),Fraction(0)), quantities=dict(quantities), batches=dict(batches),
                owners=frozenset(r['owner_code'] for r in rows), capacity=min(r['capacity'] for r in rows),
                per_layer=min(r['boxes_per_layer'] for r in rows), height=min(r['max_stack_layers'] for r in rows))


def packing_summaries(pallets):
    """只合并不可变原托统计；共同半层容量改变时仍重新计算层数。"""
    if not pallets or len(set().union(*(p['owners'] for p in pallets))) != 1:
        return None
    quantities = defaultdict(Fraction)
    for pallet in pallets:
        for sku,q in pallet['quantities'].items():
            quantities[sku] += q
    for a,pallet in enumerate(pallets):
        for other in pallets[a + 1:]:
            if any(len(pallet['batches'][sku] | other['batches'][sku]) > 1
                   for sku in pallet['batches'].keys() & other['batches'].keys()):
                return None
    total = sum((p['boxes'] for p in pallets),Fraction(0))
    cap, height = min(p['capacity'] for p in pallets), min(p['height'] for p in pallets)
    if total > cap or len(quantities) > 6:
        return None
    if len(quantities) == 1:
        per_layer = min(p['per_layer'] for p in pallets)
        final = ceil_fraction(total / per_layer)
        appended = final
    else:
        half = min(p['per_layer'] // 2 for p in pallets)
        if not half:
            return None
        layer_count = lambda q: (sum(ceil_fraction(v/half) for v in q.values())+1)//2
        final = layer_count(quantities)
        appended = sum(layer_count(p['quantities']) for p in pallets)
    if final > height:
        return None
    return dict(final_layers=final, append_layers=appended, max_layers=height,
                repack=appended > height, returns_full_pallet=len(quantities) == 1 and total == cap)


def allowed(stock, indices, target, layout):
    return all(slot_allowed(layout, stock[i], target) for i in indices)


def unselected_reason(source, stock, layout, sources, floors, targets):
    """说明原快照的候选限制；可组合不代表全局方案一定会选入。"""
    reasons = Counter()
    a = summarize(sources[source], stock)
    for target in targets:
        if not allowed(stock, sources[source], target, layout):
            reasons['项目、借位授权或专属范围不允许'] += 1
            continue
        pallets = [a] + ([summarize(floors[target], stock)] if target in floors else [])
        if len(set().union(*(p['owners'] for p in pallets))) > 1:
            reason = '一层原托货主不同'
        elif len(pallets) == 2 and any(len(a['batches'][sku] | pallets[1]['batches'][sku]) > 1
                                      for sku in a['batches'].keys() & pallets[1]['batches'].keys()):
            reason = '同SKU不同批次不可新增混装'
        elif sum(p['boxes'] for p in pallets) > min(p['capacity'] for p in pallets):
            reason = '合并超过共同最小托含量'
        elif len(set().union(*(p['quantities'].keys() for p in pallets))) > 6:
            reason = '合并超过6种SKU'
        else:
            shape = packing_summaries(pallets)
            reason = ('半层容量或共同叠放层数不足' if shape is None else
                      '合并成整托须回高层，不计下移' if shape['returns_full_pallet'] else
                      '可组成候选，仍受全局货位竞争及本次求解时限限制')
        reasons[reason] += 1
    return ('本次未选入；原快照候选限制：' + '；'.join(f'{r}（{n}位）' for r, n in reasons.items())
            if reasons else '没有可用第1层目标货位；其他项目、封锁及不可用库存的占用不能忽略')
