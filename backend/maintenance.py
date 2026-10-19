"""按保留期限清理终态记录；素材、配置与活动数据不删除。"""
import time
from pathlib import Path
from sqlalchemy import select
from .database import Entity,Event,Receipt
from .config import project_path,ROOT
from .storage import LocalStore


def maintain(service,now=None):
    now=time.time() if now is None else now
    cutoff=now-service.config['logging']['business_retention_days']*86400
    removed=0
    with service.lock,service.db.transaction() as db:
        ended=[s for s in service.db.list(db,'session') if s.status=='ended' and s.data.get('ended_at',s.updated)<cutoff]
        for session in ended:
            tasks=service.db.list(db,'task',session.id)
            if any(t.status not in ('completed','failed','cancelled','skipped') for t in tasks):continue
            task_ids={t.id for t in tasks}
            for t in tasks:
                for call in service.db.list(db,'model_call',t.id):db.delete(call)
            for e in db.scalars(select(Event).where((Event.session_id==session.id)|(Event.task_id.in_(task_ids)))):db.delete(e)
            for m in service.db.list(db,'message',session.id):db.delete(m)
            for t in tasks:db.delete(t)
            for receipt in db.scalars(select(Receipt)):
                if receipt.scope=='message:'+session.id or (receipt.scope=='start' and receipt.result.get('id')==session.id):db.delete(receipt)
            db.delete(session);removed+=1
        for e in db.scalars(select(Event).where(Event.time<cutoff,Event.session_id.is_(None),Event.task_id.is_(None))):db.delete(e)
        # 来源记录独立于候选TTL，按业务记录保留期清理；去重证据一并保留到此期限。
        for row in db.scalars(select(Entity).where(Entity.kind.in_(['live_event', 'live_gift']), Entity.updated < cutoff)):
            db.delete(row)
        active=service.active(db)
        references=set()
        def scan(value):
            if isinstance(value,dict):
                if isinstance(value.get('key'),str) and value['key'].startswith('sha256/'):references.add(value['key'])
                for child in value.values():scan(child)
            elif isinstance(value,list):
                for child in value:scan(child)
        for row in db.scalars(select(Entity)):scan(row.data)
    # 直播/试听/测试中不清缓存和对象；状态检查与删除沿用同一业务锁。
    with service.lock,service.db.transaction() as db:
        if service.active(db) or service.test_active or service.preview_active:return {'sessions_removed':removed}
        references.clear()
        for row in db.scalars(select(Entity)):scan(row.data)
        if isinstance(service.store,LocalStore) and service.store.root.is_relative_to(ROOT/'data'):
            root=service.store.root/'sha256'
            if root.is_dir():
                for file in root.iterdir():
                    if file.is_symlink() or not file.is_file():continue
                    key='sha256/'+file.name
                    if key not in references and file.stat().st_mtime<now-86400:
                        service.store.delete(key)
        cache=project_path(service.config['cache']['root'])
        if cache.is_relative_to(ROOT/'data') and cache.is_dir():
            files=[p for p in cache.rglob('*') if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(cache)]
            total=sum(p.stat().st_size for p in files)
            limit=service.config['cache']['disk_limit_gb']*1024**3
            for file in sorted(files,key=lambda p:p.stat().st_mtime):
                if total<=limit:break
                size=file.stat().st_size;file.unlink();total-=size
    return {'sessions_removed':removed}
