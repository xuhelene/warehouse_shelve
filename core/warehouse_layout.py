"""仓库布局：节点坐标、通道及货位取自当前启用的布局 JSON；货位归属等信息见货位主数据。"""
import heapq
import json
from functools import lru_cache
from pathlib import Path

from core.paths import default_input_path
from core.settings_scope import packaged_path, warehouse_relative


@lru_cache(maxsize=16)
def _load(path, mtime):
    return json.loads(Path(path).read_text(encoding="utf-8"))


ACTIVE_LAYOUT = "warehouse_layout.json"


def layout_path():
    """优先使用当前仓库导入的布局，其次使用随项目发布的布局。"""
    path = default_input_path(warehouse_relative(ACTIVE_LAYOUT))
    return path if path.exists() else packaged_path("data/warehouse_layout.json")


def read_layout():
    path = layout_path()
    return _load(str(path), path.stat().st_mtime_ns)


@lru_cache(maxsize=16)
def _slot_codes(path, mtime):
    return {slot["slot_id"]: slot["location_code"] for slot in _load(path, mtime)["slots"] if slot.get("location_code")}


def slot_codes():
    """布局自带的货位编号；旧布局没有该字段时为空。"""
    path = layout_path()
    return _slot_codes(str(path), path.stat().st_mtime_ns)


def slot_bounds(slots):
    """布局中排号、列、层的取值范围，供设置校验使用。"""
    values = [(int(info["rack"][1:]), info["column"], info["level"]) for info in slots.values()]
    return {key: (min(v[i] for v in values), max(v[i] for v in values))
            for i, key in enumerate(("rack", "column", "level"))}


class WarehouseLayout:
    def __init__(self, layer_weight=1.0, data=None):
        self.layer_weight = layer_weight
        self.shortest = lru_cache(maxsize=None)(self.shortest)
        data = data or read_layout()
        self.nodes = {node["id"]: dict(x=node["x"], y=node["y"]) for node in data["nodes"]}
        self.graph = {node: {} for node in self.nodes}
        for aisle in data["aisles"]:
            self.edge(aisle["from"], aisle["to"])
        self.slots = {slot["slot_id"]: dict(slot) for slot in data["slots"]}

    def edge(self, a, b):
        p, q = self.nodes[a], self.nodes[b]
        distance = abs(p["x"] - q["x"]) + abs(p["y"] - q["y"])
        self.graph[a][b] = self.graph[b][a] = distance

    def shortest(self, start, end):
        queue, distances, prev = [(0., start)], {start: 0.}, {}
        while queue:
            distance, node = heapq.heappop(queue)
            if distance != distances[node]:
                continue
            if node == end:
                path = [end]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                return distance, list(reversed(path))
            for nxt, length in self.graph.get(node, {}).items():
                total = distance + length
                if total < distances.get(nxt, float("inf")):
                    distances[nxt], prev[nxt] = total, node
                    heapq.heappush(queue, (total, nxt))
        raise ValueError(f"通道不可达：{start} → {end}")

    def leg(self, start, end):
        a, b = self.slots.get(start), self.slots.get(end)
        distance, path = self.shortest(a["node"] if a else start, b["node"] if b else end)
        height_a, height_b = (a["level"] - 1 if a else 0), (b["level"] - 1 if b else 0)
        moves = a and b and (a["rack"], a["column"]) != (b["rack"], b["column"])
        levels = height_a + height_b if moves else abs(height_a - height_b)
        vertical = levels * 1.7 * self.layer_weight
        return dict(start=start, end=end, distance=distance + vertical,
                    horizontal_distance=distance, vertical_distance=vertical,
                    path=[self.nodes[n] for n in path])
