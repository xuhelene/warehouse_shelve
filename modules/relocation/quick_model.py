"""快速移库的整层叠放预估及两托合并候选，不改变输入库存。"""
from collections import defaultdict, Counter
from copy import deepcopy
from fractions import Fraction
from time import monotonic

import pandas as pd

from apps.warehouse_data import matching_specs, number
from core.business_settings import slot_allowed
from core.location_catalog import special_locations
from modules.slotting.inbound_model import batch_key


def prepare_inventory(inventory, specs, layout, project=None):
    """指定project时，其他项目库存仅用于占用判断，不校验其规格、单位及可用量。"""
    stock = deepcopy(inventory)
    specials, cache, problems = special_locations(), {}, []
    labels = dict(warehouse_code='仓库编码',project_name='项目名称',owner_code='货主编码',sku_id='货品编码',base_unit='主单位')
    for r in stock:
        errors = []

        def read(value, label, **kwargs):
            try:
                return number(value,label,**kwargs)
            except ValueError as error:
                errors.append(str(error))

        own = project is None or r.get('project_name')==project
        place = f"货位{r.get('location_code') or r.get('slot_id') or '未填'} SKU {r.get('sku_id') or '未填'}"
        r['base_quantity'] = read(r.get('base_quantity'),'主单位数量')
        special = specials.get((r.get('warehouse_code'), r.get('location_code') or r.get('slot_id')))
        if special:
            r.update(staging=special['location_type']=='temporary', blocked=special['location_type']=='blocked')
        if not own:
            if errors:
                problems.append(f"{place}：{'、'.join(errors)}")
            continue
        missing = [label for field,label in labels.items() if not str(r.get(field) or '').strip()]
        if missing:
            errors.append('缺少'+'、'.join(missing))
        for field in labels:
            r[field] = str(r.get(field) or '').strip()
        stamp = pd.to_datetime(r.get('timestamp'),errors='coerce')
        if pd.isna(stamp) or stamp.tzinfo is not None:
            errors.append('入库时间无效')
        else:
            r['timestamp'] = stamp.isoformat()
        r['batch_no'] = str(r.get('batch_no') or '').strip()
        r['conversion_ratio'] = read(r.get('conversion_ratio'),'转换比',positive=True)
        if not special and r['base_quantity'] and r.get('slot_id') not in layout.slots:
            errors.append('货位无法对应到布局')
        available,quantity = r.get('available_base_quantity'),r.get('available_quantity')
        r['available_base'] = None
        if available is not None and str(available).strip():
            r['available_base'] = read(available,'可用数量')
        elif quantity is not None and str(quantity).strip():
            v,total = read(quantity,'可用量'),r.get('quantity')
            if v is not None and r['conversion_ratio'] is not None:
                r['available_base'] = (r['base_quantity'] if total is not None and v==read(total,'库存总量')
                                       else v*r['conversion_ratio'])
        if None not in (r['available_base'],r['base_quantity']) and r['available_base']>r['base_quantity']:
            errors.append('可用数量超过库存数量')
        for field,label in (('frozen_base_quantity','冻结数量'),('locked_base_quantity','锁定数量'),('unqualified_base_quantity','不合格数量')):
            read(r.get(field) or 0,label)
        if errors:
            problems.append(f"{place}：{'、'.join(errors)}")
            continue
        r['boxes'] = Fraction(r['base_quantity']) / Fraction(r['conversion_ratio'])
        key = r['warehouse_code'], r['project_name'], r['owner_code'], r['sku_id']
        if key not in cache:
            try:
                matches = matching_specs(r, specs)
            except ValueError as error:
                problems.append(f'{place}：{error}')
                continue
            values = {}
            for field, target in [('托含量','capacity'), ('每层箱数','boxes_per_layer'), ('每托最大叠放层数','max_stack_layers')]:
                options = set()
                for s in matches:
                    try:
                        v = number(s.get(field), field, positive=True)
                        if target != 'capacity' and v != v.to_integral_value():
                            raise ValueError(field)
                        options.add(v if target=='capacity' else int(v))
                    except ValueError:
                        options.add(None)
                values[target] = next(iter(options)) if len(options)==1 else None
            cache[key] = values
        r.update(cache[key])
    ratios = defaultdict(lambda: defaultdict(list))
    for r in stock:
        if 'boxes' in r and r['base_quantity']:
            ratios[r['owner_code'],r['sku_id']][r['base_unit'],r['conversion_ratio']].append(str(r.get('location_code') or r['slot_id']))
    for (owner,sku),units in ratios.items():
        if len(units)>1:
            problems.append(f'货主{owner} SKU {sku}的主单位或转换比不一致：'+'、'.join(
                f"每件{ratio}{unit}（货位{'、'.join(sorted(set(places)))}）" for (unit,ratio),places in units.items()))
    if problems:
        raise ValueError(f'库存有{len(problems)}处数据问题，请修正后重新规划：'+'；'.join(problems))
    return stock


def ceil_fraction(q):
    return -(-q.numerator//q.denominator)


def layers(rows, half):
    quantities = defaultdict(Fraction)
    for r in rows:
        quantities[r['sku_id']] += r['boxes']
    return (sum(ceil_fraction(q/half) for q in quantities.values())+1)//2


def movable(rows):
    return all(r['available_base']==r['base_quantity'] and not any(
        number(r.get(k) or 0,k) for k in ('frozen_base_quantity','locked_base_quantity','unqualified_base_quantity')) for r in rows)


def candidates(stock, layout, project, options, deadline):
    grouped = defaultdict(list)
    for r in stock:
        if r['base_quantity'] and not r.get('staging') and not r.get('blocked') and r.get('slot_id') in layout.slots:
            grouped[r['slot_id']].append(r)
    skips, over, sources, floors, full_pallets = [], [], [], [], 0
    for slot, rr in sorted(grouped.items()):
        if any(r['project_name']!=project for r in rr):
            continue
        reason = None
        if len({r['owner_code'] for r in rr})!=1:
            reason = '同货位跨货主'
        elif not movable(rr):
            reason = '库存非全部可用、存在冻结锁定或缺少可用量依据'
        elif any(not r['capacity'] or not r['boxes_per_layer'] or not r['max_stack_layers'] for r in rr):
            reason = '缺少唯一有效托含量或叠放规格'
        elif sum(r['boxes'] for r in rr) == min(r['capacity'] for r in rr):
            full_pallets += 1  # 满托无需整理，只计数
            continue
        elif sum(r['boxes'] for r in rr) > min(r['capacity'] for r in rr):
            over.append(dict(slot_id=slot,reason='库存已超过托含量，请核对库存或SKU规格'))
            continue
        elif layout.slots[slot]['level']>1 and len({r['sku_id'] for r in rr})>1:
            reason = '高层为多SKU混托，快速移库只处理单SKU尾托'
        if reason:
            skips.append(dict(slot_id=slot,reason=reason))
            continue
        group = dict(slot_id=slot,rows=rr,boxes=sum(r['boxes'] for r in rr))
        if layout.slots[slot]['level']==1:
            floors.append(group)
        else:
            sources.append(group)
    result, reasons, unmatched = [], Counter(), []
    for source in sources:
        found, rejected = False, Counter()
        for target in floors:
            if monotonic()>=deadline:
                raise TimeoutError('快速移库候选计算达到时间上限，请缩小范围')
            a,b = source['rows'],target['rows']
            if a[0]['owner_code']!=b[0]['owner_code']:
                continue
            leg = layout.leg(source['slot_id'],target['slot_id'])
            if leg['horizontal_distance']>options['max_distance_m']+1e-9:
                rejected['超过最大距离']+=1
                continue
            if not all(slot_allowed(layout,r,target['slot_id']) for r in a+b):
                rejected['目标货位不符合归属、借位或专属范围']+=1
                continue
            if any(x['sku_id']==y['sku_id'] and batch_key(x)!=batch_key(y) for x in a for y in b):
                rejected['同SKU不同批次']+=1
                continue
            rr = a+b
            skus = {r['sku_id'] for r in rr}
            total,cap = source['boxes']+target['boxes'],min(r['capacity'] for r in rr)
            if total>cap:
                rejected['合并后超过托含量']+=1
                continue
            if len(skus)>6:
                rejected['合并后超过6种SKU']+=1
                continue
            height = min(r['max_stack_layers'] for r in rr)
            if len(skus)==1:  # 同SKU无需左右分区，可先补满底托顶层，按总箱数计算整层
                half,per_layer = None,a[0]['boxes_per_layer']
                la,lb = ceil_fraction(source['boxes']/per_layer),ceil_fraction(target['boxes']/per_layer)
                final_layers = ceil_fraction(total/per_layer)
            else:
                half = min(r['boxes_per_layer']//2 for r in rr)
                if not half:
                    rejected['每层仅1箱的SKU不可混托']+=1
                    continue
                la,lb = layers(a,half),layers(b,half)
                final_layers = la+lb
            if final_layers>height:
                rejected['整层叠放空间不足']+=1
                continue
            full = len(skus)==1 and total==cap
            final = source['slot_id'] if full else target['slot_id']
            if full and not all(slot_allowed(layout,r,final) for r in rr):
                rejected['整托回高层不符合货位规则']+=1
                continue
            base_source = source['boxes']>target['boxes']
            manual = target['boxes'] if base_source else source['boxes']
            if options['max_manual_boxes'] is not None and manual>Fraction(str(options['max_manual_boxes'])):
                rejected['超过最大人工搬箱量']+=1
                continue
            steps = (['将一层少量货物暂放于合法作业区域','将高层底托整体下移至原一层位置','把原一层货物叠到底托上'] if base_source else
                     ['取下高层尾托','将高层货物叠到原一层底托上','移走空源托盘'])
            if final_layers<la+lb:
                steps[2 if base_source else 1] += '（先补满底托顶层，再向上叠放）'
            if full:
                steps += ['将合并后的整托放回原高层货位，腾空一层货位']
            base_layers = la if base_source else lb
            result.append(dict(source_slot=source['slot_id'],floor_slot=target['slot_id'],destination_slot=final,
                freed_slot=target['slot_id'] if full else source['slot_id'],source_boxes=source['boxes'],floor_boxes=target['boxes'],
                manual_boxes=manual,pallet_moves=(2 if base_source else 1)+int(full),
                source_to_floor_distance=leg['distance'],total_distance=leg['distance']*(2 if full else 1),
                base_slot=source['slot_id'] if base_source else target['slot_id'],base_layers=base_layers,
                added_layers=final_layers-base_layers,remaining_layers=height-base_layers,max_layers=height,
                final_layers=final_layers,half_layer_capacity=half,returns_full_pallet=full,requires_buffer=base_source,
                steps=steps,details=[deepcopy(r) for r in rr]))
            found = True
        reasons.update(rejected)
        if not found:
            near = {k:v for k,v in rejected.items() if k!='超过最大距离'}
            unmatched.append(dict(slot_id=source['slot_id'],reason=
                f"搬运范围内{sum(near.values())}个一层托盘均不可合并："+'、'.join(f'{k}（{v}个）' for k,v in near.items())
                if near else '搬运范围内没有同货主且可参与移库的一层未满托盘'))
    return sorted(result,key=lambda c:(c['manual_boxes'],c['source_to_floor_distance'],c['pallet_moves'],c['source_slot'],c['floor_slot'])),unmatched+skips+over,dict(reasons),len(sources),full_pallets


def build_selection(binary, add, sum_terms, pairs, limit):
    x = [binary(f'move_{i}') for i in range(len(pairs))]
    usage = defaultdict(list)
    for i,p in enumerate(pairs):
        for s in (p['source_slot'],p['floor_slot']):
            usage[s].append(x[i])
    for v in usage.values():
        add(sum_terms(v)<=1)
    add(sum_terms(x)<=limit)
    return x
