"""独立快速移库的文件快照入口、保存与结果页。"""
from datetime import datetime, timezone
from collections import defaultdict
import json
import re
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from apps.warehouse_data import load_specs
from apps.warehouse_service import _json_value, warehouse_snapshot
from core.business_settings import apply_rules, read_settings
from core.algorithm_settings import read_settings as read_solver_settings
from core.location_catalog import location_code, validate_projects, project_scope
from core.location_borrowing import read_settings as read_borrowing
from core.paths import resource_path, runtime_path
from core.settings_scope import resolve_scope, use_scope
from core.warehouse_layout import WarehouseLayout
from modules.relocation.planning_service import QuickOptions, plan
from modules.relocation.quick_model import prepare_inventory
from modules.relocation.deep_planning import DeepOptions, plan as plan_deep

router = APIRouter(tags=['relocation'])


class Workload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_columns: int = Field(ge=0,strict=True)
    max_tasks: int = Field(gt=0,le=100,strict=True)


def column_pitch(layout):
    racks = defaultdict(dict)
    for s in layout.slots.values():
        racks[s['rack']][s['column']] = layout.nodes[s['node']]
    values = []
    for columns in racks.values():
        ordered = sorted(columns)
        for a,b in zip(ordered,ordered[1:]):
            p,q = columns[a],columns[b]
            values.append((abs(p['x']-q['x'])+abs(p['y']-q['y']))/(b-a))
    if not values or min(values)<=0 or max(values)-min(values)>1e-6:
        raise ValueError('当前仓库列距不统一，无法将列数换算为搬运距离')
    return round(values[0],9)


class Request(BaseModel):
    model_config = ConfigDict(extra='forbid')
    inventory: list[dict] = Field(min_length=1)
    settings_scope: dict[str,str]
    options: Workload


class DeepRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    inventory: list[dict] = Field(min_length=1)
    settings_scope: dict[str,str]
    options: DeepOptions = Field(default_factory=DeepOptions)


def generate(request, output_root=None):
    deep = isinstance(request, DeepRequest)
    scope = resolve_scope(**request.settings_scope)
    if scope['project_code']=='ALL':
        raise ValueError('移库每次请选择一个具体项目')
    if any(r.get('warehouse_code')!=scope['warehouse_code'] for r in request.inventory):
        raise ValueError('库存仓库必须与所选仓库一致')
    projects = {r.get('project_name') for r in request.inventory if r.get('project_name') and project_scope(r['project_name'])==scope['project_code']}
    if len(projects)!=1:
        raise ValueError('当前库存中没有所选项目的唯一库存')
    project = next(iter(projects))
    with use_scope(scope):
        warehouse = warehouse_snapshot()
    run_id = uuid4().hex
    folder = (output_root or runtime_path('results/relocation')) / run_id
    folder.mkdir(parents=True)
    payload = request.model_dump()
    result = dict(run_id=run_id,operation='deep_relocation' if deep else 'quick_relocation',mode='deep' if deep else 'quick',project_name=project,settings_scope=scope,warehouse=warehouse,
                  status='failed',started_at=datetime.now(timezone.utc).isoformat(),tasks=[],warnings=[])
    with use_scope(scope):
        try:
            config = request.options.model_dump() if deep else read_solver_settings()['relocation']
            layout = WarehouseLayout(config['layer_weight'])
            if deep:
                options = config
            else:
                pitch = column_pitch(layout)
                options = QuickOptions.model_validate({**config,'max_distance_m':request.options.max_columns*pitch,
                                                       'max_tasks':request.options.max_tasks}).model_dump()
            selected = [r for r in request.inventory if r.get('project_name')==project]
            validate_projects(request.inventory,selected[:1],layout)
            borrowing = read_borrowing()
            layout.borrowed_slots = {s for s,v in layout.slots.items() if v['project_name']!=project and borrowing.enabled
                                      and any(r.contains(v) for r in borrowing.ranges)}
            layout.inbound_allowed = {s for s,v in layout.slots.items() if v['project_name']==project} | layout.borrowed_slots
            specs = load_specs()['rows']
            stock = prepare_inventory(request.inventory,specs,layout,project)
            apply_rules(layout,[r for r in stock if r['project_name']==project],read_settings())
            payload.update(specs=specs,effective_options=options,
                           location_borrowing=borrowing.model_dump(),business_settings=read_settings().model_dump())
            if deep:
                result.update(plan_deep(request.inventory,specs,layout,project,options))
            else:
                result.update(plan(stock,layout,project,options))
                payload['column_pitch_m'] = pitch
            for row in result['skipped']:
                if row.get('slot_id'):
                    row.setdefault('location_code',location_code(row['slot_id']))
            if not deep:
                result.update(max_columns=request.options.max_columns,column_pitch_m=pitch)
        except (ValueError,RuntimeError,TimeoutError,OSError,ImportError,KeyError,TypeError) as error:
            result.update(status='failed',message=str(error))
    result['finished_at'] = datetime.now(timezone.utc).isoformat()
    (folder/'input.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=_json_value),encoding='utf-8')
    text = json.dumps(result,ensure_ascii=False,indent=2,default=_json_value)
    (folder/'result.json').write_text(text,encoding='utf-8')
    return json.loads(text)


@router.post('/api/relocation/plan')
async def quick_plan(request: Request):
    try:
        return await run_in_threadpool(generate,request)
    except (ValueError,TypeError,OSError) as error:
        raise HTTPException(422,str(error)) from error


@router.post('/api/relocation/deep/plan')
async def deep_plan(request: DeepRequest):
    try:
        return await run_in_threadpool(generate,request)
    except (ValueError,TypeError,OSError) as error:
        raise HTTPException(422,str(error)) from error


@router.get('/api/relocation/runs/{run_id}')
def read_run(run_id: str):
    if not re.fullmatch('[a-f0-9]{32}',run_id):
        raise HTTPException(404,'移库结果不存在')
    file = runtime_path('results/relocation')/run_id/'result.json'
    if not file.exists():
        raise HTTPException(404,'移库结果不存在')
    result = json.loads(file.read_text(encoding='utf-8'))
    for row in result.get('skipped') or []:
        if row.get('slot_id'):
            row.setdefault('location_code',location_code(row['slot_id']))
    return result


@router.get('/api/relocation/runs/{run_id}/download')
def download(run_id: str):
    from modules.relocation.export import workbook_bytes
    try:
        content = workbook_bytes(read_run(run_id))
    except (ValueError,OverflowError) as error:
        raise HTTPException(422,str(error)) from error
    return Response(content,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition':f'attachment; filename="relocation-{run_id}.xlsx"'})


@router.get('/relocation-results/{run_id}')
def results_page(run_id: str):
    read_run(run_id)
    return FileResponse(resource_path('apps/static/relocation-result.html'),headers={'Cache-Control':'no-cache'})
