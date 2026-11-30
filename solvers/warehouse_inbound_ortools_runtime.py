"""Web入库OR-Tools：每进程一个专属线程及有界排队。"""
import atexit
from concurrent.futures import Future
from contextvars import copy_context
import os
from queue import Full, Queue
from threading import Lock, Thread, get_ident
from time import perf_counter

from solvers import warehouse_inbound_ortools as backend


class InboundOrtoolsRuntime:
    def __init__(self):
        self.queue = Queue(maxsize=8)
        self.lock = Lock()
        self.closed = False
        # daemon允许解释器进入atexit；atexit及Web shutdown均会显式join并在原线程清理。
        self.thread = Thread(target=self._loop, name="inbound-ortools", daemon=True)
        self.thread.start()

    def submit(self, *args):
        if get_ident() == self.thread.ident:
            raise RuntimeError("OR-Tools求解线程不允许递归提交入库任务")
        future = Future()
        with self.lock:
            if self.closed:
                raise RuntimeError("OR-Tools入库服务正在关闭")
            try:
                self.queue.put_nowait((future, copy_context(), args, perf_counter()))
            except Full:
                raise RuntimeError("OR-Tools入库任务繁忙，已有8个请求排队，请稍后重试") from None
        return future

    def _loop(self):
        while True:
            item = self.queue.get()
            try:
                if item is None:
                    break
                future, context, args, queued_at = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    result = context.run(self._execute, args, queued_at)
                except BaseException as error:
                    future.set_exception(error)
                else:
                    future.set_result(result)
            finally:
                self.queue.task_done()

    def _execute(self, args, queued_at):
        metadata = dict(process_id=os.getpid(), worker_thread_id=get_ident(),
                        queue_limit=8, queue_wait_s=perf_counter() - queued_at)
        try:
            result = backend.solve(*args)
        except Exception as error:
            error.ortools_runtime = metadata
            raise
        result["ortools_runtime"] = metadata
        return result

    def close(self):
        if get_ident() == self.thread.ident:
            raise RuntimeError("OR-Tools求解线程不能等待自身关闭")
        with self.lock:
            first = not self.closed
            self.closed = True
        if first:
            # sentinel排在已接收请求之后，不取消正在求解或排队的任务。
            self.queue.put(None)
        self.thread.join()


_lock = Lock()
_runtime = None
_stopped = False


def start_runtime():
    global _stopped
    with _lock:
        _stopped = False


def solve(*args):
    global _runtime
    with _lock:
        if _stopped:
            raise RuntimeError("OR-Tools入库服务已关闭，请重启服务")
        if _runtime is None:
            _runtime = InboundOrtoolsRuntime()
        future = _runtime.submit(*args)
    return future.result()


def shutdown_runtime():
    global _runtime, _stopped
    with _lock:
        _stopped = True
        runtime, _runtime = _runtime, None
        if runtime is not None:
            runtime.close()


atexit.register(shutdown_runtime)
