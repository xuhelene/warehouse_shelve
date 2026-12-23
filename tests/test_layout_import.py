from io import BytesIO
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pytest

from apps.layout_api import router
from apps.web_portal import app as portal
from core import paths
from core.location_catalog import location_code, read_catalog
from core.settings_scope import scope_relative, use_scope
from core.warehouse_layout import read_layout

SHELF, AISLES = Path("data/template/shelf_example.xlsx"), Path("data/template/layout_example.xlsx")
API = "/whshelve/api/warehouse/layout"
app = FastAPI()  # 正式应用默认关闭导入，这里单独挂载；其余路由沿用正式应用。
app.include_router(router, prefix="/whshelve")
app.mount("/", portal)
client = TestClient(app)
WH01, WH09 = (dict(org_code="12", warehouse_code=code) for code in ("WH01", "WH09"))


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME_ROOT", tmp_path)
    return tmp_path


def upload(shelf=None, aisles=None, org_code="12"):
    return client.post(API + "/drafts", data=dict(org_code=org_code, org_name="组织" + org_code), files=dict(shelf=("a.xlsx", shelf or SHELF.read_bytes()), aisles=("b.xlsx", aisles or AISLES.read_bytes())))


def smaller_shelf(warehouse="WH09"):
    """只保留前10列，并改用其他仓库编码、项目和货位编号。"""
    book = load_workbook(SHELF)
    sheet = book.active
    rows = [[c.value for c in r] for r in sheet.iter_rows(min_row=3) if r[23].value and r[23].value <= 10]
    sheet.delete_rows(3, sheet.max_row)
    for row in rows:
        row[1], row[4], row[5] = warehouse, "新项目", "N{}/{}/{}".format(*row[22:25])
        sheet.append(row)
    shelf, book = BytesIO(), book.save
    book(shelf)
    aisles = load_workbook(AISLES)
    for row in (3, 4, 5):
        aisles["货架排"].cell(row, 3).value = 10
    aisles["横通道"].delete_rows(4)
    stream = BytesIO()
    aisles.save(stream)
    return shelf.getvalue(), stream.getvalue()


def test_preview_does_not_change_current_layout(runtime):
    before = read_layout()
    data = upload().json()
    assert (data["slot_count"], data["added"], data["removed"], data["warnings"], data["conflicts"]) == (657, 0, 0, [], [])
    assert read_layout() == before and not (runtime / "config/warehouse_layout.json").exists()
    page = client.get(f"/whshelve/warehouse-layout/drafts/{data['draft_id']}/preview")
    assert page.status_code == 200 and "老窖城配项目" in page.text
    route = client.get(f"{API}/drafts/{data['draft_id']}/route/C16-45-5").json()
    assert route["distance"] == pytest.approx(57.55) and route["path"][0] == dict(x=-.5625, y=-3.5)


def activate(data):
    response = client.post(f"{API}/drafts/{data['draft_id']}/activate")
    assert response.status_code == 200, response.text
    return response.json()


def slots(scope):
    with use_scope(scope):
        return len(read_layout()["slots"]), len(read_catalog()["rows"])


def warehouses():
    return sorted({(r["orgCode"], r["warehouseCode"]) for r in client.get("/whshelve/api/warehouse/config-options").json()["warehouses"]})


def test_new_warehouse_is_added_beside_existing_ones(runtime):
    before = read_layout(), read_catalog()
    data = upload(*smaller_shelf()).json()
    assert data["is_new"] and (data["slot_count"], data["added"], data["removed"]) == (150, 150, 0)
    assert warehouses() == [("12", "WH01")]  # 仅校验预览时不会新增
    assert activate(data)["backup_id"] is None
    assert warehouses() == [("12", "WH01"), ("12", "WH09")]
    assert slots(WH09) == (150, 150) and slots(WH01) == (657, 657) and (read_layout(), read_catalog()) == before
    with use_scope(WH09):
        assert location_code("C16-10-5") == "N16/10/5"
    # 每个请求按自己携带的仓库取布局和货位。
    for scope, code, other in ((WH09, "N16/10/5", "01406-03-C-16-05-010"), (WH01, "01406-03-C-16-05-010", "N16/10/5")):
        page = client.get("/whshelve/warehouse-preview", params=scope).text
        rows = client.get("/whshelve/api/warehouse/locations", params=scope).json()["rows"]
        assert code in {r["location_code"] for r in rows} and other not in {r["location_code"] for r in rows}
        assert code in page and other not in page
    assert client.get("/whshelve/api/business-settings/catalog", params=WH09).json()["racks"] == ["C14", "C15", "C16"]
    # 同一仓库编码属于其他组织时，也是另一个仓库。
    activate(upload(*smaller_shelf(), org_code="30").json())
    assert warehouses() == [("12", "WH01"), ("12", "WH09"), ("30", "WH09")]
    assert client.get("/whshelve/api/warehouse/locations", params=dict(org_code="30", warehouse_code="WH01")).status_code == 422


def test_update_backup_and_restore_only_affect_their_warehouse(runtime):
    activate(upload(*smaller_shelf()).json())
    original = read_layout()
    data = upload(*smaller_shelf("WH01")).json()
    assert not data["is_new"] and data["removed"] == 657
    activate(data)
    assert slots(WH01) == (150, 150) and slots(WH09) == (150, 150)
    backup = client.get(API + "/backups", params=WH01).json()["backups"]
    assert [(b["layout_revision"], b["slot_count"]) for b in backup] == [(original["layout_revision"], 657)]
    assert client.get(API + "/backups", params=WH09).json()["backups"] == []
    url = f"{API}/backups/{backup[0]['id']}/restore"
    assert client.post(url, params=WH09).status_code == 404  # 不能把其他仓库的备份恢复过来
    assert client.post(url, params=WH01).status_code == 200
    assert slots(WH01) == (657, 657) and slots(WH09) == (150, 150) and read_layout() == original
    # 恢复前的布局也已备份，可以再换回来。
    newest = client.get(API + "/backups", params=WH01).json()["backups"][0]
    assert newest["slot_count"] == 150
    assert client.post(f"{API}/backups/{newest['id']}/restore", params=WH01).status_code == 200
    assert slots(WH01) == (150, 150)


def test_ranges_are_checked_against_their_own_warehouse(runtime):
    activate(upload(*smaller_shelf()).json())
    wide = dict(kind="sku", code="A", rack_start=14, rack_end=14, column_start=1, column_end=45, level_start=1, level_end=5)
    for scope, project, status in ((WH01, "12", 200), (WH09, "新项目", 422)):
        response = client.post("/whshelve/api/business-settings", params=dict(scope, project_code=project),
                               json=dict(rules=[dict(wide, warehouse_code=scope["warehouse_code"])]))
        assert response.status_code == status, response.text


def test_locations_of_another_warehouse_are_rejected(runtime):
    activate(upload(*smaller_shelf()).json())
    response = client.post("/whshelve/api/warehouse/locations", params=WH01, files=dict(file=("a.xlsx", smaller_shelf()[0])))
    assert response.status_code == 422 and slots(WH01) == (657, 657)


def inbound(scope, project):
    order = dict(sku_id="A", name="A", owner_code="O", owner_name="O", project_name=project, warehouse_code=scope["warehouse_code"],
                 timestamp="2026-01-01", order_no="SO", quantity="40", unit="箱")
    spec = dict(编码="A", 货品名称="A", 托含量="40", 主单位="瓶", 转换前单位1="瓶", 转换比="1", 转换后单位1="箱")
    return client.post("/whshelve/api/slotting/plan", json=dict(
        settings_scope=dict(scope, project_code=project if project == "新项目" else "12"), inventory=[], orders=[order], specs=[spec]))


def test_results_keep_warehouse_and_layout_of_their_time(runtime, monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    activate(upload(*smaller_shelf()).json())
    result, other = inbound(WH09, "新项目").json(), inbound(WH01, "老窖城配项目").json()
    assert result["status"] == other["status"] == "feasible", (result["message"], other["message"])
    code = result["assignments"][0]["location_code"]
    assert code.startswith("N") and other["assignments"][0]["location_code"].startswith("01406-")
    with use_scope(WH09):
        revision = read_layout()["layout_revision"]
    assert result["warehouse"] == dict(WH09, org_name="组织12", warehouse_name="WH09", layout_revision=revision)
    assert other["warehouse"]["layout_revision"] == read_layout()["layout_revision"]
    # 更换布局（货位改名）后，历史结果仍显示当时的货位编号和布局版本。
    book = load_workbook(BytesIO(smaller_shelf()[0]))
    for row in book.active.iter_rows(min_row=3):
        row[5].value = "改名" + row[5].value
    stream = BytesIO()
    book.save(stream)
    activate(upload(stream.getvalue(), smaller_shelf()[1]).json())
    path = runtime / f"results/warehouse/{result['run_id']}/result.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    del saved["assignments"][0]["location_code"]  # 旧结果可能没有保存货位编号
    path.write_text(json.dumps(saved), encoding="utf-8")
    history = client.get(f"/whshelve/api/warehouse/runs/{result['run_id']}").json()
    assert history["assignments"][0]["location_code"] == code and history["warehouse"] == result["warehouse"]
    assert inbound(WH09, "新项目").json()["assignments"][0]["location_code"].startswith("改名")
    # 订单与所选仓库不一致时不能套用所选仓库的布局。
    mixed = inbound(WH09, "老窖城配项目").json()
    assert mixed["status"] == "failed"


def test_settings_outside_new_layout_block_activation(runtime):
    scope = dict(org_code="12", warehouse_code="WH01", project_code="新项目")
    path = runtime / scope_relative("config/business_config.json", scope)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(rules=[dict(rack_start=14, rack_end=14, column_start=1, column_end=45, level_start=1, level_end=5)])), encoding="utf-8")
    data = upload(*smaller_shelf("WH01")).json()
    assert data["conflicts"] == ["新项目的货架规则（14—14排，1—45列，1—5层）超出新布局"]
    response = client.post(f"{API}/drafts/{data['draft_id']}/activate")
    assert response.status_code == 409 and "请先在设置页调整或删除" in response.json()["detail"]
    assert not (runtime / "config/warehouse_layout.json").exists() and not (runtime / "config/layout_backups").exists()


def owner_file(warehouse, name):
    from openpyxl import Workbook
    book = Workbook()
    for values in (["货主信息"], ["仓库编码", "项目编码", "项目名称", "货主id", "货主名称", "别名", "货品id", "货品名称"],
                   [warehouse, "", "新项目", "O", name, "", "A", "A"]):
        book.active.append(values)
    stream = BytesIO()
    book.save(stream)
    return dict(file=("owners.xlsx", stream.getvalue()))


def spec_file(pallet):
    text = f"编码,货品名称,托含量,主单位,转换前单位1,转换比,转换后单位1\nA,A,{pallet},瓶,瓶,1,箱\n"
    return dict(file=("sku.csv", text.encode()))


def test_owners_and_specs_belong_to_their_warehouse(runtime):
    activate(upload(*smaller_shelf()).json())
    base = "/whshelve/api/warehouse"
    before = {path: client.get(base + path, params=WH01).json() for path in ("/owners", "/specs")}
    assert before["/owners"]["rows"] and before["/specs"]["count"]
    # 新仓库从空白开始，不借用默认仓库的数据；设置页仍可打开。
    assert client.get(base + "/owners", params=WH09).json()["rows"] == []
    assert client.get(base + "/specs", params=WH09).json()["count"] == 0
    catalog = client.get("/whshelve/api/business-settings/catalog", params=WH09).json()
    assert catalog["skus"] == catalog["owners"] == [] and catalog["racks"]

    def plan():
        order = dict(sku_id="A", name="A", owner_code="O", project_name="新项目", warehouse_code="WH09",
                     timestamp="2026-01-01", order_no="SO", quantity="80", unit="箱")
        return client.post("/whshelve/api/slotting/plan", json=dict(
            settings_scope=dict(WH09, project_code="新项目"), inventory=[], orders=[order])).json()
    assert "未维护" in plan()["message"] or "请先维护" in plan()["message"]
    assert client.post(base + "/owners", params=WH09, files=owner_file("WH01", "错误仓库")).status_code == 422
    assert client.post(base + "/owners", params=WH09, files=owner_file("WH09", "九号货主")).status_code == 200
    assert client.post(base + "/specs", params=WH09, files=spec_file(40)).json()["count"] == 1
    result = plan()
    assert result["status"] == "feasible" and len(result["assignments"]) == 2, result["message"]
    client.post(base + "/specs", params=WH09, files=spec_file(80))
    assert len(plan()["assignments"]) == 1  # 替换后所有规划使用新规格
    catalog = client.get("/whshelve/api/business-settings/catalog", params=WH09).json()
    assert [r["name"] for r in catalog["owners"]] == ["九号货主"] and [r["code"] for r in catalog["skus"]] == ["A"]
    assert {path: client.get(base + path, params=WH01).json() for path in before} == before


@pytest.mark.parametrize("warehouse,message", [("WH01", "已恢复原布局"), ("WH09", "未新增仓库")])
def test_failed_activation_restores_previous_files(runtime, monkeypatch, warehouse, message):
    from apps import layout_api
    original = read_layout()
    data, write, failed = upload(*smaller_shelf(warehouse)).json(), layout_api._write, []

    def broken(path, document):
        if path.name == "location_catalog.json" and not failed:
            failed.append(1)
            raise OSError("磁盘已满")
        write(path, document)
    monkeypatch.setattr(layout_api, "_write", broken)
    response = client.post(f"{API}/drafts/{data['draft_id']}/activate")
    assert response.status_code == 500 and message in response.json()["detail"]
    assert read_layout() == original and warehouses() == [("12", "WH01")]
    assert not list((runtime / "config").rglob("warehouse_layout.json"))


def test_import_is_closed_by_default(monkeypatch):
    monkeypatch.delenv("WAREHOUSE_LAYOUT_IMPORT", raising=False)
    closed, hidden = TestClient(portal), 'data-section="layout" aria-pressed="false" hidden'
    assert hidden in closed.get("/whshelve/settings").text
    monkeypatch.setenv("WAREHOUSE_LAYOUT_IMPORT", "1")
    opened = closed.get("/whshelve/settings").text
    assert 'data-section="layout"' in opened and hidden not in opened
    assert closed.get(API + "/backups").status_code == 404
    assert closed.post(f"{API}/drafts/{'0' * 32}/activate").json() == {"detail": "Not Found"}


def test_errors_are_readable():
    assert "缺少“排号”" in upload(shelf=Path("data/货架.xlsx").read_bytes()).json()["detail"]
    assert "无法读取巷道" in upload(aisles=SHELF.read_bytes()).json()["detail"]
    assert upload(shelf=b"not excel").status_code == 422
    assert "请填写组织" in upload(org_code="").json()["detail"]
    assert client.post(f"{API}/drafts/{'0' * 32}/activate").status_code == 404
    assert client.post(f"{API}/backups/..%5C..%5Cx/restore", params=WH01).status_code == 404
    assert client.get(API + "/templates/layout_template").status_code == 200
    assert client.get(API + "/templates/other").status_code == 404
