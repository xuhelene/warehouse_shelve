"""R-13：周转设置文件损坏时给出中文提示；上传文件有统一大小上限。"""
import pytest
from fastapi.testclient import TestClient

from apps import uploads
from apps.web_portal import app
from core import sku_turnover

client = TestClient(app)
client.params = dict(org_code="12", warehouse_code="WH01", project_code="12")


def test_damaged_turnover_config_returns_readable_error(tmp_path, monkeypatch):
    damaged = tmp_path / "turnover_config.json"
    damaged.write_text("{不是JSON", encoding="utf-8")
    monkeypatch.setattr(sku_turnover, "scoped_path", lambda relative, default: damaged)
    for path in ("/whshelve/api/sku-turnover/settings", "/whshelve/api/sku-turnover"):
        response = client.get(path)
        assert response.status_code == 500
        assert "请检查" in response.json()["detail"]
    assert damaged.read_text(encoding="utf-8") == "{不是JSON"


@pytest.mark.parametrize("path", ["/whshelve/api/warehouse/specs", "/whshelve/api/warehouse/locations",
                                  "/whshelve/api/warehouse/owners", "/whshelve/api/sku-turnover/update",
                                  "/whshelve/api/slotting/inputs/orders"])
def test_uploads_over_limit_are_rejected(path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_UPLOAD_BYTES", 10)
    response = client.post(path, files={"file": ("big.csv", b"x" * 11)})
    assert response.status_code == 413
    assert "20MB" in response.json()["detail"]
    assert client.post(path, files={"file": ("small.csv", b"x" * 10)}).status_code != 413
