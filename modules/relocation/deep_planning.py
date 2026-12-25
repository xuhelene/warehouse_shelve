"""深度移库VNS调度、逐段流转及独立动作重放。"""
from collections import defaultdict, OrderedDict
from copy import deepcopy
from fractions import Fraction
from functools import lru_cache
from time import monotonic
from typing import Literal

from pydantic import Field

from core.algorithm_settings import SolverSettings
from core.location_catalog import location_code
from modules.relocation.deep_model import allowed, packing_summaries, summarize, prepare, unselected_reason
from modules.relocation.quick_model import prepare_inventory
from modules.slotting.inbound_model import batch_key


class DeepOptions(SolverSettings):
    backend: Literal['heuristic', 'ortools', 'ortools_packing'] = 'heuristic'
    seed: int = Field(default=0, ge=0, strict=True)


def evaluator(stock, layout, sources, floors, targets, deadline, *, group_cache_size=4096, prefix_cache_size=256):
    distances = {}
    target_set = frozenset(targets)
    prefixes = OrderedDict()
    metrics = dict(evaluations=0, prefix_hits=0, groups_built=0)
    summaries = {indices:summarize(indices,stock) for indices in list(sources.values())+list(floors.values())}

    @lru_cache(maxsize=8192)
    def permitted(indices, slot):
        return allowed(stock,indices,slot,layout)

    def distance(a, b):
        key = a, b
        if key not in distances:
            distances[key] = round(layout.leg(a, b)['distance'] * 1000)
        return distances[key]

    @lru_cache(maxsize=group_cache_size)
    def group(floor, members, include_floor):
        # 原一层托是否仍存在、源托顺序（含回高层原位）均属于缓存键。
        metrics['groups_built'] += 1
        original_floor = floors.get(floor, ()) if include_floor else ()
        pallets = [sources[s] for s in members] + ([original_floor] if original_floor else [])
        indices = tuple(i for p in pallets for i in p)
        data = [summaries[p] for p in pallets]
        shape = packing_summaries(data)
        if shape is None or not all(permitted(p,floor) for p in pallets):
            return None
        origin = members[0]
        final = origin if shape['returns_full_pallet'] else floor
        if not all(permitted(p,final) for p in pallets):
            return None
        base = max(range(len(pallets)), key=lambda n: data[n]['boxes'])
        base_slot = members[base] if base < len(members) else floor
        total = sum((p['boxes'] for p in data),Fraction(0))
        manual = total if shape['repack'] else total-data[base]['boxes']
        transport = sum(distance(s, floor) for s in members)
        if shape['returns_full_pallet']:
            transport += distance(floor, origin)
        return dict(source_slots=list(members), source_slot=origin,
                    floor_slot=floor, destination_slot=final, base_slot=base_slot,
                    return_origin=origin, original_floor_indices=list(original_floor),
                    row_indices=list(indices), pallets=[list(p) for p in pallets], base_index=base,
                    manual_boxes=manual, regroupings=int(shape['repack']), temporary_transfers=0,
                    pallet_moves=len(members) + int(shape['returns_full_pallet']),
                    total_distance=transport / 1000, distance_mm=transport,
                    aisle_pallets=len(pallets) + int(shape['repack']),
                    details=[stock[i] for i in indices], **shape)

    def evaluate(state):
        if state and monotonic() >= deadline:
            raise TimeoutError
        metrics['evaluations'] += 1
        start, checkpoint = 0, None
        for length in range(len(state), 0, -1):
            key = state[:length]
            if key in prefixes:
                start, checkpoint = length, prefixes[key]
                prefixes.move_to_end(key)
                metrics['prefix_hits'] += 1
                break
        if checkpoint is None:
            used, closed, consumed_floors, tasks = set(), set(), set(), []
            score = (0, Fraction(0), 0, 0, 0)
        else:
            old_used, old_closed, old_consumed, old_tasks, score = checkpoint
            used, closed, consumed_floors, tasks = set(old_used), set(old_closed), set(old_consumed), list(old_tasks)
        for offset in range(start, len(state)):
            if monotonic() >= deadline:
                raise TimeoutError
            floor, members = state[offset]
            if floor not in target_set or floor in closed or not members or len(set(members)) != len(members):
                return None
            if used.intersection(members) or any(s not in sources for s in members):
                return None
            template = group(floor, members, floor not in consumed_floors)
            if template is None:
                return None
            task = dict(template, task_no=offset+1)
            tasks.append(task)
            used.update(members)
            consumed_floors.add(floor)
            if not task['returns_full_pallet']:
                closed.add(floor)
            score = (score[0] - (0 if task['returns_full_pallet'] else len(members)),
                     score[1]+task['manual_boxes'], score[2]+task['regroupings'], 0, score[4]+task['distance_mm'])
            if prefix_cache_size:
                prefixes[state[:offset+1]] = (frozenset(used), frozenset(closed), frozenset(consumed_floors), tuple(tasks), score)
                if len(prefixes) > prefix_cache_size:
                    prefixes.popitem(last=False)
        return dict(score=score, tasks=tasks)

    evaluate.source_targets = {s:tuple(t for t in targets if permitted(indices,t)) for s,indices in sources.items()}
    evaluate.cache_stats = lambda: dict(metrics, group_cache=group.cache_info()._asdict(), prefix_size=len(prefixes),
                                       permissions=permitted.cache_info()._asdict())
    return evaluate


def decode(tasks, stock):
    """明确过道承载托盘；每行货物直接进入最终底托，不设置散箱中转。"""
    for task in tasks:
        number = task['task_no']
        buffers = [f'aisle:{number}:{n}' for n in range(len(task['pallets']))]
        base = f'aisle:{number}:new' if task['repack'] else buffers[task['base_index']]
        events = []
        for n, indices in enumerate(task['pallets']):
            source = stock[indices[0]]['slot_id']
            events.append(dict(action='pallet', source=source, target=buffers[n], row_indices=indices))
        for n, indices in enumerate(task['pallets']):
            if buffers[n] != base:
                events.append(dict(action='boxes', source=buffers[n], target=base, row_indices=indices))
        events.append(dict(action='pallet', source=base, target=task['destination_slot'], row_indices=task['row_indices']))
        task['events'] = events
        flows = []
        for source, indices in zip(task['source_slots'], task['pallets']):
            flows.append(dict(step_no=len(flows) + 1, source_slot=source, destination_slot=task['floor_slot'],
                              row_indices=indices, details=[deepcopy(stock[i]) for i in indices]))
        if task['returns_full_pallet']:
            flows.append(dict(step_no=len(flows) + 1, source_slot=task['floor_slot'],
                              destination_slot=task['return_origin'], row_indices=task['row_indices'],
                              details=[deepcopy(stock[i]) for i in task['row_indices']]))
        task['flows'] = flows
        for flow in flows:
            flow['source_location'] = location_code(flow['source_slot'])
            flow['destination_location'] = location_code(flow['destination_slot'])
        for key in ('source', 'floor', 'destination', 'base'):
            task[key + '_location'] = location_code(task[key + '_slot'])
        task['source_locations'] = [location_code(s) for s in task['source_slots']]
        task['steps'] = [f"将参与托盘整体移至一层{task['floor_location']}旁的过道作业点；需{task['aisle_pallets']}个托盘位",
                         '将货物直接重新码放到新底托' if task['repack'] else f"将其他原托货物直接追加至底托{task['base_location']}",
                         f"将完成后的托盘放至{task['destination_location']}，移走空托并清空过道"]


def replay(stock, tasks, layout):
    """从输入逐行重放，独立核对占用、整托搬运和实际搬箱，不以求解目标自证。"""
    positions = {i: r['slot_id'] for i, r in enumerate(stock) if r['base_quantity']}
    manual, regroup, down, distance_mm, seen = Fraction(0), 0, 0, 0, set()
    closed = set()
    for task in tasks:
        ids = set(task['row_indices'])
        if task['floor_slot'] in closed or task['return_origin'] != task['source_slots'][0]:
            raise RuntimeError('一层组合重复使用或未回原高层位')
        if len(ids) != len(task['row_indices']) or seen.intersection(task['source_slots']):
            raise RuntimeError('深度移库重复使用源托或库存行')
        seen.update(task['source_slots'])
        expected_ids = {i for i, p in positions.items() if p == task['floor_slot']}
        original_pallets = [set(expected_ids)] if expected_ids else []
        for source in task['source_slots']:
            expected = {i for i, r in enumerate(stock) if r['base_quantity'] and r['slot_id'] == source}
            if not expected or layout.slots[source]['level'] <= 1 or not expected <= ids or any(positions[i] != source for i in expected):
                raise RuntimeError('高层源托未整体处理或已被移动')
            expected_ids |= expected
            original_pallets.append(expected)
        if expected_ids != ids:
            raise RuntimeError('组合库存行不完整')
        for a, pallet in enumerate(original_pallets):
            for other in original_pallets[a + 1:]:
                if any(stock[i]['sku_id'] == stock[j]['sku_id'] and batch_key(stock[i]) != batch_key(stock[j])
                       for i in pallet for j in other):
                    raise RuntimeError('禁止新增同SKU不同批次混装')
        for event in task['events']:
            moving = set(event['row_indices'])
            if not moving <= ids:
                raise RuntimeError('动作包含组合外库存')
            at_source = {i for i, p in positions.items() if p == event['source']}
            if not moving or not moving <= at_source:
                raise RuntimeError('动作源位置与库存不一致')
            if event['action'] == 'pallet' and moving != at_source:
                raise RuntimeError('整托运输不允许遗漏库存行')
            if event['action'] == 'boxes':
                if not event['target'].startswith('aisle:'):
                    raise RuntimeError('搬箱必须直接进入过道底托')
                manual += sum((stock[i]['boxes'] for i in moving), Fraction(0))
            elif event['action'] != 'pallet':
                raise RuntimeError('未知移库动作')
            if event['target'] in layout.slots:
                if any(p == event['target'] for p in positions.values()) or not allowed(stock, moving, event['target'], layout):
                    raise RuntimeError('目标货位被占用或不符合存放规则')
            for i in moving:
                positions[i] = event['target']
        if any(isinstance(p, str) and p.startswith('aisle:') for p in positions.values()):
            raise RuntimeError('本组结束后过道未清空')
        rows = [stock[i] for i in ids]
        total = sum((r['boxes'] for r in rows), Fraction(0))
        skus = {r['sku_id'] for r in rows}
        if len({r['owner_code'] for r in rows}) != 1 or len(skus) > 6 or total > min(r['capacity'] for r in rows):
            raise RuntimeError('组合货主、SKU数或容量不合法')
        # 独立按参与SKU的保守规格重算摆放上界。
        if len(skus) == 1:
            per = min(r['boxes_per_layer'] for r in rows)
            height = -(-total // per)
        else:
            half = min(r['boxes_per_layer'] // 2 for r in rows)
            if not half:
                raise RuntimeError('半层容量为0')
            counts = defaultdict(Fraction)
            for r in rows:
                counts[r['sku_id']] += r['boxes']
            height = (sum(-(-q // half) for q in counts.values()) + 1) // 2
        if height > min(r['max_stack_layers'] for r in rows):
            raise RuntimeError('组合超过叠放层数')
        repacked = any(e['action'] == 'boxes' and e['target'].endswith(':new') for e in task['events'])
        if not repacked and len(skus) > 1:
            append_height = 0
            for pallet in original_pallets:
                counts = defaultdict(Fraction)
                for i in pallet:
                    counts[stock[i]['sku_id']] += stock[i]['boxes']
                append_height += (sum(-(-q // half) for q in counts.values()) + 1) // 2
            if append_height > min(r['max_stack_layers'] for r in rows):
                raise RuntimeError('直接追加超过保守叠放层数')
        destination = task['destination_slot']
        if any(positions[i] != destination for i in ids):
            raise RuntimeError('动作最终去向与任务不一致')
        full = len(skus) == 1 and total == min(r['capacity'] for r in rows)
        if full and destination != task['return_origin'] or not full and layout.slots[destination]['level'] != 1:
            raise RuntimeError('整托回原高层或尾托留一层规则不满足')
        down += 0 if full else len(task['source_slots'])
        regroup += int(repacked)
        if not full:
            closed.add(task['floor_slot'])
        distance_mm += sum(round(layout.leg(s, task['floor_slot'])['distance'] * 1000) for s in task['source_slots'])
        if full:
            distance_mm += round(layout.leg(task['floor_slot'], destination)['distance'] * 1000)
    after = deepcopy(stock)
    for i, position in positions.items():
        if position != stock[i]['slot_id']:
            after[i].update({k: v for k, v in layout.slots[position].items()
                             if k not in ('project_name', 'project_code', 'warehouse_code')})
            after[i]['location_code'] = location_code(position)
    for a, b in zip(stock, after):
        if any(a.get(k) != b.get(k) for k in ('base_quantity', 'owner_code', 'project_name', 'sku_id', 'batch_no', 'timestamp', 'conversion_ratio')):
            raise RuntimeError('库存数量或身份发生改变')
    return after, (-down, manual, regroup, 0, distance_mm)


def plan(inventory, specs, layout, project, options=None):
    options = DeepOptions.model_validate(options or {}).model_dump()
    deadline = monotonic() + options['time_limit_s']
    stock = prepare_inventory(inventory, specs, layout, project)
    sources, floors, targets, skipped = prepare(stock, layout, project)
    exact = options['backend'] in ('ortools', 'ortools_packing')
    if exact:
        if options['backend'] == 'ortools_packing':
            from solvers.warehouse_deep_relocation_packing import solve
        else:
            from solvers.warehouse_deep_relocation_ortools import solve
        state, optimality, stats = solve(stock, layout, sources, floors, targets, options, deadline)
        # 求解预算结束后仍须完成解码和独立动作核验。
        evaluate = evaluator(stock, layout, sources, floors, targets, float('inf'))
        result = evaluate(state)
        if result is None:
            raise RuntimeError('深度移库OR-Tools解不符合分组或执行顺序规则')
        values = stats.get('objective_values')
        if values is not None and tuple(values) != (result['score'][0], result['score'][1] * stats['quantity_scale'], *result['score'][2:]):
            raise RuntimeError('深度移库OR-Tools模型目标与动作不一致')
    else:
        evaluate = evaluator(stock, layout, sources, floors, targets, deadline)
        from solvers.warehouse_relocation_vns import solve
        small_first = sorted(sources, key=lambda s: (sum(stock[i]['boxes'] for i in sources[s]), s))
        result, stats = solve(evaluate, sources, targets, deadline, seed=options['seed'], source_orders=[small_first],
                              source_targets=evaluate.source_targets)
        stats['evaluation'] = evaluate.cache_stats()
        optimality = 'not_proven'
    tasks = deepcopy(result['tasks'])
    decode(tasks, stock)
    after, checked_score = replay(stock, tasks, layout)
    if checked_score != result['score']:
        raise RuntimeError('深度移库独立目标核对失败')
    before_slots = {r['slot_id'] for r in stock if r['base_quantity'] and r['slot_id'] in layout.slots}
    after_slots = {r['slot_id'] for r in after if r['base_quantity'] and r['slot_id'] in layout.slots}
    selected = {s for t in tasks for s in t['source_slots']}
    algorithm = 'OR-Tools ' + stats['engine'] if exact else 'VNS'
    skipped += [dict(slot_id=s, reason=unselected_reason(s, stock, layout, sources, floors, targets) if exact
                     else '本次VNS未选入，不表示不可行') for s in sources if s not in selected]
    if exact:
        skipped += [dict(slot_id=s, reason='本托参与合成整托并回原高层，不计完整下移')
                    for t in tasks if t['returns_full_pallet'] for s in t['source_slots']]
    down = -checked_score[0]
    proven = exact and any(p['name'] == 'down_count' and p['proven'] for p in stats['phases'])
    proof = '已证明五级词典序最优' if optimality == 'optimal' else '已证明最大下移数，其余目标未全部证明最优' if proven else '未证明最优'
    remaining = f"；尚有{len(sources) - down}托未最终留在一层，下移数上界为{stats['down_count_bound']}托" if exact and down < len(sources) else ''
    return dict(status='feasible', mode='deep', algorithm=algorithm, optimality=optimality, options=options,
                tasks=tasks, remaining_inventory=after, skipped=skipped, search_stats=stats,
                summary=dict(task_count=len(tasks), down_count=down, source_count=len(sources),
                             down_count_proven=proven, down_count_bound=stats.get('down_count_bound', len(sources)),
                             manual_boxes=checked_score[1], regroupings=checked_score[2], temporary_transfers=0,
                             net_saved_slots=len(before_slots) - len(after_slots),
                             occupied_before=len(before_slots), occupied_after=len(after_slots),
                             total_distance=checked_score[4] / 1000,
                             pallet_moves=sum(t['pallet_moves'] for t in tasks),
                             returned_full_pallets=sum(t['returns_full_pallet'] for t in tasks),
                             aisle_pallets=max((t['aisle_pallets'] for t in tasks), default=0)),
                warnings=([f'{algorithm}：{proof}；整数化保留箱数有理数精度，距离按毫米计量。'] if exact else ['VNS未证明全局最优；线程数和MIP间隙不作用于本启发式。']) + [
                          '每组串行作业，现场选择能容纳所列托盘数的过道作业点，完成后清空；摆放层数为保守预估。',
                          '运输距离不含未指定坐标的过道内部运输；输出为建议，未回写库存。'],
                message=f'已找到可完整下移{down}托的深度移库建议，{proof}{remaining}')
