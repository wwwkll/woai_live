"""本机控制API与管理页面；启动前必须执行迁移。"""
import asyncio
import json
import os
import re
import secrets
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, Request, UploadFile, File, Header, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from anyio import to_thread
from sqlalchemy import String, and_, cast, or_, select
from .config import ROOT, load, project_path
from .database import Entity, VideoGroup, dump, uid
from .video_groups import sync_singleton, group_key, SILENT_PURPOSES
from .schemas import Avatar, AvatarCreate, StartSession, ResolutionSetting, Service as ServiceSchema, AssetEdit, Message, TestPlan, PlaybackAck, PlaybackMetric, IdleSelection, VoicePreview, VoiceRoll, VoiceDesignPreview, PlaybackSettings
from .service import Service
from .schemas import WhiteBalanceSettings, WhiteBalanceReview
from .schemas import OriginalAudioEdit
from .workbench_launcher import WorkbenchLauncher
from .choreography import plan, media_ready
from . import media
from .diagnostics import Diagnostics
from .maintenance import maintain
from .live_platforms import LiveInputs, LiveConnection
from .live_output import StreamSettings, settings as stream_settings
from . import planning_variants
from .planning import Planning, Brief as PlanningBrief, Turn as PlanningTurn, CardEdit, CardAction, AssetReview, ImportPrepare
from .polling import interval as polling_interval
from . import prompts
from . import avatar_images
from .comfy_queue import ComfyQueue, router as comfy_router
from .generation_arbiter import GenerationArbiter
from .drama.api import create_router as drama_router
from .drama.feedback import FeedbackService
from .drama.mcp_api import create_router as drama_mcp_router
from .drama.queue import DramaQueue, create_router as drama_queue_router
from .drama.reference import ReferenceWorker, create_router as drama_reference_router
from .drama.review import PromptReviewService
from .drama.review_flow import load_review_flow
from .drama.stage_review import (StageReviewService, create_router as drama_stage_review_router,
                                 set_active_flow)
from .drama.review_scheduler import ReviewCallScheduler, ReviewTargetLocks
from .drama.issues import IssueService, create_router as drama_issue_router
from .drama.suggestions import SuggestionService, create_router as drama_suggestion_router
from .drama.sound import create_router as drama_sound_router
from .drama import rules as drama_rules
from .drama.export import create_router as drama_export_router
from .drama.edit import create_router as drama_edit_router
from .drama.edit_export import create_router as drama_edit_export_router
from .drama.service import DramaError, DramaService
from .llm_services import LLMServices, create_router as llm_router


# v1.6.2 B1/B2/B4 构建与兼容元数据的单一来源：后端构建版本、插件版本、插件兼容范围、工作流配置位置。
# 插件版本以“实际加载/自报版本”为准：插件入口重新导出的实现文件里声明了它加载后自报的版本，
# 安装包 package.json 的版本只是声明，二者必须一致；安装包声明版本不能当作实际加载版本参与兼容判断。
BUILD_VERSION = '0.5'
SERVICE_NAME = 'woai-control'
PLUGIN_COMPAT_MIN = '1.0.0'
PLUGIN_COMPAT_MAX = '1.99.99'
PLUGIN_COMPAT_MAJOR = PLUGIN_COMPAT_MIN.split('.')[0]
PLUGIN_PACKAGE_FILE = 'scripts/drama-pipeline-plugin/package.json'
PLUGIN_IMPLEMENTATION_FILE = 'scripts/drama-pipeline-harness.mjs'
PLUGIN_PACKAGE_NAME = '@local/woai-drama-pipeline'
WORKFLOW_FILE = 'config/drama-pipeline.json'
_PLUGIN_VERSION_PATTERN = re.compile(r"""export\s+const\s+version\s*=\s*['"]([^'"]+)['"]""")
_commit_cache = False


def _version_tuple(value):
    """把 1.2.3 形式的版本拆成可比较的整数元组；非法版本返回 None。"""
    if not isinstance(value, str):
        return None
    parts = value.strip().split('.')
    if not parts or any(not part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def plugin_version_compatible(value):
    """按 plugin_compat 范围判断插件版本能否派工；无法识别的版本返回 None，调用方按不拦截处理。"""
    current = _version_tuple(value)
    minimum = _version_tuple(PLUGIN_COMPAT_MIN)
    maximum = _version_tuple(PLUGIN_COMPAT_MAX)
    if current is None or minimum is None or maximum is None:
        return None
    return minimum <= current <= maximum and current[0] == minimum[0]


def plugin_compat(version=None, version_source=None):
    """声明插件可派工的版本范围；带上本次用于判断的版本及其来源，避免把声明版本当实际版本。"""
    data = {'min_plugin_version': PLUGIN_COMPAT_MIN,
            'max_plugin_version': PLUGIN_COMPAT_MAX,
            'max_is_inclusive': True,
            'compatible_major': PLUGIN_COMPAT_MAJOR,
            'rule': f'实际加载版本须满足 {PLUGIN_COMPAT_MIN} ≤ 版本 ≤ {PLUGIN_COMPAT_MAX}'
                    f' 且主版本为 {PLUGIN_COMPAT_MAJOR}；版本缺失时不拦截派工'}
    if version is not None:
        data.update({'version': version, 'version_source': version_source,
                     'compatible': plugin_version_compatible(version)})
    return data


def build_commit():
    """只读取得当前代码副本的构建标识；git 不可用、无仓库或超时返回 None，不影响启动。"""
    global _commit_cache
    if _commit_cache is False:
        try:
            result = subprocess.run(['git', 'describe', '--always', '--dirty'], cwd=ROOT,
                                    capture_output=True, text=True, timeout=3)
            _commit_cache = (result.stdout.strip() or None) if result.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            _commit_cache = None
    return _commit_cache


def plugin_implementation_version():
    """只读插件实现文件里的版本常量；这是插件加载后派工时自报的版本，取不到时返回 None。"""
    try:
        text = project_path(PLUGIN_IMPLEMENTATION_FILE).read_text(encoding='utf-8')
    except OSError:
        return None
    match = _PLUGIN_VERSION_PATTERN.search(text)
    if not match:
        return None
    return match.group(1).strip() or None


def resolve_plugin_version(reported_version=None):
    """按“插件自报 → 实现文件版本常量 → 安装包声明”的顺序确定插件版本并标注来源。

    兼容判断只用这里返回的 version：loaded 表示取到了插件实际加载后的自报/实现版本，
    declared 表示只能退回安装包声明版本；安装包声明不再被当成实际加载版本。
    """
    info = {'package': PLUGIN_PACKAGE_NAME,
            'declared_version': None,
            'implementation_version': None,
            'reported_version': None,
            'version': None,
            'version_source': None,
            'source': PLUGIN_PACKAGE_FILE,
            'implementation_source': PLUGIN_IMPLEMENTATION_FILE,
            'declaration_matches_implementation': None,
            'declared_compatible': None,
            'compatible': None}
    try:
        data = json.loads(project_path(PLUGIN_PACKAGE_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        if isinstance(data.get('name'), str) and data['name'].strip():
            info['package'] = data['name'].strip()
        version = data.get('version')
        info['declared_version'] = version.strip() if isinstance(version, str) and version.strip() else None
    info['implementation_version'] = plugin_implementation_version()
    if info['declared_version'] and info['implementation_version']:
        info['declaration_matches_implementation'] = (
            info['declared_version'] == info['implementation_version'])
    reported = reported_version.strip() if isinstance(reported_version, str) else ''
    if reported:
        info['reported_version'] = reported
        info['version'], info['version_source'] = reported, 'loaded'
    elif info['implementation_version']:
        info['version'], info['version_source'] = info['implementation_version'], 'loaded'
    elif info['declared_version']:
        info['version'], info['version_source'] = info['declared_version'], 'declared'
    info['declared_compatible'] = plugin_version_compatible(info['declared_version'])
    info['compatible'] = plugin_version_compatible(info['version'])
    return info


def plugin_package_info(reported_version=None):
    """读取插件版本与兼容结论；兼容结论基于实际加载/自报版本，安装包声明版本仅在兜底时使用。"""
    return resolve_plugin_version(reported_version)


def workflow_info():
    """只读读取当前短剧工作流版本与规范化指纹；配置缺失或非法时上报不可用，不影响控制服务启动。"""
    try:
        from .drama.pipeline import load_pipeline
        exported = load_pipeline().export()
        version = exported.get('version')
        digest = exported.get('fingerprint')
        return {'id': 'drama-pipeline', 'path': WORKFLOW_FILE,
                'version': version if isinstance(version, str) else None,
                'digest': digest if isinstance(digest, str) else None, 'valid': True, 'error': None}
    except Exception as exc:  # 配置不可用只表现为未就绪信息，不能让启动和只读入口失败。
        return {'id': 'drama-pipeline', 'path': WORKFLOW_FILE, 'version': None, 'digest': None,
                'valid': False, 'error': str(exc)[:300]}


def version_report(reported_plugin_version=None):
    """汇总后端构建、插件版本与来源、插件兼容范围与工作流版本，供 bootstrap 与受控重启脚本共用。

    reported_plugin_version 是调用方拿到的插件自报实际加载版本；没有时退回实现文件版本常量，
    再取不到才用安装包声明版本，并在 version_source 里标明，避免误判兼容。
    """
    plugin = resolve_plugin_version(reported_plugin_version)
    workflow = workflow_info()
    return {'build_version': BUILD_VERSION,
            'build_commit': build_commit(),
            'plugin_compat': plugin_compat(plugin['version'], plugin['version_source']),
            'plugin': plugin,
            'plugin_version': plugin['version'],
            'plugin_version_source': plugin['version_source'],
            'workflow_version': workflow['version'],
            'workflow_digest': workflow['digest'],
            'workflow_valid': workflow['valid'],
            'workflow_error': workflow['error'],
            'workflow': workflow}


def create_app(config=None, background=True):
    config = config or load(os.environ.get('WOAI_CONFIG'), os.environ.get('WOAI_SIMULATION') == '1')
    # 服务实例标识与启动时间：受控重启脚本用它们核对响应的确实是本次启动的目标进程。
    instance = uuid.uuid4().hex
    started_at_epoch = time.time()
    service = Service(config)
    live_inputs = LiveInputs(service)
    planning = Planning(service)
    comfy_queue = ComfyQueue(service, planning)
    drama_queue = DramaQueue(service)
    # 直播与短剧共用本地 ComfyUI：由同一裁决器按提交时间决定下一个派发谁。
    arbiter = GenerationArbiter()
    arbiter.register(comfy_queue)
    arbiter.register(drama_queue)
    comfy_queue.arbiter = arbiter
    drama_queue.arbiter = arbiter
    drama_reference = ReferenceWorker(service)
    llm_config = (config.get('models', {}) or {}).get('llm', {}) or {}
    try:
        review_limit = int(llm_config.get('review_ai_concurrency', 50))
    except (TypeError, ValueError):
        review_limit = 50
    try:
        review_limit_max = int(llm_config.get('review_ai_concurrency_max', 100))
    except (TypeError, ValueError):
        review_limit_max = 100
    review_limit = max(1, min(review_limit, max(1, review_limit_max)))
    review_scheduler = ReviewCallScheduler(
        concurrency=review_limit,
        overshoot=llm_config.get('review_ai_overshoot_max', 10))
    review_target_locks = ReviewTargetLocks()
    prompt_review = PromptReviewService(service, drama_queue, scheduler=review_scheduler,
                                        target_locks=review_target_locks)
    issues = IssueService(service)
    suggestions = SuggestionService(service)
    # 审核流程配置：启动时加载校验；非法配置直接失败，不静默回退。
    review_flow = load_review_flow(config)
    set_active_flow(review_flow)
    stage_reviews = StageReviewService(service, issues=issues, suggestions=suggestions,
                                       scheduler=review_scheduler,
                                       target_locks=review_target_locks,
                                       flow=review_flow)
    llm_services = LLMServices(service)
    service.llm = llm_services
    drama_queue.llm = llm_services
    # 队列线程订阅会话变化：直播开始/结束时立即让路或恢复，不靠定时查库。
    # 会话变化时要求队列下一轮完整刷新，而不是只做ComfyUI远端对账。
    service.wake_hooks.add(comfy_queue.notify_change)
    service.wake_hooks.add(drama_queue.notify_change)
    # ComfyUI WebSocket 推送同时唤醒短剧队列，短剧任务不需要自己轮询远端或数据库。
    comfy_queue.push_hooks.add(drama_queue.wake.set)
    token = secrets.token_urlsafe(32)
    allowed_origin = f"http://127.0.0.1:{config['app']['port']}"

    @asynccontextmanager
    async def lifespan(app):
        try:
            interface_threads = int((config.get('app', {}) or {}).get('interface_threads', 200))
        except (TypeError, ValueError):
            interface_threads = 200
        to_thread.current_default_thread_limiter().total_tokens = max(40, interface_threads)
        service.initialize()
        with service.db.transaction() as db:
            llm_services.migrate_legacy(db)
            drama_rules.migrate(service.db, db)
            drama_rules.migrate_skill_documents(service.db, db)
            if background:
                skill = ROOT / 'doc/版本/v1.6.2/提示词/知识中心使用.md'
                if skill.is_file():
                    DramaService(service).register_knowledge_skill(db, skill.read_text(encoding='utf-8'))
        planning.initialize()
        comfy_queue.initialize(background=background)
        drama_queue.initialize(background=background)
        drama_reference.initialize(background=background)
        prompt_review.initialize(background=background)
        stage_reviews.initialize(background=background)
        diagnostics = Diagnostics(project_path(config['logging']['root']), config['logging'])
        app.state.diagnostics = diagnostics
        diagnostics.cleanup()
        diagnostics.emit('control.started', simulation=service.simulation)
        last_seq = service.db.runtime.legacy_floor
        next_interval = 1.0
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
            service.db.runtime.replay(value)
        async def loop():
            nonlocal last_seq,recovery_needed,recovery_session,next_recovery,next_maintenance,next_interval
            while True:
                try:
                    if recovery_needed and time.monotonic()>=next_recovery:
                        next_recovery=time.monotonic()+5
                        with service.lock,service.db.transaction() as db:
                            active=service.active(db)
                            if active and (recovery_session is None or active.id==recovery_session):
                                service.fault(db,active,'持久化或日志中断，输出已停止，请检查后显式恢复')
                        service.db.runtime.probe()
                        if diagnostics.recover():
                            diagnostics.replay(replay_spool)
                            service.suspended=False
                            recovery_needed=False
                            app.state.runtime_error=None
                    if service.db.runtime.error:
                        diagnostics.error = service.db.runtime.error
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
                            next_interval = polling_interval(dump(active) if active else None,
                                bool(active and (active.data.get('current') or service.queued(active.data))),
                                idle=30.0)
                    rows = service.db.runtime.query(after=last_seq, limit=100)
                    for row in rows:
                        diagnostics.emit(row['kind'], event_seq=row['seq'], event_id=row['event_id'],
                                         task_id=row['task_id'], session_id=row['session_id'],
                                         **{k:v for k,v in row['data'].items() if k in ('stage','duration_ms','segment_id','chunk_index','status','player_state','played_pts','end_pts','ack_age_ms')})
                        last_seq = row['seq']
                except Exception:
                    # 不输出连接串或完整第三方错误，向前端暴露记录故障。
                    app.state.runtime_error = '日志或数据库异常，停止接纳；请检查磁盘及数据库'
                    service.suspended=True
                    if not recovery_needed:
                        diagnostics.spool({'event_id':uid(),'event_type':'control.persistence_failed','time_utc':time.time(),
                                           'session_id':recovery_session,'error_code':'PERSISTENCE_UNAVAILABLE'})
                    recovery_needed=True
                if next_interval >= 1:
                    # 空闲时无限等待唤醒事件；只有会话、弹幕或播放确认才会唤醒。
                    await asyncio.to_thread(service.wake.wait)
                    service.wake.clear()
                else:
                    await asyncio.sleep(next_interval)
        task = asyncio.create_task(loop()) if background else None
        # 初始化与后台线程都就绪后才对外声明 ready；停止时先降级，受控重启据此等待端口释放。
        app.state.ready = True
        try:
            yield
        finally:
            app.state.ready = False
            await asyncio.to_thread(comfy_queue.shutdown)
            await asyncio.to_thread(drama_queue.shutdown)
            await asyncio.to_thread(drama_reference.shutdown)
            await asyncio.to_thread(stage_reviews.shutdown)
            await asyncio.to_thread(prompt_review.shutdown)
            await asyncio.to_thread(review_scheduler.shutdown, False)
            await asyncio.to_thread(planning.shutdown)
            await asyncio.to_thread(live_inputs.shutdown)
            if task:
                service.wake.set()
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
    app.state.comfy_queue = comfy_queue
    app.state.drama_queue = drama_queue
    app.state.prompt_review = prompt_review
    app.state.stage_reviews = stage_reviews
    app.state.review_scheduler = review_scheduler
    app.state.issues = issues
    app.state.suggestions = suggestions
    app.state.drama_reference = drama_reference
    app.include_router(comfy_router(comfy_queue))
    app.include_router(drama_router(service))
    app.include_router(llm_router(service))
    app.include_router(drama_queue_router(drama_queue))
    app.include_router(drama_reference_router(drama_reference, service))
    app.include_router(drama_export_router(service))
    app.include_router(drama_stage_review_router(service, stage_reviews))
    app.include_router(drama_issue_router(service, issues))
    app.include_router(drama_suggestion_router(service, suggestions))
    app.include_router(drama_sound_router(service))
    app.include_router(drama_edit_router(service))
    app.include_router(drama_edit_export_router(service))
    app.include_router(drama_mcp_router(service, drama_queue, drama_reference, prompt_review,
                                        stage_reviews, issues,
                                        suggestions=suggestions,
                                        feedback=FeedbackService(service),
                                        diagnostics=lambda: getattr(app.state, 'diagnostics', None)))
    from .mcp_api import create_mcp_router
    app.include_router(create_mcp_router(service, planning, comfy_queue))

    @app.exception_handler(DramaError)
    async def drama_error_handler(request, exc):
        error = {'code': exc.code, 'message': exc.message, **exc.details()}
        return JSONResponse(status_code=exc.status, content={'ok': False, 'error': error})
    app.state.token = token
    app.state.instance = instance
    app.state.started_at_epoch = started_at_epoch
    app.state.ready = False
    app.state.runtime_error = None
    app.state.workbench_launcher = WorkbenchLauncher(ROOT)

    @app.post('/api/workbench/open')
    def open_workbench():
        return app.state.workbench_launcher.open()

    @app.get('/api/prompts')
    def prompt_list():
        with service.db.transaction() as db:
            return {'items': [prompts.current(db, id) for id in ('live', 'planning')],
                    'auxiliary': prompts.auxiliary()}

    @app.get('/api/prompts/traces')
    def prompt_traces():
        return prompts.traces(service)

    @app.get('/api/prompts/traces/{record_id}')
    def prompt_trace(record_id: str):
        return prompts.traces(service, record_id)

    @app.put('/api/prompts/{id}')
    def prompt_save(id: prompts.PromptId, value: prompts.PromptEdit):
        return prompts.save(service, id, value)

    @app.get('/api/prompts/{id}/history')
    def prompt_history(id: prompts.PromptId):
        return prompts.history(service, id)

    @app.post('/api/prompts/{id}/preview')
    def prompt_preview(id: prompts.PromptId, value: prompts.PromptPreview):
        return prompts.preview(service, id, value)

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
                if app.state.runtime_error and request.url.path not in ('/api/sessions/end','/api/playback/ack','/api/workbench/open','/api/control/shutdown'):
                    return JSONResponse({'detail': app.state.runtime_error}, status_code=503)
        response = await call_next(request)
        if os.environ.get('WOAI_HTTP_DEBUG') == '1' and request.url.path.startswith('/api'):
            try:
                with open(project_path('logs/http-debug.log'), 'a', encoding='utf-8') as handle:
                    handle.write('%s %s %s\n' % (time.time(), request.method, request.url.path))
            except OSError:
                pass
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
            selected = service.scene_id(db, avatar_id)
            rows = [r for r in reversed(service.db.list(db, 'planning_batch', avatar_id))
                    if r.data.get('scene_id', '') == selected]
            offset = (max(1, page) - 1) * 20
            rows = rows[offset:offset + 21]
            return {'items': [dump(r) for r in rows[:20]], 'has_more': len(rows) > 20}

    @app.get('/api/planning/cards')
    def planning_cards(avatar_id: str, page: int = 1, q: str = '', status: str = '',
                       purpose: str = '', category: str = '', emotion: str = '',
                       batch_id: str = '', has_asset: bool | None = None, exclude_discarded: bool = False):
        return planning.cards(avatar_id, page, q, status, purpose, category, emotion, batch_id, has_asset, exclude_discarded)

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

    @app.post('/api/planning/batches/{id}/prompt-check')
    def planning_bulk_prompt_check(id: str, values: planning_variants.BulkCheck):
        return planning_variants.start_bulk(planning, id, values)

    @app.post('/api/planning/cards/{id}/prompts')
    def planning_prompt_add(id: str, values: planning_variants.PromptEdit):
        return planning_variants.edit(planning, id, values)

    @app.put('/api/planning/cards/{id}/prompts/{prompt_id}')
    def planning_prompt_edit(id: str, prompt_id: str, values: planning_variants.PromptEdit):
        return planning_variants.edit(planning, id, values, prompt_id)

    @app.post('/api/planning/cards/{id}/prompt-check')
    def planning_prompt_check(id: str, values: planning_variants.PromptCheck):
        return planning_variants.start_check(planning, id, values)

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
    def planning_export(id: str, prompt_version_id: str | None = None):
        return planning.export(id, prompt_version_id)

    @app.post('/api/planning/cards/{id}/import-batch')
    def planning_import(id: str, values: ImportPrepare | None = None, idempotency_key: str | None = Header(None)):
        return planning.import_batch(id, key(idempotency_key), values.version if values else None, values.prompt_version_id if values else None)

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
    def bootstrap(plugin_version: str | None = None):
        # plugin_version 可由插件在核对时带上自己实际加载的版本；缺省时退回实现文件常量，不把包声明当实际版本。
        version = version_report(plugin_version)
        return {'token': token, 'simulation': service.simulation, 'version': BUILD_VERSION,
                'warning': '模拟后端：测试音与合成画面，不是真实TTS或口型' if service.simulation else '真实模式尚需模型准备',
                'runtime_error': app.state.runtime_error,
                # v1.6.2 B1/B2/B4：只读启动状态与版本信息，不查业务库、不输出控制凭证以外的私密值。
                'build_version': version['build_version'],
                'build_commit': version['build_commit'],
                'started_at': datetime.fromtimestamp(app.state.started_at_epoch).astimezone().isoformat(timespec='seconds'),
                'started_at_epoch': app.state.started_at_epoch,
                'ready': bool(app.state.ready),
                'service': {'name': SERVICE_NAME, 'instance': app.state.instance, 'pid': os.getpid(),
                            'project_root': str(ROOT), 'host': config['app']['host'],
                            'port': config['app']['port'],
                            'mode': 'simulation' if service.simulation else (config['app'].get('mode') or 'real')},
                'plugin': version['plugin'],
                'plugin_version': version['plugin_version'],
                'plugin_version_source': version['plugin_version_source'],
                'plugin_compat': version['plugin_compat'],
                'workflow_version': version['workflow_version'],
                'workflow_digest': version['workflow_digest'],
                'workflow_valid': version['workflow_valid'],
                'workflow_error': version['workflow_error']}

    @app.post('/api/control/shutdown')
    def shutdown_control():
        """受控停止入口：只把本进程的退出标志置位，由启动脚本等待端口释放后再启动新实例。"""
        request_shutdown = getattr(app.state, 'request_shutdown', None)
        if request_shutdown is None:
            return JSONResponse(status_code=503, content={
                'ok': False, 'error': '当前启动方式不支持受控停止；请用 scripts/start.ps1 启动或到原窗口停止'})
        request_shutdown()
        return {'ok': True, 'stopping': True, 'pid': os.getpid(), 'instance': app.state.instance}

    @app.get('/api/avatars/{id}/images')
    def avatar_image_list(id: str):
        return avatar_images.listing(service, id)

    @app.post('/api/avatars/{id}/images')
    def avatar_image_upload(id: str, file: UploadFile = File(...)):
        return avatar_images.upload(service, id, file)

    @app.get('/api/avatars/{id}/images/{image_id}/file')
    def avatar_image_file(id: str, image_id: str):
        data = avatar_images.image_file(service, id, image_id)
        return FileResponse(service.store.path(data['object']['key']), media_type=data['mime'],
                            filename=data['name'], content_disposition_type='inline')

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

    @app.get('/api/video-chains')
    def video_chains(avatar_id: str):
        from .video_chains import listing
        with service.db.transaction() as db:
            return listing(service, db, service.avatar(db, avatar_id).id)

    @app.post('/api/video-chains')
    def create_chain(values: dict):
        from .video_chains import save
        return save(service, values)

    @app.put('/api/video-chains/{id}')
    def update_chain(id: str, values: dict):
        from .video_chains import save
        return save(service, values, id)

    @app.post('/api/video-chains/check')
    def check_chain(values: dict):
        from .video_chains import ChainEdit, inspect
        data = ChainEdit.model_validate(values).model_dump()
        with service.db.transaction() as db:
            owner = service.avatar(db, data['avatar_id']).id
            return inspect(data, service.assets(db, owner))

    @app.post('/api/video-chains/{id}/plan')
    def test_chain(id: str, values: dict):
        from .video_chains import listing, plan_chain
        duration = values.get('duration', 8)
        if type(duration) not in (int, float) or not 0 < duration <= 60:
            raise ValueError('测试语音时长须为0～60秒')
        with service.db.transaction() as db:
            owner = service.avatar(db, values.get('avatar_id')).id
            chain = next((c for c in listing(service, db, owner) if c['id'] == id), None)
            if not chain:
                raise ValueError('视频链不属于当前人物／场景')
            assets = service.assets(db, owner)
            first = [a for a in assets if group_key(a) in chain['nodes'][0]['group_ids']] if chain['nodes'] else []
            last = [a for a in assets if group_key(a) in chain['nodes'][-1]['group_ids']] if chain['nodes'] else []
            if not first or not last:
                raise ValueError('请先补齐首尾节点素材')
            result = plan_chain(chain, assets, first[0]['start'], last[0]['end'], duration,
                                int(values.get('seed', 1)), scoring=service.playback_settings(db)['selection_weights'])
            return {'plan': result, 'assets': [{k: a.get(k) for k in ('id','name','head','tail','proxy','object','fps')} for a in assets],
                    'simulation': service.simulation}

    @app.delete('/api/video-chains/{id}')
    def delete_chain(id: str):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'video_chain')
            service.db.change(row, status='removed')
            service.db.event(db, 'video_chain.removed', {'chain_id': id})
            return {'ok': True}

    @app.get('/api/pose-states')
    def poses(avatar_id: str | None = None, include_chain: bool = True):
        with service.db.transaction() as db:
            avatar = service.avatar(db, avatar_id)
            return [dump(r) for r in service.db.list(db, 'pose')
                    if service.owner_id(db, r.data) == avatar.id
                    and r.data.get('scene_id', '') == service.scene_id(db, avatar.id)
                    and (include_chain or not r.data.get('chain_only'))]

    @app.get('/api/scenes')
    def scenes(avatar_id: str):
        with service.db.transaction() as db:
            return {'items': service.scenes(db, avatar_id), 'selected': service.scene_id(db, avatar_id)}

    @app.post('/api/scenes')
    def create_scene(values: dict):
        return service.save_scene(values.get('avatar_id'), values.get('name', ''),
                                  appearance=values.get('appearance'), background=values.get('background'))

    @app.put('/api/scenes/{id}')
    def edit_scene(id: str, values: dict):
        return service.save_scene(values.get('avatar_id'), values.get('name', ''), id,
                                  appearance=values.get('appearance'), background=values.get('background'), version=values.get('version'))

    @app.post('/api/avatars/{id}/scene')
    def select_scene(id: str, values: dict):
        return service.select_scene(id, str(values.get('scene_id') or ''))

    @app.post('/api/assets/{id}/scene')
    def move_scene(id: str, values: dict):
        return service.move_scene(id, str(values.get('scene_id') or ''))

    @app.post('/api/assets/{id}/white-balance')
    def white_balance(id: str, values: WhiteBalanceSettings | None = None):
        return service.request_color(id, force=True, **(values.model_dump() if values else {}))

    @app.post('/api/assets/{id}/white-balance/review')
    def review_white_balance(id: str, values: WhiteBalanceReview):
        return service.review_color(id, values.version, values.mode)

    @app.post('/api/avatars/{id}/scenes/{scene_id}/white-balance')
    def scene_white_balance(id: str, scene_id: str, values: WhiteBalanceSettings):
        if values.centers is None:
            raise ValueError('请选择四个统一采样位置')
        return service.save_scene_sampling(id, '' if scene_id == '__legacy__' else scene_id,
                                           values.centers, values.pose_id, values.reference_checksum)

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
            chain_only = values.get('chain_only', False)
            if type(chain_only) is not bool:
                raise ValueError('视频链专用须为布尔值')
            reference = None
            if values.get('asset_id'):
                asset = entity(db, values['asset_id'], 'asset')
                if service.owner_id(db, asset.data) != avatar.id:
                    raise ValueError('素材不属于当前数字人')
                if asset.data.get('scene_id', '') != service.scene_id(db, avatar.id):
                    raise ValueError('素材不属于当前场景')
                reference = asset.data['head' if values.get('side') == 'start' else 'tail']
            row = service.db.add(db, 'pose', {'name': name, 'description': str(values.get('description', ''))[:500],
                                            'reference': reference, 'avatar_id': avatar.id, 'chain_only': chain_only,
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
            chain_only = values.get('chain_only', row.data.get('chain_only', False))
            if type(chain_only) is not bool:
                raise ValueError('视频链专用须为布尔值')
            if chain_only:
                for group in db.scalars(select(VideoGroup)):
                    if id in (group.data.get('start'), group.data.get('end')) and not group.data.get('chain_only'):
                        raise ValueError('该关键帧被普通视频组引用，请先将引用组设为视频链专用')
            service.db.change(row, {**row.data, 'name': name, 'description': description, 'chain_only': chain_only})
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
                if a.status != 'removed' and (a.data.get('start') == id or a.data.get('end') == id):
                    service.db.change(a, {**a.data, 'confirmed': False, 'enabled': False, 'lip_ready': False}, 'incomplete')
                    if service.color_request(db, a):
                        service.pipeline.put((a.id, a.data.get('resolution')))
                    affected.append(a.id)
            for card in service.db.list(db, 'planning_card'):
                script = card.data.get('script', {})
                if id in (script.get('start'), script.get('end')):
                    batch = db.get(Entity, card.parent)
                    if batch and batch.data.get('avatar_id') == service.owner_id(db, row.data):
                        # 保留废弃状态与文字修订；已提交任务的快照不随换图改写。
                        try:
                            planning.current_refs(db, card, batch)
                        except ValueError:
                            # 其他端点已删除的历史策划保留，不能阻止本次换图保存。
                            pass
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
            if purpose not in ('idle', 'idle_breath', 'interaction', 'transition'):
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
                if 'purpose' in defaults and 'allow_speech' not in overrides:data['allow_speech']=data['purpose'] not in SILENT_PURPOSES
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

    from .reversing import ReverseRequest, create as create_reverse

    @app.post('/api/assets/{id}/reverse')
    def reverse_asset(id: str, values: ReverseRequest):
        return create_reverse(service, id, values)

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

    def needs_media_rebuild(asset):
        """只把未就绪或明确失败的媒体列入重建范围，避免批量重排健康缓存。"""
        return (asset.get('media_state') not in (None, 'ready') or bool(asset.get('media_failure_stage'))
                or (asset.get('allow_speech') and asset.get('lip_cache_state') == 'failed'))

    def has_color_warning(asset):
        return service.needs_color_review(asset)

    def matches_status(row, status):
        if status == 'available':
            return row['status'] == 'available' and not row.get('enable_block_reason') and not has_color_warning(row)
        if status == 'abnormal':
            return row['status'] != 'available' or bool(row.get('enable_block_reason')) or has_color_warning(row)
        return not status or row['status'] == status

    def batch_scope_rows(values):
        """按视频组列表一致的筛选解析批量范围；已勾选组作为附加交集。"""
        q = str(values.get('q') or '').strip().lower()
        group_ids = values.get('group_ids') or []
        if not isinstance(group_ids, list) or any(not isinstance(item, str) for item in group_ids):
            raise ValueError('group_ids必须为编号数组')
        asset_ids = values.get('asset_ids') or []
        if not isinstance(asset_ids, list) or any(not isinstance(item, str) for item in asset_ids):
            raise ValueError('asset_ids必须为编号数组')
        enabled = values.get('filter_enabled')
        if enabled is not None and type(enabled) is not bool:
            raise ValueError('filter_enabled必须为布尔值')
        with service.db.transaction() as db:
            return [r for r in service.assets(db, values.get('avatar_id') or None)
                    if (q in (r.get('name', '') + r['id']).lower())
                    and (not group_ids or r.get('group_id') in group_ids)
                    and (not asset_ids or r['id'] in asset_ids)
                    and (not values.get('purpose') or r.get('purpose') == values.get('purpose'))
                    and matches_status(r, values.get('status'))
                    and (not values.get('emotion') or values.get('emotion') in r.get('emotions', []))
                    and (enabled is None or r.get('enabled') == enabled)
                    and (not values.get('batch_id') or r.get('parent') == values.get('batch_id'))
                    and (not values.get('color_warning') or has_color_warning(r))]

    @app.get('/api/assets')
    def assets(q: str = '', purpose: str = '', status: str = '', page: int = 1,emotion:str='',enabled:bool|None=None,
               avatar_id: str | None = None, group_id: str = '', batch_id: str = '', color_warning: bool = False):
        with service.db.transaction() as db:
            all_rows = service.assets(db, avatar_id)
            rows = [r for r in all_rows if (q.lower() in (r.get('name', '') + r['id']).lower())
                    and (not group_id or r.get('group_id') == group_id)
                    and (not batch_id or r.get('parent') == batch_id)
                    and (not purpose or r.get('purpose') == purpose) and matches_status(r, status)
                    and (not emotion or emotion in r.get('emotions',[])) and (enabled is None or r.get('enabled')==enabled)
                    and (not color_warning or has_color_warning(r))]
            rows.sort(key=lambda r: r['updated'], reverse=True)
            offset = max(0, page - 1) * 20
            return {'total': len(rows), 'items': rows[offset:offset + 20], 'force_process_supported': True, 'update_queue_supported': True,
                    'group_counts': {group: sum(r.get('group_id') == group for r in rows) for group in {r.get('group_id') for r in rows}},
                    'color_warning_count': sum(has_color_warning(r) for r in rows),
                    'counts': {'total': len(all_rows),
                               'enabled': sum(bool(r.get('enabled')) for r in all_rows),
                               'needs_check': sum(r['status'] in ('unchecked', 'incomplete') for r in all_rows),
                               'needs_cache': sum(needs_media_rebuild(r) for r in all_rows),
                               'color_warning': sum(has_color_warning(r) for r in all_rows)}}

    @app.get('/api/pool-options')
    def pool_options(avatar_id: str | None = None):
        with service.db.transaction() as db:
            return [{k:a.get(k) for k in ('id','name','purpose','start','end','duration','enabled','status',
                                          'allow_speech','media_state','lip_cache_state','group_id','group_name')}
                    for a in service.assets(db, avatar_id) if not a.get('chain_only') and a.get('enabled') and a['status'] not in ('failed','removed')
                    and media_ready(a)]

    @app.put('/api/assets/{id}/original-audio')
    def edit_original_audio(id: str, values: OriginalAudioEdit):
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            row = entity(db, id, 'asset')
            if row.status == 'removed' or not row.data.get('object'):
                raise ValueError('视频已移除或缺少原片')
            if row.version != values.version:
                raise ValueError('视频已修改，请刷新后保存原声资料')
            old = {k: v for k, v in row.data.items() if k.startswith('original_audio') or k == 'has_original_audio'}
            service.db.add(db, 'asset_audio_revision', {'asset_id': id, 'metadata': old}, 'saved', id)
            data = values.model_dump(exclude={'version'})
            data['original_audio_source'] = 'manual' if values.has_original_audio is not None else 'unknown'
            service.db.change(row, {**row.data, **data})
            service.db.event(db, 'asset.original_audio_updated', {'asset_id': id, **data})
            return dump(row)

    @app.post('/api/assets/original-audio/backfill')
    def backfill_original_audio():
        with service.lock, service.db.transaction() as db:
            service.unlocked(db)
            avatar = service.avatar(db)
            result = planning.backfill_audio(db, avatar.id, service.scene_id(db, avatar.id))
            service.db.event(db, 'asset.original_audio_backfill', result)
            return result

    @app.put('/api/assets/{id}')
    def edit_asset(id: str, values: AssetEdit):
        return service.edit_asset(id, values)

    @app.post('/api/assets/{id}/endpoints/{side}')
    def upload_endpoint(id: str, side: str, file: UploadFile = File(...)):
        return service.upload_endpoint(id, side, file.file)

    @app.post('/api/assets/batch/process')
    def batch_process_assets(values: dict, idempotency_key: str | None = Header(None)):
        force = values.get('force', False)
        if type(force) is not bool:
            raise ValueError('force必须为布尔值')
        if force and not (values.get('asset_ids') or values.get('group_ids')):
            raise ValueError('强制批量更新必须先勾选视频或视频组')
        rows = batch_scope_rows(values)
        queued = values.get('queue', False)
        if type(queued) is not bool:
            raise ValueError('queue必须为布尔值')
        if queued:
            return service.asset_updates.submit(rows, force, idempotency_key, values)
        processed, failed = [], []
        for row in rows:
            try:
                if force:
                    service.process_asset(row['id'], force=True)
                else:
                    service.process_asset(row['id'])
                processed.append(row['id'])
            except Exception as exc:
                failed.append({'id': row['id'], 'error': str(exc)[:160]})
        return {'total': len(rows), 'processed': processed, 'failed': failed}

    @app.get('/api/assets/update-queue')
    def asset_update_queue(request_key: str = ''):
        return service.asset_updates.snapshot(request_key)

    @app.post('/api/assets/update-queue/control')
    def asset_update_queue_control(values: dict):
        return service.asset_updates.control(values.get('action'), values.get('job_ids'), values.get('all', False))

    @app.post('/api/assets/{id}/process')
    def process_asset(id: str):
        return service.process_asset(id)

    @app.post('/api/assets/batch/check')
    def batch_check_assets(values: dict):
        rows = batch_scope_rows(values)
        checked, failed = 0, []
        for row in rows:
            try:
                service.check_asset(row['id'])
                checked += 1
            except Exception as exc:
                failed.append({'id': row['id'], 'error': str(exc)[:160]})
        return {'total': len(rows), 'checked': checked, 'failed': failed}

    @app.post('/api/assets/batch/cache')
    def batch_cache_assets(values: dict):
        rows = batch_scope_rows(values)
        queued, skipped, failed = [], [], []
        for row in rows:
            if not needs_media_rebuild(row):
                skipped.append(row['id'])
                continue
            try:
                service.retry_media(row['id'])
                queued.append(row['id'])
            except Exception as exc:
                failed.append({'id': row['id'], 'error': str(exc)[:160]})
        return {'total': len(rows), 'queued': queued, 'skipped': skipped, 'failed': failed}

    @app.post('/api/assets/batch/enabled')
    def batch_enabled(values: dict):
        flag = values.get('enabled')
        if type(flag) is not bool:
            raise ValueError('enabled必须为布尔值')
        rows = batch_scope_rows(values)
        updated, skipped = [], []
        for row in rows:
            if bool(row.get('enabled')) == flag:
                skipped.append({'id': row['id'], 'reason': '状态已一致'})
                continue
            try:
                enabled(row['id'], {'enabled': flag})
                updated.append(row['id'])
            except Exception as exc:
                skipped.append({'id': row['id'], 'reason': str(exc)[:160]})
        return {'total': len(rows), 'updated': updated, 'skipped': skipped}

    @app.get('/api/lip-cache')
    def lip_cache_inventory():
        return {'remote': service.lip_cache.inventory(), 'bindings': service.lip_cache.snapshot()}

    @app.get('/api/lip-cache/bindings')
    def lip_cache_bindings():
        return {'items': service.lip_cache.snapshot()}

    @app.post('/api/lip-cache/reconcile')
    def reconcile_lip_cache():
        return service.lip_cache.cleanup()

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
            reason = service.enable_block_reason(db, row) if flag else ''
            if reason:
                raise ValueError(reason)
            service.db.change(row, {**row.data, 'enabled': flag})
            service.db.event(db, 'asset.enabled', {'asset_id': id, 'enabled': flag})
            return dump(row)

    @app.delete('/api/assets/{id}')
    def remove_asset(id: str):
        with service.lock, service.db.transaction() as db:
            removed = service.remove_assets(db, service.reverse_pair(db, id))
            return {'ok': True, 'removed_ids': removed}

    @app.get('/api/objects/{checksum}')
    def get_object(checksum: str):
        if len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum):
            raise ValueError('对象编号非法')
        key = 'sha256/' + checksum
        # 不暴露任意磁盘文件，只提供数据库实际引用对象；媒体请求频繁，匹配放在数据库内完成，
        # 不加载并序列化整张实体表，避免播放和缩略图被无关的大段 JSON 拖慢。
        allowed = or_(and_(Entity.kind == 'asset', Entity.status != 'removed'), Entity.kind == 'pose',
                      and_(Entity.kind == 'task', Entity.status.in_(('preparing', 'ready', 'playing'))))
        with service.db.transaction() as db:
            rows = list(db.scalars(select(Entity).where(
                allowed, cast(Entity.data, String).contains(checksum))))
            if not rows:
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
                result['events'] = service.db.events(task_id=task.id)
                metrics = dict(result['task'].get('playback_metrics', {}))
                for event in result['events']:
                    if event['kind'] == 'playback.stage':
                        metric = {k:v for k,v in event['data'].items() if k != 'recorded_at'}
                        metrics[metric['stage']+':'+str(metric['chunk_index'])] = metric
                result['task']['playback_metrics'] = metrics
                received, telemetry = service.db.runtime.latest('playback.device_state', task.id)
                if received is not None:
                    result['task'].update(player_state=telemetry.get('player_state'), player_state_received_at=received)
                result['model_calls'] = [dump(r) for r in service.db.list(db, 'model_call', task.id)]
            return result

    @app.post('/api/playback/ack')
    def ack(values: PlaybackAck):
        return service.acknowledge(values)

    @app.get('/api/live-media/{task_id}/{index}')
    def live_media(task_id: str, index: int, epoch: str, part: int | None = None):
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
            if part is not None:
                parts = chunks[index].get('lip_parts') or []
                if not 0 <= part < len(parts):
                    raise ValueError('流式口型子段不存在')
                job = parts[part]['job']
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
            rows = service.db.events(task_id=task.id, kind='playback.stage')
            metrics = {e['data']['stage']+':'+str(e['data']['chunk_index']):e['data'] for e in rows}
            metrics.update(task.data.get('playback_metrics', {}))
            if key not in metrics:
                metric = values.model_dump(exclude={'epoch', 'task_id'})
                if values.stage == 'playback.decode_startup' and 'buffer_ready_at' not in task.data:
                    service.db.change(task, {**task.data, 'buffer_ready_at': time.time()})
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
        return service.db.events(after, task_id, session_id, kind, since, until)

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

    @app.get('/api/drama/review-scheduler')
    def review_scheduler_state():
        """只读返回全局审核并发与排队快照，不查数据库。"""
        return {'ok': True, 'data': review_scheduler.snapshot()}

    static = ROOT / 'frontend-admin' / 'dist'
    if static.exists():
        app.mount('/', StaticFiles(directory=static, html=True), name='admin')
    return app
