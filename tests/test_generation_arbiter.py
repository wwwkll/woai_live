"""合并调度裁决：先按队首提交时间选边，之后整边清空再换边、互斥占用与暂停让位。"""
import threading

from backend.generation_arbiter import GenerationArbiter


class Source:
    def __init__(self, name, label, executor='local-comfyui', **state):
        self.name, self.label, self.executor = name, label, executor
        self.wake = threading.Event()
        self.state = {'enabled': True, 'paused': False, 'blocked': None, 'busy': False,
                      'head_id': None, 'head_created': None, **state}

    def dispatch_state(self, db):
        return {'name': self.name, 'executor': self.executor, **self.state}


def build(live=None, drama=None):
    arbiter = GenerationArbiter()
    live = live or Source('live', '直播生成队列')
    drama = drama or Source('drama', '短剧生成队列')
    arbiter.register(live)
    arbiter.register(drama)
    return arbiter, live, drama


def test_earlier_submission_wins():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=20),
        Source('drama', '短剧生成队列', head_id='b', head_created=10))
    assert arbiter.decide(None, 'live') == (False, '短剧生成队列 有更早提交的任务')
    assert arbiter.decide(None, 'drama') == (True, '')


def test_later_submission_yields():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('drama', '短剧生成队列', head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (True, '')
    assert arbiter.decide(None, 'drama') == (False, '直播生成队列 队列尚未清空')


def test_started_side_keeps_priority_until_drained():
    """一旦直播先开始，即使短剧队首后来更早，也要等直播清空。"""
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('drama', '短剧生成队列', head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (True, '')
    live.state.update(head_id='c', head_created=30)
    assert arbiter.decide(None, 'drama') == (False, '直播生成队列 队列尚未清空')
    assert arbiter.decide(None, 'live') == (True, '')


def test_switch_when_active_side_drains():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('drama', '短剧生成队列', head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (True, '')
    live.state.update(head_id=None, head_created=None)
    assert arbiter.decide(None, 'drama') == (True, '')
    live.state.update(head_id='c', head_created=30)
    assert arbiter.decide(None, 'live') == (False, '短剧生成队列 队列尚未清空')


def test_active_side_pause_releases_priority():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('drama', '短剧生成队列', head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (True, '')
    live.state.update(paused=True)
    assert arbiter.decide(None, 'drama') == (True, '')


def test_active_side_busy_without_head_blocks_then_releases():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('drama', '短剧生成队列', head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (True, '')
    live.state.update(head_id=None, head_created=None, busy=True)
    assert arbiter.decide(None, 'drama') == (False, '直播生成队列 正在执行任务')
    live.state.update(busy=False)
    assert arbiter.decide(None, 'drama') == (True, '')


def test_other_executor_not_held_by_active_side():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('cloud', '线上生成', executor='cloud-a', head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (True, '')
    assert arbiter.decide(None, 'cloud') == (True, '')


def test_busy_peer_blocks_dispatch():
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=10),
        Source('drama', '短剧生成队列', busy=True, head_id='b', head_created=20))
    assert arbiter.decide(None, 'live') == (False, '短剧生成队列 正在执行任务')


def test_paused_peer_does_not_deadlock():
    """对方暂停时不让位，否则两边会永久互相等待。"""
    arbiter, live, drama = build(
        Source('live', '直播生成队列', head_id='a', head_created=20),
        Source('drama', '短剧生成队列', paused=True, head_id='b', head_created=10))
    assert arbiter.decide(None, 'live') == (True, '')


def test_blocked_or_disabled_peer_does_not_block():
    arbiter, _, _ = build(
        Source('live', '直播生成队列', head_id='a', head_created=20),
        Source('drama', '短剧生成队列', blocked='运行模式为 MAINTAINANCE', head_id='b', head_created=10))
    assert arbiter.decide(None, 'live') == (True, '')
    arbiter, _, _ = build(
        Source('live', '直播生成队列', head_id='a', head_created=20),
        Source('drama', '短剧生成队列', enabled=False, head_id='b', head_created=10))
    assert arbiter.decide(None, 'live') == (True, '')


def test_other_executor_does_not_compete():
    arbiter, _, _ = build(
        Source('live', '直播生成队列', head_id='a', head_created=20),
        Source('cloud', '线上生成', executor='cloud-a', head_id='b', head_created=10))
    assert arbiter.decide(None, 'live') == (True, '')


def test_own_pause_or_empty_queue_denies():
    arbiter, _, _ = build(Source('live', '直播生成队列', paused=True, head_id='a', head_created=1))
    assert arbiter.decide(None, 'live') == (False, '队列已暂停')
    arbiter, _, _ = build(Source('live', '直播生成队列'))
    assert arbiter.decide(None, 'live') == (False, '没有等待任务')


def test_wake_peers_only_same_executor():
    arbiter, live, drama = build()
    cloud = Source('cloud', '线上生成', executor='cloud-a')
    arbiter.register(cloud)
    arbiter.wake_peers('live')
    assert drama.wake.is_set() and not cloud.wake.is_set()
