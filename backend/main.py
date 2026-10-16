"""本机控制API与管理页面；启动前必须执行迁移。"""
import asyncio
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, UploadFile, File, Header, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from .config import ROOT, load, project_path
from .database import Entity, Event, dump, uid
from .schemas import Avatar, Service as ServiceSchema, AssetEdit, Message, TestPlan, PlaybackAck, VoicePreview
from .service import Service
from .choreography import plan
from . import media
from .diagnostics import Diagnostics
from .maintenance import maintain


def create_app(config=None, background=True):
    config = config or load(os.environ.get('WOAI_CONFIG'), os.environ.get('WOAI_SIMULATION') == '1')
    service = Service(config)
    token = secrets.token_urlsafe(32)
    allowed_origin = f"http://127.0.0.1:{config['app']['port']}"

    @asynccontextmanager
    async def lifespan(app):
        service.initialize()
        diagnostics = Diagnostics(project_path(config['logging']['root']), config['logging'])
        app.state.diagnostics = diagnostics
        diagnostics.cleanup()
        diagnostics.emit('control.started', simulation=service.simulation)
        last_seq = 0
        recovery_needed=False
        recovery_session=None
        next_recovery=0
        next_maintenance=time.monotonic()+60
        def model_persistence_error(task_id):
            nonlocal recovery_needed
            app.state.runtime_error='模型结果持久化失败，输出已停止，请检查数据库'
            recovery_needed=True
            diagnostics.spool({'event_id':uid(),'event_type':'model.persistence_failed','time_utc':time.time(),
                               'task_id':task_id,'session_id':recovery_session,'error_code':'PERSISTENCE_UNAVAILABLE'})
        service.error_sink=model_persistence_error
        def replay_spool(value):
            with service.db.transaction() as db:
                if db.scalar(select(Event).where(Event.event_id==value['event_id'])):return
                db.add(Event(event_id=value['event_id'],kind=value['event_type'],time=value['time_utc'],
                             session_id=value.get('session_id'),task_id=value.get('task_id'),data={'error_code':value.get('error_code')}))
        async def loop():
            nonlocal last_seq,recovery_needed,recovery_session,next_recovery,next_maintenance
            while True:
                try:
                    if recovery_needed and time.monotonic()>=next_recovery:
                        next_recovery=time.monotonic()+5
                        with service.lock,service.db.transaction() as db:
                            active=service.active(db)
                            if active and (recovery_session is None or active.id==recovery_session):
                                service.fault(db,active,'持久化或日志中断，输出已停止，请检查后显式恢复')
                        if diagnostics.recover():
                            diagnostics.replay(replay_spool)
                            service.suspended=False
                            recovery_needed=False
                            app.state.runtime_error=None
                    if diagnostics.error:
                        app.state.runtime_error = diagnostics.error
                        recovery_needed=True
                        service.suspended=True
                        with service.lock,service.db.transaction() as db:
                            active=service.active(db)
                            if active and active.status!='faulted':service.fault(db,active,diagnostics.error)
                    if not app.state.runtime_error:
                        await asyncio.to_thread(service.tick)
                        if time.monotonic()>=next_maintenance:
                            next_maintenance=time.monotonic()+60
                            await asyncio.to_thread(maintain,service)
                            diagnostics.cleanup()
                        with service.db.transaction() as db:
                            active=service.active(db)
                            recovery_session=active.id if active else None
                    with service.db.transaction() as db:
                        rows = list(db.scalars(select(Event).where(Event.seq > last_seq).order_by(Event.seq).limit(100)))
                        for row in rows:
                            diagnostics.emit(row.kind, event_seq=row.seq, event_id=row.event_id,
                                             task_id=row.task_id, session_id=row.session_id)
                            last_seq = row.seq
                except Exception:
                    # 不输出连接串或完整第三方错误，向前端暴露记录故障。
                    app.state.runtime_error = '日志或数据库异常，停止接纳；请检查磁盘及数据库'
                    service.suspended=True
                    if not recovery_needed:
                        diagnostics.spool({'event_id':uid(),'event_type':'control.persistence_failed','time_utc':time.time(),
                                           'session_id':recovery_session,'error_code':'PERSISTENCE_UNAVAILABLE'})
                    recovery_needed=True
                await asyncio.sleep(0.1)
        task = asyncio.create_task(loop()) if background else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            service.closed = True
            diagnostics.emit('control.stopped')
            diagnostics.close()
            service.db.engine.dispose()

    app = FastAPI(title='Woai Live v0.5', lifespan=lifespan)
    app.state.service = service
    app.state.token = token
    app.state.runtime_error = None

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409)

    @app.middleware('http')
    async def security(request, call_next):
        if request.url.path.startswith('/api'):
            host = request.headers.get('host', '').split(':')[0]
            if host not in ('127.0.0.1', 'localhost', 'testserver'):
                return JSONResponse({'detail': '非法本机Host'}, status_code=403)
            origin = request.headers.get('origin')
            if origin and origin not in (allowed_origin, allowed_origin.replace('127.0.0.1', 'localhost')):
                return JSONResponse({'detail': '来源不允许'}, status_code=403)
            if request.method not in ('GET', 'HEAD'):
                if not secrets.compare_digest(request.headers.get('x-control-token', ''), token):
                    return JSONResponse({'detail': '缺少本地控制令牌'}, status_code=403)
                if app.state.runtime_error and request.url.path not in ('/api/sessions/end','/api/playback/ack'):
                    return JSONResponse({'detail': app.state.runtime_error}, status_code=503)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    def key(value):
        if not value or len(value) > 128:
            raise ValueError('请提供1～128字幂等键')
        return value

    def entity(db, id, kind):
        row = db.get(Entity, id)
        if row is None or row.kind != kind:
            raise ValueError('对象不存在')
        return row

    @app.get('/api/bootstrap')
    def bootstrap():
        return {'token': token, 'simulation': service.simulation, 'version': '0.5',
                'warning': '模拟后端：测试音与合成画面，不是真实TTS或口型' if service.simulation else '真实模式尚需模型准备',
                'runtime_error': app.state.runtime_error}

    @app.get('/api/avatar')
    def get_avatar():
        with service.db.transaction() as db:
            return dump(service.avatar(db))

    @app.put('/api/avatar')
    def save_avatar(values: Avatar):
        return service.save_avatar(values.model_dump())

    @app.get('/api/model-services')
    def services():
        with service.db.transaction() as db:
            return [service.public_service(r) for r in service.db.list(db, 'service')]

    @app.put('/api/model-services/{id}')
    def save_model(id: str, values: ServiceSchema):
        return service.save_service(id, values)

    @app.post('/api/model-services/{id}/check')
    def check_model(id: str):
        row = service.check_service(id)
        row.pop('key_ref', None)
        return row

    @app.get('/api/model-services/{id}/capabilities')
    def capabilities(id: str):
        with service.db.transaction() as db:
            row = entity(db, id, 'service')
            return service.mock.capabilities if row.data['provider'] == 'mock' else {'provider': row.data['provider'], 'interface_version': '1.0'}

    @app.post('/api/voice-preview')
    def preview(values: VoicePreview):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            if service.preview_active:raise ValueError('已有试听生成中')
            if not service.simulation:
                raise ValueError('真实TTS尚未部署')
            if values.voice not in service.mock.capabilities['voices']:raise ValueError('此服务不支持所选音色')
            service.preview_active=True
        try:
            wav, samples = service.mock.speech(values.text, values.voice, values.emotion)
        finally:
            service.preview_active=False
        return Response(wav, media_type='audio/wav', headers={'X-Simulation': 'true'})

    @app.get('/api/pose-states')
    def poses():
        with service.db.transaction() as db:
            return [dump(r) for r in service.db.list(db, 'pose')]

    @app.post('/api/pose-states')
    def create_pose(values: dict):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            name = str(values.get('name', '')).strip()
            if not 1 <= len(name) <= 30 or any(p.data['name'] == name for p in service.db.list(db, 'pose')):
                raise ValueError('姿态名必填、≤30字且不能重名')
            reference = None
            if values.get('asset_id'):
                asset = entity(db, values['asset_id'], 'asset')
                reference = asset.data['head' if values.get('side') == 'start' else 'tail']
            row = service.db.add(db, 'pose', {'name': name, 'description': str(values.get('description', ''))[:500],
                                            'reference': reference}, id='P' + uid()[:12])
            service.db.event(db, 'pose.created', {'pose_id': row.id})
            return dump(row)

    @app.post('/api/pose-states/{id}/reference')
    def reference(id: str, file: UploadFile = File(...)):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'pose')
            obj = media.image(file.file, service.store)
            service.db.change(row, {**row.data, 'reference': obj})
            affected = []
            for a in service.db.list(db, 'asset'):
                if a.data.get('start') == id or a.data.get('end') == id:
                    service.db.change(a, {**a.data, 'confirmed': False, 'enabled': False, 'lip_ready': False}, 'incomplete')
                    affected.append(a.id)
            service.db.event(db, 'asset.reference_changed', {'pose_id': id, 'assets': affected})
            return dump(row)

    @app.delete('/api/pose-states/{id}')
    def delete_pose(id: str):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'pose')
            refs = [a.id for a in service.db.list(db, 'asset') if a.status != 'removed' and id in (a.data.get('start'), a.data.get('end'))]
            if refs:
                raise ValueError('姿态被素材引用：' + ','.join(refs))
            db.delete(row)
            return {'ok': True}

    @app.post('/api/import-batches')
    def batch(values: dict):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            purpose = values.get('purpose', 'interaction')
            if purpose not in ('idle', 'interaction', 'transition'):
                raise ValueError('用途非法')
            return dump(service.db.add(db, 'batch', {'defaults': {'purpose': purpose},'auto_enable':False}, 'open'))

    @app.put('/api/import-batches/{id}')
    def update_batch(id:str,values:dict):
        with service.lock,service.db.transaction() as db:
            service.unlocked(db)
            batch=entity(db,id,'batch')
            defaults=values.get('defaults',{})
            allowed={'purpose','category','emotions','start','end'}
            if not isinstance(defaults,dict) or set(defaults)-allowed:raise ValueError('批次默认字段非法')
            valid=AssetEdit.model_validate({'name':'批次默认',**defaults}).model_dump()
            defaults={k:valid[k] for k in defaults}
            overwrite=values.get('overwrite',False)
            if not isinstance(overwrite,bool):raise ValueError('覆盖标记须为布尔值')
            for row in service.db.list(db,'asset',id):
                if row.status in ('removed','failed'):continue
                data=row.data.copy();overrides=set(data.get('overrides',[]))
                for field,value in defaults.items():
                    if overwrite or field not in overrides:
                        data[field]=value
                        if overwrite:overrides.discard(field)
                if 'purpose' in defaults and 'allow_speech' not in overrides:data['allow_speech']=data['purpose']!='transition'
                data['overrides']=sorted(overrides)
                if data!=row.data:
                    data.update(confirmed=False,enabled=False,lip_ready=False)
                    service.db.change(row,data,'incomplete')
            auto=values.get('auto_enable',batch.data.get('auto_enable',False))
            if not isinstance(auto,bool):raise ValueError('自动启用须为布尔值')
            service.db.change(batch,{'defaults':{**batch.data['defaults'],**defaults},'auto_enable':auto})
            service.db.event(db,'import.defaults_changed',{'batch_id':id,'fields':list(defaults),'overwrite':overwrite,'auto_enable':auto})
            return dump(batch)

    @app.post('/api/import-batches/{batch_id}/items/{item_id}')
    def upload(batch_id: str, item_id: str, file: UploadFile = File(...)):
        if not item_id.isalnum() or len(item_id) > 64:
            raise ValueError('上传编号非法')
        return service.import_item(batch_id, item_id, file.file, Path(file.filename or 'video.mp4').name)

    @app.get('/api/assets')
    def assets(q: str = '', purpose: str = '', status: str = '', page: int = 1,emotion:str='',enabled:bool|None=None):
        with service.db.transaction() as db:
            rows = [r for r in service.assets(db) if (q.lower() in (r.get('name', '') + r['id']).lower())
                    and (not purpose or r.get('purpose') == purpose) and (not status or r['status'] == status)
                    and (not emotion or emotion in r.get('emotions',[])) and (enabled is None or r.get('enabled')==enabled)]
            rows.sort(key=lambda r: r['updated'], reverse=True)
            offset = max(0, page - 1) * 20
            return {'total': len(rows), 'items': rows[offset:offset + 20]}

    @app.get('/api/pool-options')
    def pool_options():
        with service.db.transaction() as db:
            return [{k:a.get(k) for k in ('id','name','start','end','duration','enabled','status','lip_ready')}
                    for a in service.assets(db) if a.get('enabled') and a['status']=='available']

    @app.put('/api/assets/{id}')
    def edit_asset(id: str, values: AssetEdit):
        return service.edit_asset(id, values)

    @app.post('/api/assets/{id}/check')
    def check_asset(id: str):
        return service.check_asset(id)

    @app.post('/api/assets/{id}/enabled')
    def enabled(id: str, values: dict):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'asset')
            flag = values.get('enabled')
            if not isinstance(flag, bool):
                raise ValueError('enabled必须为布尔值')
            if flag and row.status != 'available':
                raise ValueError('检查通过后才可启用')
            service.db.change(row, {**row.data, 'enabled': flag})
            service.db.event(db, 'asset.enabled', {'asset_id': id, 'enabled': flag})
            return dump(row)

    @app.delete('/api/assets/{id}')
    def remove_asset(id: str):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'asset')
            avatar = service.avatar(db)
            data = avatar.data.copy()
            used = id in data['idle_pool'] + data['speaking_pool']
            data['idle_pool'] = [a for a in data['idle_pool'] if a != id]
            data['speaking_pool'] = [a for a in data['speaking_pool'] if a != id]
            if used:
                from .choreography import inspect_pools
                result = inspect_pools([a for a in service.assets(db) if a['id'] != id], data['idle_pool'], data['speaking_pool'])
                if not result['ok']:
                    raise ValueError('移除破坏兜底回路，请先补充或调整池')
                service.db.change(avatar, data)
            service.db.change(row, {**row.data, 'enabled': False}, 'removed')
            service.db.event(db, 'asset.removed', {'asset_id': id})
            return {'ok': True}

    @app.get('/api/objects/{checksum}')
    def get_object(checksum: str):
        if len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum):
            raise ValueError('对象编号非法')
        key = 'sha256/' + checksum
        # 不暴露任意磁盘文件，只提供数据库实际引用对象。
        with service.db.transaction() as db:
            rows = [row for row in db.scalars(select(Entity)) if (row.kind=='asset' and row.status!='removed') or row.kind=='pose'
                    or (row.kind=='task' and row.status in ('preparing','ready','playing'))]
            if not any(checksum in json.dumps(r.data) for r in rows):
                raise ValueError('对象未被当前记录引用')
            types = {'reference': 'image/png', 'head': 'image/png', 'tail': 'image/png', 'object': 'video/mp4'}
            mime = 'audio/wav'
            for r in rows:
                for field, kind in types.items():
                    if isinstance(r.data.get(field), dict) and r.data[field].get('key') == key:
                        mime = kind
        return FileResponse(service.store.path(key), media_type=mime)

    @app.get('/api/sessions/check')
    def check():
        with service.lock, service.db.transaction() as db:
            return service.readiness(db)

    @app.get('/api/sessions/current')
    def current():
        return {**service.status(), 'runtime_error': app.state.runtime_error}

    @app.post('/api/sessions/start')
    def start(idempotency_key: str | None = Header(None)):
        return service.start(key(idempotency_key))

    @app.post('/api/sessions/{action}')
    def command(action: str):
        return service.command(action)

    @app.post('/api/messages')
    def message(values: Message, idempotency_key: str | None = Header(None)):
        return service.message(values.text, key(idempotency_key))

    @app.get('/api/messages/{id}')
    def message_detail(id:str):
        with service.db.transaction() as db:
            row=entity(db,id,'message')
            task=next((t for t in service.db.list(db,'task',row.parent) if t.data['message_id']==id),None)
            result={'message':dump(row),'task':dump(task) if task else None}
            if task:
                result['events']=[{'seq':e.seq,'time':e.time,'kind':e.kind,'data':e.data} for e in db.scalars(
                    select(Event).where(Event.task_id==task.id).order_by(Event.seq).limit(500))]
            return result

    @app.post('/api/playback/ack')
    def ack(values: PlaybackAck):
        return service.acknowledge(values)

    @app.post('/api/choreography-tests/enter')
    def enter_test():
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            service.test_active = True
            return {'ok':True}

    @app.post('/api/choreography-tests')
    def test(values: TestPlan):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            pools = service.check_library(db)
            pose = db.get(Entity, values.start)
            if not pose or not pose.data.get('reference'):
                raise ValueError('请选择已绑定参考图的起始姿态')
            result = plan(service.assets(db), pools, **values.model_dump())
            result['sources'] = {a['id']: {'url': 'http://127.0.0.1:8765/api/objects/' + a['object']['checksum'],
                                         'trim_start': a.get('trim_start', 0), 'trim_end': a.get('trim_end', a['duration'])}
                                 for a in service.assets(db) if a.get('object')}
            service.test_active = True
            return result

    @app.delete('/api/choreography-tests')
    def leave_test():
        service.test_active = False
        return {'ok': True}

    @app.get('/api/records')
    def records(kind: str = 'session', parent: str | None = None, q: str = '', status: str = '', page: int = 1):
        if kind not in ('session', 'message', 'task','model_call'):
            raise ValueError('记录类型非法')
        with service.db.transaction() as db:
            rows = [dump(r) for r in service.db.list(db, kind, parent) if (not status or r.status == status)
                    and (not q or q.lower() in r.data.get('text','').lower()
                         or (kind=='session' and any(q.lower() in m.data.get('text','').lower() for m in service.db.list(db,'message',r.id))))]
            if kind=='session':
                for row in rows:
                    tasks=service.db.list(db,'task',row['id'])
                    row['counts']={s:sum(t.status==s for t in tasks) for s in ('completed','skipped','failed')}
            rows.reverse()
            offset = max(0, page - 1) * 20
            return {'total': len(rows), 'items': rows[offset:offset + 20]}

    @app.get('/api/events')
    def events(after: int = 0, task_id: str | None = None,session_id:str|None=None,kind:str='',
               since:float=0,until:float=1e20):
        with service.db.transaction() as db:
            query = select(Event).where(Event.seq > after,Event.time>=since,Event.time<=until).order_by(Event.seq).limit(500)
            if task_id:
                query = query.where(Event.task_id == task_id)
            if session_id:query=query.where(Event.session_id==session_id)
            if kind:query=query.where(Event.kind.startswith(kind))
            return [{'seq': e.seq, 'event_id': e.event_id, 'time': e.time, 'kind': e.kind,
                     'session_id': e.session_id, 'task_id': e.task_id, 'data': e.data} for e in db.scalars(query)]

    @app.get('/api/diagnostics')
    def diagnostics(task_id: str | None = None,since:float=0,until:float=1e20,full_content:bool=False):
        # 白名单字段，原文和凭据从不默认进入导出。
        rows = events(task_id=task_id,since=since,until=until)
        safe = [{k: e[k] for k in ('seq', 'event_id', 'time', 'kind', 'session_id', 'task_id')} for e in rows]
        fields={'seed','graph_version','choices','excluded','degraded','asset_id','asset_version','config_version',
                'attempt','error_code','samples','simulation','speech_start','speech_end','end_pts'}
        for e,source in zip(safe,rows):e['data']={k:v for k,v in source['data'].items() if k in fields}
        result={'version': '0.5', 'simulation': service.simulation, 'events': safe,'truncated':len(rows)==500}
        if full_content:
            if not task_id:raise ValueError('完整原文导出必须明确选择单个任务')
            with service.db.transaction() as db:
                task=entity(db,task_id,'task')
                result['content']={'text':task.data['text'],'reply':[s['text'] for s in task.data.get('segments',[])]}
        return Response(json.dumps(result, ensure_ascii=False),
                        media_type='application/json', headers={'Content-Disposition': 'attachment; filename="diagnostics.json"'})

    @app.websocket('/api/events/ws')
    async def websocket(ws: WebSocket):
        origin = ws.headers.get('origin')
        if origin and origin not in (allowed_origin,allowed_origin.replace('127.0.0.1','localhost')):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            hello = await asyncio.wait_for(ws.receive_json(), 5)
            if (not isinstance(hello,dict) or not isinstance(hello.get('token'),str)
                    or not secrets.compare_digest(hello['token'], token)):
                await ws.close(code=1008)
                return
            seq=hello.get('after',0)
            if type(seq) is not int or seq<0:
                await ws.close(code=1008)
                return
            while True:
                rows = events(after=seq)
                if rows:
                    seq = rows[-1]['seq']
                    await ws.send_json(rows)
                await asyncio.sleep(0.25)
        except (WebSocketDisconnect, asyncio.TimeoutError):
            return
        except (ValueError,TypeError):
            await ws.close(code=1008)

    static = ROOT / 'frontend-admin' / 'dist'
    if static.exists():
        app.mount('/', StaticFiles(directory=static, html=True), name='admin')
    return app
