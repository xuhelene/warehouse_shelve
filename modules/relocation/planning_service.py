"""快速移库调度、结果及预计库存；不执行实际移库。"""
from copy import deepcopy
from fractions import Fraction
from math import lcm
from time import monotonic

from pydantic import BaseModel, ConfigDict, Field

from core.algorithm_settings import SolverSettings
from core.location_catalog import location_code
from modules.relocation.quick_model import candidates


class QuickOptions(SolverSettings):
    model_config = ConfigDict(extra='forbid',allow_inf_nan=False)
    max_distance_m: float = Field(ge=0)
    max_manual_boxes: float | None = Field(default=None,gt=0)
    max_tasks: int = Field(gt=0,le=100,strict=True)


def costs(pairs):
    quantities = [Fraction(p['manual_boxes']) for p in pairs]
    scale = lcm(*(q.denominator for q in quantities))
    values = [[1]*len(pairs), [int(q*scale) for q in quantities],
              [round(p['total_distance']*1000) for p in pairs], [p['pallet_moves'] for p in pairs]]
    if any(abs(v)>10**12 for row in values for v in row):
        raise ValueError('移库目标系数过大，请检查数量或距离')
    return values


def plan(stock, layout, project, options):
    options = QuickOptions.model_validate(options).model_dump()
    deadline = monotonic()+options['time_limit_s']
    pairs,skipped,rejections,source_count,full_pallets = candidates(stock,layout,project,options,deadline)
    if pairs:
        if options['backend']=='heuristic':
            from solvers.warehouse_relocation_heuristic import solve
        elif options['backend']=='ortools':
            from solvers.warehouse_relocation_ortools import solve
        else:
            from solvers.warehouse_relocation_copt import solve
        selected,optimality = solve(pairs,options,deadline)
        if not selected and optimality!='optimal':
            raise TimeoutError('时限内未生成移库任务，请增加时间或缩小范围')
    else:
        selected,optimality = [],'optimal'
    tasks,after = [],deepcopy(stock)
    used = set()
    for i in sorted(selected):
        p = deepcopy(pairs[i])
        slots = {p['source_slot'],p['floor_slot']}
        if used & slots:
            raise RuntimeError('移库方案包含重复货位')
        used |= slots
        for r in after:
            if r.get('slot_id') in slots and r['base_quantity']>0:
                r.update({k:v for k,v in layout.slots[p['destination_slot']].items()
                          if k not in ('project_name','project_code','warehouse_code')})
                r['location_code'] = location_code(p['destination_slot'])
        p['task_no'] = len(tasks)+1
        for key in ('source_slot','floor_slot','destination_slot','freed_slot','base_slot'):
            p[key.replace('_slot','_location')] = location_code(p[key])
        p['needs_site_check'] = True
        tasks.append(p)
    # Preserve row-level quantities, batch identities and input order.
    for original,predicted in zip(stock,after):
        for key in ('owner_code','project_name','sku_id','batch_no','timestamp','base_quantity','conversion_ratio'):
            if original.get(key)!=predicted.get(key):
                raise RuntimeError('移库结果改变了库存数量、批次或身份')
    before_slots = {r['slot_id'] for r in stock if r['base_quantity'] and not r.get('blocked') and not r.get('staging') and r.get('slot_id') in layout.slots}
    after_slots = {r['slot_id'] for r in after if r['base_quantity'] and not r.get('blocked') and not r.get('staging') and r.get('slot_id') in layout.slots}
    if len(before_slots)-len(after_slots)!=len(tasks):
        raise RuntimeError('移库货位节省核对失败')
    chosen_sources = {t['source_slot'] for t in tasks}
    unselected = []
    for slot in sorted({p['source_slot'] for p in pairs}-chosen_sources):
        if {p['floor_slot'] for p in pairs if p['source_slot']==slot}<=used:
            reason = '可合并的一层托盘已被本批其他任务使用，可在本批执行后重新规划'
        elif len(tasks)>=options['max_tasks']:
            reason = f"可以合并，但本批已达最多任务数{options['max_tasks']}"
        else:
            reason = '可以合并，但求解时限内未选入本批'
        unselected.append(dict(slot_id=slot,reason=reason))
    skipped = unselected+skipped
    warnings = ['层数按数量保守预估，作业前须核对实际剩余层数；预计库存不代表已执行库存。',
                '更换底托前须确认合法临时作业空间；本功能不自动执行或回写库存。',
                '距离统计为源位与一层之间的主运输距离（含整托回高层），未估算临时作业区搬运距离。']
    unmapped = [str(r.get('location_code') or r.get('slot_id') or '未填') for r in stock if r['base_quantity'] and r['project_name']!=project
                and not r.get('blocked') and not r.get('staging') and r.get('slot_id') not in layout.slots]
    if unmapped:
        warnings.append(f"其他项目有{len(unmapped)}条库存的货位无法对应到布局，未计入占用，作业前请核对：{'、'.join(sorted(set(unmapped)))}。")
    if options['backend']=='heuristic':
        warnings.append('启发式按搬箱量少、再就近的顺序选择，不保证本批任务数或全局最优；线程数不生效。')
    elif options['backend']=='ortools':
        warnings.append('OR-Tools SCIP固定单线程，线程数设置不生效。')
    if optimality!='optimal':
        warnings.append('本次未证明最优，请按已输出且互不冲突的任务核对实施。')
    return dict(status='feasible',mode='quick',optimality=optimality,options=options,tasks=tasks,
        skipped=skipped,pair_rejections=rejections,full_pallet_count=full_pallets,candidate_count=len(pairs),source_count=source_count,
        summary=dict(task_count=len(tasks),net_saved_slots=len(tasks),occupied_before=len(before_slots),occupied_after=len(after_slots),
                     manual_boxes=sum((t['manual_boxes'] for t in tasks),Fraction(0)),
                     pallet_moves=sum(t['pallet_moves'] for t in tasks),total_distance=sum(t['total_distance'] for t in tasks),
                     returned_full_pallets=sum(t['returns_full_pallet'] for t in tasks)),
        remaining_inventory=after,warnings=warnings,
        message=f'已生成{len(tasks)}项快速移库建议' if tasks else '当前范围内没有符合快速移库条件的组合')
