"""单所有者业务服务；事务只覆盖状态，模型计算在事务外。"""
import copy
import hashlib
import io
import queue
import random
import tempfile
import time
import threading
from dataclasses import replace
from pathlib import Path
from sqlalchemy import select
from .database import Database, Entity, Event, Receipt, VideoGroup, dump, uid
from .video_groups import GROUP_FIELDS, shared, ensure_group, members, sync_singleton, group_key, IDLE_PURPOSES, SILENT_PURPOSES
from .schemas import Avatar, AvatarCreate, AssetEdit, PlaybackSettings
from .choreography import inspect_pools, path, plan, usable, PlanError, media_ready
from .storage import create_store
from .credentials import Vault
from .config import project_path
from .adapters import MockModels, DeepSeek, LocalLipSync, LocalTTS, PROMPT_VERSION, QWEN_VOICES, VOICE_INSTRUCTS, resample_wav
from . import media
from .speech_repair import SpeechDurationRepair, SpeechRepairError
from . import pose_matching
from .endpoint_policy import trusted_updates
from .asset_updates import AssetUpdates
from .lip_cache import LipCache, evidence as cache_evidence
from .materials import Materials
from .action_catalog import build_catalog
from .adapters import ContextBudgetError, DecisionValidationError
from .adapters import decision_messages, validate_decision, ModelRequestError
from .prompts import current as current_prompt
from .generation import PerformanceEngine, PerformanceRequest
from .runtime_media import prepare_speech, render_performance, stream_performance
from .mimo_tts import MiMoTTS, MIMO_MODELS, MIMO_VOICES, validate_endpoint, validate_voice

ACTIVE = {'running', 'pausing', 'paused', 'ending', 'faulted'}
TERMINAL = {'completed', 'failed', 'cancelled', 'skipped'}


class PostGpuCheck:
    """口型GPU任务完成后的CPU尾段标记；与媒体任务元组区分，只触发检查与对账。"""

    __slots__ = ('asset_id', 'resolution')

    def __init__(self, asset_id, resolution=None):
        self.asset_id = asset_id
        self.resolution = resolution


class Service(Materials):
    def __init__(self, config):
        self.config = config
        self.db = Database(config)
        self.store = create_store(config)
        self.vault = Vault(project_path('data/credentials'))
        self.lock = threading.RLock()
        self.mock = MockModels()
        self.simulation = config['app']['mode'] == 'simulation'
        self.test_active = False
        self.preview_active = False
        self.heartbeat = 0.0
        self.closed = False
        self.materials_ready = False
        self.suspended = False
        # 主控制循环空闲时等待此事件；有新会话、弹幕或播放确认时立即唤醒，避免空转查库。
        self.wake = threading.Event()
        # 队列等后台线程也订阅此事件，直播开始/结束时无需定时查库就能立即让路或恢复。
        self.wake_hooks = set()
        self.error_sink=lambda task_id:None
        self.workers = set()
        # 已看完LLM/语音、正在等待上一条回复完成句段规划的任务；等待队列不计入模型超时。
        self.dependency_waits = set()
        # 多条回复同时预合成语音时串行进入TTS，避免把云端并发或本地显存打满。
        self.speech_lock = threading.Lock()
        # 上传后的转码/口型缓存串行执行；MuseTalk单卡不能并发准备素材。
        self.pipeline = queue.Queue()
        # 空闲维护（取消收尾、素材更新派发、颜色待处理扫描）只在素材变化时执行。
        self.material_wake = threading.Event()
        # 口型缓存prepare是GPU长任务，移交独立单线程串行执行；CPU流水线并行处理下一条素材。
        self.gpu_pipeline = queue.Queue()
        self._gpu_working = False
        self.asset_updates = AssetUpdates(self)
        self.lip_cache = LipCache(self)
        self.pipeline_thread = threading.Thread(target=self._pipeline_loop, daemon=True)
        self.pipeline_thread.start()
        self.gpu_thread = threading.Thread(target=self._gpu_loop, daemon=True)
        self.gpu_thread.start()

    def gpu_busy(self):
        """GPU线程是否仍在执行或等待口型任务；空闲判断与清理门禁使用。"""
        return self._gpu_working or not self.gpu_pipeline.empty()

    def _pipeline_loop(self):
        while not self.closed:
            try:
                job = self.pipeline.get(timeout=2)
            except queue.Empty:
                if self.materials_ready and self.material_wake.is_set():
                    self.material_wake.clear()
                    try:
                        self.asset_updates.finish_idle_cancellations()
                        if self.asset_updates.dispatch_next():
                            continue
                        self.lip_cache.tick()
                        with self.lock, self.db.transaction() as db:
                            if not self.active(db):
                                for row in self.db.list(db, 'asset'):
                                    if (row.status != 'removed' and (row.data.get('color_pending') or row.data.get('color_media_pending'))
                                            and not row.data.get('color_building')):
                                        self.pipeline.put((row.id, row.data.get('resolution')))
                    except Exception:
                        # 持久化暂时不可用不终止素材线程，主服务诊断负责报告存储故障。
                        pass
                continue
            if job is None:
                break
            # 有素材任务就绪：处理完立即允许下一轮维护对账/派发，不依赖定时轮询。
            self.material_wake.set()
            if isinstance(job, PostGpuCheck):
                # GPU口型完成后的CPU尾段：只做检查、停止确认与对账，不再处理媒体。
                asset_id, resolution = job.asset_id, job.resolution
                try:
                    self._post_media_check(asset_id, resolution)
                except Exception as exc:
                    try:
                        if not self.asset_updates.finish_cancel(asset_id):
                            self.asset_updates.fail(asset_id, exc)
                    except Exception:
                        pass
                continue
            asset_id, resolution = job if isinstance(job, tuple) else (job, None)
            try:
                if self.asset_updates.cancelled(asset_id):
                    self.asset_updates.finish_cancel(asset_id)
                    continue
                with self.db.transaction() as db:
                    asset = db.get(Entity, asset_id)
                    if asset and asset.data.get('asset_update_cancelled'):
                        continue
                gpu_pending = self.process_media(asset_id, resolution)
                if self.asset_updates.cancelled(asset_id):
                    self.asset_updates.finish_cancel(asset_id)
                    continue
                if gpu_pending:
                    # 口型已移交GPU线程；发布后的检查由GPU完成后的尾段回流水线执行。
                    continue
                self._post_media_check(asset_id, resolution)
            except Exception as exc:
                # 单个素材失败不能终止后续队列；process_media会写失败状态。
                try:
                    if self.asset_updates.finish_cancel(asset_id):
                        continue
                    self.asset_updates.fail(asset_id, exc)
                except Exception:
                    pass

    def _gpu_loop(self):
        """口型缓存GPU单线程：一次只prepare一条素材；CPU流水线并行处理队列中下一条。"""
        while not self.closed:
            try:
                job = self.gpu_pipeline.get(timeout=2)
            except queue.Empty:
                continue
            if job is None:
                break
            asset_id, resolution, run = job
            self._gpu_working = True
            try:
                try:
                    # 已停止的任务不再空跑GPU；尚未开始的prepare在安全边界直接确认。
                    if self.asset_updates.cancelled(asset_id):
                        raise InterruptedError('用户已请求停止更新')
                    with self.db.transaction() as db:
                        row = db.get(Entity, asset_id)
                        if row and row.status != 'removed' and row.data.get('asset_update_cancelled'):
                            raise InterruptedError('更新已停止')
                    run()
                except Exception as exc:
                    try:
                        if not self.asset_updates.finish_cancel(asset_id):
                            self.asset_updates.fail(asset_id, exc)
                    except Exception:
                        pass
                else:
                    if self.asset_updates.cancelled(asset_id):
                        self.asset_updates.finish_cancel(asset_id)
                    else:
                        # 发布后的自动检查回CPU流水线；GPU线程立即取下一条口型任务。
                        self.pipeline.put(PostGpuCheck(asset_id, resolution))
            finally:
                self._gpu_working = False

    def _post_media_check(self, asset_id, resolution=None):
        """媒体就绪后的自动检查、停止确认与队列对账；直通路径与GPU尾段共用。"""
        if self.asset_updates.cancelled(asset_id):
            self.asset_updates.finish_cancel(asset_id)
            return
        self.auto_check_ready(asset_id, resolution)
        with self.db.transaction() as db:
            row = db.get(Entity, asset_id)
            pending = row and row.status != 'removed' and row.data.get('process_check_pending')
        if pending:
            self.asset_updates.checkpoint(asset_id)
            self.check_asset(asset_id)
        if self.asset_updates.cancelled(asset_id):
            self.asset_updates.finish_cancel(asset_id)
            return
        self.asset_updates.reconcile(asset_id)

    def auto_check_ready(self, id, resolution=None):
        """批次勾选自动启用时，转码与缓存全部就绪后自动检查并按结果启用。"""
        with self.lock, self.db.transaction() as db:
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or row.status == 'removed':
                return
            if row.data.get('process_force_pending'):
                return
            if resolution and row.data.get('resolution') != resolution:
                return
            batch = db.get(Entity, row.parent) if row.parent else None
            if batch is None or batch.kind != 'batch' or not batch.data.get('auto_enable'):
                return
            if row.data.get('enabled') or row.data.get('media_state') != 'ready':
                return
            if row.data.get('allow_speech') and row.data.get('lip_cache_state') not in ('ready', 'skipped'):
                return
        try:
            self.check_asset(id)
        except Exception:
            # 媒体已就绪但检查失败时保留未启用状态，用户仍可手动检查。
            pass

    def shutdown(self):
        self.closed = True
        self.pipeline.put(None)
        self.gpu_pipeline.put(None)
        if self.pipeline_thread.is_alive():
            self.pipeline_thread.join(timeout=2)
        if self.gpu_thread.is_alive():
            self.gpu_thread.join(timeout=2)
        with self.lock:
            workers = list(self.workers)
        for worker in workers:
            worker.join(timeout=1)

    def initialize(self):
        self.db.initialize_events()
        queued = []
        with self.db.transaction() as db:
            # 强制schema已迁移，启动不隐式建表。
            list(db.scalars(select(Entity).limit(1)))
            avatars = self.db.list(db, 'avatar')
            if not avatars:
                default = self.db.add(db, 'avatar', Avatar().model_dump(), id='avatar')
                avatars = [default]
                self.db.add(db, 'pose', {'name': '自然正面', 'reference': None, 'avatar_id': default.id}, id='A')
            # 单人物升级：历史素材、姿态和导入批次没有归属字段时，
            # 统一归到最早创建的数字人（即升级前的当前人物）。
            for kind in ('asset', 'pose', 'batch'):
                for row in self.db.list(db, kind):
                    if not row.data.get('avatar_id'):
                        self.db.change(row, {**row.data, 'avatar_id': avatars[0].id})
            if not db.get(Entity, 'llm'):
                for kind in ('llm', 'tts', 'lip_sync'):
                    self.db.add(db, 'service', {'provider': 'mock' if self.simulation else self.config['models'][kind]['provider'],
                                              'endpoint': '', 'model': '', 'key_ref': None, 'checked': False,
                                              'summary': '未检查', 'checked_at': None}, id=kind)
            if not db.get(Entity, 'playback_settings'):
                self.db.add(db, 'settings', PlaybackSettings(
                    fit_speed_max=self.config['choreography'].get('fit_speed_max', 1.3)).model_dump(),
                             id='playback_settings')
            for session in self.db.list(db, 'session'):
                if session.status in ACTIVE:
                    self.db.change(session, {**session.data, 'ended_at': time.time(), 'error': '控制服务重启，未自动重播'}, 'ended')
            for task in self.db.list(db, 'task'):
                if task.status not in TERMINAL:
                    self.db.change(task, {**task.data, 'error': '重启异常终止', 'ended_at': time.time()}, 'failed')
                    message=db.get(Entity,task.data.get('message_id')) if task.data.get('message_id') else None
                    if message and message.kind=='message':self.db.change(message,status='failed')
            for message in self.db.list(db, 'message'):
                if message.status == 'candidate':
                    self.db.change(message, status='cancelled')
            if not self.simulation:
                # 旧素材首次升级时补转码/缓存；模拟模式不触发真实模型。
                avatar_resolution = {a.id: a.data.get('render_resolution', '1080p')
                                     for a in self.db.list(db, 'avatar')}
                variant_fields = ('proxy', 'width', 'height', 'fps', 'duration', 'frame_count',
                                  'media_state', 'media_error', 'lip_cache_state', 'lip_cache_key',
                                  'lip_cache_error', 'lip_cache_frames', 'lip_cache_fps',
                                  'lip_cache_seconds', 'lip_cache_service_version',
                                  'lip_cache_cached', 'lip_cache_rebuilt', 'lip_cache_generation')
                for asset in self.db.list(db, 'asset'):
                    if asset.status == 'removed' or not (asset.data.get('object') or asset.data.get('reverse_job')):
                        continue
                    owner = asset.data.get('avatar_id') or avatars[0].id
                    resolution = asset.data.get('resolution') or avatar_resolution.get(owner, '1080p')
                    variants = dict(asset.data.get('variants') or {})
                    if (asset.data.get('proxy') and asset.data.get('media_state') == 'ready'
                            and resolution not in variants):
                        variants[resolution] = {k: asset.data.get(k) for k in variant_fields}
                    data = {**asset.data, 'resolution': resolution, 'variants': variants}
                    state = asset.data.get('media_state')
                    if (data.get('restore_enabled') and state == 'ready'
                            and (not asset.data.get('allow_speech')
                                 or data.get('lip_cache_state') in ('ready', 'skipped'))):
                        data['enabled'] = True
                        data.pop('restore_enabled', None)
                    if not state or state in ('queued', 'transcoding', 'caching'):
                        data.update(media_state='queued', media_error=None,
                                    lip_cache_state='pending' if asset.data.get('allow_speech') else 'skipped',
                                    lip_cache_error=None)
                        queued.append((asset.id, resolution))
                        self.db.event(db, 'asset.media_queued', {'asset_id': asset.id,
                                                                 'resolution': resolution})
                    if data != asset.data:
                        self.db.change(asset, data)
        for job in queued:
            self.pipeline.put(job)
        with self.lock, self.db.transaction() as db:
            for row in self.db.list(db, 'asset'):
                if row.data.get('color_building'):
                    self.db.change(row, {**row.data, 'color_building': False, 'color_pending': True})
        self.asset_updates.initialize()
        self.materials_ready = True

    def active(self, db):
        return next((s for s in self.db.list(db, 'session') if s.status in ACTIVE), None)

    @staticmethod
    def queued(data):
        """返回等待播放的任务编号；兼容只有next的旧会话数据。"""
        queue = data.get('queue')
        if queue is None:
            queue = [data['next']] if data.get('next') else []
        return list(queue)

    @staticmethod
    def set_queue(data, queue):
        """同步等待队列与next别名，保持旧接口和界面字段可用。"""
        data['queue'] = list(queue)
        data['next'] = queue[0] if queue else None

    def drop_queued(self, db, session_row, task_id):
        """任务跳过/失败后从等待队列移除，后续任务仍按顺序前进。"""
        data = session_row.data.copy()
        self.set_queue(data, [id for id in self.queued(data) if id != task_id])
        self.db.change(session_row, data)

    def unlocked(self, db):
        if self.active(db):
            raise ValueError('请结束会话后修改')

    def avatars(self, db):
        return self.db.list(db, 'avatar')

    def avatar(self, db, avatar_id=None):
        """按显式编号取数字人；未指定时优先活动会话，其次最早创建的默认数字人。"""
        if avatar_id:
            row = db.get(Entity, avatar_id)
            if row is None or row.kind != 'avatar':
                raise ValueError('数字人不存在')
            return row
        session = self.active(db)
        if session and session.data.get('avatar_id'):
            row = db.get(Entity, session.data['avatar_id'])
            if row is not None and row.kind == 'avatar':
                return row
        rows = self.db.list(db, 'avatar')
        if not rows:
            raise ValueError('请先新建数字人')
        return rows[0]

    def create_avatar(self, values):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            name = AvatarCreate.model_validate(values).name
            if any(row.data.get('name') == name for row in self.db.list(db, 'avatar')):
                raise ValueError('数字人名称不能重复')
            tts = db.get(Entity, 'tts')
            data = Avatar(name=name, voice_service_version=tts.version if tts else 1).model_dump()
            row = self.db.add(db, 'avatar', data, id='avatar-' + uid()[:12])
            # 新数字人有自己的姿态命名空间，避免与其他人物的 A 状态混用。
            self.db.add(db, 'pose', {'name': '自然正面', 'reference': None, 'avatar_id': row.id},
                        id='P' + uid()[:12])
            self.db.event(db, 'avatar.created', {'avatar_id': row.id, 'name': name})
            return dump(row)

    def delete_avatar(self, id):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = self.avatar(db, id)
            if len(self.db.list(db, 'avatar')) <= 1:
                raise ValueError('至少保留一个数字人')
            # 只移除平台引用和派生数据，原始视频与历史任务快照保留。
            for asset in self.db.list(db, 'asset'):
                if self.owner_id(db, asset.data) == id and asset.status != 'removed':
                    self.db.change(asset, {**asset.data, 'enabled': False}, 'removed')
            for chain in self.db.list(db, 'video_chain'):
                if chain.data.get('avatar_id') == id and chain.status != 'removed':
                    self.db.change(chain, status='removed')
            for pose in self.db.list(db, 'pose'):
                if self.owner_id(db, pose.data) == id:
                    db.delete(pose)
            for image in self.db.list(db, 'avatar_image', id):
                db.delete(image)
            self.db.event(db, 'avatar.deleted', {'avatar_id': id, 'name': row.data.get('name', '')})
            db.delete(row)
            return {'ok': True}

    def playback_settings(self, db):
        row = db.get(Entity, 'playback_settings')
        if row is None:
            return PlaybackSettings(fit_speed_max=self.config['choreography'].get('fit_speed_max', 1.3)).model_dump()
        try:
            return PlaybackSettings.model_validate(row.data).model_dump()
        except Exception:
            return PlaybackSettings(fit_speed_max=self.config['choreography'].get('fit_speed_max', 1.3)).model_dump()

    def save_playback_settings(self, values):
        data = PlaybackSettings.model_validate(values).model_dump()
        with self.lock, self.db.transaction() as db:
            row = db.get(Entity, 'playback_settings')
            if row is None:
                row = self.db.add(db, 'settings', data, id='playback_settings')
            else:
                self.db.change(row, data)
            self.db.event(db, 'playback_settings.saved', data)
            return dump(row)

    def owner_id(self, db, data):
        """历史或直接写入的数据缺少归属时归到默认（最早创建）数字人。"""
        return data.get('avatar_id') or self.db.list(db, 'avatar')[0].id

    @staticmethod
    def asset_code(id):
        """内部英文编码：与中文显示名解耦，供日志、记录和跨系统引用。"""
        return 'VID-' + hashlib.sha256(str(id).encode('utf-8')).hexdigest()[:12].upper()

    @staticmethod
    def needs_color_review(item):
        """本片校准失败才需人工处理，参考图之间的诊断提示不撤销已通过结果。"""
        if (item.get('color_review') or {}).get('applied'):
            return False
        if any(item.get(key) for key in ('color_pending', 'color_building', 'color_media_pending')):
            return False
        report = item.get('color_analysis') or {}
        step = (item.get('media_steps') or {}).get('white_balance') or {}
        if step.get('state') in ('review', 'failed'):
            return True
        if report.get('state') in ('applied', 'unchanged'):
            return False
        if report.get('state') in ('review', 'failed', 'waiting_reference'):
            return True
        if report.get('state') in ('queued', 'analyzing', 'matched'):
            return False
        return bool(report.get('warnings'))

    @staticmethod
    def public_asset(item):
        """列表只暴露变体摘要，避免多分辨率代理对象把响应放大。"""
        variants = item.pop('variants', None) or {}
        item['variant_states'] = {
            key: {'media_state': value.get('media_state'), 'lip_cache_state': value.get('lip_cache_state'),
                  'width': value.get('width'), 'height': value.get('height')}
            for key, value in variants.items()
        }
        item['color_needs_review'] = Service.needs_color_review(item)
        return item

    def assets(self, db, avatar_id=None):
        avatar_id = self.avatar(db, avatar_id).id
        default_id = self.db.list(db, 'avatar')[0].id
        selected_scene = self.scene_id(db, avatar_id)
        from .reversing import relations, eligibility
        all_assets = self.db.list(db, 'asset')
        reverse_relations = relations(all_assets)
        result = []
        for row in all_assets:
            if (row.status == 'removed' or (row.data.get('avatar_id') or default_id) != avatar_id
                    or row.data.get('scene_id', '') != selected_scene):
                continue
            item = dump(row)
            item['enable_block_reason'] = self.enable_block_reason(db, row)
            group = db.get(VideoGroup, row.group_id) if row.group_id else None
            if group:
                common = shared(group.data)
                if 'description' not in group.data:
                    common['description'] = item.get('description', '')
                item = {**item, **common}
                item['group_name'] = group.name
                item['group_description'] = common['description']
            else:
                item['group_name'] = None
                item['group_description'] = item.get('description', '')
            item['chain_only'] = bool(item.get('chain_only') or any(
                (db.get(Entity, item.get(side)) is not None and db.get(Entity, item.get(side)).data.get('chain_only'))
                for side in ('start', 'end') if item.get(side)))
            item.setdefault('code', self.asset_code(row.id))
            item.update(eligibility(row, reverse_relations))
            result.append(self.public_asset(item))
        return result

    def auto_pools(self, db, avatar, exclude=None):
        """自动候选：待机=已启用的待机/待机呼吸/衔接素材，说话=已启用且允许说话的素材。"""
        excluded = {exclude} if isinstance(exclude, str) else set(exclude or ())
        assets = [a for a in self.assets(db, avatar.id) if a['id'] not in excluded]
        idle = [a['id'] for a in usable(assets) if a.get('purpose') in IDLE_PURPOSES]
        speaking = [a['id'] for a in usable(assets, True)]
        return idle, speaking

    def reverse_pair(self, db, asset_id):
        """返回应一起移除的正反视频：自身、来源正向及该正向的全部存续反向成员。"""
        rows = self.db.list(db, 'asset')
        live = {row.id: row for row in rows if row.status != 'removed'}
        row = live.get(asset_id)
        if row is None:
            return set()
        ids = {asset_id}
        source_id = (row.data.get('reverse_job') or {}).get('source_asset_id')
        if source_id in live:
            ids.add(source_id)
        linked = live.get(row.data.get('reverse_asset_id'))
        if linked is not None and (linked.data.get('reverse_job') or {}).get('source_asset_id') in (None, '', asset_id):
            ids.add(linked.id)
        for source_id in list(ids):
            for other in live.values():
                if (other.data.get('reverse_job') or {}).get('source_asset_id') == source_id:
                    ids.add(other.id)
        return ids

    def remove_assets(self, db, asset_ids):
        """移除视频及其正反成员；仍会破坏兜底回路或会话未结束时整批拒绝。"""
        ids = list(dict.fromkeys(asset_ids))
        rows = [db.get(Entity, id) for id in ids]
        live = [row for row in rows if row is not None and row.kind == 'asset' and row.status != 'removed']
        if not live:
            raise ValueError('素材不存在')
        self.unlocked(db)
        by_avatar = {}
        for row in live:
            by_avatar.setdefault(self.owner_id(db, row.data), []).append(row.id)
        for avatar_id, current_ids in by_avatar.items():
            avatar = self.avatar(db, avatar_id)
            previous = self.auto_pools(db, avatar)
            used = any(id in previous[0] + previous[1] for id in current_ids)
            remaining = [a for a in self.assets(db, avatar.id) if a['id'] not in current_ids]
            idle, speaking = self.auto_pools(db, avatar, exclude=current_ids)
            if used:
                from .choreography import inspect_pools
                result = inspect_pools(remaining, idle, speaking)
                if not result['ok']:
                    raise ValueError('移除会破坏兜底回路，请先补充或调整素材')
            data = avatar.data.copy()
            data['idle_pool'], data['speaking_pool'] = idle, speaking
            self.db.change(avatar, data)
        for row in live:
            self.db.change(row, {**row.data, 'enabled': False}, 'removed')
            self.db.event(db, 'asset.removed', {'asset_id': row.id})
        return [row.id for row in live]

    def _group_data(self, db, group):
        data = shared(group.data)
        if 'description' not in group.data:
            existing = members(db, group.id)
            data['description'] = existing[0].data.get('description', '') if existing else ''
        return data

    def _group_dict(self, db, group):
        data = self._group_data(db, group)
        return {'id': group.id, 'avatar_id': group.avatar_id, 'name': group.name, 'version': group.version,
                **data, 'member_count': len(members(db, group.id))}

    def video_groups(self, db, avatar_id=None):
        owner = self.avatar(db, avatar_id).id
        selected_scene = self.scene_id(db, owner)
        rows = list(db.scalars(select(VideoGroup).where(VideoGroup.avatar_id == owner)
                              .order_by(VideoGroup.created, VideoGroup.id)))
        return [self._group_dict(db, g) for g in rows if g.data.get('scene_id', '') == selected_scene]

    def _apply_group(self, db, group, common):
        if shared(group.data) != common:
            for asset in members(db, group.id):
                data = {**asset.data, **common, 'confirmed': False, 'enabled': False, 'lip_ready': False,
                        'overrides': sorted(set(asset.data.get('overrides', [])) | set(GROUP_FIELDS))}
                data['endpoint_recognition'] = None
                if any(asset.data.get(k) != common.get(k) for k in ('start', 'end', 'scene_id')):
                    data['endpoint_confirmation_invalidated'] = True
                if common['start'] != common['end']:
                    data.update(allow_self_loop=False, natural_loop_confirmed=False)
                self.db.change(asset, data, 'incomplete')
                if self.color_request(db, asset):
                    self.pipeline.put((asset.id, asset.data.get('resolution')))
            group.data = common
            group.version, group.updated = group.version + 1, time.time()

    def _group_common(self, db, owner, base, fields):
        common = shared({**base, **{k: fields[k] for k in GROUP_FIELDS if k in fields}})
        checked = AssetEdit(name='视频组', **common).model_dump()
        common = shared(checked)
        common['scene_id'] = base.get('scene_id', self.scene_id(db, owner)) or ''
        for side in ('start', 'end'):
            pose = db.get(Entity, common[side]) if common[side] else None
            if common[side] and (pose is None or pose.kind != 'pose' or self.owner_id(db, pose.data) != owner):
                raise ValueError('组首尾姿态必须属于当前数字人')
            if pose and pose.data.get('chain_only') and not common['chain_only']:
                raise ValueError('引用视频链专用关键帧的组也必须设为视频链专用')
            if pose and pose.data.get('scene_id', '') != common['scene_id']:
                raise ValueError('组首尾姿态必须属于同一场景')
        return common

    def save_video_group(self, values, group_id=None):
        if set(values) - {'name', 'avatar_id', 'scene_id', *GROUP_FIELDS}:
            raise ValueError('视频组字段非法')
        name = str(values.get('name') or '').strip()
        if not 1 <= len(name) <= 50:
            raise ValueError('视频组名称须为1～50字')
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            owner = self.avatar(db, values.get('avatar_id')).id
            group = db.get(VideoGroup, group_id) if group_id else None
            if group_id and (group is None or group.avatar_id != owner):
                raise ValueError('视频组不存在或不属于当前数字人')
            common = self._group_common(db, owner, group.data if group else {}, values)
            if group is None:
                group = VideoGroup(avatar_id=owner, name=name, data=common)
                db.add(group)
                db.flush()
            else:
                group.name = name
                self._apply_group(db, group, common)
            self.db.event(db, 'video_group.saved', {'group_id': group.id, 'avatar_id': owner})
            return self._group_dict(db, group)

    def batch_save_video_groups(self, values):
        ids = values.get('ids') or []
        fields = values.get('fields') or {}
        if not isinstance(ids, list) or not ids:
            raise ValueError('请选择至少一个视频组')
        if set(fields) - set(GROUP_FIELDS):
            raise ValueError('批量修改字段非法')
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            owner = self.avatar(db, values.get('avatar_id')).id
            groups = []
            for id in ids:
                group = db.get(VideoGroup, id)
                if group is None or group.avatar_id != owner:
                    raise ValueError('视频组不存在或不属于当前数字人')
                if group.data.get('scene_id', '') != self.scene_id(db, owner):
                    raise ValueError('批量修改视频组必须属于当前场景')
                groups.append(group)
            common = self._group_common(db, owner, groups[0].data, fields)
            for group in groups:
                self._apply_group(db, group, common)
            self.db.event(db, 'video_group.batch_saved', {'group_ids': [g.id for g in groups],
                                                          'avatar_id': owner})
            return [self._group_dict(db, g) for g in groups]

    def assign_video_group(self, asset_id, group_id=None):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            asset = db.get(Entity, asset_id)
            if asset is None or asset.kind != 'asset' or asset.status == 'removed':
                raise ValueError('素材不存在')
            owner = self.owner_id(db, asset.data)
            if group_id:
                group = db.get(VideoGroup, group_id)
                if group is None or group.avatar_id != owner:
                    raise ValueError('视频组不存在或不属于当前数字人')
                if group.data.get('scene_id', '') != asset.data.get('scene_id', ''):
                    raise ValueError('不同场景的视频不能归到同组')
                others = [a for a in members(db, group.id) if a.id != asset_id]
                if others and shared(asset.data) != shared(group.data):
                    raise ValueError('组内用途、动作、情绪、首尾姿态和允许说话必须一致，请先统一编排字段')
                if not others:
                    group.data = shared(asset.data)
                    group.version, group.updated = group.version + 1, time.time()
            else:
                group = VideoGroup(avatar_id=owner, name=(asset.data.get('name') or asset_id)[:50],
                                   data=shared(asset.data))
                db.add(group)
                db.flush()
            asset.group_id = group.id
            self.db.change(asset)
            self.db.event(db, 'video_group.member_moved', {'asset_id': asset_id, 'group_id': group.id})
            return dump(asset)

    def save_avatar(self, values, avatar_id=None):
        with self.lock, self.db.transaction() as db:
            row = self.avatar(db, avatar_id)
            values = Avatar.model_validate({**values, 'scene_id': values.get('scene_id', row.data.get('scene_id', ''))}).model_dump()
            self.validate_scene(db, values['scene_id'], row.id)
            if values['scene_id'] != row.data.get('scene_id', ''):
                raise ValueError('请使用场景切换入口，避免覆盖其他场景的初始待机设置')
            session = self.active(db)
            def changed(key):
                default = '1080p' if key == 'render_resolution' else ''
                return (values.get(key) or default) != (row.data.get(key) or default)
            if session and session.data.get('avatar_id') == row.id and any(
                    changed(k) for k in ('name', 'initial_idle', 'render_resolution', 'scene_id')):
                raise ValueError('会话期间名称、初始待机动作及统一分辨率只读')
            tts = db.get(Entity, 'tts')
            if (values['voice'] or tts.data['provider'] == 'mimo_tts') and values['voice_service_version'] != tts.version:
                raise ValueError('TTS配置已变化，请重新选择音色')
            if tts.data['provider'] == 'mimo_tts':
                validate_voice(tts.data['model'], values['voice_mode'], values['voice'], values['voice_params'])
            if values.get('initial_idle'):
                candidates = [a for a in usable(self.assets(db, row.id))
                              if (a['id'] == values['initial_idle'] or group_key(a) == values['initial_idle'])
                              and a.get('purpose') in IDLE_PURPOSES]
                if not candidates:
                    raise ValueError('初始待机动作必须是已启用、媒体就绪的待机、待机呼吸或衔接素材')
            # 池成员不再由后台手动维护，保存时按当前素材自动生成。
            values['idle_pool'], values['speaking_pool'] = self.auto_pools(db, row)
            if 'legacy_scene' in row.data:
                values['legacy_scene'] = row.data['legacy_scene']
            if values['scene_id']:
                scene = db.get(Entity, values['scene_id'])
                if scene.data.get('initial_idle', '') != values.get('initial_idle', ''):
                    self.db.change(scene, {**scene.data, 'initial_idle': values.get('initial_idle', '')})
            else:
                values['legacy_scene'] = {**values.get('legacy_scene', {}), 'initial_idle': values.get('initial_idle', '')}
            self.db.add(db, 'config_version', {'config_version': row.version + 1, **values}, parent=row.id)
            self.db.change(row, values)
            self.db.event(db, 'avatar.saved', {'config_version': row.version, 'avatar_id': row.id,
                                               'initial_idle': values.get('initial_idle', '')})
            return dump(row)

    def check_library(self, db, avatar_id=None):
        avatar = self.avatar(db, avatar_id)
        idle, speaking = self.auto_pools(db, avatar)
        return inspect_pools(self.assets(db, avatar.id), idle, speaking)

    def start_blockers(self, db):
        """与创建会话共用操作冲突，不把素材风险升级为开播门槛。"""
        errors = []
        if self.test_active:
            errors.append('请先退出编排测试')
        if self.preview_active:
            errors.append('请先结束音色试听')
        if self.active(db):
            errors.append('已有活动会话，请先结束当前会话')
        from .drama.queue import drama_active
        if drama_active(db):
            errors.append('短剧正在生成或导出，请先结束或取消短剧任务')
        return errors

    def readiness(self, db, avatar_id=None):
        avatar = self.avatar(db, avatar_id)
        errors = []
        if not all(avatar.data[k] for k in ('name', 'persona')):
            errors.append('请填写名称和人设')
        if avatar.data['voice'] and self.simulation and avatar.data.get('voice_mode', 'preset') == 'preset' and avatar.data['voice'] not in self.mock.capabilities['voices']:
            errors.append('请选择当前模拟服务支持的音色')
        for id in ('llm', 'tts', 'lip_sync'):
            s = db.get(Entity, id)
            if not s.data['checked']:
                errors.append(id + ' 服务未检查或最近检查未通过，调用时可能失败')
            if self.simulation and s.data['provider'] != 'mock':
                errors.append('模拟模式只使用明确的mock服务')
        if (avatar.data['voice'] or avatar.data.get('voice_mode') == 'design') and avatar.data['voice_service_version'] != db.get(Entity, 'tts').version:
            errors.append('服务变化后须重新选择音色')
        # 重新核对本地/远程对象存在，不沿用失效检查。
        default_id = self.db.list(db, 'avatar')[0].id
        for a in self.db.list(db, 'asset'):
            if (a.data.get('avatar_id') or default_id) == avatar.id and a.data.get('enabled'):
                try:
                    self.store.stat(a.data['object']['key'])
                    if a.data.get('proxy'):
                        self.store.stat(a.data['proxy']['key'])
                except Exception:
                    self.db.change(a, {**a.data, 'error': '源文件缺失', 'lip_ready': False}, 'unavailable')
        library = self.check_library(db, avatar.id)
        errors.extend(library['errors'])
        blockers = self.start_blockers(db)
        return {'ok': not blockers and not errors and not library['warnings'], 'can_start': not blockers,
                'errors': blockers, 'warnings': errors, 'library': library, 'simulation': self.simulation}

    def check_service(self, id):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'service':
                raise ValueError('服务不存在')
            info, version = copy.deepcopy(row.data), row.version
        if info['provider'] == 'mock' and self.simulation:
            ok, summary = True, '模拟服务可用；不代表真实模型就绪'
        elif info['provider'] == 'deepseek' and id == 'llm':
            try:
                model = DeepSeek(info['endpoint'], info['model'], self.vault.get(info['key_ref']))
                model.decide('你好', {'persona': '简短回答', 'memory_rounds': 0}, [])
                ok, summary = True, '结构化非思考请求通过'
            except Exception:
                ok, summary = False, '请求失败，请检查地址、模型和凭据'
        elif info['provider'] == 'musetalk' and id == 'lip_sync':
            try:
                key = self.vault.get(info['key_ref']) if info.get('key_ref') else None
                result = LocalLipSync(info['endpoint'], key).check()
                ok, summary = result['ok'], result['summary']
            except Exception:
                ok, summary = False, '本地对口型服务不可达，请确认已在 8770 端口启动'
        elif info['provider'] == 'mimo_tts' and id == 'tts':
            try:
                result = self.tts_client(info).check()
                ok, summary = result['ok'], result['summary']
            except ValueError as exc:
                ok, summary = False, str(exc)
            except Exception:
                ok, summary = False, 'MiMo检查失败，请核对模型、密钥和网络'
        elif info['provider'] == 'qwen3_tts' and id == 'tts':
            try:
                key = self.vault.get(info['key_ref']) if info.get('key_ref') else None
                result = LocalTTS(info['endpoint'], key).check()
                ok, summary = result['ok'], result['summary']
            except Exception:
                ok, summary = False, '本地TTS服务不可达，请确认已在 8771 端口启动'
        else:
            ok, summary = False, '真实本地适配尚未完成部署验收，不可开始会话'
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row.version != version:
                raise ValueError('检查期间配置变化，请重新检查')
            row.data = {**row.data, 'checked': ok, 'summary': summary, 'checked_at': time.time()}
            self.db.event(db, 'service.checked', {'service': id, 'ok': ok})
            return dump(row)

    def save_service(self, id, values):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'service':
                raise ValueError('服务不存在')
            if values.gfpgan is not None and id != 'lip_sync':
                raise ValueError('GFPGAN仅适用于本地口型服务')
            if values.render_fps is not None and id != 'lip_sync':
                raise ValueError('口型渲染帧率仅适用于本地口型服务')
            allowed = {'llm': {'mock', 'deepseek'}, 'tts': {'mock', 'qwen3_tts', 'mimo_tts'}, 'lip_sync': {'mock', 'musetalk'}}
            if values.provider not in allowed[id] or (values.provider == 'mock' and not self.simulation):
                raise ValueError('该适配器尚未实现或当前模式不支持')
            if values.provider in ('musetalk', 'qwen3_tts'):
                from urllib.parse import urlparse
                url = urlparse(values.endpoint)
                if url.scheme not in ('http', 'https') or not url.hostname:
                    raise ValueError('请填写有效的本地服务地址，例如 http://127.0.0.1:8770')
            elif values.provider != 'mock':
                from urllib.parse import urlparse
                url = urlparse(values.endpoint)
                if url.scheme != 'https' or not url.hostname or not values.model:
                    raise ValueError('第三方服务要求有效HTTPS地址及模型名')
            if values.provider == 'mimo_tts':
                validate_endpoint(values.endpoint, values.model)
            ref = row.data.get('key_ref') if row.data['provider'] == values.provider else None
            if values.clear_key:
                ref = None
            elif values.api_key:
                ref = self.vault.put(values.api_key)
            data = {'provider': values.provider, 'endpoint': values.endpoint, 'model': values.model,
                    'key_ref': ref, 'checked': False, 'summary': '未检查', 'checked_at': None}
            if id == 'lip_sync':
                data['gfpgan'] = values.gfpgan if values.gfpgan is not None else row.data.get('gfpgan', False)
                data['render_fps'] = (values.render_fps if values.render_fps is not None
                                      else row.data.get('render_fps', 25))
            self.db.change(row, data)
            self.db.event(db, 'service.saved', {'service': id, 'version': row.version})
            return self.public_service(row)

    @staticmethod
    def public_service(row):
        result = dump(row)
        result['has_key'] = bool(result.pop('key_ref', None))
        if row.id == 'lip_sync':
            result.setdefault('gfpgan', False)
            result.setdefault('render_fps', 25)
        return result

    def voice_catalog(self, db):
        """音色来源与抽卡参数；CustomVoice抽的是表演，不是全新音色身份。"""
        info = db.get(Entity, 'tts').data
        if info['provider'] == 'mimo_tts':
            design = info['model'] == MIMO_MODELS[1]
            return {'provider': 'mimo_tts', 'model': info['model'], 'modes': ['design' if design else 'preset'],
                    'default_voice': '' if design else '冰糖',
                    'preset': {'source': 'mimo_tts', 'items': [] if design else MIMO_VOICES},
                    'design': {'available': design, 'parameters': {},
                               'note': '填写音色描述；不使用本地TTS抽卡参数'}}
        voices = ([{'id': '模拟音色', 'name': '模拟音色', 'description': '测试音，不是真人声', 'language': '中文'}]
                  if self.simulation else [dict(item) for item in QWEN_VOICES])
        return {'modes': ['preset', 'design'],
                'preset': {'source': 'mock' if self.simulation else info['provider'], 'items': voices},
                'design': {'parameters': {'voice': [item['id'] for item in voices],
                                          'gender': ['female', 'male'], 'age': ['young', 'middle'],
                                          'language': ['Auto', 'Chinese', 'English', 'Japanese', 'Korean'],
                                          'instruct': VOICE_INSTRUCTS, 'seed': [0, 2 ** 31 - 1],
                                          'temperature': [0.7, 1.3], 'top_k': [20, 80], 'top_p': [0.85, 1.0]},
                           'available': info['provider'] == 'qwen3_tts',
                           'note': 'CustomVoice抽的是表演（语气/节奏/细节），不是全新音色身份；全新音色需VoiceDesign模型'}}

    def roll_voice(self, values=None):
        """随机生成一组TTS参数；同seed可复现同一次抽卡。"""
        with self.db.transaction() as db:
            if db.get(Entity, 'tts').data['provider'] == 'mimo_tts':
                raise ValueError('MiMo请选预置音色或填写音色描述，不使用本地抽卡')
        seed = values.seed if values and values.seed is not None else random.SystemRandom().randrange(2 ** 31)
        rng = random.Random(seed)
        item = (None if self.simulation else rng.choice(QWEN_VOICES))
        params = {'voice': (item['id'] if item else '模拟音色'),
                  'gender': (item.get('gender', '') if item else ''),
                  'age': (item.get('age', '') if item else ''),
                  'accent': (item.get('accent', '') if item else ''),
                  'language': 'Chinese', 'instruct': rng.choice(VOICE_INSTRUCTS), 'seed': seed,
                  'temperature': round(rng.uniform(0.7, 1.3), 2), 'top_k': rng.randint(20, 80),
                  'top_p': round(rng.uniform(0.85, 1.0), 2), 'do_sample': True}
        return {'seed': seed, 'mode': 'design', 'params': params, 'instruct': params['instruct']}

    def design_client(self, db):
        info = db.get(Entity, 'tts').data
        return self.tts_client(info)

    def tts_client(self, info):
        key = self.vault.get(info['key_ref']) if info.get('key_ref') else None
        if info['provider'] == 'mimo_tts':
            return MiMoTTS(info['endpoint'], info['model'], key)
        if info['provider'] == 'qwen3_tts':
            return LocalTTS(info['endpoint'], key)
        return None

    def preview_design(self, client, text, params):
        """按抽卡参数试听，返回(音频, 服务实际使用的音色标签)。"""
        if getattr(client, 'provider', None) == 'mimo_tts':
            validate_voice(client.model, 'design', '', params)
            return client.synthesize(text, description=params.get('description'), instruct=params.get('instruct'))[0], {}
        if client is not None:
            data, headers = client.synthesize(
                text, voice=params.get('voice') or None, gender=params.get('gender') or None,
                age=params.get('age') or None, language=params.get('language') or 'Auto',
                instruct=params.get('instruct') or None, seed=params.get('seed'),
                temperature=params.get('temperature'), top_k=params.get('top_k'),
                top_p=params.get('top_p'), repetition_penalty=params.get('repetition_penalty'),
                do_sample=params.get('do_sample'))
            meta = {'voice': headers.get('X-Voice'), 'voice_gender': headers.get('X-Voice-Gender'),
                    'voice_age': headers.get('X-Voice-Age'), 'voice_accent': headers.get('X-Voice-Accent'),
                    'seed': headers.get('X-Seed'), 'audio_seconds': headers.get('X-Audio-Seconds'),
                    'rtf': headers.get('X-RTF')}
            return resample_wav(data, 48000), {key: value for key, value in meta.items() if value}
        if not self.simulation:
            raise ValueError('真实TTS服务未配置，无法试听')
        wav, _ = self.mock.speech(text, '设计音色', '平静')
        return wav, {}

    def import_item(self, batch_id, item_id, stream, filename):
        with self.lock:
            with self.db.transaction() as db:
                self.unlocked(db)
                batch = db.get(Entity, batch_id)
                if batch is None or batch.kind != 'batch':
                    raise ValueError('批次不存在')
                old = db.get(Entity, item_id)
                if old and old.parent != batch_id:
                    raise ValueError('上传编号不属于该批次')
                if old and old.status != 'failed':
                    return dump(old)
                if not old and len([a for a in self.db.list(db, 'asset', batch_id)
                                    if not a.data.get('reverse_job')]) >= self.config['imports']['max_batch_files']:
                    raise ValueError('批次文件数超限')
                avatar_id = batch.data.get('avatar_id') or self.avatar(db).id
                owner = db.get(Entity, avatar_id)
                render_resolution = owner.data.get('render_resolution', '1080p') if owner and owner.kind == 'avatar' else '1080p'
                defaults = batch.data.get('defaults', {})
                target_group_id = batch.data.get('group_id')
                target_group = db.get(VideoGroup, target_group_id) if target_group_id else None
                if target_group_id:
                    if target_group is None or target_group.avatar_id != avatar_id:
                        raise ValueError('上传视频组不存在或不属于当前数字人')
                    target_shared = shared(target_group.data)
                    if 'description' not in target_group.data:
                        existing = members(db, target_group.id)
                        target_shared['description'] = (existing[0].data.get('description', '')
                                                        if existing else defaults.get('description', ''))
                    defaults = {**defaults, **target_shared}
                # 批量选择的起/终姿态参考图直接作为本批素材的首/尾帧。
                references = {}
                for side in ('start', 'end'):
                    pose = db.get(Entity, defaults.get(side)) if defaults.get(side) else None
                    references[side] = pose.data.get('reference') if pose and pose.kind == 'pose' else None
                if batch.data.get('comfy_job_id'):
                    references = copy.deepcopy(batch.data['generation_reference_snapshots'])
            purpose = defaults.get('purpose', 'interaction')
            values = AssetEdit(name=filename.rsplit('.', 1)[0][:50], purpose=purpose,
                               allow_speech=purpose not in SILENT_PURPOSES).model_dump()
            for field in ('category','emotions','start','end','allow_speech','description'):
                if field in defaults:values[field]=defaults[field]
            values.pop('manual_overrides',None)
            values['avatar_id'] = avatar_id
            values['scene_id'] = defaults.get('scene_id', batch.data.get('scene_id', ''))
            queued = False
            try:
                if Path(filename).suffix.lower() not in media.VIDEO_SUFFIXES:
                    raise ValueError('不支持的视频格式：' + Path(filename).suffix.lower())
                obj = self.store.put(stream, self.config['imports']['max_file_mb'] * 1024**2)
                source_metadata = media.probe(self.store.path(obj['key']))
                if not source_metadata.get('has_audio_track', True):
                    values.update(has_original_audio=False, original_audio_types=[],
                                  original_audio_description='原片无音轨', original_audio_source='no_track')
                # 上传不触发识别；优先用批量参考图，实际端点可在单条检查时提取。
                data = {**values, 'code': self.asset_code(item_id), 'resolution': render_resolution,
                        'variants': {}, **source_metadata,
                        'source_fps': source_metadata['fps'],
                        'source_width': source_metadata['width'],
                        'source_height': source_metadata['height'],
                        'source_frame_count': source_metadata['frame_count'],
                        'original_duration': source_metadata['duration'],
                        'trim_end': source_metadata['duration'], 'object': obj, 'proxy': None,
                        'media_state': 'queued', 'media_error': None,
                        'lip_cache_state': 'pending' if values['allow_speech'] else 'skipped',
                        'lip_cache_key': None, 'lip_cache_error': None, 'lip_cache_frames': None,
                        'lip_cache_fps': None, 'lip_cache_seconds': None, 'lip_cache_service_version': None,
                        'head': references['start'], 'tail': references['end'],
                        'endpoint_source': 'batch_pose' if references['start'] or references['end'] else None,
                        'enabled': False, 'lip_ready': False,
                        'simulation': self.simulation, 'filename': filename, 'overrides': []}
                data.update(trusted_updates(data, batch.data))
                status = 'incomplete'
                queued = True
            except Exception as exc:
                # 保留已上传对象、元数据和批次默认值，允许用户手动补首尾帧后继续编辑。
                data = {**values, 'code': self.asset_code(item_id), 'resolution': render_resolution,
                        'variants': {}, 'error': str(exc)[:200], 'enabled': False,
                        'media_state': 'failed', 'media_error': str(exc)[:200],
                        'lip_cache_state': 'failed' if values.get('allow_speech') else 'skipped',
                        'lip_cache_error': None}
                if 'obj' in locals():
                    data['object'] = obj
                if 'source_metadata' in locals():
                    data.update(source_metadata)
                    data.update(source_fps=source_metadata['fps'],
                                source_width=source_metadata['width'],
                                source_height=source_metadata['height'],
                                source_frame_count=source_metadata['frame_count'],
                                original_duration=source_metadata['duration'],
                                trim_end=source_metadata['duration'])
                status = 'failed'
            with self.db.transaction() as db:
                old = db.get(Entity, item_id)
                if old:
                    self.db.change(old, data, status)
                    row = old
                else:
                    row = self.db.add(db, 'asset', data, status, parent=batch_id, id=item_id)
                from .planning import record_upload
                record_upload(self, db, batch, row)
                self.color_request(db, row)
                if target_group_id:
                    target_group = db.get(VideoGroup, target_group_id)
                    if target_group is None or target_group.avatar_id != avatar_id or shared(data) != shared(target_group.data):
                        raise ValueError('上传期间视频组编排已变化，请重试')
                    row.group_id = target_group_id
                else:
                    ensure_group(db, row, avatar_id)
                reverse_row = None
                if queued and batch.data.get('reverse_group_id'):
                    from .reversing import enqueue
                    reverse_group = db.get(VideoGroup, batch.data['reverse_group_id'])
                    if not reverse_group or reverse_group.avatar_id != avatar_id:
                        raise ValueError('关联的反向视频组不存在，请恢复关联后重试')
                    reverse_id = hashlib.sha256(('plan_reverse:'+item_id).encode()).hexdigest()
                    reverse_row = enqueue(self, db, row, reverse_group, id=reverse_id, batch=batch)
                self.db.event(db, 'import.item_' + status, {'batch_id': batch_id, 'asset_id': item_id,
                                                            'avatar_id': avatar_id})
                result = dump(row)
            if queued:
                self.pipeline.put((item_id, render_resolution))
                if reverse_row:
                    self.pipeline.put((reverse_row.id, render_resolution))
            return result

    def process_media(self, id, resolution=None):
        """后台串行CPU段：原片→指定分辨率25fps代理；口型缓存移交GPU线程。返回True表示GPU尾段待完成。"""
        self.asset_updates.checkpoint(id)
        from .reversing import prepare
        if not prepare(self, id):
            return False
        color = self.process_color_media(id, resolution)
        if color is not False:
            return color == 'gpu'
        with self.lock, self.db.transaction() as db:
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or row.status == 'removed':
                return
            requested = resolution or row.data.get('resolution') or '1080p'
            try:
                media.resolution_box(requested)
            except ValueError:
                requested = '1080p'
            original = copy.deepcopy(row.data.get('object'))
            variants = dict(row.data.get('variants') or {})
            variant = dict(variants.get(requested) or {})
            variant.update(media_state='transcoding', media_error=None)
            variants[requested] = variant
            data = {**row.data, 'resolution': row.data.get('resolution') or requested, 'variants': variants}
            active = data['resolution'] == requested
            if not original:
                variant.update(media_state='failed', media_error='缺少源文件')
                variants[requested] = variant
                data = {**row.data, 'resolution': row.data.get('resolution') or requested, 'variants': variants}
                if active:
                    data.update(media_state='failed', media_error='缺少源文件')
                self.db.change(row, data, 'failed' if active else row.status)
                self.db.event(db, 'asset.media_failed', {'asset_id': id, 'resolution': requested,
                                                         'error': '缺少源文件'})
                return
            if active:
                data.update(media_state='transcoding', media_error=None)
            self.db.change(row, data)
            self.db.event(db, 'asset.media_transcoding', {'asset_id': id, 'resolution': requested})
        cache_root = project_path(self.config['cache']['root'])
        cache_root.mkdir(parents=True, exist_ok=True)
        proxy_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix='.mp4', dir=cache_root, delete=False) as temp:
                proxy_path = Path(temp.name)
            metadata = media.normalize(self.store.path(original['key']), proxy_path,
                                       timeout=self.config['imports'].get('normalize_timeout_seconds', 900),
                                       resolution=requested)
            self.asset_updates.checkpoint(id)
            with proxy_path.open('rb') as handle:
                proxy = self.store.put(handle, self.config['imports']['max_file_mb'] * 1024**2)
        except Exception as exc:
            with self.lock, self.db.transaction() as db:
                self.asset_updates.checkpoint(id)
                row = db.get(Entity, id)
                if row and row.status != 'removed':
                    message = str(exc)[:200]
                    variants = dict(row.data.get('variants') or {})
                    variant = dict(variants.get(requested) or {})
                    variant.update(media_state='failed', media_error=message)
                    variants[requested] = variant
                    data = {**row.data, 'variants': variants}
                    active = row.data.get('resolution') == requested
                    if active:
                        data.update(media_state='failed', media_error=message, enabled=False,
                                    error='转码失败：' + message)
                    self.db.change(row, data, 'failed' if active else row.status)
                    self.db.event(db, 'asset.media_failed', {'asset_id': id, 'resolution': requested,
                                                             'error': message})
            return
        finally:
            if proxy_path:
                proxy_path.unlink(missing_ok=True)
        with self.lock, self.db.transaction() as db:
            self.asset_updates.checkpoint(id)
            row = db.get(Entity, id)
            if row is None or row.status == 'removed':
                return
            variants = dict(row.data.get('variants') or {})
            variant = dict(variants.get(requested) or {})
            trim_end = row.data.get('trim_end')
            if not trim_end or trim_end > metadata['duration']:
                trim_end = metadata['duration']
            source = {'source_fps': row.data.get('source_fps', row.data.get('fps')),
                      'source_width': row.data.get('source_width', row.data.get('width')),
                      'source_height': row.data.get('source_height', row.data.get('height')),
                      'source_frame_count': row.data.get('source_frame_count', row.data.get('frame_count')),
                      'original_duration': row.data.get('original_duration', row.data.get('duration'))}
            variant.update(proxy=proxy, **metadata, media_state='caching', media_error=None,
                           lip_cache_state='pending' if row.data.get('allow_speech') else 'skipped',
                           lip_cache_key=None, lip_cache_error=None, lip_cache_frames=None,
                           lip_cache_fps=None, lip_cache_seconds=None, lip_cache_service_version=None,
                           lip_cache_cached=None, lip_cache_rebuilt=None, lip_cache_generation=None)
            variants[requested] = variant
            data = {**row.data, **source, 'variants': variants, 'trim_end': trim_end}
            active = row.data.get('resolution') == requested
            if active:
                data.update({k: variant.get(k) for k in
                             ('proxy', 'width', 'height', 'fps', 'duration', 'frame_count',
                              'media_state', 'media_error', 'lip_cache_state', 'lip_cache_key',
                              'lip_cache_error', 'lip_cache_frames', 'lip_cache_fps',
                              'lip_cache_seconds', 'lip_cache_service_version',
                              'lip_cache_cached', 'lip_cache_rebuilt', 'lip_cache_generation')})
                data['error'] = None
            status = ('incomplete' if row.status == 'failed' else row.status) if active else row.status
            self.db.change(row, data, status)
            self.db.event(db, 'asset.media_transcoded', {'asset_id': id, 'resolution': requested})
            allow_speech = row.data.get('allow_speech', False)
            lip = db.get(Entity, 'lip_sync')
            lip_data, lip_version = copy.deepcopy(lip.data), lip.version
        if not allow_speech or self.simulation or lip_data.get('provider') != 'musetalk':
            with self.lock, self.db.transaction() as db:
                row = db.get(Entity, id)
                if row and row.status != 'removed':
                    variants = dict(row.data.get('variants') or {})
                    variant = dict(variants.get(requested) or {})
                    variant.update(lip_cache_state='skipped', media_state='ready', lip_cache_error=None)
                    variants[requested] = variant
                    data = {**row.data, 'variants': variants}
                    if row.data.get('resolution') == requested:
                        data.update(lip_cache_state='skipped', media_state='ready', lip_cache_error=None)
                        if row.data.get('restore_enabled'):
                            data['enabled'] = True
                        data.pop('restore_enabled', None)
                    self.db.change(row, data)
                    self.db.event(db, 'asset.media_ready', {'asset_id': id, 'resolution': requested,
                                                            'lip_cache': 'skipped'})
            return
        def gpu_stage():
            # GPU线程串行执行prepare与发布；期间CPU流水线继续处理下一条素材。
            try:
                key = self.vault.get(lip_data['key_ref']) if lip_data.get('key_ref') else None
                client = LocalLipSync(lip_data.get('endpoint'), key)
                with self.db.transaction() as db:
                    force_cache = bool(db.get(Entity, id).data.get('process_force_pending'))
                result = self.lip_cache.prepare(client, self.store.path(proxy['key']), id, requested,
                                                proxy, lip_data, force=force_cache)
                with self.lock, self.db.transaction() as db:
                    self.asset_updates.checkpoint(id)
                    row = db.get(Entity, id)
                    if row and row.status != 'removed':
                        variants = dict(row.data.get('variants') or {})
                        variant = dict(variants.get(requested) or {})
                        variant.update(**cache_evidence(result), media_state='ready', lip_cache_state='ready',
                                       lip_cache_key=str(result.get('key') or ''),
                                       lip_cache_frames=result.get('frames'), lip_cache_fps=result.get('fps'),
                                       lip_cache_seconds=result.get('seconds'),
                                       lip_cache_service_version=lip_version,
                                       lip_cache_error=None, media_error=None)
                        variants[requested] = variant
                        data = {**row.data, 'variants': variants}
                        if row.data.get('resolution') == requested:
                            data.update({k: variant.get(k) for k in
                                         ('media_state', 'lip_cache_state', 'lip_cache_key', 'lip_cache_frames',
                                          'lip_cache_fps', 'lip_cache_seconds', 'lip_cache_service_version',
                                          'lip_cache_cached', 'lip_cache_rebuilt', 'lip_cache_generation',
                                          'lip_cache_error', 'media_error')})
                            if row.data.get('restore_enabled'):
                                data['enabled'] = True
                            data.pop('restore_enabled', None)
                        self.db.change(row, data)
                        self.asset_updates.published(db, id)
                        self.db.event(db, 'asset.media_ready', {'asset_id': id, 'resolution': requested,
                                                                'lip_cache': 'ready',
                                                                'force': force_cache,
                                                                **cache_evidence(result),
                                                                'cached': bool(result.get('cached'))})
            except Exception as exc:
                with self.lock, self.db.transaction() as db:
                    row = db.get(Entity, id)
                    if row and row.status != 'removed':
                        message = str(exc)[:200]
                        variants = dict(row.data.get('variants') or {})
                        variant = dict(variants.get(requested) or {})
                        variant.update(media_state='ready', lip_cache_state='failed',
                                       lip_cache_error=message)
                        variants[requested] = variant
                        data = {**row.data, 'variants': variants}
                        if row.data.get('resolution') == requested:
                            data.update(media_state='ready', lip_cache_state='failed',
                                        lip_cache_error=message, enabled=False,
                                        error='口型素材缓存失败：' + message)
                        self.db.change(row, data, 'failed' if row.data.get('resolution') == requested else row.status)
                        self.db.event(db, 'asset.cache_failed', {'asset_id': id, 'resolution': requested,
                                                                 'error': message})
        self.gpu_pipeline.put((id, requested, gpu_stage))
        return True

    def enable_block_reason(self, db, row):
        if row.status == 'failed':
            return '导入或媒体处理失败，请先处理素材'
        if not media_ready(row.data):
            return row.data.get('media_error') or row.data.get('lip_cache_error') or '转码或口型缓存尚未完成，请先处理素材'
        return ''

    def _force_process_asset(self, id):
        """重新派发选中素材的完整处理，保留原片与历史版本。"""
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or row.status == 'removed' or not row.data.get('object'):
                raise ValueError('素材不存在或缺少原片，请重新上传')
            if row.data.get('color_building') or row.data.get('media_state') in ('queued', 'transcoding', 'caching'):
                raise ValueError('该视频正在处理，请等待完成后再强制更新')
            was_enabled = bool(row.data.get('enabled') or row.data.get('restore_enabled'))
            self.color_request(db, row, force=True)
            self.db.change(row, {**row.data, 'enabled': False, 'restore_enabled': was_enabled,
                'media_candidate': None, 'media_state': 'queued', 'media_error': None, 'asset_update_cancelled': False,
                'lip_cache_state': 'pending' if row.data.get('allow_speech') else 'skipped',
                'lip_cache_error': None, 'process_check_pending': True, 'process_force_pending': True,
                'asset_check': {'state': 'pending', 'errors': [], 'warnings': []},
                'media_steps': {'transcode': {'state': 'pending'}, 'white_balance': {'state': 'pending'},
                                'lip_cache': {'state': 'pending'}}, 'error': None}, 'unchecked')
            self.db.event(db, 'asset.force_process', {'asset_id': id, 'resolution': row.data.get('resolution')})
            resolution = row.data.get('resolution')
        self.pipeline.put((id, resolution))
        with self.db.transaction() as db:
            return dump(db.get(Entity, id))

    def process_asset(self, id, force=False):
        """默认补全缺失步骤；显式force重新执行完整处理，发布后自动检查。"""
        if force:
            return self._force_process_asset(id)
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset':
                raise ValueError('素材不存在')
            if row.status == 'removed' or not row.data.get('object'):
                raise ValueError('素材不存在或缺少原片，请重新上传')
            self.asset_updates.checkpoint(id)
            if row.data.get('asset_update_cancelled'):
                self.db.change(row, {**row.data, 'asset_update_cancelled': False})
            ready = media_ready(row.data)
            checked = row.status == 'available' and (row.data.get('asset_check') or {}).get('state') == 'passed'
            color_finished = (ready and not row.data.get('color_media_pending')
                              and (row.data.get('media_steps') or {}).get('white_balance', {}).get('state') in ('ready', 'review', 'skipped'))
            color_queued = False if color_finished or self.reusable_media_candidate(row.data) else self.color_request(db, row)
            pending = color_queued or row.data.get('color_pending') or row.data.get('color_building') or row.data.get('color_media_pending')
            if pending or not ready:
                self.db.change(row, {**row.data, 'process_check_pending': True})
        if pending:
            if color_queued and not row.data.get('color_building'):
                self.pipeline.put((id, row.data.get('resolution')))
        elif not ready:
            self.retry_media(id)
        elif not checked:
            self.check_asset(id)
        with self.db.transaction() as db:
            return dump(db.get(Entity, id))

    def retry_media(self, id):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or row.status == 'removed':
                raise ValueError('素材不存在')
            if row.data.get('media_state') in ('queued', 'transcoding', 'caching'):
                return dump(row)
            owner = self.avatar(db, row.data.get('avatar_id'))
            resolution = row.data.get('resolution') or owner.data.get('render_resolution', '1080p')
            allow_speech = row.data.get('allow_speech', False)
            data = {**row.data, 'resolution': resolution, 'media_state': 'queued', 'media_error': None,
                    'asset_update_cancelled': False,
                    'lip_cache_state': 'pending' if allow_speech else 'skipped',
                    'lip_cache_error': None, 'enabled': False}
            status = 'incomplete' if row.status == 'failed' else row.status
            self.db.change(row, data, status)
            self.db.event(db, 'asset.media_retry', {'asset_id': id, 'resolution': resolution})
            result = dump(row)
        self.pipeline.put((id, resolution))
        return result

    def available_resolutions(self, db, avatar_id):
        """返回默认预设和当前数字人源视频中出现过的去重分辨率。"""
        avatar = self.avatar(db, avatar_id)
        counts = {}
        for asset in self.assets(db, avatar.id):
            width = asset.get('source_width') or asset.get('width')
            height = asset.get('source_height') or asset.get('height')
            if width and height:
                counts[(int(width), int(height))] = counts.get((int(width), int(height)), 0) + 1
        custom = [{'value': f'custom:{width}x{height}', 'width': width, 'height': height,
                   'label': f'{width}×{height}', 'count': count}
                  for (width, height), count in counts.items()]
        custom.sort(key=lambda item: (item['width'] * item['height'], item['width']), reverse=True)
        current = avatar.data.get('render_resolution', '1080p')
        if (isinstance(current, str) and current.startswith('custom:')
                and not any(item['value'] == current for item in custom)):
            width, height = media.resolution_box(current)
            custom.insert(0, {'value': current, 'width': width, 'height': height,
                              'label': f'{width}×{height}（当前，源素材已移除）', 'count': 0})
        presets = [{'value': key, 'label': media.RESOLUTION_LABELS[key]}
                   for key in ('original', '1080p', '720p', '540p')]
        return {'presets': presets, 'custom': custom, 'current': current}

    def set_resolution(self, avatar_id, resolution):
        """按数字人统一切换转码分辨率；已准备过的变体直接复用，旧变体保留。"""
        box = media.resolution_box(resolution)
        jobs = []
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            avatar = self.avatar(db, avatar_id)
            if resolution.startswith('custom:'):
                sources = {(a.get('source_width') or a.get('width'),
                            a.get('source_height') or a.get('height'))
                           for a in self.assets(db, avatar.id)}
                if box not in sources:
                    raise ValueError('自定义分辨率必须来自该数字人已上传视频')
            self.db.change(avatar, {**avatar.data, 'render_resolution': resolution})
            variant_fields = ('proxy', 'width', 'height', 'fps', 'duration', 'frame_count',
                              'media_state', 'media_error', 'lip_cache_state', 'lip_cache_key',
                              'lip_cache_error', 'lip_cache_frames', 'lip_cache_fps',
                              'lip_cache_seconds', 'lip_cache_service_version',
                              'lip_cache_cached', 'lip_cache_rebuilt', 'lip_cache_generation')
            for asset in self.db.list(db, 'asset'):
                if asset.status == 'removed' or self.owner_id(db, asset.data) != avatar.id:
                    continue
                if not asset.data.get('object'):
                    continue
                variants = dict(asset.data.get('variants') or {})
                variant = dict(variants.get(resolution) or {})
                ready = (variant.get('media_state') == 'ready'
                         and variant.get('color_fingerprint') == (asset.data.get('color_version') or {}).get('fingerprint')
                         and (not asset.data.get('allow_speech')
                              or variant.get('lip_cache_state') in ('ready', 'skipped')))
                restore_enabled = bool(asset.data.get('restore_enabled') or asset.data.get('enabled'))
                data = {**asset.data, 'resolution': resolution, 'variants': variants,
                        'color_media_pending': bool(asset.data.get('color_managed') and not ready)}
                if ready:
                    data.update({k: variant.get(k) for k in variant_fields})
                    data.update(media_state='ready', media_error=None, error=None,
                                enabled=restore_enabled)
                    data.pop('restore_enabled', None)
                else:
                    data.update(media_state='queued', media_error=None,
                                lip_cache_state='pending' if asset.data.get('allow_speech') else 'skipped',
                                lip_cache_error=None, enabled=False, error=None,
                                restore_enabled=restore_enabled)
                    if variant.get('media_state') not in ('queued', 'transcoding', 'caching'):
                        jobs.append((asset.id, resolution))
                status = 'incomplete' if asset.status == 'failed' else asset.status
                self.db.change(asset, data, status)
                self.db.event(db, 'asset.resolution_changed',
                              {'asset_id': asset.id, 'resolution': resolution, 'ready': ready})
            self.db.event(db, 'avatar.resolution_changed', {'avatar_id': avatar.id,
                                                           'resolution': resolution,
                                                           'queued': len(jobs)})
        for job in jobs:
            self.pipeline.put(job)
        return {'ok': True, 'render_resolution': resolution, 'queued': len(jobs)}

    def edit_asset(self, id, values):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or not row.data.get('object'):
                raise ValueError('素材不存在或导入失败')
            v = values.model_dump()
            from .original_audio import FIELDS as AUDIO_FIELDS
            # 普通素材编辑没有提交声音字段时保留已有独立确认，不以缺省值清空。
            for field in AUDIO_FIELDS:
                if field not in values.model_fields_set and field in row.data:
                    v[field] = row.data[field]
            if set(values.model_fields_set) & set(AUDIO_FIELDS):
                v['original_audio_source'] = 'manual' if v.get('has_original_audio') is not None else 'unknown'
            v['scene_id'] = old_scene = row.data.get('scene_id', '') if v.get('scene_id') is None else v['scene_id']
            if old_scene != row.data.get('scene_id', ''):
                raise ValueError('请通过场景归类操作移动整个视频组')
            manual=set(v.pop('manual_overrides',[]))
            if v['confirmed']:
                manual.update(('start', 'end'))
            old = row.data
            group = db.get(VideoGroup, row.group_id) if row.group_id else None
            if group:
                common = shared(group.data)
                if 'description' not in group.data:
                    common['description'] = old.get('description', '')
                # 多成员组的共享字段只能从组编辑；单视频组仍允许通过素材编辑并同步回组。
                if len(members(db, group.id)) > 1:
                    for field in GROUP_FIELDS:
                        v[field] = common[field]
            if v['name']!=old.get('name'):manual.add('name')
            for field, default in (('loop_start',0),('loop_end',None),('safe_ends',[]),('advanced_confirmed',False)):
                if v[field]!=old.get(field,default):manual.add(field)
            if v['purpose']!=old['purpose'] and 'allow_speech' not in set(old.get('overrides',[]))|manual:
                v['allow_speech']=v['purpose'] not in SILENT_PURPOSES
            end = v['trim_end'] or old.get('source_duration')
            duration = old.get('source_duration')
            if not duration:
                raise ValueError('缺少视频元数据，请重新导入标准MP4后再编辑')
            if not v['trim_start'] < end <= duration or v['speed_min'] > v['speed_max']:
                raise ValueError('裁剪或速度范围非法')
            if v['allow_self_loop'] and not (v['natural_loop_confirmed'] and v['start'] == v['end']):
                raise ValueError('单片段循环必须独立确认自然回绕与端点姿态')
            changed_trim = v['trim_start'] != old.get('trim_start', 0) or end != old.get('trim_end')
            if changed_trim:
                # 裁剪改变实际帧位置，内部切点与安全结束点必须按新帧重新标记确认。
                v['loop_start'], v['loop_end'], v['safe_ends'] = 0, None, []
                v['advanced_confirmed'] = False
            effective = end - v['trim_start']
            loop_end = v['loop_end'] if v['loop_end'] is not None else effective
            if not 0 <= v['loop_start'] < loop_end <= effective + 1e-9:
                raise ValueError('循环区间必须满足0≤起点＜终点≤有效片段时长')
            internal = v['loop_start'] > 1e-9 or loop_end < effective - 1e-9
            safe_ends = sorted({round(x, 6) for x in v['safe_ends']})
            if any(not 0 < x <= effective + 1e-9 for x in safe_ends):
                raise ValueError('安全结束位置必须位于有效片段内')
            if (internal or safe_ends) and not v['advanced_confirmed']:
                raise ValueError('内部循环区间或安全结束位置必须对照实际帧独立确认')
            if internal and (loop_end - v['loop_start']) * old.get('fps', 25) < 1 - 1e-9:
                raise ValueError('循环区间至少包含一帧')
            v['loop_start'] = 0 if not internal else round(v['loop_start'], 6)
            v['loop_end'] = None if not internal else round(loop_end, 6)
            v['safe_ends'] = safe_ends
            references = {}
            for side in ('start', 'end'):
                p = db.get(Entity, v[side]) if v[side] else None
                if p:
                    if p.kind != 'pose' or self.owner_id(db, p.data) != self.owner_id(db, old):
                        raise ValueError('首尾姿态必须属于当前数字人')
                    if p.data.get('chain_only') and not v.get('chain_only'):
                        raise ValueError('普通视频不能使用视频链专用关键帧')
                    if p.data.get('scene_id', '') != old.get('scene_id', ''):
                        raise ValueError('首尾姿态必须属于素材场景')
                    references[side] = p.version
            head, tail = old.get('head'), old.get('tail')
            if changed_trim:
                v['confirmed'] = False
                auto_frames = set(old.get('auto_endpoint_sides', []))
                head = None if 'start' in auto_frames else head
                tail = None if 'end' in auto_frames else tail
                for side in old.get('auto_pose_sides', []):
                    if side not in manual and side not in old.get('overrides', []):
                        v[side] = ''
            data = {**old, **v, 'trim_end': end, 'duration': end - v['trim_start'], 'head': head, 'tail': tail,
                    'pose_versions': references, 'enabled': False, 'lip_ready': False,
                    'overrides': sorted(set(old.get('overrides',[]))|manual), 'error': None}
            if changed_trim or any(old.get(k) != v.get(k) for k in ('start', 'end')):
                data['endpoint_confirmation_invalidated'] = True
                if v['confirmed']:
                    data['endpoint_source'] = 'manual'
            if changed_trim:
                for field in ('endpoint_recognition', 'observed_head', 'observed_tail',
                              'auto_pose_sides', 'auto_endpoint_sides'):
                    data.pop(field, None)
            self.db.add(db, 'asset_version', {'asset_id': id, 'version': row.version, **old}, parent=id)
            self.db.change(row, data, 'unchecked' if v['confirmed'] else 'incomplete')
            ensure_group(db, row, self.owner_id(db, data))
            sync_singleton(db, row)
            self.db.event(db, 'asset.endpoint_confirmed' if v['confirmed'] else 'asset.edited', {'asset_id': id, 'version': row.version})
            if self.color_request(db, row, force=changed_trim):
                self.pipeline.put((id, row.data.get('resolution')))
            return dump(row)

    def upload_endpoint(self, id, side, stream):
        """手动上传素材首/尾帧，替代自动提取失败的端点。"""
        if side not in ('start', 'end'):
            raise ValueError('端点类型无效')
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or not row.data.get('object'):
                raise ValueError('素材不存在或导入失败')
        ref = media.image(stream, self.store)
        key = 'head' if side == 'start' else 'tail'
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            data = {**row.data, key: ref, 'endpoint_source': 'manual', 'confirmed': False,
                    'endpoint_confirmation_invalidated': True,
                    'manual_endpoint_sides': sorted(set(row.data.get('manual_endpoint_sides', [])) | {side}),
                    'auto_endpoint_sides': sorted(set(row.data.get('auto_endpoint_sides', [])) - {side}),
                    'enabled': False, 'lip_ready': False}
            complete = bool(data.get('head') and data.get('tail'))
            data['error'] = None if complete else '请补齐首尾帧后再检查'
            self.db.change(row, data, 'incomplete' if complete else 'failed')
            self.db.event(db, 'asset.endpoint_uploaded', {'asset_id': id, 'side': side})
            return dump(row)

    def check_asset(self, id):
        # 解码和比较在事务外执行；写回前同时核对素材和参考库版本。
        recognition, recognition_error = None, None
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or not row.data.get('object'):
                raise ValueError('素材不存在')
            snapshot = copy.deepcopy(row.data)
            snapshot_group_id = row.group_id
            owner = self.owner_id(db, snapshot)
            batch = db.get(Entity, row.parent) if row.parent else None
            generation_updates = trusted_updates(snapshot, batch.data if batch and batch.kind == 'batch' else None)
            poses = [{'id': p.id, 'version': p.version, 'data': copy.deepcopy(p.data)}
                     for p in self.db.list(db, 'pose') if self.owner_id(db, p.data) == owner
                     and p.data.get('scene_id', '') == snapshot.get('scene_id', '')]
        if not snapshot.get('confirmed') and not generation_updates:
            try:
                recognition = pose_matching.recognize(
                    self.store.path(snapshot['object']['key']), snapshot.get('trim_start', 0),
                    snapshot.get('trim_end') or snapshot.get('source_duration') or snapshot['duration'],
                    poses, self.store)
            except Exception:
                recognition_error = '首尾姿态识别失败，请检查源视频和参考图；仍可手动配置'
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or not row.data.get('object'):
                raise ValueError('素材不存在')
            current_poses = [(p.id, p.version) for p in self.db.list(db, 'pose')
                             if self.owner_id(db, p.data) == owner
                             and p.data.get('scene_id', '') == snapshot.get('scene_id', '')]
            # 缓存/白平衡进度也会增加version，但不改变原片识别输入。
            # 合并到当前row.data以保留这些进度；人工编排、端点、源片或归组变化仍拒绝。
            check_fields = set(AssetEdit.model_fields) | {'object', 'avatar_id', 'overrides', 'head', 'tail',
                'auto_pose_sides', 'auto_endpoint_sides', 'endpoint_recognition', 'observed_head', 'observed_tail'}
            if (row.status == 'removed' or row.group_id != snapshot_group_id
                    or any(row.data.get(k) != snapshot.get(k) for k in check_fields)
                    or sorted(current_poses) != sorted((p['id'], p['version']) for p in poses)):
                raise ValueError('识别期间素材或姿态参考图已变化，请重新检查')
            updates = dict(generation_updates)
            if recognition_error:
                updates['endpoint_recognition'] = None
            if recognition is not None:
                auto_sides = set(snapshot.get('auto_pose_sides', []))
                auto_frames = set(snapshot.get('auto_endpoint_sides', []))
                for side, key in (('start', 'head'), ('end', 'tail')):
                    result = recognition[side]
                    updates['observed_' + key] = result['frame']
                    if (not snapshot.get(side) or side in auto_sides) and side not in snapshot.get('overrides', []):
                        updates[side] = result['pose_id'] or ''
                        auto_sides.add(side)
                        result['applied'] = bool(result['pose_id'])
                    else:
                        result['applied'] = False
                    # 手动端点与批次参考保留；实际提取证据单独存储。
                    if not snapshot.get(key):
                        updates[key] = result['frame']
                        auto_frames.add(side)
                updates.update(endpoint_recognition=recognition, auto_pose_sides=sorted(auto_sides),
                               auto_endpoint_sides=sorted(auto_frames), confirmed=False)
            errors = []
            warnings = []
            if recognition_error:
                warnings.append(recognition_error)
            if recognition:
                if recognition['skipped_references']:
                    warnings.append('部分姿态参考图不可读取，未参与识别')
                for side, label in (('start', '首帧'), ('end', '尾帧')):
                    if not recognition[side]['pose_id']:
                        warnings.append(label + '候选过于接近或相似度不足，请手动选择')
            for field in ('object', 'proxy'):
                reference = row.data.get(field)
                if not reference:
                    continue
                try:
                    self.store.stat(reference['key'])
                except Exception:
                    errors.append('源文件缺失，请重新导入' if field == 'object'
                                  else '运行时代理缺失，请重新导入或重建代理')
            if not updates.get('confirmed', row.data.get('confirmed')):
                warnings.append('实际首尾与姿态参考图尚未确认')
            if row.data.get('purpose') in ('idle', 'idle_breath') and row.data.get('duration', 0) > 3:
                warnings.append('待机片段超过3秒，建议裁剪以减少回复切入等待')
            if not media_ready(row.data):
                if row.data.get('media_state') not in (None, 'ready'):
                    errors.append('媒体仍在校验/转码/缓存，完成后才能启用')
                elif row.data.get('allow_speech') and row.data.get('lip_cache_state') not in (None, 'ready', 'skipped'):
                    errors.append('口型素材尚未完成缓存，请稍后重试')
            batch=db.get(Entity,row.parent) if row.parent else None
            auto_enable=bool(batch and batch.data.get('auto_enable') and not row.data.get('process_force_pending'))
            data = {**row.data, **updates, 'error': '；'.join(errors), 'warnings': warnings,
                    'asset_check': {'state': 'failed' if errors else 'passed', 'errors': errors, 'warnings': warnings},
                    'process_check_pending': False,
                    'process_force_pending': False,
                    'lip_ready': not errors and self.simulation and row.data.get('allow_speech', False),
                    'enabled':not errors and (row.data.get('enabled', False) or auto_enable),
                    'simulation': self.simulation, 'cache_key': f'{id}-{row.version}-mock-1' if self.simulation else None}
            self.db.change(row, data, 'unavailable' if errors else 'available')
            ensure_group(db, row, owner)
            # 多成员组的端点是共享规则，只给建议，不单独改变某成员的规则。
            group = db.get(VideoGroup, row.group_id)
            if len(members(db, group.id)) > 1 and shared(row.data) != shared(group.data):
                corrected = {**row.data, **group.data}
                if recognition:
                    for side in ('start', 'end'):
                        recognition[side]['applied'] = False
                self.db.change(row, corrected)
            else:
                sync_singleton(db, row)
            self.db.event(db, 'asset.checked', {'asset_id': id, 'errors': errors,
                          'recognition': recognition, 'recognition_error': recognition_error,
                          'simulation': self.simulation})
            if self.color_request(db, row):
                self.pipeline.put((id, row.data.get('resolution')))
            return dump(row)

    def start(self, key, avatar_id=None, scene_id=None):
        with self.lock, self.db.transaction() as db:
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'start', Receipt.key == key))
            if receipt:
                return receipt.result
            blockers = self.start_blockers(db)
            if blockers:
                raise ValueError('；'.join(blockers))
            avatar = self.avatar(db, avatar_id)
            if scene_id is not None and scene_id != avatar.data.get('scene_id', ''):
                raise ValueError('当前场景已变化，请刷新开播选择后重试')
            ready = self.readiness(db, avatar.id)
            idle_pool, speaking_pool = self.auto_pools(db, avatar)
            entry = ready['library']['entry']
            initial = avatar.data.get('initial_idle') or ''
            warnings = ready['warnings'] + [w['reason'] for w in ready['library']['warnings']]
            if initial:
                initial_members = [a for a in self.assets(db, avatar.id) if a['id'] in ready['library']['idle']
                                   and (a['id'] == initial or group_key(a) == initial)]
                if initial_members:
                    entry = initial_members[0]['start']
                else:
                    warnings.append('初始待机动作当前不可达，已改用自动待机入口')
                    initial = ''
            now = time.time()
            idle_set = set(idle_pool)
            idle_wait = max((a.data.get('duration', 0) for a in self.db.list(db, 'asset')
                             if a.id in idle_set), default=0)
            row = self.db.add(db, 'session', {'epoch': uid(), 'entry': entry, 'cursor': entry,
                             'avatar_id': avatar.id, 'avatar_name': avatar.data.get('name', ''),
                             'scene_id': avatar.data.get('scene_id', ''),
                             'idle_pool': idle_pool, 'speaking_pool': speaking_pool, 'initial_idle': initial,
                             'idle_wait_seconds': idle_wait,
                             'memory': [], 'recent': [], 'usage': {}, 'current': None, 'next': None, 'queue': [], 'end_deadline': None,
                             'simulation': self.simulation, 'started_at': now, 'warnings': warnings}, 'running')
            self.heartbeat = time.monotonic()
            self.db.event(db, 'session.started', {'simulation': self.simulation}, session_id=row.id)
            result = dump(row)
            db.add(Receipt(scope='start', key=key, result=result))
            self.wake_all()
            return result

    def command(self, action):
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            if not s:
                raise ValueError('没有活动会话')
            data = s.data.copy()
            if action == 'pause' and s.status == 'running':
                state = 'pausing' if data.get('current') or self.queued(data) else 'paused'
            elif action == 'resume' and s.status in ('paused', 'faulted'):
                readiness = self.readiness(db)
                data['warnings'] = readiness['warnings'] + [w['reason'] for w in readiness['library']['warnings']]
                self.heartbeat = time.monotonic()
                state = 'running'
            elif action == 'end':
                for id in self.queued(data):
                    task = db.get(Entity, id)
                    if task:
                        self.finish_task(db, task, 'cancelled', '结束会话取消未播任务')
                self.set_queue(data, [])
                state = 'ending' if data.get('current') else 'ended'
                current = db.get(Entity, data['current']) if data.get('current') else None
                remaining = (current.data.get('plan', {}).get('end_pts', 0) - current.data.get('played_pts', 0)) / 48000 if current else 0
                if current and current.data.get('streaming') and not current.data.get('generation_complete'):
                    # 后段尚未确定，不能用首句长度把正在排空的回复提前终止。
                    remaining = self.config['timeouts']['end_hard_limit_seconds']
                data['end_deadline'] = time.monotonic() + min(self.config['timeouts']['end_hard_limit_seconds'],
                                               max(0, remaining) + self.config['timeouts']['end_grace_seconds'])
                if state == 'ended':
                    data['ended_at'] = time.time()
            else:
                raise ValueError('当前状态不支持该操作')
            self.db.change(s, data, state)
            self.db.event(db, 'session.' + state, session_id=s.id)
            self.wake_all()
            return dump(s)

    def finish_task(self, db, task, status, error=None):
        if task.status in TERMINAL:
            return
        data = {**task.data, 'ended_at': time.time(), 'error': error}
        if data.get('speech_repair') and status in ('failed', 'cancelled'):
            data['speech_repair'] = {**data['speech_repair'], 'state': status,
                                     'message': '语音时长调整已取消' if status == 'cancelled' else '语音时长调整失败'}
        self.db.change(task, data, status)
        message = db.get(Entity, task.data['message_id'])
        self.db.change(message, status=status)
        self.db.event(db, 'task.' + status, {'error': error}, task_id=task.id, session_id=task.parent)

    def message(self, text, key):
        with self.lock, self.db.transaction() as db:
            session = self.active(db)
            if not session:
                raise ValueError('仅运行中可提交弹幕')
            scope = 'message:' + session.id
            receipt = db.scalar(select(Receipt).where(Receipt.scope == scope, Receipt.key == key))
            if receipt:
                if receipt.result.get('text')!=text:raise ValueError('同一幂等键不能用于不同弹幕')
                return receipt.result
            if session.status!='running':raise ValueError('仅运行中可提交新弹幕')
            row = self.db.add(db, 'message', {'text': text, 'received_at': time.time()}, 'candidate', session.id)
            candidates = [m for m in self.db.list(db, 'message', session.id) if m.status == 'candidate']
            candidates.sort(key=lambda m: (m.data.get('received_at', m.created), m.id))
            for old in candidates[:-self.config['scheduler']['candidate_limit']]:
                self.db.change(old, status='evicted')
            self.db.event(db, 'message.received', {'message_id': row.id}, session_id=session.id)
            result = dump(row)
            db.add(Receipt(scope=scope, key=key, result=result))
            self.wake_all()
            return result

    def tick(self):
        """状态推进不冒充实际播放；仅播放器消费确认可完成任务。"""
        selected = None
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            if not s:
                return
            data = s.data.copy()
            if s.status == 'ending' and (time.monotonic() >= data['end_deadline']):
                for id in ([data.get('current')] if data.get('current') else []) + self.queued(data):
                    task = db.get(Entity, id)
                    if task:
                        self.finish_task(db, task, 'failed', '结束超时')
                self.set_queue(data, [])
                self.db.change(s, {**data, 'current': None, 'ended_at': time.time(), 'error': '结束超时，异常终止'}, 'ended')
                self.db.event(db, 'session.end_timeout', session_id=s.id)
                return
            playback_timeout = self.config['timeouts']['playback_no_progress_seconds']
            # 待机片段时长在开播时冻结；tick不再全量重算素材池，避免每0.1秒占用控制锁数秒。
            idle_wait = data.get('idle_wait_seconds', 0)
            if not self.simulation and data.get('current'):
                playing = db.get(Entity, data['current'])
                if playing and playing.data.get('streaming'):
                    chunks = playing.data.get('media_chunks', [])
                    index = playing.data.get('playing_chunk_index', 0)
                    boundary = chunks and playing.data.get('played_pts', 0) == chunks[index]['offset'] + chunks[index]['plan']['end_pts']
                    if boundary or playing.data.get('buffering_since') is not None:
                        playback_timeout = max(playback_timeout, self.config['timeouts']['model_first_chunk_seconds'], min(60, idle_wait + 10))
                        if boundary and index + 1 < len(chunks):
                            # 后句刚发布时从它的就绪时刻开始等待切入，不把生成等待算成播放器停滞。
                            age = max(0, time.time() - chunks[index + 1].get('submitted_at', playing.data['ready_at']))
                            playback_timeout += max(0, time.monotonic() - self.heartbeat - age)
                if playing and not playing.data.get('started_at'):
                    # 文件下载/待机边界切入有独立且有界的宽限；开播后恢复消费停滞阈值。
                    playback_timeout = max(playback_timeout, min(60, idle_wait + 10))
                    if any(c.get('lip_job') for c in playing.data.get('media_chunks', [])):
                        # 口型服务冷启动含模型加载和首帧预处理，首块宽限独立于句内缓冲。
                        playback_timeout = max(playback_timeout,
                                               self.config['timeouts'].get('model_cold_start_seconds', 90))
            progress_age = time.monotonic() - self.heartbeat
            if data.get('current'):
                current = db.get(Entity, data['current'])
                if current and current.data.get('playback_phase_started') is not None:
                    progress_age = min(progress_age, time.monotonic() - current.data['playback_phase_started'])
            if s.status in ('running','pausing','ending') and data.get('current') and progress_age > playback_timeout:
                current = db.get(Entity, data['current'])
                state_at, telemetry = self.db.runtime.latest('playback.device_state', current.id)
                self.db.event(db, 'playback.watchdog', {
                    'stage': 'playback.watchdog', 'duration_ms': round(progress_age * 1000),
                    'played_pts': current.data.get('played_pts', 0), 'end_pts': current.data.get('plan', {}).get('end_pts'),
                    'player_state': telemetry.get('player_state'),
                    'ack_age_ms': round((time.time()-state_at)*1000) if state_at else None,
                    'chunk_index': current.data.get('playing_chunk_index', 0)}, task_id=current.id, session_id=s.id)
                self.fault(db, s, '播放器消费无进展或连接中断')
                if data.get('end_deadline'):
                    self.db.change(s, {**s.data, 'ended_at':time.time()}, 'ended')
                return
            queue = self.queued(data)
            for task_id in list(queue):
                waiting = db.get(Entity, task_id)
                if waiting is None or waiting.status in TERMINAL:
                    queue.remove(task_id)
                    continue
                overdue = (waiting.status in ('deciding', 'preparing')
                           and time.time() - waiting.data['accepted_at'] > self.config['timeouts']['model_request_total_seconds'])
                if overdue:
                    dependency = (db.get(Entity, waiting.data['depends_on'])
                                  if waiting.data.get('depends_on') else None)
                    # 已完成语音、正在等上一条规划的任务属于队列等待，不计入模型请求超时。
                    if (waiting.id not in self.dependency_waits
                            and (dependency is None or dependency.status in TERMINAL)):
                        self.finish_task(db, waiting, 'failed', '模型完整请求超时，迟到结果将被拒绝')
                        queue.remove(task_id)
            self.set_queue(data, queue)
            for m in self.db.list(db, 'message', s.id):
                if m.status == 'candidate' and time.time() - m.data.get('received_at', m.created) >= self.config['scheduler']['message_ttl_seconds']:
                    self.db.change(m, status='expired')
                    self.db.event(db, 'message.expired', {'message_id': m.id}, session_id=s.id)
            queue = self.queued(data)
            if not data.get('current') and queue:
                task = db.get(Entity, queue[0])
                if task and task.status == 'ready' and s.status in ('running', 'pausing'):
                    # 开播请求只在当前空位；实际started时间由消费确认写入。
                    data['current'] = task.id
                    queue.pop(0)
                    self.set_queue(data, queue)
                    self.db.change(task, {**task.data, 'played_pts': 0, 'offered_at':time.time()})
                    self.heartbeat = time.monotonic()
                    self.db.event(db, 'playback.offered', task_id=task.id, session_id=s.id)
            if s.status == 'pausing' and not data.get('current') and not self.queued(data):
                self.db.change(s, data, 'paused')
                self.db.event(db, 'session.paused', session_id=s.id)
                return
            queue = self.queued(data)
            if s.status == 'running' and len(queue) < self.config['scheduler']['prepare_slots']:
                candidates = [m for m in self.db.list(db, 'message', s.id) if m.status == 'candidate']
                candidates.sort(key=lambda m: (m.data.get('received_at', m.created), m.id))
                if candidates:
                    # 按接收时间先进先出：最早的有效弹幕先回复。
                    m = candidates[0]
                    avatar = self.avatar(db)
                    snapshot = {**copy.deepcopy(avatar.data), 'config_version': avatar.version}
                    snapshot.update(self.live_context(db, avatar))
                    snapshot['actions'] = build_catalog(self.assets(db, avatar.id))
                    snapshot['action_catalog_version'] = 2
                    from .video_chains import listing
                    snapshot['video_chains'] = [c for c in listing(self, db, avatar.id) if c['check']['ok'] and c['check']['speaking']]
                    snapshot['llm_input_budget_bytes'] = self.config['models']['llm'].get('input_budget_bytes', 32000)
                    prompt = current_prompt(db, 'live')
                    snapshot['llm_system_prompt'] = prompt['content']
                    snapshot['prompt_version'] = prompt['prompt_version']
                    lip = db.get(Entity, 'lip_sync')
                    snapshot['lip_sync_options'] = {'gfpgan': lip.data.get('gfpgan', False),
                                                    'render_fps': lip.data.get('render_fps', 25)}
                    snapshot['lip_sync_service_version'] = lip.version
                    snapshot['fit_speed_max'] = self.playback_settings(db)['fit_speed_max']
                    snapshot['selection_weights'] = self.playback_settings(db)['selection_weights']
                    task = self.db.add(db, 'task', {'message_id': m.id, 'text': m.data['text'], 'snapshot': snapshot,
                                                  'accepted_at': time.time(), 'prompt_version': prompt['prompt_version'],
                                                  'depends_on': (queue[-1] if queue else data.get('current')),
                                                  'played_pts': 0, 'played_segments': []}, 'deciding', s.id)
                    self.db.change(m, status='deciding')
                    queue.append(task.id)
                    self.set_queue(data, queue)
                    selected = task.id
                    self.db.event(db, 'message.accepted', {'message_id': m.id, 'config_version': avatar.version}, task_id=task.id, session_id=s.id)
            if data != s.data:
                # 没有实际变化时不要每100ms重写会话行；避免空闲直播持续产生无意义UPDATE。
                self.db.change(s, data)
        if selected:
            # 单独线程；准备位不会随较新候选替换。
            def run():
                try:
                    self.prepare(selected)
                finally:
                    with self.lock:
                        self.workers.discard(threading.current_thread())
            worker = threading.Thread(target=run, daemon=True)
            with self.lock:
                self.workers.add(worker)
                worker.start()

    def wait_generation(self, task_id, cancelled):
        """等待依赖任务完成全部句段提交；只等提交，不等渲染或播放。

        语音可以提前合成，但向 MuseTalk 提交渲染必须保持回复顺序，否则后一条
        回复会插到前一条前面，播放端仍按旧顺序消费，GPU 队列反而更乱。上一条的
        最后一句一旦已提交（planning_complete），后续回复即可入队；无需等待其
        口型渲染完成，否则回复边界会让 MuseTalk 空转数秒。
        """
        while True:
            if cancelled():
                raise InterruptedError('等待上一条回复规划时任务已取消')
            with self.db.transaction() as db:
                row = db.get(Entity, task_id)
                if row is None or row.status in TERMINAL:
                    return
                if row.data.get('planning_complete') or row.data.get('generation_complete'):
                    return
                if not row.data.get('streaming') and row.status in ('ready', 'playing', 'completed'):
                    return
            time.sleep(.05)

    def scheduling_history(self, db, session, task_id):
        """实际已播次数加上更早回复的未消费预约，避免预生成任务选中同一组。"""
        usage = dict(session.data.get('usage', {}))
        recent = list(session.data.get('recent', []))
        ids = ([session.data['current']] if session.data.get('current') else []) + self.queued(session.data)
        for id in ids:
            if id == task_id:
                break
            earlier = db.get(Entity, id)
            if earlier is None or earlier.status in TERMINAL:
                continue
            recorded = set(earlier.data.get('played_asset_indices', []))
            for index, segment in enumerate(earlier.data.get('plan', {}).get('segments', [])):
                if index in recorded:
                    continue
                asset_id = segment['asset_id']
                usage[asset_id] = usage.get(asset_id, 0) + 1
                recent = (recent + [asset_id])[-3:]
        return tuple(recent), tuple(sorted(usage.items()))

    def refresh_scheduling_request(self, task_id, request):
        with self.db.transaction() as db:
            task = db.get(Entity, task_id)
            session = db.get(Entity, task.parent)
            recent, usage = self.scheduling_history(db, session, task_id)
            return replace(request, recent=recent, usage=usage,
                           previous_asset_id=recent[-1] if recent else None)

    def live_decision_model(self, task_id, legacy):
        """优先使用“直播决策”场景绑定；未绑定时沿用旧单一语言服务配置。"""
        from .llm_services import LLMServices, LiveDecisionModel
        with self.db.transaction() as db:
            task = db.get(Entity, task_id)
            resolved = LLMServices(self).resolve(db, 'live_decision')
        if resolved:
            session_id = ('woai-live-' + hashlib.sha256(
                str(task.parent if task is not None else task_id).encode()).hexdigest()[:24])
            client = LLMServices(self).client_for(resolved, session_id=session_id)
            return (LiveDecisionModel(client, resolved['provider'], resolved['model']),
                    resolved['provider'], resolved['model'])
        if legacy.get('provider') == 'deepseek' and legacy.get('endpoint') and legacy.get('model'):
            return (DeepSeek(legacy['endpoint'], legacy['model'],
                             self.vault.get(legacy.get('key_ref'))),
                    'deepseek', legacy['model'])
        raise ValueError('直播决策模型未配置，请在系统设置的语言模型页绑定服务与模型')

    def prepare(self, task_id):
        try:
            with self.db.transaction() as db:
                task = db.get(Entity, task_id)
                s = db.get(Entity, task.parent)
                values, memory = copy.deepcopy(task.data), copy.deepcopy(s.data['memory'])
                rounds=values['snapshot']['memory_rounds']
                memory=memory[-rounds:] if rounds else []
                info = {id: copy.deepcopy(db.get(Entity, id).data) for id in ('llm', 'tts', 'lip_sync')}
            if self.simulation:
                model, provider, model_name = self.mock, 'mock', 'simulation-1'
            else:
                if (info['tts']['provider'] not in ('qwen3_tts', 'mimo_tts')
                        or info['lip_sync']['provider'] != 'musetalk'):
                    raise ValueError('真实模式需要配置TTS和MuseTalk服务')
                model, provider, model_name = self.live_decision_model(task_id, info['llm'])
            decision = None
            decision_snapshot = copy.deepcopy(values['snapshot'])
            for attempt in range(2):
                started=time.monotonic()
                try:
                    messages = decision_messages(values['text'], decision_snapshot, memory,
                                                 enforce_budget=not self.simulation)
                    with self.lock, self.db.transaction() as db:
                        captured = db.get(Entity, task_id)
                        if captured.status != 'deciding':
                            return
                        self.db.change(captured, {**captured.data, 'prompt_messages': messages,
                                                 'prompt_simulation': self.simulation})
                    decision = model.decide(values['text'], decision_snapshot, memory)
                    # 适配器/替身也必须经过同一边界，不能把未验证内容交给语音和编排。
                    decision = validate_decision(decision, values['snapshot'].get('actions', [])
                        if values['snapshot'].get('action_catalog_version') == 2 else None,
                                      chains=values['snapshot'].get('video_chains', []))
                    with self.db.transaction() as db:
                        self.db.add(db,'model_call',{'provider':provider,'model':model_name,'config_version':values['snapshot']['config_version'],
                                      'attempt':attempt+1,'duration_ms':round((time.monotonic()-started)*1000),'prompt_version':values.get('prompt_version', PROMPT_VERSION),
                                      'usage':None,'cache_usage':None},'completed',task_id)
                    break
                except ValueError as exc:
                    budget_error = isinstance(exc, ContextBudgetError)
                    retry = attempt == 0 and not budget_error and not isinstance(exc, ModelRequestError)
                    with self.db.transaction() as db:
                        self.db.add(db,'model_call',{'provider':provider,'attempt':attempt+1,'duration_ms':round((time.monotonic()-started)*1000),
                                     'error_code':'CONTEXT_BUDGET_EXCEEDED' if budget_error else getattr(exc, 'code', 'MODEL_RESULT_INVALID')},'failed',task_id)
                        self.db.event(db,'llm.retrying' if retry else 'llm.failed',{'attempt':attempt+1},task_id=task_id,session_id=task.parent)
                    if not retry:
                        raise
                    decision_snapshot['decision_validation_feedback'] = {
                        'attempt': attempt + 1,
                        'error': str(exc) if isinstance(exc, DecisionValidationError) else '模型返回未通过JSON或业务结构校验',
                        'instruction': '上一轮结果格式或内容校验未通过。请重新返回完整JSON对象，只用decision/reason/segments；'
                            'reply须有1～8段且总字数不超过800，每段id为不同正整数，text为非空文本，'
                            'emotion使用规定枚举，action只选actions目录中的group_id或category；'
                            'before只选可用无声动作。skip的segments须为空。不要输出解释、重复字段或非有限数字。'}
            with self.lock, self.db.transaction() as db:
                task = db.get(Entity, task_id)
                if task.status != 'deciding':
                    return
                if decision['decision'] == 'skip':
                    self.db.change(task, {**task.data, 'decision': decision})
                    self.finish_task(db, task, 'skipped')
                    s = db.get(Entity, task.parent)
                    self.drop_queued(db, s, task.id)
                    return
                self.db.change(task, {**task.data, 'decision': decision}, 'preparing')
                self.db.event(db, 'llm.completed', {'attempt': attempt + 1, 'provider': provider,
                              'duration_ms': round((time.monotonic()-started)*1000, 3)}, task_id=task.id, session_id=task.parent)
            with self.db.transaction() as db:
                task = db.get(Entity, task_id)
                s = db.get(Entity, task.parent)
                avatar_id = s.data.get('avatar_id')
                assets, pools, entry = self.assets(db, avatar_id), self.check_library(db, avatar_id), s.data['entry']
                cursor = s.data.get('cursor') or entry
                recent = tuple(s.data.get('recent', ()))
                usage = tuple(sorted(s.data.get('usage', {}).items()))
            generation_deadline = None
            def cancelled():
                if self.closed or self.suspended:
                    return True
                with self.db.transaction() as db:
                    row = db.get(Entity, task_id)
                    return (self.closed or self.suspended or row is None or row.status in TERMINAL
                            or row.status not in ('preparing', 'ready', 'playing')
                            or (generation_deadline is not None and time.monotonic() > generation_deadline))
            request = PerformanceRequest(task_id,values['snapshot']['config_version'],values['snapshot']['voice'],
                                         decision['segments'],cursor,entry,int(task_id[:8],16),
                                         previous_asset_id=(recent[-1] if recent else None), recent=recent, usage=usage,
                                         scoring=values['snapshot'].get('selection_weights'),
                                         chains=tuple(values['snapshot'].get('video_chains', [])))
            def repair_cancelled():
                if generation_deadline is not None and time.monotonic() > generation_deadline:
                    raise SpeechRepairError('语音超长返修超过本句准备期限')
                if cancelled():
                    return True
                with self.db.transaction() as db:
                    session = db.get(Entity, task.parent)
                    return session is None or session.status in ('ending', 'ended', 'faulted')
            def repair_audit(state, record):
                with self.lock, self.db.transaction() as db:
                    row = db.get(Entity, task_id)
                    if row is None or row.status in TERMINAL or self.closed:
                        raise InterruptedError('拒绝迟到的时长返修记录')
                    data = copy.deepcopy(row.data)
                    history = data.setdefault('duration_repairs', [])
                    entry = next((r for r in history if r['attempt'] == record['attempt']), None)
                    if entry is None:
                        entry = {'attempt': record['attempt']}
                        history.append(entry)
                    entry.update(record, state=state)
                    data['speech_repair'] = {'state': state, 'attempt': record['attempt'],
                        'limit': SpeechDurationRepair.limit, 'segment_id': record['segment_id'],
                        'message': '语音超长，正在重新匹配回复' if state in ('started', 'proposed', 'rejected') else
                                   '语音时长匹配完成' if state == 'completed' else '语音时长调整失败'}
                    if state == 'proposed':
                        data['decision']['segments'] = [record['result_segment'] if seg['id'] == record['segment_id'] else seg
                                                       for seg in data['decision']['segments']]
                        self.db.add(db, 'model_call', {'provider': provider, 'model': model_name,
                            'purpose': 'speech_duration_repair', 'attempt': record['attempt'],
                            'duration_ms': record['duration_ms'], 'prompt_version': values.get('prompt_version', PROMPT_VERSION)},
                            'completed', task_id)
                    self.db.change(row, data)
                    self.db.event(db, 'speech.duration_repair', {'state': state, 'attempt': record['attempt'],
                        'segment_id': record['segment_id']}, task_id=task_id, session_id=row.parent)
            repair = SpeechDurationRepair(model, values['text'],
                {**values['snapshot'], 'speech_repair_simulation': self.simulation}, memory, decision['segments'],
                repair_cancelled, repair_audit, self.config['timeouts']['model_request_total_seconds'])
            if self.simulation:
                if values.get('depends_on'):
                    self.wait_generation(values['depends_on'], cancelled)
                request = self.refresh_scheduling_request(task_id, request)
                performance = PerformanceEngine(self.mock,self.store).generate(request,assets,pools,cancelled,repair=repair)
            else:
                def secret(id):
                    return self.vault.get(info[id]['key_ref']) if info[id].get('key_ref') else None
                def report(stage, metrics):
                    if self.closed:
                        return
                    with self.lock, self.db.transaction() as db:
                        row = db.get(Entity, task_id)
                        if row.status in TERMINAL:
                            return
                        self.db.event(db, 'generation.stage', {'stage': stage, **metrics},
                                      task_id=task_id, session_id=row.parent)
                # 云端语音支持并发时，整条回复可提前合成；本地单线程TTS仍逐句合成，
                # 避免首句被后句的语音合成拖住。
                tts = self.tts_client(info['tts'])
                prepared = None
                if getattr(tts, 'parallel', False) and values.get('depends_on'):
                    speech_started = time.monotonic()
                    with self.speech_lock:
                        if cancelled():
                            raise InterruptedError('语音预合成排队时任务已取消')
                        prepared = prepare_speech(request, values['snapshot'], tts, self.store, cancelled, report)
                    with self.lock, self.db.transaction() as db:
                        row = db.get(Entity, task_id)
                        if row.status not in ('preparing', 'ready', 'playing'):
                            raise InterruptedError('语音预合成后任务已取消')
                        self.db.change(row, {**row.data, 'prepared_audio': [
                            {'audio': obj, 'sample_count': samples} for obj, samples in prepared]})
                        self.db.event(db, 'generation.stage', {
                            'stage': 'speech.prepare', 'duration_ms': round((time.monotonic() - speech_started) * 1000, 3),
                            'segments': len(prepared)}, task_id=task_id, session_id=row.parent)
                # 等上一条回复完成句段规划，确保向 MuseTalk 的提交顺序与播放顺序一致。
                if values.get('depends_on'):
                    with self.lock:
                        self.dependency_waits.add(task_id)
                    try:
                        self.wait_generation(values['depends_on'], cancelled)
                    finally:
                        with self.lock:
                            self.dependency_waits.discard(task_id)
                prepared_audio = prepared
                request = self.refresh_scheduling_request(task_id, request)
                lips = LocalLipSync(info['lip_sync']['endpoint'], secret('lip_sync'))
                lips.gfpgan = values['snapshot'].get('lip_sync_options', {}).get('gfpgan', info['lip_sync'].get('gfpgan', False))
                lips.render_fps = values['snapshot'].get('lip_sync_options', {}).get(
                    'render_fps', info['lip_sync'].get('render_fps', 25))
                lips.stream_preset = info['lip_sync'].get('stream_preset', 'veryfast')
                lips.stream_crf = info['lip_sync'].get('stream_crf', 20)
                iterator = iter(stream_performance(request, values['snapshot'], assets, pools,
                    tts, lips,
                    self.store, project_path(self.config['cache']['root']), cancelled, report,
                    prepared_audio=prepared_audio, repair=repair,
                    fit_speed_max=values['snapshot'].get(
                        'fit_speed_max', self.config['choreography'].get('fit_speed_max', 1.3))))
                published = 0
                publication_failed = False
                render_ahead = self.config['scheduler'].get('render_ahead', 3)
                try:
                    while True:
                        if published < len(request.segments) and not publication_failed:
                            wait = time.monotonic()
                            last_progress = wait
                            previous_progress = None
                            # 按配置预取若干句：既不让播放端饿死，也不无限预生成。
                            while True:
                                if cancelled():
                                    raise InterruptedError('逐句任务已取消')
                                with self.db.transaction() as db:
                                    row = db.get(Entity, task_id)
                                    outstanding = sum(c['offset'] + c['plan']['end_pts'] > row.data.get('played_pts', 0)
                                                      for c in row.data.get('media_chunks', []))
                                progress = (row.status, row.data.get('played_pts', 0))
                                if progress != previous_progress:
                                    previous_progress = progress
                                    last_progress = time.monotonic()
                                if outstanding < render_ahead:
                                    break
                                if time.monotonic() - last_progress > self.config['timeouts'].get('playback_queue_wait_seconds', 600):
                                    raise TimeoutError('待播队列连续无消费进展超时')
                                time.sleep(.05)
                            if outstanding:
                                report('generation.backpressure', {'duration_ms': round((time.monotonic()-wait)*1000, 3)})
                        # 发布阶段约束本地准备；流已提交后的完成轮询只受接口响应期限约束。
                        generation_deadline = (time.monotonic() + self.config['timeouts']['model_request_total_seconds']
                                               if published < len(request.segments) and not publication_failed else None)
                        try:
                            chunk = next(iterator)
                        except StopIteration:
                            if published < len(request.segments) and not publication_failed:
                                raise ValueError('句段生成提前结束')
                            break
                        generation_deadline = None
                        if chunk.get('kind') == 'generation_failed':
                            publication_failed = True
                            self.seal_failed_generation(task_id, chunk['error'])
                            continue
                        if chunk.get('kind') == 'render_complete':
                            # 全部句段发布后按序收取口型完成事件，不阻塞已发布句段的播放。
                            self.complete_chunk(task_id, chunk['index'])
                            continue
                        self.publish_chunk(task_id, chunk)
                        published += 1
                finally:
                    close = getattr(iterator, 'close', None)
                    if close:
                        close()
                return
            segments, count, timeline = performance['segments'], performance['sample_count'], performance['plan']
            with self.lock, self.db.transaction() as db:
                task = db.get(Entity, task_id)
                if task.status != 'preparing':
                    return
                s = db.get(Entity, task.parent)
                self.db.change(task, {**task.data, 'segments': segments, 'plan': timeline,
                                     'video': performance.get('video'), 'playback_audio': performance.get('playback_audio'),
                                     'audio_layout': performance.get('audio_layout'),
                                     'original_audio_regions': performance.get('original_audio_regions', []),
                                     'ready_at': time.time(), 'simulation': self.simulation}, 'ready')
                message = db.get(Entity, task.data['message_id'])
                self.db.change(message, status='ready')
                self.db.event(db, 'plan.created', timeline, task_id=task.id, session_id=s.id)
                self.db.event(db, 'speech.segment_ready', {'samples': count, 'simulation': self.simulation}, task_id=task.id, session_id=s.id)
        except Exception as exc:
            if self.closed:
                return
            try:
                with self.lock, self.db.transaction() as db:
                    task = db.get(Entity, task_id)
                    if task and task.status not in TERMINAL:
                        self.db.change(task,{**task.data,'error_stage':'plan' if isinstance(exc,PlanError) else task.status})
                        s = db.get(Entity, task.parent)
                        if s.data.get('current') == task.id:
                            self.fault(db, s, '回复后段生成失败：' + str(exc)[:160])
                            return
                        self.finish_task(db, task, 'failed', str(exc)[:200])
                        if task.id in self.queued(s.data):
                            self.drop_queued(db, s, task.id)
                        from .video_chains import ChainPlanError
                        if isinstance(exc, PlanError) and not isinstance(exc, ChainPlanError):
                            self.fault(db, s, '默认说话路径不可用，请检查素材库')
            except Exception:
                self.suspended=True
                self.error_sink(task_id)

    def publish_chunk(self, task_id, chunk):
        """原子发布一条可播放自然句；末句以同一事务封口，消费不会提前完成任务。"""
        with self.lock, self.db.transaction() as db:
            task = db.get(Entity, task_id)
            if task.status in TERMINAL:
                raise InterruptedError('拒绝发布迟到句段')
            data = copy.deepcopy(task.data)
            chunks = data.get('media_chunks', [])
            if chunk['index'] != len(chunks):
                raise ValueError('句段发布顺序错误')
            offset, local = chunk['offset'], chunk['plan']
            chunks.append({k: chunk[k] for k in ('index', 'offset', 'final', 'plan', 'segments', 'video')})
            chunks[-1].update({k: chunk[k] for k in ('lip_job','lip_parts','lip_first_frame','lip_last_frame','render_complete','playback_audio','audio_layout','original_audio_regions') if k in chunk})
            chunks[-1]['submitted_at'] = time.time()
            timeline = copy.deepcopy(data.get('plan', local))
            if offset:
                timeline['segments'] += [{**p, 'pts': p['pts'] + offset} for p in local['segments']]
                timeline['choices'] += local['choices']
                timeline['degraded'] += local['degraded']
                gap = offset + local['speech_start'] - timeline['speech_end']
                if gap > 2 * 48000:
                    timeline['degraded'].append(f'第{chunk["index"] + 1}段前无声间隔{gap/48000:.2f}秒，超过建议2秒；保留完整动作与合法衔接')
            timeline.update(end_pts=offset + local['end_pts'], speech_end=offset + local['speech_end'],
                            end=local['end'], duration=(offset + local['end_pts']) / 48000)
            segments = data.get('segments', []) + [
                {**seg, 'audio_start': offset + local['speech_start'] + seg['audio_start'] - timeline['speech_start']}
                for seg in chunk['segments']]
            now = time.time()
            data.update(streaming=True, generation_complete=chunk['final'] and chunk.get('render_complete', True), media_chunks=chunks,
                        segments=segments, plan=timeline, video=data.get('video', chunk['video']), simulation=False,
                        ready_at=data.get('ready_at', now), last_chunk_ready_at=now)
            if chunk['final']:
                # 全部句段已按顺序提交；后续回复可以入队，不必等本回复渲染完成。
                data['planning_complete'] = True
            self.db.change(task, data, 'ready' if task.status == 'preparing' else task.status)
            message = db.get(Entity, data['message_id'])
            if message.status == 'preparing' or message.status == 'deciding':
                self.db.change(message, status='ready')
            event = 'speech.stream_submitted' if chunk.get('lip_job') else 'speech.segment_ready'
            self.db.event(db, event, {'segment_id': segments[-1]['id'], 'chunk_index': chunk['index'],
                          'samples': chunk['sample_count'], 'final': chunk['final'], 'simulation': False},
                          task_id=task_id, session_id=task.parent)
            self.db.event(db, 'plan.created', local, task_id=task_id, session_id=task.parent)

    def seal_failed_generation(self, task_id, error):
        """时长返修失败时排空已发布的完整动作；最终按失败记录，未播内容不入记忆。"""
        with self.lock, self.db.transaction() as db:
            task = db.get(Entity, task_id)
            if task.status in TERMINAL:
                raise InterruptedError('拒绝封口已结束任务')
            data = copy.deepcopy(task.data)
            chunks = data.get('media_chunks', [])
            if not chunks:
                raise SpeechRepairError(error)
            chunks[-1]['final'] = True
            # 返修失败后不会再有新分块；已发布分块就是最终可播范围，封口后可正常结束消费确认。
            data.update(planning_complete=True, generation_error=error, generation_complete=True)
            if data.get('speech_repair'):
                data['speech_repair'] = {**data['speech_repair'], 'state': 'failed', 'message': '语音时长调整失败'}
            self.db.change(task, data)
            covered = max((chunk.get('offset', 0) + chunk.get('plan', {}).get('end_pts', 0)
                           for chunk in chunks), default=0)
            consumed = bool(covered and data.get('played_pts', 0) >= covered)
            if consumed:
                # 已发布范围已全部消费，在同一事务内结束为失败，避免页面临时看到“已播但未结束”。
                self.finish_task(db, task, 'failed', error)
                session = db.get(Entity, task.parent)
                if session and session.data.get('current') == task_id:
                    memory = session.data.get('memory', []) + [{
                        'message': data.get('text', ''),
                        'reply': [seg['text'] for seg in data.get('segments', [])],
                        'complete': False}]
                    values = {**session.data, 'current': None, 'memory': memory[-20:],
                              'cursor': data['plan']['end']}
                    if session.status == 'ending':
                        values['ended_at'] = time.time()
                    self.db.change(session, values,
                                   'ended' if session.status == 'ending' else session.status)
                    self.db.event(db, 'playback.ended', task_id=task.id, session_id=session.id)
        if not consumed and data['generation_complete']:
            self.complete_chunk(task_id, len(chunks) - 1)

    def complete_chunk(self, task_id, index):
        with self.lock, self.db.transaction() as db:
            task = db.get(Entity, task_id)
            if task.status in TERMINAL:
                return
            data = copy.deepcopy(task.data)
            chunk = data['media_chunks'][index]
            chunk['render_complete'] = True
            if chunk['final']:
                data['generation_complete'] = True
            self.db.change(task, data)
            self.db.event(db, 'speech.render_completed', {'chunk_index': index}, task_id=task_id, session_id=task.parent)
            s = db.get(Entity, task.parent)
            finished = data['generation_complete'] and data.get('played_pts', 0) == data['plan']['end_pts'] and s.data.get('current') == task_id
            epoch = s.data['epoch']
        if finished:
            # 重用已持久化消费确认，仅补齐渲染完成条件，不增加已播范围。
            from .schemas import PlaybackAck
            self.acknowledge(PlaybackAck(epoch=epoch, task_id=task_id, played_pts=data['played_pts'],
                                        clock_quality=data.get('clock_quality', 'estimated'), chunk_index=index))

    def fault(self, db, session, reason):
        data = session.data.copy()
        if data.get('current'):
            current = db.get(Entity,data['current'])
            spoken = [seg['text'] for seg in current.data.get('segments',[]) if seg['id'] in current.data.get('played_segments',[])]
            if spoken:
                data['memory'] = (data['memory'] + [{'message':current.data['text'],'reply':spoken,'complete':False}])[-20:]
        for id in ([data.get('current')] if data.get('current') else []) + self.queued(data):
            task = db.get(Entity, id)
            if task:
                self.finish_task(db, task, 'failed', reason)
        data['current'] = None
        self.set_queue(data, [])
        self.db.change(session, {**data, 'error': reason}, 'faulted')
        self.db.event(db, 'session.faulted', {'reason': reason}, session_id=session.id)

    def idle_selected(self, values):
        """记录工作台实际选择的待机片段，便于复盘边界等待与避重结果。"""
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            if not s or s.data['epoch'] != values.epoch:
                raise ValueError('旧代次待机选择已拒绝')
            asset = db.get(Entity, values.asset_id)
            idle_pool = s.data.get('idle_pool') or []
            if (asset is None or asset.kind != 'asset' or asset.status != 'available'
                    or not asset.data.get('enabled')
                    or self.owner_id(db, asset.data) != s.data.get('avatar_id', 'avatar')
                    or (asset.data.get('purpose') not in ('idle', 'idle_breath') and values.asset_id not in idle_pool)):
                raise ValueError('待机片段不存在或不可用')
            if values.selection_id:
                receipt = db.scalar(select(Receipt).where(Receipt.scope == 'idle:' + s.id,
                                                         Receipt.key == values.selection_id))
                if receipt:
                    return receipt.result
                db.add(Receipt(scope='idle:' + s.id, key=values.selection_id, result={'ok': True}))
            usage = dict(s.data.get('usage', {}))
            usage[asset.id] = usage.get(asset.id, 0) + 1
            self.db.change(s, {**s.data, 'usage': usage,
                              'recent': (list(s.data.get('recent', [])) + [asset.id])[-3:]})
            self.db.event(db, 'playback.idle_selected', {
                'asset_id': values.asset_id, 'group_id': asset.group_id, 'start': values.start, 'end': values.end,
                'duration': values.duration, 'choice': values.choice}, session_id=s.id)
            return {'ok': True}

    def wake_all(self):
        """唤醒控制循环和订阅的后台队列；只在状态真正变化时调用。"""
        self.wake.set()
        for hook in list(self.wake_hooks):
            try:
                hook()
            except Exception:
                pass

    def acknowledge(self, ack):
        self.wake_all()
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            if not s or ack.epoch != s.data['epoch'] or ack.task_id != s.data.get('current'):
                raise ValueError('旧代次或任务消费确认已拒绝')
            task = db.get(Entity, ack.task_id)
            if task.status not in ('ready','playing'):
                raise ValueError('任务尚未播放')
            if ack.played_pts < task.data.get('played_pts', 0) or ack.played_pts > task.data['plan']['end_pts']:
                raise ValueError('消费位置倒退或越界')
            if task.data.get('streaming') and ack.chunk_index is not None:
                chunks = task.data['media_chunks']
                if ack.chunk_index >= len(chunks):
                    raise ValueError('句段尚未发布')
                chunk = chunks[ack.chunk_index]
                if not chunk['offset'] <= ack.played_pts <= chunk['offset'] + chunk['plan']['end_pts']:
                    raise ValueError('句段消费位置越界')
                if task.data.get('played_pts', 0) < chunk['offset']:
                    raise ValueError('前句尚未消费完成')
                if ack.chunk_index < task.data.get('playing_chunk_index', 0):
                    return {'ok': True, 'stale': True}  # 相同PTS的旧句迟到确认，不回退阶段。
            if ack.played_pts > task.data.get('played_pts', 0):
                self.heartbeat = time.monotonic()
            data = {k: v for k, v in task.data.items() if k not in
                    ('player_state', 'player_state_received_at', 'player_state_logged_at')}
            data.update(played_pts=ack.played_pts, clock_quality=ack.clock_quality)
            if ack.player_state is not None:
                state = ack.player_state.model_dump()
                logged_at, _ = self.db.runtime.latest('playback.device_state', task.id)
                if logged_at is None or time.time() - logged_at >= 1 or ack.fault:
                    self.db.event(db, 'playback.device_state', {'player_state': state,
                                  'played_pts': ack.played_pts, 'end_pts': data['plan']['end_pts'],
                                  'chunk_index': ack.chunk_index}, task_id=task.id, session_id=s.id)
            if ack.buffering:
                data['buffering_since'] = data.get('buffering_since') or time.monotonic()
            else:
                data.pop('buffering_since', None)
            if ack.chunk_index is not None and task.data.get('streaming'):
                if ack.chunk_index != task.data.get('playing_chunk_index', 0):
                    # 前句完整消费后首次进入后句：阶段计时重置一次，不增加消费PTS。
                    data['playback_phase_started'] = time.monotonic()
                    self.db.event(db, 'playback.chunk_started', {'chunk_index': ack.chunk_index,
                                  'played_pts': ack.played_pts}, task_id=task.id, session_id=s.id)
                data['playing_chunk_index'] = ack.chunk_index
            if ack.played_pts > 0 and not data.get('started_at'):
                data['started_at'] = time.time()
                self.db.event(db, 'playback.started', {'clock_quality': ack.clock_quality}, task_id=task.id, session_id=s.id)
            played_segments = [seg['id'] for seg in data['segments']
                               if ack.played_pts >= data['plan']['speech_start'] + seg['audio_start'] + seg['sample_count']]
            data['played_segments'] = played_segments
            # 按片段真正开始消费记一次，重复ACK、故障与任务完成均不重复计数。
            recorded = set(data.get('played_asset_indices', []))
            usage = dict(s.data.get('usage', {}))
            recent = list(s.data.get('recent', []))
            for index, segment in enumerate(data['plan']['segments']):
                if index not in recorded and segment['pts'] < ack.played_pts:
                    asset_id = segment['asset_id']
                    usage[asset_id] = usage.get(asset_id, 0) + 1
                    recent = (recent + [asset_id])[-3:]
                    recorded.add(index)
            data['played_asset_indices'] = sorted(recorded)
            if usage != s.data.get('usage', {}) or recent != s.data.get('recent', []):
                self.db.change(s, {**s.data, 'usage': usage, 'recent': recent})
            new_status = ('playing' if ack.played_pts > 0 and task.status not in TERMINAL
                          else task.status)
            if data != task.data or new_status != task.status:
                self.db.change(task, data, new_status)
            if ack.fault:
                self.fault(db,s,ack.fault)
                return {'ok':False}
            if ack.played_pts>0:
                message=db.get(Entity,task.data['message_id'])
                if message.status!='playing':self.db.change(message,status='playing')
            if ack.played_pts == data['plan']['end_pts'] and data.get('generation_complete', True):
                error = data.get('generation_error')
                self.finish_task(db, task, 'failed' if error else 'completed', error)
                memory = s.data['memory'] + [{'message': data['text'], 'reply': [seg['text'] for seg in data['segments']], 'complete': not bool(error)}]
                sdata = {**s.data, 'current': None, 'memory': memory[-20:], 'cursor': data['plan']['end'],
                         'recent': recent, 'usage': usage}
                if s.status=='ending':sdata['ended_at']=time.time()
                self.db.change(s, sdata, 'ended' if s.status == 'ending' else s.status)
                self.db.event(db, 'playback.ended', task_id=task.id, session_id=s.id)
            return {'ok': True}

    def status(self):
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            data = dump(s) if s else None
            current = db.get(Entity, s.data.get('current')) if s and s.data.get('current') else None
            queue_tasks = [db.get(Entity, id) for id in (self.queued(s.data) if s else [])]
            next_task = queue_tasks[0] if queue_tasks else None
            overlay = ''
            if current and self.avatar(db).data['overlay']:
                p = current.data['plan']
                pts = current.data.get('played_pts', 0)
                voiced = any(p['speech_start'] + seg['audio_start'] <= pts < p['speech_start'] + seg['audio_start'] + seg['sample_count']
                             for seg in current.data.get('segments', []))
                if current.data.get('streaming'):
                    index = current.data.get('playing_chunk_index', 0)
                    chunk = current.data['media_chunks'][index]
                    local = pts - chunk['offset']
                    voiced = chunk['plan']['speech_start'] <= local < chunk['plan']['speech_end']
                if voiced and current.data.get('started_at'):
                    overlay = current.data['text'][:80] + ('…' if len(current.data['text']) > 80 else '')
            # 会话已冻结待机池；状态查询只读冻结值，避免每次轮询重算全部素材的图回路。
            idle_ids = (s.data.get('idle_pool') or []) if s and not self.simulation else []
            failures = [t for t in self.db.list(db, 'task', s.id) if t.status == 'failed'] if s else []
            latest_failure = max(failures, key=lambda t: t.data.get('ended_at', 0), default=None)
            candidates = [m for m in self.db.list(db, 'message', s.id) if m.status == 'candidate'] if s else []
            candidates.sort(key=lambda m: (m.data.get('received_at', m.created), m.id))
            reply_items = [{'id': m.id, 'text': m.data.get('text', ''),
                            'received_at': m.data.get('received_at', m.created)} for m in candidates]
            speech_items, render_items = [], []
            waiting_items = [{'id': t.id, 'text': t.data.get('text', ''), 'status': t.status}
                             for t in queue_tasks if t]
            for task in ([current] if current else []) + [t for t in queue_tasks if t]:
                if not task.data.get('streaming'):
                    continue
                chunks = task.data.get('media_chunks') or []
                prepared = task.data.get('prepared_audio') or []
                decided = (task.data.get('decision') or {}).get('segments') or []
                for index, segment in enumerate(decided):
                    if index >= len(chunks):
                        speech_items.append({'task_id': task.id, 'index': index, 'text': segment.get('text', ''),
                                             'state': 'synthesized' if index < len(prepared) else 'synthesizing'})
                for chunk in chunks:
                    if chunk.get('lip_job') and not chunk.get('render_complete'):
                        render_items.append({'task_id': task.id, 'index': chunk['index'],
                                             'job': chunk['lip_job'], 'state': 'rendering'})
            queues = {
                'reply': {'count': len(reply_items), 'items': reply_items},
                'waiting': {'count': len(waiting_items), 'items': waiting_items},
                'speech': {'count': len(speech_items), 'items': speech_items},
                'render': {'count': len(render_items), 'items': render_items}}
            # 标签与待机清单只需要素材行的少量字段；不能走带启用原因、组规则和资格计算的完整素材输出。
            asset_rows = self.db.list(db, 'asset')
            asset_labels, idle_clips = {}, []
            for row in asset_rows:
                item = row.data
                asset_labels[row.id] = {'name': item.get('name') or item.get('filename') or row.id,
                                        'group_id': group_key({'id': row.id, 'group_id': row.group_id}),
                                        'code': item.get('code') or self.asset_code(row.id)}
                if row.id in idle_ids:
                    idle_clips.append({'id': row.id,
                                       **{k: item.get(k) for k in ('object', 'proxy', 'start', 'end', 'trim_start',
                                                                   'duration', 'allow_self_loop', 'purpose', 'group_id', 'reverse_job',
                                                                   'has_original_audio', 'original_audio_types',
                                                                   'original_audio_description', 'original_audio_source')}})
            return {'simulation': self.simulation, 'session': data, 'current': dump(current) if current else None,
                    'selection_weights': self.playback_settings(db)['selection_weights'],
                    'stream_settings': {'startup_ms': self.config['media']['startup_buffer_ms'],
                                        'stall_seconds': self.config['timeouts']['model_first_chunk_seconds'],
                                        'cold_start_seconds': self.config['timeouts'].get('model_cold_start_seconds', 90)},
                    'task_error': latest_failure.data.get('error') if latest_failure else None,
                    'next': dump(next_task) if next_task else None, 'overlay': overlay, 'test_active': self.test_active,
                    'queues': queues, 'asset_labels': asset_labels,
                    'initial_idle': s.data.get('initial_idle', '') if s else '',
                    'avatar': dump(self.avatar(db)),
                    'idle_clips': idle_clips}
