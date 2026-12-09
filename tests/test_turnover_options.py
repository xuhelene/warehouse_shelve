from datetime import date
from io import BytesIO

import pandas as pd
import pytest

from core import sku_turnover


@pytest.fixture
def history(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.load_specs", lambda: dict(rows=[dict(
        编码="A", 主单位="瓶", 转换前单位1="瓶", 转换后单位1="箱", 转换比="6")]))
    return pd.DataFrame([dict(操作类型="出库", 操作时间=stamp, 仓库编码="WH", 货主编码="O",
                             货品编码="A", 订单单位数量="1", 订单单位="箱")
                         for stamp in ("2020-01-01", "2020-01-02", "2020-01-31")])


@pytest.mark.parametrize("extension", ["csv", "xlsx"])
def test_historical_upload_anchors_window_to_latest_record(history, tmp_path, extension):
    stream = BytesIO()
    if extension == "xlsx":
        history.to_excel(stream, index=False)
    else:
        stream.write(history.to_csv(index=False).encode())
    result = sku_turnover.update(stream.getvalue(), "history." + extension, output_root=tmp_path)
    assert result["end_date"] == "2020-01-31"
    assert result["start_date"] == "2020-01-02"
    assert result["outbound_rows"] == 2
    assert result["rows"][0]["movement_boxes"] == "2"
    assert (tmp_path / result["run_id"] / ("orders." + extension)).exists()


def test_historical_upload_honors_explicit_end_date(history, tmp_path):
    result = sku_turnover.update(history.to_csv(index=False).encode(), "history.csv", date(2020, 1, 2), output_root=tmp_path)
    assert result["end_date"] == "2020-01-02"
    assert result["rows"][0]["movement_boxes"] == "2"


def test_turnover_settings_default_disabled_and_persisted_by_project(tmp_path, monkeypatch):
    from core import settings_scope
    monkeypatch.setattr(settings_scope, "runtime_path", lambda name: tmp_path / name)
    first = dict(org_code="12", warehouse_code="WH", project_code="P1")
    token = settings_scope._scope.set(first)
    try:
        assert sku_turnover.read_settings().model_dump() == dict(enabled=False, source="recent")
        values = sku_turnover.TurnoverSettings(enabled=True, source="history")
        sku_turnover.save_settings(values)
        assert sku_turnover.read_settings() == values
        settings_scope._scope.set(dict(first, project_code="P2"))
        assert not sku_turnover.read_settings().enabled
        settings_scope._scope.set(first)
        assert sku_turnover.read_settings() == values
        sku_turnover.save_settings(sku_turnover.TurnoverSettings())
        assert not sku_turnover.read_settings().enabled
    finally:
        settings_scope._scope.reset(token)


def test_recent_uses_today_and_empty_recent_data_is_not_a_parse_error(history, tmp_path, monkeypatch):
    path = tmp_path / "default.csv"
    path.write_bytes(history.to_csv(index=False).encode())
    monkeypatch.setattr(sku_turnover, "default_input_path", lambda name: path)
    monkeypatch.setattr(sku_turnover, "today", lambda: date(2026, 12, 2))
    result = sku_turnover.update(recent=True, output_root=tmp_path / "runs")
    assert result["start_date"] == "2026-11-03"
    assert result["end_date"] == "2026-12-02"
    assert result["rows"] == [] and result["sku_count"] == 0
    assert result["source"] == "recent"


def test_recent_window_excludes_older_and_future_records(history, tmp_path, monkeypatch):
    history = pd.concat([history, history.head(1)], ignore_index=True)
    history["操作时间"] = ["2026-11-02", "2026-11-03", "2026-12-02", "2026-12-03"]
    path = tmp_path / "default.csv"
    path.write_bytes(history.to_csv(index=False).encode())
    monkeypatch.setattr(sku_turnover, "default_input_path", lambda name: path)
    monkeypatch.setattr(sku_turnover, "today", lambda: date(2026, 12, 2))
    result = sku_turnover.calculate_selected(sku_turnover.TurnoverSettings(enabled=True))
    assert result["outbound_rows"] == 2
    assert result["rows"][0]["movement_boxes"] == "2"


def test_switching_sources_keeps_history_and_recalculates_selected_input(history, tmp_path, monkeypatch):
    monkeypatch.setattr(sku_turnover, "runtime_path", lambda name: tmp_path)
    monkeypatch.setattr(sku_turnover, "today", lambda: date(2026, 12, 2))
    uploaded = sku_turnover.update(history.to_csv(index=False).encode(), "history.csv", output_root=tmp_path)
    path = tmp_path / "default.csv"
    path.write_bytes(history.to_csv(index=False).encode())
    monkeypatch.setattr(sku_turnover, "default_input_path", lambda name: path)
    sku_turnover.update(recent=True, output_root=tmp_path)
    assert sku_turnover.read_latest("history")["run_id"] == uploaded["run_id"]
    historical = sku_turnover.calculate_selected(sku_turnover.TurnoverSettings(enabled=True, source="history"))
    assert historical["end_date"] == "2020-01-31" and historical["sku_count"] == 1
    recent = sku_turnover.calculate_selected(sku_turnover.TurnoverSettings(enabled=True, source="recent"))
    assert recent["end_date"] == "2026-12-02" and recent["sku_count"] == 0


def test_missing_history_requires_upload_instead_of_using_default_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sku_turnover, "runtime_path", lambda name: tmp_path)
    with pytest.raises(ValueError, match="请先.*上传历史订单"):
        sku_turnover.calculate_selected(sku_turnover.TurnoverSettings(enabled=True, source="history"))


@pytest.fixture
def api_client(history, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from apps.turnover_api import router
    from apps.settings_scope import get_scope
    from core import settings_scope
    monkeypatch.setattr(settings_scope, "migrate_legacy", lambda: None)
    monkeypatch.setattr(settings_scope, "runtime_path", lambda name: tmp_path / name)
    monkeypatch.setattr(sku_turnover, "runtime_path", lambda name: tmp_path / name)
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name="O", aliases=[]))
    path = tmp_path / "default.csv"
    history["项目名称"] = "P1"
    path.write_bytes(history.to_csv(index=False).encode())
    monkeypatch.setattr(sku_turnover, "default_input_path", lambda name: path)
    monkeypatch.setattr(sku_turnover, "today", lambda: date(2026, 12, 2))
    app = FastAPI()
    app.dependency_overrides[get_scope] = lambda: dict(org_code="12", warehouse_code="WH", project_code="P1")
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize('method', ['PUT', 'POST'])
def test_settings_and_both_update_routes(api_client, history, method):
    assert api_client.get("/api/sku-turnover/settings").json() == dict(enabled=False, source="recent")
    config = dict(enabled=True, source="history")
    assert api_client.request(method, "/api/sku-turnover/settings", json=config).json() == config
    result = api_client.post("/api/sku-turnover/update", files={"file": ("history.csv", history.to_csv(index=False).encode())})
    assert result.status_code == 200, result.text
    assert result.json()["end_date"] == "2020-01-31"
    assert api_client.get("/api/sku-turnover").json()["sku_count"] == 1
    saved_run = result.json()["run_id"]
    failed = api_client.post("/api/sku-turnover/update", files={"file": ("empty.csv", b"")})
    assert failed.status_code == 422
    assert failed.json()["detail"] == "上传文件为空，请选择包含数据的 CSV 或 XLSX 文件"
    assert api_client.get("/api/sku-turnover").json()["run_id"] == saved_run
    api_client.request(method, "/api/sku-turnover/settings", json=dict(enabled=True, source="recent"))
    result = api_client.post("/api/sku-turnover/recent")
    assert result.status_code == 200, result.text
    assert result.json()["end_date"] == "2026-12-02" and result.json()["rows"] == []
    api_client.request(method, "/api/sku-turnover/settings", json=config)
    assert api_client.get("/api/sku-turnover").json()["end_date"] == "2020-01-31"
    assert api_client.request(method, "/api/sku-turnover/settings", json=dict(enabled=True, source="bad")).status_code == 422
