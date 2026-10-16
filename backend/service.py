"""单所有者业务服务；事务只覆盖状态，模型计算在事务外。"""
import copy
import io
import time
import threading
from sqlalchemy import select
from .database import Database, Entity, Event, Receipt, dump, uid
from .schemas import Avatar, AssetEdit
from .choreography import inspect_pools, path, plan, usable, PlanError
from .storage import create_store
from .credentials import Vault
from .config import project_path
from .adapters import MockModels, DeepSeek, PROMPT_VERSION
from . import media
from .generation import PerformanceEngine, PerformanceRequest

ACTIVE = {'running', 'pausing', 'paused', 'ending', 'faulted'}
TERMINAL = {'completed', 'failed', 'cancelled', 'skipped'}


class Service:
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
        self.suspended = False
        self.error_sink=lambda task_id:None

    def initialize(self):
        with self.db.transaction() as db:
            # 强制schema已迁移，启动不隐式建表。
            list(db.scalars(select(Entity).limit(1)))
            if not db.get(Entity, 'avatar'):
                self.db.add(db, 'avatar', Avatar().model_dump(), id='avatar')
                self.db.add(db, 'pose', {'name': '自然正面', 'reference': None}, id='A')
                for kind in ('llm', 'tts', 'lip_sync'):
                    self.db.add(db, 'service', {'provider': 'mock' if self.simulation else self.config['models'][kind]['provider'],
                                              'endpoint': '', 'model': '', 'key_ref': None, 'checked': False,
                                              'summary': '未检查', 'checked_at': None}, id=kind)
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

    def active(self, db):
        return next((s for s in self.db.list(db, 'session') if s.status in ACTIVE), None)

    def unlocked(self, db):
        if self.active(db):
            raise ValueError('请结束会话后修改')

    def avatar(self, db):
        return db.get(Entity, 'avatar')

    def assets(self, db):
        return [dump(a) for a in self.db.list(db, 'asset') if a.status != 'removed']

    def save_avatar(self, values):
        with self.lock, self.db.transaction() as db:
            row = self.avatar(db)
            values = Avatar.model_validate(values).model_dump()
            if self.active(db) and any(values[k] != row.data[k] for k in ('name', 'idle_pool', 'speaking_pool')):
                raise ValueError('会话期间名称及素材池只读')
            tts = db.get(Entity, 'tts')
            if values['voice'] and values['voice_service_version'] != tts.version:
                raise ValueError('TTS配置已变化，请重新选择音色')
            self.db.add(db, 'config_version', {'config_version': row.version + 1, **values}, parent='avatar')
            self.db.change(row, values)
            self.db.event(db, 'avatar.saved', {'config_version': row.version})
            return dump(row)

    def check_library(self, db):
        avatar = self.avatar(db).data
        return inspect_pools(self.assets(db), avatar['idle_pool'], avatar['speaking_pool'])

    def readiness(self, db):
        avatar = self.avatar(db)
        errors = []
        if not all(avatar.data[k] for k in ('name', 'persona', 'voice')):
            errors.append('请填写名称、人设和音色')
        if self.simulation and avatar.data['voice'] not in self.mock.capabilities['voices']:
            errors.append('请选择当前模拟服务支持的音色')
        for id in ('llm', 'tts', 'lip_sync'):
            s = db.get(Entity, id)
            if not s.data['checked']:
                errors.append(id + ' 服务尚未检查')
            if self.simulation and s.data['provider'] != 'mock':
                errors.append('模拟模式只使用明确的mock服务')
        if avatar.data['voice_service_version'] != db.get(Entity, 'tts').version:
            errors.append('服务变化后须重新选择音色')
        # 重新核对本地/远程对象存在，不沿用失效检查。
        for a in self.db.list(db, 'asset'):
            if a.data.get('enabled'):
                try:
                    self.store.stat(a.data['object']['key'])
                except Exception:
                    self.db.change(a, {**a.data, 'error': '源文件缺失', 'lip_ready': False}, 'unavailable')
        library = self.check_library(db)
        errors.extend(library['errors'])
        return {'ok': not errors, 'errors': errors, 'library': library, 'simulation': self.simulation}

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
            allowed = {'llm': {'mock', 'deepseek'}, 'tts': {'mock'}, 'lip_sync': {'mock'}}
            if values.provider not in allowed[id] or (values.provider == 'mock' and not self.simulation):
                raise ValueError('该适配器尚未实现或当前模式不支持')
            if values.provider != 'mock':
                from urllib.parse import urlparse
                url = urlparse(values.endpoint)
                if url.scheme != 'https' or not url.hostname or not values.model:
                    raise ValueError('第三方服务要求有效HTTPS地址及模型名')
            ref = row.data.get('key_ref')
            if values.clear_key:
                ref = None
            elif values.api_key is not None:
                ref = self.vault.put(values.api_key)
            self.db.change(row, {'provider': values.provider, 'endpoint': values.endpoint, 'model': values.model,
                                 'key_ref': ref, 'checked': False, 'summary': '未检查', 'checked_at': None})
            self.db.event(db, 'service.saved', {'service': id, 'version': row.version})
            return self.public_service(row)

    @staticmethod
    def public_service(row):
        result = dump(row)
        result['has_key'] = bool(result.pop('key_ref', None))
        return result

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
                if not old and len(self.db.list(db, 'asset', batch_id)) >= self.config['imports']['max_batch_files']:
                    raise ValueError('批次文件数超限')
                defaults = batch.data.get('defaults', {})
            try:
                if not filename.lower().endswith('.mp4'):
                    raise ValueError('仅支持MP4视频')
                obj = self.store.put(stream, self.config['imports']['max_file_mb'] * 1024**2)
                metadata = media.probe(self.store.path(obj['key']))
                head = media.endpoint(self.store.path(obj['key']), 0, self.store)
                tail = media.endpoint(self.store.path(obj['key']), max(0, metadata['duration'] - 1 / metadata['fps']), self.store)
                purpose = defaults.get('purpose', 'interaction')
                values = AssetEdit(name=filename.rsplit('.', 1)[0][:50], purpose=purpose,
                                   allow_speech=purpose != 'transition').model_dump()
                for field in ('category','emotions','start','end'):
                    if field in defaults:values[field]=defaults[field]
                values.pop('manual_overrides',None)
                data = {**values, **metadata, 'trim_end': metadata['duration'], 'object': obj,
                        'head': head, 'tail': tail, 'enabled': False, 'lip_ready': False,
                        'simulation': self.simulation, 'filename': filename, 'overrides': []}
                status = 'incomplete'
            except Exception as exc:
                data, status = {'filename': filename, 'error': str(exc)[:200], 'enabled': False}, 'failed'
            with self.db.transaction() as db:
                old = db.get(Entity, item_id)
                if old:
                    self.db.change(old, data, status)
                    row = old
                else:
                    row = self.db.add(db, 'asset', data, status, parent=batch_id, id=item_id)
                self.db.event(db, 'import.item_' + status, {'batch_id': batch_id, 'asset_id': item_id})
                return dump(row)

    def edit_asset(self, id, values):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or not row.data.get('object'):
                raise ValueError('素材不存在或导入失败')
            v = values.model_dump()
            manual=set(v.pop('manual_overrides',[]))
            old = row.data
            for field in ('name','purpose','category','emotions','description','start','end','allow_speech'):
                if v[field]!=old.get(field):manual.add(field)
            if v['purpose']!=old['purpose'] and 'allow_speech' not in set(old.get('overrides',[]))|manual:
                v['allow_speech']=v['purpose']!='transition'
            end = v['trim_end'] or old['source_duration']
            if not v['trim_start'] < end <= old['source_duration'] or v['speed_min'] > v['speed_max']:
                raise ValueError('裁剪或速度范围非法')
            if v['allow_self_loop'] and not (v['natural_loop_confirmed'] and v['start'] == v['end']):
                raise ValueError('单片段循环必须独立确认自然回绕与端点姿态')
            references = {}
            for side in ('start', 'end'):
                p = db.get(Entity, v[side]) if v[side] else None
                if v['confirmed'] and (p is None or p.kind != 'pose' or not p.data.get('reference')):
                    raise ValueError('确认端点前须绑定有效姿态参考图')
                if p:
                    references[side] = p.version
            changed_trim = v['trim_start'] != old.get('trim_start', 0) or end != old.get('trim_end')
            head, tail = old['head'], old['tail']
            if changed_trim:
                source = self.store.path(old['object']['key'])
                head = media.endpoint(source, v['trim_start'], self.store)
                tail = media.endpoint(source, max(v['trim_start'], end - 1 / old['fps']), self.store)
                v['confirmed'] = False
            data = {**old, **v, 'trim_end': end, 'duration': end - v['trim_start'], 'head': head, 'tail': tail,
                    'pose_versions': references, 'enabled': False, 'lip_ready': False,
                    'overrides': sorted(set(old.get('overrides',[]))|manual), 'error': None}
            self.db.add(db, 'asset_version', {'asset_id': id, 'version': row.version, **old}, parent=id)
            self.db.change(row, data, 'unchecked' if v['confirmed'] else 'incomplete')
            self.db.event(db, 'asset.endpoint_confirmed' if v['confirmed'] else 'asset.edited', {'asset_id': id, 'version': row.version})
            return dump(row)

    def check_asset(self, id):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, id)
            if row is None or row.kind != 'asset' or not row.data.get('object'):
                raise ValueError('素材不存在')
            errors = []
            try:
                self.store.stat(row.data['object']['key'])
            except Exception:
                errors.append('源文件缺失，请重新导入')
            if not row.data.get('confirmed'):
                errors.append('请确认实际首尾与姿态参考图')
            if row.data['purpose'] == 'idle' and row.data['duration'] > 3:
                errors.append('需裁剪至3秒以内')
            if not self.simulation and row.data['allow_speech']:
                errors.append('真实口型尚未准备')
            batch=db.get(Entity,row.parent) if row.parent else None
            auto_enable=bool(batch and batch.data.get('auto_enable'))
            data = {**row.data, 'error': '；'.join(errors), 'lip_ready': not errors and self.simulation and row.data['allow_speech'],
                    'enabled':not errors and auto_enable,
                    'simulation': self.simulation, 'cache_key': f'{id}-{row.version}-mock-1' if self.simulation else None}
            self.db.change(row, data, 'unavailable' if errors else 'available')
            self.db.event(db, 'asset.checked', {'asset_id': id, 'errors': errors, 'simulation': self.simulation})
            return dump(row)

    def start(self, key):
        with self.lock, self.db.transaction() as db:
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'start', Receipt.key == key))
            if receipt:
                return receipt.result
            if self.test_active or self.preview_active:
                raise ValueError('请先退出编排测试')
            if self.active(db):
                raise ValueError('已有活动会话')
            ready = self.readiness(db)
            if not ready['ok']:
                raise ValueError('；'.join(ready['errors']))
            now = time.time()
            row = self.db.add(db, 'session', {'epoch': uid(), 'entry': ready['library']['entry'], 'cursor': ready['library']['entry'],
                             'memory': [], 'current': None, 'next': None, 'end_deadline': None,
                             'simulation': self.simulation, 'started_at': now}, 'running')
            self.heartbeat = time.monotonic()
            self.db.event(db, 'session.started', {'simulation': self.simulation}, session_id=row.id)
            result = dump(row)
            db.add(Receipt(scope='start', key=key, result=result))
            return result

    def command(self, action):
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            if not s:
                raise ValueError('没有活动会话')
            data = s.data.copy()
            if action == 'pause' and s.status == 'running':
                state = 'pausing' if data.get('current') or data.get('next') else 'paused'
            elif action == 'resume' and s.status in ('paused', 'faulted'):
                readiness = self.readiness(db)
                if not readiness['ok']:
                    raise ValueError('；'.join(readiness['errors']))
                self.heartbeat = time.monotonic()
                state = 'running'
            elif action == 'end':
                if data.get('next'):
                    task = db.get(Entity, data['next'])
                    self.finish_task(db, task, 'cancelled', '结束会话取消未播任务')
                    data['next'] = None
                state = 'ending' if data.get('current') else 'ended'
                current = db.get(Entity, data['current']) if data.get('current') else None
                remaining = (current.data.get('plan', {}).get('end_pts', 0) - current.data.get('played_pts', 0)) / 48000 if current else 0
                data['end_deadline'] = time.monotonic() + min(self.config['timeouts']['end_hard_limit_seconds'],
                                               max(0, remaining) + self.config['timeouts']['end_grace_seconds'])
                if state == 'ended':
                    data['ended_at'] = time.time()
            else:
                raise ValueError('当前状态不支持该操作')
            self.db.change(s, data, state)
            self.db.event(db, 'session.' + state, session_id=s.id)
            return dump(s)

    def finish_task(self, db, task, status, error=None):
        if task.status in TERMINAL:
            return
        self.db.change(task, {**task.data, 'ended_at': time.time(), 'error': error}, status)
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
            for old in candidates[:-self.config['scheduler']['candidate_limit']]:
                self.db.change(old, status='evicted')
            self.db.event(db, 'message.received', {'message_id': row.id}, session_id=session.id)
            result = dump(row)
            db.add(Receipt(scope=scope, key=key, result=result))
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
                for id in (data.get('current'), data.get('next')):
                    if id:
                        self.finish_task(db, db.get(Entity, id), 'failed', '结束超时')
                self.db.change(s, {**data, 'current': None, 'next': None, 'ended_at': time.time(), 'error': '结束超时，异常终止'}, 'ended')
                self.db.event(db, 'session.end_timeout', session_id=s.id)
                return
            if s.status in ('running','pausing','ending') and data.get('current') and time.monotonic() - self.heartbeat > self.config['timeouts']['playback_no_progress_seconds']:
                self.fault(db, s, '播放器消费无进展或连接中断')
                if data.get('end_deadline'):
                    self.db.change(s, {**s.data, 'ended_at':time.time()}, 'ended')
                return
            if data.get('next'):
                waiting = db.get(Entity, data['next'])
                if waiting.status in ('deciding','preparing') and time.time() - waiting.data['accepted_at'] > self.config['timeouts']['model_request_total_seconds']:
                    self.finish_task(db, waiting, 'failed', '模型完整请求超时，迟到结果将被拒绝')
                    data['next'] = None
            for m in self.db.list(db, 'message', s.id):
                if m.status == 'candidate' and time.time() - m.created >= self.config['scheduler']['message_ttl_seconds']:
                    self.db.change(m, status='expired')
                    self.db.event(db, 'message.expired', {'message_id': m.id}, session_id=s.id)
            if not data.get('current') and data.get('next'):
                task = db.get(Entity, data['next'])
                if task.status == 'ready' and s.status in ('running', 'pausing'):
                    # 开播请求只在当前空位；实际started时间由消费确认写入。
                    data['current'], data['next'] = task.id, None
                    self.db.change(task, {**task.data, 'played_pts': 0, 'offered_at':time.time()})
                    self.heartbeat = time.monotonic()
                    self.db.event(db, 'playback.offered', task_id=task.id, session_id=s.id)
            if s.status == 'pausing' and not data.get('current') and not data.get('next'):
                self.db.change(s, data, 'paused')
                self.db.event(db, 'session.paused', session_id=s.id)
                return
            if s.status == 'running' and not data.get('next'):
                candidates = [m for m in self.db.list(db, 'message', s.id) if m.status == 'candidate']
                if candidates:
                    m = candidates[-1]
                    avatar = self.avatar(db)
                    snapshot = {**copy.deepcopy(avatar.data), 'config_version': avatar.version}
                    task = self.db.add(db, 'task', {'message_id': m.id, 'text': m.data['text'], 'snapshot': snapshot,
                                                  'accepted_at': time.time(), 'prompt_version': PROMPT_VERSION,
                                                  'depends_on': data.get('current'), 'played_pts': 0, 'played_segments': []}, 'deciding', s.id)
                    self.db.change(m, status='deciding')
                    data['next'] = task.id
                    selected = task.id
                    self.db.event(db, 'message.accepted', {'message_id': m.id, 'config_version': avatar.version}, task_id=task.id, session_id=s.id)
            self.db.change(s, data)
        if selected:
            # 单独线程；准备位不会随较新候选替换。
            threading.Thread(target=self.prepare, args=(selected,), daemon=True).start()

    def prepare(self, task_id):
        try:
            with self.db.transaction() as db:
                task = db.get(Entity, task_id)
                s = db.get(Entity, task.parent)
                values, memory = copy.deepcopy(task.data), copy.deepcopy(s.data['memory'])
                rounds=values['snapshot']['memory_rounds']
                memory=memory[-rounds:] if rounds else []
                if not self.simulation:
                    raise ValueError('真实模型媒体桥尚未完成，禁止以模拟生成冒充真实模式')
            decision = None
            for attempt in range(2):
                started=time.monotonic()
                try:
                    decision = self.mock.decide(values['text'], values['snapshot'], memory)
                    with self.db.transaction() as db:
                        self.db.add(db,'model_call',{'provider':'mock','model':'simulation-1','config_version':values['snapshot']['config_version'],
                                      'attempt':attempt+1,'duration_ms':round((time.monotonic()-started)*1000),'prompt_version':PROMPT_VERSION,
                                      'usage':None,'cache_usage':None},'completed',task_id)
                    break
                except ValueError:
                    with self.db.transaction() as db:
                        self.db.add(db,'model_call',{'provider':'mock','attempt':attempt+1,'duration_ms':round((time.monotonic()-started)*1000),
                                     'error_code':'MODEL_RESULT_INVALID'},'failed',task_id)
                        self.db.event(db,'llm.retrying' if attempt==0 else 'llm.failed',{'attempt':attempt+1},task_id=task_id,session_id=task.parent)
                    if attempt:
                        raise
            with self.lock, self.db.transaction() as db:
                task = db.get(Entity, task_id)
                if task.status != 'deciding':
                    return
                if decision['decision'] == 'skip':
                    self.db.change(task, {**task.data, 'decision': decision})
                    self.finish_task(db, task, 'skipped')
                    s = db.get(Entity, task.parent)
                    self.db.change(s, {**s.data, 'next': None})
                    return
                self.db.change(task, {**task.data, 'decision': decision}, 'preparing')
                self.db.event(db, 'llm.completed', {'attempt': attempt + 1, 'provider': 'mock'}, task_id=task.id, session_id=task.parent)
            with self.db.transaction() as db:
                task = db.get(Entity, task_id)
                s = db.get(Entity, task.parent)
                assets, pools, entry = self.assets(db), self.check_library(db), s.data['entry']
            def cancelled():
                with self.db.transaction() as db:
                    return self.closed or self.suspended or db.get(Entity,task_id).status != 'preparing'
            performance = PerformanceEngine(self.mock,self.store).generate(
                PerformanceRequest(task_id,values['snapshot']['config_version'],values['snapshot']['voice'],
                                   decision['segments'],entry,entry,int(task_id[:8],16)),assets,pools,cancelled)
            segments, count, timeline = performance['segments'], performance['sample_count'], performance['plan']
            with self.lock, self.db.transaction() as db:
                task = db.get(Entity, task_id)
                if task.status != 'preparing':
                    return
                s = db.get(Entity, task.parent)
                self.db.change(task, {**task.data, 'segments': segments, 'plan': timeline,
                                     'ready_at': time.time(), 'simulation': True}, 'ready')
                message = db.get(Entity, task.data['message_id'])
                self.db.change(message, status='ready')
                self.db.event(db, 'plan.created', timeline, task_id=task.id, session_id=s.id)
                self.db.event(db, 'speech.segment_ready', {'samples': count, 'simulation': True}, task_id=task.id, session_id=s.id)
        except Exception as exc:
            try:
                with self.lock, self.db.transaction() as db:
                    task = db.get(Entity, task_id)
                    if task and task.status not in TERMINAL:
                        self.db.change(task,{**task.data,'error_stage':'plan' if isinstance(exc,PlanError) else task.status})
                        self.finish_task(db, task, 'failed', str(exc)[:200])
                        s = db.get(Entity, task.parent)
                        if s.data.get('next') == task.id:
                            self.db.change(s, {**s.data, 'next': None})
                        if isinstance(exc, PlanError):
                            self.fault(db, s, '默认说话路径不可用，请检查素材库')
            except Exception:
                self.suspended=True
                self.error_sink(task_id)

    def fault(self, db, session, reason):
        data = session.data.copy()
        if data.get('current'):
            current = db.get(Entity,data['current'])
            spoken = [seg['text'] for seg in current.data.get('segments',[]) if seg['id'] in current.data.get('played_segments',[])]
            if spoken:
                data['memory'] = (data['memory'] + [{'message':current.data['text'],'reply':spoken,'complete':False}])[-20:]
        for slot in ('current', 'next'):
            if data.get(slot):
                self.finish_task(db, db.get(Entity, data[slot]), 'failed', reason)
                data[slot] = None
        self.db.change(session, {**data, 'error': reason}, 'faulted')
        self.db.event(db, 'session.faulted', {'reason': reason}, session_id=session.id)

    def acknowledge(self, ack):
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            if not s or ack.epoch != s.data['epoch'] or ack.task_id != s.data.get('current'):
                raise ValueError('旧代次或任务消费确认已拒绝')
            task = db.get(Entity, ack.task_id)
            if task.status not in ('ready','playing'):
                raise ValueError('任务尚未播放')
            if ack.played_pts < task.data.get('played_pts', 0) or ack.played_pts > task.data['plan']['end_pts']:
                raise ValueError('消费位置倒退或越界')
            if ack.played_pts > task.data.get('played_pts', 0):
                self.heartbeat = time.monotonic()
            data = {**task.data, 'played_pts': ack.played_pts, 'clock_quality': ack.clock_quality}
            if ack.played_pts > 0 and not data.get('started_at'):
                data['started_at'] = time.time()
                self.db.event(db, 'playback.started', {'clock_quality': ack.clock_quality}, task_id=task.id, session_id=s.id)
            played_segments = [seg['id'] for seg in data['segments']
                               if ack.played_pts >= data['plan']['speech_start'] + seg['audio_start'] + seg['sample_count']]
            data['played_segments'] = played_segments
            self.db.change(task, data, 'playing' if ack.played_pts>0 else task.status)
            if ack.fault:
                self.fault(db,s,ack.fault)
                return {'ok':False}
            if ack.played_pts>0:
                message=db.get(Entity,task.data['message_id'])
                if message.status!='playing':self.db.change(message,status='playing')
            if ack.played_pts == data['plan']['end_pts']:
                self.finish_task(db, task, 'completed')
                memory = s.data['memory'] + [{'message': data['text'], 'reply': [seg['text'] for seg in data['segments']], 'complete': True}]
                sdata = {**s.data, 'current': None, 'memory': memory[-20:], 'cursor': data['plan']['end']}
                if s.status=='ending':sdata['ended_at']=time.time()
                self.db.change(s, sdata, 'ended' if s.status == 'ending' else s.status)
                self.db.event(db, 'playback.ended', task_id=task.id, session_id=s.id)
            return {'ok': True}

    def status(self):
        with self.lock, self.db.transaction() as db:
            s = self.active(db)
            data = dump(s) if s else None
            current = db.get(Entity, s.data.get('current')) if s and s.data.get('current') else None
            next_task = db.get(Entity, s.data.get('next')) if s and s.data.get('next') else None
            overlay = ''
            if current and self.avatar(db).data['overlay']:
                p = current.data['plan']
                if p['speech_start'] <= current.data.get('played_pts', 0) < p['speech_end'] and current.data.get('started_at'):
                    overlay = current.data['text'][:80] + ('…' if len(current.data['text']) > 80 else '')
            return {'simulation': self.simulation, 'session': data, 'current': dump(current) if current else None,
                    'next': dump(next_task) if next_task else None, 'overlay': overlay, 'test_active': self.test_active,
                    'avatar': dump(self.avatar(db))}
