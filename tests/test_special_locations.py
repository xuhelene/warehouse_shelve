from copy import deepcopy
from io import BytesIO
from time import monotonic

import pandas as pd
import pytest

from apps.warehouse_data import load_input, prepare
from apps.warehouse_service import plan
from core.location_catalog import read_catalog, save_catalog
from core.warehouse_layout import WarehouseLayout
from solvers.warehouse_outbound_heuristic import solve
from test_project_locations import item, request, OLD, NEW


@pytest.fixture(autouse=True)
def synthetic_owner(monkeypatch):
    # 7.5：库存与订单需货主资料；用例使用合成货主O/P。
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))


def special(code="E001",qty="100",owner="O",project=OLD,available=None):
    row=item(project,code,qty)
    row.update(staging=code=="E001",owner_code=owner,timestamp="2025-01-01",
               available_base_quantity=qty if available is None else available)
    return row


def run(stock,qty="15",backend="heuristic"):
    layout=WarehouseLayout()
    inv,orders,capacities=prepare(stock,[item(qty=qty)],
        [dict(编码="A",货品名称="A",托含量="40",主单位="瓶",转换前单位1="瓶",转换比="1",转换后单位1="箱")],layout,"picking_path")
    if backend=="ortools":
        from solvers.warehouse_outbound_ortools import solve as exact
        return exact(inv,orders,capacities,layout,0,dict(time_limit_s=2,threads=1))
    return solve(inv,orders,capacities,layout,0,monotonic()+2)


@pytest.mark.parametrize("backend",["heuristic","ortools"])
def test_normal_stock_first_then_partial_e001(backend):
    result=run([item(qty="10"),special()],backend=backend)
    totals={slot:sum(float(r["base_quantity"]) for r in result["picks"] if r["slot_id"]==slot)
            for slot in ("C15-1-1","E001")}
    assert totals=={"C15-1-1":10,"E001":5}
    assert not result["shortages"]


def test_e001_older_does_not_replace_sufficient_normal_stock():
    result=run([item(qty="30"),special()])
    assert {r["slot_id"] for r in result["picks"]}=={"C15-1-1"}


def test_e001_only_has_zero_distance_and_multiple_trips():
    result=run([special()],qty="85")
    assert result["total_distance"]==0
    assert len(result["trips"])==3
    assert sum(float(r["base_quantity"]) for r in result["picks"])==85


def test_frozen_normal_stock_allows_e001_and_blocked_stock_is_never_picked():
    row=item(qty="30")
    row["available_base_quantity"]="0"
    result=run([row,special(qty="5"),special("WH0302djhw","1000")])
    assert {r["slot_id"] for r in result["picks"]}=={"E001"}
    assert result["shortages"][0]["shortage_quantity"]==10
    blocked=next(r for r in result["remaining_inventory"] if r["slot_id"]=="WH0302djhw")
    assert blocked["base_quantity"]==1000


def test_e001_allows_multiple_owners_and_exceeds_one_pallet():
    result=run([special(qty="100"),special(qty="100",owner="P")])
    assert all(r["owner_code"]=="O" for r in result["picks"])


def test_tail_priority_and_fifo_remain_before_e001():
    full=item(slot="C15-1-1",qty="40")
    full["timestamp"]="2024-01-01"
    tail=item(slot="C15-2-1",qty="10")
    result=run([full,tail,special()],qty="15")
    assert sum(float(r["base_quantity"]) for r in result["picks"] if r["slot_id"]=="C15-2-1")==10
    assert "E001" not in {r["slot_id"] for r in result["picks"]}
    earlier=special(qty="4"); later=special(qty="10"); later["timestamp"]="2026-01-01"
    result=run([earlier,later],qty="5")
    assert sum(float(r["base_quantity"]) for r in result["picks"] if r["timestamp"].startswith("2025"))==4


def test_e001_available_quantity_is_required():
    row=special(); row.pop("available_base_quantity")
    with pytest.raises(ValueError,match="缺少可用"):
        run([row])


def test_special_inventory_upload_is_recognized():
    frame=pd.read_csv("data/slotting/existing_inventory.csv",dtype=str).head(2)
    frame["货位编码"]=["E001","WH0302djhw"]
    data=load_input("inventory",frame.to_csv(index=False).encode(),"inventory.csv")
    assert not data["warnings"]
    assert data["staging_count"]==1


def test_special_catalog_survives_normal_rack_import(tmp_path,monkeypatch):
    from pathlib import Path
    from core import location_catalog as catalog
    monkeypatch.setattr(catalog,"runtime_path",lambda _:tmp_path/"catalog.json")
    data=save_catalog(Path("data/货架.xlsx").read_bytes())
    assert len(data["rows"])==657
    assert {r["location_code"] for r in data["special_locations"]}=={"E001","WH0302djhw"}
    assert all(not r["inbound_allowed"] for r in data["special_locations"])


def test_e001_project_isolation_at_service_entry(tmp_path):
    payload=request()
    payload["inventory"]=[special(qty="5"),special(qty="100",project=NEW),special("WH0302djhw","1000")]
    original=deepcopy(payload)
    settings={k:dict(backend="heuristic",time_limit_s=1,threads=1) for k in ("slotting","picking_path")}
    result=plan("picking_path",payload,output_root=tmp_path,settings=settings)
    assert result["status"]=="partial",result.get("message")
    assert result["shortages"][0]["shortage_quantity"]=="10"
    assert all(r["project_name"]==OLD and r["slot_id"]=="E001" for r in result["picks"])
    assert payload==original


def test_special_inventory_does_not_occupy_or_receive_inbound_slots(tmp_path):
    payload=request()
    payload["inventory"]=[special(),special("WH0302djhw","1000")]
    settings={k:dict(backend="heuristic",time_limit_s=1,threads=1) for k in ("slotting","picking_path")}
    result=plan("slotting",payload,output_root=tmp_path,settings=settings)
    assert result["status"]=="feasible",result.get("message")
    assert all(r["slot_id"] not in {"E001","WH0302djhw"} for r in result["assignments"])
