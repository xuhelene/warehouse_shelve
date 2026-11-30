from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest

from core import owner_catalog
from apps.warehouse_data import matching_specs, normalize_order


def content(rows):
    frame = pd.DataFrame(rows, columns=['仓库编码', '项目编码', '项目名称', '货主id', '货主名称', '别名', '货品id', '货品名称'])
    stream = BytesIO()
    frame.to_excel(stream, index=False, startrow=1)
    return stream.getvalue()


def record(owner='O', name='正式名称', alias='旧称', sku='001'):
    return ['WH', 'P', '项目', owner, name, alias, sku, '货品']


@pytest.fixture
def catalog(monkeypatch):
    document = owner_catalog.parse_catalog(content([record()]))
    monkeypatch.setattr(owner_catalog, 'read_catalog', lambda: document)
    return document


def test_customer_file():
    document = owner_catalog.parse_catalog(Path('data/货主清单.xlsx').read_bytes())
    assert len(document['rows']) == 315
    owners = {r['code']: r for r in document['rows']}
    assert len(owners) == 5
    assert owners['WHCP01']['aliases'] == ['城配-国窖']
    assert owners['WHCP03']['aliases'] == ['城配-特曲']
    assert any(r['sku_id'].startswith('000') for r in document['rows'])


def test_owner_id_controls_match_instead_of_order_name(catalog):
    order = dict(warehouse_code='WH', project_name='项目', owner_code='O', owner_name='完全不同的旧名称',
                 sku_id='001', quantity='0.5', unit='件')
    specs = [dict(编码='001', 所属项目='项目', 所属客户='正式名称', 主单位='瓶',
                  转换前单位2='瓶', **{'转换比.1':'6'}, 转换后单位2='件'),
             dict(编码='001', 所属项目='项目', 所属客户='其他货主', 主单位='瓶',
                  转换前单位2='瓶', **{'转换比.1':'12'}, 转换后单位2='件')]
    normalize_order(order, specs)
    assert order['base_quantity'] == 3
    assert order['conversion_ratio'] == 6
    specs[0]['所属客户'] = '旧称'
    assert matching_specs(order, specs) == [specs[0]]
    with pytest.raises(ValueError, match='未维护货主ID'):
        matching_specs(dict(order, owner_code='UNKNOWN'), specs)
    with pytest.raises(ValueError, match='缺少唯一有效'):
        normalize_order(order, specs[1:])


def test_explicit_sku_owner_id_has_priority(catalog):
    row = dict(warehouse_code='WH', project_name='项目', owner_code='O', sku_id='001')
    specs = [dict(编码='001', 货主id='O', 所属客户='无需匹配名称'), dict(编码='001', 货主id='P')]
    assert matching_specs(row, specs) == [specs[0]]


def test_import_validation_and_failed_update_preserve_previous(tmp_path, monkeypatch):
    monkeypatch.setattr(owner_catalog, 'runtime_path', lambda _: tmp_path / 'owners.json')
    document = owner_catalog.save_catalog(content([record(), record(sku='002')]))
    assert len(document['rows']) == 2
    original = (tmp_path / 'owners.json').read_bytes()
    for rows in ([record(), record()], [record(), record(name='冲突名称', sku='002')], [record(owner='')]):
        with pytest.raises(ValueError):
            owner_catalog.save_catalog(content(rows))
        assert (tmp_path / 'owners.json').read_bytes() == original


def test_read_saved_catalog_without_restart(tmp_path, monkeypatch):
    target = tmp_path / 'owners.json'
    source = tmp_path / 'owners.xlsx'
    source.write_bytes(content([record()]))
    monkeypatch.setattr(owner_catalog, 'default_input_path', lambda name: target if name.endswith('.json') else source)
    monkeypatch.setattr(owner_catalog, 'runtime_path', lambda _: target)
    assert owner_catalog.read_catalog()['rows'][0]['name'] == '正式名称'
    owner_catalog.save_catalog(content([record(name='新正式名称')]))
    assert owner_catalog.read_catalog()['rows'][0]['name'] == '新正式名称'


def test_owner_api_returns_catalog_and_reports_read_errors(catalog, monkeypatch):
    from fastapi import HTTPException
    from apps import owner_catalog_api as api
    monkeypatch.setattr(api, 'read_catalog', lambda: catalog)
    assert api.owners() == catalog
    def invalid():
        raise ValueError('货主清单无效')
    monkeypatch.setattr(api, 'read_catalog', invalid)
    with pytest.raises(HTTPException) as error:
        api.owners()
    assert error.value.status_code == 422
