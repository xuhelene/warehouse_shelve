"""R-07：结果含 Fraction、set 时正常保存；含未知对象时判失败并仍保存 result.json。"""
import json
from fractions import Fraction

import pytest

from apps import warehouse_service
from test_project_locations import request


@pytest.fixture(autouse=True)
def synthetic_owner(monkeypatch):
    monkeypatch.setattr("apps.warehouse_data.find_owner", lambda row: dict(name=row["owner_code"], aliases=[]))


def run(tmp_path, monkeypatch, extra):
    monkeypatch.setattr(warehouse_service.inbound_service, "plan",
                        lambda *args: dict(status="feasible", message="ok", assignments=[], extra=extra))
    settings = {k: dict(backend="heuristic", time_limit_s=1, threads=1) for k in ("slotting", "picking_path")}
    result = warehouse_service.plan("slotting", request(), output_root=tmp_path, settings=settings)
    saved = json.loads((tmp_path / result["run_id"] / "result.json").read_text(encoding="utf-8"))
    assert saved == result
    return result


def test_fraction_and_set_are_written_as_decimal_and_list(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, dict(boxes=Fraction(1, 4), slots={"C15-2-1", "C15-1-1"}))
    assert result["status"] == "feasible"
    assert result["extra"] == dict(boxes="0.25", slots=["C15-1-1", "C15-2-1"])


def test_unknown_object_fails_run_but_saves_result(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, object())
    assert result["status"] == "failed"
    assert result["message"] == "结果序列化失败：object"
    assert result["operation"] == "slotting" and result["finished_at"]
