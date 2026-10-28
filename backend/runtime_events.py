"""本地有界事件索引；与业务数据库隔离，提交后才对查询可见。"""
from contextlib import contextmanager
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path


# 只保留低频管理操作及最终故障审计；播放/模型阶段从不写业务events表。
AUDIT_KINDS = {
    'avatar.created', 'avatar.deleted', 'avatar.saved', 'avatar.image_uploaded',
    'pose.created', 'pose.updated', 'prompt.updated', 'service.saved',
    'playback_settings.saved', 'video_group.saved', 'video_group.batch_saved',
    'video_group.member_moved', 'asset.enabled', 'asset.removed', 'asset.edited',
    'asset.endpoint_confirmed', 'asset.endpoint_uploaded', 'asset.reference_changed',
    'asset.original_audio_updated', 'asset.update_queue_control', 'asset.force_process',
    'session.started', 'session.ended', 'session.faulted', 'session.end_timeout',
    'task.failed', 'task.cancelled', 'comfy.confirmed_oom',
}


def redact(value):
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()
                if not any(word in k.lower() for word in
                           ('password', 'secret', 'token', 'api_key', 'key_ref', 'authorization', 'headers'))}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


class RuntimeEvents:
    def __init__(self, path, config, floor=0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.lock = threading.RLock()
        self.error = None
        self.last_cleanup = 0
        self.pending_finishes = {}
        with self.connect() as db:
            db.execute('PRAGMA auto_vacuum=INCREMENTAL')
            db.execute('CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                       'event_id TEXT UNIQUE NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL, '
                       'session_id TEXT, task_id TEXT, data TEXT NOT NULL, committed INTEGER NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS event_task ON events(task_id, seq)')
            db.execute('CREATE INDEX IF NOT EXISTS event_time ON events(time)')
            db.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value INTEGER)')
            db.execute('INSERT OR IGNORE INTO metadata VALUES ("legacy_floor", ?)', (floor,))
            self.legacy_floor = db.execute('SELECT value FROM metadata WHERE key="legacy_floor"').fetchone()[0]
            db.execute('INSERT OR IGNORE INTO metadata VALUES ("pruned_through", 0)')
            self.pruned_through = db.execute('SELECT value FROM metadata WHERE key="pruned_through"').fetchone()[0]
            # 只有一个控制服务所有者；进程崩溃遗留的未提交记录不冒充成功。
            db.execute('DELETE FROM events WHERE committed=0')
            db.execute('INSERT INTO sqlite_sequence(name,seq) SELECT "events",? WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name="events")', (floor,))
            db.execute('UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name="events"', (floor,))

    @contextmanager
    def connect(self):
        connection = None
        try:
            connection = sqlite3.connect(self.path, timeout=5)
            page = connection.execute('PRAGMA page_size').fetchone()[0]
            limit = max(32, int(self.config.get('event_index_limit_mb', 128)*1024**2 // page))
            connection.execute('PRAGMA max_page_count='+str(limit))
            with connection:
                yield connection
        except (OSError, sqlite3.Error):
            self.error = '本地事件存储不可写，请检查磁盘、空间及权限'
            raise
        finally:
            if connection is not None:
                connection.close()

    def replay(self, value):
        with self.lock, self.connect() as db:
            existing = db.execute('SELECT seq FROM events WHERE event_id=?', (value['event_id'],)).fetchone()
        if existing:
            return
        seq = self.reserve(value['event_type'], {'error_code': value.get('error_code')},
                           value.get('session_id'), value.get('task_id'),
                           value['event_id'], value.get('time_utc'))
        self.finish([seq], True)

    def probe(self):
        for committed in (False, True):
            pending = [seq for seq, state in list(self.pending_finishes.items()) if state is committed]
            self.finish(pending, committed)
        seq = self.reserve('logging.probe')
        self.finish([seq], False)
        self.error = None

    def import_audit(self, row):
        # 恢复业务库已提交、但本地提交可见标记尚未落盘时发生崩溃的低频审计。
        if row.time < time.time()-self.config['file_retention_days']*86400:
            return
        with self.lock, self.connect() as db:
            db.execute('INSERT OR IGNORE INTO events(seq,event_id,time,kind,session_id,task_id,data,committed) '
                       'VALUES (?,?,?,?,?,?,?,1)', (row.seq, row.event_id, row.time, row.kind,
                       row.session_id, row.task_id, json.dumps(redact(row.data), ensure_ascii=False)))

    def reserve(self, kind, data=None, session_id=None, task_id=None, event_id=None, timestamp=None):
        now = time.time() if timestamp is None else timestamp
        body = {**redact(data or {}), 'recorded_at': now}
        raw = json.dumps(body, ensure_ascii=False, allow_nan=False)
        if len(raw.encode('utf-8')) > 1024 * 1024:
            raise ValueError('单条运行事件超过1MiB上限')
        for attempt in range(2):
            try:
                with self.lock, self.connect() as db:
                    self.cleanup(db, force=bool(attempt))
                    seq = db.execute('INSERT INTO events(event_id,time,kind,session_id,task_id,data,committed) '
                                     'VALUES (?,?,?,?,?,?,0)',
                                     (event_id or uuid.uuid4().hex, now, kind, session_id, task_id, raw)).lastrowid
                return seq
            except sqlite3.OperationalError as exc:
                if attempt or getattr(exc, 'sqlite_errorcode', None) != sqlite3.SQLITE_FULL:
                    raise
                # 索引到达上限时只淘汰本地旧运行记录；真实磁盘故障仍失败停接纳。
                continue

    def finish(self, sequences, committed):
        if not sequences:
            return
        try:
            with self.lock, self.connect() as db:
                for seq in sequences:
                    if committed:
                        db.execute('UPDATE events SET committed=1 WHERE seq=?', (seq,))
                    else:
                        db.execute('DELETE FROM events WHERE seq=? AND committed=0', (seq,))
            for seq in sequences:
                self.pending_finishes.pop(seq, None)
            if not self.pending_finishes:
                self.error = None
        except (OSError, sqlite3.Error):
            self.pending_finishes.update({seq: committed for seq in sequences})
            self.error = '本地事件存储不可写，请检查磁盘及权限'
            raise

    def query(self, after=0, task_id=None, session_id=None, kind='', since=0, until=1e20, limit=500):
        clauses, args = ['committed=1', 'seq>?', 'time>=?', 'time<=?',
                         'seq<coalesce((SELECT min(seq) FROM events WHERE committed=0),9223372036854775807)'], [after, since, until]
        for name, value in [('task_id', task_id), ('session_id', session_id)]:
            if value:
                clauses.append(name+'=?')
                args.append(value)
        if kind:
            clauses.append('substr(kind,1,?)=?')
            args.extend([len(kind), kind])
        with self.lock, self.connect() as db:
            rows = db.execute('SELECT seq,event_id,time,kind,session_id,task_id,data FROM events WHERE '
                              + ' AND '.join(clauses)+' ORDER BY seq LIMIT ?', [*args, min(500, limit)]).fetchall()
        return [dict(seq=r[0], event_id=r[1], time=r[2], kind=r[3], session_id=r[4],
                     task_id=r[5], data=json.loads(r[6])) for r in rows]

    def latest(self, kind, task_id):
        with self.lock, self.connect() as db:
            row = db.execute('SELECT time,data FROM events WHERE committed=1 AND kind=? AND task_id=? '
                             'ORDER BY seq DESC LIMIT 1', (kind, task_id)).fetchone()
        return (row[0], json.loads(row[1])) if row else (None, {})

    def cleanup(self, db=None, force=False):
        if db is None:
            with self.lock, self.connect() as connection:
                return self.cleanup(connection, force=force)
        if not force and time.monotonic() - self.last_cleanup < 60:
            return
        self.last_cleanup = time.monotonic()
        cutoff = time.time()-self.config['file_retention_days']*86400
        removed = db.execute('SELECT max(seq) FROM events WHERE committed=1 AND time<?', (cutoff,)).fetchone()[0]
        self.pruned_through = max(self.pruned_through, removed or 0)
        db.execute('DELETE FROM events WHERE committed=1 AND time<?', (cutoff,))
        # 独立索引预算，不侵占JSONL轮转预算；删除后回收空闲页。
        cap = self.config.get('event_index_limit_mb', 128)*1024**2
        target = cap - min(cap//4, 2*1024**2)
        while True:
            size = (db.execute('PRAGMA page_count').fetchone()[0]
                    - db.execute('PRAGMA freelist_count').fetchone()[0])*db.execute('PRAGMA page_size').fetchone()[0]
            if size <= target:
                break
            oldest = db.execute('SELECT seq FROM events WHERE committed=1 ORDER BY seq LIMIT 1000').fetchall()
            self.pruned_through = max([self.pruned_through, *(row[0] for row in oldest)])
            cursor = db.execute('DELETE FROM events WHERE seq IN '
                                '(SELECT seq FROM events WHERE committed=1 ORDER BY seq LIMIT 1000)')
            if cursor.rowcount == 0:
                raise OSError('本地事件索引预算耗尽')
        db.execute('UPDATE metadata SET value=? WHERE key="pruned_through"', (self.pruned_through,))
        db.execute('PRAGMA incremental_vacuum')
