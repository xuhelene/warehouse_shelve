import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps import warehouse_service as service
from core import paths, sku_turnover
from test_warehouse_heuristic import UNITS, row as base_row

SCOPE = dict(org_code="12", warehouse_code="WH01", project_code="12")


def row(*args, **kwargs):
    return dict(base_row(*args, **kwargs), warehouse_code="WH01", project_name="老窖城配项目")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("core.settings_scope.read_warehouse_config",
                        lambda: dict(orgCode="12", warehouseCode="WH01", erpId="12"))
    settings = {key: dict(backend="heuristic", time_limit_s=10, threads=8) for key in ("slotting", "picking_path")}
    monkeypatch.setattr(service, "read_settings", lambda: settings)
    monkeypatch.setattr(paths, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(sku_turnover, "read_latest", lambda: None)
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))
    app = FastAPI()
    app.include_router(service.router)
    test_client = TestClient(app)
    test_client.params = dict(org_code="12", warehouse_code="WH01")  # 每个请求都明确带仓库
    return test_client


def test_plan_save_read_result_and_input_validation(client):
    payload = dict(settings_scope=SCOPE, inventory=[row()], orders=[row(qty=15)],
                   specs=[dict(编码="A", 所属客户="O", 货品名称="A", 托含量="40", **UNITS)])
    result = client.post("/api/picking-path/plan", json=payload)
    assert result.status_code == 200
    data = result.json()
    assert data["status"] == "partial"
    assert data["shortages"][0]["shortage_quantity"] == "5"
    assert client.get("/api/warehouse/runs/" + data["run_id"]).json() == data
    from io import BytesIO
    from openpyxl import load_workbook

    page = client.get("/warehouse-results/" + data["run_id"])
    assert "下载 Excel 表格" in page.text
    assert "下载完整结果 JSON" not in page.text
    assert f'/api/warehouse/runs/{data["run_id"]}/excel' in page.text
    response = client.get("/api/warehouse/runs/" + data["run_id"] + "/excel")
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.content)).active
    assert sheet.title == "出库拣货明细"
    assert sheet.max_row == len(data["pick_summary"]) + 1
    assert "周转等级" not in next(sheet.values)
    assert sheet.cell(1, 14).value == "送出口趟次"
    assert sheet.cell(2, 14).value == data["pick_summary"][0]["trip"]  # 6.4：Excel按趟次汇总展示
    assert "warehouse-result.js" in client.get("/warehouse-results/" + data["run_id"]).text
    assert client.get("/api/warehouse/runs/invalid").status_code == 404
    assert client.post("/api/slotting/plan", json={}).status_code == 422
    payload["storeBatchFlag"] = 2
    assert client.post("/api/picking-path/plan", json=payload).json()["status"] == "failed"


def test_uploaded_inputs_are_kept_by_id_and_expire(client, tmp_path):
    import os
    import time
    first = client.get("/api/slotting/inputs/inventory/sample").json()
    kept = client.get("/api/warehouse/uploads/" + first["upload_id"])
    assert kept.status_code == 200
    assert kept.json() == first  # 离开页面后取回的数据与上传时返回的一致
    sample = client.get("/api/slotting/inputs/orders/sample").json()
    assert client.get("/api/warehouse/uploads/" + sample["upload_id"]).json() == sample
    assert client.get("/api/warehouse/uploads/../config").status_code == 404
    assert client.get("/api/warehouse/uploads/" + "0" * 32).status_code == 404
    path = tmp_path / "results/uploads" / (first["upload_id"] + ".json")
    old = time.time() - service.UPLOAD_TTL_SECONDS - 1
    os.utime(path, (old, old))
    assert client.get("/api/warehouse/uploads/" + first["upload_id"]).status_code == 404
    client.get("/api/slotting/inputs/orders/sample")
    assert not path.exists()  # 新上传时清理超过保留时长的暂存


def test_inbound_plan_and_upload_specs(client, tmp_path):
    content = "编码,货品名称,所属客户,托含量,主单位,转换前单位1,转换比,转换后单位1\nA,A,O,40,瓶,瓶,1,箱\n".encode()
    response = client.post("/api/warehouse/specs", files={"file": ("sku.csv", content, "text/csv")})
    assert response.status_code == 200
    info = response.json()
    assert info["filename"] == "sku.csv" and info["count"] == 1 and info["saved_at"]
    assert client.get("/api/warehouse/specs").json() == info
    for bad in (b"bad\n1", "编码,货品名称,托含量\n".encode()):  # 校验失败时保留已保存的规格
        assert client.post("/api/warehouse/specs", files={"file": ("bad.csv", bad, "text/csv")}).status_code == 422
    assert client.get("/api/warehouse/specs").json() == info
    response = client.post("/api/slotting/plan", json=dict(settings_scope=SCOPE, inventory=[], orders=[row(qty=40)]))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "feasible"
    saved = json.loads((tmp_path / "results/warehouse" / result["run_id"] / "input.json").read_text(encoding="utf-8"))
    assert [r["编码"] for r in saved["specs"]] == ["A"]  # 保存本次实际使用的规格
    assert result["assignments"][0]["level"] == 2  # 5.4：无周转等级整托取第2—5层最近合法货位
    page = client.get("/warehouse-results/" + result["run_id"])
    assert "下载 Excel 表格" in page.text
    assert "下载完整结果 JSON" not in page.text
    assert f'/api/warehouse/runs/{result["run_id"]}/excel' in page.text
    assert "warehouse-result.js?v=" in page.text
    assert page.headers["cache-control"] == "no-cache"
    from io import BytesIO
    from openpyxl import load_workbook

    response = client.get("/api/warehouse/runs/" + result["run_id"] + "/excel")
    assert response.status_code == 200
    assert result["run_id"] + ".xlsx" in response.headers["content-disposition"]
    sheet = load_workbook(BytesIO(response.content)).active
    assert list(next(sheet.values)) == ["关联单号", "货主", "SKU", "名称", "货位", "层", "入库时间",
                                       "主单位数量", "主单位", "箱数", "尾板", "混托", "追加", "周转等级", "送出口趟次", "项目"]
    assert sheet.max_row == len(result["assignments"]) + 1
    assert sheet.cell(2, 3).value == "A"
    assert sheet.cell(2, 10).value == 40
    assert sheet.cell(2, 13).value == "否"
    assert sheet.cell(2, 15).value == "—"
    assert client.get("/api/warehouse/runs/invalid/excel").status_code == 404


def test_inputs_are_received_by_unified_router(client):
    inventory = client.get("/api/slotting/inputs/inventory/sample")
    outbound = client.get("/api/picking-path/inputs/orders/sample")
    inbound = client.get("/api/slotting/inputs/orders/sample")
    assert inventory.status_code == outbound.status_code == inbound.status_code == 200
    assert inventory.json()["count"] == 274
    assert all(r["operation"] == "入库" for r in inbound.json()["rows"])
    assert all(r["operation"] == "出库" for r in outbound.json()["rows"])
    assert client.get("/api/unknown/inputs/orders/sample").status_code == 404
    assert client.post("/api/slotting/inputs/orders", files={"file": ("bad.csv", b"bad\n1")}).status_code == 422


@pytest.mark.parametrize("endpoint", ["slotting/inputs/inventory", "slotting/inputs/orders",
                                       "picking-path/inputs/orders", "warehouse/specs"])
@pytest.mark.parametrize("case", ["blank", "numeric", "bad_zip", "missing_member", "bad_xml"])
def test_invalid_excel_returns_json_validation_error(client, endpoint, case):
    from io import BytesIO
    from zipfile import ZipFile
    from openpyxl import Workbook

    stream = BytesIO()
    book = Workbook()
    if case == "numeric":
        book.active.append([1, 2, 3])
        book.active.append([4, 5, 6])
    book.save(stream)
    content = stream.getvalue()
    if case == "bad_zip":
        content = b"PK\x03\x04broken"
    elif case in {"missing_member", "bad_xml"}:
        output = BytesIO()
        with ZipFile(BytesIO(content)) as source, ZipFile(output, "w") as target:
            for name in source.namelist():
                if case == "missing_member" and name == "xl/workbook.xml":
                    continue
                target.writestr(name, b"<broken" if case == "bad_xml" and name == "xl/workbook.xml" else source.read(name))
        content = output.getvalue()
    response = client.post("/api/" + endpoint, files={"file": ("bad.xlsx", content)})
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)


@pytest.mark.parametrize("endpoint", ["slotting/inputs/inventory", "slotting/inputs/orders",
    "picking-path/inputs/inventory", "picking-path/inputs/orders", "warehouse/specs"])
@pytest.mark.parametrize("filename,content,message", [
    ("empty.csv", b"", "上传文件为空，请选择包含数据的 CSV 或 XLSX 文件"),
    ("empty.xlsx", b"", "上传文件为空，请选择包含数据的 CSV 或 XLSX 文件"),
    ("blank.csv", b" \r\n\t\r\n", "CSV 文件中没有数据，请上传包含表头和数据的文件"),
    ("bom.csv", b"\xef\xbb\xbf", "CSV 文件中没有数据，请上传包含表头和数据的文件"),
    ("broken.csv", b'a,b\n1,"unterminated', "CSV 文件无法解析，请检查分隔符、引号及每行列数"),
    ("broken.xlsx", b"not an excel file", "Excel 文件无法解析，请检查文件是否损坏或重新另存为 XLSX"),
])
def test_empty_and_unparseable_uploads_return_chinese_errors(client, endpoint, filename, content, message):
    response = client.post("/api/" + endpoint, files={"file": (filename, content)})
    assert response.status_code == 422
    assert response.json() == {"detail": message}


@pytest.mark.parametrize("module,kind", [("slotting", "inventory"), ("slotting", "orders"),
    ("picking-path", "inventory"), ("picking-path", "orders")])
@pytest.mark.parametrize("extension", ["csv", "xlsx"])
@pytest.mark.parametrize("owner", ["", "   ", None, "missing_column"])
def test_upload_rejects_empty_owner_code(client, module, kind, extension, owner):
    from io import BytesIO
    import pandas as pd
    path = "data/slotting/existing_inventory.csv" if kind == "inventory" else "data/slotting/orders.csv"
    frame = pd.read_csv(path, dtype=str).fillna("")
    if kind == "orders":
        frame = frame.loc[frame["操作类型"] == ("入库" if module == "slotting" else "出库")]
    frame = frame.head(1).copy()
    frame["货主编码"] = owner
    if owner == "missing_column":
        frame = frame.drop(columns=["货主编码"])
    stream = BytesIO()
    if extension == "xlsx":
        frame.to_excel(stream, index=False)
    else:
        stream.write(frame.to_csv(index=False).encode())
    response = client.post(f"/api/{module}/inputs/{kind}", files={"file": ("empty-owner." + extension, stream.getvalue())})
    assert response.status_code == 422
    assert response.json() == {"detail": "第 2 行：货主编码不能为空"}


@pytest.mark.parametrize("module,kind", [("slotting", "inventory"), ("slotting", "orders"),
    ("picking-path", "inventory"), ("picking-path", "orders")])
@pytest.mark.parametrize("extension", ["csv", "xlsx"])
@pytest.mark.parametrize("whitespace", [" ", "\t", "\u3000", "\u00a0"])
def test_upload_strips_text_fields(client, module, kind, extension, whitespace):
    from io import BytesIO
    import pandas as pd
    from apps.warehouse_data import normalize_order
    path = "data/slotting/existing_inventory.csv" if kind == "inventory" else "data/slotting/orders.csv"
    frame = pd.read_csv(path, dtype=str).fillna("")
    if kind == "orders":
        frame = frame.loc[frame["操作类型"] == ("入库" if module == "slotting" else "出库")]
    frame = frame.head(1).copy()
    frame["货品编码"] = "001A 02"
    clean = client.post(f"/api/{module}/inputs/{kind}", files={"file": ("clean.csv", frame.to_csv(index=False).encode())})
    assert clean.status_code == 200
    for column in frame.columns:
        frame[column] = frame[column].map(lambda value: whitespace + value + whitespace)
    stream = BytesIO()
    if extension == "xlsx":
        frame.to_excel(stream, index=False)
    else:
        stream.write(frame.to_csv(index=False).encode())
    response = client.post(f"/api/{module}/inputs/{kind}", files={"file": ("spaced." + extension, stream.getvalue())})
    assert response.status_code == 200, response.text
    assert response.json()["rows"] == clean.json()["rows"]
    if kind == "orders":
        order = response.json()["rows"][0]
        order = {key: value for key, value in order.items() if key not in {
            "warehouse_code", "project_name", "base_quantity", "conversion_ratio", "base_unit"}}
        normalize_order(order, [dict(编码="001A 02", 主单位="瓶", 转换前单位1="瓶", 转换后单位1="件", 转换比="6")])
        assert order["base_quantity"] >= 0


@pytest.mark.parametrize("module", ["slotting", "picking-path"])
@pytest.mark.parametrize("target", ["inventory", "orders"])
@pytest.mark.parametrize("owner", ["", "   ", None])
def test_plan_rejects_empty_owner_with_chinese_field_name(client, module, target, owner):
    payload = dict(inventory=[row()], orders=[row()], specs=[],
                   settings_scope=dict(org_code="12", warehouse_code="WH01", project_code="12"))
    payload[target][0]["owner_code"] = owner
    response = client.post(f"/api/{module}/plan", json=payload)
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert response.json()["message"] == "A 缺少货主编码"


@pytest.mark.parametrize("module", ["slotting", "picking-path"])
@pytest.mark.parametrize("extension", ["csv", "xlsx"])
@pytest.mark.parametrize("quantity", ["0", "0.000", "-0", "0e3"])
def test_upload_rejects_zero_order_quantity(client, module, extension, quantity):
    from io import BytesIO
    import pandas as pd
    frame = pd.read_csv("data/slotting/orders.csv", dtype=str).fillna("")
    frame = frame.loc[frame["操作类型"] == ("入库" if module == "slotting" else "出库")].head(1)
    frame = pd.concat([frame, frame], ignore_index=True)
    frame.loc[1, "订单单位数量"] = quantity
    stream = BytesIO()
    if extension == "xlsx":
        frame.to_excel(stream, index=False)
    else:
        stream.write(frame.to_csv(index=False).encode())
    response = client.post(f"/api/{module}/inputs/orders", files={"file": ("zero-quantity." + extension, stream.getvalue())})
    assert response.status_code == 422
    assert response.json() == {"detail": "第 3 行：订单单位数量必须大于 0"}


@pytest.mark.parametrize("module", ["slotting", "picking-path"])
@pytest.mark.parametrize("flag", [0, 1])
@pytest.mark.parametrize("quantity", [0, "0", "0.000", "-0", "0e3"])
def test_plan_rejects_zero_order_quantity(client, module, flag, quantity):
    payload = dict(inventory=[], orders=[dict(row(), quantity=quantity)], specs=[], storeBatchFlag=flag,
                   settings_scope=dict(org_code="12", warehouse_code="WH01", project_code="12"))
    response = client.post(f"/api/{module}/plan", json=payload)
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert response.json()["message"] == "A订单单位数量必须大于 0"


def test_platform_uses_same_post_and_refreshes_data_each_time(client, monkeypatch):
    snapshots = iter([[row(qty=10)], [row(qty=2)]])
    calls = []

    def inventory_get(request):
        calls.append("inventory")
        return next(snapshots)

    def sku_get(ids, request):
        calls.append(("specs", ids))
        assert request["inventory"][0]["base_quantity"] in {"10", "2"}
        return [dict(编码="A", 所属客户="O", 货品名称="A", 托含量="40", **UNITS)]

    monkeypatch.setattr(service, "get_inventory_snapshot", inventory_get)
    monkeypatch.setattr(service, "get_sku_master_data", sku_get)
    payload = dict(settings_scope=SCOPE, source="platform", orders=[row(qty=5)], inventory=[row(qty=999)])
    first = client.post("/api/picking-path/plan", json=payload).json()
    second = client.post("/api/picking-path/plan", json=payload).json()
    assert first["status"] == "feasible"
    assert second["status"] == "partial"
    assert second["shortages"][0]["shortage_quantity"] == "3"
    assert calls == ["inventory", ("specs", ["A"]), "inventory", ("specs", ["A"])]
    assert first["source"] == second["source"] == "platform"


def test_platform_not_configured_fails_without_file_fallback(client):
    result = client.post("/api/slotting/plan", json=dict(settings_scope=SCOPE, source="platform", orders=[row()])).json()
    assert result["status"] == "failed"
    assert "尚未联调" in result["message"]
    assert "assignments" not in result
