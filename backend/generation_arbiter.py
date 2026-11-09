"""为共用生成资源的多个来源按“整边清空再换边”裁决下一个派发谁。

直播与短剧各自保留独立队列和管控，只在“下一个跑谁”这一步共用本模块。
同一执行资源（默认本地 ComfyUI）第一次派发时，按两边队首的提交时间决定先跑哪一边；
一旦某一边开始执行，就继续跑它的队列，直到该队列没有等待任务或该来源暂停、阻塞、
未启用，才换到另一边。同一时刻仍然只允许一个任务占用执行资源。
一方暂停、未启用或运行模式不允许时不让位，避免互相等待造成死锁。

以后接入第二台 ComfyUI 或线上生成入口时，新来源实现同样的接口并登记不同的
executor 即可与本地来源分开排序，不需要改动已有队列。
"""
import threading


class GenerationArbiter:
    def __init__(self):
        self.sources = {}
        # 当前优先清空的来源；只在内存保存，重启后重新按队首提交时间选择。
        self.active = None
        self.lock = threading.RLock()

    def register(self, source):
        """登记生成来源；来源须提供 name、label、executor、wake 和 dispatch_state(db)。"""
        self.sources[source.name] = source

    def decide(self, db, name):
        """返回(是否可派发, 等待原因)。调用方须已持有 service.lock 并处于同一事务。"""
        with self.lock:
            source = self.sources.get(name)
            if source is None:
                return True, ''
            mine = source.dispatch_state(db)
            if not mine['enabled']:
                return False, '生成未启用'
            if mine['paused']:
                return False, '队列已暂停'
            if mine['blocked']:
                return False, mine['blocked']
            if mine['head_id'] is None:
                return False, '没有等待任务'
            others = []
            for other_name, other in self.sources.items():
                if other_name == name:
                    continue
                state = other.dispatch_state(db)
                # 只有共用同一执行资源的来源才需要竞争；其他执行器互不影响。
                if state['executor'] != mine['executor'] or not state['enabled']:
                    continue
                # 另一个来源正在执行时，同一执行资源不能被重复占用。
                if state['busy']:
                    return False, '%s 正在执行任务' % other.label
                others.append((other_name, other, state))
            # 已经开始的来源继续清空，直到它没有等待任务或不可运行。
            if self.active and self.active != name:
                active_source = self.sources.get(self.active)
                active_state = (active_source.dispatch_state(db)
                                if active_source is not None else None)
                if (active_state is not None
                        and active_state['executor'] == mine['executor']
                        and active_state['enabled'] and not active_state['paused']
                        and not active_state['blocked']
                        and active_state['head_id'] is not None):
                    return False, '%s 队列尚未清空' % active_source.label
                self.active = None
            # 第一次派发时按队首提交时间选择先跑哪一边；相同时按来源名固定排序。
            if self.active is None:
                candidates = [(mine['head_created'], name)]
                for other_name, other, state in others:
                    if state['paused'] or state['blocked'] or state['head_id'] is None:
                        continue
                    candidates.append((state['head_created'], other_name))
                winner = min(candidates)[1]
                if winner != name:
                    return False, '%s 有更早提交的任务' % self.sources[winner].label
            self.active = name
            return True, ''

    def wake_peers(self, name):
        """一个来源的队列变化时唤醒同执行资源的其他来源，不读取数据库。"""
        source = self.sources.get(name)
        if source is None:
            return
        for other_name, other in self.sources.items():
            if other_name != name and other.executor == source.executor:
                try:
                    other.wake.set()
                except Exception:
                    pass
