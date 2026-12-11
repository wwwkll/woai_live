"""短剧 MCP 业务实现：skill、query_drama、write_drama 三个工具。

由 backend/drama/mcp_stdio.py 转发到 /api/drama-mcp，不监听端口。
查询和写入复用 DramaService；心声混响使用受管原声文件生成音轨。
"""
import codecs
import contextvars
import hashlib
import io
import json
import logging
import re
import secrets
import time
import traceback
from pathlib import Path

from fastapi import APIRouter, Request

from ..database import Database, Entity, dump
from .service import (ASSET_PROFILE_KIND, ASSET_UPLOAD_LIMIT, DOC_TYPE_ALIASES, DramaError, DramaService,
                      GEN_MODE_LABELS, GEN_MODES, PROJECT_FORMAT_RESOLUTIONS, alive, doc_enabled, doc_scope,
                      document_scope_view, enabled_view, normalize_tasks,
                      rule_enabled, skill_summary, validate_asset_profile, SEGMENT_MAX_SECONDS, WORK_STAGES)
from .review import prompt_review as review_info, review_summary
from .pipeline import load_pipeline
from .pipeline_camera import maintain_camera, maintain_camera_image
from .pipeline_runs import install_director_routes
from .pipeline_world import revision as document_adoption
from .source import SourceService
from .sound import SoundService, character_voice_tracks, render_character_reverb
from .sound_prompt import SoundPromptService
from . import rules as rule_scope

SKILL_MAIN = 'SKILL.md'
DELIVERY_WINDOW = 1800
DELIVERY_LIMIT = 3
MAX_UPLOAD_BYTES = 1024 * 1024
MAX_UPLOAD_CHARS = 200000
MAX_BATCH_DELETE = 100
# 阶段凭证：12 小时有效，落库后后台重启仍可用。
# purpose=edit 锁定一集一阶段；purpose=create 只锁项目与写剧本阶段，可覆盖尚未进入导演设计的集。
STAGE_CREDENTIAL_KIND = 'drama_stage_credential'
STAGE_CREDENTIAL_TTL = 12 * 3600
STAGE_CREDENTIAL_PREFIX = 'stagecred-'
STAGE_CREDENTIAL_ACTIONS = {'upload_document', 'submit_stage_review'}
STAGE_PURPOSES = {'edit': '修改', 'create': '新增'}
CREATE_PURPOSE_STAGE = '写剧本'
# 阶段硬规则：与工作流节点约束一致，写死后随开工下发，后续改为可配置。
SEGMENT_MIN_SECONDS = 1
STAGE_HARD_RULES = {
    '转分镜': ('分镜段时长', '分辨率'),
    '写提示词': ('分镜段时长', '分辨率'),
    '生图': ('分镜段时长', '分辨率'),
}
DEFAULT_ASPECT = {'横屏': '16:9', '竖屏': '9:16'}
ASPECT_PIXELS = {DEFAULT_ASPECT[key]: {'width': width, 'height': height}
                 for key, (width, height) in PROJECT_FORMAT_RESOLUTIONS.items()}
STAGE_DOCUMENT_TYPE = {'写剧本': 'script', '导演设计': 'director_design',
                       '转分镜': 'storyboard'}
STAGE_INPUT_DOCUMENT = {'物理世界整理': ('director_design', '导演设计稿'),
                        '生图': ('storyboard', '分镜稿')}

DOCUMENT_ACTIONS = {'edit_document', 'save_document', 'archive_document',
                    'restore_document_revision', 'sync_storyboard'}
SAVE_ACTIONS = {'create_document', 'save_document', 'upload_document'}
TASK_LABELS = {'script': '写剧本', 'storyboard': '转分镜', 'prompt': '写提示词'}
# 四阶段正文只允许通过整篇上传覆盖；这些动作在 MCP 停用。
STAGE_DOC_TYPES = {'script', 'director_design', 'storyboard'}
UPLOAD_ONLY_ACTIONS = {
    'edit_document': '文档正文局部编辑',
    'sync_storyboard': '分镜稿正文同步',
    'restore_document_revision': '文档正文历史回滚',
    'edit_prompt': '提示词正文编辑',
    'restore_prompt_revision': '提示词正文历史回滚',
}
UPLOAD_ONLY_HINT = ('四阶段正文只接受整篇上传覆盖：用 upload_document 指定 document_id 或 '
                    'prompt_id，file_path 指向 .md/.txt 全文；新建记录只登记空壳，不带正文。')
# 文档正文/属性编辑键：edit_document 只有这些键改动时仍受整篇上传限制；
# 仅带 enabled、version、revision 的启停用请求放行到服务层，给精确的拒绝提示。
CONTENT_EDIT_KEYS = ('title', 'content', 'draft', 'body', 'operation', 'scope',
                     'episode_id', 'required_reading', 'applies_to', 'episode_from',
                     'episode_to', 'used_documents', 'segment_snapshot', 'force', 'save')


def now():
    return time.time()


def error_response(code, message, retryable=False, details=None):
    error = {'code': code, 'message': message, 'retryable': retryable}
    if details is not None:
        error.update(details.details())
    return {'isError': True, 'error': error}


LOG = logging.getLogger('woai_live.drama_mcp')


def internal_error(scope, exc):
    """内部错误只在本地留完整堆栈，返回给调用方的仍是脱敏信息。"""
    LOG.error('短剧 MCP %s 内部错误：%r\n%s', scope, exc, traceback.format_exc())
    return error_response('INTERNAL_ERROR', '内部错误，未返回堆栈或路径', True)


class _CallTrace:
    """一次短剧 MCP 调用的关联信息，只保存可脱敏的计时与结果字段。"""

    def __init__(self, tool, action, params_hash='', queue_wait_ms=None, scope=None, stage=''):
        self.trace_id = 'mcp_' + secrets.token_hex(8)
        self.tool = tool
        self.action = action or ''
        self.params_hash = params_hash
        self.queue_wait_ms = queue_wait_ms
        self.scope = scope or {}
        self.stage = stage or ''
        self.started_at = now()
        self.started = time.monotonic()
        self.wait_ms = 0
        self.waited = False
        self.review_id = ''

    def wait(self, started, review_id=None):
        """实际进入审核等待后累计耗时；未等待的调用不写等待字段。"""
        self.waited = True
        self.wait_ms += max(0, int((time.monotonic() - started) * 1000))
        if review_id:
            self.review_id = str(review_id)


_CALL_TRACE = contextvars.ContextVar('drama_mcp_call_trace', default=None)


def note_review_wait(started, review_id=None):
    """把一次真实审核等待关联回当前请求。"""
    trace = _CALL_TRACE.get()
    if trace is not None:
        trace.wait(started, review_id)


def _diagnostics(source):
    if source is None:
        return None
    try:
        return source() if callable(source) else source
    except Exception:
        return None


def _emit(source, kind, **fields):
    """日志失败只提示本地日志异常，不改写业务成功或失败事实。"""
    target = _diagnostics(source)
    if target is None:
        return
    try:
        target.emit(kind, **fields)
    except Exception:
        LOG.warning('短剧 MCP 调用日志写入失败：%s', kind)


def _result_outcome(action, result):
    """从写入结果提取保存与审核两项独立结果，避免送审失败掩盖已保存。"""
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return None, None, None
    saved = 'ok' if (action in SAVE_ACTIONS and result.get('ok')) else None
    review = data.get('stage_review')
    if isinstance(review, dict):
        if review.get('error'):
            code = (review.get('error') or {}).get('code') or 'error'
            return saved, 'error:' + str(code), review.get('review_id')
        status = 'skipped' if review.get('skipped') else review.get('status')
        return saved, status, review.get('review_id')
    if data.get('review_id'):
        return saved, data.get('status') or 'reviewing', data.get('review_id')
    return saved, None, None


def _finish_call(source, trace, result, failure):
    fields = {'trace_id': trace.trace_id, 'tool': trace.tool, 'action': trace.action,
              'started_at': trace.started_at, 'finished_at': now(),
              'duration_ms': int((time.monotonic() - trace.started) * 1000)}
    fields.update(_trace_fields(trace))
    if trace.queue_wait_ms is not None:
        fields['queue_wait_ms'] = trace.queue_wait_ms
    if failure:
        fields.update(status='error', error_code=failure)
    else:
        error = result.get('error') if isinstance(result, dict) else None
        failed = isinstance(result, dict) and bool(result.get('isError'))
        fields['status'] = 'error' if failed else 'ok'
        if isinstance(error, dict) and error.get('code'):
            fields['error_code'] = str(error['code'])
        fields['response_bytes'] = (len(json.dumps(result, ensure_ascii=False).encode('utf-8'))
                                    if result is not None else 0)
        saved, review, review_id = _result_outcome(trace.action, result)
        if saved:
            fields['save_result'] = saved
        if review:
            fields['review_result'] = review
        if review_id:
            fields['review_id'] = str(review_id)
    if trace.waited:
        fields['wait_ms'] = trace.wait_ms
    if trace.review_id:
        fields['review_id'] = trace.review_id
    _emit(source, 'drama_mcp.call_finished', **fields)


def _call(source, tool, payload, handler, queue_wait_ms=None):
    """包装一个 MCP 工具调用，记录开始、完成、耗时、结果与真实审核等待。"""
    action = payload.get('action') if tool == 'write_drama' else (
        payload.get('resource') or payload.get('action') or '')
    if tool == 'skill':
        action = 'skill'
    trace = _CallTrace(tool, action, params_hash=_params_hash(payload),
                       queue_wait_ms=queue_wait_ms, scope=_scope_fields(payload),
                       stage=_stage_of(tool, action, payload))
    token = _CALL_TRACE.set(trace)
    _emit(source, 'drama_mcp.call_started', trace_id=trace.trace_id, tool=trace.tool,
          action=trace.action, started_at=trace.started_at, **_trace_fields(trace))
    result, failure = None, ''
    try:
        result = handler(payload)
        return result
    except BaseException as exc:
        failure = str(getattr(exc, 'code', '') or 'INTERNAL_ERROR')
        raise
    finally:
        _CALL_TRACE.reset(token)
        _finish_call(source, trace, result, failure)


# 指纹剔除凭证类键，使重试和重新读取技能不会伪装成不同操作。
_VOLATILE_PARAM_KEYS = {'rules_token', 'rule_tokens', 'token', 'idempotency_key'}
SCOPE_FIELDS = ('project_id', 'episode_id', 'segment_id', 'prompt_id',
                'document_id', 'knowledge_id')
DOCUMENT_STAGE_ACTIONS = {'create_document', 'edit_document', 'save_document', 'upload_document'}
STAGE_BY_ACTION = {
    'create_segment': '转分镜', 'create_segments': '转分镜', 'update_segment': '转分镜',
    'delete_segment': '转分镜', 'delete_segments': '转分镜', 'reorder_segments': '转分镜',
    'move_segment': '转分镜', 'sync_storyboard': '转分镜',
    'create_prompt': '写提示词', 'create_prompts': '写提示词', 'edit_prompt': '写提示词',
    'add_prompt': '写提示词', 'delete_prompt': '写提示词', 'delete_prompts': '写提示词',
    'delete_prompt_videos': '写提示词', 'set_prompt_slots': '写提示词',
    'save_prompt_version': '写提示词', 'restore_prompt_revision': '写提示词',
    'select_prompt': '写提示词', 'submit_generation': '写提示词', 'generate_prompt': '写提示词',
    'submit_generations': '写提示词', 'submit_prompt_review': '写提示词',
    'submit_prompt_reviews': '写提示词', 'submit_image_generations': '写提示词',
    'regenerate_image': '写提示词',
    'generate_sound_prompt': '声音设计', 'submit_sound_generation': '声音设计',
    'submit_sound_generations': '声音设计', 'cancel_sound_generation': '声音设计',
}


def _volatile_strip(value):
    if isinstance(value, dict):
        return {key: _volatile_strip(item) for key, item in sorted(value.items())
                if key not in _VOLATILE_PARAM_KEYS and not str(key).endswith('_token')}
    if isinstance(value, list):
        return [_volatile_strip(item) for item in value]
    return value


def _params_hash(payload):
    """参数脱敏指纹：同参数同指纹，凭证与幂等键不参与。"""
    try:
        raw = json.dumps(_volatile_strip(payload), ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return ''
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _scope_fields(payload):
    value = payload.get('payload') if isinstance(payload.get('payload'), dict) else {}
    return {key: str(item) for key in SCOPE_FIELDS
            for item in (payload.get(key) or value.get(key),) if item}


def _stage_of(tool, action, payload):
    """阶段归属只取可确定项：写动作按映射表，文档动作按类型，技能/建议用参数里的 stage。"""
    if tool == 'write_drama':
        if action in DOCUMENT_STAGE_ACTIONS:
            doc_type = DOC_TYPE_ALIASES.get(payload.get('type'), payload.get('type'))
            return STAGE_BY_DOCUMENT.get(doc_type or '', '')
        return STAGE_BY_ACTION.get(action, '')
    if payload.get('stage'):
        return str(payload['stage'])
    return ''


def _trace_fields(trace):
    fields = dict(trace.scope)
    if trace.params_hash:
        fields['params_hash'] = trace.params_hash
    if trace.stage:
        fields['stage'] = trace.stage
    return fields


def _queue_wait_from(request):
    """桥内排队时间随内部请求头传递；头缺失或非法时留空。"""
    try:
        return max(0, int(request.headers.get('x-mcp-queue-wait-ms')))
    except (TypeError, ValueError):
        return None



def _decode_text(raw):
    """按 BOM、UTF-8、GB18030 顺序解码；都失败时要求调用方先转码。"""
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode('utf-8-sig'), 'utf-8-sig'
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        return raw.decode('utf-16'), 'utf-16'
    for encoding in ('utf-8', 'gb18030'):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise DramaError('INVALID_ARGUMENT', '文件不是 UTF-8 或 GB18030 文本，请先转成 UTF-8')


def read_text_file(file_path):
    """读取本机 .md 或 .txt 文件：限制大小、统一换行、拒绝二进制和空内容。"""
    value = str(file_path or '').strip()
    if not value:
        raise DramaError('INVALID_ARGUMENT', 'file_path 不能为空')
    if '\x00' in value:
        raise DramaError('INVALID_ARGUMENT', 'file_path 不合法')
    path = Path(value).expanduser()
    if path.suffix.lower() not in ('.md', '.txt'):
        raise DramaError('INVALID_ARGUMENT', '只支持 .md 或 .txt 文件')
    try:
        if not path.is_file():
            raise DramaError('INVALID_ARGUMENT', '文件不存在或不是普通文件')
        size = path.stat().st_size
    except OSError:
        raise DramaError('INVALID_ARGUMENT', '文件不存在或无法读取')
    if size > MAX_UPLOAD_BYTES:
        raise DramaError('PAYLOAD_TOO_LARGE', '文件不能超过 1MB，请拆分或精简后重试')
    try:
        raw = path.read_bytes()
    except OSError:
        raise DramaError('INVALID_ARGUMENT', '文件无法读取')
    if len(raw) > MAX_UPLOAD_BYTES:
        raise DramaError('PAYLOAD_TOO_LARGE', '文件不能超过 1MB，请拆分或精简后重试')
    text, encoding = _decode_text(raw)
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if '\x7f' in text or any(ord(char) < 32 and char not in '\n\t' for char in text):
        raise DramaError('INVALID_ARGUMENT', '文件包含二进制控制字符，不是纯文本')
    if not text.strip():
        raise DramaError('INVALID_ARGUMENT', '文件内容为空')
    if len(text) > MAX_UPLOAD_CHARS:
        raise DramaError('PAYLOAD_TOO_LARGE', '正文不能超过 200000 字，请拆分后重试')
    return {'text': text, 'encoding': encoding, 'bytes': len(raw), 'name': path.name}


UPLOAD_TARGETS = ('document_id', 'prompt_id', 'knowledge_id')


def upload_argument_issues(value):
    """上传前只做无副作用的参数检查，一次返回本次可独立确定的问题。

    依赖有效目标、文件内容或数据库现状的校验（版本冲突、分镜稿一致性等）
    留在后续步骤，不在这里给出结论。
    """
    issues = []

    def add(field, reason, allowed=None):
        issues.append({'code': 'INVALID_ARGUMENT', 'field': field, 'reason': reason,
                       'allowed_values': list(allowed or [])})

    targets = [key for key in UPLOAD_TARGETS if value.get(key)]
    if len(targets) != 1:
        add('document_id', 'upload_document 需要且只能指定 document_id、prompt_id 或 knowledge_id 之一',
            UPLOAD_TARGETS)
    path_text = str(value.get('file_path') or '').strip()
    if not path_text:
        add('file_path', 'file_path 不能为空')
    elif '\x00' in path_text:
        add('file_path', 'file_path 不合法')
    else:
        path = Path(path_text).expanduser()
        if path.suffix.lower() not in ('.md', '.txt'):
            add('file_path', '只支持 .md 或 .txt 文件')
        else:
            try:
                exists = path.is_file()
            except OSError:
                exists = False
            if not exists:
                add('file_path', '文件不存在或不是普通文件')
    version = value.get('version')
    if version is None:
        version = value.get('expected_version')
    if version is None:
        add('expected_version', 'upload_document 需要 expected_version，避免覆盖他人修改')
    revision = value.get('revision')
    if revision is None:
        revision = value.get('expected_revision')
    if revision is None:
        add('expected_revision', 'upload_document 需要 expected_revision，避免覆盖他人修改')
    return issues


MEDIA_SUFFIXES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                  '.wav': 'audio/wav', '.mp3': 'audio/mpeg'}


def read_asset_media(file_path):
    """只读本机图片或音频文件，校验扩展名、大小和文件头。"""
    value = str(file_path or '').strip()
    if not value:
        raise DramaError('INVALID_ARGUMENT', 'file_path 不能为空')
    path = Path(value).expanduser()
    mime = MEDIA_SUFFIXES.get(path.suffix.lower())
    if mime is None:
        raise DramaError('INVALID_ARGUMENT', '只支持 png、jpg、wav、mp3 文件')
    try:
        if not path.is_file():
            raise DramaError('INVALID_ARGUMENT', '文件不存在或不是普通文件')
        if path.stat().st_size > ASSET_UPLOAD_LIMIT:
            raise DramaError('PAYLOAD_TOO_LARGE', '文件不能超过 50MB')
        raw = path.read_bytes()
    except OSError:
        raise DramaError('INVALID_ARGUMENT', '文件无法读取')
    if not 0 < len(raw) <= ASSET_UPLOAD_LIMIT:
        raise DramaError('INVALID_ARGUMENT', '文件不能为空且不能超过 50MB')
    head = raw[:16]
    if mime == 'image/png' and not head.startswith(b'\x89PNG\r\n\x1a\n'):
        raise DramaError('INVALID_ARGUMENT', 'PNG 文件无法识别')
    if mime == 'image/jpeg' and not head.startswith(b'\xff\xd8\xff'):
        raise DramaError('INVALID_ARGUMENT', 'JPEG 文件无法识别')
    if mime == 'audio/wav' and not (head[:4] == b'RIFF' and head[8:12] == b'WAVE'):
        raise DramaError('INVALID_ARGUMENT', 'WAV 文件无法识别')
    if mime == 'audio/mpeg' and not (head.startswith(b'ID3')
                                     or (head[:1] == b'\xff' and (head[1] & 0xE0) == 0xE0)):
        raise DramaError('INVALID_ARGUMENT', 'MP3 文件无法识别')
    return raw, mime, path.name


def _skill_entries(row):
    body = row.data.get('body') or ''
    entries = [{'name': SKILL_MAIN, 'bytes': len(body.encode('utf-8')),
                'content': body, 'main': True}]
    for item in row.data.get('files') or []:
        name = str(item.get('name') or '').strip()
        if not name or name == SKILL_MAIN:
            continue
        content = str(item.get('content') or '')
        entries.append({'name': name, 'bytes': len(content.encode('utf-8')),
                        'content': content, 'main': False})
    return entries


def skill_catalog(database, db, project=None, stage=None, keywords=None, status='enabled',
                  category=None):
    statuses = [status] if isinstance(status, str) else list(status or [])
    statuses = [item for item in statuses if item] or ['enabled']
    wanted = [str(item or '').strip() for item in (keywords or [])
              if str(item or '').strip()] if isinstance(keywords, list) else [
                  str(keywords or '').strip()] if keywords else []
    skills = []
    for row in rule_scope.visible_skill_rows(database, db, project=project, stage=stage,
                                           category=category, statuses=statuses):
        terms = [str(row.data.get('title') or '')] + list(row.data.get('keywords') or [])
        text = '\n'.join(terms + [str(row.data.get('body') or '')])
        if wanted and not all(term.lower() in text.lower() for term in wanted):
            continue
        entries = _skill_entries(row)
        skills.append({**skill_summary(row),
                       'parent_skill_id': row.data.get('parent_skill_id') or '',
                       'group_iteration': row.data.get('group_iteration') or 1,
                       'keywords': list(row.data.get('keywords') or []),
                       'line': row.data.get('line') or 'both',
                       'status': rule_scope.skill_status(row),
                       'main_file': SKILL_MAIN,
                       'files': [item['name'] for item in entries]})
    roots = {item['skill_id']: item for item in skills
             if not item.get('parent_skill_id')}
    for item in skills:
        parent = roots.get(item.get('parent_skill_id'))
        if parent is not None:
            parent.setdefault('children', []).append(item)
    content = '# 短剧技能库\n\n按任务读取对应技能；开工时已给出技能清单，按需读取正文。'
    digest = hashlib.sha256(
        (content + json.dumps(skills, ensure_ascii=False, sort_keys=True)).encode('utf-8')
    ).hexdigest()
    return {'content': content, 'skills': skills,
            'roots': [item for item in skills if not item.get('parent_skill_id')],
            'digest': digest}


def skill_detail(database, db, skill_id, project=None, *, stage=None):
    name = str(skill_id or '').strip()
    by_id, by_name = rule_scope.project_maps(database, db)
    rows = rule_scope.skill_rows(database, db)
    row = next((item for item in rows
                if (item.data.get('skill_id') or item.id) == name), None)
    if row is None:
        raise DramaError('NOT_FOUND', '技能不存在', 404)
    if stage and (rule_scope.skill_status(row) != 'enabled' or not rule_scope.skill_stage_matches(row, stage)):
        raise DramaError('RULE_NOT_APPLICABLE', '该技能未启用或不适用于当前阶段', 403)
    scope = rule_scope.resolve_scope(row, by_id, by_name)
    if scope['mode'] != rule_scope.MODE_GENERAL:
        if project is None:
            raise DramaError('PROJECT_REQUIRED',
                             '该技能按题材分类适用，读取详情需要 project_id', 403)
        if not rule_scope.applies(row, project, by_id, by_name):
            raise DramaError('RULE_NOT_APPLICABLE',
                             '该技能不适用于当前项目的题材分类', 403)
    entries = _skill_entries(row)
    content = '\n\n'.join('<!-- file: %s -->\n%s' % (item['name'], item['content'])
                          for item in entries)
    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
    children = []
    for item in rows:
        if (item.data.get('parent_skill_id') or '') != name:
            continue
        children.append({'skill_id': item.data.get('skill_id') or item.id,
                         'name': item.data.get('title') or item.id,
                         'revision': item.data.get('revision') or 1,
                         'status': rule_scope.skill_status(item)})
    versions = [{'v': item.get('v'), 'time': item.get('time'),
                 'revision': item.get('revision'), 'title': item.get('title'),
                 'reason': item.get('reason')}
                for item in row.data.get('versions') or []]
    group_id = row.data.get('skill_group_id') or name
    snapshots = []
    from .service import SKILL_SNAPSHOT_KIND
    for item in database.list(db, SKILL_SNAPSHOT_KIND):
        if item.status == 'deleted' or item.data.get('group_id') != group_id:
            continue
        snapshots.append({'group_iteration': item.data.get('group_iteration'),
                          'items': item.data.get('items') or [],
                          'created_at': item.data.get('created_at')})
    snapshots.sort(key=lambda item: int(item.get('group_iteration') or 0))
    return {**skill_summary(row),
            'parent_skill_id': row.data.get('parent_skill_id') or '',
            'children': children,
            'group_id': group_id,
            'group_iteration': row.data.get('group_iteration') or 1,
            'keywords': list(row.data.get('keywords') or []),
            'line': row.data.get('line') or 'both',
            'status': rule_scope.skill_status(row),
            'revision': row.data.get('revision') or 1,
            'versions': versions, 'snapshots': snapshots,
            'main_file': SKILL_MAIN, 'content': content, 'files': entries,
            'digest': digest}


CHAPTER_PATTERN = re.compile(r'^(#{1,6})\s+(.+?)\s*$')


def split_chapters(body):
    """按 Markdown 标题切分章节；没有标题时返回空列表。"""
    lines = (body or '').split('\n')
    heads = []
    for index, line in enumerate(lines):
        match = CHAPTER_PATTERN.match(line)
        if match:
            heads.append({'index': len(heads) + 1, 'title': match.group(2),
                          'level': len(match.group(1)), 'line': index})
    if not heads:
        return []
    for position, head in enumerate(heads):
        end = heads[position + 1]['line'] if position + 1 < len(heads) else len(lines)
        text = '\n'.join(lines[head['line']:end]).strip()
        head['text'] = text
        head['chars'] = len(text)
    return heads


def read_knowledge(row, payload):
    """按条目的读取方式返回正文，避免模型默认拿到整篇长文。"""
    data = dump(row)
    if data.get('kind') == 'rule' and data.get('type') != 'skill':
        data.update(rule_scope.segment_public(data.get('body')))
    # 历史版本正文不随普通详情返回，避免一条长规则把上下文撑爆；
    # 历史版本走 knowledge_revision 资源单独读取。
    versions = data.pop('versions', []) or []
    data['version_count'] = len(versions)
    data['latest_version'] = max((item.get('v', 0) for item in versions), default=0)
    mode = data.get('read') or 'full'
    body = data.get('body') or ''
    if mode == 'summary':
        limit = 300
        data['body'] = body[:limit] + ('…' if len(body) > limit else '')
        data['body_truncated'] = len(body) > limit
        data['body_length'] = len(body)
        return data
    if mode == 'chapters':
        chapters = split_chapters(body)
        if not chapters:
            data['chapters'] = []
            data['body_truncated'] = len(body) > 300
            data['body'] = body[:300] + ('…' if len(body) > 300 else '')
            return data
        wanted = payload.get('chapter')
        if wanted is None:
            data['chapters'] = [{key: item[key] for key in ('index', 'title', 'level', 'chars')}
                                for item in chapters]
            data['body'] = ''
            data['body_truncated'] = True
            return data
        target = next((item for item in chapters if item['index'] == wanted), None)
        if target is None:
            raise DramaError('NOT_FOUND', '章节不存在，请先读取章节目录', 404)
        data['chapter'] = {'index': target['index'], 'title': target['title'],
                           'chars': target['chars']}
        data['body'] = target['text']
        data['chapters'] = [{key: item[key] for key in ('index', 'title', 'level', 'chars')}
                            for item in chapters]
        return data
    return data


def issue_stage_credential(database, db, project_id, episode_id, stage, document_ids,
                           purpose='edit'):
    """签发阶段凭证：修改按项目+集+阶段，新增按项目+写剧本；落库后后台重启仍有效。"""
    token = 'sc_' + secrets.token_urlsafe(24)
    expires = now() + STAGE_CREDENTIAL_TTL
    purpose = purpose if purpose in STAGE_PURPOSES else 'edit'
    database.add(db, STAGE_CREDENTIAL_KIND, {
        'token': token,
        'purpose': purpose,
        'project_id': project_id,
        'episode_id': (episode_id or '') if purpose == 'edit' else '',
        'stage': stage,
        'document_ids': list(document_ids or []),
        'created_at': now(),
        'expires_at': expires,
    }, 'active', id=STAGE_CREDENTIAL_PREFIX + token)
    return token, expires


def load_stage_credential(database, db, token):
    """按凭证串取回阶段凭证记录；不存在或类型不符时返回 None。"""
    name = str(token or '').strip()
    if not name:
        return None
    row = db.get(Entity, STAGE_CREDENTIAL_PREFIX + name)
    if row is None or row.kind != STAGE_CREDENTIAL_KIND:
        return None
    return row


def _merged(payload):
    value = {key: item for key, item in payload.items()
             if key not in ('action', 'rules_token', 'idempotency_key', 'dry_run', 'payload')}
    if isinstance(payload.get('clip'), dict):
        # 声音片段允许把 start_ms/end_ms/anchor 等放在 clip 对象里。
        value.update(payload['clip'])
    value.update(payload.get('payload') or {})
    return value


class DramaMcp:
    def __init__(self, service, queue=None, reference=None, reviews=None,
                 stage_reviews=None, issues=None, suggestions=None, feedback=None):
        self.service = service
        self.db = service.db
        self.drama = DramaService(service)
        self.queue = queue
        self.reference = reference
        self.reviews = reviews
        self.stage_reviews = stage_reviews
        self.issues = issues
        self.suggestions = suggestions
        self.feedback = feedback
        self.open_states = {'open', 'submitted', 'reopened', 'uncertain'}
        self.sources = SourceService(service)
        self.sound = SoundService(service)

    def _record_read(self, db, payload, resource_type, resource_id, revision, ranges,
                     title, text, purpose='read'):
        """记录平台实际返回的资料：带创作任务时按任务记账，否则按项目记账。"""
        task_id = payload.get('creation_task_id')
        if task_id:
            self.sources.record_read(db, task_id, resource_type, resource_id, revision,
                                     ranges, purpose, text, title)
            return
        project_id = payload.get('project_id')
        if not project_id:
            return
        self.sources.record_project_read(db, project_id, resource_type, resource_id, revision,
                                         ranges, purpose, text, title)

    @staticmethod
    def _read_ranges(row, payload, body):
        """按本次实际返回的正文计算读过哪些行：摘要只算摘要，按章节只算本章。"""
        lines = len(body.split('\n')) if body else 0
        read_mode = row.data.get('read') or 'full'
        if read_mode == 'summary':
            return [{'start': 1, 'end': min(300, max(1, lines))}]
        if read_mode == 'chapters' and payload.get('chapter') is not None:
            chapters = split_chapters(body)
            target = next((item for item in chapters
                           if item['index'] == payload.get('chapter')), None)
            if target is not None:
                start = target['line'] + 1
                return [{'start': start, 'end': start + len(target['text'].split('\n')) - 1}]
        return [{'start': 1, 'end': max(1, lines)}]

    # ---------------------------------------------------------------- query
    def _project(self, db, project_id):
        return self.drama._row(db, project_id, 'drama_project')

    def _episode(self, db, episode_id):
        return self.drama._row(db, episode_id, 'drama_episode')

    def _segment(self, db, segment_id):
        return self.drama._row(db, segment_id, 'drama_segment')

    def _document(self, db, document_id):
        return self.drama._row(db, document_id, 'drama_document')

    def project_summary(self, db, row):
        episodes = self.db.list(db, 'drama_episode', row.id)
        segments = sum(len(alive(self.db.list(db, 'drama_segment', e.id))) for e in episodes)
        fmt = row.data.get('format') or '横屏'
        return {'id': row.id, 'name': row.data.get('name'), 'format': fmt,
                'aspect': DEFAULT_ASPECT.get(fmt, '16:9'),
                'resolution': ASPECT_PIXELS.get(DEFAULT_ASPECT.get(fmt, '16:9'), {}).copy(),
                'image_style': row.data.get('image_style') or 'realistic',
                'status': row.status, 'episodes': len(episodes), 'segments': segments,
                'version': row.version, 'updated': row.updated}

    def episode_summary(self, db, row):
        segments = alive(self.db.list(db, 'drama_segment', row.id))
        return {'id': row.id, 'no': row.data.get('no'), 'title': row.data.get('title'),
                'status': row.status, 'segments': len(segments),
                'duration': row.data.get('duration'), 'version': row.version}

    def document_summary(self, row):
        return {'id': row.id, 'type': row.data.get('type'), 'title': row.data.get('title'),
                'episode_id': row.data.get('episode_id'), 'revision': row.data.get('revision', 0),
                **document_scope_view(row.data), **enabled_view(row.data),
                'saved_versions': len(row.data.get('versions') or []),
                'preview': (row.data.get('draft') or '')[:200],
                'archived': bool(row.data.get('archived')), 'status': row.status,
                'version': row.version}

    def segment_summary(self, db, row):
        prompts = alive(self.db.list(db, 'drama_prompt', row.id))
        episode = db.get(Entity, row.parent) if row.parent else None
        return {'id': row.id, 'order': row.data.get('order'), 'no': row.data.get('no'),
                'episode_id': row.parent, 'scene_id': row.data.get('scene_id'),
                'episode_no': episode.data.get('no') if episode is not None else None,
                'project_id': episode.parent if episode is not None else None,
                'duration': row.data.get('duration'),
                'max_seconds': self.drama.segment_max_seconds(db, row.data.get('workflow_profile_id')),
                'min_seconds': SEGMENT_MIN_SECONDS,
                'shot_coverage': row.data.get('shot_coverage') or [],
                'shot_routes': row.data.get('shot_routes') or [],
                'continuity': row.data.get('continuity') or '',
                'intro': row.data.get('intro'), 'status': row.status,
                'prompts': len(prompts), 'selected_prompt_id': row.data.get('selected_prompt_id'),
                'version': row.version}

    def prompt_summary(self, db, row):
        segment = db.get(Entity, row.parent) if row.parent else None
        episode = db.get(Entity, segment.parent) if segment is not None else None
        return {'id': row.id, 'pid': row.data.get('pid'), 'intro': row.data.get('intro'),
                'status': row.status, 'selected': bool(row.data.get('selected')),
                'segment_id': row.parent,
                'segment_order': segment.data.get('order') if segment is not None else None,
                'segment_no': segment.data.get('no') if segment is not None else None,
                'episode_id': episode.id if episode is not None else None,
                'project_id': episode.parent if episode is not None else None,
                'review': review_info(row.data),
                'refs': row.data.get('refs') or [], 'revision': row.data.get('revision', 0),
                'version': row.version}

    def _episode_rows(self, db, project_id):
        project = self._project(db, project_id)
        rows = self.db.list(db, 'drama_episode', project.id)
        return sorted(rows, key=lambda row: (
            row.data.get('no') if isinstance(row.data.get('no'), int)
            and not isinstance(row.data.get('no'), bool) else 10**9,
            row.created, row.id))

    def _segment_scope_rows(self, db, payload, project_id, sort='order'):
        """分镜列表可按集读取，也可按项目跨集合读取。"""
        episode_id = payload.get('episode_id')
        if episode_id:
            return self.drama.segment_rows(db, episode_id, sort)
        if not project_id:
            raise DramaError('INVALID_ARGUMENT',
                             '查询分镜列表需要 episode_id 或 project_id',
                             field='episode_id', reason='缺少分镜段范围',
                             allowed_values=['episode_id', 'project_id'])
        rows = []
        episode_numbers = {}
        for episode in self._episode_rows(db, project_id):
            episode_numbers[episode.id] = episode.data.get('no')
            rows.extend(self.drama.segment_rows(db, episode.id, sort))
        key = 'no' if sort == 'no' else 'order'
        rows.sort(key=lambda row: (
            episode_numbers.get(row.parent) if isinstance(episode_numbers.get(row.parent), int)
            and not isinstance(episode_numbers.get(row.parent), bool) else 10**9,
            row.data.get(key) if isinstance(row.data.get(key), int)
            and not isinstance(row.data.get(key), bool) else 10**9, row.id))
        return rows

    def _prompt_scope_rows(self, db, payload, project_id):
        """提示词列表按分镜段、集或项目过滤；不传范围时保持全局列表。"""
        segment_id = payload.get('segment_id')
        if segment_id:
            return alive(self.db.list(db, 'drama_prompt', segment_id))
        episode_id = payload.get('episode_id')
        if episode_id:
            segments = self.drama.segment_rows(db, episode_id)
        elif project_id:
            segments = self._segment_scope_rows(db, {}, project_id)
        else:
            return alive(self.db.list(db, 'drama_prompt'))
        rows = []
        for segment in segments:
            rows.extend(alive(self.db.list(db, 'drama_prompt', segment.id)))
        return rows

    def request_summary(self, row):
        return {'id': row.id, 'slot': row.data.get('slot'), 'type': row.data.get('type'),
                'need': row.data.get('need'), 'desc': row.data.get('desc'),
                'segment_ids': row.data.get('segment_ids') or [],
                'prompt_ids': row.data.get('prompt_ids') or [],
                'priority': row.data.get('priority'), 'status': row.status,
                'asset_id': row.data.get('asset_id'), 'version': row.version}

    def query(self, db, payload):
        action = payload.get('action')
        resource = payload.get('resource')
        project_id = payload.get('project_id')
        if not project_id and payload.get('credential'):
            # 带开工凭证读取时不必重复传项目：按凭证所属项目记录读过什么。
            credential = load_stage_credential(self.service.db, db, payload.get('credential'))
            if credential is not None:
                payload = {**payload, 'project_id': credential.data.get('project_id') or ''}
                project_id = payload['project_id']
        if resource == 'white_model':
            return self.drama.white_model_library(db, payload.get('scene_id'), project_id)
        if resource == 'voice_audio':
            tracks = character_voice_tracks(self.drama, db, self._project(db, project_id).id, payload.get('profile_id'))
            selected = payload.get('asset_id')
            if selected:
                result = next((track for track in tracks if track['asset_id'] == selected), None)
                if result is None:
                    raise DramaError('NOT_FOUND', '该人物档案没有对应音轨', 404)
                return result
            return {'originals': [track for track in tracks if not track['source']],
                    'reverb_tracks': [track for track in tracks if track['source']]}
        if resource == 'asset_profile':
            project = self._project(db, project_id)
            episode = self._episode(db, payload['episode_id']) if payload.get('episode_id') else None
            if episode and (episode.parent != project.id or episode.status == 'deleted'):
                raise DramaError('SCOPE_MISMATCH', '集不属于当前项目或已删除')
            if action == 'detail':
                profile_id = payload.get('profile_id') or payload.get('id')
                row = validate_asset_profile(db.get(Entity, profile_id) if profile_id else None, project.id)
                detail = self.drama.asset_profile_detail(db, row, episode)
                text = detail['description']
                self.sources.record_project_read(
                    db, project.id, 'asset_profile', row.id, row.version,
                    [{'start': 1, 'end': len(text.split('\n'))}], text=text, title=detail['name'],
                    asset_read={'episode_id': episode.id if episode else '',
                                'state_ids': [item['id'] for item in detail['states']]})
                return detail
            scene_id = payload.get('scene_id')
            return [{'id': row.id, 'name': row.data['name'], 'type': row.data['type'],
                     'abstract': row.data['abstract'], 'version': row.version}
                    for row in self.db.list(db, ASSET_PROFILE_KIND, project.id)
                    if row.status == 'active' and (not scene_id or scene_id in (row.data.get('scene_ids') or []))
                    and (not episode or not row.data.get('scene_ids')
                         or any(scene.parent == episode.id for sid in row.data['scene_ids']
                                if (scene := db.get(Entity, sid)) and scene.status != 'deleted'))]
        if resource == 'keyframe':
            return {'items': self.drama.list_keyframes(
                db, payload.get('episode_id'), project_id, bool(payload.get('pending_only')))}
        if action == 'scopes':
            rows = self.db.list(db, 'drama_project')
            return {'projects': [self.project_summary(db, row) for row in rows]}
        if action == 'context':
            if not project_id:
                raise DramaError('INVALID_ARGUMENT', 'context 需要 project_id',
                                 field='project_id', reason='缺少项目编号',
                                 allowed_values=[])
            project = self._project(db, project_id)
            episodes = [self.episode_summary(db, x) for x in self.db.list(db, 'drama_episode', project.id)]
            documents = [self.document_summary(x) for x in self.db.list(db, 'drama_document')
                         if x.data.get('project_id') == project.id]
            roles = [{'id': x.id, 'name': x.data.get('name'), 'kind': x.data.get('kind')}
                     for x in self.db.list(db, 'drama_role', project.id)]
            bindings = [x.data.get('knowledge_id') for x in self.db.list(db, 'drama_binding', project.id)]
            return {'project': self.project_summary(db, project), 'episodes': episodes,
                    'documents': documents, 'roles': roles, 'knowledge_ids': bindings}
        if action == 'prepare':
            return self.prepare_stage(db, payload)
        if action == 'tree':
            if not project_id:
                raise DramaError('INVALID_ARGUMENT', 'tree 需要 project_id',
                                 field='project_id', reason='缺少项目编号',
                                 allowed_values=[])
            project = self._project(db, project_id)
            episodes = []
            for episode in self.db.list(db, 'drama_episode', project.id):
                segments = [{'id': x.id, 'order': x.data.get('order'), 'no': x.data.get('no'),
                             'intro': x.data.get('intro')}
                            for x in self.drama.segment_rows(db, episode.id)]
                episodes.append({'id': episode.id, 'no': episode.data.get('no'),
                                 'title': episode.data.get('title'), 'segments': segments})
            return {'project': {'id': project.id, 'name': project.data.get('name')},
                    'episodes': episodes}
        if action == 'search':
            return self.search(db, payload)
        if action == 'grep':
            return self.grep(db, payload)
        if resource == 'image_workflow':
            if action == 'detail':
                workflow_id = payload.get('id') or payload.get('workflow_id')
                if not workflow_id:
                    raise DramaError('INVALID_ARGUMENT',
                                     '生图工作流详情需要 id 或 workflow_id', field='id')
                row = self.drama._image_workflow(db, workflow_id)
                return dump(row)
            return self.drama.list_image_workflows(db)
        if resource == 'audio_workflow':
            from .audio_workflow import extract_system_prompt, load_audio_workflow

            def audio_prompt(item):
                try:
                    workflow, _ = load_audio_workflow(item.get('workflow') or {},
                                                      self.service.store)
                    return extract_system_prompt(workflow)
                except Exception:
                    return ''

            if action == 'detail':
                workflow_id = payload.get('id') or payload.get('audio_workflow_id')
                if not workflow_id:
                    raise DramaError('INVALID_ARGUMENT',
                                     '音频工作流详情需要 id 或 audio_workflow_id', field='id')
                row = self.drama._audio_workflow(db, workflow_id)
                data = dump(row)
                data['system_prompt'] = audio_prompt(data)
                return data
            items = self.drama.list_audio_workflows(db)
            for item in items:
                item['system_prompt'] = audio_prompt(item)
            return items
        if resource == 'generation_queue':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.snapshot()
        if resource == 'reference_task':
            if self.reference is None:
                raise DramaError('NOT_IMPLEMENTED', '参考库未启用')
            return self.reference.detail(payload.get('id') or payload.get('task_id'))
        if resource == 'reference_episode':
            rows = [x for x in alive(self.db.list(db, 'drama_knowledge_item'))
                    if x.data.get('kind') == 'reference']
            if project_id:
                bound = {x.data.get('knowledge_id')
                         for x in self.db.list(db, 'drama_binding', project_id)
                         if x.status != 'deleted'}
                rows = [x for x in rows if x.id in bound
                        or project_id in (x.data.get('bound_projects') or [])]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if project_id and not any(x.id == row.id for x in rows):
                    raise DramaError('NOT_BOUND', '该参考文档未绑定到当前项目', 403)
                return dump(row)
            return [{'id': x.id, 'title': x.data.get('title'), 'type': x.data.get('type'),
                     'source': x.data.get('source'), 'segments': len(x.data.get('segments') or []),
                     'status': x.status} for x in rows]
        if resource == 'reference_source':
            rows = [x for x in alive(self.db.list(db, 'drama_knowledge_item'))
                    if x.data.get('kind') == 'reference' and x.data.get('source')]
            sources = {}
            for row in rows:
                source = row.data.get('source') or {}
                key = source.get('bvid') or source.get('url') or row.id
                item = sources.setdefault(key, {
                    'id': key, 'platform': source.get('platform') or 'bilibili',
                    'bvid': source.get('bvid'), 'title': source.get('title'),
                    'url': source.get('url'), 'mid': source.get('mid'),
                    'pubdate': source.get('pubdate'), 'documents': 0})
                item['documents'] += 1
            if action == 'detail':
                item = sources.get(payload.get('id') or payload.get('bvid'))
                if item is None:
                    raise DramaError('NOT_FOUND', '参考来源不存在', 404)
                return item
            return list(sources.values())
        if resource == 'reference_doc':
            rows = [x for x in alive(self.db.list(db, 'drama_knowledge_item'))
                    if x.data.get('kind') == 'reference'
                    and (x.data.get('source_refs')
                         or x.data.get('type') in ('故事情节', '笑话', '写作技巧'))]
            if project_id:
                bound = {x.data.get('knowledge_id')
                         for x in self.db.list(db, 'drama_binding', project_id)
                         if x.status != 'deleted'}
                rows = [x for x in rows if x.id in bound
                        or project_id in (x.data.get('bound_projects') or [])]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if project_id and not any(x.id == row.id for x in rows):
                    raise DramaError('NOT_BOUND', '该总结文档未绑定到当前项目', 403)
                return dump(row)
            return [{'id': x.id, 'title': x.data.get('title'), 'type': x.data.get('type'),
                     'source_refs': x.data.get('source_refs') or [],
                     'status': x.status} for x in rows]
        if resource == 'queue_job':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            from .queue import _public
            return _public(self.drama._row(db, payload.get('id') or payload.get('job_id'),
                                           'drama_job'))
        if resource == 'source_document':
            source_id = payload.get('id') or payload.get('document_id')
            if action == 'detail':
                if payload.get('include_body'):
                    raise DramaError('INVALID_ARGUMENT',
                                     '原文正文请使用 source_range 按版本和行范围读取，避免整篇占用上下文')
                return self.sources.document_detail(
                    db, source_id, include_body=False, revision=payload.get('revision'))
            if action == 'revision':
                return self.sources.revisions(db, source_id)
            if not project_id:
                raise DramaError('INVALID_ARGUMENT', '查询原文列表需要 project_id')
            return self.sources.list_documents(db, project_id)
        if resource == 'source_range':
            source_id = payload.get('id') or payload.get('document_id')
            if not source_id or payload.get('start') is None:
                raise DramaError('INVALID_ARGUMENT',
                                 '范围读取需要 document_id 和 start',
                                 field='start')
            result = self.sources.read_range(
                db, source_id, payload.get('start'), payload.get('end'),
                payload.get('revision'))
            self._record_read(db, payload, 'source_document', source_id,
                              result['revision'],
                              [{'start': result['start'], 'end': result['end']}],
                              result.get('title'), result.get('content'),
                              payload.get('purpose') or 'read')
            return result
        if resource == 'adaptation_progress':
            if not project_id:
                raise DramaError('INVALID_ARGUMENT', '查询改编进度需要 project_id')
            return self.sources.progress(db, project_id)
        if resource == 'source_ref':
            episode_id = payload.get('episode_id')
            if not episode_id:
                raise DramaError('INVALID_ARGUMENT', '查询来源引用需要 episode_id')
            return self.sources.list_refs(db, episode_id)
        if resource == 'creation_task':
            task_id = payload.get('id') or payload.get('creation_task_id')
            if action == 'detail' or task_id:
                return self.sources.task_detail(db, task_id)
            if payload.get('episode_id'):
                return self.sources.list_tasks(db, payload['episode_id'])
            raise DramaError('INVALID_ARGUMENT', '查询创作任务需要 creation_task_id 或 episode_id')
        if resource == 'review_package':
            if self.stage_reviews is None:
                raise DramaError('NOT_IMPLEMENTED', '阶段审核未启用')
            return self.stage_reviews.prepare(db, payload)
        if resource == 'stage_review':
            if self.stage_reviews is None:
                raise DramaError('NOT_IMPLEMENTED', '阶段审核未启用')
            if action == 'detail' or payload.get('id') or payload.get('review_id'):
                return self.stage_reviews.detail(db, payload.get('id') or payload.get('review_id'))
            return self.stage_reviews.list_reviews(db, payload)
        if resource == 'sound_plan':
            episode_id = payload.get('episode_id')
            if not episode_id:
                raise DramaError('INVALID_ARGUMENT', '查询声音方案需要 episode_id')
            return self.sound.get_plan(db, episode_id)
        if resource == 'sound_plan_versions':
            episode_id = payload.get('episode_id')
            if not episode_id:
                raise DramaError('INVALID_ARGUMENT', '查询声音方案版本需要 episode_id')
            return self.sound.versions(db, episode_id)
        if resource == 'category_catalog':
            return rule_scope.category_catalog(self.db, db)
        if resource == 'workflow_status':
            return self.workflow_status(db, payload)
        if resource == 'required_credentials':
            raise DramaError(
                'ACTION_DISABLED',
                '凭证要求查询已停用，请改用开工一次取得凭证与必读资料',
                extra={'how': 'query_drama action=prepare，传 project_id、episode_id、stage',
                       'placement': 'credential 放请求顶层'})
        if resource == 'edit_clip':
            from .timeline import build as build_timeline
            clip_episode = payload.get('episode_id')
            if not clip_episode:
                raise DramaError('INVALID_ARGUMENT', '读取剪辑映射需要 episode_id')
            view = build_timeline(self.service, db, clip_episode)
            if payload.get('segment_id'):
                clip = next((x for x in view['clips']
                             if x['segment_id'] == payload['segment_id']), None)
                if clip is None:
                    raise DramaError('NOT_FOUND', '分镜段不在当前集', 404)
                return clip
            return {'episode': view['episode'], 'adopted': view['adopted'],
                    'missing': view['missing'], 'clips': view['clips']}
        if action not in ('list', 'detail'):
            raise DramaError('INVALID_ARGUMENT', '不支持的查询动作：' + str(action))

        if resource == 'project':
            if action == 'detail':
                return self.drama.project_detail(db, payload.get('id') or project_id)
            rows = self.db.list(db, 'drama_project')
            return [self.project_summary(db, x) for x in rows]
        if resource == 'episode':
            if action == 'detail':
                row = self._episode(db, payload.get('id') or payload.get('episode_id'))
                return {**dump(row), 'segments': [self.segment_summary(db, x)
                                                   for x in self.drama.segment_rows(db, row.id)],
                        'documents': [self.document_summary(x)
                                      for x in self.db.list(db, 'drama_document', row.id)]}
            rows = self.db.list(db, 'drama_episode', project_id)
            return [self.episode_summary(db, x) for x in rows]
        if resource == 'document':
            if action == 'detail':
                row = self._document(db, payload.get('id') or payload.get('document_id'))
                draft = row.data.get('draft') or ''
                self._record_read(db, payload, 'document', row.id,
                                  row.data.get('revision') or 0,
                                  [{'start': 1, 'end': max(1, len(draft.split('\n')))}],
                                  row.data.get('title'), draft)
                return {**dump(row), **document_scope_view(row.data),
                        **enabled_view(row.data)}
            scope = payload.get('scope')
            if scope is not None and scope not in ('all', 'episode', 'project'):
                raise DramaError('INVALID_ARGUMENT', 'scope 只能是 all、episode 或 project',
                                 field='scope', allowed_values=['all', 'episode', 'project'])
            if payload.get('episode_id'):
                rows = self.db.list(db, 'drama_document', payload['episode_id'])
            else:
                rows = [x for x in self.db.list(db, 'drama_document')
                        if x.data.get('project_id') == project_id]
            if scope and scope != 'all':
                rows = [x for x in rows if doc_scope(x.data) == scope]
            rows = [x for x in rows if doc_enabled(x.data)]
            return [self.document_summary(x) for x in rows]
        if resource == 'document_revision':
            row = self._document(db, payload.get('document_id'))
            version = payload.get('v')
            if version is None:
                raise DramaError('INVALID_ARGUMENT', '读取历史版本需要 v')
            target = next((x for x in (row.data.get('versions') or []) if x.get('v') == version), None)
            if target is None:
                raise DramaError('NOT_FOUND', '历史版本不存在', 404)
            return {'document_id': row.id, **target}
        if resource == 'scene':
            episode = self._episode(db, payload.get('episode_id'))
            if project_id and episode.parent != project_id:
                raise DramaError('SCOPE_MISMATCH', '该集不属于当前项目')
            return self.drama.list_scenes(db, episode.id)
        if resource == 'segment':
            if action == 'detail':
                row = self._segment(db, payload.get('id') or payload.get('segment_id'))
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '分镜段已删除', 404)
                self.drama.segment_rows(db, row.parent)
                return {**dump(row), 'max_seconds': self.drama.segment_max_seconds(db, row.data.get('workflow_profile_id')),
                        'min_seconds': SEGMENT_MIN_SECONDS,
                        'prompts': [self.prompt_summary(db, x)
                                    for x in alive(self.db.list(db, 'drama_prompt', row.id))]}
            rows = self._segment_scope_rows(db, payload, project_id,
                                            payload.get('sort') or 'order')
            return [self.segment_summary(db, x) for x in rows]
        if resource == 'prompt':
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('prompt_id'),
                                      'drama_prompt')
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '提示词已删除', 404)
                segment = db.get(Entity, row.parent) if row.parent else None
                episode = db.get(Entity, segment.parent) if segment is not None else None
                text = row.data.get('prompt') or ''
                self._record_read(db, payload, 'prompt', row.id,
                                  row.data.get('revision') or 0,
                                  [{'start': 1, 'end': max(1, len(text.split('\n')))}],
                                  '提示词 ' + str(row.data.get('pid')), text)
                return {**dump(row), 'segment_id': row.parent,
                        'segment_order': segment.data.get('order') if segment is not None else None,
                        'segment_no': segment.data.get('no') if segment is not None else None,
                        'episode_id': episode.id if episode is not None else None,
                        'project_id': episode.parent if episode is not None else None,
                        'review': review_info(row.data)}
            rows = self._prompt_scope_rows(db, payload, project_id)
            return [self.prompt_summary(db, x) for x in rows]
        if resource == 'prompt_revision':
            row = self.drama._row(db, payload.get('prompt_id'), 'drama_prompt')
            version = payload.get('v')
            if version is None:
                raise DramaError('INVALID_ARGUMENT', '读取历史版本需要 v')
            target = next((x for x in (row.data.get('versions') or [])
                           if x.get('v') == version), None)
            if target is None:
                raise DramaError('NOT_FOUND', '历史版本不存在', 404)
            return {'prompt_id': row.id, **target}
        if resource == 'prompt_review':
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('review_id'),
                                      'drama_prompt_review')
                return review_summary(row)
            prompt_id = payload.get('prompt_id')
            if not prompt_id:
                raise DramaError('INVALID_ARGUMENT', '查询审核记录需要 prompt_id',
                                 field='prompt_id', reason='缺少提示词编号',
                                 allowed_values=[])
            rows = alive(self.db.list(db, 'drama_prompt_review', prompt_id))
            rows.sort(key=lambda row: row.created)
            return [review_summary(row) for row in rows]
        if resource == 'asset_request':
            filters = payload.get('filters') or {}
            status = payload.get('status') or filters.get('status')
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('request_id'),
                                      'drama_asset_request')
                item = dump(row)
                item['gen_mode_label'] = GEN_MODE_LABELS.get(item.get('gen_mode') or '', '')
                asset = db.get(Entity, row.data.get('asset_id')) if row.data.get('asset_id') else None
                if asset is not None:
                    item['asset'] = dump(asset)
                    item['has_file'] = bool(asset.data.get('media_key') or asset.data.get('media_id'))
                    if item['has_file']:
                        item['preview_url'] = '/api/drama/assets/%s/preview' % asset.id
                return item
            items = self.drama.list_asset_requests(
                db, segment_id=payload.get('segment_id'), project_id=project_id,
                status=status, include_deleted=bool(payload.get('include_deleted')),
                slot=payload.get('slot') or filters.get('slot'),
                type=payload.get('type') or filters.get('type'),
                owner=payload.get('owner') or filters.get('owner'),
                gen_mode=payload.get('gen_mode') or filters.get('gen_mode'),
                missing_gen_mode=bool(payload.get('missing_gen_mode')
                                      or filters.get('missing_gen_mode')),
                missing_reference=bool(payload.get('missing_reference')
                                       or filters.get('missing_reference')))
            if payload.get('summary') or filters.get('summary'):
                def count(key):
                    result = {}
                    for item in items:
                        value = item.get(key) or item.get('data', {}).get(key) or ''
                        result[value] = result.get(value, 0) + 1
                    return result
                return {'items': items, 'total': len(items),
                        'by_status': count('status'), 'by_type': count('type'),
                        'by_slot': count('slot'), 'by_owner': count('owner')}
            return items
        if resource == 'role':
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('role_id'), 'drama_role')
                items = self.drama.list_roles(db, row.parent)
                return next((item for item in items if item['id'] == row.id), dump(row))
            return [{'id': x.id, 'name': x.data.get('name'), 'kind': x.data.get('kind'),
                     'desc': x.data.get('desc'), 'status': x.status}
                    for x in self.db.list(db, 'drama_role', project_id)]
        if resource == 'asset':
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('asset_id'),
                                      'drama_asset')
                item = dump(row)
                item['file_url'] = '/api/drama/assets/%s/file' % row.id
                item['preview_url'] = '/api/drama/assets/%s/preview' % row.id
                item['media'] = self.drama.asset_media_info(row)
                return item
            filters = payload.get('filters') or {}
            rows = [x for x in self.db.list(db, 'drama_asset', project_id)
                    if x.status != 'deleted' and x.data.get('type') != '视频'
                    and x.data.get('cat1')]
            for key in ('type', 'cat1', 'owner'):
                if filters.get(key):
                    rows = [x for x in rows if x.data.get(key) == filters[key]]
            asset_status = payload.get('status') or filters.get('status')
            if asset_status:
                rows = [x for x in rows if x.status == asset_status]
            items = [{'id': x.id, 'type': x.data.get('type'), 'name': x.data.get('name'),
                      'owner': x.data.get('owner'), 'cat1': x.data.get('cat1'),
                      'desc': x.data.get('desc'), 'status': x.status,
                      'image_no': x.data.get('image_no') or '',
                      'depends_on': x.data.get('depends_on') or [],
                      'main_image': x.data.get('main_image') or '',
                      'has_file': bool(x.data.get('media_key') or x.data.get('media_id')),
                      'file_url': '/api/drama/assets/%s/file' % x.id,
                      'preview_url': '/api/drama/assets/%s/preview' % x.id}
                     for x in rows]
            if payload.get('summary') or filters.get('summary'):
                by_type = {}
                for item in items:
                    by_type[item['type'] or ''] = by_type.get(item['type'] or '', 0) + 1
                return {'items': items, 'total': len(items), 'by_type': by_type}
            return items
        if resource == 'workflow_profile':
            if action == 'detail':
                return dump(self.drama._row(db, payload.get('id') or payload.get('profile_id'),
                                            'drama_workflow_profile'))
            return [{'id': x.id, 'name': x.data.get('name'), 'model': x.data.get('model'),
                     'stages': x.data.get('stages'), 'status': x.status}
                    for x in self.db.list(db, 'drama_workflow_profile')
                    if x.status != 'deleted']
        if resource == 'knowledge_item':
            rows = alive(self.db.list(db, 'drama_knowledge_item'))
            by_id, by_name = rule_scope.project_maps(self.db, db)
            project = self._project(db, project_id) if project_id else None
            filters = payload.get('filters') or {}
            kind = filters.get('kind') or payload.get('kind')
            if kind:
                rows = [x for x in rows if x.data.get('kind') == kind]
            rule_type = payload.get('type') or filters.get('type')
            if rule_type:
                rows = [x for x in rows if x.data.get('type') == rule_type]
            statuses = payload.get('status') or filters.get('status')
            if statuses:
                if isinstance(statuses, str):
                    statuses = [statuses]
                rows = [x for x in rows if x.status in statuses]
            title_contains = (payload.get('title_contains')
                              or filters.get('title_contains') or '').lower()
            if title_contains:
                rows = [x for x in rows
                        if title_contains in str(x.data.get('title') or '').lower()]
            keywords = (payload.get('keywords') or payload.get('q')
                        or filters.get('keywords') or filters.get('q'))
            if keywords:
                from ..text_search import TextMatcher
                matcher = TextMatcher(keywords, payload.get('mode') or 'any',
                                      bool(payload.get('regex')),
                                      bool(payload.get('case_sensitive')))
                rows = [x for x in rows
                        if matcher.matches(str(x.data.get('title') or '')
                                           + '\n' + str(x.data.get('body') or ''))]
            if project is not None:
                rows = [x for x in rows if x.data.get('kind') != 'rule'
                        or rule_scope.applies(x, project, by_id, by_name)]
            # 停用条目不进上下文；按编号详情仍可读并标注已停用。
            rows = [x for x in rows if rule_enabled(x.data)]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '知识条目已删除', 404)
                if row.data.get('kind') == 'rule':
                    scope = rule_scope.resolve_scope(row, by_id, by_name)
                    if scope['mode'] == rule_scope.MODE_CATEGORIES:
                        if project is None:
                            raise DramaError('PROJECT_REQUIRED',
                                             '该规则按题材分类适用，读取详情需要 project_id',
                                             403)
                        if not rule_scope.applies(row, project, by_id, by_name):
                            raise DramaError('RULE_NOT_APPLICABLE',
                                             '该规则不适用于当前项目的题材分类', 403)
                data = read_knowledge(row, payload)
                data.update(rule_scope.scope_public(row, by_id, by_name))
                data['scope_ids'] = list(data.get('legacy_scope') or [])
                data['scope'] = [data['scope_label']] if data.get('scope_label') else ['通用']
                data.update(enabled_view(row.data))
                body = row.data.get('body') or ''
                if row.data.get('type') == 'skill':
                    body = '\n'.join(item.get('content') or ''
                                     for item in (row.data.get('files') or []))
                self._record_read(db, payload, 'knowledge_item', row.id,
                                  row.data.get('revision') or 1,
                                  self._read_ranges(row, payload, body),
                                  row.data.get('title'), body)
                return data
            return [{'id': x.id, 'kind': x.data.get('kind'), 'title': x.data.get('title'),
                     'tasks': x.data.get('tasks'),
                     'timing': x.data.get('timing'), 'read': x.data.get('read') or 'full',
                     'revision': x.data.get('revision', 1), 'status': x.status,
                     **(rule_scope.scope_public(x, by_id, by_name)
                        if x.data.get('kind') == 'rule' else {})}
                    for x in rows]
        if resource == 'knowledge_revision':
            row = self.drama._row(db, payload.get('knowledge_id') or payload.get('id'),
                                  'drama_knowledge_item')
            if row.data.get('kind') == 'rule':
                by_id, by_name = rule_scope.project_maps(self.db, db)
                scope = rule_scope.resolve_scope(row, by_id, by_name)
                if scope['mode'] == rule_scope.MODE_CATEGORIES:
                    if not project_id:
                        raise DramaError('PROJECT_REQUIRED',
                                         '该规则历史版本按题材分类适用，读取需要 project_id',
                                         403)
                    project = self._project(db, project_id)
                    if not rule_scope.applies(row, project, by_id, by_name):
                        raise DramaError('RULE_NOT_APPLICABLE',
                                         '该规则历史版本不适用于当前项目的题材分类', 403)
            version = payload.get('v')
            if version is None:
                return self.drama.knowledge_revisions(db, row.id)
            target = next((item for item in (row.data.get('versions') or [])
                           if item.get('v') == version), None)
            if target is None:
                raise DramaError('NOT_FOUND', '历史版本不存在', 404)
            return {'knowledge_id': row.id, **target}
        if resource == 'kb':
            project = self._project(db, project_id)
            if action == 'directory':
                return self.drama.kb_directory(db, project.id)
            if action == 'search':
                return self.drama.kb_search(db, project.id, payload)
            if action == 'detail':
                resource_id = payload.get('resource_id') or payload.get('id')
                return self.drama.kb_resource_detail(db, project.id, resource_id)
            if action == 'state':
                resource_id = payload.get('resource_id') or payload.get('id')
                return self.drama.kb_state_at(db, project.id, resource_id,
                                              payload.get('episode_id'),
                                              payload.get('point') or 'end')
            if action == 'relations':
                resource_id = payload.get('resource_id') or payload.get('id')
                return self.drama.kb_relations(db, project.id, resource_id)
            raise DramaError('INVALID_ARGUMENT',
                             '知识库查询动作只能是 directory、search、detail、state 或 relations',
                             field='action')
        raise DramaError('UNSUPPORTED_RESOURCE', '当前版本未实现该资源：' + str(resource))

    def grep(self, db, payload):
        """按行搜索正文，返回命中的行号和原文，供先定位再行级编辑。"""
        from ..text_search import TextMatcher, with_context
        try:
            matcher = TextMatcher(payload.get('keywords') or payload.get('q') or [],
                                  payload.get('mode') or 'all',
                                  bool(payload.get('regex')),
                                  bool(payload.get('case_sensitive')))
        except ValueError as exc:
            raise DramaError('INVALID_ARGUMENT', str(exc)) from None
        filters = payload.get('filters') or {}
        def value(name):
            return payload[name] if name in payload else filters.get(name)
        resources = payload.get('resources') or payload.get('resource') or [
            'project', 'episode', 'document', 'segment', 'prompt', 'role', 'asset', 'knowledge_item']
        if isinstance(resources, str):
            resources = [resources]
        if not isinstance(resources, list):
            raise DramaError('INVALID_ARGUMENT', 'resources 必须是字符串数组')
        project_id = value('project_id') or ''
        episode_id = value('episode_id') or ''
        segment_id = value('segment_id') or ''
        prompt_id = value('prompt_id') or ''
        status = value('status')
        type_filter = value('type')
        kind_filter = value('kind')
        archived = value('archived')
        owner = value('owner')
        cat1 = value('cat1')
        cat2 = value('cat2')
        title_contains = (value('title_contains') or '').lower()
        task_filter = value('tasks') or []
        if isinstance(task_filter, str):
            task_filter = [task_filter]
        task_filter = normalize_tasks(task_filter)
        context_lines = int(payload.get('context_lines') or 0)
        try:
            limit = max(1, min(500, int(payload.get('limit') or 100)))
            offset = max(0, int(payload.get('offset') or 0))
        except (TypeError, ValueError):
            raise DramaError('INVALID_ARGUMENT', 'limit/offset 必须是整数') from None

        episodes = {row.id: row for row in self.db.list(db, 'drama_episode')}
        segments = {row.id: row for row in self.db.list(db, 'drama_segment')}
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

        if 'project' in resources:
            for row in self.db.list(db, 'drama_project'):
                if project_id and row.id != project_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['project'] = scanned.get('project', 0) + 1
                add_field('project', row.id, row.data.get('name'), 'name', row.data.get('name', ''),
                          {'project_id': row.id, 'status': row.status})
                add('project', row.id, row.data.get('name'), 'desc', row.data.get('desc', ''),
                    {'project_id': row.id, 'status': row.status})

        if 'episode' in resources:
            for row in self.db.list(db, 'drama_episode'):
                if project_id and row.parent != project_id:
                    continue
                if episode_id and row.id != episode_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['episode'] = scanned.get('episode', 0) + 1
                extra = {'project_id': row.parent, 'episode_id': row.id, 'status': row.status}
                add_field('episode', row.id, row.data.get('title'), 'title', row.data.get('title', ''), extra)
                add('episode', row.id, row.data.get('title'), 'intro', row.data.get('intro', ''), extra)

        if 'document' in resources:
            for row in self.db.list(db, 'drama_document'):
                data = row.data
                if project_id and data.get('project_id') != project_id:
                    continue
                if episode_id and data.get('episode_id') != episode_id:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                if archived is not None and bool(data.get('archived')) != bool(archived):
                    continue
                scanned['document'] = scanned.get('document', 0) + 1
                extra = {'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
                         'type': data.get('type'), 'status': row.status,
                         'archived': bool(data.get('archived'))}
                add_field('document', row.id, data.get('title'), 'title', data.get('title', ''), extra)
                add('document', row.id, data.get('title'), 'draft', data.get('draft', ''), extra)

        if 'document_revision' in resources:
            for row in self.db.list(db, 'drama_document'):
                data = row.data
                if project_id and data.get('project_id') != project_id:
                    continue
                if episode_id and data.get('episode_id') != episode_id:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                for version in data.get('versions') or []:
                    scanned['document_revision'] = scanned.get('document_revision', 0) + 1
                    add('document_revision', row.id, data.get('title'), 'body',
                        version.get('body', ''), {'document_id': row.id, 'v': version.get('v'),
                                                  'type': data.get('type')},
                        key_extra=str(version.get('v')))

        if 'segment' in resources:
            for row in self.db.list(db, 'drama_segment'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                if segment_id and row.id != segment_id:
                    continue
                episode = episodes.get(row.parent)
                if episode is None:
                    continue
                if project_id and episode.parent != project_id:
                    continue
                if episode_id and row.parent != episode_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['segment'] = scanned.get('segment', 0) + 1
                extra = {'project_id': episode.parent, 'episode_id': row.parent,
                         'segment_id': row.id, 'segment_no': row.data.get('no'),
                         'status': row.status}
                title = '第%s段' % row.data.get('no')
                for field in ('intro', 'dialogue', 'action', 'shot'):
                    add('segment', row.id, title, field, row.data.get(field, ''), extra)

        if 'prompt' in resources:
            for row in self.db.list(db, 'drama_prompt'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                segment = segments.get(row.parent)
                if segment is None:
                    continue
                episode = episodes.get(segment.parent)
                if episode is None:
                    continue
                if prompt_id and row.id != prompt_id:
                    continue
                if segment_id and row.parent != segment_id:
                    continue
                if project_id and episode.parent != project_id:
                    continue
                if episode_id and episode.id != episode_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['prompt'] = scanned.get('prompt', 0) + 1
                title = '第%s段提示词%s' % (segment.data.get('no'), row.data.get('pid'))
                extra = {'project_id': episode.parent, 'episode_id': episode.id,
                         'segment_id': segment.id, 'segment_no': segment.data.get('no'),
                         'prompt_id': row.id, 'pid': row.data.get('pid'),
                         'revision': row.data.get('revision', 0), 'status': row.status}
                add_field('prompt', row.id, title, 'intro', row.data.get('intro', ''), extra)
                add('prompt', row.id, title, 'prompt', row.data.get('prompt', ''), extra)

        if 'role' in resources:
            for row in self.db.list(db, 'drama_role'):
                if project_id and row.parent != project_id:
                    continue
                if type_filter and row.data.get('kind') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                scanned['role'] = scanned.get('role', 0) + 1
                extra = {'project_id': row.parent, 'kind': row.data.get('kind'), 'status': row.status}
                add_field('role', row.id, row.data.get('name'), 'name', row.data.get('name', ''), extra)
                add('role', row.id, row.data.get('name'), 'desc', row.data.get('desc', ''), extra)
                add('role', row.id, row.data.get('name'), 'tags',
                    '\n'.join(row.data.get('tags') or []), extra)

        if 'asset' in resources:
            for row in self.db.list(db, 'drama_asset'):
                data = row.data
                if project_id and row.parent != project_id:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if owner and data.get('owner') != owner:
                    continue
                if cat1 and data.get('cat1') != cat1:
                    continue
                if cat2 and data.get('cat2') != cat2:
                    continue
                if status and row.status != status:
                    continue
                scanned['asset'] = scanned.get('asset', 0) + 1
                extra = {'project_id': row.parent, 'asset_id': row.id, 'type': data.get('type'),
                         'owner': data.get('owner'), 'cat1': data.get('cat1'),
                         'cat2': data.get('cat2'), 'status': row.status}
                for field in ('name', 'desc', 'use'):
                    add('asset', row.id, data.get('name'), field, data.get(field, ''), extra)

        if 'knowledge_item' in resources:
            by_id, by_name = rule_scope.project_maps(self.db, db)
            scope_project = self._project(db, project_id) if project_id else None
            for row in self.db.list(db, 'drama_knowledge_item'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                data = row.data
                if kind_filter and data.get('kind') != kind_filter:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                if data.get('kind') == 'rule':
                    scope = rule_scope.resolve_scope(row, by_id, by_name)
                    if scope_project is not None:
                        if not rule_scope.applies(row, scope_project, by_id, by_name):
                            continue
                    elif scope['mode'] == rule_scope.MODE_CATEGORIES:
                        continue
                if task_filter and not set(task_filter) & set(normalize_tasks(data.get('tasks'))):
                    continue
                scanned['knowledge_item'] = scanned.get('knowledge_item', 0) + 1
                extra = {'kind': data.get('kind'), 'type': data.get('type'),
                         'tasks': data.get('tasks'),
                         'status': row.status, 'revision': data.get('revision', 0),
                         **(rule_scope.scope_public(row, by_id, by_name)
                            if data.get('kind') == 'rule' else {})}
                add_field('knowledge_item', row.id, data.get('title'), 'title',
                          data.get('title', ''), extra)
                add('knowledge_item', row.id, data.get('title'), 'body', data.get('body', ''), extra)

        if 'reference_episode' in resources:
            for row in self.db.list(db, 'drama_knowledge_item'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                data = row.data
                if data.get('kind') != 'reference':
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                scanned['reference_episode'] = scanned.get('reference_episode', 0) + 1
                source = data.get('source') or {}
                extra = {'kind': 'reference', 'type': data.get('type'),
                         'source': source, 'status': row.status}
                add('reference_episode', row.id, data.get('title'), 'body', data.get('body', ''), extra)
                for index, line in enumerate(data.get('segments') or [], 1):
                    matched = matcher.matches(line.get('text', ''))
                    if not matched:
                        continue
                    key = ('reference_episode', row.id, 'segment', index, '')
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append({'resource': 'reference_episode', 'id': row.id,
                                 'title': data.get('title'), 'field': 'segment',
                                 'line_no': index, 'line': line.get('text', ''),
                                 'matches': matched, 'start': line.get('start'),
                                 'end': line.get('end'), **extra})

        source_search = None
        if 'source_document' in resources:
            if not project_id:
                raise DramaError('INVALID_ARGUMENT', '检索原文需要 project_id')
            source_ids = (value('source_ids') or value('document_ids')
                          or value('source_document_ids') or [])
            if isinstance(source_ids, str):
                source_ids = [source_ids]
            source_search = self.sources.search_text(
                db, project_id, matcher, source_ids=source_ids,
                line_start=value('line_start'), line_end=value('line_end'),
                episode=(value('episode') if value('episode') is not None
                         else value('episode_no')),
                context_lines=context_lines, title_contains=value('title_contains'))
            scanned['source_document'] = source_search['scanned']['source_document']
            scanned['source_lines'] = source_search['scanned']['source_lines']
            for group in source_search['groups']:
                for item in group['hits']:
                    key = ('source_document', group['id'], 'body', item['line_no'], '')
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append({
                        'resource': 'source_document', 'id': group['id'],
                        'title': group['title'], 'field': 'body',
                        'project_id': project_id, 'revision': group['revision'],
                        'episode_start': group['episode_start'],
                        'episode_end': group['episode_end'],
                        'chapter': item.get('chapter') or '', **item})

        self._record_hits(db, payload, hits)
        total = len(hits)
        result = {'action': 'grep', 'keywords': matcher.keywords, 'mode': matcher.mode,
                  'resources': resources, 'total': total, 'offset': offset, 'limit': limit,
                  'has_more': offset + limit < total, 'scanned': scanned,
                  'hits': hits[offset:offset + limit]}
        if source_search is not None:
            result['source_search'] = {
                'total': source_search['total'],
                'skipped_no_range': source_search['skipped_no_range'],
                'not_found': source_search['not_found'],
                'truncated': source_search['truncated'],
                'empty_reason': source_search['empty_reason']}
        return result

    def _record_hits(self, db, payload, hits):
        """grep 只记录实际返回的命中行与上下文，不冒充整篇已读。"""
        if not payload.get('creation_task_id'):
            return
        grouped = {}
        for item in hits:
            resource = item.get('resource')
            if resource not in ('document', 'knowledge_item', 'prompt', 'reference_episode'):
                continue
            key = (resource, item.get('id'))
            entry = grouped.setdefault(key, {'title': item.get('title'), 'lines': [],
                                             'text': []})
            line_no = int(item.get('line_no') or 0)
            if line_no:
                entry['lines'].append(line_no)
            if item.get('line'):
                entry['text'].append(str(item.get('line')))
        for (resource, row_id), entry in grouped.items():
            row = db.get(Entity, row_id)
            revision = 0
            if row is not None:
                revision = row.data.get('revision') or (1 if row.kind == 'drama_knowledge_item'
                                                        else 0)
            ranges = [{'start': number, 'end': number}
                      for number in sorted(set(entry['lines']))]
            self._record_read(db, payload, resource, row_id, revision, ranges,
                              entry.get('title'), '\n'.join(entry['text']), 'grep')

    def search(self, db, payload):
        query = str(payload.get('q') or payload.get('filters', {}).get('q') or '').strip()
        if not query:
            raise DramaError('INVALID_ARGUMENT', '搜索需要 q')
        project_id = payload.get('project_id')
        hits = []
        for row in self.db.list(db, 'drama_document'):
            if project_id and row.data.get('project_id') != project_id:
                continue
            text = row.data.get('title', '') + '\n' + row.data.get('draft', '')
            if query in text:
                hits.append({'resource': 'document', 'id': row.id,
                             'title': row.data.get('title'), 'snippet': self._snippet(text, query)})
        for row in self.db.list(db, 'drama_segment'):
            if row.status == 'deleted':
                continue
            episode = db.get(Entity, row.parent)
            if project_id and (episode is None or episode.parent != project_id):
                continue
            if query in (row.data.get('intro') or ''):
                hits.append({'resource': 'segment', 'id': row.id,
                             'title': '第%s段' % row.data.get('no'),
                             'snippet': self._snippet(row.data.get('intro', ''), query)})
        for row in self.db.list(db, 'drama_prompt'):
            if row.status == 'deleted':
                continue
            text = (row.data.get('intro') or '') + '\n' + (row.data.get('prompt') or '')
            if query in text:
                hits.append({'resource': 'prompt', 'id': row.id,
                             'title': '提示词 ' + str(row.data.get('pid')),
                             'snippet': self._snippet(text, query)})
        for row in self.db.list(db, 'drama_asset_request'):
            if project_id and row.data.get('project_id') != project_id:
                continue
            text = (row.data.get('need') or '') + '\n' + (row.data.get('desc') or '')
            if query in text:
                hits.append({'resource': 'asset_request', 'id': row.id,
                             'title': row.data.get('slot'), 'snippet': self._snippet(text, query)})
        return hits[:50]

    @staticmethod
    def _snippet(text, query, size=80):
        index = text.find(query)
        start = max(0, index - 30)
        return text[start:start + size]

    # ---------------------------------------------------------------- 任务必读规则
    def _knowledge_public(self, db, row_or_data):
        row = row_or_data
        if not hasattr(row_or_data, 'data'):
            raise DramaError('INTERNAL_ERROR', '知识条目对象无效')
        result = dump(row)
        by_id, by_name = rule_scope.project_maps(self.db, db)
        scope = rule_scope.scope_public(row, by_id, by_name)
        result.update(scope)
        result['scope_ids'] = list(scope.get('legacy_scope') or [])
        result['scope'] = ([scope['scope_label']] if scope['scope_label'] else ['通用'])
        result.update(enabled_view(row.data))
        return result

    def _stage_document_type(self, db, value):
        document_id = value.get('document_id') or value.get('id')
        if not document_id:
            return ''
        dtype = str(self._document(db, document_id).data.get('type') or '')
        return DOC_TYPE_ALIASES.get(dtype, dtype)

    def _require_upload_only(self, db, action, value):
        """四阶段正文只允许整篇上传；局部编辑、同步和历史回滚在 MCP 停用。

        仅改启停用的 edit_document 放行到服务层：由服务层给出“阶段文档不可停用”
        的精确提示，而不是笼统的“局部编辑已停用”。
        """
        label = UPLOAD_ONLY_ACTIONS.get(action)
        if not label:
            return
        if action in ('edit_prompt', 'restore_prompt_revision'):
            raise DramaError('ACTION_DISABLED', label + '已停用。' + UPLOAD_ONLY_HINT)
        if action == 'edit_document' and not any(key in value for key in CONTENT_EDIT_KEYS):
            return
        if self._stage_document_type(db, value) in STAGE_DOC_TYPES:
            raise DramaError('ACTION_DISABLED', label + '已停用。' + UPLOAD_ONLY_HINT)

    @staticmethod
    def _require_empty_prompt(value):
        """新建提示词只登记空壳，正文必须走整篇上传。"""
        if str(value.get('prompt') or '').strip():
            raise DramaError('UPLOAD_REQUIRED',
                             '新建提示词只登记空壳，提示词正文请用 upload_document 上传 .md/.txt 整篇覆盖。',
                             field='prompt')

    def _task_for(self, db, action, value):
        """按写入动作解析任务和项目；不归入三类创作任务的动作返回空。"""
        if action == 'create_document' or action in DOCUMENT_ACTIONS:
            if action == 'edit_document' and not any(
                    key in value for key in CONTENT_EDIT_KEYS):
                # 仅启停用不改变创作正文，不要求创作前必读规则凭证。
                return None, None
            if action == 'create_document':
                dtype = value.get('type') or 'script'
                dtype = DOC_TYPE_ALIASES.get(dtype, dtype)
                project_id = value.get('project_id')
            else:
                if not value.get('document_id'):
                    raise DramaError('INVALID_ARGUMENT', 'document_id 不能为空',
                                     field='document_id', reason='不能为空',
                                     allowed_values=[])
                row = self._document(db, value.get('document_id'))
                dtype = row.data.get('type')
                project_id = row.data.get('project_id')
            task = {'script': '写剧本', 'director_design': '导演设计',
                    'storyboard': '转分镜'}.get(dtype)
            return (task, project_id) if task else (None, None)
        if action == 'upload_document':
            if value.get('document_id'):
                row = self._document(db, value.get('document_id'))
                task = {'script': '写剧本', 'director_design': '导演设计',
                        'storyboard': '转分镜'}.get(row.data.get('type'))
                return (task, row.data.get('project_id')) if task else (None, None)
            if value.get('prompt_id'):
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                episode = self._episode(db, self._segment(db, prompt.parent).parent)
                return '写提示词', episode.parent
            return None, None
        if action in ('create_segment', 'create_segments', 'update_segment',
                      'set_segment_refs', 'set_segment_review_state'):
            if action in ('create_segment', 'create_segments'):
                episode = self._episode(db, value.get('episode_id'))
            else:
                segment = self.drama._row(db, value.get('segment_id'), 'drama_segment')
                episode = self._episode(db, segment.parent)
            return '转分镜', episode.parent
        if action in ('create_prompt', 'create_prompts', 'edit_prompt', 'set_prompt_slots',
                      'save_prompt_version', 'restore_prompt_revision', 'link_asset_request'):
            if action in ('create_prompt', 'create_prompts'):
                segment = self._segment(db, value.get('segment_id'))
            else:
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                segment = self._segment(db, prompt.parent)
            episode = self._episode(db, segment.parent)
            return '写提示词', episode.parent
        if action == 'prepare_stage_review':
            return None, None
        if action == 'submit_stage_review':
            stage = value.get('stage')
            project_id = value.get('project_id')
            if value.get('document_id'):
                row = self._document(db, value.get('document_id'))
                project_id = row.data.get('project_id')
            elif value.get('prompt_id'):
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                episode = self._episode(db, self._segment(db, prompt.parent).parent)
                project_id = episode.parent
            return stage, project_id
        return None, None

    def _rules_for(self, db, project_id, task, timing):
        project = self._project(db, project_id)
        by_id, by_name = rule_scope.project_maps(self.db, db)
        rows = []
        for row in alive(self.db.list(db, 'drama_knowledge_item')):
            if row.data.get('kind') != 'rule' or row.data.get('type') == 'skill':
                continue
            if not rule_enabled(row.data):
                continue
            if row.data.get('timing') != timing:
                continue
            if task not in normalize_tasks(row.data.get('tasks')):
                continue
            if not rule_scope.applies(row, project, by_id, by_name):
                continue
            rows.append(row)
        return rows

    @staticmethod
    def _document_state(row):
        if row is None:
            return {'present': False}
        review = row.data.get('stage_review') or {}
        return {'present': True, 'id': row.id, 'title': row.data.get('title'),
                'revision': row.data.get('revision') or 0,
                'review_status': review.get('status') or '',
                'review_attempt': review.get('attempt'),
                'updated_at': review.get('updated_at') or ''}

    def prepare_workflow(self, db, payload, definition):
        """Resolve a chosen input against the configured entry points."""
        project_id = payload.get('project_id')
        episode_id = payload.get('episode_id')
        script_id = payload.get('script_document_id')
        director_id = payload.get('director_document_id')
        source_id = payload.get('document_id')
        start = payload.get('start')
        expected_revision = payload.get('revision')
        result = {'version': definition['version'], 'fingerprint': definition['fingerprint'],
                  'project_id': project_id, 'episode_id': episode_id, 'start_at': None, 'missing': []}
        if not project_id:
            result['missing'].append('请选择短剧项目')
        if not script_id and not director_id and not source_id:
            result['missing'].append('请选择本集采用剧本、采用导演稿或原文')
        if (script_id or director_id) and not episode_id:
            result['missing'].append('请选择采用文档所属的集')
        if source_id and start is None and not script_id and not director_id:
            result['missing'].append('请选择原文起始行')
        if result['missing']:
            return result

        project = self._project(db, project_id)
        if project.status == 'deleted':
            raise DramaError('NOT_FOUND', '项目不存在或已移除', 404)
        if episode_id:
            episode = self._episode(db, episode_id)
            if episode.parent != project.id or episode.status == 'deleted':
                raise DramaError('SCOPE_MISMATCH', '集不属于当前项目或已删除')

        input_type = 'director' if director_id else 'script' if script_id else 'source'
        entry = next((item for item in definition['entries'].values() if item['input'] == input_type), None)
        if not entry:
            raise DramaError('INVALID_ARGUMENT', '当前工作流未配置该开工方式')

        if director_id:
            row = self.drama._production_document(db, episode_id, director_id, 'director_design')
            adopted = document_adoption(row)
            linked = row.data.get('adopted_script') or {}
            script_id = script_id or linked.get('document_id')
            if not script_id:
                result['missing'].append('请选择导演稿所用的本集采用剧本')
                return result
            script = self.drama._production_document(db, episode_id, script_id, 'script')
            result['adopted_script'] = document_adoption(script)
            if linked and linked != result['adopted_script']:
                result['missing'].append('请选择与导演稿对应的采用剧本和修订')
                return result
        elif script_id:
            row = self.drama._production_document(db, episode_id, script_id, 'script')
            adopted = document_adoption(row)
        else:
            row = self.sources._source(db, source_id)
            if row.parent != project.id:
                raise DramaError('SCOPE_MISMATCH', '原文不属于当前项目')
            count = self.sources.summary(row)['line_count']
            end = payload.get('end', count)
            if type(start) is not int or type(end) is not int or not 1 <= start <= end <= count:
                raise DramaError('SOURCE_RANGE_INVALID', '原文范围必须在实际行数内', field='start',
                                 extra={'total_lines': count})
            adopted = {'document_id': row.id, 'revision': row.data.get('revision') or 1,
                       'start': start, 'end': end}
        if expected_revision is not None and expected_revision != adopted['revision']:
            result['missing'].append('采用资料已更新，请重新选择版本')
            return {**result, 'current_revision': adopted['revision']}
        step = next(item for item in definition['steps'] if item['id'] == entry['start_at'])
        titles = list(step['rules'])
        if input_type == 'script' and definition['director'].get('artistic'):
            director = definition['director']
            artistic = director['artistic']
            director_steps = {artistic['explore'], artistic['text'], director['analysis'], director['design'], director['review']}
            titles.extend(title for item in definition['steps'] if item['id'] in director_steps
                          for title in item['rules'])
        if director_id and definition.get('world'):
            review_id = definition['world']['review']
            titles.extend(next(item['rules'] for item in definition['steps'] if item['id'] == review_id))
        rules, missing_rules = self._workflow_entry_rules(db, project, list(dict.fromkeys(titles)))
        return {**result, 'entry': entry['name'], 'start_at': step['id'], 'start_name': step['name'],
                'adopted': adopted, 'rules': rules, 'missing': missing_rules}

    def _workflow_entry_rules(self, db, project, titles):
        if not titles:
            return [], []
        by_id, by_name = rule_scope.project_maps(self.db, db)
        candidates = {title: [] for title in titles}
        for row in alive(self.db.list(db, 'drama_knowledge_item')):
            data = row.data
            title = data.get('title')
            if title not in candidates or data.get('kind') != 'rule' or not (data.get('body') or '').strip():
                continue
            is_skill = data.get('type') == 'skill'
            enabled = rule_scope.skill_status(row) == 'enabled' if is_skill else rule_enabled(data)
            if enabled and rule_scope.applies(row, project, by_id, by_name):
                candidates[title].append(row)
        resolved = []
        missing = []
        for title, rows in candidates.items():
            if not rows:
                missing.append(f'规则库缺少本项目可用的《{title}》')
            elif len(rows) > 1:
                missing.append(f'《{title}》有多条启用记录，需明确采用版本')
            else:
                row = rows[0]
                resolved.append({'title': title, 'knowledge_id': row.id,
                                 'revision': row.data.get('revision') or 1})
        return resolved, missing

    def workflow_status(self, db, payload):
        """返回项目五层资料、素材与审核状态，供 Agent 判断下一步。"""
        project_id = str(payload.get('project_id') or '')
        if not project_id:
            raise DramaError('INVALID_ARGUMENT', '查询流程状态需要 project_id',
                             field='project_id')
        project = self._project(db, project_id)
        source_docs = [row for row in self.db.list(db, 'drama_source_document', project.id)
                       if row.status != 'deleted']
        episodes = []
        missing = []
        warnings = []
        next_actions = []
        if not source_docs:
            missing.append('原文')
        for episode in self.db.list(db, 'drama_episode', project.id):
            if episode.status == 'deleted':
                continue
            docs = [row for row in self.db.list(db, 'drama_document', episode.id)
                    if row.status not in ('deleted', 'archived')
                    and not row.data.get('archived')]
            states = {}
            for dtype in ('script', 'director_design', 'storyboard'):
                rows = [row for row in docs if row.data.get('type') == dtype]
                rows.sort(key=lambda row: (row.data.get('revision') or 0, row.updated))
                states[dtype] = self._document_state(rows[-1] if rows else None)
            prompts = []
            segments = self.drama.segment_rows(db, episode.id)
            for segment in segments:
                prompts.extend([row for row in self.db.list(db, 'drama_prompt', segment.id)
                                if row.status != 'deleted'])
            reviewed = sum(1 for row in prompts
                           if (row.data.get('stage_review') or {}).get('status')
                           in ('passed', 'failed', 'bypass'))
            refs = self.sources.list_refs(db, episode.id)
            number = episode.data.get('no')
            if source_docs and not refs:
                warnings.append('第%s集未登记原文来源；如为原创输入可忽略' % number)
            episodes.append({
                'id': episode.id, 'no': number, 'title': episode.data.get('title'),
                'source_refs': len(refs),
                'script': states['script'],
                'director_design': states['director_design'],
                'storyboard': states['storyboard'],
                'segments': len(segments),
                'prompts': {'count': len(prompts),
                            'selected': sum(1 for row in prompts if row.data.get('selected')),
                            'reviewed': reviewed},
            })
            if not states['script']['present']:
                missing.append('第%s集剧本' % number)
                next_actions.append('完成第%s集剧本' % number)
            elif not states['director_design']['present']:
                missing.append('第%s集导演设计' % number)
                next_actions.append('完成第%s集导演设计' % number)
            elif not states['storyboard']['present']:
                missing.append('第%s集分镜稿' % number)
                next_actions.append('完成第%s集分镜稿' % number)
            elif not prompts:
                next_actions.append('写第%s集提示词' % number)
            elif len(prompts) < len(segments):
                next_actions.append('继续写第%s集提示词（%d/%d）'
                                    % (number, len(prompts), len(segments)))
        roles = [row for row in self.db.list(db, 'drama_role', project.id)
                 if row.status != 'deleted']
        assets = [row for row in self.db.list(db, 'drama_asset', project.id)
                  if row.status not in ('deleted', 'pending', 'merged')
                  and row.data.get('type') != '视频']
        requests = [row for row in self.db.list(db, 'drama_asset_request')
                    if row.status not in ('deleted', 'applied', 'resolved', 'merged', 'ignored')
                    and (row.data.get('project_id') == project.id or row.parent == project.id)]
        if not roles or not assets:
            next_actions.append('登记角色、素材或素材需求')
        if requests:
            next_actions.append('处理未响应素材需求（%d 条）' % len(requests))
        if not next_actions:
            next_actions.append('五层资料齐备，可以继续审核或生成')
        project_documents = [self.document_summary(row)
                             for row in self.db.list(db, 'drama_document')
                             if row.data.get('project_id') == project.id
                             and row.status not in ('deleted', 'archived')
                             and not row.data.get('archived')
                             and doc_enabled(row.data)
                             and doc_scope(row.data) == 'project']
        serial = None
        console_runs = []
        runs = self.stage_reviews.harness_reviews if self.stage_reviews else None
        if runs is not None:
            plan = runs.serial_plan(db, project.id)
            if plan is not None:
                serial = runs.serial_plan_view(plan)
            console_runs = runs.console_overview(
                db, project.id, str(payload.get('conversation') or '').strip() or None)
        return {
            'project': {'id': project.id, 'name': project.data.get('name'),
                        'style': project.data.get('style') or '',
                        'image_style': project.data.get('image_style') or 'realistic',
                        'category': rule_scope.project_category(project)},
            'source': {'document_count': len(source_docs)},
            'episodes': episodes,
            'project_documents': project_documents,
            'assets': {'roles': len(roles), 'assets': len(assets),
                       'pending_requests': len(requests)},
            'serial': serial, 'runs': console_runs,
            'missing': missing,
            'warnings': warnings,
            'next_actions': next_actions,
        }

    def _reusable_stage_credential(self, db, project_id, episode_id, stage, purpose='edit'):
        """取同一用途+项目+集+阶段尚未过期的凭证；没有则返回 None。"""
        best = None
        for row in self.db.list(db, STAGE_CREDENTIAL_KIND):
            data = row.data or {}
            if row.status != 'active' or data.get('stage') != stage:
                continue
            if (data.get('purpose') or 'edit') != purpose:
                continue
            if data.get('project_id') != project_id:
                continue
            if purpose == 'edit' and (data.get('episode_id') or '') != (episode_id or ''):
                continue
            expires = float(data.get('expires_at') or 0)
            if expires <= now():
                continue
            if best is None or expires > float(best.data.get('expires_at') or 0):
                best = row
        return best

    def _episode_has_downstream(self, db, episode_id):
        """该集是否已开始下一阶段：存在导演设计或更后面的集内阶段文档即算。"""
        for row in self.db.list(db, 'drama_document', episode_id):
            if row.status in ('deleted', 'archived') or row.data.get('archived'):
                continue
            if not doc_enabled(row.data):
                continue
            if (row.data.get('episode_id') or '') != episode_id:
                continue
            if row.data.get('type') in ('director_design', 'storyboard'):
                return True
        return False

    def writable_episodes(self, db, project_id):
        """新增用途可写的集：还没有导演设计稿（即后续阶段都没开始）的集。"""
        result = []
        episodes = [row for row in self.db.list(db, 'drama_episode', project_id)
                    if row.status != 'deleted']
        episodes.sort(key=lambda row: int(row.data.get('no') or 0))
        for episode in episodes:
            if self._episode_has_downstream(db, episode.id):
                continue
            scripts = [row for row in self.db.list(db, 'drama_document', episode.id)
                       if row.status not in ('deleted', 'archived')
                       and not row.data.get('archived') and doc_enabled(row.data)
                       and row.data.get('type') == 'script'
                       and (row.data.get('episode_id') or '') == episode.id]
            scripts.sort(key=lambda row: row.updated, reverse=True)
            item = {'episode_no': episode.data.get('no'), 'episode_id': episode.id,
                    'title': episode.data.get('title') or '', 'script_document_id': '',
                    'script_version': None, 'script_revision': None}
            if scripts:
                item.update({'script_document_id': scripts[0].id,
                             'script_version': scripts[0].version,
                             'script_revision': scripts[0].data.get('revision') or 1,
                             'script_title': scripts[0].data.get('title') or ''})
            result.append(item)
        return result

    def prepare_stage(self, db, payload):
        """开工：一次返回阶段凭证、必读规则全文、技能清单与文档索引。

        只读不写：不建文档、不提交审核。purpose=edit 锁定一集一阶段；
        purpose=create 只放开写剧本，凭证覆盖本项目还没有导演设计稿的集。
        """
        project_id = str(payload.get('project_id') or '')
        episode_id = str(payload.get('episode_id') or '')
        stage = str(payload.get('stage') or '')
        purpose = str(payload.get('purpose') or 'edit').strip() or 'edit'
        if purpose not in STAGE_PURPOSES:
            raise DramaError('INVALID_ARGUMENT', '开工用途只能是 create（新增）或 edit（修改）',
                             field='purpose', reason='用途不在允许范围',
                             allowed_values=list(STAGE_PURPOSES))
        if not project_id:
            raise DramaError('INVALID_ARGUMENT', '开工需要 project_id',
                             field='project_id', reason='不能为空', allowed_values=[])
        if purpose == 'edit' and not episode_id:
            raise DramaError('INVALID_ARGUMENT', '修改用途开工需要 episode_id',
                             field='episode_id', reason='不能为空', allowed_values=[])
        if stage not in WORK_STAGES:
            raise DramaError('INVALID_ARGUMENT', '阶段只能是' + '、'.join(WORK_STAGES),
                             field='stage', reason='阶段不在允许范围',
                             allowed_values=list(WORK_STAGES))
        if purpose == 'create' and stage != CREATE_PURPOSE_STAGE:
            raise DramaError('INVALID_ARGUMENT',
                             '新增用途只用于写剧本；改导演设计、分镜或提示词请用修改用途',
                             field='stage', reason='新增用途只支持写剧本',
                             allowed_values=[CREATE_PURPOSE_STAGE])
        project = self._project(db, project_id)
        episode = self._episode(db, episode_id) if episode_id else None
        if episode is not None and episode.parent != project.id:
            raise DramaError('INVALID_ARGUMENT', '该集不属于当前项目',
                             field='episode_id', reason='集与项目不匹配', allowed_values=[])
        scope_episode_id = episode.id if episode is not None else ''
        rules = [{'id': row.id, 'title': row.data.get('title'),
                  'revision': row.data.get('revision') or 1,
                  'body': row.data.get('body') or ''}
                 for row in self._rules_for(db, project.id, stage, '创作前必读')]
        skills = skill_catalog(self.service.db, db, project=project, stage=stage,
                               status='enabled')['skills']
        documents = []
        for row in self.db.list(db, 'drama_document'):
            if row.data.get('project_id') != project.id:
                continue
            if row.status == 'deleted' or not doc_enabled(row.data):
                continue
            if row.data.get('archived'):
                continue
            documents.append(row)
        local_docs = [row for row in documents
                      if scope_episode_id and (row.data.get('episode_id') or '') == scope_episode_id]
        input_document = None
        if stage in STAGE_INPUT_DOCUMENT:
            doc_type, label = STAGE_INPUT_DOCUMENT[stage]
            selected_id = payload.get('document_id')
            candidates = [row for row in local_docs
                          if row.data.get('type') == doc_type
                          and (row.data.get('draft') or '').strip()
                          and (not selected_id or row.id == selected_id)]
            if not candidates:
                raise DramaError('INVALID_ARGUMENT', f'请提供本集已定稿的{label}',
                                 field='document_id')
            if len(candidates) > 1:
                raise DramaError('INVALID_ARGUMENT', f'本集有多份{label}，请指定采用的文档编号',
                                 field='document_id',
                                 allowed_values=[row.id for row in candidates])
            input_document = candidates[0]
        handoff = {}
        if stage == '转分镜':
            director, world = self.drama.require_physical_world_release(db, scope_episode_id)
            handoff = {'director': self.document_summary(director),
                       'physical_world': self.document_summary(world)}
        elif stage == '生图' and input_document is not None:
            self.drama.require_physical_world_release(db, scope_episode_id)
            production = self.drama.production_handoff(input_document)
            handoff = {'storyboard': self.document_summary(input_document),
                       'production_handoff': production}
        elif stage == '物理世界整理' and input_document is not None:
            scripts = [row for row in local_docs if row.data.get('type') == 'script'
                       and (row.data.get('draft') or '').strip()]
            selected_script = payload.get('script_document_id')
            if selected_script:
                scripts = [row for row in scripts if row.id == selected_script]
                if not scripts:
                    raise DramaError('INVALID_ARGUMENT', '剧本不属于本集或没有可读正文')
            if len(scripts) > 1:
                raise DramaError('INVALID_ARGUMENT', '本集有多份剧本，请指定采用的剧本编号',
                                 field='script_document_id', allowed_values=[row.id for row in scripts])
            handoff = {'director': self.document_summary(input_document),
                       'script': self.document_summary(scripts[0]) if scripts else None}
            adoption = {'id': input_document.id,
                        'revision': input_document.data.get('revision') or 1}
            if episode.data.get('physical_world_started') != adoption:
                self.db.change(episode, {**episode.data, 'physical_world_started': adoption,
                                         'physical_world_check': None})
        if stage == '写提示词' and scope_episode_id:
            segment_id = payload.get('segment_id')
            frames = self.drama.list_keyframes(db, scope_episode_id, project.id)
            handoff['confirmed_keyframes'] = [frame for frame in frames
                                              if frame['current'] and frame['status'] == 'confirmed'
                                              and (not segment_id or frame['segment_id'] == segment_id)]
        global_docs = [row for row in documents if not row.data.get('episode_id')]
        order = {'script': 0, 'director_design': 1, 'storyboard': 2}
        ordered_docs = (
            sorted(local_docs, key=lambda row: (order.get(row.data.get('type'), 9), row.created))
            + sorted(global_docs, key=lambda row: (order.get(row.data.get('type'), 9), row.created)))
        index = [{'index': number, 'id': row.id, 'type': row.data.get('type'),
                  'title': row.data.get('title'),
                  'intro': (row.data.get('draft') or '')[:200],
                  'version': row.version,
                  'revision': row.data.get('revision') or 1,
                  'target': (bool(scope_episode_id)
                             and (row.data.get('episode_id') or '') == scope_episode_id
                             and row.data.get('type') == STAGE_DOCUMENT_TYPE.get(stage)),
                  'scope': 'episode' if (row.data.get('episode_id') or '') == scope_episode_id
                           and scope_episode_id else 'project',
                  'episode_id': row.data.get('episode_id') or ''}
                 for number, row in enumerate(ordered_docs, start=1)]
        stage_type = STAGE_DOCUMENT_TYPE.get(stage)
        other_episodes = []
        if stage_type:
            for row in documents:
                if row.data.get('type') != stage_type:
                    continue
                if scope_episode_id and (row.data.get('episode_id') or '') == scope_episode_id:
                    continue
                owner = db.get(Entity, row.data.get('episode_id'))
                if owner is None:
                    continue
                other_episodes.append({'episode_no': owner.data.get('no'),
                                       'type': stage_type, 'document_id': row.id,
                                       'title': row.data.get('title')})
            other_episodes.sort(key=lambda item: item.get('episode_no') or 0)
        document_ids = [row.id for row in ordered_docs]
        target = next((item for item in index if item['target']), None)
        writable = self.writable_episodes(db, project.id) if purpose == 'create' else []
        existing = self._reusable_stage_credential(db, project.id, scope_episode_id, stage,
                                                   purpose)
        if existing is not None:
            # 同一用途+项目+集+阶段只保留一个凭证：重复开工复用，清单变化时更新文档编号。
            token = existing.data.get('token')
            expires = float(existing.data.get('expires_at') or 0)
            if list(existing.data.get('document_ids') or []) != document_ids:
                self.db.change(existing, {**existing.data, 'document_ids': document_ids})
        else:
            token, expires = issue_stage_credential(
                self.service.db, db, project.id, scope_episode_id, stage, document_ids,
                purpose)
        profile_id = payload.get('workflow_profile_id')
        if not profile_id and stage in ('生图', '写提示词'):
            profiles = alive(self.db.list(db, 'drama_workflow_profile'))
            if len(profiles) == 1:
                profile_id = profiles[0].id
        maximum = self.drama.segment_max_seconds(db, profile_id, required=True)
        hard_rules = self._hard_rules(project, stage, maximum)
        reference_options = self.reference_options(db, project.id)
        workflow = self._stage_workflow(stage, token, scope_episode_id, target,
                                        len(reference_options),
                                        purpose=purpose, writable=writable,
                                        hard_note=hard_rules['text'],
                                        input_document_id=input_document.id if input_document else '')
        if stage == '物理世界整理' and handoff.get('script'):
            workflow.insert(2, {'purpose': '读取采用剧本的结束状态与后续接续',
                                'tool': 'query_drama', 'action': 'detail',
                                'params': {'resource': 'document', 'document_id': handoff['script']['id'],
                                           'include_body': True}})
        if stage == '转分镜' and handoff.get('physical_world'):
            workflow[:0] = [{'purpose': label, 'tool': 'query_drama', 'action': 'detail',
                             'params': {'resource': 'document', 'document_id': handoff[key]['id'],
                                        'include_body': True}}
                            for key, label in (('director', '读取采用导演稿'),
                                               ('physical_world', '读取已通过的物理世界整理结果'))]
        for number, step in enumerate(workflow, start=1):
            step['step'] = number
        segments = (len(self.drama.segment_rows(db, scope_episode_id))
                    if scope_episode_id else 0)
        return {
            'credential': token,
            'expires_at': time.strftime('%Y-%m-%dT%H:%M:%S+08:00', time.localtime(expires)),
            'purpose': purpose,
            'purpose_label': STAGE_PURPOSES[purpose],
            'project': self.project_summary(db, project),
            'episode': self.episode_summary(db, episode) if episode is not None else {},
            'stage': stage,
            'rules': rules,
            'required_reading': self._required_reading_note(rules),
            'hard_rules': hard_rules,
            'production_handoff': handoff,
            'workflow_profile_id': profile_id or '',
            'skills': skills,
            'documents': index,
            'reference_options': reference_options,
            'writable_episodes': writable,
            'other_episodes': other_episodes,
            'structure': {'segments': segments, 'documents': len(documents),
                          'assets': len([row for row in self.db.list(db, 'drama_asset', project.id)
                                         if row.status != 'deleted'])},
            'workflow': workflow,
            'next_action': ('按 workflow 读取本集采用稿和所需资料，再登记本阶段产物。'
                            if input_document else self._next_action(purpose, hard_rules['text'])),
        }

    @staticmethod
    def _with_format(data):
        """项目写入结果补上画面比例与像素，便于调用方直接核对硬规则。"""
        if not isinstance(data, dict):
            return data
        fmt = data.get('format') or '横屏'
        aspect = DEFAULT_ASPECT.get(fmt, '16:9')
        return {**data, 'aspect': aspect,
                'resolution': ASPECT_PIXELS.get(aspect, {}).copy()}

    @staticmethod
    def _hard_rules(project, stage, maximum=SEGMENT_MAX_SECONDS):
        """本阶段不可协商的硬规则：分镜段时长上限与画面分辨率，写提示词阶段同时下发。"""
        wanted = STAGE_HARD_RULES.get(stage)
        if not wanted:
            return {'rules': [], 'text': '本阶段没有额外的硬性参数限制。'}
        fmt = project.data.get('format') or '横屏'
        aspect = DEFAULT_ASPECT.get(fmt, '16:9')
        pixels = ASPECT_PIXELS.get(aspect, {'width': 1920, 'height': 1080})
        rules = []
        if '分镜段时长' in wanted:
            rules.append({
                'key': 'segment_max_seconds',
                'title': '分镜段最高时长',
                'value': maximum,
                'unit': '秒',
                'text': '每一段最长 %d 秒，最短 %d 秒，按整数秒；超过 %d 秒必须拆段。'
                        % (maximum, SEGMENT_MIN_SECONDS, maximum),
            })
        if '分辨率' in wanted:
            rules.append({
                'key': 'resolution',
                'title': '画面分辨率',
                'value': aspect,
                'width': pixels['width'],
                'height': pixels['height'],
                'text': '%s %d×%d（%s），不得改用其他比例或像素。'
                        % (fmt, pixels['width'], pixels['height'], aspect),
            })
        return {'rules': rules,
                'text': '；'.join(item['text'].rstrip('。') for item in rules)
                        + '。这些是硬性限制，不能自行放宽。'}

    @staticmethod
    def _required_reading_note(rules):
        """开工说明必读口径：规则必须全文读完，项目必读文档至少读一部分。"""
        return {
            'rules_full_read': True,
            'rules': [{'id': row['id'], 'title': row['title'], 'revision': row['revision'],
                       'lines': len(str(row.get('body') or '').split('\n'))}
                      for row in rules],
            'text': ('上列 %d 份必读规则必须全文读完：只读几行、只抓关键词或只看开头都不算；'
                     '平台按读过的行累计，覆盖全文后才能上传正文。项目必读文档至少要读过一部分。'
                     % len(rules)),
        }

    @staticmethod
    def _next_action(purpose, hard_text=''):
        head = ('按 workflow 顺序执行：本项目里没有导演设计稿的集都可以写剧本，'
                '新集用 create_episode 建，再建剧本空壳并整篇上传；上传和提审都带本凭证。'
                if purpose == 'create'
                else '按 workflow 的顺序执行；上传正文和提交审核都带本凭证。')
        return head + ('硬规则：' + hard_text if hard_text else '')

    def _stage_workflow(self, stage, token, episode_id, target, option_count,
                        purpose='edit', writable=None, hard_note='', input_document_id=''):
        """开工随附的标准工作流：每一步用哪个工具、哪个动作、传什么参数，避免 Agent 自行猜测。"""
        skill_step = {
            'step': 1, 'purpose': '需要的技能正文',
            'tool': 'skill', 'action': 'detail',
            'params': {'skill_id': '<技能清单里的编号>'},
            'note': '技能清单只有名称和说明；需要方法时再读正文，不需要就跳过，读取不需要凭证。'}
        if input_document_id:
            steps = [
                skill_step,
                {'step': 2, 'purpose': '读取本集采用稿',
                 'tool': 'query_drama', 'action': 'detail',
                 'params': {'resource': 'document', 'document_id': input_document_id,
                            'include_body': True}},
                {'step': 3, 'purpose': '查本项目已有素材',
                 'tool': 'query_drama', 'action': 'list',
                 'params': {'resource': 'asset'},
                 'note': '传开工返回的项目编号，按本集和镜头取相关资料。'},
            ]
            if stage == '物理世界整理':
                return [*steps, {'step': 4, 'purpose': '整理并登记本集资产',
                                 'note': '按本阶段规则检查并写回资产记录，以 save_physical_world_check 登记实际采用稿和逐项检查。全部通过后交转分镜。'}]
            return [*steps,
                    {'step': 4, 'purpose': '查本集已有的场和分镜段',
                     'tool': 'query_drama', 'action': 'list',
                     'params': {'resource': 'scene', 'episode_id': episode_id},
                     'note': '再用 resource=segment 查询已有分镜段，按采用稿复用或补齐。'},
                    {'step': 5, 'purpose': '按采用稿登记场、段和生图需求',
                     'note': '使用 create_scene、create_segments 及已有更新动作，'
                             '登记原镜号与镜内覆盖，再按镜头与帧序登记需求。已有场和段直接复用；用 publish_keyframe 交正式成品。'}]
        if purpose == 'create':
            new_episode = {
                'step': 3, 'purpose': '给新集建剧本空壳',
                'tool': 'write_drama', 'action': 'create_document',
                'params': {'episode_id': '<新集或 writable_episodes 里的集编号>',
                           'scope': 'episode', 'type': 'script', 'title': '<第N集剧本>'},
                'note': '新集先用 create_episode 建，再建剧本空壳；已有剧本的集直接进入上传。'}
            return [skill_step,
                    {'step': 2, 'purpose': '先读必读规则和要参考的文档',
                     'tool': 'query_drama', 'action': 'detail',
                     'params': {'resource': 'knowledge_item', 'knowledge_id': '<规则编号>',
                                'include_body': True},
                     'note': '必读规则必须全文读完；项目必读文档至少读一部分，才能上传。'},
                    new_episode,
                    {'step': 4, 'purpose': '整篇上传某一集的剧本',
                     'tool': 'write_drama', 'action': 'upload_document',
                     'params': {'document_id': '<该集剧本编号>',
                                'file_path': '<本机 .md 或 .txt 路径>',
                                'expected_version': '<建档或详情返回的版本号>',
                                'expected_revision': '<建档或详情返回的修订号>',
                                'credential': token,
                                'used_documents': '<本次借鉴的清单序号或文档编号数组>'},
                     'note': '同一凭证可以逐集上传；借鉴了哪些文档就按清单序号填，也可以直接填文档编号，没有借鉴填 []。'},
                    {'step': 5, 'purpose': '逐集提交剧本阶段审核',
                     'tool': 'write_drama', 'action': 'submit_stage_review',
                     'params': {'document_id': '<该集剧本编号>', 'stage': '写剧本',
                                'credential': token},
                     'note': '改稿和提审都用同一凭证，直到 12 小时过期再重新开工。'}]
        if stage == '写提示词':
            return [skill_step,
                    {'step': 2, 'purpose': '查本集分镜段和已有提示词',
                     'tool': 'query_drama', 'action': 'list',
                     'params': {'resource': 'segment', 'episode_id': episode_id},
                     'note': '需要提示词正文时再用 detail，resource=prompt，prompt_id 传编号，include_body=true。'},
                    {'step': 3, 'purpose': '没有提示词时先建空壳',
                     'tool': 'write_drama', 'action': 'create_prompts',
                     'params': {'segment_id': '<分镜段编号>', 'prompts': [{'pid': 'A'}]},
                     'note': '只建空壳，正文随后整篇上传；已有提示词直接用。'},
                    {'step': 4, 'purpose': '整篇上传提示词正文',
                     'tool': 'write_drama', 'action': 'upload_document',
                     'params': {'prompt_id': '<提示词编号>',
                                'file_path': '<本机 .md 或 .txt 路径>',
                                'expected_version': '<建档或详情返回的版本号>',
                                'expected_revision': '<建档或详情返回的修订号>',
                                'credential': token,
                                'used_documents': '<本次借鉴的清单序号数组>'},
                     'note': ('正文只能整篇覆盖；借鉴了哪些文档就填对应序号，没有借鉴填 []。'
                              + hard_note)},
                    {'step': 5, 'purpose': '需要审核时提交',
                     'tool': 'write_drama', 'action': 'submit_stage_review',
                     'params': {'prompt_id': '<提示词编号>', 'stage': stage,
                                'credential': token},
                     'note': '上传默认只保存；要审核再显式提交，修改后整篇重传仍用同一凭证。'}]
        if target is not None:
            upload = {'document_id': target['id'],
                      'file_path': '<本机 .md 或 .txt 路径>',
                      'expected_version': target['version'],
                      'expected_revision': target['revision'],
                      'credential': token,
                      'used_documents': '<本次借鉴的清单序号数组>'}
            prepare_step = {
                'step': 3, 'purpose': '确认本阶段目标文档',
                'tool': 'query_drama', 'action': 'detail',
                'params': {'resource': 'document', 'document_id': target['id']},
                'note': '清单里 target=true 的文档已存在，直接进入上传；需要正文时加 include_body=true。'}
        else:
            upload = {'document_id': '<建档返回的文档编号>',
                      'file_path': '<本机 .md 或 .txt 路径>',
                      'expected_version': '<建档返回的版本号>',
                      'expected_revision': '<建档返回的修订号>',
                      'credential': token,
                      'used_documents': '<本次借鉴的清单序号数组>'}
            prepare_step = {
                'step': 3, 'purpose': '还没有本阶段目标文档时先建空壳',
                'tool': 'write_drama', 'action': 'create_document',
                'params': {'episode_id': episode_id, 'scope': 'episode',
                           'type': STAGE_DOCUMENT_TYPE.get(stage, '<文档类型>'),
                           'title': '<标题>'},
                'note': '只建空壳，正文随后整篇上传；建完记下返回的版本号和修订号。'}
        review = {'document_id': upload['document_id'],
                  'stage': stage, 'credential': token}
        return [skill_step,
                {'step': 2, 'purpose': '需要的文档正文',
                 'tool': 'query_drama', 'action': 'detail',
                 'params': {'resource': 'document', 'document_id': '<文档清单或 other_episodes 里的编号>',
                            'include_body': True},
                 'note': '先用本页文档清单判断读哪份；其他集文档用 other_episodes 的编号直接读，不要整集拉取。读取不需要凭证。'},
                prepare_step,
                {'step': 4, 'purpose': '整篇上传本阶段正文',
                 'tool': 'write_drama', 'action': 'upload_document',
                 'params': upload,
                 'note': ('正文只能整篇覆盖；借鉴了哪些文档就按可参考清单序号填写%s，没有借鉴填 []；'
                          '先写成本机 .md 或 .txt 再上传。%s'
                          % (('（1—%d）' % option_count) if option_count else '（清单为空，暂无可填）',
                             hard_note))},
                {'step': 5, 'purpose': '需要审核时提交',
                 'tool': 'write_drama', 'action': 'submit_stage_review',
                 'params': review,
                 'note': '上传默认只保存；要审核再显式提交，修改后整篇重传仍用同一凭证。'}]

    def _delivery_check(self, db, data, task, project_id):
        """保存版本后按内容密钥决定是否再次发送交付前检查文档。"""
        rules = self._rules_for(db, project_id, task, '交付前检查')
        if not rules:
            return None
        document_id = data.get('id')
        draft = data.get('draft') or ''
        key = hashlib.sha256((document_id + '\n' + draft).encode('utf-8')).hexdigest()
        titles = [row.data.get('title') or row.id for row in rules]
        state_id = 'delivery-' + document_id
        state = db.get(Entity, state_id)
        current = dict(state.data) if state is not None else {}
        started = float(current.get('window_start') or 0)
        if not started or now() - started > DELIVERY_WINDOW:
            current = {'window_start': now(), 'count': 0, 'key': ''}
        count = int(current.get('count') or 0)
        if current.get('key') == key and count:
            return {'required': True, 'full': False, 'key': key, 'count': count,
                    'rule_titles': titles,
                    'message': '已保存。请按之前提供的《' + '、'.join(titles) + '》继续检查。'}
        if count >= DELIVERY_LIMIT:
            return {'required': True, 'suppressed': True, 'key': key, 'count': count,
                    'rule_titles': titles,
                    'message': '已保存。交付前检查提醒已达到 ' + str(DELIVERY_LIMIT)
                               + ' 次上限，本次不再重复提醒。'}
        current.update({'key': key, 'count': count + 1, 'updated': now(),
                        'rule_ids': [row.id for row in rules]})
        if state is None:
            self.db.add(db, 'drama_delivery_check', current, 'active',
                        parent=document_id, id=state_id)
        else:
            Database.change(state, current)
        return {'required': True, 'full': True, 'key': key, 'count': count + 1,
                'rule_titles': titles,
                'rules': [{'id': row.id, 'title': row.data.get('title') or row.id,
                           'body': row.data.get('body') or ''} for row in rules],
                'message': '已保存。按用户要求，请按以下交付前检查文档逐项检查。'}

    @staticmethod
    def _compact_document(data, delivery=None, changed=None):
        """写操作只回成功摘要，不回整篇正文，避免重复占用上下文。"""
        draft = data.get('draft') or ''
        result = {'id': data.get('id'), 'type': data.get('type'), 'title': data.get('title'),
                  'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
                  **document_scope_view(data), **enabled_view(data),
                  'revision': data.get('revision', 1),
                  'version_no': data.get('version_no', 0), 'version': data.get('version'),
                  'status': data.get('status'), 'chars': len(draft),
                  'lines': len(draft.split('\n')) if draft else 0,
                  'content_sha256': hashlib.sha256(draft.encode('utf-8')).hexdigest()}
        if changed is not None:
            result['changed_lines'] = changed
        if delivery is not None:
            result['delivery_check'] = delivery
        return result

    @staticmethod
    def _upload_summary(resource, data, text, meta, delivery=None):
        """整篇上传只回摘要和本次生成的历史版本号，不回传正文或历史正文。"""
        title = data.get('title') or data.get('pid')
        result = {'id': data.get('id'), 'resource': resource, 'title': title,
                  'revision': data.get('revision'),
                  'previous_revision': (data.get('revision') or 1) - 1,
                  'version': data.get('version'),
                  'version_no': data.get('version_no', 0),
                  **(enabled_view(data) if resource == 'document' else {}),
                  'chars': len(text), 'lines': len(text.split('\n')),
                  'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                  'encoding': meta['encoding'], 'bytes': meta['bytes'],
                  'file_name': meta['name']}
        if delivery is not None:
            result['delivery_check'] = delivery
        return result

    def _upload_preview(self, db, resource, row, text, meta, force=False):
        """dry_run：只校验版本、分镜稿同步和文件格式，不写库。"""
        data = row.data
        if resource == 'document' and data.get('type') == 'storyboard' and not force:
            stored = data.get('segment_snapshot')
            current = self.drama._segment_snapshot(db, data.get('episode_id'))
            if stored is not None and not self.drama._same_snapshot(stored, current):
                raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                 '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409)
        versions = data.get('versions') or []
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        return {'id': row.id, 'resource': resource,
                'title': data.get('title') or data.get('pid'),
                'revision': data.get('revision', 1) + 1,
                'previous_revision': data.get('revision', 1),
                'version': row.version,
                'version_no': number,
                'chars': len(text), 'lines': len(text.split('\n')),
                'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                'encoding': meta['encoding'], 'bytes': meta['bytes'],
                'file_name': meta['name'], 'dry_run': True}

    def _warn_assets(self, db, data):
        """提示词引用还没有文件的素材时附加 warning，不阻断写入。"""
        ids = set(data.get('refs') or []) | set((data.get('slots') or {}).values())
        warnings = []
        for asset_id in ids:
            asset = db.get(Entity, asset_id)
            if asset is None or asset.kind != 'drama_asset':
                continue
            if asset.status == 'pending' or not (
                    asset.data.get('media_key') or asset.data.get('media_id')):
                warnings.append({'code': 'ASSET_WITHOUT_FILE', 'asset_id': asset_id,
                                 'field': 'refs', 'reason': '素材还没有文件',
                                 'allowed_values': []})
        return {**data, 'warnings': warnings} if warnings else data

    def _upload(self, db, payload, value, task, project_id):
        """读取本机 .md 整篇替换文档、提示词或知识条目，旧内容进历史版本。"""
        issues = upload_argument_issues(value)
        if issues:
            first = issues[0]
            message = first['reason'] if len(issues) == 1 else (
                '上传参数有 %d 处需要修正：' % len(issues)
                + '；'.join(item['reason'] for item in issues))
            raise DramaError('INVALID_ARGUMENT', message, field=first['field'],
                             reason=first['reason'], extra={'errors': issues})
        self._require_stage_credential(db, 'upload_document', value, payload)
        self._require_reading(db, value, payload)
        if value.get('document_id') or value.get('prompt_id'):
            self._require_reference_declaration(db, value, payload)
        targets = [key for key in UPLOAD_TARGETS if value.get(key)]
        meta = read_text_file(value.get('file_path'))
        text = meta['text']
        version = value.get('version')
        if version is None:
            version = value.get('expected_version')
        revision = value.get('revision')
        if revision is None:
            revision = value.get('expected_revision')
        normalized = {**value, 'version': version, 'revision': revision}
        dry = bool(payload.get('dry_run'))
        target = targets[0]

        if target == 'document_id':
            row = self._document(db, value.get('document_id'))
            self.drama._check_version(row, normalized)
            self.drama._check_revision(row, normalized)
            if dry:
                return self._upload_preview(db, 'document', row, text, meta,
                                            bool(value.get('force')))
            data = self.drama.upload_document(db, row.id, normalized, text)
            delivery = (self._delivery_check(db, data, task, project_id)
                        if task and project_id else None)
            return self._upload_summary('document', data, text, meta, delivery)

        if target == 'prompt_id':
            row = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
            if row.status == 'deleted':
                raise DramaError('NOT_FOUND', '提示词已删除', 404)
            self.drama._check_version(row, normalized)
            self.drama._check_revision(row, normalized)
            if dry:
                return self._upload_preview(db, 'prompt', row, text, meta)
            data = self.drama.upload_prompt(db, row.id, normalized, text)
            return self._upload_summary('prompt', data, text, meta)

        row = self.drama._row(db, value.get('knowledge_id'), 'drama_knowledge_item')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        self.drama._check_version(row, normalized)
        self.drama._check_revision(row, normalized)
        if row.data.get('kind') == 'rule':
            resource = 'knowledge_item'
        elif 'segments' in row.data:
            resource = 'reference_episode'
        else:
            resource = 'reference_summary'
        if dry:
            return self._upload_preview(db, resource, row, text, meta)
        data = self.drama.upload_knowledge(db, row.id, normalized, text)
        return self._upload_summary(resource, data, text, meta)

    # ---------------------------------------------------------------- write
    def _delete_many(self, ids, field, handler, skip_codes=()):
        """批量删除：逐条执行，单条失败不影响其他项；只有删除支持批量。"""
        if not isinstance(ids, list) or not ids:
            raise DramaError('INVALID_ARGUMENT', field + ' 必须是非空数组',
                             field=field, reason='必须是非空数组', allowed_values=[])
        if len(ids) > MAX_BATCH_DELETE:
            raise DramaError('INVALID_ARGUMENT',
                             field + ' 一次最多 %d 条' % MAX_BATCH_DELETE,
                             field=field, reason='一次最多 %d 条' % MAX_BATCH_DELETE,
                             allowed_values=[])
        deleted, skipped, failed = [], [], []
        seen = set()
        for item in ids:
            if not isinstance(item, str) or not item.strip():
                raise DramaError('INVALID_ARGUMENT', field + ' 必须是字符串数组',
                                 field=field, reason='必须是字符串数组', allowed_values=[])
            if item in seen:
                continue
            seen.add(item)
            try:
                handler(item)
            except DramaError as exc:
                entry = {'id': item, 'code': exc.code, 'message': exc.message}
                (skipped if exc.code in skip_codes else failed).append(entry)
            else:
                deleted.append(item)
        return {'deleted': deleted, 'skipped': skipped, 'failed': failed,
                'count': len(deleted)}

    def _stage_of_document(self, db, document_id, fallback=''):
        """按文档类型判断所属创作阶段；非四阶段文档返回 fallback。"""
        row = self._document(db, document_id)
        stage = {'script': '写剧本', 'director_design': '导演设计',
                 'storyboard': '转分镜'}.get(row.data.get('type'))
        return (stage or fallback), row

    def _document_project(self, db, row):
        """文档所属项目：集内文档按所属集反查，项目全局文档直接取项目编号。"""
        project_id = row.data.get('project_id')
        if project_id:
            return project_id
        episode = db.get(Entity, row.data.get('episode_id'))
        return episode.parent if episode is not None else ''

    def _credential_target(self, db, action, value):
        """返回 (project_id, episode_id, stage)；目标不属四阶段创作时返回 None。"""
        if action == 'upload_document':
            if value.get('document_id'):
                stage, row = self._stage_of_document(db, value.get('document_id'))
                if not stage:
                    return None
                return (self._document_project(db, row),
                        row.data.get('episode_id') or '', stage)
            if value.get('prompt_id'):
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                segment = self._segment(db, prompt.parent)
                episode = self._episode(db, segment.parent)
                return episode.parent, episode.id, '写提示词'
            return None
        if action == 'submit_stage_review':
            stage = str(value.get('stage') or '')
            project_id = value.get('project_id')
            episode_id = value.get('episode_id') or ''
            if value.get('document_id'):
                stage, row = self._stage_of_document(db, value.get('document_id'), stage)
                project_id = self._document_project(db, row)
                episode_id = row.data.get('episode_id') or episode_id
            elif value.get('prompt_id'):
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                segment = self._segment(db, prompt.parent)
                episode = self._episode(db, segment.parent)
                project_id = episode.parent
                episode_id = episode.id
                stage = stage or '写提示词'
            if not stage:
                return None
            return project_id, episode_id, stage
        return None

    def _require_stage_credential(self, db, action, value, payload):
        """上传四阶段正文和阶段提审必须带开工凭证。

        修改用途凭证要求项目、集、阶段三项一致；新增用途凭证只要求项目一致、阶段为写剧本，
        且目标集还没有导演设计稿。
        """
        target = self._credential_target(db, action, value)
        if target is None:
            return None
        project_id, episode_id, stage = target
        how = ('调用 query_drama 的 prepare 动作，传 project_id、episode_id 和 stage（写新集时'
               '再加 purpose=create），取返回的 credential 放请求顶层')
        token = str(payload.get('credential') or '').strip()
        if not token:
            raise DramaError('STAGE_CREDENTIAL_REQUIRED',
                             '请先开工取得阶段凭证，再上传正文或提交审核',
                             extra={'how': how})
        row = load_stage_credential(self.service.db, db, token)
        if stage == '转分镜' and row is not None:
            self.drama.require_physical_world_release(db, episode_id)
        if row is None:
            raise DramaError('STAGE_CREDENTIAL_REQUIRED', '阶段凭证不存在，请重新开工',
                             extra={'how': how})
        if float(row.data.get('expires_at') or 0) <= now():
            raise DramaError('STAGE_CREDENTIAL_EXPIRED', '阶段凭证已过期，请重新开工',
                             extra={'how': how})
        data = row.data or {}
        purpose = data.get('purpose') or 'edit'
        if (data.get('project_id') or '') != (project_id or ''):
            raise DramaError('STAGE_CREDENTIAL_MISMATCH', '阶段凭证与项目不匹配',
                             extra={'field': 'project_id',
                                    'credential': data.get('project_id') or '',
                                    'request': project_id or ''})
        if purpose == 'create':
            if (data.get('stage') or '') != CREATE_PURPOSE_STAGE or stage != CREATE_PURPOSE_STAGE:
                raise DramaError('STAGE_CREDENTIAL_MISMATCH',
                                 '新增用途的阶段凭证只能用于写剧本',
                                 extra={'field': 'stage', 'credential': data.get('stage') or '',
                                        'request': stage})
            if not episode_id:
                raise DramaError('STAGE_CREDENTIAL_MISMATCH',
                                 '新增用途只能针对某一集的剧本，无法用于项目全局文档',
                                 extra={'field': 'episode_id', 'credential': '',
                                        'request': ''})
            if self._episode_has_downstream(db, episode_id):
                raise DramaError(
                    'STAGE_CREDENTIAL_MISMATCH',
                    '该集已经开始导演设计，新增用途的凭证不能继续改它；请改用修改用途开工',
                    extra={'field': 'episode_id', 'credential': '', 'request': episode_id,
                           'how': '用 query_drama 的 prepare 传该集 episode_id、stage=写剧本，'
                                  'purpose 省略或填 edit'})
            return row
        labels = {'episode_id': '集', 'stage': '阶段'}
        for key, actual in (('episode_id', episode_id), ('stage', stage)):
            if (data.get(key) or '') != (actual or ''):
                raise DramaError('STAGE_CREDENTIAL_MISMATCH',
                                 '阶段凭证与%s不匹配' % labels[key],
                                 extra={'field': key,
                                        'credential': data.get(key) or '',
                                        'request': actual or ''})
        return row

    def reference_options(self, db, project_id):
        """可参考清单：本项目读过的技能，以及没被删除、仍启用的文档；序号即填写用的序号。

        必读规则不列进来：规则由平台在开工时发放并单独核对，不是可声明的参考文档。
        """
        options = []
        for row in self.sources.project_read_records(db, project_id):
            resource_type = row['resource_type']
            if resource_type not in ('document', 'knowledge_item', 'asset_profile'):
                continue
            target = db.get(Entity, row['resource_id'])
            if target is None or target.status in ('deleted', 'archived'):
                continue
            if resource_type == 'document':
                if (target.data or {}).get('archived') or not doc_enabled(target.data):
                    continue
                if doc_scope(target.data) != 'project':
                    episode = db.get(Entity, (target.data or {}).get('episode_id'))
                    if episode is None or episode.status == 'deleted':
                        continue
                item = {'kind': 'document', 'type': target.data.get('type') or '',
                        'episode_id': (target.data or {}).get('episode_id') or ''}
            elif resource_type == 'asset_profile':
                if target.kind != ASSET_PROFILE_KIND or target.status != 'active' or target.parent != project_id:
                    continue
                item = {'kind': 'asset', 'type': target.data['type'], 'episode_id': ''}
            else:
                # 只列技能：技能可按编号声明，规则不进入可参考清单。
                if (target.data or {}).get('type') != 'skill':
                    continue
                if not rule_enabled(target.data):
                    continue
                item = {'kind': 'skill', 'type': '技能', 'episode_id': ''}
            episode_no = None
            if item['kind'] == 'document' and item.get('episode_id'):
                episode = db.get(Entity, item['episode_id'])
                episode_no = episode.data.get('no') if episode is not None else None
            options.append({'index': len(options) + 1, 'id': row['resource_id'],
                            'title': row['title'] or target.data.get('title') or '',
                            'kind': item['kind'], 'doc_type': item['type'],
                            'episode_no': episode_no,
                            **({'asset_reads': row.get('asset_reads') or {}} if item['kind'] == 'asset' else {}),
                            'lines_read': row['lines_read'],
                            'lines_total': row['lines_total'],
                            'full_read': row['full_read']})
        return options

    def _resolve_used_documents(self, db, value, payload):
        """把参考资料声明还原成编号：每项可以是序号、编号，也可以是带说明的对象。

        对象形如 {"id": 序号或编号, "note": 这份资料借鉴了什么}；说明会保存下来，
        提交审核时随声明一并交给审核员。
        """
        raw = value.get('used_documents')
        if not isinstance(raw, list) or not raw:
            return
        ordered = []
        credential = load_stage_credential(self.service.db, db, payload.get('credential'))
        project_id = value.get('project_id') or ''
        if credential is not None:
            ordered = list(credential.data.get('document_ids') or [])
            project_id = project_id or credential.data.get('project_id') or ''
        read_ids = ([item['id'] for item in self.reference_options(db, project_id)]
                    if project_id else [])
        if not ordered and not read_ids:
            return
        resolved = []
        target_id = value.get('document_id') or ''
        # 序号统一按「开工时给的可参考清单」（本项目真正读过的技能与文档）解释；
        # 清单里没有、又只给了编号的旧调用，按开工文档清单兜底，避免误存目标稿本身。
        read_ids = [item_id for item_id in read_ids if item_id != target_id]
        legacy = [item_id for item_id in ordered if item_id != target_id]

        def pick_one(item):
            if isinstance(item, dict):
                note = str(item.get('note') or item.get('usage') or '').strip()
                key = item.get('id', item.get('document_id'))
                state_ids = {'state_ids': item['state_ids']} if 'state_ids' in item else {}
            else:
                note, key = '', item
                state_ids = {}
            if isinstance(key, bool):
                return key
            if isinstance(key, int) or (isinstance(key, str) and key.strip().isdigit()):
                number = int(key)
                picked = ''
                if 1 <= number <= len(read_ids):
                    picked = read_ids[number - 1]
                elif 1 <= number <= len(legacy):
                    picked = legacy[number - 1]
                if not picked:
                    raise DramaError(
                        'INVALID_REFERENCE_DOCUMENT',
                        '参考资料序号超出可选范围，可选 1—%d'
                        % max(len(read_ids), len(legacy)),
                        field='used_documents',
                        extra={'allowed': self._document_options(
                            db, read_ids or legacy)})
                return {'id': picked, 'note': note, **state_ids} if note or state_ids else picked
            text = str(key or '').strip()
            # 直接给编号时同样只接受可声明的资料：规则与技能编号混用时给出明确原因。
            picked = self._declarable_target(db, text)
            if picked is None:
                raise DramaError(
                    'INVALID_REFERENCE_DOCUMENT',
                    '这份资料不能作为参考文档声明：%s；可参考清单只列读过的技能和文档' % text,
                    field='used_documents', extra={'document_id': text})
            return {'id': picked, 'note': note, **state_ids} if note or state_ids else picked

        for item in raw:
            resolved.append(pick_one(item))
        value['used_documents'] = resolved

    @staticmethod
    def _declarable_target(db, resource_id):
        """直接给编号时必须指向可声明的资料：普通文档，或技能条目；规则与技能以外返回 None。"""
        row = db.get(Entity, str(resource_id or ''))
        if row is None:
            return None
        if row.kind == 'drama_document':
            return row.id if row.status != 'deleted' else None
        if row.kind == ASSET_PROFILE_KIND:
            return row.id if row.status == 'active' else None
        if row.kind == 'drama_knowledge_item' and (row.data or {}).get('type') == 'skill':
            return row.id if row.status != 'deleted' else None
        return None

    def _document_options(self, db, document_ids):
        options = []
        for number, document_id in enumerate(document_ids, start=1):
            row = db.get(Entity, document_id)
            options.append({'index': number, 'id': document_id,
                            'type': row.data.get('type') if row is not None else '',
                            'title': row.data.get('title') if row is not None else ''})
        return options

    def _require_reference_declaration(self, db, value, payload):
        """四阶段正文上传必须回答借鉴了哪些文档；显式空数组表示没有借鉴。"""
        credential = load_stage_credential(self.service.db, db, payload.get('credential'))
        if credential is None:
            return
        if 'used_documents' in value:
            return
        ordered = list(credential.data.get('document_ids') or [])
        asset_ids = [item['id'] for item in self.reference_options(db, credential.data['project_id'])
                     if item['kind'] == 'asset']
        if value.get('prompt_id') and not asset_ids:
            return
        ordered = list(dict.fromkeys([*ordered, *asset_ids]))
        if not ordered:
            return
        raise DramaError('REFERENCE_DECLARATION_REQUIRED',
                         '请先声明本次借鉴了哪些文档，再上传；没有借鉴请传空数组',
                         field='used_documents',
                         extra={'items': self._document_options(db, ordered)})

    def _require_reading(self, db, value, payload):
        """上传四阶段正文前核对阅读：必读规则必须全文读完，项目必读文档至少读一部分。"""
        credential = load_stage_credential(self.service.db, db, payload.get('credential'))
        if credential is None:
            return
        stage = str(value.get('stage') or '') or credential.data.get('stage') or ''
        project_id = (value.get('project_id') or credential.data.get('project_id') or '')
        if not project_id:
            return
        reads = {row['resource_id']: row
                 for row in self.sources.project_read_records(db, project_id)}
        tasks = []
        missing = []
        project = self._project(db, project_id)
        for rule in self._rules_for(db, project_id, stage, '创作前必读'):
            body = str(rule.data.get('body') or '')
            total = len(body.split('\n')) if body else 0
            read = reads.get(rule.id)
            covered = self._covered_lines(read, rule.data.get('revision') or 1)
            if read is None or covered < total:
                tasks.append({'kind': 'rule', 'id': rule.id,
                              'title': rule.data.get('title') or rule.id,
                              'lines_read': covered, 'lines_total': total,
                              'how': 'query_drama 传 resource=knowledge_item、knowledge_id，'
                                     '分段读完全文'})
                missing.append('必读规则《%s》未读完全文（已读 %d/%d 行）'
                               % (rule.data.get('title') or rule.id, covered, total))
        for row in self.db.list(db, 'drama_document'):
            data = row.data or {}
            if data.get('project_id') != project.id or row.status in ('deleted', 'archived'):
                continue
            if data.get('archived') or not doc_enabled(data) or doc_scope(data) != 'project':
                continue
            if not data.get('required_reading'):
                continue
            applies = data.get('applies_to') or []
            if applies and stage not in applies:
                continue
            if row.id in reads and reads[row.id]['lines_read'] > 0:
                continue
            tasks.append({'kind': 'document', 'id': row.id,
                          'title': data.get('title') or row.id,
                          'lines_read': 0, 'lines_total': 0,
                          'how': 'query_drama 传 resource=document、document_id，'
                                 '或用 grep 按行读取'})
            missing.append('必读文档《%s》没有读过' % (data.get('title') or row.id))
        if not tasks:
            return
        raise DramaError(
            'READING_REQUIRED',
            '请先按开工清单读完全部必读规则（必读文档至少读一部分），再上传正文；'
            + '；'.join(missing[:5]),
            field='credential',
            extra={'tasks': tasks, 'missing': missing,
                   'note': '只读几行、只抓关键词或只看开头都不算读完必读规则。'})

    @staticmethod
    def _covered_lines(read, revision):
        """按本次修订统计已覆盖行数；读的是旧修订不计入。"""
        if not read or not read.get('full_read'):
            if read and int(read.get('revision') or 0) != int(revision or 0) and read.get('ranges'):
                return 0
        if not read:
            return 0
        covered = set()
        for item in read.get('ranges') or []:
            start = int(item.get('start') or 0)
            end = int(item.get('end') or 0)
            if start and end >= start:
                covered.update(range(max(1, start), end + 1))
        return len(covered)

    def write(self, db, payload):
        action = payload.get('action')
        value = _merged(payload)
        if action in DOCUMENT_ACTIONS and value.get('id'):
            value.setdefault('document_id', value['id'])
        self._require_upload_only(db, action, value)
        if action in ('upload_document', 'submit_stage_review'):
            target = self._credential_target(db, action, value)
            if target is not None:
                value = {**value, 'project_id': value.get('project_id') or target[0]}
        task, project_id = self._task_for(db, action, value)
        if action != 'upload_document':
            self._require_stage_credential(db, action, value, payload)
        self._resolve_used_documents(db, value, payload)

        if action == 'save_asset_profile':
            return self.drama.save_asset_profile(db, value.get('project_id'), value)
        if action == 'save_asset_state':
            return self.drama.save_asset_state(db, value.get('project_id'), value)
        if action == 'save_asset_relation':
            return self.drama.save_asset_relation(db, value.get('project_id'), value)
        if action == 'kb_save_category':
            return self.drama.save_kb_category(db, value.get('project_id'), value)
        if action == 'kb_save_field':
            return self.drama.save_kb_field(db, value.get('project_id'), value)
        if action == 'kb_save_resource':
            return self.drama.save_kb_resource(db, value.get('project_id'), value)
        if action == 'kb_save_relation':
            return self.drama.save_kb_relation(db, value.get('project_id'), value)
        if action == 'kb_publish_state':
            return self.drama.publish_kb_state(db, value.get('project_id'), value)
        if action == 'kb_rewrite_preview':
            return self.drama.kb_rewrite_preview(db, value.get('project_id'), value)
        if action == 'kb_rewrite_apply':
            return self.drama.kb_rewrite_apply(db, value.get('project_id'), value)
        if action == 'kb_delete':
            return self.drama.delete_kb_object(db, value.get('project_id'), value)
        if action == 'kb_delete_preview':
            return self.drama.kb_delete_preview(db, value.get('project_id'), value)
        if action == 'kb_batch':
            return self.drama.kb_batch(db, value.get('project_id'), value)
        if action in ('save_camera', 'invalidate_camera'):
            return maintain_camera(self.drama, db, value.get('project_id'), value, retire=action == 'invalidate_camera')
        if action in ('save_camera_image', 'invalidate_camera_image'):
            return maintain_camera_image(self.drama, db, value.get('project_id'), value, retire=action == 'invalidate_camera_image')
        if action == 'render_voice_reverb':
            return render_character_reverb(self.drama, db, self._project(db, value.get('project_id')).id, value)
        if action == 'register_white_model':
            return self.drama.register_white_model(db, value.get('scene_id'), value)
        if action == 'register_white_model_capture':
            return self.drama.register_white_model_capture(db, value.get('scene_id'), value)
        if action == 'save_physical_world_check':
            return self.drama.save_physical_world_check(db, value.get('episode_id'), value)
        if action == 'publish_keyframe':
            return self.drama.publish_keyframe(db, value.get('segment_id'), value)
        if action == 'process_keyframe_feedback':
            return self.drama.review_keyframe(
                db, value.get('segment_id'), {**value, 'status': 'in_progress'})
        if action == 'create_project':
            return self._with_format(self.drama.create_project(db, value))
        if action == 'update_project':
            return self._with_format(
                self.drama.update_project(db, value.get('project_id'), {**payload, **value}))
        if action == 'create_episode':
            return self.drama.create_episode(db, value.get('project_id'), value)
        if action == 'update_episode':
            return self.drama.update_episode(db, value.get('episode_id'), {**payload, **value})
        if action == 'set_document_scope':
            document_id = value.get('document_id') or value.get('id')
            if not document_id:
                raise DramaError('INVALID_ARGUMENT',
                                 'set_document_scope 需要 document_id',
                                 field='document_id', reason='不能为空',
                                 allowed_values=[])
            return self.drama.set_document_scope(db, document_id, {**payload, **value})
        if action == 'create_document':
            dtype = str(value.get('type') or 'script')
            dtype = DOC_TYPE_ALIASES.get(dtype, dtype)
            if dtype in STAGE_DOC_TYPES and str(
                    value.get('draft') or value.get('body') or '').strip():
                raise DramaError('UPLOAD_REQUIRED',
                                 '新建四阶段文档只登记空壳，正文请用 upload_document 上传 .md/.txt 整篇覆盖。',
                                 field='draft')
            return self._compact_document(self.drama.create_document(db, value))
        if action == 'edit_document':
            data = self.drama.update_document(db, value.get('document_id'), {**payload, **value})
            return self._compact_document(data, changed=data.get('changed_lines') or [])
        if action == 'save_document':
            data = self.drama.save_document(db, value.get('document_id'), {**payload, **value})
            delivery = self._delivery_check(db, data, task, project_id) if task and project_id else None
            return self._compact_document(data, delivery=delivery)
        if action == 'upload_document':
            return self._upload(db, payload, value, task, project_id)
        if action == 'sync_storyboard':
            data = self.drama.sync_storyboard(db, value.get('document_id'),
                                              {**payload, **value})
            delivery = (self._delivery_check(db, data, task, project_id)
                        if task and project_id else None)
            result = self._compact_document(data, delivery=delivery)
            result['aligned_segments'] = data.get('aligned_segments')
            result['snapshot_changed'] = (
                (data.get('previous_segment_snapshot') or [])
                != (data.get('segment_snapshot') or []))
            return result
        if action == 'archive_document':
            return self.drama.archive_document(db, value.get('document_id'), {**payload, **value})
        if action == 'restore_document_revision':
            return self.drama.restore_document(db, value.get('document_id'), {**payload, **value})
        if action == 'create_scene':
            return self.drama.create_scene(db, value.get('episode_id'), value)
        if action == 'update_scene':
            return self.drama.update_scene(db, value.get('scene_id'), {**payload, **value})
        if action == 'create_segment':
            return self.drama.create_segment(db, value.get('episode_id'), value)
        if action == 'create_segments':
            return self.drama.create_segments(db, value.get('episode_id'), value)
        if action == 'reorder_segments':
            return self.drama.reorder_segments(db, value.get('episode_id'), {**payload, **value})
        if action == 'move_segment':
            return self.drama.move_segment(db, value.get('segment_id'), {**payload, **value})
        if action == 'update_segment':
            return self.drama.update_segment(db, value.get('segment_id'), {**payload, **value})
        if action == 'delete_segment':
            return self.drama.delete_segment(db, value.get('segment_id'), {**payload, **value})
        if action == 'delete_segments':
            options = {'force': bool(value.get('force'))}
            return self._delete_many(value.get('segment_ids'), 'segment_ids',
                                     lambda item: self.drama.delete_segment(db, item, options))
        if action == 'set_segment_refs':
            return self.drama.set_segment_refs(db, value.get('segment_id'), {**payload, **value})
        if action == 'set_segment_review_state':
            return self.drama.update_segment(db, value.get('segment_id'),
                                              {**value, 'version': payload.get('expected_version')})
        if action == 'create_prompt':
            self._require_empty_prompt(value)
            return self._warn_assets(db, self.drama.create_prompt(db, value.get('segment_id'), value))
        if action == 'create_prompts':
            items = value.get('prompts', value.get('items'))
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict):
                    self._require_empty_prompt(item)
            data = self.drama.create_prompts(db, value.get('segment_id'), value)
            return {**data, 'items': [self._warn_assets(db, item) for item in data['items']]}
        if action == 'edit_prompt':
            return self._warn_assets(db, self.drama.update_prompt(
                db, value.get('prompt_id'), {**payload, **value}))
        if action == 'set_prompt_slots':
            return self._warn_assets(db, self.drama.set_prompt_slots(
                db, value.get('prompt_id'), {**payload, **value}))
        if action == 'save_prompt_version':
            return self.drama.save_prompt_version(db, value.get('prompt_id'), {**payload, **value})
        if action == 'restore_prompt_revision':
            return self.drama.restore_prompt(db, value.get('prompt_id'), {**payload, **value})
        if action == 'delete_prompt':
            return self.drama.delete_prompt(db, value.get('prompt_id'), {**payload, **value})
        if action == 'delete_prompts':
            options = {'force': bool(value.get('force'))}
            return self._delete_many(value.get('prompt_ids'), 'prompt_ids',
                                     lambda item: self.drama.delete_prompt(db, item, options))
        if action == 'delete_prompt_videos':
            if value.get('prompt_ids') is not None:
                return self._delete_many(
                    value.get('prompt_ids'), 'prompt_ids',
                    lambda item: self.drama.delete_prompt_videos(db, item, {}),
                    skip_codes=('INVALID_ARGUMENT',))
            return self.drama.delete_prompt_videos(db, value.get('prompt_id'), {**payload, **value})
        if action == 'select_prompt':
            return self.drama.select_prompt(db, value.get('segment_id'), value)
        if action == 'create_role':
            return self.drama.create_role(db, value.get('project_id'), value)
        if action == 'create_asset':
            return self.drama.create_asset(db, value.get('project_id'), value)
        if action == 'create_knowledge_item':
            created = self.drama.create_knowledge(db, value)
            return self._knowledge_public(db, db.get(Entity, created['id']))
        if action == 'edit_knowledge_item':
            updated = self.drama.update_knowledge(db, value.get('knowledge_id'),
                                                  {**payload, **value})
            return self._knowledge_public(db, db.get(Entity, updated['id']))
        if action == 'restore_knowledge_revision':
            restored = self.drama.restore_knowledge(db, value.get('knowledge_id'),
                                                    {**payload, **value})
            return self._knowledge_public(db, db.get(Entity, restored['id']))
        if action == 'delete_knowledge_item':
            return self.drama.delete_knowledge(db, value.get('knowledge_id'),
                                               {**payload, **value})
        if action == 'edit_role':
            return self.drama.update_role(db, value.get('role_id'), {**payload, **value})
        if action == 'edit_asset':
            return self.drama.update_asset(db, value.get('asset_id'), {**payload, **value})
        if action == 'replace_asset_file':
            raw, mime, name = read_asset_media(value.get('file_path'))
            obj = self.service.store.put(io.BytesIO(raw), ASSET_UPLOAD_LIMIT)
            return self.drama.replace_asset_file(db, value.get('asset_id'), obj, mime, name)
        if action == 'create_workflow_profile':
            return self.drama.create_workflow_profile(db, value)
        if action == 'update_workflow_profile':
            return self.drama.update_workflow_profile(db, value.get('profile_id'),
                                                      {**payload, **value})
        if action == 'delete_workflow_profile':
            return self.drama.delete_workflow_profile(db, value.get('profile_id'))
        if action == 'create_image_workflow':
            return self.drama.create_image_workflow(db, value)
        if action == 'update_image_workflow':
            return self.drama.update_image_workflow(
                db, value.get('workflow_id') or value.get('id'), {**payload, **value})
        if action == 'delete_image_workflow':
            return self.drama.delete_image_workflow(
                db, value.get('workflow_id') or value.get('id'))
        if action == 'create_audio_workflow':
            return self.drama.create_audio_workflow(db, value)
        if action == 'update_audio_workflow':
            return self.drama.update_audio_workflow(
                db, value.get('audio_workflow_id') or value.get('workflow_id') or value.get('id'),
                {**payload, **value})
        if action == 'delete_audio_workflow':
            return self.drama.delete_audio_workflow(
                db, value.get('audio_workflow_id') or value.get('workflow_id') or value.get('id'))
        if action == 'unbind_knowledge_item':
            return self.drama.unbind_knowledge(db, value.get('project_id'),
                                               value.get('knowledge_id'))
        if action == 'set_run_mode':
            return self.drama.set_mode(db, value)
        if action == 'create_reference_summary':
            kind = value.get('type') or '内容'
            if kind not in ('内容', '故事情节', '笑话', '写作技巧'):
                raise DramaError('INVALID_ARGUMENT', '总结类型只能是内容、故事情节、笑话或写作技巧')
            created = self.drama.create_knowledge(db, {
                'kind': 'reference', 'title': value.get('title') or '未命名总结',
                'body': value.get('body') or '', 'scope': [], 'tasks': ['reference'],
                'read': 'full', 'priority': 2,
                'project_id': value.get('project_id'),
            })
            row = self.drama._row(db, created['id'], 'drama_knowledge_item')
            from .reference import normalize_source_refs
            self.db.change(row, {**row.data, 'type': kind,
                                 'source_refs': normalize_source_refs(
                                     db, value.get('source_refs') or [])})
            return dump(row)
        if action in ('edit_reference_summary', 'edit_reference_episode'):
            from .reference import update_summary
            return update_summary(db, value.get('knowledge_id'), {**payload, **value},
                                  self.service)
        if action == 'bind_knowledge_item':
            return self.drama.bind_knowledge(db, value.get('project_id'), value)
        if action == 'create_asset_request':
            return self.drama.create_asset_request(db, value.get('segment_id'), value)
        if action == 'link_asset_request':
            data = self.drama.link_asset_request(db, value.get('request_id'), {**payload, **value})
            return {**data, 'prompt': self._warn_assets(db, data.get('prompt') or {})}
        if action == 'update_asset_request':
            return self.drama.update_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'cancel_asset_request':
            return self.drama.cancel_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'delete_asset_request':
            return self.drama.delete_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'bind_asset_to_request':
            return self.drama.bind_asset(db, value.get('request_id'), value)
        if action == 'apply_asset_request':
            return self.drama.apply_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'replace_asset_request':
            return self.drama.replace_asset_request(db, value.get('request_id'), value)
        if action == 'create_source_document':
            return self.sources.create_document(db, value.get('project_id'), value)
        if action == 'update_source_document':
            return self.sources.update_document(db, value.get('document_id'), value)
        if action == 'apply_source_document':
            return self.sources.apply_text(db, value.get('document_id'), value)
        if action == 'delete_source_document':
            return self.sources.delete_document(db, value.get('document_id'))
        if action == 'save_source_ref':
            return self.sources.save_ref(db, value.get('episode_id'), value)
        if action == 'delete_source_ref':
            return self.sources.delete_ref(db, value.get('source_ref_id') or value.get('id'))
        if action == 'begin_creation_task':
            return self.sources.begin_task(db, value)
        if action == 'resume_creation_task':
            return self.sources.resume_task(db, value.get('creation_task_id'))
        if action == 'close_creation_task':
            return self.sources.close_task(db, value.get('creation_task_id'))
        if action == 'attach_task_material':
            return self.sources.attach_material(db, value.get('creation_task_id'), value)
        if action == 'set_serial_plan':
            runs = self.stage_reviews.harness_reviews if self.stage_reviews else None
            if runs is None:
                raise DramaError('NOT_IMPLEMENTED', '连写调度未启用')
            return runs.set_serial_plan(db, value.get('project_id'), value)
        if action == 'abandon_run':
            runs = self.stage_reviews.harness_reviews if self.stage_reviews else None
            if runs is None:
                raise DramaError('NOT_IMPLEMENTED', '运行主控台未启用')
            return runs.abandon_run(db, value.get('project_id'), value)
        if action == 'rerun_stage':
            runs = self.stage_reviews.harness_reviews if self.stage_reviews else None
            if runs is None:
                raise DramaError('NOT_IMPLEMENTED', '运行主控台未启用')
            return runs.rerun_stage(db, value.get('project_id'), value)
        if action == 'prepare_stage_review':
            if self.stage_reviews is None:
                raise DramaError('NOT_IMPLEMENTED', '阶段审核未启用')
            return self.stage_reviews.prepare(db, value)
        if action == 'save_sound_plan':
            return self.sound.save_draft(db, value.get('episode_id'), value)
        if action == 'create_sound_clip':
            self.sound.create_clip(db, value.get('episode_id'), value)
            return self.sound.get_plan(db, value.get('episode_id'))
        if action == 'update_sound_clip':
            self.sound.update_clip(db, value.get('episode_id'), value.get('clip_id'), value)
            return self.sound.get_plan(db, value.get('episode_id'))
        if action == 'delete_sound_clip':
            self.sound.delete_clip(db, value.get('episode_id'), value.get('clip_id'))
            return self.sound.get_plan(db, value.get('episode_id'))
        if action == 'commit_sound_plan':
            return self.sound.commit(db, value.get('episode_id'), value)
        if action == 'preview_sound_generation':
            return self.sound.generation_preview(db, value.get('episode_id'),
                                                 value.get('clip_ids'))
        if action == 'apply_sound_candidate':
            self.sound.apply_candidate(db, value.get('episode_id'), value.get('clip_id'))
            return self.sound.get_plan(db, value.get('episode_id'))
        if action in ('generate_sound_prompt', 'submit_sound_generation',
                      'submit_sound_generations', 'cancel_sound_generation'):
            raise DramaError('INVALID_ARGUMENT',
                             '声音生成动作需要独立事务，请通过 MCP 写入接口调用')
        if action in ('submit_generation', 'submit_prompt_review', 'submit_refine',
                      'submit_workflow', 'compile_workflow', 'validate_workflow',
                      'export_episode', 'replace_timeline_clip'):
            raise DramaError('NOT_IMPLEMENTED', '该动作尚未实现：' + action)
        raise DramaError('INVALID_ARGUMENT', '不支持的写入动作：' + str(action))

    @staticmethod
    def _prompt_segment(db, value):
        """提交生成和校验工作流时可由 prompt_id 反推所属分镜段，避免重复定位。"""
        prompt_id = value.get('prompt_id')
        segment_id = value.get('segment_id')
        if not prompt_id:
            return value
        prompt = db.get(Entity, prompt_id)
        if prompt is None or prompt.kind != 'drama_prompt' or prompt.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词不存在或已删除', 404)
        if segment_id and segment_id != prompt.parent:
            raise DramaError('INVALID_ARGUMENT', 'prompt_id 与 segment_id 不属于同一分镜段',
                             field='segment_id', reason='与提示词归属不一致',
                             allowed_values=[])
        return {**value, 'segment_id': prompt.parent}

    @staticmethod
    def _batch_error(exc, base=None):
        return {**(base or {}), 'status': 'error',
                'error': {'code': exc.code, **exc.details()}}

    def _batch_targets(self, db, value):
        """解析批量审核/生成目标：prompt_ids 优先，否则按 segment_ids 取当前选中提示词。"""
        prompt_ids = value.get('prompt_ids')
        segment_ids = value.get('segment_ids')
        targets = []
        if prompt_ids is not None:
            if not isinstance(prompt_ids, list) or not prompt_ids:
                raise DramaError('INVALID_ARGUMENT', 'prompt_ids 必须是非空数组',
                                 field='prompt_ids', reason='不能为空', allowed_values=[])
            if len(prompt_ids) > MAX_BATCH_DELETE:
                raise DramaError('INVALID_ARGUMENT',
                                 '一次最多提交 %d 条提示词' % MAX_BATCH_DELETE,
                                 field='prompt_ids', reason='超过批量上限',
                                 allowed_values=[MAX_BATCH_DELETE])
            seen = set()
            for prompt_id in prompt_ids:
                if not isinstance(prompt_id, str) or not prompt_id:
                    raise DramaError('INVALID_ARGUMENT', 'prompt_ids 必须是编号数组',
                                     field='prompt_ids', reason='必须是字符串数组',
                                     allowed_values=[])
                if prompt_id in seen:
                    continue
                seen.add(prompt_id)
                prompt = db.get(Entity, prompt_id)
                if prompt is None or prompt.kind != 'drama_prompt' \
                        or prompt.status == 'deleted':
                    targets.append({'prompt_id': prompt_id, 'error': DramaError(
                        'NOT_FOUND', '提示词不存在或已删除', 404)})
                else:
                    targets.append({'prompt_id': prompt_id, 'segment_id': prompt.parent})
            return targets
        if not isinstance(segment_ids, list) or not segment_ids:
            raise DramaError('INVALID_ARGUMENT', '需要 prompt_ids 或 segment_ids',
                             field='prompt_ids', reason='不能为空', allowed_values=[])
        if len(segment_ids) > MAX_BATCH_DELETE:
            raise DramaError('INVALID_ARGUMENT',
                             '一次最多提交 %d 个分镜段' % MAX_BATCH_DELETE,
                             field='segment_ids', reason='超过批量上限',
                             allowed_values=[MAX_BATCH_DELETE])
        seen = set()
        for segment_id in segment_ids:
            if not isinstance(segment_id, str) or not segment_id:
                raise DramaError('INVALID_ARGUMENT', 'segment_ids 必须是编号数组',
                                 field='segment_ids', reason='必须是字符串数组',
                                 allowed_values=[])
            if segment_id in seen:
                continue
            seen.add(segment_id)
            segment = db.get(Entity, segment_id)
            if segment is None or segment.kind != 'drama_segment' \
                    or segment.status == 'deleted':
                targets.append({'segment_id': segment_id, 'error': DramaError(
                    'NOT_FOUND', '分镜段不存在或已删除', 404)})
                continue
            prompt_id = segment.data.get('selected_prompt_id')
            if not prompt_id:
                targets.append({'segment_id': segment_id, 'error': DramaError(
                    'INVALID_ARGUMENT', '分镜段没有选中的提示词；请先 select_prompt',
                    field='selected_prompt_id', reason='没有选中提示词',
                    allowed_values=[])})
                continue
            targets.append({'prompt_id': prompt_id, 'segment_id': segment_id})
        return targets

    @staticmethod
    def _batch_summary(items):
        counts = {}
        for item in items:
            key = item.get('status') or ('error' if item.get('error') else 'unknown')
            counts[key] = counts.get(key, 0) + 1
        return {'count': len(items), 'queued': counts.get('queued', 0),
                'reviewing': counts.get('reviewing', 0),
                'passed': counts.get('passed', 0), 'failed': counts.get('failed', 0),
                'skipped': counts.get('skipped', 0), 'error': counts.get('error', 0),
                'items': items}

    def _submit_batch(self, value, review_only):
        """批量审核或生成：逐条提交到同一审核队列，由多个审核线程并行处理，等待时共用总预算。"""
        if self.reviews is None:
            raise DramaError('NOT_IMPLEMENTED', '审核服务未启用')
        if self.queue is None and not review_only:
            raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
        try:
            wait_seconds = int(value.get('wait_seconds') or 900)
        except (TypeError, ValueError):
            wait_seconds = 900
        wait_seconds = min(max(wait_seconds, 1), 1800)
        wait = bool(value.get('wait', False))
        with self.db.transaction() as db:
            targets = self._batch_targets(db, value)
        items = []
        for target in targets:
            if 'error' in target:
                items.append(self._batch_error(target['error'], {
                    key: target[key] for key in ('prompt_id', 'segment_id') if key in target}))
                continue
            base = {'prompt_id': target['prompt_id'], 'segment_id': target['segment_id']}
            try:
                result = self.reviews.submit({
                    **base, 'stage': value.get('stage') or 'pass1',
                    'rerun': bool(value.get('rerun')), 'review_only': review_only,
                    'allow_error': bool(value.get('allow_error')),
                    'wait': False})
                items.append({**base, **result})
            except DramaError as exc:
                items.append(self._batch_error(exc, base))
        if wait:
            deadline = time.time() + wait_seconds
            for item in items:
                if item.get('status') not in ('queued', 'reviewing') \
                        or not item.get('review_id'):
                    continue
                remaining = int(deadline - time.time())
                if remaining <= 0:
                    item['wait_timed_out'] = True
                    item['reason'] = '批量等待总预算已用完，请用 review_id 查询结果'
                    continue
                wait_started = time.monotonic()
                waited = self.reviews.wait_review(item['review_id'], remaining)
                note_review_wait(wait_started, item['review_id'])
                item.update({key: val for key, val in waited.items()
                             if key not in ('prompt_id', 'segment_id')})
        return self._batch_summary(items)

    def _review_backlogged(self):
        """审核调用已排队或打满时，未显式要求等待的提交直接返回排队状态。"""
        scheduler = getattr(self.reviews, 'scheduler', None)
        if scheduler is None:
            scheduler = getattr(getattr(self, 'stage_reviews', None), 'scheduler', None)
        if scheduler is None:
            return False
        snapshot = scheduler.snapshot()
        return bool(snapshot.get('queued_calls')
                    or snapshot.get('active', 0) >= snapshot.get('limit', 1))

    def managed(self, payload):
        """需要独立事务或外部服务的动作，不放在查询事务里执行。"""
        action, value = payload.get('action'), _merged(payload)
        if action == 'submit_prompt_reviews':
            return self._submit_batch(value, review_only=True)
        if action == 'submit_generations':
            return self._submit_batch(value, review_only=False)
        if action == 'submit_image_generations':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            if not (value.get('request_ids') or value.get('episode_id')
                    or value.get('project_id')):
                raise DramaError('INVALID_ARGUMENT',
                                 '批量提交生图需要 project_id、episode_id 或 request_ids')
            return self.queue.submit_images(
                project_id=value.get('project_id'), episode_id=value.get('episode_id'),
                request_ids=value.get('request_ids'), rerun=bool(value.get('rerun')),
                limit=int(value.get('limit') or 100))
        if action == 'regenerate_image':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.enqueue_image(value.get('request_id'),
                                            {**value, 'rerun': True})
        if action == 'generate_sound_prompt':
            with self.db.transaction() as db:
                return SoundPromptService(self.service,
                                          getattr(self.service, 'llm', None)).generate(
                    db, value.get('episode_id'), value.get('clip_id'))
        if action == 'submit_sound_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.enqueue_sound(value.get('episode_id'), value.get('clip_id'), value)
        if action == 'submit_sound_generations':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.submit_sound_generations(
                value.get('episode_id'), value.get('clip_ids'), bool(value.get('rerun')))
        if action == 'cancel_sound_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            job_id = value.get('job_id')
            if not job_id and value.get('clip_id'):
                with self.db.transaction() as db:
                    job = next((row for row in self.db.list(db, 'drama_job')
                                if row.data.get('kind') == 'sound'
                                and row.data.get('clip_id') == value.get('clip_id')
                                and row.status in ('queued', 'preparing', 'submitting',
                                                   'running', 'unknown', 'collecting')), None)
                    job_id = job.id if job is not None else ''
            if not job_id:
                raise DramaError('NOT_FOUND', '没有可取消的声音任务', 404)
            return self.queue.cancel(job_id)
        if action == 'submit_prompt_review':
            if self.reviews is None:
                raise DramaError('NOT_IMPLEMENTED', '审核服务未启用')
            with self.db.transaction() as db:
                value = self._prompt_segment(db, value)
            if value.get('wait') is None:
                # MCP 默认及时返回；需要等待结论的调用方显式传 wait=true。
                value = {**value, 'wait': False}
            # 与四阶段审核一致：显式 wait=true 时才阻塞到审核出结论。
            wait_started = time.monotonic()
            result = self.reviews.submit({
                **value, 'review_only': True,
                'wait_seconds': value.get('wait_seconds') or 900})
            if 'wait_seconds' in result:
                note_review_wait(wait_started, result.get('review_id'))
            return result
        if action in ('submit_generation', 'generate_prompt'):
            with self.db.transaction() as db:
                value = self._prompt_segment(db, value)
            if self.reviews is not None:
                if value.get('wait') is None:
                    # MCP 默认及时返回，审核结论由 review_id 后续查询。
                    value = {**value, 'wait': False}
                wait_started = time.monotonic()
                result = self.reviews.submit({
                    **value, 'wait_seconds': value.get('wait_seconds') or 900})
                if 'wait_seconds' in result:
                    note_review_wait(wait_started, result.get('review_id'))
                return result
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.enqueue(value.get('segment_id'), value)
        if action == 'second_pass':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.second_pass(value.get('episode_id'), value)
        if action == 'cancel_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.cancel(value.get('job_id'))
        if action == 'pause_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.pause(bool(value.get('paused', True)), value.get('reason'))
        if action == 'export_episode':
            from .export import export_episode
            return export_episode(self.service, value.get('episode_id'))
        if action == 'fetch_reference':
            if self.reference is None:
                raise DramaError('NOT_IMPLEMENTED', '参考库未启用')
            return self.reference.submit(value)
        if action in ('compile_workflow', 'validate_workflow'):
            return self.validate_workflow(value)
        if action == 'submit_stage_review':
            if self.stage_reviews is None:
                raise DramaError('NOT_IMPLEMENTED', '阶段审核未启用')
            if value.get('wait') is None and self._review_backlogged():
                value = {**value, 'wait': False}
            with self.db.transaction() as db:
                result = self.stage_reviews.submit(db, value)
            if result.get('status') == 'queued':
                self.stage_reviews.enqueue(result.get('id'))
                # MCP 默认只入队返回审核编号；显式 wait=true 才等待结论。
                if value.get('wait', False):
                    wait_seconds = int(value.get('wait_seconds') or 900)
                    wait_seconds = min(max(wait_seconds, 1), 1800)
                    wait_started = time.monotonic()
                    result = self.stage_reviews.wait_result(result.get('id'), wait_seconds) or result
                    note_review_wait(wait_started, result.get('id'))
            return result
        if action == 'issues_query':
            return self.issues_query(value)
        if action == 'issue_submit':
            return self.issue_submit(value)
        if action == 'issue_batch_submit':
            return self.issue_batch_submit(value)
        if action == 'issue_merge_request':
            return self.issue_merge_request(value)
        if action == 'feedback_query':
            return self.feedback_query(value)
        if action == 'feedback_create':
            return self.feedback_create(value)
        if action == 'feedback_update':
            return self.feedback_update(value)
        raise DramaError('INVALID_ARGUMENT', '不支持的写入动作：' + str(action))

    def validate_workflow(self, value):
        from .workflow import (chunk_count, compile_template, load_workflow,
                               profile_for, reference_inputs, validate)
        if self.queue is None:
            raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
        with self.db.transaction() as db:
            value = self._prompt_segment(db, value)
            segment = self.drama._row(db, value.get('segment_id'), 'drama_segment')
            prompt_id = value.get('prompt_id') or segment.data.get('selected_prompt_id')
            prompt = self.drama._row(db, prompt_id, 'drama_prompt')
            episode = self.drama._row(db, segment.parent, 'drama_episode')
            project = self.drama._row(db, episode.parent, 'drama_project')
            source = (project.data.get('settings') or {}).get('import_source', '')
            profile = profile_for(segment, self.db.list(db, 'drama_workflow_profile'))
            workflow, digest = load_workflow(segment, self.service.store, source, profile)
            template = compile_template(workflow, self.queue.remote)
            assets = {asset.id: asset for asset in self.db.list(db, 'drama_asset')}
            refs = reference_inputs(prompt, assets)
            validate(template, prompt.data.get('prompt', ''), segment.data.get('duration'), refs)
        return {'valid': True, 'workflow_checksum': digest, 'nodes': len(template['graph']),
                'input_node': template['input_node'], 'output_node': template['output_node'],
                'duration': segment.data.get('duration'), 'refs': refs,
                'n_tiles': chunk_count(segment.data.get('duration'))}

    def auto_stage_review(self, payload, result):
        """四阶段内容写入后按调用方的决定提交一次真实阶段审核。

        所有写入（整篇、逐行）默认只保存、不提交审核；调用方显式传 review=true
        才提交，用 review=false 或省略时只返回保存结果。需要审核时也可以不传
        review，改用 submit_stage_review 显式提交本阶段。提交后按 wait/wait_seconds
        决定是否挂起等待结论；提交失败只附加 stage_review 错误，不回滚已保存的正文。
        """
        if self.stage_reviews is None or not isinstance(result, dict):
            return result
        action = payload.get('action')
        if action not in AUTO_REVIEW_ACTIONS:
            return result
        draft = result.get('draft')
        chars = result.get('chars') or (len(str(draft)) if draft is not None else 0)
        lines = result.get('lines') or (len(str(draft).split('\n')) if draft is not None else 0)
        if not chars or not lines:
            return result
        stage, target = '', {}
        with self.db.transaction() as db:
            if result.get('resource') == 'prompt':
                stage, target = '写提示词', {'prompt_id': result.get('id')}
            else:
                doc_id = result.get('id') or payload.get('document_id') or payload.get('id')
                row = db.get(Entity, doc_id) if doc_id else None
                if row is not None and row.kind == 'drama_document':
                    stage = STAGE_BY_DOCUMENT.get(str(row.data.get('type') or ''))
                    if stage and row.data.get('episode_id'):
                        target = {'document_id': row.id}
        if not stage or not target:
            return result
        flag = payload.get('review')
        enabled = flag is True or (isinstance(flag, str)
                                   and flag.strip().lower() in ('true', '1', 'yes'))
        if not enabled:
            result['stage_review'] = {
                'stage': stage, 'skipped': True,
                'reason': '默认只保存，不提交审核；需要审核时传 review=true 或调用 submit_stage_review'}
            return result
        wait = payload.get('wait')
        # MCP 默认只入队并返回编号；显式 wait=true 才挂起等待两线结论。
        wait = False if wait is None else bool(wait)
        try:
            wait_seconds = int(payload.get('wait_seconds') or 900)
        except (TypeError, ValueError):
            wait_seconds = 900
        wait_seconds = min(max(wait_seconds, 1), 1800)
        stage_lines = ['rule', 'suggestion']
        submitted = []
        try:
            for line in stage_lines:
                try:
                    with self.db.transaction() as db:
                        review_request = {'stage': stage, **target}
                        if line == 'suggestion':
                            review_request['line'] = 'suggestion'
                        review = self.stage_reviews.submit(db, review_request)
                    if review.get('status') == 'queued':
                        self.stage_reviews.enqueue(review.get('id'))
                    submitted.append((line, review, None))
                except DramaError as exc:
                    submitted.append((line, None, exc))
            if wait and submitted:
                wait_started = time.monotonic()
                waited_items = []
                for line, review, exc in submitted:
                    if exc is None and review.get('status') == 'queued':
                        waited = self.stage_reviews.wait_result(review.get('id'), wait_seconds)
                        if waited:
                            review = waited
                    waited_items.append((line, review, exc))
                submitted = waited_items
                first = next((item[1] for item in submitted if item[1] is not None), None)
                note_review_wait(wait_started, first.get('id') if first else '')

            def summary(item):
                line, review, exc = item
                if exc is not None:
                    return {'stage': stage, 'line': line, 'error': {
                        'code': exc.code, 'message': exc.message, **exc.details()}}
                return {'stage': stage, 'line': line, 'review_id': review.get('id'),
                        'status': review.get('status'),
                        'reused': bool(review.get('reused')),
                        'already_finished': bool(review.get('already_finished')),
                        'issues': list(review.get('issues') or []),
                        'suggestions': list(review.get('suggestions') or []),
                        'open_suggestions': list(review.get('open_suggestions') or []),
                        'suggestion_summary': review.get('suggestion_summary') or {},
                        'rounds_exhausted': bool(review.get('rounds_exhausted')),
                        'can_submit_review': review.get('can_submit_review'),
                        'next_action': review.get('next_action') or '',
                        'reason': review.get('reason') or '',
                        'wait_timed_out': bool(review.get('wait_timed_out'))}

            result['stage_review'] = summary(submitted[0])
            if len(submitted) > 1:
                # 各阶段都尝试两线；没有该线最后检查规则时，该线返回未触发，不调模型。
                result['stage_review_suggestion'] = summary(submitted[1])
        except Exception:
            result['stage_review'] = {'stage': stage, 'error': {
                'code': 'INTERNAL_ERROR', 'message': '自动审核未提交，正文已保存'}}
        return result

    def issues_query(self, value):
        """查询未关闭问题；供修复方提交前知道要改什么。"""
        if self.issues is None:
            raise DramaError('NOT_IMPLEMENTED', '问题库未启用')
        with self.db.transaction() as db:
            rows = self.issues.list(db, {'project_id': value.get('project_id'),
                                         'episode_id': value.get('episode_id'),
                                         'stage': value.get('stage'),
                                         'type': value.get('type'),
                                         'severity': value.get('severity')})
            if value.get('open_only', True):
                rows = [row for row in rows if row['status'] in self.open_states]
            for row in rows:
                row.pop('merge_requests', None)
            return {'issues': rows, 'count': len(rows)}

    def issue_submit(self, value):
        """修复方声明已提交修改；只是主张，关闭由回归确认裁决。"""
        if self.issues is None:
            raise DramaError('NOT_IMPLEMENTED', '问题库未启用')
        issue_id = value.get('issue_id') or ''
        with self.db.transaction() as db:
            row = self.issues.mark_submitted(db, issue_id, value.get('note') or '')
            return {'issue': row}

    def issue_batch_submit(self, value):
        """批量声明已提交修改；逐条返回结果，关闭仍由回归确认裁决。"""
        if self.issues is None:
            raise DramaError('NOT_IMPLEMENTED', '问题库未启用')
        with self.db.transaction() as db:
            return self.issues.mark_submitted_many(db, value.get('issue_items'))

    def issue_merge_request(self, value):
        """修复方提出合并申请；状态不变，等回归确认裁决。"""
        if self.issues is None:
            raise DramaError('NOT_IMPLEMENTED', '问题库未启用')
        if not value.get('into'):
            raise DramaError('INVALID_ARGUMENT', '缺少合并目标 into')
        with self.db.transaction() as db:
            row = self.issues.request_merge(db, value.get('issue_id') or '',
                                            value.get('into'),
                                            value.get('reason') or '', 'mcp')
            requests = [item for item in row.get('merge_requests') or []
                        if item.get('decision') == 'pending']
            return {'issue': row.get('code'), 'merge_requests': requests}

    def feedback_query(self, value):
        """用户反馈问题库查询：列表或按编号读详情；与审核问题库分开。"""
        if self.feedback is None:
            raise DramaError('NOT_IMPLEMENTED', '用户反馈问题库未启用')
        issue_id = value.get('issue_id') or value.get('code') or value.get('id')
        with self.db.transaction() as db:
            if issue_id:
                return {'issue': self.feedback.detail(db, issue_id)}
            rows = self.feedback.list(db, project_id=value.get('project_id'),
                                      episode_id=value.get('episode_id'),
                                      status=value.get('status'),
                                      category=value.get('category'))
            if value.get('severity'):
                rows = [row for row in rows if row.get('severity') == value.get('severity')]
            return {'issues': rows, 'count': len(rows)}

    def feedback_create(self, value):
        """登记一条用户反馈：用户原话逐字保存，核查结论、版本快照按实际取到的写。"""
        if self.feedback is None:
            raise DramaError('NOT_IMPLEMENTED', '用户反馈问题库未启用')
        try:
            with self.db.transaction() as db:
                return {'issue': self.feedback.create(db, value)}
        except ValueError as exc:
            raise DramaError('INVALID_ARGUMENT', str(exc)) from None

    def feedback_update(self, value):
        """更新状态、处理结论、解决进度与快照；问题编号不变。"""
        if self.feedback is None:
            raise DramaError('NOT_IMPLEMENTED', '用户反馈问题库未启用')
        issue_id = value.get('issue_id') or value.get('code') or value.get('id')
        if not issue_id:
            raise DramaError('INVALID_ARGUMENT', '更新反馈问题需要 issue_id 或编号',
                             field='issue_id')
        try:
            with self.db.transaction() as db:
                return {'issue': self.feedback.update(db, issue_id, value)}
        except ValueError as exc:
            raise DramaError('INVALID_ARGUMENT', str(exc)) from None

    def skill_upload(self, db, value, project=None):
        """新建或更新技能条目；主/子任一编辑触发组合迭代与快照。"""
        existing = None
        if value.get('knowledge_id'):
            existing = self.drama._row(db, value['knowledge_id'], 'drama_knowledge_item')
        elif value.get('skill_id'):
            existing = self.drama._skill_row(db, value.get('skill_id'))
        if existing is not None and existing.data.get('type') != 'skill':
            raise DramaError('INVALID_ARGUMENT', '目标知识条目不是 skill')
        if existing is not None and value.get('skill_id'):
            old_id = existing.data.get('skill_id') or existing.id
            if str(value.get('skill_id')).strip() not in ('', old_id):
                raise DramaError('INVALID_ARGUMENT',
                                 '技能编号不能通过上传改名；请新建子技能',
                                 field='skill_id')
        body = value.get('body')
        if body is None:
            body = value.get('description')
        payload = {'kind': 'rule', 'type': 'skill'}
        name = value.get('name') or value.get('title')
        if name or existing is None:
            payload['title'] = name
        if body is not None:
            payload['body'] = body
        if 'files' in value:
            payload['files'] = value.get('files') or []
        if 'line' in value:
            payload['line'] = value.get('line') or 'both'
        if 'skill_status' in value or 'status_field' in value or existing is None:
            payload['skill_status'] = (value.get('skill_status')
                                       or value.get('status_field') or 'enabled')
        if 'keywords' in value or existing is None:
            payload['keywords'] = value.get('keywords') or []
        if 'stage_scope' in value or existing is None:
            payload['stage_scope'] = value.get('stage_scope') or []
        if 'parent_skill_id' in value or existing is None:
            payload['parent_skill_id'] = value.get('parent_skill_id') or ''
        if 'tasks' in value or existing is None:
            payload['tasks'] = value.get('tasks') or []
        if 'scope_mode' in value or existing is None:
            payload['scope_mode'] = value.get('scope_mode') or 'general'
            payload['categories'] = value.get('categories') or []
        if existing is None:
            payload['skill_id'] = str(value.get('skill_id') or '').strip()
            created = self.drama.create_knowledge(db, payload)
            row = db.get(Entity, created['id'])
        else:
            payload.update({'version': existing.version,
                            'revision': existing.data.get('revision') or 1,
                            'save': True})
            self.drama.update_knowledge(db, existing.id, payload)
            row = db.get(Entity, existing.id)
        return skill_detail(self.service.db, db, row.data.get('skill_id') or row.id,
                            project)

    def attach_used_skills(self, db, payload, result):
        """把采用清单写回文档或提示词；Skill 编号或阶段不合法时直接报错。"""
        values = payload.get('used_skills')
        if not isinstance(values, list):
            return result
        row = None
        if payload.get('prompt_id'):
            row = db.get(Entity, payload.get('prompt_id'))
        elif payload.get('document_id'):
            row = db.get(Entity, payload.get('document_id'))
        elif isinstance(result, dict) and result.get('resource') == 'prompt':
            row = db.get(Entity, result.get('id'))
        elif isinstance(result, dict) and result.get('id'):
            candidate = db.get(Entity, result.get('id'))
            if candidate is not None and candidate.kind == 'drama_document':
                row = candidate
        if row is None or row.kind not in ('drama_document', 'drama_prompt'):
            return result
        stage_map = {'script': '写剧本', 'director_design': '导演设计',
                     'storyboard': '转分镜'}
        stage = str(payload.get('stage') or '').strip()
        if not stage and row.kind == 'drama_document':
            stage = stage_map.get(str(row.data.get('type') or ''), '')
        used = self.drama.validate_used_skills(db, values, stage)
        if not used:
            return result
        self.db.change(row, {**row.data, 'used_skills': used,
                             'used_skills_updated_at': time.strftime(
                                 '%Y-%m-%dT%H:%M:%S+08:00', time.localtime())},
                       row.status)
        if isinstance(result, dict):
            result['used_skills'] = used
        return result

    # ------------------------------------------------------------ suggestion

    def suggestion(self, value):
        """建议线独立工具：查询、响应与确认，不与问题库混用。"""
        if self.suggestions is None:
            raise DramaError('NOT_IMPLEMENTED', '建议库未启用')
        action = str(value.get('action') or '').strip()
        if action == 'query':
            return self.suggestion_query(value)
        if action == 'respond':
            return self.suggestion_respond(value)
        if action == 'batch_respond':
            return self.suggestion_batch_respond(value)
        if action == 'confirm':
            return self.suggestion_confirm(value)
        raise DramaError('INVALID_ARGUMENT', '不支持的建议动作：' + (action or '空'))

    def suggestion_query(self, value):
        """按项目、集、阶段、状态、等级、目标与轮次查询，按阶段和状态分组。"""
        if not value.get('code'):
            with self.db.transaction() as db:
                rows = self.suggestions.list(db, {
                    'project_id': value.get('project_id'),
                    'episode_id': value.get('episode_id'),
                    'stage': value.get('stage'),
                    'status': value.get('status'),
                    'severity': value.get('severity'),
                    'target_type': value.get('target_type'),
                    'target_id': value.get('target_id'),
                    'round_no': value.get('round'),
                })
                groups = {}
                for row in rows:
                    stage = row.get('stage') or '未标注'
                    status = row.get('status') or '未标注'
                    groups.setdefault(stage, {})
                    groups[stage][status] = groups[stage].get(status, 0) + 1
                return {'suggestions': rows, 'count': len(rows), 'groups': groups,
                        'summary': self.suggestions.summary_counts(rows)}
        with self.db.transaction() as db:
            return self.suggestions.detail(db, value['code'])

    def suggestion_respond(self, value):
        """修改方响应建议：采纳进入待修改，不采纳必须写理由。"""
        if not value.get('code'):
            raise DramaError('INVALID_ARGUMENT', '缺少建议编号 code')
        with self.db.transaction() as db:
            row = self.suggestions.respond(
                db, value['code'], value.get('decision'),
                value.get('note') or '', value.get('change_note') or '',
                value.get('operator') or 'creator')
            return {'suggestion': row}

    def suggestion_batch_respond(self, value):
        """批量响应建议：逐条返回结果，已结束的跳过，拒绝仍必须写理由。"""
        with self.db.transaction() as db:
            return self.suggestions.respond_many(
                db, value.get('responses'), value.get('operator') or 'creator')

    def suggestion_confirm(self, value):
        """回归审核确认；确认后才可放行，退回则继续修改。"""
        if not value.get('code'):
            raise DramaError('INVALID_ARGUMENT', '缺少建议编号 code')
        with self.db.transaction() as db:
            row = self.suggestions.confirm(
                db, value['code'], value.get('result'),
                value.get('note') or '', value.get('operator') or 'regression')
            return {'suggestion': row}


MANAGED_ACTIONS = {'submit_generation', 'generate_prompt', 'submit_prompt_review',
                   'submit_prompt_reviews', 'submit_generations',
                   'submit_image_generations', 'regenerate_image',
                   'generate_sound_prompt', 'submit_sound_generation',
                   'submit_sound_generations', 'cancel_sound_generation',
                   'second_pass', 'cancel_generation', 'pause_generation', 'export_episode',
                   'fetch_reference', 'compile_workflow', 'validate_workflow',
                   'submit_stage_review', 'issues_query', 'issue_submit',
                   'issue_batch_submit', 'issue_merge_request',
                   'feedback_query', 'feedback_create', 'feedback_update'}
# 四阶段内容写入后的审核决策：所有写入默认只保存，显式 review=true 才提交审核。
AUTO_REVIEW_ACTIONS = {'create_document', 'edit_document', 'save_document',
                       'sync_storyboard', 'upload_document'}
STAGE_BY_DOCUMENT = {'script': '写剧本', 'director_design': '导演设计',
                     'storyboard': '转分镜'}


def create_router(service, queue=None, reference=None, reviews=None, stage_reviews=None,
                  issues=None, suggestions=None, diagnostics=None, feedback=None):
    api = APIRouter(prefix='/api/drama-mcp')
    workflow_definition = load_pipeline().export()
    mcp = DramaMcp(service, queue, reference, reviews, stage_reviews, issues, suggestions,
                   feedback)
    # 未关闭状态集合以问题库定义为准，避免两处维护。
    if issues is not None:
        mcp.open_states = set(issues.OPEN_STATES)

    def failed(fn, payload):
        try:
            return {'ok': True, 'data': fn(payload)}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception as exc:
            return internal_error('write/managed' if payload.get('action') in MANAGED_ACTIONS
                                  else 'write', exc)

    install_director_routes(api, mcp, workflow_definition, failed)

    def _skill(payload):
        payload = payload or {}
        try:
            with service.db.transaction() as db:
                action = payload.get('action') or ('detail' if payload.get('skill_id') else 'list')
                project_id = payload.get('project_id')
                task_id = payload.get('creation_task_id')
                stage = payload.get('stage')
                if action in ('list', 'detail') and stage is not None and not isinstance(stage, str):
                    raise DramaError('INVALID_ARGUMENT', '请填写技能适用的业务阶段', field='stage')
                task_context = bool(task_id) and action in ('list', 'detail')
                if task_context:
                    stage = rule_scope.SKILL_STAGE_NAMES.get(stage, stage)
                    task = mcp.sources.check_task_scope(db, task_id, project_id=project_id, stage=stage)
                    project_id = task.data.get('project_id')
                    stage = task.data.get('stage')
                elif task_id and not project_id:
                    task = db.get(Entity, task_id)
                    project_id = task.data.get('project_id') if task is not None else None
                project = mcp._project(db, project_id) if project_id else None
                if action == 'upload':
                    data = mcp.skill_upload(db, payload, project)
                    return {'ok': True, 'data': data}
                if action == 'detail':
                    if not payload.get('skill_id'):
                        raise DramaError('INVALID_ARGUMENT', '技能详情需要 skill_id',
                                         field='skill_id')
                    data = skill_detail(service.db, db, payload['skill_id'], project, stage=stage)
                    if task_context:
                        body = '\n'.join(entry.get('content') or ''
                                         for entry in data.get('files') or [])
                        mcp.sources.record_read(
                            db, task_id, 'skill', data.get('skill_id'),
                            data.get('revision') or 1,
                            [{'start': 1, 'end': max(1, len(body.split('\n')))}],
                            'read', body, data.get('name') or data.get('skill_id'))
                    return {'ok': True, 'data': data}
                if action == 'versions':
                    if not payload.get('skill_id'):
                        raise DramaError('INVALID_ARGUMENT', '技能版本需要 skill_id',
                                         field='skill_id')
                    data = skill_detail(service.db, db, payload['skill_id'], project)
                    return {'ok': True, 'data': {
                        'skill_id': data.get('skill_id'), 'revision': data.get('revision'),
                        'versions': data.get('versions') or [],
                        'snapshots': data.get('snapshots') or []}}
                if action != 'list':
                    raise DramaError('INVALID_ARGUMENT', '技能动作只能是 list、detail、upload 或 versions',
                                     field='action')
                status = 'enabled' if task_context else payload.get('status') or 'enabled'
                if status == 'all':
                    status = ['draft', 'enabled', 'disabled']
                return {'ok': True, 'data': skill_catalog(
                    service.db, db, project, stage=stage,
                    keywords=payload.get('keywords'), status=status,
                    category=payload.get('category'))}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))

    @api.post('/skill')
    def skill(request: Request, payload: dict | None = None):
        return _call(diagnostics, 'skill', payload or {}, _skill, _queue_wait_from(request))

    def _query(payload):
        try:
            if payload.get('action') == 'get_workflow':
                return {'ok': True, 'data': workflow_definition}
            with service.db.transaction() as db:
                if payload.get('action') == 'prepare_workflow':
                    return {'ok': True, 'data': mcp.prepare_workflow(db, payload, workflow_definition)}
                return {'ok': True, 'data': mcp.query(db, payload)}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception as exc:
            return internal_error('query', exc)

    @api.post('/query')
    def query(request: Request, payload: dict):
        return _call(diagnostics, 'query_drama', payload, _query, _queue_wait_from(request))

    def _write(payload):
        if payload.get('action') in MANAGED_ACTIONS:
            return failed(lambda value: mcp.managed(value), payload)
        try:
            with service.db.transaction() as db:
                data = mcp.write(db, payload)
                data = mcp.attach_used_skills(db, payload, data)
            return {'ok': True, 'data': mcp.auto_stage_review(payload, data)}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception as exc:
            return internal_error('write', exc)

    @api.post('/write')
    def write(request: Request, payload: dict):
        return _call(diagnostics, 'write_drama', payload, _write, _queue_wait_from(request))

    def _suggestion(payload):
        payload = payload or {}
        try:
            return {'ok': True, 'data': mcp.suggestion(payload)}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception as exc:
            return internal_error('suggestion', exc)

    @api.post('/suggestion')
    def suggestion(request: Request, payload: dict | None = None):
        return _call(diagnostics, 'suggestion', payload or {}, _suggestion,
                     _queue_wait_from(request))

    return api

