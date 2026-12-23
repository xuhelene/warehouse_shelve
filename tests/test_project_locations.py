from copy import deepcopy
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from apps import warehouse_service as service
from apps.warehouse_data import load_input
from core.location_catalog import parse_catalog, read_catalog, location_code, validate_projects
from core.warehouse_layout import WarehouseLayout

OLD, NEW = "老窖城配项目", "泸州荆楚项目"


@pytest.fixture(autouse=True)
def synthetic_owner(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name="O", aliases=[]))


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    from core import settings_scope
    monkeypatch.setattr(settings_scope, "runtime_path", lambda relative: tmp_path / relative)
    monkeypatch.setattr(settings_scope, "migrate_legacy", lambda: None)


def item(project=OLD, slot="C15-1-1", qty="10"):
    return dict(project_name=project, project_code="ZWLWH-XM009" if project==OLD else "",
        sku_id="A", name="A", owner_code="O", warehouse_code="WH01", order_no="SO",
        timestamp="2026-01-01", base_quantity=qty, base_unit="瓶", conversion_ratio="1",
        quantity=qty, unit="箱", slot_id=slot, location_code=location_code(slot),
        staging=False, available_base_quantity=qty)


def request(project=OLD):
    return dict(settings_scope=dict(org_code="12", warehouse_code="WH01", project_code="ALL"),
        inventory=[item(OLD), item(NEW, "C16-1-1", "30")], orders=[item(project, qty="15")],
        specs=[dict(编码="A", 货品名称="A", 托含量="40", 主单位="瓶",
                    转换前单位1="瓶", 转换比="1", 转换后单位1="箱")])


@pytest.fixture
def settings():
    return {k:dict(backend="heuristic", time_limit_s=1, threads=1) for k in ("slotting", "picking_path")}


def test_catalog_matches_updated_customer_sheet():
    catalog = read_catalog()
    assert catalog == parse_catalog(Path("data/货架.xlsx").read_bytes())
    assert len(catalog["rows"]) == 657
    assert sum(r["project_name"]==OLD for r in catalog["rows"]) == 438
    assert sum(r["project_name"]==NEW for r in catalog["rows"]) == 219


def test_upload_retains_project_and_rejects_missing_project():
    frame = pd.read_csv("data/slotting/orders.csv", dtype=str).fillna("")
    frame = frame.loc[frame["操作类型"]=="入库"].head(1)
    result = load_input("orders", frame.to_csv(index=False).encode(), "orders.csv")
    assert result["rows"][0]["project_name"] == OLD
    assert result["rows"][0]["project_code"] == "ZWLWH-XM009"
    frame["项目名称"] = ""
    with pytest.raises(ValueError, match="项目名称"):
        load_input("orders", frame.to_csv(index=False).encode(), "orders.csv")


def test_borrowed_inventory_keeps_original_project():
    stock = [item(OLD, "C16-1-1")]
    validate_projects(stock, [item()], WarehouseLayout())
    assert stock[0]["project_name"] == OLD


@pytest.mark.parametrize("project,fulfilled,shortage", [(OLD,"10","5"),(NEW,"15","0")])
def test_same_owner_sku_cannot_pick_other_project(tmp_path, settings, project, fulfilled, shortage):
    payload = request(project)
    original = deepcopy(payload)
    result = service.plan("picking_path",payload,output_root=tmp_path,settings=settings)
    assert result["status"] in {"partial","feasible"}, result
    assert sum(float(r["base_quantity"]) for r in result["picks"]) == float(fulfilled)
    assert all(r["project_name"]==project for r in result["picks"])
    assert (result["shortages"][0]["shortage_quantity"] if result["shortages"] else "0") == shortage
    assert payload == original
    other = [r for r in result["remaining_inventory"] if r["project_name"]!=project]
    assert other[0]["base_quantity"] == ("30" if project==OLD else "10")


@pytest.mark.parametrize("project,racks", [(OLD,{"C14","C15"}),(NEW,{"C16"})])
@pytest.mark.parametrize("backend", ["heuristic","copt","ortools"])
def test_all_backends_receive_only_project_slots(tmp_path,monkeypatch,settings,project,racks,backend):
    payload=request(project)
    def solve(inventory,orders,capacities,layout,payload,config):
        assert config["backend"] == backend
        assert {r["rack"] for r in layout.slots.values()} == racks
        assert all(r["project_name"]==project for r in inventory+orders)
        return dict(status="feasible",message="ok",assignments=[],remaining_inventory=inventory,warnings=[])
    monkeypatch.setattr(service.inbound_service,"plan",solve)
    settings["slotting"]["backend"]=backend
    result=service.plan("slotting",payload,output_root=tmp_path,settings=settings)
    assert result["status"]=="feasible",result


def test_missing_and_mixed_order_projects_rejected(tmp_path,settings):
    payload=request()
    payload["orders"][0].pop("project_name")
    with pytest.raises(ValueError,match="缺少项目"):
        service.plan("slotting",payload,output_root=tmp_path,settings=settings)
    payload=request()
    payload["orders"].append(item(NEW))
    with pytest.raises(ValueError,match="唯一项目"):
        service.plan("slotting",payload,output_root=tmp_path,settings=settings)


def test_catalog_rejects_duplicates_and_invalid_rows():
    from io import BytesIO
    frame=pd.read_excel("data/货架.xlsx",header=1,dtype=str).dropna(subset=["货位编号"]).head(2)
    frame.iloc[1,frame.columns.get_loc("货位编号")]=frame.iloc[0]["货位编号"]
    stream=BytesIO()
    with pd.ExcelWriter(stream,engine="openpyxl") as writer:
        frame.to_excel(writer,index=False,startrow=1)
    with pytest.raises(ValueError,match="重复货位"):
        parse_catalog(stream.getvalue())


def test_turnover_filters_same_owner_sku_by_project(monkeypatch):
    from core import sku_turnover
    content = ('操作类型,操作时间,仓库编码,货主编码,货品编码,订单单位数量,订单单位,项目名称\n'
               '入库,2026-11-01,WH01,O,A,40,箱,老窖城配项目\n'
               '出库,2026-11-01,WH01,O,A,90,箱,泸州荆楚项目\n').encode()
    monkeypatch.setattr(sku_turnover,"current_scope",lambda:dict(warehouse_code="WH01",project_code="12"))
    specs = [dict(编码="A", 主单位="瓶", 转换前单位1="瓶", 转换比="1", 转换后单位1="箱")]
    result = sku_turnover.calculate(content,"orders.csv",date(2026,11,1),specs=specs)
    assert result["rows"][0]["movement_boxes"]=="40"
    assert result["outbound_rows"]==0


@pytest.mark.parametrize("invalid_kind,error", [("file", ""), ("missing", "缺少1个正常货位"),
    ("unknown", "超出当前布局"), ("duplicate", "重复货位"),
    ("temporary", "缺少1个正常货位"), ("split_warehouses", "缺少1个正常货位")])
def test_management_import_is_atomic(tmp_path,monkeypatch,invalid_kind,error):
    from io import BytesIO
    from core import location_catalog as catalog
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    target=tmp_path/"locations.json"
    monkeypatch.setattr(catalog,"runtime_path",lambda _:target)
    app=FastAPI()
    app.include_router(service.router)
    client=TestClient(app)
    client.params=dict(org_code="12", warehouse_code="WH01")
    content=Path("data/货架.xlsx").read_bytes()
    response=client.post("/api/warehouse/locations",files={"file":("货架.xlsx",content)})
    assert response.status_code==200
    before=target.read_bytes()
    invalid=b"invalid"
    if invalid_kind!="file":
        frame=pd.read_excel(BytesIO(content),header=1,dtype=str).fillna("")
        normal=frame.index[frame["货位编号"].str.startswith("01406-03-C-")]
        first,second=normal[:2]
        if invalid_kind=="missing":
            frame=frame.drop(first)
        elif invalid_kind=="unknown":
            frame.loc[first,"货位编号"]="01406-03-C-99-01-001"
        elif invalid_kind=="duplicate":
            frame.loc[second,"货位编号"]=frame.loc[first,"货位编号"]
        elif invalid_kind=="temporary":
            frame.loc[first,"货位类型"]="临时货位"
        else:
            frame.loc[first,"仓库编码"]="WH02"
        stream=BytesIO()
        frame.to_excel(stream,index=False,startrow=1,engine="openpyxl")
        invalid=stream.getvalue()
    response=client.post("/api/warehouse/locations",files={"file":("bad.xlsx",invalid)})
    assert response.status_code==422
    assert error in response.json()["detail"]
    assert target.read_bytes()==before


@pytest.mark.parametrize("backend",["heuristic","ortools","copt"])
@pytest.mark.parametrize("project,rack",[(OLD,"C15"),(NEW,"C16")])
def test_real_inbound_solver_stays_with_project(tmp_path,monkeypatch,backend,project,rack):
    from core import location_catalog as catalog
    from core.algorithm_settings import SettingsDocument
    document=SettingsDocument().model_dump()
    document["slotting"].update(backend=backend,time_limit_s=3,threads=1)
    rows=[r for r in read_catalog()["rows"] if r["slot_id"] in {"C15-1-5","C16-1-5"}]
    monkeypatch.setattr(catalog,"read_catalog",lambda:dict(rows=rows))
    payload=request(project)
    payload["inventory"]=[]
    payload["orders"][0].update(base_quantity="40",quantity="40")
    result=service.plan("slotting",payload,output_root=tmp_path,settings=document)
    if backend=="copt" and "LICENSE" in result.get("message", ""):
        pytest.skip("本机COPT许可证不可用，候选隔离另有入口测试覆盖")
    assert result["status"]=="feasible",result.get("message")
    assert result["assignments"][0]["slot_id"]==rack+"-1-5"
