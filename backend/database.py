"""事务记录和不可变版本；不在启动时建库/建表。"""
import time
import uuid
from contextlib import contextmanager
from sqlalchemy import JSON, Float, ForeignKey, Integer, String, UniqueConstraint, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool
from .config import database_url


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


def dump(row):
    return {'id': row.id, 'kind': row.kind, 'parent': row.parent, 'status': row.status,
            'version': row.version, 'created': row.created, 'updated': row.updated, **row.data,
            **({'group_id': row.group_id} if row.kind == 'asset' else {})}


class Database:
    def __init__(self, config):
        options = {'poolclass': NullPool} if config['database']['driver'] == 'sqlite' else {}
        self.engine = create_engine(database_url(config), pool_pre_ping=True, **options)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def transaction(self):
        with self.factory.begin() as db:
            yield db

    @staticmethod
    def list(db, kind, parent=None):
        stmt = select(Entity).where(Entity.kind == kind).order_by(Entity.created, Entity.id)
        if parent is not None:
            stmt = stmt.where(Entity.parent == parent)
        return list(db.scalars(stmt))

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
    def event(db, kind, data=None, session_id=None, task_id=None):
        now = time.time()
        row = Event(kind=kind, time=now, data={**(data or {}), 'recorded_at': now},
                    session_id=session_id, task_id=task_id)
        db.add(row)
        db.flush()
        return row.seq
