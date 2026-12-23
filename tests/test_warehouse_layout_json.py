import json
import re

from fastapi.testclient import TestClient

from apps.web_portal import app
from core.paths import resource_path
from core.warehouse_layout import WarehouseLayout, slot_bounds


def test_layout_is_loaded_from_saved_json():
    # R-05：算法布局取自 data/warehouse_layout.json，不再在代码中生成。
    saved = json.loads(resource_path("data/warehouse_layout.json").read_text(encoding="utf-8"))
    current = WarehouseLayout()
    assert {node["id"]: {k: node[k] for k in ("x", "y")} for node in saved["nodes"]} == current.nodes
    assert {slot["slot_id"]: slot for slot in saved["slots"]} == current.slots
    assert sum(len(v) for v in current.graph.values()) == 2 * len(saved["aisles"])
    assert all(aisle["direction"] == "both" for aisle in saved["aisles"])
    assert {port["node"] for port in saved["ports"]} == {"STAGING"}
    # 当前仓库：C14—C16、45列、5层，20—22列1—2层为通道，共657个货位。
    assert len(current.slots) == 657
    assert slot_bounds(current.slots) == dict(rack=(14, 16), column=(1, 45), level=(1, 5))
    assert not any(20 <= s["column"] <= 22 and s["level"] <= 2 for s in current.slots.values())
    current.slots["C14-1-1"]["level"] = 9
    assert WarehouseLayout().slots["C14-1-1"]["level"] == 1, "各实例的货位互不影响"


def test_preview_embeds_saved_json_before_renderer():
    response = TestClient(app).get("/whshelve/warehouse-preview?embedded=1&org_code=12&warehouse_code=WH01")
    assert response.status_code == 200
    match = re.search(r'<script id="warehouse-layout" type="application/json">(.*?)</script>', response.text, re.S)
    saved = json.loads(resource_path("data/warehouse_layout.json").read_text(encoding="utf-8"))
    # 预览按货位主数据补充货位编码及项目归属（1.1、第8章）。
    from core.location_catalog import read_catalog
    locations = {r["slot_id"]: r for r in read_catalog()["rows"] if r["warehouse_code"] == "WH01"}
    for slot in saved["slots"]:
        slot.update(locations.get(slot["slot_id"], {}))
    assert json.loads(match.group(1)) == saved
    assert response.text.index('id="warehouse-layout"') < response.text.index('/static/warehouse-preview.js')
    assert response.headers["cache-control"] == "no-cache"
