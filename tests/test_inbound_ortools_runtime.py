from contextvars import ContextVar
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from solvers import warehouse_inbound_ortools_runtime as runtime


def test_serial_queue_context_and_same_thread_cleanup(monkeypatch):
    entered, release = Event(), Event()
    scope = ContextVar("runtime_test_scope", default=None)
    def solve(*args):
        entered.set()
        assert release.wait(10)
        return dict(scope=scope.get(), config=args[-1])
    monkeypatch.setattr(runtime.backend, "solve", solve)
    worker = runtime.InboundOrtoolsRuntime()
    futures = []
    try:
        token = scope.set("first")
        futures.append(worker.submit(None, None, None, None, None, {"threads": 2}))
        scope.reset(token)
        assert entered.wait(10)
        for index in range(8):
            token = scope.set(index)
            futures.append(worker.submit(None, None, None, None, None, {}))
            scope.reset(token)
        with pytest.raises(RuntimeError, match="8个请求"):
            worker.submit(None, None, None, None, None, {})
        release.set()
        results = [future.result(timeout=10) for future in futures]
        assert [result["scope"] for result in results] == ["first", *range(8)]
        assert results[0]["config"] == {"threads": 2}
        assert all(r["ortools_runtime"]["worker_thread_id"] == worker.thread.ident for r in results)
    finally:
        release.set()
        worker.close()
    worker.close()
    assert worker.thread.ident != get_ident()
    with pytest.raises(RuntimeError, match="关闭"):
        worker.submit()



def test_failure_does_not_stop_worker(monkeypatch):
    def solve(value):
        if value == "fail":
            raise RuntimeError("failed")
        return {}
    monkeypatch.setattr(runtime.backend, "solve", solve)
    worker = runtime.InboundOrtoolsRuntime()
    try:
        with pytest.raises(RuntimeError, match="failed"):
            worker.submit("fail").result(timeout=10)
        assert worker.submit("ok").result(timeout=10)["ortools_runtime"]["queue_limit"] == 8
    finally:
        worker.close()
