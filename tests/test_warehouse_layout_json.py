import json
import re

from fastapi.testclient import TestClient

from apps.web_portal import app
from core.paths import resource_path
from core.warehouse_layout import WarehouseLayout


def test_saved_layout_matches_current_warehouse():
    saved = json.loads(resource_path("data/warehouse_layout.json").read_text(encoding="utf-8"))
    current = WarehouseLayout()
    assert {node["id"]: {k: node[k] for k in ("x", "y")} for node in saved["nodes"]} == current.nodes
    assert {slot["slot_id"]: slot for slot in saved["slots"]} == current.slots
    graph = {node: {} for node in current.nodes}
    for aisle in saved["aisles"]:
        a, b = aisle["from"], aisle["to"]
        assert aisle["direction"] == "both"
        p, q = current.nodes[a], current.nodes[b]
        graph[a][b] = graph[b][a] = abs(p["x"] - q["x"]) + abs(p["y"] - q["y"])
    assert graph == current.graph
    assert {port["node"] for port in saved["ports"]} == {"STAGING"}


def test_preview_embeds_saved_json_before_renderer():
    response = TestClient(app).get("/whshelve/warehouse-preview?embedded=1")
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
