from io import BytesIO
from fractions import Fraction

import pytest
from openpyxl import load_workbook

from apps import relocation_api
from apps.warehouse_data import load_input
from modules.relocation.export import HEADERS, workbook_bytes


def row(slot='C15-1-2',base='1',batch='L1',**extra):
    return dict(warehouse_code='WH01',warehouse_name='中物流联众（武汉）仓',project_name='老窖城配项目',
                slot_id=slot,sku_id='0001',name='商品',base_unit='瓶',base_quantity=base,conversion_ratio='6',
                unit='瓶',quantity='999',boxes='999',batch_no=batch,**extra)


def test_columns_units_and_unrounded_quantity():
    result=dict(tasks=[dict(destination_slot='C15-1-1',details=[row(),row(base='2',batch='L2')])])
    sheet=load_workbook(BytesIO(workbook_bytes(result))).active
    assert list(next(sheet.values))==['仓库编码','仓库名称','项目名称','原货位','货品编号','货品名称',
                                    '主单位名称','主单位数量','操作单位名称','操作单位数量','转换率','目标货位','任务号','底托原货位']
    assert sheet.max_row==3 and sheet.max_column==14
    a=list(sheet.values)[1]
    assert a[:7]==('WH01','中物流联众（武汉）仓','老窖城配项目','01406-03-C-15-02-001','0001','商品','瓶')
    assert a[7:9]==(1,'件') and a[10:12]==(6,'01406-03-C-15-01-001')
    assert a[9]==pytest.approx(1/6) and list(sheet.values)[2][9]==pytest.approx(2/6)
    assert sheet.freeze_panes=='A2' and sheet.auto_filter.ref=='A1:N3'


def test_task_number_and_base_pallet():
    old='054-03-C-15-2-2-丙'
    result=dict(tasks=[
        dict(task_no=1,destination_slot='C15-1-1',base_slot='C15-1-2',base_location='01406-03-C-15-02-001',details=[row(),row(slot='C15-1-1')]),
        dict(task_no=2,destination_slot='C15-2-1',base_slot='C15-2-2',base_location='01406-03-C-15-02-002',
             details=[row(slot='C15-2-2',location_code=old),row(slot='C15-2-1')]),
        dict(destination_slot='C15-3-1',details=[row(slot='C15-3-1')])])
    a=list(load_workbook(BytesIO(workbook_bytes(result))).active.values)[1:]
    assert [r[12] for r in a]==[1,1,2,2,None]
    assert a[0][13]==a[1][13]==a[0][3]=='01406-03-C-15-02-001'
    assert a[2][13]==a[3][13]==a[2][3]==old  # 与原货位列编号一致
    assert not a[4][13]


def test_full_return_includes_same_location_row():
    result=dict(tasks=[dict(destination_slot='C15-1-2',returns_full_pallet=True,
                            details=[row(base='144'),row(slot='C15-1-1',base='48')])])
    a=list(load_workbook(BytesIO(workbook_bytes(result))).active.values)[1:]
    assert len(a)==2 and a[0][3]==a[0][11]=='01406-03-C-15-02-001'
    assert a[0][9]==24 and a[1][9]==8
    assert a[1][3]=='01406-03-C-15-01-001' and a[1][11]=='01406-03-C-15-02-001'


def test_text_is_not_excel_formula_and_missing_name_not_invented():
    detail=row();detail['name']='=1+1';detail.pop('warehouse_name')
    sheet=load_workbook(BytesIO(workbook_bytes(dict(tasks=[dict(destination_slot='C15-1-1',details=[detail])])))).active
    assert sheet['E2'].value=='0001' and sheet['E2'].data_type=='s'
    assert sheet['F2'].value=='=1+1' and sheet['F2'].data_type=='s'
    assert sheet['B2'].value is None


@pytest.mark.parametrize('ratio',['0','-1','invalid'])
def test_bad_conversion_does_not_generate_incorrect_units(ratio):
    detail=row();detail['conversion_ratio']=ratio
    with pytest.raises(ValueError,match='转换率无效'):
        workbook_bytes(dict(tasks=[dict(destination_slot='C15-1-1',details=[detail])]))


def test_empty_result_has_header_and_download_is_xlsx(monkeypatch):
    monkeypatch.setattr(relocation_api,'read_run',lambda run_id:dict(tasks=[]))
    response=relocation_api.download('a'*32)
    assert response.media_type=='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    assert response.headers['content-disposition'].endswith('.xlsx"')
    sheet=load_workbook(BytesIO(response.body)).active
    assert sheet.max_row==1 and list(next(sheet.values))==HEADERS


def test_snapshot_loader_preserves_warehouse_name():
    csv='货位编码,货品编码,货品名称,入库日期,库存总量(订单单位),订单单位,转换比,主单位数量,主单位,货主编码,项目名称,仓库编码,仓库名称\n01406-03-C-15-02-001,0001,商品,2026-09-01,0.166666667,件,6,1,瓶,O,老窖城配项目,WH01,中物流联众（武汉）仓\n'
    data=load_input('inventory',csv.encode('utf-8'),'stock.csv')
    assert data['rows'][0]['warehouse_name']=='中物流联众（武汉）仓'
    assert data['rows'][0]['warehouse_code']=='WH01'
