"""控制服务与工作台共用的状态轮询间隔，不影响媒体时钟。"""

def interval(session, busy=False):
    if not session:
        return 1.0
    if busy or session.get('status') in ('pausing', 'ending'):
        return .1
    return .5
