"""媒体v1控制封包、跨进程同步有界共享环和消费时钟。"""
import json
import struct
import time
import uuid
from multiprocessing import Condition, RLock, Array
from multiprocessing.shared_memory import SharedMemory


def encode(message):
    if not isinstance(message,dict):raise ValueError('控制消息必须为JSON对象')
    for field in ('message_id','type','epoch'):
        if not isinstance(message.get(field),str) or not message[field].strip():raise ValueError('控制标识必须为非空字符串')
    if not isinstance(message.get('payload'),dict):raise ValueError('控制payload必须为对象')
    raw = json.dumps(message, ensure_ascii=False).encode('utf-8')
    if not 0 < len(raw) <= 1048576:
        raise ValueError('控制帧长度非法')
    for field in ('message_id', 'type', 'epoch', 'payload'):
        if field not in message:
            raise ValueError('控制字段缺失')
    return struct.pack('<I', len(raw)) + raw


def receive(sock, timeout=5):
    deadline = time.monotonic() + timeout

    def exact(n):
        buf = bytearray()
        while len(buf) < n:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise TimeoutError('控制帧读取超时')
            sock.settimeout(remain)
            block = sock.recv(n - len(buf))
            if not block:
                raise ConnectionError('控制连接中断')
            buf.extend(block)
        return bytes(buf)

    size = struct.unpack('<I', exact(4))[0]
    if not 0 < size <= 1048576:
        raise ValueError('控制帧长度非法')
    result = json.loads(exact(size).decode('utf-8', errors='strict'))
    encode(result)
    return result


class SharedRing:
    """所有者创建；子进程继承同步对象，经name重新连接内存。"""
    def __init__(self, slots, slot_bytes):
        self.slots, self.slot_bytes = slots, slot_bytes
        self.epoch = uuid.uuid4().hex
        self.memory = SharedMemory(create=True, size=slots * slot_bytes)
        self.name = self.memory.name
        self.condition = Condition(RLock())
        self.states = Array('i', slots, lock=False)
        self.generations = Array('q', slots, lock=False)
        self.lengths = Array('q', slots, lock=False)
        self.cancelled = Array('b', 1, lock=False)

    def publish(self, payload, timeout=1):
        if len(payload) > self.slot_bytes:
            raise ValueError('媒体块超出槽位')
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                if self.cancelled[0]:
                    raise InterruptedError('流已取消')
                free = next((i for i in range(self.slots) if self.states[i] == 0), None)
                if free is not None:
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError('媒体环已满')
                self.condition.wait(left)
            self.states[free] = 1
            self.generations[free] += 1
            offset = free * self.slot_bytes
            self.memory.buf[offset:offset + len(payload)] = payload
            self.lengths[free]=len(payload)
            self.states[free] = 2
            self.condition.notify_all()
            return (self.epoch, free, self.generations[free], len(payload))

    def read(self, descriptor):
        epoch, slot, generation, size = descriptor
        with self.condition:
            if (epoch != self.epoch or type(slot) is not int or not 0 <= slot < self.slots
                    or type(generation) is not int or self.generations[slot] != generation or self.states[slot] != 2
                    or type(size) is not int or size != self.lengths[slot]):
                raise ValueError('旧代次、重复或无效媒体通知')
            self.states[slot] = 3
            # 安全复制后仍要求release；显示副本由消费方计入预算。
            return bytes(self.memory.buf[slot * self.slot_bytes:slot * self.slot_bytes + size])

    def release(self, descriptor):
        epoch, slot, generation, size = descriptor
        with self.condition:
            if (epoch != self.epoch or type(slot) is not int or not 0 <= slot < self.slots
                    or type(generation) is not int or generation != self.generations[slot] or self.states[slot] != 3
                    or type(size) is not int or size != self.lengths[slot]):
                return False
            self.states[slot] = 0
            self.condition.notify_all()
            return True

    def abort(self):
        with self.condition:
            self.cancelled[0] = 1
            self.condition.notify_all()

    def close(self):
        self.abort()
        self.memory.close()
        self.memory.unlink()

    def __getstate__(self):
        state = self.__dict__.copy()
        state.pop('memory')
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self.memory = SharedMemory(name=self.name)


class ConsumptionClock:
    def __init__(self):
        self.played_pts = 0

    def update(self, consumed=None, submitted=None, queued=None):
        if consumed is not None:
            value, quality = consumed, 'device_reported'
        elif submitted is not None and queued is not None:
            value, quality = submitted - queued, 'estimated'
        else:
            raise ValueError('缺少消费位置；提交量不能单独作为时钟')
        if value < self.played_pts:
            raise ValueError('消费时钟倒退')
        self.played_pts = value
        return {'played_pts': value, 'clock_quality': quality}
