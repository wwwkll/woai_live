"""全局审核模型调用调度：按矩阵包准入，允许有限临时超出，超限排队。

两套审核（提示词最后检查、四阶段审核）的所有真实模型调用都从这里发出，
线程数等于“全局并发 + 临时超出额度”。调度单位是包：一次单调用是大小为 1
的包，矩阵的一波并发调用是一个整包；整包要么一起放行，要么一起排队。
"""
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor


RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def retry_settings(service):
    """返回（总窗口秒、重试间隔秒、最多尝试次数）。"""
    llm = (service.config.get('models', {}) or {}).get('llm', {}) or {}
    try:
        window = int(llm.get('review_retry_window_seconds', 120))
    except (TypeError, ValueError):
        window = 120
    try:
        interval = int(llm.get('review_retry_interval_seconds', 10))
    except (TypeError, ValueError):
        interval = 10
    try:
        attempts = int(llm.get('review_retry_attempts', 13))
    except (TypeError, ValueError):
        attempts = 13
    return max(0, window), max(1, interval), max(1, attempts)


def retryable_status(status):
    return status in RETRYABLE_STATUS or status is None


class ReviewTargetLocks:
    """两套审核共用的目标锁：同一目标的同一审核线不能同时跑两份审核。

    规则线沿用目标本身，建议线在目标后追加线名；因此同一份文档或提示词的
    规则线与建议线可以并发执行，不会互相等待。
    """

    def __init__(self):
        self._locks = {}
        self._guard = threading.Lock()

    def lock(self, key):
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock


class CallTicket:
    """一次真实模型调用的凭证，保留排队与执行耗时供日志使用。"""

    def __init__(self, fn):
        self.fn = fn
        self.future = Future()
        self.queued_at = time.monotonic()
        self.started_at = None
        self.finished_at = None
        self.queue_ms = 0
        self.call_ms = 0

    def result(self, timeout=None):
        return self.future.result(timeout)


class ReviewCallScheduler:
    def __init__(self, concurrency=50, overshoot=10):
        self.limit = max(1, int(concurrency))
        self.overshoot = min(max(0, int(overshoot)), self.limit)
        self.capacity = self.limit + self.overshoot
        self.executor = ThreadPoolExecutor(max_workers=self.capacity,
                                           thread_name_prefix='drama-review-call')
        self.condition = threading.Condition()
        self.pending = []
        self.last_group = None
        self.active = 0
        self.closed = False
        self.admitted = 0
        self.queued = 0
        self.overshoot_times = 0
        self.max_active = 0
        self._thread = threading.Thread(target=self._dispatch, daemon=True,
                                        name='drama-review-scheduler')
        self._thread.start()

    def submit(self, calls, group=''):
        """提交一个包；同一项目连续占满时按项目轮转，避免单个项目饿死其他项目。"""
        tickets = [CallTicket(call) for call in calls]
        if not tickets:
            return []
        with self.condition:
            if self.closed:
                for ticket in tickets:
                    ticket.future.set_exception(RuntimeError('审核调度器已停止'))
                return tickets
            self.pending.append((group or '', tickets))
            self.queued += len(tickets)
            self.condition.notify_all()
        return tickets

    def run(self, calls, timeout=None, group=''):
        """并发执行一个包并等待全部结束；逐项返回结果或异常，不互相中断。"""
        tickets = self.submit(calls, group=group)
        results = []
        for ticket in tickets:
            try:
                results.append((ticket.result(timeout), None, ticket))
            except BaseException as exc:
                results.append((None, exc, ticket))
        return results

    def run_one(self, call, timeout=None, group=''):
        value, error, ticket = self.run([call], timeout, group=group)[0]
        if error is not None:
            raise error
        return value

    def snapshot(self):
        with self.condition:
            return {'limit': self.limit, 'overshoot': self.overshoot,
                    'capacity': self.capacity, 'active': self.active,
                    'queued_calls': sum(len(item[1]) for item in self.pending),
                    'queued_bundles': len(self.pending),
                    'admitted': self.admitted, 'queued_total': self.queued,
                    'overshoot_times': self.overshoot_times,
                    'max_active': self.max_active}

    def _dispatch(self):
        while True:
            with self.condition:
                bundle = None
                while not self.closed:
                    if not self.pending:
                        self.condition.wait()
                        continue
                    position = 0
                    if self.last_group is not None:
                        for pos, (group, _) in enumerate(self.pending):
                            if group != self.last_group:
                                position = pos
                                break
                    group, tickets = self.pending[position]
                    candidate = tickets
                    split = False
                    if len(candidate) > self.capacity:
                        # 超大包按容量拆波次，避免透支执行器线程。
                        candidate = candidate[:self.capacity]
                        self.pending[position] = (group, tickets[self.capacity:])
                        split = True
                    size = len(candidate)
                    if self.active < self.limit and self.active + size <= self.capacity:
                        if not split:
                            self.pending.pop(position)
                        bundle = candidate
                        self.last_group = group
                        self.active += size
                        self.admitted += size
                        self.max_active = max(self.max_active, self.active)
                        if self.active > self.limit:
                            self.overshoot_times += 1
                        break
                    self.condition.wait()
                if self.closed:
                    for _, tickets in self.pending:
                        for ticket in tickets:
                            if not ticket.future.done():
                                ticket.future.set_exception(
                                    RuntimeError('审核调度器已停止'))
                    self.pending = []
                    return
            for ticket in bundle:
                self.executor.submit(self._run, ticket)

    def _run(self, ticket):
        ticket.started_at = time.monotonic()
        ticket.queue_ms = int((ticket.started_at - ticket.queued_at) * 1000)
        try:
            ticket.future.set_result(ticket.fn())
        except BaseException as exc:
            ticket.future.set_exception(exc)
        finally:
            ticket.finished_at = time.monotonic()
            ticket.call_ms = int((ticket.finished_at - ticket.started_at) * 1000)
            with self.condition:
                self.active -= 1
                if self.active < self.limit:
                    self.condition.notify_all()

    def shutdown(self, wait=False):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        self._thread.join(timeout=2)
        self.executor.shutdown(wait=wait, cancel_futures=True)
