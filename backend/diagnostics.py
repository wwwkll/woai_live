"""有界脱敏JSONL与故障备用记录，文件失败向控制面反馈。"""
import json
import logging
from logging.handlers import RotatingFileHandler
import queue
import threading
import time
import uuid
from pathlib import Path

ALLOWED = {'event_id','event_seq','time_utc','monotonic_ns','level','service','instance_id','event_type',
           'trace_id','session_id','message_id','task_id','segment_id','asset_version','config_version',
           'attempt','duration_ms','error_code','count','simulation','stage','chunk_index','status',
           'player_state','played_pts','end_pts','ack_age_ms',
           'tool','action','started_at','finished_at','response_bytes','save_result','review_result',
           'review_id','wait_ms','queue_wait_ms','params_hash',
           'project_id','episode_id','prompt_id','document_id','knowledge_id'}


class Diagnostics:
    def __init__(self, root, config):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.queue = queue.Queue(maxsize=config['queue_capacity'])
        self.error = None
        self.dropped = 0
        self.spool_lock=threading.RLock()
        self.write_lock=threading.RLock()
        self.handler = RotatingFileHandler(self.root / 'control.jsonl', maxBytes=config['rotate_mb'] * 1024**2,
                                          backupCount=max(1,int(config['file_total_limit_mb']//config['rotate_mb']-1)),encoding='utf-8')
        self.handler.setFormatter(logging.Formatter('%(message)s'))
        self.thread = threading.Thread(target=self.consume, daemon=True)
        self.thread.start()

    def emit(self, kind, **fields):
        value = {k:v for k,v in fields.items() if k in ALLOWED}
        value.update(event_type=kind, time_utc=time.time(), monotonic_ns=time.monotonic_ns(), service='control')
        value.setdefault('event_id',uuid.uuid4().hex)
        try:
            self.queue.put_nowait(value)
        except queue.Full:
            self.dropped += 1
            self.error = '日志队列已满，停止接纳；请检查磁盘'
            self.spool(value)

    def spool(self, value):
        with self.spool_lock:self._spool(value)

    def _spool(self,value):
        try:
            path = self.root / 'critical-spool.jsonl'
            value={k:v for k,v in value.items() if k in ALLOWED}
            raw = json.dumps(value, ensure_ascii=False) + '\n'
            size=path.stat().st_size if path.exists() else 0
            if size + len(raw.encode('utf-8')) > self.config['spool_limit_mb']*1024**2:
                self.error = '日志备用记录已满，停止接纳'
                return
            with path.open('a', encoding='utf-8') as target:
                target.write(raw)
        except OSError:
            self.error = '日志及备用目录不可写，停止接纳'

    def replay(self,callback):
        with self.spool_lock:return self._replay(callback)

    def _replay(self,callback):
        path=self.root/'critical-spool.jsonl'
        if not path.exists():return 0
        count=0
        # callback必须按event_id去重；失败保留原spool，禁止先删后回填。
        with path.open('r',encoding='utf-8') as source:
            for line in source:
                value=json.loads(line)
                callback(value)
                count+=1
        path.unlink()
        return count

    def recover(self):
        with self.write_lock:return self._recover()

    def _recover(self):
        if not self.error:return True
        try:
            self.handler.stream.write(json.dumps({'event_type':'logging.probe','time_utc':time.time()})+'\n')
            self.handler.flush()
            if self.queue.qsize()<max(1,self.queue.maxsize//2):
                self.error=None
                return True
        except OSError:
            pass
        return False

    def consume(self):
        while True:
            value = self.queue.get()
            try:
                if value is None:
                    return
                raw = json.dumps(value, ensure_ascii=False)
                # 直接写stream，使磁盘异常可被调用层检测，不由logging吞掉。
                record = logging.LogRecord('woai', logging.INFO, '', 0, raw, (), None)
                with self.write_lock:
                    if self.handler.shouldRollover(record):
                        self.handler.doRollover()
                    self.handler.stream.write(raw + '\n')
                    self.handler.flush()
            except OSError:
                self.error = '日志写入失败，请检查磁盘空间及权限'
                self.spool(value)
            finally:
                self.queue.task_done()

    def cleanup(self):
        cutoff = time.time() - self.config['file_retention_days'] * 86400
        for path in self.root.glob('control.jsonl.*'):
            if path.stat().st_mtime < cutoff:
                path.unlink()

    def close(self):
        self.queue.put(None, timeout=2)
        self.thread.join(timeout=3)
        self.handler.close()
