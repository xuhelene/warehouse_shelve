"""按请求作用域保留有界的距离缓存，几何签名仍由缓存自身校验。"""
from collections import OrderedDict
from contextlib import contextmanager
from threading import Lock

from core.settings_scope import current_scope, scope_key
from modules.slotting.inbound_objectives import ExactDistanceCache


class ScopedDistanceCaches:
    def __init__(self, limit=16):
        self.limit = limit
        self.entries = OrderedDict()
        self.lock = Lock()

    @contextmanager
    def acquire(self):
        scope = current_scope()
        key = scope_key(scope) if scope is not None else None
        # 持锁覆盖缓存使用，避免被淘汰的缓存仍被并发修改。
        with self.lock:
            cache = self.entries.pop(key, None)
            if cache is None:
                cache = ExactDistanceCache()
            self.entries[key] = cache
            while len(self.entries) > self.limit:
                self.entries.popitem(last=False)
            yield cache
