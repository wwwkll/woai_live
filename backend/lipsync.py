"""本地口型流式的有界缓冲与欠载判定；以48kHz tick计。"""

FRAME_TICKS = 1920  # 25fps
TICKS_PER_MS = 48


class BufferFull(ValueError):
    """缓冲达到上限，生产者必须暂停拉流。"""


class BufferEmpty(ValueError):
    """缓冲不足以覆盖本次消费，按欠载处理。"""


class SegmentBuffer:
    """单句口型缓冲状态机：filling → ready → playing → done，欠载单独计数。

    启动门槛与容量都以毫秒给出，内部换算为会话媒体tick。
    ready 只表示达到启动门槛，不表示整句生成完毕。
    """

    def __init__(self, startup_ms=1000, capacity_ms=2000):
        if type(startup_ms) is not int or type(capacity_ms) is not int:
            raise ValueError('缓冲参数须为整数毫秒')
        if startup_ms <= 0 or capacity_ms < startup_ms:
            raise ValueError('缓冲容量不得小于启动门槛')
        self.startup = startup_ms * TICKS_PER_MS
        self.capacity = capacity_ms * TICKS_PER_MS
        self.buffered = 0
        self.pushed = 0
        self.consumed = 0
        self.underruns = 0
        self.started = False
        self.finished = False
        self.state = 'filling'

    @property
    def ready(self):
        return self.buffered >= self.startup

    @property
    def full(self):
        return self.buffered >= self.capacity

    def push(self, ticks):
        """生产者写入已生成的媒体tick；超过容量时拒绝并要求暂停拉流。"""
        if type(ticks) is not int or ticks <= 0:
            raise ValueError('缓冲增量须为正整数tick')
        if self.buffered + ticks > self.capacity:
            raise BufferFull('缓冲已满，须暂停拉流')
        self.buffered += ticks
        self.pushed += ticks
        if not self.started and self.ready:
            self.state = 'ready'
        return self.buffered

    def start(self):
        """达到启动门槛后才允许切入播放。"""
        if not self.ready:
            raise BufferEmpty('未达到启动门槛')
        self.started = True
        self.state = 'playing'
        if self.finished and self.buffered == 0:
            self.state = 'done'

    def consume(self, ticks):
        """播放端按主时钟消费；不足即欠载，不静默补帧。"""
        if type(ticks) is not int or ticks <= 0:
            raise ValueError('消费增量须为正整数tick')
        if self.buffered < ticks:
            self.buffered = 0
            self.underruns += 1
            if self.started:
                self.state = 'underrun'
            raise BufferEmpty('欠载')
        self.buffered -= ticks
        self.consumed += ticks
        if self.started and self.finished and self.buffered == 0:
            self.state = 'done'
        return self.buffered

    def finish(self):
        """生产者声明本句已全部产出，用于判定正常结束而非欠载。"""
        self.finished = True
        if self.started and self.buffered == 0:
            self.state = 'done'
