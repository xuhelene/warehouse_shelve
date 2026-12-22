"""快速移库的层数、批次、整托回高层、任务互斥及保存回归。"""
from copy import deepcopy
from fractions import Fraction
from time import monotonic

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps import relocation_api
from core.business_settings import BusinessSettings
from core.location_borrowing import BorrowingSettings
from core.warehouse_layout import WarehouseLayout
from modules.relocation.planning_service import plan
from modules.relocation.quick_model import prepare_inventory
from tests.test_acceptance_requirements import item, specs
from tests.test_inbound_copt import engine

PROJECT = '老窖城配项目'
SCOPE = dict(org_code='12',warehouse_code='WH01',project_code='12')
OPTIONS = dict(backend='heuristic',max_distance_m=100,max_manual_boxes=10,max_tasks=10,time_limit_s=10,threads=1)


@pytest.fixture(autouse=True)
def owners(monkeypatch):
    monkeypatch.setattr('apps.warehouse_data.find_owner',lambda r:dict(name=r['owner_code'],aliases=[]))
    monkeypatch.setattr('core.settings_scope.migrate_legacy',lambda:None)


def execute(rows, backend='heuristic', cap=40, height=5, per_layer=8, **options):
    layout = WarehouseLayout()
    for v in layout.slots.values():
        v['project_name'] = PROJECT
    original = deepcopy(rows)
    data = [dict(s,每层箱数=str(per_layer),每托最大叠放层数=str(height))
            for s in specs({(r['owner_code'],r['sku_id']):cap for r in rows})]
    stock = prepare_inventory(rows,data,layout)
    result = plan(stock,layout,PROJECT,{**OPTIONS,'backend':backend,**options})
    assert original==rows
    assert [r['base_quantity'] for r in stock]==[r['base_quantity'] for r in result['remaining_inventory']]
    return result


@pytest.mark.parametrize('backend',['heuristic','ortools','copt'])
@pytest.mark.parametrize('source,floor,high_base',[(4,20,False),(28,4,True)])
def test_two_base_directions(engine,monkeypatch,backend,source,floor,high_base):
    if backend=='copt':
        from solvers import warehouse_relocation_copt as c,warehouse_inbound_copt as original
        monkeypatch.setattr(c,'load_copt',original.load_copt)
        monkeypatch.setattr(c,'create_env',original.create_env)
    result = execute([item('A',source,'C15-1-2'),item('B',floor,'C15-1-1')],backend)
    assert result['summary']['net_saved_slots']==1
    t = result['tasks'][0]
    assert t['requires_buffer']==high_base
    assert t['manual_boxes']==min(source,floor)
    assert t['destination_slot']=='C15-1-1'
    assert all(r['slot_id']=='C15-1-1' for r in result['remaining_inventory'])
    assert t['base_layers']+t['added_layers']<=t['max_layers']


@pytest.mark.parametrize('backend',['heuristic','ortools','copt'])
def test_full_same_sku_returns_to_original_high(engine,monkeypatch,backend):
    if backend=='copt':
        from solvers import warehouse_relocation_copt as c,warehouse_inbound_copt as original
        monkeypatch.setattr(c,'load_copt',original.load_copt)
        monkeypatch.setattr(c,'create_env',original.create_env)
    r = execute([item('A',24,'C15-1-2'),item('A',8,'C15-1-1')],backend,cap=32,height=4)
    t = r['tasks'][0]
    assert t['returns_full_pallet']
    assert t['freed_slot']=='C15-1-1' and t['destination_slot']=='C15-1-2'
    assert t['total_distance']==pytest.approx(2*t['source_to_floor_distance'])
    assert all(x['slot_id']=='C15-1-2' for x in r['remaining_inventory'])
    assert r['summary']['occupied_before']==2 and r['summary']['occupied_after']==1


@pytest.mark.parametrize('extra',[
    {'batch_no':'OTHER'}, {'timestamp':'2026-01-02'},
    {'available_base_quantity':'0'}, {'available_base_quantity':''},
    {'locked_base_quantity':'1'}, {'frozen_base_quantity':'1'}, {'unqualified_base_quantity':'1'}])
def test_batch_and_unavailable_stock_are_not_moved(extra):
    a = dict(item('A',4,'C15-1-2'),**extra)
    r = execute([a,item('A',20,'C15-1-1')])
    assert not r['tasks']
    assert [x['slot_id'] for x in r['remaining_inventory']]==['C15-1-2','C15-1-1']


def test_same_batch_number_overrides_date():
    r=execute([dict(item('A',4,'C15-1-2',ts='2025-12-01'),batch_no='L1'),
               dict(item('A',20,'C15-1-1'),batch_no='L1')])
    assert len(r['tasks'])==1


@pytest.mark.parametrize('per_layer,source,floor',[(5,15,5),(5,5,15),(7,21,7),(1,3,1),(8,24,8),(6,20,4),(6,4,20),(5,13,7)])
def test_same_sku_uses_whole_layers_to_form_full_pallet(per_layer,source,floor):
    r=execute([item('A',source,'C15-1-2'),item('A',floor,'C15-1-1')],cap=per_layer*4,height=4,per_layer=per_layer)
    t=r['tasks'][0]
    assert t['returns_full_pallet'] and t['destination_slot']=='C15-1-2'
    assert t['final_layers']==4 and t['manual_boxes']==min(source,floor)


@pytest.mark.parametrize('source,floor,base,added,step',[(20,3,4,0,2),(3,20,4,0,1),(14,4,3,0,2),(12,6,2,1,None)])
def test_same_sku_fills_top_layer_first(source,floor,base,added,step):
    r=execute([item('A',source,'C15-1-2'),item('A',floor,'C15-1-1')],cap=24,height=4,per_layer=6)
    t=r['tasks'][0]
    assert (t['base_layers'],t['added_layers'],t['final_layers'])==(base,added,base+added)
    assert not t['returns_full_pallet'] and t['destination_slot']=='C15-1-1'
    assert [i for i,s in enumerate(t['steps']) if '先补满底托顶层' in s]==([] if step is None else [step])


def test_same_sku_height_limit_and_odd_mixed_pallets_stay_conservative():
    r=execute([item('A',13,'C15-1-2'),item('A',8,'C15-1-1')],cap=30,height=4,per_layer=5)
    assert not r['tasks'] and r['pair_rejections']['整层叠放空间不足']==1  # 共21箱需5层
    r=execute([item('A',20,'C15-1-2'),item('B',4,'C15-1-1')],cap=24,height=4,per_layer=6)
    assert not r['tasks'] and r['pair_rejections']['整层叠放空间不足']==1  # 混托不共享余位
    r=execute([item('A',15,'C15-1-2'),item('B',5,'C15-1-1')],cap=20,height=4,per_layer=5)
    assert not r['tasks'] and r['pair_rejections']['整层叠放空间不足']==1  # 混托仍按每半层2箱
    r=execute([item('A',2,'C15-1-2'),item('B',1,'C15-1-1')],cap=4,height=4,per_layer=1)
    assert not r['tasks'] and r['pair_rejections']['每层仅1箱的SKU不可混托']==1


def test_partial_top_layers_are_not_shared():
    r=execute([item('A',20,'C15-1-2'),item('B',20,'C15-1-1')])
    assert not r['tasks']
    assert r['pair_rejections']['整层叠放空间不足']==1


def test_mixed_floor_layers_count_each_sku_separately():
    r=execute([item('C',12,'C15-1-2'),item('A',1,'C15-1-1'),item('B',15,'C15-1-1')],cap=32,height=4)
    assert not r['tasks']  # bottom: ceil((ceil(1/4)+ceil(15/4))/2)=3; addition: 2.


@pytest.mark.parametrize('options',[{'max_distance_m':0.1},{'max_manual_boxes':3}])
def test_limits(options):
    assert not execute([item('A',4,'C15-1-2'),item('B',20,'C15-2-1')],**options)['tasks']


def test_fractional_box_limit_is_inclusive():
    r=execute([item('A',0.3,'C15-1-2'),item('B',20,'C15-1-1')],max_manual_boxes=0.3)
    assert len(r['tasks'])==1


def test_floor_used_once_and_other_project_preserved():
    rows=[item('A',4,'C15-1-2'),item('C',4,'C15-2-2'),item('B',20,'C15-1-1'),
          item('D',2,'C16-1-1',project='泸州荆楚项目')]
    r=execute(rows)
    assert len(r['tasks'])==1
    assert r['remaining_inventory'][-1]['slot_id']=='C16-1-1'
    assert r['remaining_inventory'][-1]['project_name']=='泸州荆楚项目'


def test_borrowed_destination_preserves_project():
    layout=WarehouseLayout()
    for s in ('C15-1-1','C15-1-2'):
        layout.slots[s]['project_name']='其他项目'
    layout.borrowed_slots={'C15-1-1','C15-1-2'}
    data=[dict(s,每层箱数='8',每托最大叠放层数='5') for s in specs({('O','A'):40,('O','B'):40})]
    stock=prepare_inventory([item('A',4,'C15-1-2'),item('B',20,'C15-1-1')],data,layout)
    r=plan(stock,layout,PROJECT,OPTIONS)
    assert len(r['tasks'])==1
    assert all(x['project_name']==PROJECT for x in r['remaining_inventory'])


def test_dedicated_area_is_enforced():
    from core.business_settings import apply_rules,ShelfRule
    layout=WarehouseLayout()
    data=[dict(s,每层箱数='8',每托最大叠放层数='5') for s in specs({('O','A'):40,('O','B'):40})]
    stock=prepare_inventory([item('A',4,'C15-1-2'),item('B',20,'C15-2-1')],data,layout)
    rule=ShelfRule(warehouse_code='WH01',kind='sku',code='A',rack_start=15,rack_end=15,column_start=1,column_end=1,level_start=1,level_end=5)
    apply_rules(layout,stock,BusinessSettings(rules=[rule]))
    assert not plan(stock,layout,PROJECT,OPTIONS)['tasks']


def test_skip_reasons_are_specific():
    rows=[item('A',4,'C15-1-2'),item('B',20,'C15-1-1'),item('C',5,'C15-1-3'),   # 一层被本批其他任务占用
          item('D',38,'C15-3-2'),item('E',30,'C15-3-1'),                        # 超过托含量
          item('F',4,'C15-9-2'),                                                # 范围内没有一层托盘
          item('G',2,'C15-1-4'),item('H',2,'C15-1-4'),                          # 高层多SKU
          item('I',40,'C15-1-5'),item('J',41,'C15-5-2')]                        # 满托、超量
    r=execute(rows,max_distance_m=0)
    reasons={x['slot_id']:x['reason'] for x in r['skipped']}
    assert [t['source_slot'] for t in r['tasks']]==['C15-1-2']
    assert '已被本批其他任务使用' in reasons['C15-1-3']
    assert reasons['C15-3-2']=='搬运范围内1个一层托盘均不可合并：合并后超过托含量（1个）'
    assert reasons['C15-9-2']=='搬运范围内没有同货主且可参与移库的一层未满托盘'
    assert '多SKU混托' in reasons['C15-1-4']
    assert 'C15-1-5' not in reasons and r['full_pallet_count']==1
    assert '超过托含量' in reasons['C15-5-2'] and r['skipped'][-1]['slot_id']=='C15-5-2'


def test_task_limit_skip_reason():
    r=execute([item('A',4,'C15-1-2'),item('B',20,'C15-1-1'),item('C',5,'C15-3-2'),item('D',20,'C15-3-1')],max_distance_m=0,max_tasks=1)
    assert r['skipped']==[dict(slot_id='C15-3-2',reason='可以合并，但本批已达最多任务数1')]


def test_conflicting_spec_is_skipped():
    layout=WarehouseLayout()
    data=specs({('O','A'):40,('O','B'):40})
    data.append(dict(data[0],每层箱数=''))
    stock=prepare_inventory([item('A',4,'C15-1-2'),item('B',20,'C15-1-1')],data,layout)
    assert not plan(stock,layout,PROJECT,OPTIONS)['tasks']


@pytest.mark.parametrize('backend',['heuristic','ortools','copt'])
def test_fewer_boxes_come_before_shorter_distance(engine,monkeypatch,backend):
    if backend=='copt':
        from solvers import warehouse_relocation_copt as c,warehouse_inbound_copt as original
        monkeypatch.setattr(c,'load_copt',original.load_copt)
        monkeypatch.setattr(c,'create_env',original.create_env)
    # 同列12箱对11箱须搬11箱；相隔一列的一层仅1箱，两种情况均按较少一托计搬箱量。
    r=execute([item('A',12,'C15-1-2'),item('B',11,'C15-1-1'),
               item('C',20,'C15-3-2'),item('D',1,'C15-4-1')],backend,max_distance_m=1.15,max_manual_boxes=None,max_tasks=1)
    t=r['tasks'][0]
    assert (t['source_slot'],t['floor_slot'],t['manual_boxes'])==('C15-3-2','C15-4-1',1)
    # 搬箱量相同时选较近的。
    r=execute([item('A',4,'C15-1-2'),item('B',4,'C15-1-3'),item('C',20,'C15-1-1')],backend,max_tasks=1)
    assert r['tasks'][0]['source_slot']=='C15-1-2'


@pytest.mark.parametrize('stage',['solve','dispose'])
def test_copt_native_error_is_saved_as_failed_result(tmp_path,monkeypatch,stage):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from solvers import warehouse_relocation_copt as c
    class CoptError(Exception):
        pass
    model=MagicMock(hasmipsol=0)
    model.addVar.return_value=1
    getattr(model,stage).side_effect=CoptError('许可中断')
    monkeypatch.setattr(c,'load_copt',lambda:(SimpleNamespace(quicksum=sum),MagicMock()))
    monkeypatch.setattr(c,'create_env',lambda cp:SimpleNamespace(createModel=lambda name:model,close=lambda:None))
    monkeypatch.setattr(relocation_api,'runtime_path',lambda p:tmp_path/p)
    monkeypatch.setattr(relocation_api,'read_settings',lambda:BusinessSettings())
    monkeypatch.setattr(relocation_api,'read_borrowing',lambda:BorrowingSettings())
    monkeypatch.setattr(relocation_api,'load_specs',lambda:dict(rows=[dict(s,每层箱数='8',每托最大叠放层数='5') for s in specs({('O','A'):40,('O','B'):40})]))
    monkeypatch.setattr(relocation_api,'read_solver_settings',lambda:dict(relocation=dict(backend='copt',time_limit_s=10,threads=1,mip_gap=0,layer_weight=1)))
    app=FastAPI();app.include_router(relocation_api.router)
    response=TestClient(app).post('/api/relocation/plan',json=dict(settings_scope=SCOPE,
        inventory=[item('A',4,'C15-1-2'),item('B',20,'C15-1-1')],options=dict(max_columns=0,max_tasks=10)))
    assert response.status_code==200,response.text
    r=response.json()
    assert r['status']=='failed' and '许可中断' in r['message'] and not r['tasks']
    assert (tmp_path/'results/relocation'/r['run_id']/'result.json').exists()


def test_ortools_batch_selection_and_greedy_are_disclosed():
    from solvers import warehouse_relocation_heuristic as h,warehouse_relocation_ortools as o
    pairs=[dict(source_slot=s,floor_slot=f,source_to_floor_distance=d,total_distance=d,manual_boxes=Fraction(1),pallet_moves=1)
           for s,f,d in [('S1','F1',1),('S1','F2',2),('S2','F1',2)]]
    assert len(h.solve(pairs,OPTIONS,monotonic()+10)[0])==1
    assert len(o.solve(pairs,OPTIONS,monotonic()+10)[0])==2


def test_api_validation_saved_result_and_readback(tmp_path,monkeypatch):
    monkeypatch.setattr(relocation_api,'runtime_path',lambda p:tmp_path/p)
    monkeypatch.setattr(relocation_api,'read_settings',lambda:BusinessSettings())
    monkeypatch.setattr(relocation_api,'read_borrowing',lambda:BorrowingSettings())
    app=FastAPI();app.include_router(relocation_api.router);client=TestClient(app)
    data=[dict(s,每层箱数='8',每托最大叠放层数='5') for s in specs({('O','A'):40,('O','B'):40})]
    monkeypatch.setattr(relocation_api,'load_specs',lambda:dict(rows=data))
    monkeypatch.setattr(relocation_api,'read_solver_settings',lambda:dict(relocation=dict(backend='heuristic',time_limit_s=10,threads=1,mip_gap=0,layer_weight=1)))
    payload=dict(settings_scope=SCOPE,inventory=[item('A',4,'C15-1-2'),item('B',20,'C15-1-1')],options=dict(max_columns=0,max_tasks=10))
    response=client.post('/api/relocation/plan',json=payload)
    assert response.status_code==200,response.text
    r=response.json();assert r['status']=='feasible',r
    assert r['summary']['net_saved_slots']==1
    assert r['column_pitch_m']==1.15 and r['options']['max_distance_m']==0
    assert r['options']['max_manual_boxes'] is None
    folder=tmp_path/'results/relocation'/r['run_id']
    assert (folder/'input.json').exists() and (folder/'result.json').exists()
    assert client.get('/api/relocation/runs/'+r['run_id']).json()==r
    assert client.get('/relocation-results/'+r['run_id']).status_code==200
    exported=client.get('/api/relocation/runs/'+r['run_id']+'/download')
    assert exported.status_code==200 and exported.content.startswith(b'PK')
    assert exported.headers['content-type']=='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    assert '.xlsx' in exported.headers['content-disposition']
    from io import BytesIO
    from openpyxl import load_workbook
    sheet=load_workbook(BytesIO(exported.content)).active
    assert sheet.max_row==3 and sheet.cell(2,9).value=='件'
    bad=deepcopy(payload);bad['options']['max_columns']=-1
    assert client.post('/api/relocation/plan',json=bad).status_code==422
    bad=deepcopy(payload);bad['settings_scope']['project_code']='ALL'
    assert client.post('/api/relocation/plan',json=bad).status_code==422
    assert client.get('/api/relocation/runs/bogus').status_code==404


def _api_plan(tmp_path,monkeypatch,inventory):
    monkeypatch.setattr(relocation_api,'runtime_path',lambda p:tmp_path/p)
    monkeypatch.setattr(relocation_api,'read_settings',lambda:BusinessSettings())
    monkeypatch.setattr(relocation_api,'read_borrowing',lambda:BorrowingSettings())
    monkeypatch.setattr(relocation_api,'load_specs',lambda:dict(rows=[dict(s,每层箱数='8',每托最大叠放层数='5') for s in specs({('O','A'):40,('O','B'):40})]))
    monkeypatch.setattr(relocation_api,'read_solver_settings',lambda:dict(relocation=dict(backend='heuristic',time_limit_s=10,threads=1,mip_gap=0,layer_weight=1)))
    app=FastAPI();app.include_router(relocation_api.router)
    response=TestClient(app).post('/api/relocation/plan',json=dict(settings_scope=SCOPE,inventory=inventory,options=dict(max_columns=0,max_tasks=10)))
    assert response.status_code==200,response.text
    return response.json()


BAD_ROWS=[({'base_unit':''},'缺少主单位'),({'available_base_quantity':'999'},'可用数量超过库存数量'),
          ({'available_base_quantity':'abc'},'可用数量数值无效'),({'conversion_ratio':'7'},'主单位或转换比不一致'),
          ({'slot_id':None,'location_code':'未知货位'},'货位无法对应到布局'),({'timestamp':''},'入库时间无效'),
          ({'locked_base_quantity':'abc'},'锁定数量数值无效')]


@pytest.mark.parametrize('extra,message',BAD_ROWS)
def test_other_project_bad_data_does_not_block_plan(tmp_path,monkeypatch,extra,message):
    bad=dict(item('A',3,'C16-1-1',project='泸州荆楚项目'),**extra)
    r=_api_plan(tmp_path,monkeypatch,[item('A',4,'C15-1-2'),item('B',20,'C15-1-1'),bad])
    assert r['status']=='feasible',r['message']
    assert len(r['tasks'])==1 and r['summary']['occupied_before']==(2 if 'slot_id' in extra else 3)
    assert any('未知货位' in w for w in r['warnings'])==('slot_id' in extra)
    kept=r['remaining_inventory'][-1]
    assert all(kept.get(k)==bad.get(k) for k in ('slot_id','sku_id','base_unit','project_name','timestamp'))


@pytest.mark.parametrize('extra,message',BAD_ROWS)
def test_current_project_bad_data_reports_location(tmp_path,monkeypatch,extra,message):
    bad=dict(item('A',3,'C15-9-1'),**extra)
    r=_api_plan(tmp_path,monkeypatch,[item('A',4,'C15-1-2'),item('B',20,'C15-1-1'),bad])
    assert r['status']=='failed' and message in r['message'],r['message']
    assert (extra.get('location_code') or bad.get('location_code') or 'C15-9-1') in r['message'] and 'SKU A' in r['message']


def test_all_current_project_problems_are_listed(tmp_path,monkeypatch):
    r=_api_plan(tmp_path,monkeypatch,[dict(item('A',4,'C15-1-2'),base_unit='',timestamp=''),dict(item('B',20,'C15-1-1'),available_base_quantity='x')])
    assert r['status']=='failed' and '2处' in r['message']
    assert all(m in r['message'] for m in ('缺少主单位','入库时间无效','可用数量数值无效'))


def test_unknown_owner_reports_location(tmp_path,monkeypatch):
    def missing(row):
        raise ValueError('货主未维护')
    monkeypatch.setattr('apps.warehouse_data.find_owner',missing)
    r=_api_plan(tmp_path,monkeypatch,[item('A',4,'C15-1-2'),item('B',20,'C15-1-1')])
    assert r['status']=='failed' and '2处' in r['message'] and 'SKU B：货主未维护' in r['message']


def test_other_project_invalid_quantity_still_fails(tmp_path,monkeypatch):
    bad=dict(item('Z',3,'C16-1-1',project='泸州荆楚项目'),base_quantity='x')
    assert _api_plan(tmp_path,monkeypatch,[item('A',4,'C15-1-2'),item('B',20,'C15-1-1'),bad])['status']=='failed'


def test_home_entry_and_page_assets():
    from apps.web_portal import app
    client=TestClient(app)
    home=client.get('/whshelve/')
    assert home.status_code==200 and '/whshelve/modules/relocation' in home.text
    page=client.get('/whshelve/modules/relocation')
    assert page.status_code==200 and '最大搬运距离（列）' in page.text
    assert 'specs-file' not in page.text and 'max-boxes' not in page.text and 'id="threads"' not in page.text
    assert 'id="layout"' in page.text
    assert '/static/relocation.js?' in page.text
    assert '/static/slotting.js' not in page.text
    assert 'id="tab-relocation"' in client.get('/whshelve/settings').text
    for name in ('relocation.js','relocation-entry.css','relocation-result.js'):
        assert client.get('/whshelve/static/'+name).status_code==200


def test_horizontal_limit_does_not_count_lifting():
    r=execute([item('A',4,'C15-1-5'),item('B',20,'C15-1-1')],max_distance_m=0)
    assert len(r['tasks'])==1
    assert r['tasks'][0]['total_distance']>0


def test_no_hidden_manual_box_limit():
    r=execute([item('A',16,'C15-1-2'),item('B',20,'C15-1-1')],height=6,max_manual_boxes=None)
    assert r['tasks'][0]['manual_boxes']==16


def test_relocation_settings_api_save_and_reload(tmp_path,monkeypatch):
    from apps.settings_api import router
    monkeypatch.setattr('core.settings_scope.runtime_path',lambda p:tmp_path/p)
    app=FastAPI();app.include_router(router);client=TestClient(app)
    query='?org_code=12&warehouse_code=WH01&project_code=12'
    r=client.post('/api/settings/relocation'+query,json=dict(backend='ortools',time_limit_s=17,threads=2,layer_weight=3))
    assert r.status_code==200,r.text
    assert r.json()['relocation']['time_limit_s']==17
    reloaded=client.get('/api/settings'+query).json()
    assert reloaded['relocation']['layer_weight']==3
    assert reloaded['slotting']['layer_weight']==1
