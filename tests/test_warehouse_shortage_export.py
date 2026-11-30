from io import BytesIO
from openpyxl import load_workbook
from apps import warehouse_service as service


def test_export_preserves_shortage_owner_sku_quantities_and_units(monkeypatch):
    shortages = [dict(project_name='老窖城配项目', order_no='SO-1', owner_code='KH-861', sku_code='0040016744',
                      sku_name='=商品名称', requested_quantity='24', fulfilled_quantity='0',
                      shortage_quantity='24', unit='瓶'),
                 dict(project_name='泸州荆楚项目', order_no='SO-1', owner_code='WHCP01', sku_code='40016744',
                      sku_name='商品', requested_quantity='630', fulfilled_quantity='177',
                      shortage_quantity='453', unit='瓶')]
    monkeypatch.setattr(service, 'read_run', lambda _: dict(operation='picking_path', picks=[], shortages=shortages))
    response = service.download_result_excel('test')
    book = load_workbook(BytesIO(response.body))
    assert book.sheetnames == ['出库拣货明细', '缺货明细']
    sheet = book['缺货明细']
    assert list(sheet.values)[1:] == [
        ('老窖城配项目', 'SO-1', 'KH-861', '0040016744', '=商品名称', 24, 0, 24, '瓶'),
        ('泸州荆楚项目', 'SO-1', 'WHCP01', '40016744', '商品', 630, 177, 453, '瓶')]
    assert sheet['E2'].data_type == 's'
    assert sheet.freeze_panes == 'A2'


def test_export_without_shortage_keeps_original_sheet(monkeypatch):
    monkeypatch.setattr(service, 'read_run', lambda _: dict(operation='picking_path', picks=[], shortages=[]))
    response = service.download_result_excel('test')
    assert load_workbook(BytesIO(response.body)).sheetnames == ['出库拣货明细']
