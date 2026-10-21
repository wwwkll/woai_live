"""本机控制API与管理页面；启动前必须执行迁移。"""
import asyncio
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, UploadFile, File, Header, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from sqlalchemy import select
from .config import ROOT, load, project_path
from .database import Entity, Event, VideoGroup, dump, uid
from .video_groups import sync_singleton
from .schemas import Avatar, AvatarCreate, StartSession, ResolutionSetting, Service as ServiceSchema, AssetEdit, Message, TestPlan, PlaybackAck, PlaybackMetric, IdleSelection, VoicePreview, VoiceRoll, VoiceDesignPreview, PlaybackSettings
from .service import Service
from .schemas import WhiteBalanceSettings
from .choreography import plan, media_ready
from . import media
from .diagnostics import Diagnostics
from .maintenance import maintain
from .live_platforms import LiveInputs, LiveConnection
from .live_output import StreamSettings, settings as stream_settings
from .planning import Planning, Brief as PlanningBrief, Turn as PlanningTurn, CardEdit, CardAction, AssetReview


def create_app(config=None, background=True):
    config = config or load(os.environ.get('WOAI_CONFIG'), os.environ.get('WOAI_SIMULATION') == '1')
    service = Service(config)
    live_inputs = LiveInputs(service)
    planning = Planning(service)
    token = secrets.token_urlsafe(32)
    allowed_origin = f"http://127.0.0.1:{config['app']['port']}"

    @asynccontextmanager
    async def lifespan(app):
        service.initialize()
        planning.initialize()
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
                                             task_id=row.task_id, session_id=row.session_id,
                                             **{k:v for k,v in row.data.items() if k in ('stage','duration_ms','segment_id','chunk_index','status','player_state','played_pts','end_pts','ack_age_ms')})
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
            await asyncio.to_thread(planning.shutdown)
            await asyncio.to_thread(live_inputs.shutdown)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await asyncio.to_thread(service.shutdown)
            diagnostics.emit('control.stopped')
            diagnostics.close()
            service.db.engine.dispose()

    app = FastAPI(title='Woai Live v0.5', lifespan=lifespan)
    app.state.service = service
    app.state.live_inputs = live_inputs
    app.state.planning = planning
    app.state.token = token
    app.state.runtime_error = None

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid_fields(request, exc):
        if request.url.path.startswith(('/api/live-inputs', '/api/streaming')):
            # Pydantic默认422包含原始input；新凭据入口不能把密钥回显进错误面板。
            return JSONResponse({'detail': [{'loc': e['loc'], 'type': e['type'], 'msg': e['msg']}
                                            for e in exc.errors()]}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.middleware('http')
    async def security(request, call_next):
        if request.url.path.startswith('/api'):
            host = request.headers.get('host', '').split(':')[0]
            if host not in ('127.0.0.1', 'localhost', 'testserver'):
                return JSONResponse({'detail': '非法本机Host'}, status_code=403)
            origin = request.headers.get('origin')
            if origin and origin not in (allowed_origin, allowed_origin.replace('127.0.0.1', 'localhost')):
                return JSONResponse({'detail': '来源不允许'}, status_code=403)
            if request.method not in ('GET', 'HEAD') or request.url.path.startswith('/api/live-media/'):
                if not secrets.compare_digest(request.headers.get('x-control-token', ''), token):
                    return JSONResponse({'detail': '缺少本地控制令牌'}, status_code=403)
                if app.state.runtime_error and request.url.path not in ('/api/sessions/end','/api/playback/ack'):
                    return JSONResponse({'detail': app.state.runtime_error}, status_code=503)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        if (request.url.path.startswith('/api')
                and not request.url.path.startswith(('/api/objects/', '/api/live-media/'))):
            # 元数据禁止浏览器缓存，避免新建/切换数字人后仍读到旧列表。
            response.headers['Cache-Control'] = 'no-store'
        elif request.url.path == '/' or request.url.path.endswith('.html'):
            # 管理页面每次重新验证，确保重建后能加载新的哈希脚本。
            response.headers['Cache-Control'] = 'no-cache'
        return response

    def key(value):
        if not value or len(value) > 128:
            raise ValueError('请提供1～128字幂等键')
        return value

    @app.get('/api/planning/batches')
    def planning_batches(avatar_id: str, page: int = 1):
        with service.db.transaction() as db:
            service.avatar(db, avatar_id)
            rows = list(db.scalars(select(Entity).where(Entity.kind == 'planning_batch', Entity.parent == avatar_id)
                .order_by(Entity.created.desc(), Entity.id.desc()).offset((max(1, page) - 1) * 20).limit(21)))
            return {'items': [dump(r) for r in rows[:20]], 'has_more': len(rows) > 20}

    @app.get('/api/planning/cards')
    def planning_cards(avatar_id: str, page: int = 1, q: str = '', status: str = '',
                       purpose: str = '', category: str = '', emotion: str = '',
                       batch_id: str = '', has_asset: bool | None = None):
        return planning.cards(avatar_id, page, q, status, purpose, category, emotion, batch_id, has_asset)

    @app.post('/api/planning/batches')
    def planning_create(values: PlanningBrief):
        return planning.create(values)

    @app.get('/api/planning/batches/{id}')
    def planning_detail(id: str):
        return planning.detail(id)

    @app.put('/api/planning/batches/{id}')
    def planning_update(id: str, values: PlanningBrief, version: int):
        return planning.update(id, values, version)

    @app.post('/api/planning/batches/{id}/messages')
    def planning_message(id: str, values: PlanningTurn, idempotency_key: str | None = Header(None)):
        return planning.launch(id, values, key(idempotency_key))

    @app.put('/api/planning/cards/{id}')
    def planning_card_edit(id: str, values: CardEdit):
        return planning.edit_card(id, values)

    @app.post('/api/planning/cards/{id}/state')
    def planning_card_action(id: str, values: CardAction):
        return planning.action(id, values)

    @app.get('/api/planning/cards/{id}/revisions')
    def planning_revisions(id: str):
        with service.db.transaction() as db:
            card = planning.entity(db, id, 'planning_card')
            planning.batch(db, card.parent)
            return [dump(r) for r in service.db.list(db, 'planning_revision', id)]

    @app.get('/api/planning/cards/{id}/export')
    def planning_export(id: str):
        return planning.export(id)

    @app.post('/api/planning/cards/{id}/import-batch')
    def planning_import(id: str, idempotency_key: str | None = Header(None)):
        return planning.import_batch(id, key(idempotency_key))

    @app.post('/api/planning/cards/{id}/assets')
    def planning_review(id: str, values: AssetReview):
        return planning.review(id, values)

    @app.get('/api/live-inputs')
    def live_status():
        return {'states': live_inputs.status(),
                'settings': {p: live_inputs.settings(p) for p in ('bilibili', 'douyin')}}

    @app.put('/api/live-inputs/{platform}')
    def live_save(platform: str, values: LiveConnection):
        return live_inputs.save(platform, values)

    @app.post('/api/live-inputs/{platform}/{action}')
    def live_command(platform: str, action: str):
        if action == 'connect':
            return live_inputs.start(platform)
        if action == 'disconnect':
            return live_inputs.stop(platform)
        raise ValueError('不支持的接收操作')

    @app.get('/api/live-records')
    def live_records(kind: str = 'gift', platform: str = '', page: int = 1):
        if kind not in ('gift', 'event') or platform not in ('', 'bilibili', 'douyin'):
            raise ValueError('直播记录筛选非法')
        with service.db.transaction() as db:
            query = select(Entity).where(Entity.kind == 'live_' + kind)
            if platform:
                query = query.where(Entity.data['platform'].as_string() == platform)
            rows = list(db.scalars(query.order_by(Entity.created.desc(), Entity.id.desc())
                                  .offset((max(1, page) - 1) * 20).limit(21)))
            return {'items': [dump(r) for r in rows[:20]], 'has_more': len(rows) > 20}

    @app.get('/api/streaming/settings')
    def stream_config():
        return {p: stream_settings(service, p) for p in ('bilibili', 'douyin')}

    @app.put('/api/streaming/settings/{platform}')
    def stream_save(platform: str, values: StreamSettings):
        return stream_settings(service, platform, values)

    @app.post('/api/streaming/resolve/{platform}')
    def stream_resolve(platform: str):
        with service.lock, service.db.transaction() as db:
            session = service.active(db)
            if not session or session.status not in ('running', 'paused'):
                raise ValueError('请先开始正常会话再启动推流')
        return stream_settings(service, platform, private=True)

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

    @app.get('/api/avatars')
    def avatars():
        with service.db.transaction() as db:
            return [{'id': row.id, 'name': row.data.get('name') or '未命名数字人', 'created': row.created,
                     'scene_id': row.data.get('scene_id', ''),
                     'scene_name': (db.get(Entity, row.data['scene_id']).data.get('name', '场景不存在')
                                    if row.data.get('scene_id') and db.get(Entity, row.data['scene_id']) else '历史待整理')}
                    for row in service.avatars(db)]

    @app.post('/api/avatars')
    def create_avatar(values: AvatarCreate):
        return service.create_avatar(values.model_dump())

    @app.delete('/api/avatars/{id}')
    def delete_avatar(id: str):
        return service.delete_avatar(id)

    @app.get('/api/avatars/{id}/resolutions')
    def available_resolutions(id: str):
        with service.db.transaction() as db:
            return service.available_resolutions(db, id)

    @app.post('/api/avatars/{id}/resolution')
    def set_resolution(id: str, values: ResolutionSetting):
        return service.set_resolution(id, values.resolution)

    @app.get('/api/avatar')
    def get_avatar(avatar_id: str | None = None):
        with service.db.transaction() as db:
            return dump(service.avatar(db, avatar_id))

    @app.put('/api/avatar')
    def save_avatar(values: Avatar, avatar_id: str | None = None):
        return service.save_avatar(values.model_dump(exclude_unset=True), avatar_id)

    @app.get('/api/playback-settings')
    def playback_settings():
        with service.db.transaction() as db:
            return service.playback_settings(db)

    @app.put('/api/playback-settings')
    def save_playback_settings(values: PlaybackSettings):
        return service.save_playback_settings(values.model_dump())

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

    @app.get('/api/voices')
    def voices():
        with service.db.transaction() as db:
            return service.voice_catalog(db)

    @app.post('/api/voices/roll')
    def roll_voice(values: VoiceRoll | None = None):
        return service.roll_voice(values)

    @app.post('/api/voices/preview')
    def preview_design(values: VoiceDesignPreview):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            if service.preview_active:
                raise ValueError('已有试听生成中')
            client = service.design_client(db)
            service.preview_active = True
        try:
            wav, meta = service.preview_design(client, values.text, values.params)
        finally:
            service.preview_active = False
        response = Response(wav, media_type='audio/wav')
        response.headers['X-Simulation'] = str(service.simulation).lower()
        for key, header in {'voice': 'X-Voice', 'voice_gender': 'X-Voice-Gender', 'voice_age': 'X-Voice-Age',
                            'voice_accent': 'X-Voice-Accent', 'seed': 'X-Seed',
                            'audio_seconds': 'X-Audio-Seconds', 'rtf': 'X-RTF'}.items():
            if meta.get(key):
                from urllib.parse import quote
                value = str(meta[key])
                response.headers[header] = value if value.isascii() else quote(value, safe='')
        return response

    @app.post('/api/voice-preview')
    def preview(values: VoicePreview):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            if service.preview_active:raise ValueError('已有试听生成中')
            if service.simulation and values.voice not in service.mock.capabilities['voices']:
                raise ValueError('此服务不支持所选音色')
            client = service.design_client(db) if not service.simulation else None
            snapshot = {**service.avatar(db).data, 'voice_mode': 'preset', 'voice': values.voice}
            if values.voice_params is not None:
                snapshot['voice_params'] = values.voice_params
            service.preview_active=True
        try:
            if service.simulation:
                wav, samples = service.mock.speech(values.text, values.voice, values.emotion)
            else:
                if client is None:raise ValueError('真实TTS服务未配置，无法试听')
                from .runtime_media import SpeechModels
                wav, samples = SpeechModels(client, snapshot).speech(values.text, values.voice, values.emotion)
        finally:
            service.preview_active=False
        return Response(wav, media_type='audio/wav', headers={'X-Simulation': str(service.simulation).lower()})

    @app.get('/api/pose-states')
    def poses(avatar_id: str | None = None):
        with service.db.transaction() as db:
            avatar = service.avatar(db, avatar_id)
            return [dump(r) for r in service.db.list(db, 'pose')
                    if service.owner_id(db, r.data) == avatar.id
                    and r.data.get('scene_id', '') == service.scene_id(db, avatar.id)]

    @app.get('/api/scenes')
    def scenes(avatar_id: str):
        with service.db.transaction() as db:
            return {'items': service.scenes(db, avatar_id), 'selected': service.scene_id(db, avatar_id)}

    @app.post('/api/scenes')
    def create_scene(values: dict):
        return service.save_scene(values.get('avatar_id'), values.get('name', ''))

    @app.put('/api/scenes/{id}')
    def edit_scene(id: str, values: dict):
        return service.save_scene(values.get('avatar_id'), values.get('name', ''), id)

    @app.post('/api/avatars/{id}/scene')
    def select_scene(id: str, values: dict):
        return service.select_scene(id, str(values.get('scene_id') or ''))

    @app.post('/api/assets/{id}/scene')
    def move_scene(id: str, values: dict):
        return service.move_scene(id, str(values.get('scene_id') or ''))

    @app.post('/api/assets/{id}/white-balance')
    def white_balance(id: str, values: WhiteBalanceSettings | None = None):
        return service.request_color(id, force=True, **(values.model_dump() if values else {}))

    @app.post('/api/pose-states')
    def create_pose(values: dict):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            avatar = service.avatar(db, values.get('avatar_id'))
            name = str(values.get('name', '')).strip()
            if not 1 <= len(name) <= 30 or any(
                    service.owner_id(db, p.data) == avatar.id and p.data['name'] == name
                    and p.data.get('scene_id', '') == service.scene_id(db, avatar.id)
                    for p in service.db.list(db, 'pose')):
                raise ValueError('姿态名必填、≤30字且不能重名')
            reference = None
            if values.get('asset_id'):
                asset = entity(db, values['asset_id'], 'asset')
                if service.owner_id(db, asset.data) != avatar.id:
                    raise ValueError('素材不属于当前数字人')
                if asset.data.get('scene_id', '') != service.scene_id(db, avatar.id):
                    raise ValueError('素材不属于当前场景')
                reference = asset.data['head' if values.get('side') == 'start' else 'tail']
            row = service.db.add(db, 'pose', {'name': name, 'description': str(values.get('description', ''))[:500],
                                            'reference': reference, 'avatar_id': avatar.id,
                                            'scene_id': service.scene_id(db, avatar.id)}, id='P' + uid()[:12])
            service.db.event(db, 'pose.created', {'pose_id': row.id, 'avatar_id': avatar.id})
            return dump(row)

    @app.put('/api/pose-states/{id}')
    def update_pose(id: str, values: dict):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'pose')
            owner = service.owner_id(db, row.data)
            name = str(values.get('name', row.data.get('name', ''))).strip()
            description = str(values.get('description', row.data.get('description', '')))[:500]
            if not 1 <= len(name) <= 30:
                raise ValueError('姿态名必填且≤30字')
            if any(p.id != id and service.owner_id(db, p.data) == owner
                   and p.data.get('scene_id', '') == row.data.get('scene_id', '') and p.data['name'] == name
                   for p in service.db.list(db, 'pose')):
                raise ValueError('姿态名不能重名')
            service.db.change(row, {**row.data, 'name': name, 'description': description})
            service.db.event(db, 'pose.updated', {'pose_id': id, 'avatar_id': owner})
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
                    if service.color_request(db, a):
                        service.pipeline.put((a.id, a.data.get('resolution')))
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
            avatar = service.avatar(db, values.get('avatar_id'))
            group_id = values.get('group_id')
            if group_id:
                group = db.get(VideoGroup, group_id)
                if group is None or group.avatar_id != avatar.id:
                    raise ValueError('上传视频组不存在或不属于当前数字人')
                if group.data.get('scene_id', '') != service.scene_id(db, avatar.id):
                    raise ValueError('上传视频组不属于当前场景')
            row = service.db.add(db, 'batch', {'defaults': {'purpose': purpose}, 'auto_enable': False,
                                               'avatar_id': avatar.id, 'group_id': group_id,
                                               'scene_id': service.scene_id(db, avatar.id)}, 'open')
            service.db.event(db, 'import.batch_created', {'batch_id': row.id, 'avatar_id': avatar.id,
                                                          'purpose': purpose})
            return dump(row)

    @app.put('/api/import-batches/{id}')
    def update_batch(id:str,values:dict):
        with service.lock,service.db.transaction() as db:
            service.unlocked(db)
            batch=entity(db,id,'batch')
            defaults=values.get('defaults',{})
            allowed={'purpose','category','emotions','description','start','end','allow_speech'}
            if not isinstance(defaults,dict) or set(defaults)-allowed:raise ValueError('批次默认字段非法')
            valid=AssetEdit.model_validate({'name':'批次默认',**defaults}).model_dump()
            defaults={k:valid[k] for k in defaults}
            overwrite=values.get('overwrite',False)
            if not isinstance(overwrite,bool):raise ValueError('覆盖标记须为布尔值')
            refs={}
            for side in ('start','end'):
                pose=db.get(Entity,defaults.get(side)) if defaults.get(side) else None
                if pose and (pose.kind != 'pose' or service.owner_id(db, pose.data) != service.owner_id(db, batch.data)):
                    raise ValueError('批量姿态必须属于当前数字人')
                if defaults.get(side) and (pose is None or pose.data.get('scene_id', '') != batch.data.get('scene_id', '')):
                    raise ValueError('批量姿态必须属于批次场景')
                refs[side]=pose.data.get('reference') if pose and pose.kind=='pose' else None
            for row in service.db.list(db,'asset',id):
                if row.status in ('removed','failed'):continue
                data=row.data.copy();overrides=set(data.get('overrides',[]))
                for field,value in defaults.items():
                    if overwrite or field not in overrides:
                        data[field]=value
                        if overwrite:overrides.discard(field)
                if ('start' in defaults or 'end' in defaults) and data.get('endpoint_source')!='manual':
                    if 'start' in defaults:data['head']=refs['start']
                    if 'end' in defaults:data['tail']=refs['end']
                    data['endpoint_source']='batch_pose' if (data.get('head') or data.get('tail')) else None
                if 'purpose' in defaults and 'allow_speech' not in overrides:data['allow_speech']=data['purpose']!='transition'
                data['overrides']=sorted(overrides)
                if data!=row.data:
                    data.update(confirmed=False,enabled=False,lip_ready=False)
                    service.db.change(row,data,'incomplete')
                    sync_singleton(db, row)
                    if service.color_request(db, row):
                        service.pipeline.put((row.id, row.data.get('resolution')))
            auto=values.get('auto_enable',batch.data.get('auto_enable',False))
            if not isinstance(auto,bool):raise ValueError('自动启用须为布尔值')
            # 保留批次已有的 avatar_id 等归属字段；只合并默认值和自动启用标记。
            service.db.change(batch,{**batch.data,'defaults':{**batch.data['defaults'],**defaults},'auto_enable':auto})
            service.db.event(db,'import.defaults_changed',{'batch_id':id,'avatar_id':batch.data.get('avatar_id'),
                                                           'fields':list(defaults),'overwrite':overwrite,'auto_enable':auto})
            return dump(batch)

    @app.post('/api/import-batches/{batch_id}/items/{item_id}')
    def upload(batch_id: str, item_id: str, file: UploadFile = File(...)):
        if not item_id.isascii() or not item_id.isalnum() or len(item_id) > 64:
            raise ValueError('上传编号必须为英文或数字')
        return service.import_item(batch_id, item_id, file.file, Path(file.filename or 'video.mp4').name)

    @app.get('/api/video-groups')
    def video_groups(avatar_id: str | None = None):
        with service.db.transaction() as db:
            return service.video_groups(db, avatar_id)

    @app.post('/api/video-groups')
    def create_video_group(values: dict):
        return service.save_video_group(values)

    @app.put('/api/video-groups/{id}')
    def edit_video_group(id: str, values: dict):
        return service.save_video_group(values, id)

    @app.post('/api/video-groups/batch')
    def batch_edit_video_groups(values: dict):
        return service.batch_save_video_groups(values)

    @app.post('/api/assets/{id}/group')
    def assign_video_group(id: str, values: dict):
        if set(values) - {'group_id'}:
            raise ValueError('视频归组字段非法')
        return service.assign_video_group(id, values.get('group_id'))

    @app.get('/api/assets')
    def assets(q: str = '', purpose: str = '', status: str = '', page: int = 1,emotion:str='',enabled:bool|None=None,
               avatar_id: str | None = None, group_id: str = '', batch_id: str = '', color_warning: bool = False):
        with service.db.transaction() as db:
            rows = [r for r in service.assets(db, avatar_id) if (q.lower() in (r.get('name', '') + r['id']).lower())
                    and (not group_id or r.get('group_id') == group_id)
                    and (not batch_id or r.get('parent') == batch_id)
                    and (not purpose or r.get('purpose') == purpose) and (not status or r['status'] == status)
                    and (not emotion or emotion in r.get('emotions',[])) and (enabled is None or r.get('enabled')==enabled)
                    and (not color_warning or (r.get('color_analysis') or {}).get('warnings'))]
            rows.sort(key=lambda r: r['updated'], reverse=True)
            offset = max(0, page - 1) * 20
            return {'total': len(rows), 'items': rows[offset:offset + 20],
                    'color_warning_count': sum(bool((r.get('color_analysis') or {}).get('warnings')) for r in rows)}

    @app.get('/api/pool-options')
    def pool_options(avatar_id: str | None = None):
        with service.db.transaction() as db:
            return [{k:a.get(k) for k in ('id','name','purpose','start','end','duration','enabled','status',
                                          'allow_speech','media_state','lip_cache_state','group_id','group_name')}
                    for a in service.assets(db, avatar_id) if a.get('enabled') and a['status'] not in ('failed','removed')
                    and media_ready(a)]

    @app.put('/api/assets/{id}')
    def edit_asset(id: str, values: AssetEdit):
        return service.edit_asset(id, values)

    @app.post('/api/assets/{id}/endpoints/{side}')
    def upload_endpoint(id: str, side: str, file: UploadFile = File(...)):
        return service.upload_endpoint(id, side, file.file)

    @app.post('/api/assets/{id}/check')
    def check_asset(id: str):
        return service.check_asset(id)

    @app.post('/api/assets/{id}/cache')
    def cache_asset(id: str):
        return service.retry_media(id)

    @app.post('/api/assets/{id}/enabled')
    def enabled(id: str, values: dict):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'asset')
            flag = values.get('enabled')
            if not isinstance(flag, bool):
                raise ValueError('enabled必须为布尔值')
            if flag and row.status == 'failed':
                raise ValueError('导入失败的素材不能启用')
            if flag and not media_ready(row.data):
                raise ValueError('素材转码或口型缓存尚未完成，暂不能启用')
            service.db.change(row, {**row.data, 'enabled': flag})
            service.db.event(db, 'asset.enabled', {'asset_id': id, 'enabled': flag})
            return dump(row)

    @app.delete('/api/assets/{id}')
    def remove_asset(id: str):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'asset')
            avatar = service.avatar(db, row.data.get('avatar_id'))
            data = avatar.data.copy()
            previous = service.auto_pools(db, avatar)
            used = id in previous[0] + previous[1]
            remaining = [a for a in service.assets(db, avatar.id) if a['id'] != id]
            data['idle_pool'], data['speaking_pool'] = service.auto_pools(db, avatar, exclude=id)
            if used:
                from .choreography import inspect_pools
                result = inspect_pools(remaining, data['idle_pool'], data['speaking_pool'])
                if not result['ok']:
                    raise ValueError('移除破坏兜底回路，请先补充或调整素材')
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
            types = {'reference': 'image/png', 'head': 'image/png', 'tail': 'image/png',
                     'object': 'video/mp4', 'proxy': 'video/mp4', 'video': 'video/mp4'}
            mime = 'audio/wav'
            for r in rows:
                for field, kind in types.items():
                    if isinstance(r.data.get(field), dict) and r.data[field].get('key') == key:
                        mime = kind
        return FileResponse(service.store.path(key), media_type=mime)

    @app.get('/api/sessions/check')
    def check(avatar_id: str | None = None):
        with service.lock, service.db.transaction() as db:
            return service.readiness(db, avatar_id)

    @app.get('/api/sessions/current')
    def current():
        return {**service.status(), 'runtime_error': app.state.runtime_error}

    @app.post('/api/sessions/start')
    def start(values: StartSession | None = None, idempotency_key: str | None = Header(None)):
        return service.start(key(idempotency_key), values.avatar_id if values else None,
                             values.scene_id if values else None)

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
                result['events']=[{'seq':e.seq,'time':e.data.get('recorded_at', e.time),'kind':e.kind,'data':e.data} for e in db.scalars(
                    select(Event).where(Event.task_id==task.id).order_by(Event.seq).limit(500))]
                result['model_calls'] = [dump(r) for r in service.db.list(db, 'model_call', task.id)]
            return result

    @app.post('/api/playback/ack')
    def ack(values: PlaybackAck):
        return service.acknowledge(values)

    @app.get('/api/live-media/{task_id}/{index}')
    def live_media(task_id: str, index: int, epoch: str):
        with service.lock, service.db.transaction() as db:
            session = service.active(db)
            if (not session or session.data['epoch'] != epoch or session.status == 'faulted'
                    or task_id not in (session.data.get('current'), session.data.get('next'))):
                raise ValueError('旧代次或未接纳媒体流')
            task = db.get(Entity, task_id)
            chunks = task.data.get('media_chunks', [])
            if not 0 <= index < len(chunks) or not chunks[index].get('lip_job'):
                raise ValueError('流式句段不存在')
            info = db.get(Entity, 'lip_sync').data
            from .adapters import LocalLipSync
            key = service.vault.get(info['key_ref']) if info.get('key_ref') else None
            client = LocalLipSync(info['endpoint'], key)
            job = chunks[index]['lip_job']
        # 首块可能撞上MuseTalk冷启动（模型/素材加载），必须使用与工作台一致的
        # 冷启动宽限；后续块仍用句内首块期限，避免异常任务无限占线程。
        timeout = (service.config['timeouts'].get('model_cold_start_seconds', 90)
                   if index == 0 else service.config['timeouts']['model_first_chunk_seconds'])
        return StreamingResponse(client.stream_bytes(job, timeout=timeout),
                                 media_type='video/mp4', headers={'Cache-Control': 'no-store'})

    @app.post('/api/playback/idle')
    def playback_idle(values: IdleSelection):
        return service.idle_selected(values)

    @app.post('/api/playback/metrics')
    def playback_metrics(values: PlaybackMetric):
        with service.lock, service.db.transaction() as db:
            session = service.active(db)
            # 预取/预解码可能发生在任务尚未成为 current 时；允许 current 或 next 的诊断指标。
            if (not session or session.data['epoch'] != values.epoch
                    or values.task_id not in (session.data.get('current'), session.data.get('next'))):
                return {'recorded': False}
            task = db.get(Entity, values.task_id)
            if values.chunk_index >= len(task.data.get('media_chunks', [])):
                raise ValueError('句段尚未发布')
            key = values.stage + ':' + str(values.chunk_index)
            metrics = task.data.get('playback_metrics', {})
            if key not in metrics:
                metric = values.model_dump(exclude={'epoch', 'task_id'})
                data = {**task.data, 'playback_metrics': {**metrics, key: metric}}
                if values.stage == 'playback.decode_startup':
                    data['buffer_ready_at'] = data.get('buffer_ready_at', time.time())
                service.db.change(task, data)
                service.db.event(db, 'playback.stage', metric, task_id=task.id, session_id=session.id)
            return {'recorded': True}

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
            avatar = service.avatar(db, values.avatar_id)
            assets = service.assets(db, avatar.id)
            pools = service.check_library(db, avatar.id)
            pose = db.get(Entity, values.start)
            if not pose or pose.kind != 'pose' or service.owner_id(db, pose.data) != avatar.id or not pose.data.get('reference'):
                raise ValueError('请选择当前数字人已绑定参考图的起始姿态')
            parameters = values.model_dump()
            parameters.pop('avatar_id', None)
            parameters['scoring'] = service.playback_settings(db)['selection_weights']
            result = plan(assets, pools, **parameters)
            result['sources'] = {a['id']: {'url': 'http://127.0.0.1:8765/api/objects/'
                                         + (a.get('proxy') or a['object'])['checksum'],
                                         'trim_start': a.get('trim_start', 0), 'trim_end': a.get('trim_end', a['duration'])}
                                 for a in assets if a.get('object')}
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
        return [{'seq': e.seq, 'event_id': e.event_id, 'time': e.data.get('recorded_at', e.time), 'kind': e.kind,
                     'session_id': e.session_id, 'task_id': e.task_id, 'data': e.data} for e in db.scalars(query)]

    @app.get('/api/diagnostics')
    def diagnostics(task_id: str | None = None,since:float=0,until:float=1e20,full_content:bool=False):
        # 白名单字段，原文和凭据从不默认进入导出。
        rows = events(task_id=task_id,since=since,until=until)
        safe = [{k: e[k] for k in ('seq', 'event_id', 'time', 'kind', 'session_id', 'task_id')} for e in rows]
        fields={'seed','graph_version','choices','choice','group_id','selection_weights','excluded','degraded','asset_id','asset_version','config_version',
                'attempt','error_code','samples','simulation','speech_start','speech_end','end_pts',
                'stage','duration_ms','segment_id','chunk_index','status','recorded_at','final','player_state','played_pts','ack_age_ms'}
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
