"""全局审核调用调度：矩阵包准入、临时超出与排队。"""
import threading
import time

from backend.drama.review_scheduler import ReviewCallScheduler, retry_settings


def test_bundle_can_temporarily_overshoot_then_queue():
    scheduler = ReviewCallScheduler(concurrency=2, overshoot=1)
    gate = threading.Event()
    started = []

    def hold(index):
        started.append(index)
        gate.wait(2)
        return index

    try:
        first = scheduler.submit([lambda: hold('a'), lambda: hold('b')])
        deadline = time.monotonic() + 2
        while len(started) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sorted(started) == ['a', 'b']
        # 已满 2 路时，下一包整包排队，不拆散。
        second = scheduler.submit([lambda: hold('c'), lambda: hold('d')])
        time.sleep(0.1)
        assert 'c' not in started and 'd' not in started
        gate.set()
        assert [ticket.result(2) for ticket in first] == ['a', 'b']
        assert sorted(ticket.result(2) for ticket in second) == ['c', 'd']
        stats = scheduler.snapshot()
        assert stats['admitted'] == 4 and 2 <= stats['max_active'] <= 3
    finally:
        gate.set()
        scheduler.shutdown()


def test_bundle_allows_overshoot_when_below_limit():
    scheduler = ReviewCallScheduler(concurrency=2, overshoot=2)
    gate = threading.Event()

    def hold():
        gate.wait(2)
        return True

    try:
        first = scheduler.submit([hold])
        time.sleep(0.05)
        # 当前 1 路在跑，2 路包可以整包放行到 3 路，属于允许的临时超出。
        second = scheduler.submit([hold, hold])
        time.sleep(0.1)
        assert scheduler.snapshot()['active'] == 3
        gate.set()
        assert first[0].result(2) is True
        assert [ticket.result(2) for ticket in second] == [True, True]
    finally:
        gate.set()
        scheduler.shutdown()


def test_retry_settings_defaults():
    class Service:
        config = {'models': {'llm': {}}}

    window, interval, attempts = retry_settings(Service())
    assert (window, interval, attempts) == (120, 10, 13)


def test_oversized_bundle_is_split_without_losing_calls():
    scheduler = ReviewCallScheduler(concurrency=2, overshoot=1)
    try:
        results = scheduler.run([lambda index=index: index for index in range(6)], timeout=5)
        assert [value for value, error, _ in results] == list(range(6))
        assert all(error is None for _, error, _ in results)
    finally:
        scheduler.shutdown()

