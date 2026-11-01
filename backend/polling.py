"""控制服务与工作台共用的状态轮询间隔，不影响媒体时钟。"""

def interval(session, busy=False, idle=1.0):
    if not session:
        # 控制服务空闲时用较长兜底间隔；工作台状态计时仍沿用默认 1 秒。
        return idle
    if busy or session.get('status') in ('pausing', 'ending'):
        return .1
    return .5
