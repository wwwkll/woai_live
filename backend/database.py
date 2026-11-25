"""事务记录和不可变版本；不在启动时建库/建表。"""
import hashlib
import json
import threading
import time
import uuid
from contextlib import contextmanager
from sqlalchemy import JSON, Float, ForeignKey, Integer, String, Text, UniqueConstraint, create_engine, select, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool
from .config import database_url, project_path
from .runtime_events import RuntimeEvents


def uid():
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class VideoGroup(Base):
    __tablename__ = 'video_groups'
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=uid)
    avatar_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(50))
    version: Mapped[int] = mapped_column(Integer, default=1)
    created: Mapped[float] = mapped_column(Float(precision=53), default=time.time)
    updated: Mapped[float] = mapped_column(Float(precision=53), default=time.time)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class Entity(Base):
    __tablename__ = 'entities'
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    parent: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default='new', index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created: Mapped[float] = mapped_column(Float(precision=53), default=time.time)
    updated: Mapped[float] = mapped_column(Float(precision=53), default=time.time)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    group_id: Mapped[str | None] = mapped_column(ForeignKey('video_groups.id'), index=True)


class Event(Base):
    __tablename__ = 'events'
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, default=uid)
    time: Mapped[float] = mapped_column(Float(precision=53), default=time.time)
    kind: Mapped[str] = mapped_column(String(80), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class Receipt(Base):
    __tablename__ = 'receipts'
    __table_args__ = (UniqueConstraint('scope', 'key'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(80))
    key: Mapped[str] = mapped_column(String(128))
    result: Mapped[dict] = mapped_column(JSON)


class FeedbackIssue(Base):
    __tablename__ = 'drama_feedback_issue'
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=uid)
    code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    project_id: Mapped[str | None] = mapped_column(String(64), index=True)
    episode_id: Mapped[str | None] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(255))
    stage: Mapped[str | None] = mapped_column(String(40))
    category: Mapped[str] = mapped_column(String(32), default='其他', index=True)
    severity: Mapped[str] = mapped_column(String(8), default='P2')
    status: Mapped[str] = mapped_column(String(32), default='open', index=True)
    user_report: Mapped[str] = mapped_column(Text)
    agent_findings: Mapped[list] = mapped_column(JSON, default=list)
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    affected_segments: Mapped[list] = mapped_column(JSON, default=list)
    snapshots: Mapped[list] = mapped_column(JSON, default=list)
    next_actions: Mapped[list] = mapped_column(JSON, default=list)
    progress: Mapped[str] = mapped_column(String(200), default='未开始')
    unresolved: Mapped[list] = mapped_column(JSON, default=list)
    resolved: Mapped[list] = mapped_column(JSON, default=list)
    solution: Mapped[str | None] = mapped_column(Text)
    reporter: Mapped[str] = mapped_column(String(60), default='user')
    resolution: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created: Mapped[float] = mapped_column(Float(precision=53), default=time.time)
    updated: Mapped[float] = mapped_column(Float(precision=53), default=time.time)


def dump(row):
    return {'id': row.id, 'kind': row.kind, 'parent': row.parent, 'status': row.status,
            'version': row.version, 'created': row.created, 'updated': row.updated, **row.data,
            **({'group_id': row.group_id} if row.kind == 'asset' else {})}


class Database:
    def __init__(self, config):
        options = {'poolclass': NullPool} if config['database']['driver'] == 'sqlite' else {}
        self.engine = create_engine(database_url(config), pool_pre_ping=True, **options)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        self.event_lock = threading.RLock()
        self.runtime = None
        self.config = config

    def initialize_events(self):
        with self.event_lock:
            if self.runtime is None:
                with self.factory() as db:
                    floor = db.scalar(select(func.max(Event.seq))) or 0
                root = project_path(self.config['logging']['root'])
                identity = json.dumps([self.config['app']['mode'], self.config['database']], sort_keys=True)
                name = 'runtime-events-'+hashlib.sha256(identity.encode()).hexdigest()[:12]+'.sqlite3'
                self.runtime = RuntimeEvents(root / name, self.config['logging'], floor)
                with self.factory() as db:
                    for row in db.scalars(select(Event).where(Event.seq > self.runtime.legacy_floor).order_by(Event.seq)):
                        self.runtime.import_audit(row)

    def events(self, after=0, task_id=None, session_id=None, kind='', since=0, until=1e20, limit=500):
        self.initialize_events()
        rows = self.runtime.query(after, task_id, session_id, kind, since, until, limit)
        # 旧库只在游标仍位于迁移边界之前时读取；新运行事件无需轮询MySQL。
        boundary = max(self.runtime.legacy_floor, self.runtime.pruned_through)
        if after < boundary:
            with self.factory() as db:
                query = select(Event).where(Event.seq > after, Event.seq <= boundary,
                                             Event.time >= since, Event.time <= until).order_by(Event.seq).limit(limit)
                if task_id:
                    query = query.where(Event.task_id == task_id)
                if session_id:
                    query = query.where(Event.session_id == session_id)
                if kind:
                    query = query.where(Event.kind.startswith(kind, autoescape=True))
                legacy = [dict(seq=e.seq, event_id=e.event_id, time=e.data.get('recorded_at', e.time),
                               kind=e.kind, session_id=e.session_id, task_id=e.task_id, data=e.data)
                          for e in db.scalars(query)]
            merged = {row['seq']: row for row in [*legacy, *rows]}
            rows = sorted(merged.values(), key=lambda row: row['seq'])[:limit]
        return rows

    @contextmanager
    def transaction(self):
        pending = []
        try:
            with self.factory.begin() as db:
                db.info['runtime_events'] = pending
                yield db
        except BaseException:
            if self.runtime:
                self.runtime.finish(pending, False)
            raise
        else:
            if self.runtime:
                self.runtime.finish(pending, True)

    @staticmethod
    def list(db, kind, parent=None):
        # 先排 id 再取整行：避免 MySQL 对含大段 JSON 的整行做 filesort 时耗尽排序缓冲。
        stmt = select(Entity.id).where(Entity.kind == kind)
        if parent is not None:
            stmt = stmt.where(Entity.parent == parent)
        ids = list(db.scalars(stmt.order_by(Entity.created, Entity.id)))
        if not ids:
            return []
        rows = {row.id: row for row in db.scalars(select(Entity).where(Entity.id.in_(ids)))}
        return [rows[item] for item in ids if item in rows]

    @staticmethod
    def add(db, kind, data, status='new', parent=None, id=None):
        row = Entity(id=id or uid(), kind=kind, parent=parent, status=status, data=data)
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def change(row, data=None, status=None):
        if data is not None:
            row.data = data
        if status is not None:
            row.status = status
        row.version += 1
        row.updated = time.time()

    @staticmethod
    def delete(db, row):
        """物理删除实体；只用于明确要求硬删的需求记录和占位素材。"""
        db.delete(row)

    def event(self, db, kind, data=None, session_id=None, task_id=None):
        self.initialize_events()
        event_id = uid()
        seq = self.runtime.reserve(kind, data, session_id, task_id, event_id=event_id)
        db.info['runtime_events'].append(seq)
        return seq
