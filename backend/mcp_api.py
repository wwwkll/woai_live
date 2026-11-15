"""素材策划 MCP 接口的业务实现；向本机 MCP 桥提供技能、查询和写入三个工具入口。

范围：技能清单与详情、查询批次、策略、历史版本、视频组、视频素材、生成任务、检查任务和策划规则；
写入批次、策略、提示词、状态、检查和生成提交。视频素材、视频组和成品关联只读。
本模块不监听端口，由 main.py 挂到 /api/mcp 下，仅本机控制服务内部使用。
"""
import copy
import logging
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter
from pydantic import ValidationError

from . import planning_variants as variants
from . import skill_library
from .database import Entity, VideoGroup, uid
from .h3_validation import errors as h3_errors
from .planning import Brief, CardAction, CardUpdate, Planning, Script
from .planning_variants import BulkCheck, BulkItem, PromptCheck, PromptEdit

LOG = logging.getLogger('woai_live.mcp')

RULES_TTL_SECONDS = 5400
MAX_PROMPT_CHARS = 20000
MAX_PROMPT_TOTAL = 20000
MCP_MAX_SECONDS = 7
GEN_MIN_SECONDS = 2
TZ = timezone(timedelta(hours=8))
TOOL_NAMES = ('skill', 'query_materials', 'write_materials')
SKILL_ID = 'planning_rules'
CHECKS = (
    {'code': 'FIRST_LINE_ALIGNMENT',
     'rule': '首行为 Picture 1 首帧 0.00 秒、Picture 2 尾帧等于 target_seconds 且两位小数',
     'path_hint': 'prompts[].content 第 1 行'},
    {'code': 'PICTURE_PAIR_ONLY',
     'rule': '只允许 Picture 1 与 Picture 2，出现 Picture 3 及以上即失败',
     'path_hint': 'prompts[].content'},
    {'code': 'SECTION_ORDER',
     'rule': '三个有序字段 integrated_multimodal_description、overall_soundscape、non_diegetic_music，非空且不重复',
     'path_hint': 'prompts[].content'},
    {'code': 'SINGLE_SHOT',
     'rule': '主体描述只允许一个连续 [Shot 1]，不得多镜头跳切',
     'path_hint': 'integrated_multimodal_description'},
    {'code': 'LOCK_MARKERS',
     'rule': '主体描述必须含 OUTFIT LOCKED、POSITION LOCKED、NO DIALOGUE、NO NARRATION、NO SINGING、NO BACKGROUND MUSIC',
     'path_hint': 'integrated_multimodal_description'},
    {'code': 'ENDPOINT_PATH',
     'rule': '动作路径必须连接 Picture 1 与 Picture 2，并在尾帧停稳',
     'path_hint': 'integrated_multimodal_description'},
    {'code': 'NO_SPEECH_TAG',
     'rule': '不得出现对白标签、角色参考标签或 [reference generation] 前缀',
     'path_hint': 'prompts[].content'},
    {'code': 'SOUNDSCAPE_BAN',
     'rule': 'overall_soundscape 必须含 NO BACKGROUND MUSIC、NO MUSICAL SCORE、NO INSTRUMENTAL AUDIO、DIEGETIC、NO DIALOGUE、NO NARRATION、NO SINGING',
     'path_hint': 'overall_soundscape'},
    {'code': 'NON_DIEGETIC_NA',
     'rule': 'non_diegetic_music 必须单独为 N/A',
     'path_hint': 'non_diegetic_music'},
    {'code': 'PLACEHOLDER',
     'rule': '不得残留模板占位符',
     'path_hint': 'prompts[].content'},
)
_LIMITS = {'prompt_chars': MAX_PROMPT_CHARS, 'prompt_total_chars': MAX_PROMPT_TOTAL,
           'batch_seconds_min': 0.2, 'batch_seconds_max': MCP_MAX_SECONDS,
           'generate_seconds_min': GEN_MIN_SECONDS, 'generate_seconds_max': MCP_MAX_SECONDS,
           'generate_integer_seconds': True}
_TOKENS = {}
_TOKEN_LOCK = threading.Lock()


class McpError(Exception):
    """带错误码的业务错误；router 统一转换为 isError 结构。"""

    def __init__(self, code, message, retryable=False, issues=None, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.issues = issues
        self.extra = extra


def iso(value):
    return datetime.fromtimestamp(float(value or 0), TZ).isoformat()


def now_iso():
    return datetime.now(TZ).isoformat()


def preview(text, limit):
    text = str(text or '')
    return text if len(text) <= limit else text[:limit] + '…'


def rules_fingerprint(skill_id=SKILL_ID):
    return skill_library.detail(skill_id)['digest']


def rules_version(db, skill_id=SKILL_ID):
    from .prompts import current
    template = current(db, 'planning')
    return template['prompt_version']


def issue_rules_token(db, skill_id=SKILL_ID, digest=None):
    version = rules_version(db, skill_id)
    digest = digest or rules_fingerprint(skill_id)
    token = 'rt_' + secrets.token_urlsafe(24)
    expires = time.time() + RULES_TTL_SECONDS
    with _TOKEN_LOCK:
        for key, value in list(_TOKENS.items()):
            if value['expires'] <= time.time():
                _TOKENS.pop(key, None)
        _TOKENS[token] = {'expires': expires, 'version': version, 'digest': digest, 'skill_id': skill_id}
    return {'rules_token': token, 'expires_at': iso(expires), 'rules_version': version,
            'rules_digest': digest}


def require_rules_token(db, token, skill_id=SKILL_ID):
    if not token:
        raise McpError('RULES_NOT_READ', '请先调用 skill 工具获取技能清单，'
                                       '再传 skill_id 读取详情并获取 rules_token',
                       issues=[{'path': 'rules_token', 'code': 'RULES_NOT_READ', 'severity': 'error',
                                'message': '缺少 rules_token'}])
    with _TOKEN_LOCK:
        value = _TOKENS.get(token)
    if value is None or value['expires'] <= time.time():
        raise McpError('RULES_TOKEN_EXPIRED', '技能规则凭证不存在或已过期，请重新读取 skill 详情',
                       rules_version=rules_version(db, skill_id), rules_digest=rules_fingerprint(skill_id))
    if (value.get('skill_id') != skill_id or value['version'] != rules_version(db, skill_id)
            or value['digest'] != rules_fingerprint(skill_id)):
        raise McpError('RULES_OUTDATED', '技能规则已更新或凭证不属于该技能，请重新读取 skill 详情',
                       rules_version=rules_version(db, skill_id), rules_digest=rules_fingerprint(skill_id))
    return value


def check_mcp_seconds(value, label, path):
    number = float(value)
    if number > MCP_MAX_SECONDS or number < 0.2:
        raise McpError('VALIDATION_FAILED', '时长超出本接口范围', issues=[{
            'path': path, 'code': 'DURATION_EXCEEDED', 'severity': 'error',
            'message': f'{label}须在 0.2～{MCP_MAX_SECONDS} 秒内，当前 {number}'}])


def check_generate_seconds(value, path):
    number = float(value)
    if number != int(number) or not GEN_MIN_SECONDS <= number <= MCP_MAX_SECONDS:
        raise McpError('VALIDATION_FAILED', '生成时长不符合要求', issues=[{
            'path': path, 'code': 'DURATION_EXCEEDED', 'severity': 'error',
            'message': f'生成时长须为 {GEN_MIN_SECONDS}～{MCP_MAX_SECONDS} 的整数秒，当前 {value}'}])


def prompt_total(payload):
    total = 0
    for card in payload.get('cards') or []:
        total += len(str((card.get('script') or {}).get('prompt') or ''))
        total += sum(len(str(x)) for x in card.get('extra_prompts') or [])
    for update in payload.get('updates') or []:
        total += len(str((update.get('script') or {}).get('prompt') or ''))
        total += sum(len(str(x)) for x in update.get('new_prompts') or [])
        total += sum(len(str(x.get('content') or '')) for x in update.get('prompt_updates') or [])
    return total


def guard_prompt_size(payload):
    if prompt_total(payload) > MAX_PROMPT_TOTAL:
        raise McpError('PAYLOAD_TOO_LARGE', f'单次提交的提示词合计不能超过{MAX_PROMPT_TOTAL}字，请拆分调用')


def paginate(rows, page, page_size):
    page = max(1, int(page or 1))
    page_size = min(50, max(1, int(page_size or 20)))
    offset = (page - 1) * page_size
    items = rows[offset:offset + page_size]
    return {'page': page, 'page_size': page_size, 'total': len(rows),
            'has_more': offset + page_size < len(rows), 'items': items}


def audit(service, action, payload, result, error_code='', elapsed=0.0):
    """只记录动作、范围和计数，不写提示词正文或文件路径。"""
    try:
        record = {'time': now_iso(), 'action': action, 'error': error_code,
                  'ms': int(elapsed * 1000),
                  'keys': sorted(k for k in payload if k not in ('text', 'prompt', 'content', '_tool'))}
        if 'items' in result:
            record['result_count'] = len(result.get('items') or [])
        LOG.info('mcp.audit %s', record)
    except Exception:
        pass


def create_mcp_router(service, planning: Planning, queue):
    api = APIRouter(prefix='/api/mcp')

    def scope(db, avatar_id, scene_id=None, all_scenes=False):
        avatar = service.avatar(db, avatar_id)
        current = service.scene_id(db, avatar.id)
        resolved = current if scene_id is None else scene_id
        if all_scenes:
            resolved = ''
        scene = db.get(Entity, resolved).data if resolved else avatar.data.get('legacy_scene', {})
        if resolved and not scene:
            raise McpError('SCENE_NOT_RESOLVED', '场景不存在')
        return {'avatar_id': avatar.id, 'avatar_name': avatar.data.get('name', ''),
                'scene_id': resolved, 'scene_name': (scene or {}).get('name', '历史待整理') if scene else '',
                'all_scenes': bool(all_scenes)}, avatar, resolved, scene or {}

    def same_scene(db, batch):
        planning.same_scene(db, batch)

    def must(db, id, kind):
        row = db.get(Entity, id) if id else None
        if row is None or row.kind != kind:
            raise McpError('NOT_FOUND', '对象不存在或已移除')
        return row

    def batch_rows(db, avatar_id, scene_id, all_scenes):
        rows = [b for b in service.db.list(db, 'planning_batch', avatar_id)]
        if not all_scenes:
            rows = [b for b in rows if b.data.get('scene_id', '') == scene_id]
        return rows

    def card_rows(db, avatar_id, scene_id, all_scenes):
        batches = {b.id: b for b in batch_rows(db, avatar_id, scene_id, all_scenes)}
        rows = []
        for card in service.db.list(db, 'planning_card'):
            if card.parent in batches:
                rows.append((card, batches[card.parent]))
        return rows

    def prompt_views(db, card):
        prompts = variants.ensure(planning, db, card)
        return prompts

    def card_summary(db, card, batch):
        script = card.data.get('script', {})
        prompts = prompt_views(db, card)
        links = [r for r in service.db.list(db, 'planning_asset', card.id)
                 if (db.get(Entity, r.data.get('asset_id')) or None) is not None
                 and db.get(Entity, r.data.get('asset_id')).status != 'removed']
        current = [r for r in links if r.data.get('script_revision') == card.data.get('script_revision')]
        accepted = [r for r in current if r.status == 'accepted']
        group_ids = list(dict.fromkeys(g for g in (card.data.get('import_group_id'),
                                                   card.data.get('reverse_group_id'),
                                                   script.get('group_id')) if g))
        groups = []
        for gid in group_ids:
            group = db.get(Entity, gid)
            if group is not None:
                groups.append({'group_id': gid, 'group_name': group.data.get('name', group.id),
                               'role': 'primary' if gid == card.data.get('import_group_id') else
                                       'reverse' if gid == card.data.get('reverse_group_id') else 'script'})
        check = card.data.get('prompt_check') or {'status': 'unchecked'}
        return {'card_id': card.id, 'batch_id': card.parent,
                'batch_title': (batch.data.get('brief') or {}).get('title', ''),
                'name': script.get('name', ''), 'group_description': script.get('group_description', ''),
                'reason_preview': preview(script.get('reason'), 120),
                'purpose': script.get('purpose'), 'category': script.get('category'),
                'emotion': script.get('emotion'),
                'start_pose': {'pose_id': script.get('start'), 'name': pose_name(db, script.get('start')),
                               'description': preview(pose_note(db, batch, script.get('start')), 120)},
                'end_pose': {'pose_id': script.get('end'), 'name': pose_name(db, script.get('end')),
                             'description': preview(pose_note(db, batch, script.get('end')), 120)},
                'allow_speech': script.get('allow_speech'), 'target_seconds': script.get('target_seconds'),
                'status': card.status, 'script_revision': card.data.get('script_revision'),
                'reversible': script.get('reversible'), 'original_audio': {
                    'has_original_audio': script.get('has_original_audio'), 'types': script.get('original_audio_types'),
                    'description': script.get('original_audio_description'), 'source': 'prompt'},
                'prompt_count': len(prompts),
                'prompt_check': {'status': check.get('status'), 'issue_count': len(check.get('issues') or [])},
                'groups': groups,
                'asset_counts': {'total': len(links), 'current': len(current), 'accepted': len(accepted)},
                'has_video': bool(links), 'version': card.version,
                'created_at': iso(card.created), 'updated_at': iso(card.updated)}

    def pose_name(db, pose_id):
        row = db.get(Entity, pose_id) if pose_id else None
        return row.data.get('name', '') if row else ''

    def pose_note(db, batch, pose_id):
        if not pose_id:
            return ''
        row = db.get(Entity, pose_id)
        if row is None:
            return ''
        notes = ((batch.data.get('brief') or {}).get('pose_notes') or {}) if batch is not None else {}
        return notes.get(pose_id) or row.data.get('description', '')

    def batch_summary(db, batch):
        cards = service.db.list(db, 'planning_card', batch.id)
        cards = [c for c in cards if c.status != 'discarded']
        links = [l for c in cards for l in service.db.list(db, 'planning_asset', c.id)]
        job = next(iter(service.db.list(db, 'planning_job', batch.id)[-1:]), None)
        current = [l for c in cards for l in service.db.list(db, 'planning_asset', c.id)
                   if l.data.get('script_revision') == c.data.get('script_revision')]
        return {'batch_id': batch.id, 'title': (batch.data.get('brief') or {}).get('title', ''),
                'scene_id': batch.data.get('scene_id', ''), 'status': batch.status,
                'requirements_preview': preview((batch.data.get('brief') or {}).get('requirements'), 200),
                'card_count': len(cards), 'active_card_count': sum(c.status != 'discarded' for c in cards),
                'asset_count': len(links), 'current_version_asset_count': len(current),
                'latest_job': ({'status': job.status, 'error': job.data.get('error', ''),
                                'error_code': job.data.get('error_code', ''),
                                'finished_at': iso(job.data.get('finished_at'))} if job else None),
                'version': batch.version,
                'created_at': iso(batch.created), 'updated_at': iso(batch.updated)}

    def revision_summary(db, row):
        data = row.data
        return {'revision_id': row.id, 'card_id': row.parent,
                'script_revision': data.get('script_revision'), 'name': (data.get('script') or {}).get('name', ''),
                'group_description_preview': preview((data.get('script') or {}).get('group_description'), 120),
                'prompt_count': len(data.get('prompts') or []),
                'created_at': iso(row.created)}

    def group_summary(db, group, assets):
        data = service._group_data(db, group)
        members = [a for a in assets if a.get('group_id') == group.id]
        videos = [a for a in members if a.get('status') != 'failed' and a.get('object')]
        return {'group_id': group.id, 'group_name': group.data.get('name', group.id),
                'purpose': data.get('purpose'), 'category': data.get('category'),
                'emotions': data.get('emotions'), 'description': data.get('description', ''),
                'start_pose': {'pose_id': data.get('start'), 'name': pose_name(db, data.get('start')),
                               'description': preview(pose_note(db, None, data.get('start')), 120)},
                'end_pose': {'pose_id': data.get('end'), 'name': pose_name(db, data.get('end')),
                             'description': preview(pose_note(db, None, data.get('end')), 120)},
                'allow_speech': data.get('allow_speech'), 'chain_only': bool(data.get('chain_only')),
                'member_count': len(members), 'has_video': bool(videos), 'video_count': len(videos),
                'version': group.version,
                'created_at': iso(group.created), 'updated_at': iso(group.updated)}

    def asset_summary(asset):
        return {'asset_id': asset['id'], 'name': asset.get('name', ''),
                'code': asset.get('code', ''), 'group': {'group_id': asset.get('group_id') or '',
                                                         'group_name': asset.get('group_name') or ''},
                'group_description_preview': preview(asset.get('group_description'), 120),
                'purpose': asset.get('purpose'), 'category': asset.get('category'),
                'emotions': asset.get('emotions'),
                'start_pose': {'pose_id': asset.get('start'), 'name': asset.get('start_name', '')},
                'end_pose': {'pose_id': asset.get('end'), 'name': asset.get('end_name', '')},
                'allow_speech': asset.get('allow_speech'), 'duration': asset.get('duration'),
                'status': asset.get('status'), 'enabled': asset.get('enabled'),
                'confirmed': asset.get('confirmed'), 'has_planning': bool(asset.get('has_planning')),
                'planning_link_count': int(asset.get('planning_link_count') or 0),
                'media_state': asset.get('media_state'), 'lip_cache_state': asset.get('lip_cache_state'),
                'original_audio': asset.get('original_audio') or {'source': asset.get('original_audio_source', 'unknown')},
                'created_at': iso(asset.get('created')), 'updated_at': iso(asset.get('updated'))}

    def job_summary(job):
        data = job.data
        return {'job_id': job.id, 'card_id': job.parent,
                'card_name': (data.get('snapshot') or {}).get('script', {}).get('name', ''),
                'prompt_id': data.get('prompt_version_id'), 'status': job.status,
                'batch_size': data.get('batch_size'), 'target_count': data.get('target_count'),
                'completed_count': data.get('finished'), 'error': data.get('error', ''),
                'created_at': iso(job.created), 'updated_at': iso(job.updated)}

    def pose_objects(db, batch_snapshot=None):
        """按批次补充说明覆盖姿态自身说明，只返回文字。"""
        notes = (batch_snapshot or {}).get('pose_notes') or {}
        pose_ids = (batch_snapshot or {}).get('pose_ids') or []
        result = []
        for pose in service.db.list(db, 'pose'):
            if pose_ids and pose.id not in pose_ids:
                continue
            result.append({'pose_id': pose.id, 'name': pose.data.get('name', ''),
                           'description': notes.get(pose.id) or pose.data.get('description', ''),
                           'allowed': pose.id in pose_ids if pose_ids else True,
                           'note': notes.get(pose.id, ''),
                           'note_source': 'brief_note' if notes.get(pose.id) else 'pose',
                           'has_reference': bool(pose.data.get('reference')),
                           'version': pose.version})
        return result

    # ---------- query ----------

    def query(payload):
        action = payload.get('action')
        if action == 'scopes':
            return scopes(payload)
        if action == 'grep':
            return grep(payload)
        with service.db.transaction() as db:
            if action == 'context':
                return context(payload, db)
            if action in ('list', 'detail', 'job'):
                avatar_id = payload.get('avatar_id')
                if not avatar_id:
                    raise McpError('INVALID_ARGUMENT', '除 scopes 外必须提供 avatar_id')
                info, avatar, scene_id, scene = scope(db, avatar_id, payload.get('scene_id'),
                                                      bool(payload.get('include_all_scenes')))
                resource = payload.get('resource')
                if action == 'job':
                    return job_detail(payload, db, info)
                if resource == 'batch':
                    return batch_query(payload, db, info, avatar, scene_id, scene)
                if resource == 'card':
                    return card_query(payload, db, info, avatar, scene_id, scene)
                if resource == 'revision':
                    return revision_query(payload, db, info, avatar, scene_id, scene)
                if resource == 'group':
                    return group_query(payload, db, info, avatar, scene_id, scene)
                if resource == 'asset':
                    return asset_query(payload, db, info, avatar, scene_id, scene)
                if resource == 'generation_job':
                    return job_list(payload, db, info, avatar, scene_id, scene)
                raise McpError('INVALID_ARGUMENT', '不支持的 resource')
            raise McpError('INVALID_ARGUMENT', '不支持的 action')

    def grep(payload):
        """按行搜索直播侧正文，返回命中行号；供先定位再精确修改。"""
        from .text_search import TextMatcher, with_context
        try:
            matcher = TextMatcher(payload.get('keywords') or payload.get('q') or [],
                                  payload.get('mode') or 'all',
                                  bool(payload.get('regex')),
                                  bool(payload.get('case_sensitive')))
        except ValueError as exc:
            raise McpError('INVALID_ARGUMENT', str(exc))
        filters = payload.get('filters') or {}
        def value(name):
            return payload[name] if name in payload else filters.get(name)
        resources = payload.get('resources') or payload.get('resource') or [
            'avatar', 'scene', 'batch', 'card', 'prompt', 'asset', 'pose', 'group', 'skill_file']
        if isinstance(resources, str):
            resources = [resources]
        if not isinstance(resources, list):
            raise McpError('INVALID_ARGUMENT', 'resources 必须是字符串数组')
        avatar_filter = value('avatar_id') or ''
        scene_filter = value('scene_id') or ''
        batch_filter = value('batch_id') or ''
        card_filter = value('card_id') or ''
        prompt_filter = value('prompt_id') or ''
        status = value('status')
        type_filter = value('type')
        purpose = value('purpose')
        emotion = value('emotion')
        category = value('category')
        title_contains = (value('title_contains') or '').lower()
        try:
            limit = max(1, min(500, int(payload.get('limit') or 100)))
            offset = max(0, int(payload.get('offset') or 0))
            context_lines = max(0, min(3, int(payload.get('context_lines') or 0)))
        except (TypeError, ValueError):
            raise McpError('INVALID_ARGUMENT', 'limit/offset/context_lines 必须是整数')
        hits, seen = [], set()
        scanned = {}

        def title_ok(title):
            return not title_contains or title_contains in str(title or '').lower()

        def add(resource, row_id, title, field, text, extra=None, key_extra=''):
            if not title_ok(title):
                return
            for item in with_context(text, matcher.lines(text), context_lines):
                key = (resource, row_id, field, item['line_no'], key_extra)
                if key in seen:
                    continue
                seen.add(key)
                hits.append({'resource': resource, 'id': row_id, 'title': title,
                             'field': field, **(extra or {}), **item})

        def add_field(resource, row_id, title, field, text, extra=None):
            if not title_ok(title):
                return
            for item in matcher.field(field, text):
                key = (resource, row_id, field, 0, '')
                if key in seen:
                    continue
                seen.add(key)
                hits.append({'resource': resource, 'id': row_id, 'title': title,
                             'field': field, **(extra or {}), **item})

        with service.db.transaction() as db:
            avatars = {row.id: row for row in service.avatars(db)}
            batches = {row.id: row for row in service.db.list(db, 'planning_batch')}
            if 'avatar' in resources:
                for avatar in avatars.values():
                    if avatar_filter and avatar.id != avatar_filter:
                        continue
                    scanned['avatar'] = scanned.get('avatar', 0) + 1
                    extra = {'avatar_id': avatar.id, 'status': avatar.status}
                    add_field('avatar', avatar.id, avatar.data.get('name'), 'name',
                              avatar.data.get('name', ''), extra)
                    add('avatar', avatar.id, avatar.data.get('name'), 'persona',
                        avatar.data.get('persona', ''), extra)

            if 'scene' in resources:
                for avatar in avatars.values():
                    if avatar_filter and avatar.id != avatar_filter:
                        continue
                    for scene in service.scenes(db, avatar.id):
                        if scene_filter and scene.get('id') != scene_filter:
                            continue
                        scanned['scene'] = scanned.get('scene', 0) + 1
                        extra = {'avatar_id': avatar.id, 'scene_id': scene.get('id')}
                        title = scene.get('name') or '历史待整理'
                        add_field('scene', scene.get('id'), title, 'name', title, extra)
                        add('scene', scene.get('id'), title, 'appearance',
                            scene.get('appearance', ''), extra)
                        add('scene', scene.get('id'), title, 'background',
                            scene.get('background', ''), extra)

            if 'batch' in resources:
                for batch in batches.values():
                    if avatar_filter and batch.data.get('avatar_id') != avatar_filter:
                        continue
                    if scene_filter and batch.data.get('scene_id') != scene_filter:
                        continue
                    if batch_filter and batch.id != batch_filter:
                        continue
                    if status and batch.status != status:
                        continue
                    scanned['batch'] = scanned.get('batch', 0) + 1
                    brief = batch.data.get('brief') or {}
                    title = brief.get('title') or '未命名批次'
                    extra = {'avatar_id': batch.data.get('avatar_id'),
                             'scene_id': batch.data.get('scene_id'), 'batch_id': batch.id,
                             'status': batch.status}
                    add_field('batch', batch.id, title, 'title', title, extra)
                    for field in ('requirements', 'amplitude'):
                        add('batch', batch.id, title, field, brief.get(field, ''), extra)
                    for pose_id, note in (brief.get('pose_notes') or {}).items():
                        add('batch', batch.id, title, 'pose_note', note,
                            {**extra, 'pose_id': pose_id}, key_extra=pose_id)

            if 'card' in resources or 'prompt' in resources:
                for card in service.db.list(db, 'planning_card'):
                    batch = batches.get(card.parent)
                    if batch is None:
                        continue
                    if avatar_filter and batch.data.get('avatar_id') != avatar_filter:
                        continue
                    if scene_filter and batch.data.get('scene_id') != scene_filter:
                        continue
                    if batch_filter and batch.id != batch_filter:
                        continue
                    if card_filter and card.id != card_filter:
                        continue
                    if status and card.status != status:
                        continue
                    script = card.data.get('script') or {}
                    if purpose and script.get('purpose') != purpose:
                        continue
                    if emotion and script.get('emotion') != emotion:
                        continue
                    if category and script.get('category') != category:
                        continue
                    if 'card' in resources:
                        scanned['card'] = scanned.get('card', 0) + 1
                        title = script.get('name') or '未命名策略'
                        extra = {'avatar_id': batch.data.get('avatar_id'),
                                 'scene_id': batch.data.get('scene_id'), 'batch_id': batch.id,
                                 'card_id': card.id, 'status': card.status}
                        for field in ('name', 'reason', 'process', 'constraints',
                                      'group_description', 'reverse_name', 'reverse_description',
                                      'purpose', 'category', 'emotion', 'start', 'end'):
                            add('card', card.id, title, 'script.' + field,
                                script.get(field, ''), extra)
                    if 'prompt' in resources:
                        for prompt in card.data.get('prompts') or []:
                            if prompt_filter and prompt.get('id') != prompt_filter:
                                continue
                            scanned['prompt'] = scanned.get('prompt', 0) + 1
                            title = '策略「%s」提示词%s' % (
                                script.get('name') or '', prompt.get('name') or '')
                            extra = {'avatar_id': batch.data.get('avatar_id'),
                                     'scene_id': batch.data.get('scene_id'),
                                     'batch_id': batch.id, 'card_id': card.id,
                                     'prompt_id': prompt.get('id'),
                                     'prompt_name': prompt.get('name'),
                                     'revision': prompt.get('revision')}
                            add_field('prompt', card.id, title, 'prompt_name',
                                      prompt.get('name', ''), extra)
                            add('prompt', card.id, title, 'content',
                                prompt.get('content', ''), extra,
                                key_extra=str(prompt.get('id')))

            if 'revision' in resources:
                for revision in service.db.list(db, 'planning_revision'):
                    card = db.get(Entity, revision.parent)
                    if card is None or card.kind != 'planning_card':
                        continue
                    batch = batches.get(card.parent)
                    if batch is None:
                        continue
                    if avatar_filter and batch.data.get('avatar_id') != avatar_filter:
                        continue
                    if scene_filter and batch.data.get('scene_id') != scene_filter:
                        continue
                    if batch_filter and batch.id != batch_filter:
                        continue
                    if card_filter and card.id != card_filter:
                        continue
                    scanned['revision'] = scanned.get('revision', 0) + 1
                    for prompt in revision.data.get('prompts') or []:
                        if prompt_filter and prompt.get('id') != prompt_filter:
                            continue
                        extra = {'avatar_id': batch.data.get('avatar_id'),
                                 'batch_id': batch.id, 'card_id': card.id,
                                 'revision_id': revision.id,
                                 'prompt_id': prompt.get('id'),
                                 'prompt_name': prompt.get('name')}
                        add('revision', revision.id,
                            '历史版本「%s」' % (revision.data.get('script', {}).get('name') or ''),
                            'content', prompt.get('content', ''), extra,
                            key_extra=str(prompt.get('id')))

            if 'asset' in resources:
                for asset in service.db.list(db, 'asset'):
                    if asset.status == 'removed':
                        continue
                    if avatar_filter and service.owner_id(db, asset.data) != avatar_filter:
                        continue
                    if scene_filter and asset.data.get('scene_id', '') != scene_filter:
                        continue
                    if type_filter and asset.data.get('type') != type_filter:
                        continue
                    if status and asset.status != status:
                        continue
                    scanned['asset'] = scanned.get('asset', 0) + 1
                    extra = {'asset_id': asset.id, 'avatar_id': service.owner_id(db, asset.data),
                             'scene_id': asset.data.get('scene_id', ''),
                             'type': asset.data.get('type'), 'status': asset.status}
                    for field in ('name', 'description', 'use', 'category', 'group_description'):
                        add('asset', asset.id, asset.data.get('name'), field,
                            asset.data.get(field, ''), extra)

            if 'pose' in resources:
                for pose in service.db.list(db, 'pose'):
                    if avatar_filter and service.owner_id(db, pose.data) != avatar_filter:
                        continue
                    if scene_filter and pose.data.get('scene_id', '') != scene_filter:
                        continue
                    if status and pose.status != status:
                        continue
                    scanned['pose'] = scanned.get('pose', 0) + 1
                    extra = {'pose_id': pose.id, 'avatar_id': service.owner_id(db, pose.data),
                             'scene_id': pose.data.get('scene_id', ''), 'status': pose.status}
                    add_field('pose', pose.id, pose.data.get('name'), 'name',
                              pose.data.get('name', ''), extra)
                    add('pose', pose.id, pose.data.get('name'), 'description',
                        pose.data.get('description', ''), extra)

            if 'group' in resources:
                for group in db.query(VideoGroup):
                    if avatar_filter and group.avatar_id != avatar_filter:
                        continue
                    if status and group.data.get('status') != status:
                        continue
                    scanned['group'] = scanned.get('group', 0) + 1
                    extra = {'avatar_id': group.avatar_id, 'group_id': group.id}
                    add_field('group', group.id, group.name, 'name', group.name, extra)
                    add('group', group.id, group.name, 'description',
                        group.data.get('description', ''), extra)

            if 'skill_file' in resources:
                for item in skill_library.catalog()['skills']:
                    try:
                        detail = skill_library.detail(item['skill_id'])
                    except ValueError:
                        continue
                    for file in detail.get('files') or []:
                        scanned['skill_file'] = scanned.get('skill_file', 0) + 1
                        extra = {'skill_id': item['skill_id'], 'file': file['name']}
                        add('skill_file', item['skill_id'] + ':' + file['name'],
                            detail.get('name') or item['skill_id'], 'content',
                            file.get('content', ''), extra)

        total = len(hits)
        return {'action': 'grep', 'keywords': matcher.keywords, 'mode': matcher.mode,
                'resources': resources, 'total': total, 'offset': offset, 'limit': limit,
                'has_more': offset + limit < total, 'scanned': scanned,
                'hits': hits[offset:offset + limit]}

    def skill(payload):
        skill_id = str(payload.get('skill_id') or '').strip()
        if not skill_id:
            library = skill_library.catalog()
            return {'content': library['content'], 'skills': library['skills'],
                    'updated_at': library['updated_at']}
        try:
            library = skill_library.detail(skill_id)
        except ValueError as exc:
            raise McpError('NOT_FOUND', str(exc))
        with service.db.transaction() as db:
            issued = issue_rules_token(db, skill_id, library['digest'])
        planning = skill_id == SKILL_ID
        return {'skill_id': skill_id, 'name': library['name'],
                'rules_version': issued['rules_version'], 'rules_digest': issued['rules_digest'],
                'rules_token': issued['rules_token'], 'expires_at': issued['expires_at'],
                'main_file': library['main_file'], 'content': library['content'],
                'files': library['files'],
                'sections': [{'id': entry['name'], 'title': entry['name'], 'bytes': entry['bytes']}
                             for entry in library['files']],
                'checks': list(CHECKS) if planning else [],
                'limits': dict(_LIMITS) if planning else {},
                'updated_at': library['updated_at']}

    def scopes(payload):
        with service.db.transaction() as db:
            items = []
            for avatar in service.avatars(db):
                scenes = service.scenes(db, avatar.id)
                selected = service.scene_id(db, avatar.id)
                items.append({'avatar_id': avatar.id, 'name': avatar.data.get('name', ''),
                              'persona_preview': preview(avatar.data.get('persona'), 120),
                              'scene_count': len(scenes), 'current_scene_id': selected,
                              'scenes': [{'scene_id': s.get('id', ''), 'name': s.get('name', ''),
                                          'current': s.get('id', '') == selected} for s in scenes]})
            return {'items': items, 'total': len(items)}

    def context(payload, db):
        info, avatar, scene_id, scene = scope(db, payload.get('avatar_id'), payload.get('scene_id'),
                                              bool(payload.get('include_all_scenes')))
        batch_id = payload.get('batch_id')
        batch = planning.batch(db, batch_id) if batch_id else None
        if batch:
            same_scene(db, batch)
            brief = batch.data.get('brief') or {}
        else:
            brief = {}
        poses = pose_objects(db, brief)
        result = {'avatar': {'avatar_id': avatar.id, 'name': avatar.data.get('name', ''),
                             'persona': avatar.data.get('persona', '')},
                  'scene': {'scene_id': scene_id, 'name': scene.get('name', '历史待整理'),
                            'appearance': scene.get('appearance', ''), 'background': scene.get('background', '')},
                  'poses': poses}
        options = payload.get('detail_options') or {}
        if options.get('include_inventory', True):
            result['inventory'] = planning.inventory(db, avatar.id, scene_id)
        return result

    def batch_query(payload, db, info, avatar, scene_id, scene):
        if payload.get('action') == 'detail':
            row = planning.batch(db, payload.get('id'))
            same_scene(db, row)
            cards = service.db.list(db, 'planning_card', row.id)
            job = next(iter(service.db.list(db, 'planning_job', row.id)[-1:]), None)
            item = {'batch_id': row.id, 'title': (row.data.get('brief') or {}).get('title', ''),
                    'status': row.status, 'brief': row.data.get('brief'),
                    'references': row.data.get('references'), 'version': row.version,
                    'created_at': iso(row.created), 'updated_at': iso(row.updated),
                    'cards': [card_summary(db, c, row) for c in cards],
                    'latest_job': ({'status': job.status, 'error': job.data.get('error', ''),
                                    'error_code': job.data.get('error_code', '')} if job else None)}
            options = payload.get('detail_options') or {}
            if options.get('include_messages'):
                messages = service.db.list(db, 'planning_message', row.id)
                item['messages'] = [{'role': m.data.get('role'), 'text': m.data.get('text'),
                                     'created_at': iso(m.created)} for m in messages[-50:]]
            return {'item': item}
        rows = [batch_summary(db, b) for b in batch_rows(db, avatar.id, scene_id, info['all_scenes'])]
        filters = payload.get('filters') or {}
        if filters.get('status'):
            rows = [r for r in rows if r['status'] == filters['status']]
        if filters.get('has_cards') is not None:
            rows = [r for r in rows if bool(r['card_count']) == bool(filters['has_cards'])]
        rows.sort(key=lambda r: r['created_at'], reverse=True)
        return paginate(rows, payload.get('page'), payload.get('page_size'))

    def card_query(payload, db, info, avatar, scene_id, scene):
        if payload.get('action') == 'detail':
            card = must(db, payload.get('id'), 'planning_card')
            batch = planning.batch(db, card.parent)
            same_scene(db, batch)
            prompts = prompt_views(db, card)
            options = payload.get('detail_options') or {}
            wanted = options.get('prompt_ids')
            selected = [p for p in prompts if not wanted or p['id'] in wanted][:8]
            if wanted and len(wanted) > 8:
                raise McpError('INVALID_ARGUMENT', 'prompt_ids 一次最多 8 个')
            item = card_summary(db, card, batch)
            item['script'] = card.data.get('script')
            item['batch'] = {'batch_id': batch.id, 'title': (batch.data.get('brief') or {}).get('title', ''),
                             'status': batch.status}
            item['prompts'] = [{'prompt_id': p['id'], 'name': p.get('name'), 'revision': p.get('revision'),
                                'source_revisions': p.get('source_revisions'),
                                'byte_size': len(p.get('content', '').encode('utf-8')),
                                'line_count': len(p.get('content', '').split('\n')),
                                'content': p.get('content') if options.get('include_prompt_content', True) else None,
                                **({'lines': [{'line_no': n, 'text': line}
                                              for n, line in enumerate(p.get('content', '').split('\n'), 1)]}
                                   if options.get('include_prompt_lines') else {})}
                               for p in selected]
            item['references'] = card.data.get('references', [])
            item['assets'] = []
            for link in service.db.list(db, 'planning_asset', card.id):
                asset = db.get(Entity, link.data.get('asset_id'))
                if asset is not None and asset.status != 'removed':
                    item['assets'].append({'asset_id': asset.id, 'script_revision': link.data.get('script_revision'),
                                           'prompt_id': link.data.get('prompt_version_id'),
                                           'review_status': link.status,
                                           'is_current_script_revision': link.data.get('script_revision') == card.data.get('script_revision')})
            return {'item': item}
        rows = [(card, batch) for card, batch in card_rows(db, avatar.id, scene_id, info['all_scenes'])]
        filters = payload.get('filters') or {}
        if not filters.get('include_discarded'):
            rows = [(c, b) for c, b in rows if c.status != 'discarded']
        items = [card_summary(db, c, b) for c, b in rows]
        if filters.get('status'):
            items = [i for i in items if i['status'] == filters['status']]
        if filters.get('purpose'):
            items = [i for i in items if i['purpose'] == filters['purpose']]
        if filters.get('emotion'):
            items = [i for i in items if i['emotion'] == filters['emotion']]
        if filters.get('category'):
            items = [i for i in items if filters['category'].lower() in str(i['category'] or '').lower()]
        if filters.get('batch_id'):
            items = [i for i in items if i['batch_id'] == filters['batch_id']]
        if filters.get('start_pose_id'):
            items = [i for i in items if (i['start_pose'] or {}).get('pose_id') == filters['start_pose_id']]
        if filters.get('end_pose_id'):
            items = [i for i in items if (i['end_pose'] or {}).get('pose_id') == filters['end_pose_id']]
        if filters.get('has_asset') is not None:
            items = [i for i in items if i['has_video'] == bool(filters['has_asset'])]
        if filters.get('has_current_asset') is not None:
            items = [i for i in items if bool(i['asset_counts']['current']) == bool(filters['has_current_asset'])]
        if filters.get('allow_speech') is not None:
            items = [i for i in items if bool(i['allow_speech']) == bool(filters['allow_speech'])]
        if filters.get('ids'):
            ids = set(filters['ids'])
            items = [i for i in items if i['card_id'] in ids]
        items.sort(key=lambda i: i['updated_at'], reverse=True)
        return paginate(items, payload.get('page'), payload.get('page_size'))

    def revision_query(payload, db, info, avatar, scene_id, scene):
        if payload.get('action') == 'detail':
            row = db.get(Entity, payload.get('id'))
            if row is None or row.kind != 'planning_revision':
                raise McpError('NOT_FOUND', '历史版本不存在')
            return {'item': {'revision_id': row.id, 'card_id': row.parent,
                             'script_revision': row.data.get('script_revision'),
                             'script': row.data.get('script'), 'prompts': row.data.get('prompts'),
                             'references': row.data.get('references'),
                             'created_at': iso(row.created)}}
        filters = payload.get('filters') or {}
        card_id = payload.get('id') or filters.get('card_id')
        if not card_id:
            raise McpError('INVALID_ARGUMENT', '查询历史版本必须提供 card_id')
        rows = [revision_summary(db, r) for r in service.db.list(db, 'planning_revision', card_id)]
        rows.sort(key=lambda r: r['created_at'], reverse=True)
        return paginate(rows, payload.get('page'), payload.get('page_size'))

    def group_query(payload, db, info, avatar, scene_id, scene):
        assets = service.assets(db, avatar.id)
        groups = [g for g in service.db.list(db, 'video_group') if g.avatar_id == avatar.id]
        if payload.get('action') == 'detail':
            row = next((g for g in groups if g.id == payload.get('id')), None)
            if row is None:
                raise McpError('NOT_FOUND', '视频组不存在')
            item = group_summary(db, row, assets)
            members = [asset_summary(a) for a in assets if a.get('group_id') == row.id]
            options = payload.get('detail_options') or {}
            if options.get('include_members', True):
                item['members'] = paginate(members, payload.get('member_page'), payload.get('member_page_size'))
            item['planning_refs'] = planning.inventory(db, avatar.id, scene_id).get('groups', [])
            return {'item': item}
        rows = [group_summary(db, g, assets) for g in groups]
        filters = payload.get('filters') or {}
        if filters.get('purpose'):
            rows = [r for r in rows if r['purpose'] == filters['purpose']]
        if filters.get('category'):
            rows = [r for r in rows if filters['category'].lower() in str(r['category'] or '').lower()]
        if filters.get('emotion'):
            rows = [r for r in rows if filters['emotion'] in (r['emotions'] or [])]
        if filters.get('has_video') is not None:
            rows = [r for r in rows if r['has_video'] == bool(filters['has_video'])]
        if filters.get('chain_only') is not None:
            rows = [r for r in rows if r['chain_only'] == bool(filters['chain_only'])]
        if filters.get('allow_speech') is not None:
            rows = [r for r in rows if bool(r['allow_speech']) == bool(filters['allow_speech'])]
        if filters.get('ids'):
            ids = set(filters['ids'])
            rows = [r for r in rows if r['group_id'] in ids]
        rows.sort(key=lambda r: r['updated_at'], reverse=True)
        return paginate(rows, payload.get('page'), payload.get('page_size'))

    def asset_query(payload, db, info, avatar, scene_id, scene):
        assets = service.assets(db, avatar.id)
        if payload.get('action') == 'detail':
            asset = next((a for a in assets if a['id'] == payload.get('id')), None)
            if asset is None:
                raise McpError('NOT_FOUND', '视频素材不存在')
            item = asset_summary(asset)
            links = []
            for link in service.db.list(db, 'planning_asset'):
                if link.data.get('asset_id') != asset['id']:
                    continue
                card = db.get(Entity, link.parent)
                if card is None:
                    continue
                links.append({'card_id': link.parent, 'batch_id': card.parent,
                              'prompt_id': link.data.get('prompt_version_id'),
                              'prompt_revision': link.data.get('prompt_revision'),
                              'script_revision': link.data.get('script_revision'),
                              'review_status': link.status,
                              'is_current_script_revision': link.data.get('script_revision') == card.data.get('script_revision'),
                              'linked_at': iso(link.created)})
            item['planning_links'] = links
            item['check_details'] = {'status': asset.get('check_status'), 'reason': asset.get('check_reason'),
                                     'checked_at': iso(asset.get('checked')) if asset.get('checked') else None}
            item['endpoint'] = {'start': asset.get('start'), 'end': asset.get('end')}
            item['reverse'] = asset.get('reverse')
            return {'item': item}
        rows = [asset_summary(a) for a in assets]
        filters = payload.get('filters') or {}
        if filters.get('group_id'):
            rows = [r for r in rows if r['group']['group_id'] == filters['group_id']]
        if filters.get('status'):
            rows = [r for r in rows if r['status'] == filters['status']]
        if filters.get('enabled') is not None:
            rows = [r for r in rows if bool(r['enabled']) == bool(filters['enabled'])]
        if filters.get('confirmed') is not None:
            rows = [r for r in rows if bool(r['confirmed']) == bool(filters['confirmed'])]
        if filters.get('purpose'):
            rows = [r for r in rows if r['purpose'] == filters['purpose']]
        if filters.get('category'):
            rows = [r for r in rows if filters['category'].lower() in str(r['category'] or '').lower()]
        if filters.get('emotion'):
            rows = [r for r in rows if filters['emotion'] in (r['emotions'] or [])]
        if filters.get('media_state'):
            rows = [r for r in rows if r['media_state'] == filters['media_state']]
        if filters.get('ids'):
            ids = set(filters['ids'])
            rows = [r for r in rows if r['asset_id'] in ids]
        rows.sort(key=lambda r: r['updated_at'], reverse=True)
        return paginate(rows, payload.get('page'), payload.get('page_size'))

    def job_list(payload, db, info, avatar, scene_id, scene):
        rows = []
        for job in service.db.list(db, 'comfy_job'):
            card = db.get(Entity, job.parent)
            if card is None or card.kind != 'planning_card':
                continue
            if job.data.get('avatar_id') not in (None, avatar.id):
                continue
            rows.append(job_summary(job))
        filters = payload.get('filters') or {}
        if filters.get('card_id'):
            rows = [r for r in rows if r['card_id'] == filters['card_id']]
        if filters.get('status'):
            rows = [r for r in rows if r['status'] == filters['status']]
        if filters.get('prompt_id'):
            rows = [r for r in rows if r['prompt_id'] == filters['prompt_id']]
        rows.sort(key=lambda r: r['updated_at'], reverse=True)
        return paginate(rows, payload.get('page'), payload.get('page_size'))

    def job_detail(payload, db, info):
        job_id = payload.get('job_id')
        job = db.get(Entity, job_id) if job_id else None
        if job is None:
            raise McpError('NOT_FOUND', '任务不存在')
        if job.kind == 'comfy_job':
            return {'item': job_summary(job)}
        if job.kind == 'planning_job':
            data = job.data
            return {'item': {'job_id': job.id, 'status': job.status, 'mode': data.get('mode', ''),
                             'error': data.get('error', ''), 'error_code': data.get('error_code', ''),
                             'card_id': data.get('card_id') or job.parent,
                             'created_at': iso(job.created),
                             'finished_at': iso(data.get('finished_at')) if data.get('finished_at') else None,
                             'card_count': data.get('card_count')}}
        if job.kind == 'planning_check_batch':
            return {'item': {'job_id': job.id, 'status': job.status, 'items': job.data.get('items', []),
                             'skipped': job.data.get('skipped', []), 'results': job.data.get('results', [])}}
        raise McpError('NOT_FOUND', '任务类型不支持')

    # ---------- write ----------

    def write(payload):
        action = payload.get('action')
        dry = bool(payload.get('dry_run'))
        started = time.monotonic()
        handlers = {'create_batch': create_batch, 'update_batch': update_batch,
                    'save_cards': save_cards, 'edit_prompt': edit_prompt, 'add_prompt': add_prompt,
                    'delete_prompt': delete_prompt, 'set_state': set_state,
                    'check_prompt': check_prompt, 'check_prompts': check_prompts, 'generate': generate}
        handler = handlers.get(action)
        if handler is None:
            raise McpError('INVALID_ARGUMENT', '不支持的写入动作')
        result = handler(payload, dry)
        audit(service, action, payload, result, elapsed=time.monotonic() - started)
        if dry:
            return {**result, 'dry_run': True}
        return result

    def create_batch(payload, dry):
        data = payload.get('payload') or {}
        values = {'avatar_id': payload.get('avatar_id'), **data}
        brief = Brief.model_validate(values)
        check_mcp_seconds(brief.duration_max, '批次最长时长', 'payload.duration_max')
        if dry:
            with service.db.transaction() as db:
                service.avatar(db, brief.avatar_id)
                planning.references(db, brief)
            return {'valid': True, 'issues': []}
        return {'batch': planning.create(brief)}

    def update_batch(payload, dry):
        data = payload.get('payload') or {}
        batch_id = payload.get('batch_id')
        version = payload.get('expected_version')
        if not batch_id or version is None:
            raise McpError('INVALID_ARGUMENT', '修改批次需要 batch_id 和 expected_version')
        with service.db.transaction() as db:
            row = planning.batch(db, batch_id, True)
            values = {'avatar_id': row.data['avatar_id'], **data}
        brief = Brief.model_validate(values)
        check_mcp_seconds(brief.duration_max, '批次最长时长', 'payload.duration_max')
        if dry:
            with service.db.transaction() as db:
                row = planning.batch(db, batch_id, True)
                same_scene(db, row)
                planning.references(db, brief)
            return {'valid': True, 'issues': []}
        return {'batch': planning.update(batch_id, brief, version)}

    def save_cards(payload, dry):
        guard_prompt_size(payload.get('payload') or {})
        data = payload.get('payload') or {}
        batch_id = payload.get('batch_id')
        if not batch_id:
            raise McpError('INVALID_ARGUMENT', 'save_cards 需要 batch_id')
        with service.db.transaction() as db:
            batch = planning.batch(db, batch_id, True)
            same_scene(db, batch)
            brief = Brief.model_validate(batch.data['brief'])
            existing = service.db.list(db, 'planning_card', batch_id)
            new_cards = len(data.get('cards') or [])
            if len([c for c in existing if c.status != 'discarded']) + new_cards > brief.max_candidates:
                raise McpError('VALIDATION_FAILED', '新建策略超过批次候选上限', issues=[{
                    'path': 'payload.cards', 'code': 'CANDIDATE_LIMIT', 'severity': 'error',
                    'message': f'候选上限 {brief.max_candidates}'}])
            if len(existing) + new_cards > 100:
                raise McpError('VALIDATION_FAILED', '批次策略已达100份上限')
            if new_cards + len(data.get('updates') or []) + len(data.get('deletes') or []) > 10:
                raise McpError('VALIDATION_FAILED', '单次新增、修改和删除合计不能超过10条')
            if touches_prompt(db, data):
                require_rules_token(db, payload.get('rules_token'))
            prepared = prepare_save(db, batch_id, brief, data)
        if dry:
            return {'valid': True, 'issues': [],
                    'preview': {'cards': len(prepared['cards']), 'updates': len(prepared['updates']),
                                'deletes': len(prepared['deletes'])},
                    'cards_created': [], 'cards_updated': [], 'cards_deleted': []}
        created, updated, deleted = [], [], []
        with service.lock, service.db.transaction() as db:
            batch = planning.batch(db, batch_id, True)
            same_scene(db, batch)
            brief = Brief.model_validate(batch.data['brief'])
            refs = planning.references(db, brief)
            for item in prepared['deletes']:
                card = must(db, item['card_id'], 'planning_card')
                if card.parent != batch_id or card.version != item['version']:
                    raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
                from .comfy_queue import assert_card_editable
                assert_card_editable(db, card.id)
                service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
                planning.discard_waiting(db, card.id)
                service.db.change(card, {**card.data, 'confirmed_revision': None}, 'discarded')
                deleted.append({'card_id': card.id, 'version': card.version})
            for item in prepared['updates']:
                card = must(db, item['card_id'], 'planning_card')
                if card.parent != batch_id or card.version != item['version']:
                    raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
                script = item['script']
                if item['new_prompts'] or item['prompt_updates']:
                    from .comfy_queue import assert_card_editable
                    assert_card_editable(db, card.id)
                    if script.model_dump() != Script.model_validate(card.data['script']).model_dump():
                        raise McpError('VALIDATION_FAILED', '提示词操作时 script 必须与当前策略完全一致')
                    variants.ensure(planning, db, card)
                    service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
                    planning.apply_prompt_updates(db, card, CardUpdate(
                        card_id=card.id, version=item['version'], script=script,
                        new_prompts=item['new_prompts'], prompt_updates=item['prompt_updates']))
                else:
                    planning.revise(db, card, script.model_dump(), refs)
                updated.append({'card_id': card.id, 'version': card.version})
            for item in prepared['cards']:
                row_data = {'script': item['script'].model_dump(), 'references': refs, 'script_revision': 1,
                            'confirmed_revision': None, 'simulation': service.simulation,
                            'prompt_format': 'fl2va-v1'}
                if item['prompts']:
                    row_data['prompts'] = item['prompts']
                row = service.db.add(db, 'planning_card', row_data, 'candidate', batch_id)
                created.append({'card_id': row.id, 'version': row.version,
                                'prompt_id': item['prompts'][0]['id'] if item['prompts'] else None})
            return {'cards_created': created, 'cards_updated': updated, 'cards_deleted': deleted,
                    'batch_version': batch.version}

    def touches_prompt(db, data):
        """只有提示词正文真的变化才要求规则凭证；原样回传公共字段不要求。"""
        for item in data.get('cards') or []:
            script = item.get('script') or {}
            if str(script.get('prompt') or '').strip() or item.get('extra_prompts'):
                return True
        for item in data.get('updates') or []:
            if item.get('new_prompts') or item.get('prompt_updates'):
                return True
            card = db.get(Entity, item.get('card_id'))
            current = ((card.data.get('script') or {}).get('prompt') or '') if card is not None else ''
            if str((item.get('script') or {}).get('prompt') or '') != current:
                return True
        return False

    def reject_script_prompts(script, path):
        """script只接受单条prompt；多提示词走extra_prompts/new_prompts/add_prompt。"""
        if isinstance(script, dict) and 'prompts' in script:
            raise McpError('VALIDATION_FAILED', '多提示词不能放在 script.prompts', issues=[{
                'path': path + '.prompts', 'code': 'INVALID_FIELD', 'severity': 'error',
                'message': '新建策略用 cards[].extra_prompts；已有策略用 add_prompt 或 updates[].new_prompts'}])

    def prepare_save(db, batch_id, brief, data):
        """统一校验新增、修改、删除；dry_run 与正式写入使用同一判定。"""
        result = {'cards': [], 'updates': [], 'deletes': []}
        for item in data.get('deletes') or []:
            card = must(db, item.get('card_id'), 'planning_card')
            if card.parent != batch_id:
                raise McpError('SCOPE_MISMATCH', '删除目标不属于该批次')
            if card.version != item.get('version'):
                raise McpError('VERSION_CONFLICT', '策略版本已变化，请重新读取')
            result['deletes'].append({'card_id': card.id, 'version': item['version']})
        for index, item in enumerate(data.get('updates') or []):
            card = must(db, item.get('card_id'), 'planning_card')
            if card.parent != batch_id:
                raise McpError('SCOPE_MISMATCH', '修改目标不属于该批次')
            if card.version != item.get('version'):
                raise McpError('VERSION_CONFLICT', '策略版本已变化，请重新读取')
            reject_script_prompts(item.get('script'), f'updates[{index}].script')
            script = Script.model_validate(item.get('script') or {})
            check_mcp_seconds(script.target_seconds, '策略时长', f'updates[{index}].script.target_seconds')
            try:
                planning.validate_script(db, script, brief, card.data.get('import_group_id'))
            except ValueError as exc:
                raise McpError('VALIDATION_FAILED', str(exc), issues=[{
                    'path': f'updates[{index}].script', 'code': 'SCRIPT_INVALID',
                    'severity': 'error', 'message': str(exc)}])
            new_prompts = [str(x) for x in item.get('new_prompts') or []]
            prompt_updates = item.get('prompt_updates') or []
            if new_prompts or prompt_updates:
                if script.model_dump() != Script.model_validate(card.data['script']).model_dump():
                    raise McpError('VALIDATION_FAILED', '提示词操作时 script 必须与当前策略完全一致', issues=[{
                        'path': f'updates[{index}].script', 'code': 'SCRIPT_CHANGED', 'severity': 'error',
                        'message': '只改提示词时请保持 script 原样'}])
                known = {p['id'] for p in variants.ensure(planning, db, card)}
                for prompt in prompt_updates:
                    if prompt.get('id') not in known:
                        raise McpError('VALIDATION_FAILED', '提示词修改引用了不存在的提示词', issues=[{
                            'path': f'updates[{index}].prompt_updates', 'code': 'PROMPT_NOT_FOUND',
                            'severity': 'error', 'message': str(prompt.get('id'))}])
                for content in [*new_prompts, *(p['content'] for p in prompt_updates)]:
                    issues = h3_errors(content, script.target_seconds)
                    if issues:
                        raise McpError('VALIDATION_FAILED', '提示词校验失败', issues=[
                            {'path': f'updates[{index}].prompts', 'code': 'H3_INVALID',
                             'severity': 'error', 'message': msg} for msg in issues[:8]])
            result['updates'].append({'card_id': card.id, 'version': item['version'], 'script': script,
                                      'new_prompts': new_prompts, 'prompt_updates': prompt_updates})
        for index, item in enumerate(data.get('cards') or []):
            reject_script_prompts(item.get('script'), f'cards[{index}].script')
            script = Script.model_validate(item.get('script') or {})
            check_mcp_seconds(script.target_seconds, '策略时长', f'cards[{index}].script.target_seconds')
            try:
                planning.validate_script(db, script, brief)
            except ValueError as exc:
                raise McpError('VALIDATION_FAILED', str(exc), issues=[{
                    'path': f'cards[{index}].script', 'code': 'SCRIPT_INVALID',
                    'severity': 'error', 'message': str(exc)}])
            prompts = []
            if script.prompt.strip():
                issues = h3_errors(script.prompt, script.target_seconds)
                if issues:
                    raise McpError('VALIDATION_FAILED', '提示词校验失败', issues=[
                        {'path': f'cards[{index}].script.prompt', 'code': 'H3_INVALID',
                         'severity': 'error', 'message': msg} for msg in issues[:8]])
                prompts.append({'id': 'prompt-1', 'name': '提示词1', 'content': script.prompt,
                                'revision': 1, 'source_revisions': [1]})
            for content in item.get('extra_prompts') or []:
                issues = h3_errors(str(content), script.target_seconds)
                if issues:
                    raise McpError('VALIDATION_FAILED', '新增变体提示词校验失败', issues=[
                        {'path': f'cards[{index}].extra_prompts', 'code': 'H3_INVALID',
                         'severity': 'error', 'message': msg} for msg in issues[:8]])
                prompts.append({'id': uid(), 'name': f'提示词{len(prompts) + 1}', 'content': str(content),
                                'revision': 1, 'source_revisions': []})
            result['cards'].append({'script': script, 'prompts': prompts})
        return result


    def add_prompt(payload, dry):
        """向同一策划追加多条完整提示词，与页面多提示词结构一致。"""
        card_id = payload.get('card_id')
        version = payload.get('expected_version')
        if not card_id or version is None:
            raise McpError('INVALID_ARGUMENT', 'add_prompt 需要 card_id 和 expected_version')
        contents = [str(x) for x in payload.get('prompts') or []]
        if not contents:
            raise McpError('INVALID_ARGUMENT', 'add_prompt 需要 1～10 条完整提示词')
        if len(contents) > 10:
            raise McpError('VALIDATION_FAILED', '单次最多新增10条提示词')
        if sum(len(x) for x in contents) > MAX_PROMPT_TOTAL:
            raise McpError('PAYLOAD_TOO_LARGE',
                           f'单次提交的提示词合计不能超过{MAX_PROMPT_TOTAL}字，请拆分调用')
        with service.db.transaction() as db:
            card = must(db, card_id, 'planning_card')
            if card.version != version:
                raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
            batch = planning.batch(db, card.parent, True)
            same_scene(db, batch)
            if card.status == 'discarded':
                raise McpError('VALIDATION_FAILED', '已放弃的策略不能新增提示词')
            require_rules_token(db, payload.get('rules_token'))
            prompts = variants.ensure(planning, db, card)
            if len(prompts) + len(contents) > 100:
                raise McpError('VALIDATION_FAILED', '每份策划最多100条提示词')
            for index, content in enumerate(contents):
                issues = h3_errors(content, card.data['script'].get('target_seconds'))
                if issues:
                    raise McpError('VALIDATION_FAILED', '提示词校验失败', issues=[
                        {'path': f'prompts[{index}]', 'code': 'H3_INVALID', 'severity': 'error',
                         'message': msg} for msg in issues[:8]])
            from .comfy_queue import assert_card_editable
            assert_card_editable(db, card.id)
        if dry:
            return {'valid': True, 'issues': [], 'card_id': card_id, 'version': version,
                    'add_count': len(contents), 'prompt_count': len(prompts) + len(contents)}
        with service.lock, service.db.transaction() as db:
            card = must(db, card_id, 'planning_card')
            if card.version != version:
                raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
            same_scene(db, planning.batch(db, card.parent, True))
            from .comfy_queue import assert_card_editable
            assert_card_editable(db, card.id)
            service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
            planning.apply_prompt_updates(db, card, CardUpdate(
                card_id=card.id, version=version, script=Script.model_validate(card.data['script']),
                new_prompts=contents))
            added = card.data['prompts'][-len(contents):]
            return {'card_id': card.id, 'version': card.version,
                    'prompt_count': len(card.data['prompts']),
                    'prompts': [{'prompt_id': p['id'], 'name': p.get('name'),
                                 'revision': p.get('revision')} for p in added]}

    def delete_prompt(payload, dry):
        """删除提示词；仅允许删除没有关联视频且删除后仍有提示词的条目。"""
        card_id = payload.get('card_id')
        prompt_id = payload.get('prompt_id')
        version = payload.get('expected_version')
        if not card_id or not prompt_id or version is None:
            raise McpError('INVALID_ARGUMENT', 'delete_prompt 需要 card_id、prompt_id 和 expected_version')
        with service.db.transaction() as db:
            card = must(db, card_id, 'planning_card')
            if card.version != version:
                raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
            batch = planning.batch(db, card.parent, True)
            same_scene(db, batch)
            if card.status == 'discarded':
                raise McpError('VALIDATION_FAILED', '已放弃的策略不能删除提示词')
            require_rules_token(db, payload.get('rules_token'))
            prompts = variants.ensure(planning, db, card)
            prompt = next((p for p in prompts if p['id'] == prompt_id), None)
            if prompt is None:
                raise McpError('NOT_FOUND', '提示词不存在')
            if payload.get('expected_prompt_revision') is not None and \
                    prompt.get('revision') != payload.get('expected_prompt_revision'):
                raise McpError('VERSION_CONFLICT', '提示词修订已变化，请重新读取')
            if len(prompts) <= 1:
                raise McpError('VALIDATION_FAILED', '每份策划至少保留一条提示词；仅有一条时请直接编辑')
            videos = variants.linked_videos(planning, db, card, prompt_id)
            if videos:
                raise McpError('VALIDATION_FAILED', '该提示词仍有关联视频，不能删除；请先删除这些视频', issues=[{
                    'path': 'prompt_id', 'code': 'PROMPT_HAS_VIDEO', 'severity': 'error',
                    'message': f'关联视频 {videos} 个'}])
            from .comfy_queue import assert_card_editable
            assert_card_editable(db, card.id)
        if dry:
            return {'valid': True, 'issues': [], 'card_id': card_id, 'prompt_id': prompt_id,
                    'prompt_count': len(prompts) - 1, 'deleted': {
                        'prompt_id': prompt_id, 'name': prompt.get('name'),
                        'revision': prompt.get('revision')}}
        result = variants.remove(planning, card_id, version, prompt_id)
        return {'card_id': result['id'], 'version': result['version'],
                'deleted_prompt_id': prompt_id, 'prompt_count': len(result['prompts'])}

    def edit_prompt(payload, dry):
        card_id = payload.get('card_id')
        prompt_id = payload.get('prompt_id')
        version = payload.get('expected_version')
        if not card_id or version is None:
            raise McpError('INVALID_ARGUMENT', 'edit_prompt 需要 card_id 和 expected_version')
        content = build_prompt_content(payload)
        if len(content) > MAX_PROMPT_CHARS:
            raise McpError('PAYLOAD_TOO_LARGE', '提示词正文不能超过20000字')
        with service.db.transaction() as db:
            card = must(db, card_id, 'planning_card')
            if card.version != version:
                raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
            require_rules_token(db, payload.get('rules_token'))
            prompt = None
            if prompt_id:
                prompts = variants.ensure(planning, db, card)
                prompt = next((p for p in prompts if p['id'] == prompt_id), None)
                if prompt is None:
                    raise McpError('NOT_FOUND', '提示词不存在')
                if payload.get('expected_prompt_revision') is not None and \
                        prompt.get('revision') != payload.get('expected_prompt_revision'):
                    raise McpError('VERSION_CONFLICT', '提示词修订已变化，请重新读取')
            issues = h3_errors(content, card.data['script'].get('target_seconds'))
            if issues:
                raise McpError('VALIDATION_FAILED', '提示词校验失败', issues=[
                    {'path': 'content', 'code': 'H3_INVALID', 'severity': 'error', 'message': msg}
                    for msg in issues[:8]])
            changed = diff_lines(prompt.get('content', '') if prompt_id else '', content)
        if dry:
            return {'valid': True, 'issues': [], 'prompt_id': prompt_id,
                    'line_count': len(content.split('\n')), 'changed_line_numbers': changed}
        result = variants.edit(planning, card_id, PromptEdit(version=version, content=content),
                               prompt_id if prompt_id else None)
        target = next((p for p in result['prompts'] if p['id'] == (prompt_id or result['prompts'][-1]['id'])), None)
        return {'prompt_id': target['id'], 'revision': target['revision'],
                'line_count': len(content.split('\n')), 'changed_line_numbers': changed,
                'card_version': result['version']}

    def build_prompt_content(payload):
        operation = payload.get('operation')
        card_id = payload.get('card_id')
        if not operation and not payload.get('prompt_id'):
            content = str(payload.get('content') or '')
            if not content:
                raise McpError('INVALID_ARGUMENT', '新增提示词需要 content')
            return content
        if not payload.get('prompt_id'):
            raise McpError('INVALID_ARGUMENT', '编辑已有提示词需要 prompt_id')
        with service.db.transaction() as db:
            card = planning.entity(db, card_id, 'planning_card')
            prompts = variants.ensure(planning, db, card)
            prompt = next((p for p in prompts if p['id'] == payload.get('prompt_id')), None)
            if prompt is None:
                raise McpError('NOT_FOUND', '提示词不存在')
            lines = prompt.get('content', '').split('\n')
        if operation == 'replace_line':
            line_no = int(payload.get('line_no') or 0)
            expected = payload.get('expected_line')
            check_line(lines, line_no, expected)
            lines[line_no - 1] = str(payload.get('content') or '')
            return '\n'.join(lines)
        if operation == 'replace_text':
            line_no = int(payload.get('line_no') or 0)
            expected = payload.get('expected_line')
            check_line(lines, line_no, expected)
            old = payload.get('old_text')
            new = payload.get('new_text')
            if not old:
                raise McpError('INVALID_ARGUMENT', 'replace_text 需要 old_text')
            count = lines[line_no - 1].count(old)
            if count == 0:
                raise McpError('LINE_MISMATCH', '行内未找到待替换文字',
                               line_no=line_no, expected=old, actual=lines[line_no - 1])
            if count > 1 and not payload.get('occurrence'):
                raise McpError('AMBIGUOUS_MATCH', '行内文本匹配多处，请指定 occurrence', match_count=count)
            occurrence = int(payload.get('occurrence') or 1)
            index = -1
            for _ in range(occurrence):
                index = lines[line_no - 1].find(old, index + 1)
                if index < 0:
                    raise McpError('LINE_MISMATCH', 'occurrence 超出匹配数量',
                                   line_no=line_no, expected=old, actual=lines[line_no - 1])
            lines[line_no - 1] = lines[line_no - 1][:index] + str(new or '') + lines[line_no - 1][index + len(old):]
            return '\n'.join(lines)
        if operation == 'insert_lines':
            anchor = payload.get('anchor_line')
            values = [str(x) for x in payload.get('lines') or []]
            if not values or len(values) > 20:
                raise McpError('INVALID_ARGUMENT', 'insert_lines 需要 1～20 行')
            if anchor is None:
                return '\n'.join([*lines, *values])
            anchor = int(anchor)
            check_line(lines, anchor, payload.get('expected_anchor'))
            at = anchor if payload.get('position', 'after') == 'after' else anchor - 1
            return '\n'.join([*lines[:at], *values, *lines[at:]])
        if operation == 'delete_lines':
            line_no = int(payload.get('line_no') or 0)
            count = int(payload.get('line_count') or 1)
            expected = payload.get('expected_lines') or []
            if len(expected) != count:
                raise McpError('INVALID_ARGUMENT', 'expected_lines 数量必须等于 line_count')
            for offset, value in enumerate(expected):
                check_line(lines, line_no + offset, value)
            return '\n'.join([*lines[:line_no - 1], *lines[line_no - 1 + count:]])
        raise McpError('INVALID_ARGUMENT', '不支持的 operation')

    def check_line(lines, line_no, expected):
        if line_no < 1 or line_no > len(lines):
            raise McpError('LINE_MISMATCH', '行号超出范围', line_no=line_no,
                           expected=expected, actual=None)
        if expected is not None and lines[line_no - 1] != expected:
            raise McpError('LINE_MISMATCH', '期望行与当前文本不一致', line_no=line_no,
                           expected=expected, actual=lines[line_no - 1])

    def diff_lines(before, after):
        old = before.split('\n') if before else []
        new = after.split('\n')
        changed = []
        for index in range(max(len(old), len(new))):
            left = old[index] if index < len(old) else None
            right = new[index] if index < len(new) else None
            if left != right:
                changed.append(index + 1)
        return changed

    def set_state(payload, dry):
        card_id = payload.get('card_id')
        version = payload.get('expected_version')
        state = (payload.get('payload') or {}).get('state')
        if not card_id or version is None or not state:
            raise McpError('INVALID_ARGUMENT', 'set_state 需要 card_id、expected_version 和 state')
        if dry:
            with service.db.transaction() as db:
                card = planning.entity(db, card_id, 'planning_card')
                if card.version != version:
                    raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
            return {'valid': True, 'issues': []}
        result = planning.action(card_id, CardAction(version=version, action=state))
        return {'card': result}

    def check_prompt(payload, dry):
        card_id = payload.get('card_id')
        version = payload.get('expected_version')
        if not card_id or version is None:
            raise McpError('INVALID_ARGUMENT', 'check_prompt 需要 card_id 和 expected_version')
        repair = bool((payload.get('payload') or {}).get('repair'))
        if dry:
            with service.db.transaction() as db:
                card = planning.entity(db, card_id, 'planning_card')
                if card.version != version:
                    raise McpError('VERSION_CONFLICT', '策略已变化，请重新读取')
            return {'valid': True, 'issues': []}
        return variants.start_check(planning, card_id, PromptCheck(version=version, repair=repair))

    def check_prompts(payload, dry):
        batch_id = payload.get('batch_id')
        items = (payload.get('payload') or {}).get('items') or []
        if not batch_id or not items:
            raise McpError('INVALID_ARGUMENT', 'check_prompts 需要 batch_id 和 items')
        value = BulkCheck(items=[BulkItem(id=item['card_id'], version=item['version']) for item in items])
        if dry:
            with service.db.transaction() as db:
                for item in items:
                    card = planning.entity(db, item['card_id'], 'planning_card')
                    if card.parent != batch_id or card.version != item['version']:
                        raise McpError('VERSION_CONFLICT', '批量检查的选择范围已变化')
            return {'valid': True, 'issues': []}
        return {'job': variants.start_bulk(planning, batch_id, value)}

    def generate(payload, dry):
        card_id = payload.get('card_id')
        version = payload.get('expected_version')
        key = payload.get('idempotency_key')
        data = payload.get('payload') or {}
        if not card_id or version is None or not key:
            raise McpError('INVALID_ARGUMENT', 'generate 需要 card_id、expected_version 和 idempotency_key')
        with service.db.transaction() as db:
            card = planning.entity(db, card_id, 'planning_card')
            check_generate_seconds(card.data['script'].get('target_seconds'), 'script.target_seconds')
        if dry:
            return {'valid': True, 'issues': []}
        from .comfy_queue import Enqueue
        return queue.enqueue(card_id, Enqueue(version=version, batch_size=data.get('batch_size', 2),
                                              prompt_version_id=data.get('prompt_id'),
                                              target_count=data.get('target_count')), key)

    def error_response(exc: McpError):
        error = {'code': exc.code, 'message': exc.message, 'retryable': exc.retryable}
        if exc.issues:
            error['issues'] = exc.issues
        error.update({k: v for k, v in exc.extra.items() if k not in error})
        return {'isError': True, 'error': error}

    def guard(handler, payload):
        started = time.monotonic()
        try:
            result = handler(payload)
        except McpError as exc:
            audit(service, str(payload.get('action')), payload, {}, exc.code,
                  time.monotonic() - started)
            return error_response(exc)
        except ValidationError as exc:
            issues = [{'path': '.'.join(map(str, e['loc'])), 'code': 'INVALID_FIELD',
                       'severity': 'error', 'message': e['msg']}
                      for e in exc.errors(include_input=False, include_url=False)]
            error = McpError('VALIDATION_FAILED', '参数校验失败', issues=issues)
            audit(service, str(payload.get('action')), payload, {}, error.code,
                  time.monotonic() - started)
            return error_response(error)
        except ValueError as exc:
            error = McpError('VALIDATION_FAILED', str(exc))
            audit(service, str(payload.get('action')), payload, {}, error.code,
                  time.monotonic() - started)
            return error_response(error)
        except Exception:
            error = McpError('INTERNAL_ERROR', '内部错误，未返回堆栈或路径', retryable=True)
            audit(service, str(payload.get('action')), payload, {}, error.code,
                  time.monotonic() - started)
            return error_response(error)
        tool = {'skill': 'skill', 'query': 'query_materials', 'write': 'write_materials'}.get(payload.get('_tool'))
        envelope = {'tool': tool, 'action': payload.get('action'),
                    'resource': payload.get('resource'),
                    'generated_at': now_iso(), 'simulation': bool(getattr(service, 'simulation', False))}
        return {**envelope, **result}

    @api.post('/skill')
    def mcp_skill(values: dict):
        return guard(skill, {**values, 'action': 'skill', '_tool': 'skill'})

    @api.post('/query')
    def mcp_query(values: dict):
        return guard(query, {**values, '_tool': 'query'})

    @api.post('/write')
    def mcp_write(values: dict):
        return guard(write, {**values, '_tool': 'write'})

    return api
