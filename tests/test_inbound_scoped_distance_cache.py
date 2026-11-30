from core import settings_scope
from modules.slotting.inbound_distance_cache import ScopedDistanceCaches
from modules.slotting.inbound_objectives import integer_distance_costs
from core.warehouse_layout import WarehouseLayout


def test_scopes_keep_separate_geometry_and_lru(monkeypatch):
    pool = ScopedDistanceCaches(limit=2)
    scope = dict(org_code="O", warehouse_code="A", project_code="P")
    def get(selected, weight=1):
        monkeypatch.setattr(settings_scope, "current_scope", lambda: selected)
        # 缓存池直接导入的函数也要使用相同测试作用域。
        monkeypatch.setattr("modules.slotting.inbound_distance_cache.current_scope", lambda: selected)
        with pool.acquire() as cache:
            costs, meta = integer_distance_costs(
                WarehouseLayout(weight), ["C15-1-2"], 1, float("inf"), cache=cache,
            )
            assert costs is not None
            return cache, meta
    a, _ = get(scope)
    b, _ = get(scope | dict(warehouse_code="B"), 2)
    again, meta = get(scope)
    assert again is a and a is not b
    assert meta["geometry_cache"]["slot_hits"] == 1
    changed, meta = get(scope, 3)
    assert changed is a and meta["geometry_cache"]["changed"]
    get(scope | dict(project_code="Q"))
    assert len(pool.entries) == 2
    replacement, _ = get(scope | dict(warehouse_code="B"), 2)
    assert replacement is not b
