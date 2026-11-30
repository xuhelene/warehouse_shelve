import pytest
from fastapi import HTTPException
from apps import warehouse_config_api as config
from core import warehouse_config


@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    monkeypatch.setattr(warehouse_config,"runtime_path",lambda _:tmp_path/"warehouse.json")
    monkeypatch.setattr(config,"migrate_legacy",lambda:None)


def test_offline_options_without_network():
    result=config.warehouse_config_options()
    assert result["offline"] is True
    assert {r["erpName"] for r in result["warehouses"]}=={"全部","老窖城配项目","泸州荆楚项目"}
    assert {r["warehouseCode"] for r in result["warehouses"]}=={"WH01"}


def test_save_preserves_selection_and_null():
    for selection in config.warehouse_config_options()["warehouses"]:
        assert config.update_warehouse_config(selection)["offline"] is True
        assert warehouse_config.read_warehouse_config()==selection
        assert warehouse_config.get_warehouse_params()["warehouseId"] is None


def test_reject_unlisted_project():
    selection=config.warehouse_config_options()["warehouses"][0]
    with pytest.raises(HTTPException):
        config.update_warehouse_config({**selection,"erpId":"invalid"})


def test_organization_and_warehouse_remain_unchanged():
    selection=config.warehouse_config_options()["warehouses"][0]
    warehouse_config.save_warehouse_config({**selection,"orgName":"武汉组织","warehouseName":"武汉仓"})
    result=config.warehouse_config_options()
    assert all(r["orgName"]=="武汉组织" and r["warehouseName"]=="武汉仓" for r in result["warehouses"])
