"""F03文字策划、有效内容校验和版本关联；视频生成由用户显式提交独立队列。"""
import copy
import json
import hashlib
import threading
import time
import re
from typing import Literal

from pydantic import Field, ValidationError, model_validator
from sqlalchemy import select

from .adapters import DeepSeek
from .database import Entity, Receipt, VideoGroup, dump, uid
from .schemas import Strict, OriginalAudioFields
from .original_audio import metadata as audio_metadata, infer_script
from .video_groups import shared, SILENT_PURPOSES
from .prompts import current as current_prompt
from .planning_prompt import SYSTEM
from .planning_tools import PlanningReader
from . import planning_variants as variants
from .h3_validation import errors as h3_errors, mock_prompt

PURPOSE = Literal['idle', 'idle_breath', 'transition', 'interaction']
EMOTION = Literal['平静', '开心', '安慰', '疑问', '惊讶']
PURPOSE_GLOSSARY_VERSION = 2  # 2 起 brief.purposes 可显式区分 idle 与 idle_breath


def migrate_purposes(data):
    """旧批次只登记三用途时补登待机呼吸；返回新数据，已迁移或无需迁移返回None。"""
    if int(data.get('purpose_glossary_version') or 0) >= PURPOSE_GLOSSARY_VERSION:
        return None
    brief = dict(data.get('brief') or {})
    purposes = list(brief.get('purposes') or [])
    if 'idle' in purposes and 'idle_breath' not in purposes:
        purposes.append('idle_breath')
    return {**data, 'brief': {**brief, 'purposes': purposes},
            'purpose_glossary_version': PURPOSE_GLOSSARY_VERSION}


class Brief(Strict):
    avatar_id: str
    title: str = Field(min_length=1, max_length=100)
    requirements: str = Field(min_length=1, max_length=4000)
    pose_ids: list[str] = Field(min_length=1, max_length=100)
    pose_notes: dict[str, str] = Field(default_factory=dict)
    purposes: list[PURPOSE] = Field(default_factory=lambda: ['idle', 'idle_breath', 'transition', 'interaction'], min_length=1)
    max_candidates: int = Field(default=5, ge=1, le=10)
    duration_min: float = Field(default=1, ge=.2, le=60, allow_inf_nan=False)
    duration_max: float = Field(default=10, ge=.2, le=60, allow_inf_nan=False)
    amplitude: str = Field(default='轻微、自然', max_length=200)
    tool: str = Field(default='待定', max_length=100)

    @model_validator(mode='after')
    def bounds(self):
        if self.duration_min > self.duration_max or len(set(self.pose_ids)) != len(self.pose_ids):
            raise ValueError('时长区间或参考姿态有误')
        if set(self.pose_notes) - set(self.pose_ids) or any(len(v) > 1000 for v in self.pose_notes.values()):
            raise ValueError('姿态补充描述须属于所选姿态且每项不超过1000字')
        return self


class Script(OriginalAudioFields):
    name: str = Field(min_length=1, max_length=50)
    purpose: PURPOSE
    category: str = Field(min_length=1, max_length=20)
    emotion: EMOTION = '平静'
    start: str = Field(min_length=1, max_length=64)
    end: str = Field(min_length=1, max_length=64)
    allow_speech: bool = True
    target_seconds: float = Field(ge=.2, le=60, allow_inf_nan=False)
    reason: str = Field(default='', max_length=1000)
    group_id: str = Field(default='', max_length=64)
    process: str = Field(default='', max_length=4000)
    constraints: str = Field(default='', max_length=2000)
    prompt: str = Field(default='', max_length=20000)
    group_description: str = Field(min_length=1, max_length=500)
    reversible: bool = Field(default=False, strict=True)
    reverse_name: str = Field(default='', max_length=50)
    reverse_description: str = Field(default='', max_length=500)
    reverse_category: str = Field(default='', max_length=20)
    reverse_emotion: EMOTION = '平静'
    reverse_allow_speech: bool = True

    @model_validator(mode='after')
    def reverse_metadata(self):
        if self.reversible and (not self.reverse_name.strip() or not self.reverse_category.strip()
                or not re.search(r'[\u4e00-\u9fff]', self.reverse_description)):
            raise ValueError('可反向策略须填写反向组名称、分类和独立中文说明')
        if self.reversible and self.purpose == 'transition' and self.reverse_allow_speech:
            raise ValueError('反向衔接组不能允许说话')
        return self


class Turn(Strict):
    text: str = Field(min_length=1, max_length=4000)
    mode: Literal['auto', 'edit_list', 'edit_one', 'recommend', 'expand', 'revise', 'discuss'] = 'recommend'
    card_id: str | None = None
    visible_card_ids: list[str] = Field(default_factory=list, max_length=20)


class CardUpdate(Strict):
    card_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)
    script: Script
    new_prompts: list[str] = Field(default_factory=list, max_length=10)
    prompt_updates: list[variants.Variant] = Field(default_factory=list, max_length=100)


class PlanResult(Strict):
    reply: str = Field(min_length=1, max_length=6000)
    cards: list[Script] = Field(default_factory=list, max_length=10)
    updates: list[CardUpdate] = Field(default_factory=list, max_length=10)
    deletes: list['CardDelete'] = Field(default_factory=list, max_length=10)


class CardDelete(Strict):
    card_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)


class CardEdit(Strict):
    version: int = Field(ge=1)
    script: Script


class CardAction(Strict):
    version: int = Field(ge=1)
    action: Literal['select', 'confirm', 'waiting', 'discard', 'restore']


class AssetReview(Strict):
    asset_id: str = Field(min_length=1, max_length=64)
    action: Literal['link', 'accept', 'reject'] = 'link'
    note: str = Field(default='', max_length=1000)


class ImportPrepare(Strict):
    version: int = Field(ge=1, strict=True)
    prompt_version_id: str | None = Field(default=None, max_length=64)


def normalize_model_result(raw):
    """仅兼容误回显的顶层API格式标记；业务字段及其他未知字段仍严格校验。"""
    if isinstance(raw, dict) and raw.get('type') == 'json_object':
        return {k: v for k, v in raw.items() if k != 'type'}, ['已忽略顶层传输格式标记type=json_object']
    return raw, []


def result_structure_errors(exc):
    issues = []
    for error in exc.errors(include_input=False, include_url=False):
        path = '.'.join(map(str, error['loc'])) or '顶层'
        if error['type'] == 'extra_forbidden':
            issues.append(path + '：不允许额外字段。顶层仅允许reply/cards/updates/deletes；不要回显API的response_format、type或instruction，嵌套对象须按字段协议返回')
        else:
            issues.append(path + ': ' + error['msg'])
    return issues


def record_upload(service, db, batch, asset):
    """与上传落库同一事务保留成品关联，页面关闭也不会丢失验收入口。"""
    card_id = batch.data.get('planning_card_id')
    if not card_id:
        return
    link_id = hashlib.sha256(('planning_asset:' + asset.id).encode()).hexdigest()
    if not db.get(Entity, link_id):
        service.db.add(db, 'planning_asset', {'asset_id': asset.id,
            'script_revision': batch.data['planning_script_revision'],
            'prompt_version_id': batch.data.get('prompt_version_id'),
            'prompt_revision': batch.data.get('prompt_revision'), 'note': ''}, 'review', card_id, link_id)
    if asset.data.get('original_audio_source', 'unknown') == 'unknown':
        script = frozen_script(service, db, batch)
        if script:
            service.db.change(asset, {**asset.data, **infer_script(script)})


def frozen_script(service, db, batch):
    """优先生成任务快照，其次精确版本；绝不用新稿推断旧成品。"""
    job = db.get(Entity, batch.data.get('comfy_job_id', ''))
    if job and job.data.get('snapshot'):
        return job.data['snapshot'].get('script')
    if batch.data.get('planning_script'):
        return batch.data['planning_script']
    card_id = batch.data.get('planning_card_id')
    revision = batch.data.get('planning_script_revision')
    card = db.get(Entity, card_id) if card_id else None
    if card and card.data.get('script_revision') == revision:
        return card.data.get('script')
    for old in service.db.list(db, 'planning_revision', card_id) if card_id else []:
        if old.data.get('script_revision') == revision:
            return old.data.get('script')
    return None


class Planning:
    def __init__(self, service):
        self.service = service
        self.workers = set()
        self.closed = False

    def initialize(self):
        with self.service.lock, self.service.db.transaction() as db:
            # 仅迁移没有H3字段的旧中文自由文本；原脚本保留为版本，不动已绑定成品。
            for card in self.service.db.list(db, 'planning_card'):
                script = card.data.get('script', {})
                text = script.get('prompt', '')
                legacy_prompt = bool(text and re.search(r'[\u4e00-\u9fff]', text)
                    and not re.search(r'(?i)\b(subject_definitions|integrated_multimodal_description|overall_soundscape|summary)\s*:', text))
                legacy_reason = not script.get('group_description', '').strip() and not text.strip() and bool(
                    re.search(r'[\u4e00-\u9fff]', script.get('reason', '')))
                if not card.data.get('prompt_format') and (legacy_prompt or legacy_reason):
                    text = text if legacy_prompt else script['reason']
                    old = copy.deepcopy(card.data)
                    self.service.db.add(db, 'planning_revision', old, 'saved', card.id)
                    description = script.get('group_description', '')
                    merged = description if text in description else (description + '\n' + text).strip()
                    self.service.db.change(card, {**card.data, 'script': {**script, 'prompt': '',
                        'group_description': merged[:500]}, 'legacy_description': text,
                        'script_revision': card.data.get('script_revision', 1) + 1,
                        'confirmed_revision': None, 'migration': 'legacy_description_v1',
                        'prompt_format': 'description-only'}, 'draft')
            for row in self.service.db.list(db, 'planning_batch'):
                data = migrate_purposes(row.data) or row.data
                if row.status == 'working':
                    data = {**data, 'error': '服务重启，策划未完成；未自动重试'}
                if data != row.data:
                    self.service.db.change(row, data, 'open' if row.status == 'working' else row.status)
            for row in self.service.db.list(db, 'planning_check_batch'):
                if row.status == 'working':
                    self.service.db.change(row, {**row.data, 'error': '服务重启，剩余检查未执行；请重新选择批量检查'}, 'failed')
            for row in self.service.db.list(db, 'planning_job'):
                if row.status == 'working':
                    self.service.db.change(row, {**row.data, 'error': '服务重启，未自动重试'}, 'failed')
            for card in self.service.db.list(db, 'planning_card'):
                variants.ensure(self, db, card)
                if card.data.get('prompt_check', {}).get('status') == 'checking':
                    self.service.db.change(card, {**card.data, 'prompt_check': {'status': 'failed', 'error': '服务重启，检查未完成；未自动重试'}})
            self.backfill_audio(db)
        # 保存独立新修订，保留用户已有规则和完整历史；重启不会重复追加。
        from .planning_prompt import REVERSE_PROTOCOL, PRODUCTION_PROTOCOL
        from .prompts import PromptEdit, save
        with self.service.db.transaction() as db:
            prompt = current_prompt(db, 'planning')
        content = prompt['content']
        for protocol in (REVERSE_PROTOCOL, PRODUCTION_PROTOCOL):
            if protocol.splitlines()[0] not in content:
                content += '\n\n' + protocol
        if content != prompt['content']:
            save(self.service, 'planning', PromptEdit(version=prompt['version'],
                content=content, note='补充可反向弱关联及无人工策略确认规则；保留原文'))

    def shutdown(self):
        self.closed = True
        for thread in list(self.workers):
            thread.join(timeout=1)

    def backfill_audio(self, db, avatar_id=None, scene_id=None):
        counts = {'inferred': 0, 'unknown': 0, 'no_track': 0, 'preserved': 0}
        for asset in self.service.db.list(db, 'asset'):
            if asset.status in ('removed', 'failed') or not asset.data.get('object'):
                continue
            if avatar_id is not None and asset.data.get('avatar_id') != avatar_id:
                continue
            if scene_id is not None and asset.data.get('scene_id', '') != scene_id:
                continue
            if asset.data.get('original_audio_source', 'unknown') != 'unknown':
                counts['preserved'] += 1
                continue
            batch = db.get(Entity, asset.parent) if asset.parent else None
            script = frozen_script(self.service, db, batch) if batch else None
            inferred = infer_script(script) if script else audio_metadata({})
            try:
                import av
                source = (asset.data.get('reverse_job') or {}).get('object') or asset.data['object']
                with av.open(str(self.service.store.path(source['key']))) as container:
                    if not container.streams.audio:
                        inferred = {**audio_metadata({}), 'has_original_audio': False,
                                    'original_audio_description': '原片无音轨', 'original_audio_source': 'no_track'}
            except Exception:
                # 缺文件或无法解码不能推断无声；保留文字推断/未知，播放默认静音。
                pass
            if any(asset.data.get(k) != v for k, v in inferred.items()):
                self.service.db.add(db, 'asset_audio_revision', {'asset_id': asset.id,
                    'metadata': audio_metadata(asset.data)}, 'saved', asset.id)
                self.service.db.change(asset, {**asset.data, **inferred})
            counts[{'prompt': 'inferred', 'no_track': 'no_track'}.get(inferred['original_audio_source'], 'unknown')] += 1
        return counts

    def entity(self, db, id, kind):
        row = db.get(Entity, id)
        if not row or row.kind != kind:
            raise ValueError('策划记录不存在')
        return row

    def batch(self, db, id, writable=False):
        batch = self.entity(db, id, 'planning_batch')
        self.service.avatar(db, batch.data['avatar_id'])
        if writable and batch.status == 'working':
            raise ValueError('该批次正在策划，请等待完成')
        return batch

    def same_scene(self, db, batch):
        if batch.data.get('scene_id', '') != self.service.scene_id(db, batch.data['avatar_id']):
            raise ValueError('此批次属于其他场景，请先切换到对应场景')

    def references(self, db, brief):
        result = []
        for id in brief.pose_ids:
            pose = db.get(Entity, id)
            if (not pose or pose.kind != 'pose' or self.service.owner_id(db, pose.data) != brief.avatar_id
                    or pose.data.get('scene_id', '') != self.service.scene_id(db, brief.avatar_id)
                    or pose.data.get('chain_only') or not pose.data.get('reference')):
                raise ValueError('请选择当前人物已绑定参考图的姿态')
            result.append({'id': id, 'name': pose.data['name'], 'description': brief.pose_notes.get(id)
                           or pose.data.get('description', ''), 'reference': pose.data['reference'], 'version': pose.version})
        return result

    def current_refs(self, db, card, batch):
        refs = copy.deepcopy(card.data['references'])
        for id in (card.data['script']['start'], card.data['script']['end']):
            pose = db.get(Entity, id)
            if (not pose or pose.kind != 'pose' or self.service.owner_id(db, pose.data) != batch.data['avatar_id']
                    or pose.data.get('scene_id', '') != batch.data.get('scene_id', '')
                    or pose.data.get('chain_only') or not pose.data.get('reference')):
                raise ValueError('剧本参考姿态已移除或无图片，请重新选择首尾姿态')
            latest = {'id': id, 'name': pose.data['name'], 'description': pose.data.get('description', ''),
                      'reference': copy.deepcopy(pose.data['reference']), 'version': pose.version}
            index = next((n for n, ref in enumerate(refs) if ref['id'] == id), None)
            if index is None:
                refs.append(latest)
            elif refs[index].get('reference') != latest['reference']:
                refs[index] = latest
        if refs != card.data['references']:
            self.service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
            self.service.db.change(card, {**card.data, 'references': refs})

    def group_rules(self, script, scene_id=''):
        return shared({**script, 'emotions': [script['emotion']],
                       'description': script.get('group_description', ''), 'scene_id': scene_id})

    def validate_script(self, db, script, brief, linked_group=None):
        if script.start not in brief.pose_ids or script.end not in brief.pose_ids:
            raise ValueError('模型/剧本使用了本批次以外的参考姿态')
        # 旧批次只登记 idle；待机呼吸是待机的细分，允许在旧范围内直接使用。
        allowed = set(brief.purposes)
        if 'idle' in allowed:
            allowed.add('idle_breath')
        if script.purpose not in allowed or not brief.duration_min <= script.target_seconds <= brief.duration_max:
            raise ValueError('剧本用途或期望时长超出本批次范围')
        if script.prompt.strip() == script.group_description.strip():
            raise ValueError('生成提示词和视频描述必须分开，不能使用同一段文字')
        if not re.search(r'[\u4e00-\u9fff]', script.group_description):
            raise ValueError('视频说明须使用中文，英文H3文稿请填写到提示词字段')
        if script.group_id and script.group_id != linked_group:
            group = db.get(VideoGroup, script.group_id)
            pose = db.get(Entity, script.start)
            scene_id = pose.data.get('scene_id', '') if pose else ''
            if not group or group.avatar_id != brief.avatar_id or shared(group.data) != self.group_rules(script.model_dump(), scene_id):
                raise ValueError('目标视频组不属于当前人物或编排规则不一致；请改为新建组或调整剧本')

    def create(self, brief):
        with self.service.lock, self.service.db.transaction() as db:
            self.service.avatar(db, brief.avatar_id)
            refs = self.references(db, brief)
            row = self.service.db.add(db, 'planning_batch', {'avatar_id': brief.avatar_id,
                'scene_id': self.service.scene_id(db, brief.avatar_id),
                'brief': brief.model_dump(), 'references': refs, 'error': '',
                'purpose_glossary_version': PURPOSE_GLOSSARY_VERSION}, 'open', brief.avatar_id)
            return dump(row)

    def update(self, id, brief, version):
        with self.service.lock, self.service.db.transaction() as db:
            row = self.batch(db, id, True)
            self.same_scene(db, row)
            if row.version != version or row.data['avatar_id'] != brief.avatar_id:
                raise ValueError('策划批次已变化或不能更换归属人物，请刷新')
            self.service.db.change(row, {**row.data, 'brief': brief.model_dump(),
                                        'references': self.references(db, brief), 'error': '',
                                        'purpose_glossary_version': PURPOSE_GLOSSARY_VERSION})
            return dump(row)

    def asset_summary(self, db, asset):
        """成品直接携带当前组资料，避免页面依赖进入时缓存的组目录。"""
        if asset is None or asset.status == 'removed':
            return None
        item = dump(asset)
        group = db.get(VideoGroup, asset.group_id) if asset.group_id else None
        item['group_name'] = group.name if group else None
        item['group_description'] = self.service._group_data(db, group)['description'] if group else ''
        return self.service.public_asset(item)

    def detail(self, id):
        with self.service.db.transaction() as db:
            row = self.batch(db, id)
            cards = self.service.db.list(db, 'planning_card', id)
            jobs = self.service.db.list(db, 'planning_job', id)
            for card in cards:
                variants.ensure(self, db, card)
            links = [r for card in cards for r in self.service.db.list(db, 'planning_asset', card.id)]
            assets = []
            for link in links:
                asset = db.get(Entity, link.data['asset_id'])
                if asset is not None and asset.status != 'removed':
                    assets.append({**dump(link), 'prompt_version_id': variants.link_prompt(self, db,
                        self.entity(db, link.parent, 'planning_card'), link), 'asset': self.asset_summary(db, asset)})
            return {'batch': dump(row), 'cards': [{**dump(c), 'batch_index': n,
                        'validation_errors': h3_errors(c.data.get('script', {}).get('prompt', ''), c.data.get('script', {}).get('target_seconds'))} for n, c in enumerate(cards, 1)],
                    'messages': [dump(m) for m in self.service.db.list(db, 'planning_message', id)],
                    'prompt_check_batches': [dump(r) for r in self.service.db.list(db, 'planning_check_batch', id)],
                    'assets': assets, 'job': dump(jobs[-1]) if jobs else None,
                    'simulation': self.service.simulation}

    def cards(self, avatar_id, page=1, q='', status='', purpose='', category='', emotion='',
              batch_id='', has_asset=None, exclude_discarded=False):
        """跨批次策略列表；按当前人物隔离，返回每张卡片的成品素材摘要。"""
        with self.service.db.transaction() as db:
            avatar = self.service.avatar(db, avatar_id)
            batches = {b.id: b for b in self.service.db.list(db, 'planning_batch', avatar.id)
                       if b.data.get('scene_id', '') == self.service.scene_id(db, avatar.id)}
            rows = []
            indices = {}
            counts = {}
            for c in self.service.db.list(db, 'planning_card'):
                counts[c.parent] = counts.get(c.parent, 0) + 1
                indices[c.id] = counts[c.parent]
            for card in self.service.db.list(db, 'planning_card'):
                batch = batches.get(card.parent)
                if batch is None:
                    continue
                variants.ensure(self, db, card)
                script = card.data.get('script', {})
                title = batch.data.get('brief', {}).get('title', '')
                haystack = ' '.join(str(value or '') for value in (
                    script.get('name'), script.get('prompt'), script.get('group_description'),
                    script.get('reason'), title, ' '.join(p['content'] for p in card.data['prompts'])))
                if q and q.lower() not in haystack.lower():
                    continue
                if status and card.status != status:
                    continue
                if exclude_discarded and card.status == 'discarded':
                    continue
                if purpose and script.get('purpose') != purpose:
                    continue
                if category and category.lower() not in str(script.get('category') or '').lower():
                    continue
                if emotion and script.get('emotion') != emotion:
                    continue
                if batch_id and card.parent != batch_id:
                    continue
                links = self.service.db.list(db, 'planning_asset', card.id)
                assets = []
                for link in links:
                    asset = db.get(Entity, link.data.get('asset_id'))
                    if asset is not None and asset.status != 'removed':
                        assets.append({**dump(link), 'prompt_version_id': variants.link_prompt(self, db,
                        self.entity(db, link.parent, 'planning_card'), link), 'asset': self.asset_summary(db, asset)})
                if has_asset is not None and bool(assets) != has_asset:
                    continue
                rows.append({**dump(card), 'validation_errors': h3_errors(script.get('prompt', ''), script.get('target_seconds')),
                             'batch_index': indices[card.id], 'batch_id': card.parent, 'batch_title': title,
                             'batch_requirements': batch.data.get('brief', {}).get('requirements', ''),
                             'avatar_id': avatar.id, 'assets': assets})
            rows.sort(key=lambda row: row.get('created', 0), reverse=True)
            offset = max(0, page - 1) * 20
            return {'total': len(rows), 'items': rows[offset:offset + 20]}

    def launch(self, id, turn, key):
        if not key or len(key) > 128:
            raise ValueError('策划请求须提供1～128字幂等键')
        with self.service.lock, self.service.db.transaction() as db:
            batch = self.batch(db, id)
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'planning:' + id, Receipt.key == key))
            if receipt:
                if {'visible_card_ids': [], **receipt.result['request']} != turn.model_dump():
                    raise ValueError('同一幂等键不能用于不同策划请求')
                return {'job_id': receipt.result['job_id']}
            self.same_scene(db, batch)
            if self.closed or self.workers or batch.status == 'working':
                raise ValueError('已有素材策划请求正在执行，请稍候')
            messages = self.service.db.list(db, 'planning_message', id)
            if len(messages) >= 100:
                raise ValueError('本批次对话已达100条，请新建批次')
            cards = self.service.db.list(db, 'planning_card', id)
            known_ids = {c.id for c in cards}
            if len(set(turn.visible_card_ids)) != len(turn.visible_card_ids) or set(turn.visible_card_ids) - known_ids:
                raise ValueError('当前页策划范围已变化，请刷新后重试')
            brief = Brief.model_validate(batch.data['brief'])
            if turn.mode == 'recommend' and len(cards) + brief.max_candidates > 100:
                raise ValueError('本批次候选已达上限，请新建批次，不再扩展组合')
            target = self.entity(db, turn.card_id, 'planning_card') if turn.card_id else None
            if turn.mode in ('expand', 'revise'):
                if not target or target.parent != id or target.status not in ('selected', 'draft'):
                    raise ValueError('请先选择未确认卡片；已确认剧本不能由模型覆盖')
            elif turn.mode == 'edit_one':
                if not target or target.parent != id or target.status == 'discarded':
                    raise ValueError('请选择当前对话尚未放弃的策略')
            elif target:
                raise ValueError('该对话模式不接受目标卡片')
            info = self.entity(db, 'llm', 'service')
            if not self.service.simulation and (info.data.get('provider') != 'deepseek'
                    or not all(info.data.get(k) for k in ('endpoint', 'model', 'key_ref'))):
                raise ValueError('请先在模型服务中配置当前大模型，无需单独填写策划模型')
            refs = self.references(db, brief)
            avatar = self.service.avatar(db, brief.avatar_id)
            scene_id = batch.data.get('scene_id', '')
            scene = db.get(Entity, scene_id).data if scene_id else avatar.data.get('legacy_scene', {})
            all_poses = [p for p in self.service.db.list(db, 'pose')
                         if self.service.owner_id(db, p.data) == brief.avatar_id and p.data.get('scene_id', '') == scene_id and not p.data.get('chain_only')]
            if len(all_poses) > 100:
                raise ValueError('当前场景超过100个姿态，完整上下文未截断，请整理场景后再策划')
            inventory = self.inventory(db, brief.avatar_id, scene_id)

            def card_view(card, n):
                """完整Script已含提示词正文时，省略与script.prompt逐字相同的prompt content，避免同一文稿占两份预算。"""
                script = (card.data['script'] if turn.mode in ('auto', 'edit_list', 'edit_one', 'expand', 'revise')
                          else {k: v for k, v in card.data['script'].items()
                                if k not in ('prompt', 'process', 'constraints')})
                prompts = copy.deepcopy(variants.ensure(self, db, card))
                if 'prompt' in script:
                    prompts = [{k: v for k, v in p.items() if k != 'content'}
                               if p.get('content') == script['prompt'] else p for p in prompts]
                return {'prompts': prompts,
                        'prompt_check': copy.deepcopy(card.data.get('prompt_check', {'status': 'unchecked'})),
                        'id': card.id, 'version': card.version, 'batch_index': n,
                        'script_revision': card.data['script_revision'], 'status': card.status,
                        'import_group_id': card.data.get('import_group_id'),
                        'reverse_group_id': card.data.get('reverse_group_id'), 'script': script}

            context = {'brief': brief.model_dump(), 'persona': avatar.data.get('persona', ''),
                'avatar': {'id': avatar.id, 'name': avatar.data.get('name', ''), 'persona': avatar.data.get('persona', '')},
                'scene': {'id': scene_id, 'name': scene.get('name', '历史待整理'),
                          'appearance': scene.get('appearance', ''), 'background': scene.get('background', '')},
                'poses': [{'id': p.id, 'name': p.data.get('name', ''), 'description': brief.pose_notes.get(p.id) or p.data.get('description', ''),
                           'has_reference': bool(p.data.get('reference')), 'allowed': p.id in brief.pose_ids,
                           'note': brief.pose_notes.get(p.id, '')} for p in all_poses],
                'tools': {'generate_materials': {'output': 'cards', 'max': brief.max_candidates},
                          'manage_materials': {'outputs': ['updates', 'deletes'], 'scope': 'current conversation',
                                               'version_required': True, 'max_total_actions': 10},
                          'check_prompt_consistency': {'endpoint': 'POST /planning/cards/{card_id}/prompt-check',
                              'input': {'version': 'current card version', 'repair': 'boolean'},
                              'scope': '文字检查；修改重置结论；支持检查并修复后复检'},
                          'batch_check_prompt_consistency': {'scope': '选中策划，跳过已有有效结论'}},
                'inventory': inventory,
                'history': [{'role': m.data['role'], 'text': m.data['text']} for m in messages],
                'cards': [card_view(c, n) for n, c in enumerate(cards, 1) if c.status != 'discarded'],
                'visible_rows': [{'row_index': n, 'card_id': card_id} for n, card_id in enumerate(turn.visible_card_ids, 1)],
                'mode': turn.mode, 'text': turn.text, 'target_card_id': target.id if target else None,
                'target_card': target.data['script'] if target else None}
            context['reference_catalog'] = PlanningReader.catalog_for(self, db, brief.avatar_id, scene_id)
            prompt = current_prompt(db, 'planning')
            job = self.service.db.add(db, 'planning_job', {'avatar_id': brief.avatar_id,
                'provider': info.data.get('provider'), 'model': info.data.get('model'), 'service_version': info.version,
                'prompt_version': prompt['prompt_version'], 'prompt_content': prompt['content'],
                'request_timeout_seconds': self.service.config['models']['llm'].get('planning_timeout_seconds', 120),
                'prompt_simulation': self.service.simulation,
                'prompt_messages': [{'role': 'system', 'content': prompt['content']},
                                    {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}],
                'mode': turn.mode, 'card_id': turn.card_id, 'started_at': time.time(), 'error': ''}, 'working', id)
            job_id = job.id
            self.service.db.add(db, 'planning_message', {'role': 'user', 'text': turn.text, 'mode': turn.mode,
                                                       'job_id': job_id}, 'recorded', id)
            self.service.db.change(batch, {**batch.data, 'error': ''}, 'working')
            db.add(Receipt(scope='planning:' + id, key=key, result={'job_id': job_id, 'request': turn.model_dump()}))
            config, snapshot = copy.deepcopy(info.data), copy.deepcopy(context)
            worker = threading.Thread(target=self.run, args=(id, job_id, turn, brief, refs, snapshot, config), daemon=True)
            self.workers.add(worker)
        worker.start()
        return {'job_id': job_id}

    def inventory(self, db, avatar_id, scene_id):
        """跨批次覆盖摘要；文件只计存在状态，声音没有可靠标签时明确未知。"""
        groups = [g for g in self.service.video_groups(db, avatar_id) if not g.get('chain_only')]
        assets = {a.id: a for a in self.service.db.list(db, 'asset')
                  if self.service.owner_id(db, a.data) == avatar_id
                  and a.data.get('scene_id', '') == scene_id and a.status != 'removed'}
        summaries = {}
        for group in groups:
            members = [a for a in assets.values() if a.group_id == group['id']]
            count = sum(a.status != 'failed' and bool(a.data.get('object')) for a in members)
            summaries[group['id']] = {**{k: group.get(k) for k in
                ('id', 'name', 'purpose', 'category', 'description', 'start', 'end',
                 'emotions', 'allow_speech', 'member_count')},
                'has_video': bool(count), 'video_count': count,
                'human_sound': 'unknown', 'planning_refs': []}
            summaries[group['id']]['original_audio'] = [
                {'id': a.id, **audio_metadata(a.data)} for a in members]
        batches = {b.id for b in self.service.db.list(db, 'planning_batch', avatar_id)
                   if b.data.get('scene_id', '') == scene_id}
        links = {}
        for link in self.service.db.list(db, 'planning_asset'):
            asset = assets.get(link.data.get('asset_id'))
            if asset and asset.status != 'failed' and asset.data.get('object'):
                links.setdefault(link.parent, []).append(link)
        plans = []
        for card in self.service.db.list(db, 'planning_card'):
            if card.parent not in batches or card.status == 'discarded':
                continue
            script = card.data.get('script', {})
            refs = list(dict.fromkeys(g for g in (card.data.get('import_group_id'),
                card.data.get('reverse_group_id'), script.get('group_id')) if g in summaries))
            current_count = len({link.data['asset_id'] for link in links.get(card.id, [])
                                if link.data.get('script_revision') == card.data.get('script_revision')})
            summary = {'id': card.id, 'batch_id': card.parent, 'status': card.status,
                       'script_revision': card.data.get('script_revision'),
                       'current_video_count': current_count,
                       'has_video': bool(links.get(card.id)), 'group_ids': refs}
            if refs:
                for group_id in refs:
                    summaries[group_id]['planning_refs'].append(summary)
            else:
                plans.append({**summary, **{k: script.get(k) for k in
                    ('name', 'purpose', 'category', 'emotion', 'start', 'end', 'allow_speech',
                     'group_description', 'target_seconds')}, **audio_metadata(script),
                     'original_audio_source': 'prompt', 'human_sound': 'unknown'})
        return {'groups': list(summaries.values()), 'plans': plans}

    def mock_result(self, turn, brief, context):
        if turn.mode in ('auto', 'edit_list', 'edit_one') and context['cards']:
            target = next((c for c in context['cards'] if c['id'] == turn.card_id), context['cards'][0])
            return {'reply': '模拟修改当前对话第一条策略，非真实模型。', 'cards': [], 'updates': [
                {'card_id': target['id'], 'version': target['version'],
                 'script': {**target['script'], 'reason': '模拟按当前对话修改',
                            'prompt': mock_prompt(target['script']['target_seconds'])}}]}
        if turn.mode == 'edit_list':
            return {'reply': '当前对话没有可修改策略，请先推荐候选。', 'cards': [], 'updates': []}
        if turn.mode == 'discuss':
            return {'reply': '模拟策划：请明确需要补充的动作和幅度；未调用真实大模型。', 'cards': []}
        if context['target_card']:
            script = dict(context['target_card'])
        else:
            purpose = brief.purposes[0]
            script = {'name': '模拟候选动作', 'purpose': purpose, 'category': '普通说话', 'emotion': '平静',
                'start': brief.pose_ids[0], 'end': brief.pose_ids[-1] if purpose == 'transition' else brief.pose_ids[0],
                'allow_speech': purpose not in SILENT_PURPOSES, 'target_seconds': min(brief.duration_max, max(brief.duration_min, 3)),
                'reason': '仅验证流程的模拟候选', 'group_id': ''}
        if turn.mode != 'recommend':
            script.update(process='保持起始姿态，完成轻微动作，返回指定末姿态并停稳。', constraints='固定人物、机位和光照，避免遮脸。',
                          prompt='模拟生成提示词：从指定起始姿态自然完成动作并落到目标姿态。', group_description='模拟轻微动作，用于流程验证。')
        else:
            script.update(process='保持起始姿态，完成轻微动作，返回指定末姿态并停稳。', constraints='固定人物、机位和光照，避免遮脸。',
                          prompt='基于参考图保持人物、服装、发型、肤色、背景、光线和构图不变；固定机位中景，人物先轻微吸气，随后缓慢点头一次并自然停稳；眼神自然看向镜头，嘴角保持放松；不切镜，不推拉摇移，不新增人物、文字或水印。',
                          group_description='人物正面坐姿，轻微吸气后完成一次缓慢点头，随后回到自然停稳状态；机位、背景和光线保持不变。')
        script['prompt'] = mock_prompt(script['target_seconds'])
        return {'reply': '模拟结果，非真实大模型策划，也未生成视频。', 'cards': [script]}

    def run(self, id, job_id, turn, brief, refs, context, config):
        try:
            with self.service.db.transaction() as db:
                job_data = db.get(Entity, job_id).data
                prompt = job_data.get('prompt_content', SYSTEM)
                request_timeout = job_data.get('request_timeout_seconds', 120)
            request_context = copy.deepcopy(context)
            attempts = []
            deadline = time.monotonic() + request_timeout
            reader = PlanningReader(self, id, context.get('reference_catalog', []))
            tool_stats = {'rounds': 0, 'calls': 0}
            for attempt in range(3):
                if self.closed:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError('策划多轮及修复总等待超时，未自动重试')
                if self.service.simulation:
                    raw = self.mock_result(turn, brief, context)
                else:
                    model = DeepSeek(config['endpoint'], config['model'], self.service.vault.get(config['key_ref']),
                                     request_timeout=remaining)
                    if self.service.config['models']['llm'].get('planning_tools_enabled', True):
                        model.tool_handler = reader
                    model.tool_stats = tool_stats
                    model.cancelled = lambda: self.closed
                    raw = model.structured(prompt, request_context,
                        self.service.config['models']['llm'].get('input_budget_bytes', 32000))

                issues = []
                payload, normalizations = normalize_model_result(raw)
                try:
                    result = PlanResult.model_validate(payload)
                    limit = brief.max_candidates if turn.mode in ('recommend', 'auto') else 0 if turn.mode in ('discuss', 'edit_list', 'edit_one') else 1
                    if len(result.cards) > limit:
                        issues.append(f'当前模式{turn.mode}最多允许新增{limit}条，实际返回{len(result.cards)}条cards；仅管理列表/单条修改/讨论不能新增，需新增时请在reply说明改用auto智能策划')
                    if len(result.cards) + len(result.updates) + len(result.deletes) > 10:
                        issues.append('本次新增、修改和删除合计超过10条，请分批处理')
                    if (result.updates or result.deletes) and turn.mode not in ('auto', 'edit_list', 'edit_one'):
                        issues.append('当前模式不允许修改或删除策略列表')
                    allowed = {c['id']: c for c in context['cards']}
                    seen = set()
                    for item in [*result.updates, *result.deletes]:
                        if item.card_id not in allowed or item.card_id in seen:
                            issues.append('增删改目标必须是当前对话已有且不重复的策略id')
                        elif item.version != allowed[item.card_id]['version']:
                            issues.append('增删改必须原样引用上下文version')
                        if turn.mode == 'edit_one' and (item.card_id != turn.card_id or result.deletes):
                            issues.append('单条修改只允许更新target_card_id，不得新增、删除或修改其他条目')
                        seen.add(item.card_id)
                    for update in result.updates:
                        snapshot = allowed.get(update.card_id, {})
                        prompt_ids = {p['id'] for p in snapshot.get('prompts', [])}
                        changed_ids = [p.id for p in update.prompt_updates]
                        if len(changed_ids) != len(set(changed_ids)) or set(changed_ids) - prompt_ids:
                            issues.append('提示词修改必须引用当前策划中不重复的提示词id')
                        for content in [*update.new_prompts, *(p.content for p in update.prompt_updates)]:
                            issues.extend('提示词变体：' + msg for msg in h3_errors(content, update.script.target_seconds))
                        if (update.new_prompts or update.prompt_updates) and snapshot.get('script'):
                            if update.script.model_dump() != Script.model_validate(snapshot['script']).model_dump():
                                issues.append('提示词变体操作须保持原script全部字段不变，只使用new_prompts/prompt_updates')
                    with self.service.db.transaction() as db:
                        scripts = [(s, None) for s in result.cards] + [
                            (u.script, allowed.get(u.card_id, {}).get('import_group_id')) for u in result.updates]
                        for n, (script, linked_group) in enumerate(scripts, 1):
                            issues.extend(f'第{n}份：{msg}' for msg in h3_errors(script.prompt, script.target_seconds))
                            try:
                                self.validate_script(db, script, brief, linked_group)
                                self.require_complete(script.model_dump(), check_h3=False)
                            except ValueError as exc:
                                issues.append(f'第{n}份：{exc}')
                except ValidationError as exc:
                    issues = result_structure_errors(exc)
                attempts.append({'attempt': attempt + 1, 'errors': issues[:60], 'result': raw,
                                 'normalizations': normalizations,
                                 'feedback_sent': copy.deepcopy(request_context.get('validation_feedback')),
                                 'tool_reads': copy.deepcopy(reader.trace)})
                with self.service.lock, self.service.db.transaction() as db:
                    job = self.entity(db, job_id, 'planning_job')
                    self.service.db.change(job, {**job.data, 'validation_attempts': attempts,
                        'tool_reads': copy.deepcopy(reader.trace),
                        'tool_turns': copy.deepcopy(tool_stats.get('requests', [])),
                        **({'prompt_messages': copy.deepcopy(model.prompt_messages)}
                           if not self.service.simulation and hasattr(model, 'prompt_messages') else {})})
                if not issues:
                    break
                if attempt == 2 or self.service.simulation:
                    raise ValueError('H3/列表校验未通过：' + '；'.join(issues[:8]))
                if reader.delivered:
                    request_context['read_reference_results'] = reader.reference_context()
                request_context['validation_feedback'] = {'attempt': attempt + 1, 'errors': issues[:60],
                    'previous_result': raw, 'instruction': '按错误修正后返回完整JSON，不省略任何原始上下文规则。未执行任何列表修改。'}
            if self.closed:
                return
            with self.service.lock, self.service.db.transaction() as db:
                batch = self.batch(db, id)
                self.same_scene(db, batch)
                if batch.status != 'working':
                    return
                if len(self.service.db.list(db, 'planning_card', id)) + len(result.cards) > 100:
                    raise ValueError('本批次策略已达100份，请新建批次')
                allowed = {c['id']: c for c in context['cards']}
                seen = set()
                for deletion in result.deletes:
                    snapshot = allowed.get(deletion.card_id)
                    target = self.entity(db, deletion.card_id, 'planning_card')
                    from .comfy_queue import assert_card_editable
                    assert_card_editable(db, target.id)
                    if (not snapshot or target.parent != id or target.status == 'discarded'
                            or target.version != deletion.version or deletion.version != snapshot['version']):
                        raise ValueError('删除目标或版本已变化，请刷新')
                    self.service.db.add(db, 'planning_revision', copy.deepcopy(target.data), 'saved', target.id)
                    self.discard(db, target)
                    self.service.db.change(target, {**target.data, 'confirmed_revision': None}, 'discarded')
                for update in result.updates:
                    snapshot = allowed.get(update.card_id)
                    if not snapshot or update.card_id in seen:
                        raise ValueError('修改目标不在当前对话列表中或重复指定')
                    seen.add(update.card_id)
                    target = self.entity(db, update.card_id, 'planning_card')
                    if target.parent != id or target.status == 'discarded':
                        raise ValueError('不能修改其他对话或已放弃的策略')
                    if update.version != snapshot['version'] or target.version != update.version:
                        raise ValueError('策略版本已变化，请刷新后重新提出修改')
                    self.validate_script(db, update.script, brief, target.data.get('import_group_id'))
                    self.require_complete(update.script.model_dump())
                    if update.new_prompts or update.prompt_updates:
                        from .comfy_queue import assert_card_editable
                        assert_card_editable(db, target.id)
                        if update.script.model_dump() != Script.model_validate(target.data['script']).model_dump():
                            raise ValueError('提示词操作不能同时改公共策划，请保持script原样并使用prompt_updates')
                        variants.ensure(self, db, target)
                        self.service.db.add(db, 'planning_revision', copy.deepcopy(target.data), 'saved', target.id)
                        self.apply_prompt_updates(db, target, update)
                    else:
                        self.revise(db, target, update.script.model_dump(), refs)
                for script in result.cards:
                    self.validate_script(db, script, brief)
                    if turn.mode in ('expand', 'revise'):
                        target = self.entity(db, turn.card_id, 'planning_card')
                        for field in ('name', 'purpose', 'category', 'emotion', 'start', 'end', 'allow_speech', 'group_id'):
                            if script.model_dump()[field] != target.data['script'][field]:
                                raise ValueError('模型擅自改变了已选择的动作规则，请手动调整后再生成')
                        self.require_complete(script.model_dump())
                        self.revise(db, target, script.model_dump(), refs)
                    else:
                        self.service.db.add(db, 'planning_card', {'script': script.model_dump(), 'references': refs,
                            'script_revision': 1, 'confirmed_revision': None, 'simulation': self.service.simulation,
                            'prompt_format': 'fl2va-v1'}, 'candidate', id)
                self.service.db.add(db, 'planning_message', {'role': 'assistant', 'text': result.reply,
                                                           'job_id': job_id}, 'recorded', id)
                self.service.db.change(batch, {**batch.data, 'references': refs, 'error': ''}, 'open')
                job = self.entity(db, job_id, 'planning_job')
                self.service.db.change(job, {**job.data, 'finished_at': time.time(), 'card_count': len(result.cards),
                                             'updated_card_ids': [u.card_id for u in result.updates],
                                             'deleted_card_ids': [u.card_id for u in result.deletes]}, 'completed')
        except Exception as exc:
            if not self.closed:
                # 不保存Pydantic原始input或HTTP原文；已知业务错误可读，其余固定脱敏。
                from .adapters import ContextBudgetError, ModelRequestError
                error = str(exc) if type(exc) is ValueError or isinstance(exc, ModelRequestError) else '策划内部处理失败，未生成新策略；未自动重试'
                if isinstance(exc, ContextBudgetError): error = str(exc)
                try:
                    with self.service.lock, self.service.db.transaction() as db:
                        batch = db.get(Entity, id)
                        job = db.get(Entity, job_id)
                        if batch:
                            self.service.db.change(batch, {**batch.data, 'error': error[:500]}, 'open')
                        if job:
                            self.service.db.change(job, {**job.data, 'error': error[:500], 'finished_at': time.time(),
                                **({'tool_reads': copy.deepcopy(reader.trace),
                                    'tool_turns': copy.deepcopy(tool_stats.get('requests', []))}
                                   if 'reader' in locals() else {}),
                                'error_code': ('CONTEXT_BUDGET_EXCEEDED' if isinstance(exc, ContextBudgetError) else
                                    getattr(exc, 'code', 'PLANNING_VALIDATION_FAILED' if isinstance(exc, ValueError) else 'PLANNING_INTERNAL_ERROR')),
                                'error_type': type(exc).__name__,
                                'error_cause_type': type(exc.__cause__).__name__ if exc.__cause__ else None}, 'failed')
                except Exception:
                    self.service.error_sink(job_id)
        finally:
            with self.service.lock:
                self.workers.discard(threading.current_thread())

    def require_complete(self, script, check_h3=True):
        if not all(script.get(k, '').strip() for k in ('process', 'constraints', 'prompt', 'group_description')):
            raise ValueError('请先补齐动作过程、画面约束、生成提示词和视频组介绍')
        issues = h3_errors(script['prompt'], script.get('target_seconds')) if check_h3 else []
        if issues:
            raise ValueError('H3校验未通过：' + '；'.join(issues[:8]))

    def production_script(self, db, card, batch, prompt_version_id=None):
        """生产合法性与人工审核分离；所有生产入口复用当前资料校验。"""
        self.same_scene(db, batch)
        if card.status == 'discarded':
            raise ValueError('策略已废弃，请先恢复')
        self.current_refs(db, card, batch)
        prompt = variants.selected(self, db, card, prompt_version_id)
        script = Script.model_validate({**card.data['script'], 'prompt': prompt['content']})
        self.validate_script(db, script, Brief.model_validate(batch.data['brief']), card.data.get('import_group_id'))
        self.require_complete(script.model_dump())
        return script.model_copy(update={'prompt': prompt['content']})

    def discard_waiting(self, db, card_id):
        """调用方持有服务锁和事务；废弃与移除等待任务原子完成。"""
        from .comfy_queue import assert_card_editable
        assert_card_editable(db, card_id)
        ids = []
        for job in self.service.db.list(db, 'comfy_job'):
            if job.parent == card_id and job.status == 'queued':
                ids.append(job.id)
                self.service.db.change(job, status='cancelled')
        state = db.get(Entity, 'comfy_queue')
        if ids and state:
            self.service.db.change(state, {**state.data, 'order': [id for id in state.data['order'] if id not in ids]})
        if ids:
            # 取消等待任务后让队列和工作台立即重建快照，不依赖下一次轮询。
            self.service.wake_all()

    def discard(self, db, card):
        """删除策略：取消等待任务并移除该策略的视频；正反成员一起移除，同组其他视频保留。"""
        self.discard_waiting(db, card.id)
        ids = set()
        for link in self.service.db.list(db, 'planning_asset', card.id):
            asset = db.get(Entity, link.data.get('asset_id'))
            if asset is not None and asset.kind == 'asset' and asset.status != 'removed':
                ids |= self.service.reverse_pair(db, asset.id)
        if ids:
            self.service.remove_assets(db, ids)
        return ids

    def revise(self, db, card, script, refs):
        from .comfy_queue import assert_card_editable
        assert_card_editable(db, card.id)
        prompts = copy.deepcopy(variants.ensure(self, db, card))
        if prompts[0]['content'] != script['prompt']:
            prompts[0].update(content=script['prompt'], revision=prompts[0]['revision'] + 1)
        prompts[0]['source_revisions'] = [*prompts[0].get('source_revisions', []), card.data['script_revision'] + 1]
        self.service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
        self.service.db.change(card, {**card.data, 'script': script, 'references': refs,
            'prompts': prompts, 'prompt_check': {'status': 'unchecked'},
            'script_revision': card.data['script_revision'] + 1, 'confirmed_revision': None,
            'prompt_format': 'fl2va-v1'}, 'draft')

    def apply_prompt_updates(self, db, card, update):
        prompts = copy.deepcopy(variants.ensure(self, db, card))
        seen = set()
        for item in update.prompt_updates:
            if item.id in seen:
                raise ValueError('重复修改同一提示词')
            seen.add(item.id)
            prompt = next((p for p in prompts if p['id'] == item.id), None)
            if prompt is None:
                raise ValueError('模型修改了不存在的提示词')
            issues = h3_errors(item.content, card.data['script']['target_seconds'])
            if issues:
                raise ValueError('提示词校验失败：' + '；'.join(issues[:4]))
            if prompt['content'] != item.content:
                prompt.update(content=item.content, revision=prompt['revision'] + 1)
        for content in update.new_prompts:
            issues = h3_errors(content, card.data['script']['target_seconds'])
            if issues:
                raise ValueError('新增提示词校验失败：' + '；'.join(issues[:4]))
            prompts.append({'id': uid(), 'name': f'提示词{len(prompts)+1}', 'content': content,
                            'revision': 1, 'source_revisions': []})
        if len(prompts) > 100:
            raise ValueError('每份策划最多100条提示词')
        self.service.db.change(card, {**card.data, 'prompts': prompts,
            'script': {**card.data['script'], 'prompt': prompts[0]['content']},
            'prompt_check': {'status': 'unchecked'}}, 'draft')

    def edit_card(self, id, values):
        with self.service.lock, self.service.db.transaction() as db:
            card = self.entity(db, id, 'planning_card')
            batch = self.batch(db, card.parent, True)
            if card.version != values.version:
                raise ValueError('剧本已变化，请刷新后编辑')
            brief = Brief.model_validate(batch.data['brief'])
            self.validate_script(db, values.script, brief, card.data.get('import_group_id'))
            self.revise(db, card, values.script.model_dump(), self.references(db, brief))
            return dump(card)

    def action(self, id, values):
        with self.service.lock, self.service.db.transaction() as db:
            card = self.entity(db, id, 'planning_card')
            from .comfy_queue import assert_card_editable
            assert_card_editable(db, card.id)
            batch = self.batch(db, card.parent, True)
            if card.version != values.version:
                raise ValueError('卡片已变化，请刷新')
            self.same_scene(db, batch)
            status = {'select': 'selected', 'confirm': 'confirmed', 'waiting': 'waiting_generation',
                      'discard': 'discarded', 'restore': 'draft'}[values.action]
            data = dict(card.data)
            if values.action == 'restore' and card.status != 'discarded':
                raise ValueError('只能恢复已废弃策略')
            if values.action == 'discard':
                self.discard(db, card)
            if values.action == 'select' and card.status not in ('candidate', 'discarded'):
                raise ValueError('只能选择候选或已放弃卡片')
            if values.action == 'select':
                data['confirmed_revision'] = None
            if values.action in ('confirm', 'waiting'):
                if card.status == 'discarded':
                    raise ValueError('请先重新选用已放弃卡片')
                self.current_refs(db, card, batch)
                data['references'] = copy.deepcopy(card.data['references'])
                self.validate_script(db, Script.model_validate(data['script']), Brief.model_validate(batch.data['brief']), data.get('import_group_id'))
                self.require_complete(data['script'])
                data['confirmed_revision'] = data['script_revision']
            self.service.db.change(card, data, status)
            return dump(card)

    def export(self, id, prompt_version_id=None):
        with self.service.lock, self.service.db.transaction() as db:
            card = self.entity(db, id, 'planning_card')
            batch = self.batch(db, card.parent)
            script = self.production_script(db, card, batch, prompt_version_id)
            return {'version': 1, 'avatar_id': batch.data['avatar_id'], 'card_id': id,
                    'generation_mode': 'FL2VA',
                    'frame_inputs': [{'role': role, 'picture': 'Picture '+str(n),
                        'pose_id': card.data['script'][side],
                        'reference': next(p['reference'] for p in card.data['references'] if p['id'] == card.data['script'][side])}
                        for n, (role, side) in enumerate((('first_frame', 'start'), ('last_frame', 'end')), 1)],
                    'script_revision': card.data['script_revision'], 'suggested_filename': 'F03-' + id + '.mp4',
                    'script': script.model_dump(), 'prompt_version_id': variants.selected(self, db, card, prompt_version_id)['id'], 'references': [p for p in card.data['references']
                        if p['id'] in (card.data['script']['start'], card.data['script']['end'])]}

    def import_batch(self, id, key, version=None, prompt_version_id=None):
        if not key or len(key) > 128: raise ValueError('上传准备须提供幂等键')
        with self.service.lock, self.service.db.transaction() as db:
            self.service.unlocked(db)
            card = self.entity(db, id, 'planning_card')
            batch = self.batch(db, card.parent, True)
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'plan_import:' + id, Receipt.key == key))
            if receipt:
                if receipt.result.get('request', {'version': None}) != {'version': version, **({'prompt_version_id': prompt_version_id} if prompt_version_id else {})}:
                    raise ValueError('同一上传准备幂等键不能用于不同策略版本')
                return receipt.result.get('response', receipt.result)
            if version is not None and card.version != version:
                raise ValueError('策略已变化，请刷新后核对再上传成品')
            script = self.production_script(db, card, batch, prompt_version_id)
            group_id = card.data.get('import_group_id') or script.group_id
            if not group_id:
                group_id = uid()
                db.add(VideoGroup(id=group_id, avatar_id=batch.data['avatar_id'], name=script.name,
                                  data=self.group_rules(script.model_dump(), batch.data.get('scene_id', ''))))
                db.flush()
            forward = db.get(VideoGroup, group_id)
            if not forward or forward.avatar_id != batch.data['avatar_id']:
                raise ValueError('关联的正向视频组不存在或归属已变更，不能自动另建组')
            reverse_group_id = card.data.get('reverse_group_id')
            if script.reversible and not reverse_group_id:
                reverse_group_id = uid()
                db.add(VideoGroup(id=reverse_group_id, avatar_id=batch.data['avatar_id'], name=script.reverse_name,
                    data=shared({**self.group_rules(script.model_dump(), batch.data.get('scene_id', '')),
                        'start': script.end, 'end': script.start, 'description': script.reverse_description,
                        'category': script.reverse_category, 'emotions': [script.reverse_emotion],
                        'allow_speech': script.reverse_allow_speech})))
                db.flush()
            # 已经关联双组后，即使后续修改策划，也继续向两组追加；绝不重写组资料。
            if reverse_group_id:
                reverse_group = db.get(VideoGroup, reverse_group_id)
                if not reverse_group or reverse_group.avatar_id != batch.data['avatar_id']:
                    raise ValueError('关联的反向视频组不存在或归属已变更，不能自动另建组')
            row = self.service.db.add(db, 'batch', {'avatar_id': batch.data['avatar_id'], 'group_id': group_id,
                'reverse_group_id': reverse_group_id,
                'scene_id': batch.data.get('scene_id', ''),
                'planning_card_id': id, 'prompt_version_id': variants.selected(self, db, card, prompt_version_id)['id'],
                'prompt_revision': variants.selected(self, db, card, prompt_version_id)['revision'],
                'planning_script': script.model_dump(), 'planning_script_revision': card.data['script_revision'], 'auto_enable': False,
                'defaults': {**self.group_rules(script.model_dump(), batch.data.get('scene_id', '')), 'description': script.group_description}}, 'open')
            self.service.db.change(card, {**card.data, 'import_group_id': group_id, 'reverse_group_id': reverse_group_id}, 'review')
            result = {'batch_id': row.id, 'group_id': group_id, 'reverse_group_id': reverse_group_id, 'card_id': id}
            db.add(Receipt(scope='plan_import:' + id, key=key,
                           result={'request': {'version': version, **({'prompt_version_id': prompt_version_id} if prompt_version_id else {})}, 'response': result}))
            return result

    def review(self, id, values):
        with self.service.lock, self.service.db.transaction() as db:
            self.service.unlocked(db)
            card = self.entity(db, id, 'planning_card')
            batch = self.batch(db, card.parent, True)
            asset = self.entity(db, values.asset_id, 'asset')
            source = db.get(Entity, asset.parent)
            if (not source or source.data.get('planning_card_id') != id
                    or self.service.owner_id(db, asset.data) != batch.data['avatar_id']):
                raise ValueError('只能关联本剧本上传批次的当前人物视频')
            revision = source.data['planning_script_revision']
            if values.action == 'accept':
                self.production_script(db, card, batch)
                if (revision != card.data['script_revision']
                        or not asset.data.get('confirmed') or asset.status in ('failed', 'removed')
                        or asset.group_id not in (source.data.get('group_id'), source.data.get('reverse_group_id'))
                        or not db.get(VideoGroup, asset.group_id)
                        or shared(asset.data) != shared(db.get(VideoGroup, asset.group_id).data)):
                    raise ValueError('请先检查实际首尾和当前视频组规则，且成品须对应当前策略版本')
            link_id = hashlib.sha256(('planning_asset:' + values.asset_id).encode()).hexdigest()
            link = db.get(Entity, link_id)
            status = {'link': 'review', 'accept': 'accepted', 'reject': 'rejected'}[values.action]
            data = {'asset_id': asset.id, 'script_revision': revision,
                    'prompt_version_id': source.data.get('prompt_version_id'),
                    'prompt_revision': source.data.get('prompt_revision'), 'note': values.note}
            if link:
                if values.action != 'link': self.service.db.change(link, data, status)
            else:
                self.service.db.add(db, 'planning_asset', data, status, id, link_id)
            if values.action == 'reject':
                self.service.db.change(asset, {**asset.data, 'enabled': False})
            accepted = any(r.status == 'accepted' and r.data['script_revision'] == card.data['script_revision']
                           for r in self.service.db.list(db, 'planning_asset', id))
            self.service.db.change(card, status='imported' if accepted else 'review')
            return dump(card)
