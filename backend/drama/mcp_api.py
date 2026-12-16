"""短剧 MCP 业务实现：skill、query_drama、write_drama 三个工具。

由 backend/drama/mcp_stdio.py 转发到 /api/drama-mcp，不监听端口。
查询和写入复用 DramaService；心声混响使用受管原声文件生成音轨。
"""
import codecs
import contextvars
from copy import deepcopy
import hashlib
import inspect
import io
import json
import logging
import re
import secrets
import time
import traceback
from pathlib import Path

from fastapi import APIRouter, Request
from sqlalchemy import select

from ..database import Database, Entity, dump
from . import pipeline_production as production
from . import pipeline_runs
from .service import (ASSET_PROFILE_KIND, ASSET_UPLOAD_LIMIT, DOC_TYPE_ALIASES, DramaError, DramaService,
                      GEN_MODE_LABELS, GEN_MODES, PROJECT_FORMAT_RESOLUTIONS, alive, doc_enabled, doc_scope,
                      document_scope_view, enabled_view, error_issue, knowledge_enabled, normalize_tasks,
                      ordered_segment_rows, raise_issues, rule_enabled, skill_summary,
                      validate_asset_profile, SEGMENT_MAX_SECONDS, WORK_STAGES)
from .review import prompt_review as review_info, review_summary
from .pipeline import load_pipeline
from .pipeline_camera import maintain_camera, maintain_camera_image
from . import image_handoff
from . import pipeline_images
from .pipeline_images import (batch_submit_images, change_image_positions, image_dependencies,
                              image_impact, image_request_view, image_summary, image_view,
                              replace_image_request, restore_image_request)
from .pipeline_runs import (REVIEW_REQUEST_KIND, REVIEW_TARGET_TYPES, check_result as delivery_check_result,
                            digest as delivery_digest, install_director_routes)
from .pipeline_world import revision as document_adoption
from .source import SourceService
from .sound import SoundService, character_voice_tracks, render_character_reverb
from .sound_prompt import SoundPromptService
from . import rules as rule_scope
from . import short_ids
from . import repair_opinions as opinions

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
# 六位短编号：MCP 入口收到短编号时先解析成内部编号，历史长编号原样保留继续有效。
# 只登记平台对外转交的对象类型，场号、镜号、条款号等正文编号不参与解析。
SHORT_CODE_FIELDS = {
    'project_id': 'project',
    'episode_id': 'episode',
    'document_id': 'document',
    'script_document_id': 'document',
    'director_document_id': 'document',
    'storyboard_document_id': 'document',
    'image_plan_document_id': 'document',
    'source_document_id': 'document',
    'asset_id': 'asset',
    'run_id': 'run',
    'task_id': 'task',
    'review_request_id': 'handoff',
}
SHORT_CODE_LIST_FIELDS = {'document_ids': 'document', 'source_ids': 'document',
                          'source_document_ids': 'document'}
# 查询资源的 id 代表哪类对象；不同资源同叫 id，不能一律当文档处理。
SHORT_CODE_ID_KINDS = {
    'project': 'project', 'episode': 'episode', 'document': 'document',
    'document_revision': 'document', 'source_document': 'document',
    'source_range': 'document', 'asset': 'asset', 'voice_audio': 'asset',
}
# 写入动作的 id 代表哪类对象；仅限文档类常用动作，其余动作不猜 id 含义。
SHORT_CODE_WRITE_ID_KINDS = {action: 'document' for action in DOCUMENT_ACTIONS}
SHORT_CODE_WRITE_ID_KINDS.update({
    'set_document_scope': 'document', 'update_source_document': 'document',
    'apply_source_document': 'document', 'delete_source_document': 'document',
    'edit_asset': 'asset', 'replace_asset_file': 'asset',
})
# 六位但含易混字符的编号按格式错误处理，不再当作历史长编号去查对象。
SHORT_CODE_SHAPE = re.compile(r'^[0-9A-Z]{6}$')
# 明确对象类型的嵌套引用：批量生图请求编号等随使用场景一起解析，不作为顶层参数。
NESTED_SHORT_CODE_FIELDS = {
    'request_id': ('asset_request', ('drama_asset_request',)),
    'request_ids': ('asset_request', ('drama_asset_request',)),
}
NESTED_SHORT_CODE_REASON = '嵌套引用里的编号须解析到明确对象类型；无法确定对象时不会按长编号继续'
# B10 分镜段落清单：作者核对后提交的正文与段落清单一次保存；同时接受旧的 segment_snapshot。
STORYBOARD_SEGMENTS_FIELD = 'storyboard_segments'
STORYBOARD_LEGACY_FIELD = 'segment_snapshot'
STORYBOARD_CONFLICT_CODE = 'STORYBOARD_SYNC_CONFLICT'
# B8 交稿检查的四种状态：检查通过、已收稿、已放行、已写入项目。
CHECK_STATE_LABELS = {'passed': '检查通过', 'received': '已收稿',
                      'released': '已放行', 'written': '已写入项目'}
# v1.6.2 世界放行预检与派工身份恢复：入口只做编排，任务定位、身份判定和世界发布校验
# 优先调用轮次侧与世界侧的既有方法；方法尚未提供时按同一字段口径做只读兼容回退。
PRECHECK_STATE_LABELS = {**CHECK_STATE_LABELS, 'prechecked': '已预检（未收稿）',
                         'manual_stop': '人工停机', 'waiting_material': '等待补料',
                         'identity_error': '身份错误', 'world_conflict': '档案冲突'}
# MCP 写入动作映射到轮次侧动作名；正式提交仍交给轮次侧同一套校验器。
DIRECTOR_TASK_ACTIONS = {'claim_director_task': 'claim',
                         'check_director_task': 'check',
                         'submit_director_task': 'submit',
                         'watch_director_run': 'watch',
                         'ack_notices': 'ack_notices',
                         'confirm_delivery_candidate': 'confirm_candidate',
                         'confirm_director_reassign': 'confirm_reassign',
                         'confirm_reassign': 'confirm_reassign',
                         'reassign_director_task': 'claim',
                         # 放行前确认沿用当前档案：与只读预检同一份候选，确认后写回轮次。
                         'confirm_world_reuse': 'world_reuse',
                         'world_reuse_confirm': 'world_reuse'}
# 只读的派工绑定方法：轮次侧提供任意一个即可，参数按函数签名适配。
DISPATCH_BINDING_METHODS = ('dispatch_binding', 'resolve_dispatch_binding', 'binding_view')
# 世界放行阶段：这些任务的只检查必须走与正式发布相同的世界校验器。
WORLD_RELEASE_PHASES = ('world_release',)
# 世界侧发布校验的稳定错误码与允许动作；MCP 原样转成中文原因和下一步。
WORLD_RELEASE_CODES = ('WORLD_SNAPSHOT_MISSING', 'WORLD_SNAPSHOT_INVALID', 'WORLD_VERSION_CHANGED',
                       'WORLD_LEGACY_FIELD_RESIDUE',
                       'WORLD_ASSET_CONFLICT', 'WORLD_REFERENCE_CONFLICT', 'WORLD_INPUT_CHANGED')
WORLD_ACTION_LABELS = {'REUSE_CURRENT': '按当前档案复用',
                       'REFRESH_SNAPSHOT': '重新读取并登记档案快照',
                       'REMOVE_STALE_FIELDS': '去掉沿用档案的旧字段',
                       'PROVIDE_PROFILE_ID': '补填实际档案编号',
                       'CHOOSE_CANDIDATE': '在同名候选中指定实际档案',
                       'MANUAL_REVIEW': '交人工判断实体身份',
                       'REOPEN_WITH_NEW_VERSION': '按新版本重新开工',
                       'FIX_REFERENCES': '修正资产引用关系',
                       'CONFIRM_REUSE': '原作者确认复用当前档案'}
# 身份与恢复失败码：返回稳定 code、中文原因和下一步，不泄露其他会话与项目资料。
DISPATCH_REASON_NEXT = {
    'RUN_NOT_FOUND': '按任务短编号确认所属轮次；不确定时先查当前对话可恢复的任务',
    'INVALID_CODE': '核对派工消息里的六位轮次或任务短编号；非法编号不会自动当成长编号继续',
    'TASK_NOT_IN_RUN': '按任务短编号确认任务所属轮次后重试',
    'DISPATCH_SESSION_MISMATCH': '由原调度会话或当前接管者恢复调度；交稿权限按本轮授权范围判定',
    'AUTHORIZATION_EXPIRED': '派工绑定已按当前接管代次失效；请由司机按最新绑定恢复后再操作',
    'AUTHOR_MISMATCH': '请由原作者、主 Agent、当前调度者或本轮登记的责任人提交；与本轮无关的会话不能代交',
    'SUBMITTER_NOT_AUTHORIZED': '请由原作者、主 Agent、当前调度者或本轮登记的责任人提交；与本轮无关的会话不能代交',
    'REVIEWER_CANNOT_CREATE': '创作与返修稿由原作者或本轮登记的责任人提交，独立审核员只提交审核结论',
    'REVIEWER_REQUIRED': '请当前调度者按原轮次恢复监督、派给独立审核员；作者和调度者不能代审',
    'REVIEWER_CANNOT_SUBMIT': '创作与返修稿由原作者或本轮登记的责任人提交，独立审核员只提交审核结论',
    'NOT_CLAIMED': '先由调度会话领取任务，再按本轮授权范围交稿',
    'WORLD_SNAPSHOT_MISSING': '开工快照字段缺失：由原作者核实身份后显式采用当前档案；空清单按未知逐项确认',
    'WORLD_SNAPSHOT_INVALID': '开工快照不可用（原值已保留）：逐项核对当前档案版本后显式采用',
    'WORLD_VERSION_CHANGED': '按最新档案版本重新预检，确认后再正式提交',
    'WORLD_LEGACY_FIELD_RESIDUE': '沿用档案去掉新建初始状态、保留公用说明后重新预检',
    'WORLD_ASSET_CONFLICT': '按冲突位置核对档案编号、类型和同名候选后重新预检',
    'WORLD_REFERENCE_CONFLICT': '修正资产引用关系后重新预检',
    'WORLD_INPUT_CHANGED': '按当前采用稿版本重新生成后预检',
    'WORKFLOW_STOPPED': '按运行主控台恢复原轮次后再继续；人工停机期间不自动派工',
    'WAITING_MATERIAL': '补齐缺料后由原任务继续，不另开轮次',
}
DISPATCH_REASON_STATUS = {'RUN_NOT_FOUND': 404, 'INVALID_CODE': 400, 'TASK_NOT_IN_RUN': 409,
                          'DISPATCH_SESSION_MISMATCH': 403, 'AUTHORIZATION_EXPIRED': 403,
                          'AUTHOR_MISMATCH': 403,
                          'SUBMITTER_NOT_AUTHORIZED': 403, 'REVIEWER_CANNOT_CREATE': 403,
                          'REVIEWER_REQUIRED': 403,
                          'REVIEWER_CANNOT_SUBMIT': 403,
                          'NOT_CLAIMED': 409, 'WORKFLOW_STOPPED': 409, 'WAITING_MATERIAL': 409}
# 旧导演工作流路由保持原错误码，只补 reason_code 与下一步；新 MCP 动作直接用稳定原因码。
LEGACY_REASON_CODES = {'RUN_NOT_FOUND': 'NOT_FOUND', 'INVALID_CODE': 'INVALID_ARGUMENT',
                       'TASK_NOT_IN_RUN': 'NOT_FOUND',
                       'DISPATCH_SESSION_MISMATCH': 'NOT_FOUND',
                       'AUTHORIZATION_EXPIRED': 'NOT_FOUND',
                       'AUTHOR_MISMATCH': 'SCOPE_MISMATCH',
                       'SUBMITTER_NOT_AUTHORIZED': 'SCOPE_MISMATCH',
                       'REVIEWER_CANNOT_CREATE': 'SCOPE_MISMATCH',
                       'REVIEWER_REQUIRED': 'SCOPE_MISMATCH',
                       'REVIEWER_CANNOT_SUBMIT': 'SCOPE_MISMATCH', 'NOT_CLAIMED': 'CONFLICT',
                       'WORKFLOW_STOPPED': 'CONFLICT'}
# 交稿/预检的提交人身份字段：宿主会话标识优先，其次作者身份，最后调用对话。
SUBMISSION_IDENTITY_FIELDS = ('agent', 'author', 'author_session_id', 'host_session', 'conversation')
# 本轮独立审核角色在轮次记录里的角色名前缀；这些身份不能提交创作或返修稿。
REVIEWER_ROLE_PREFIX = 'review_'
# B11 正式稿完整性记录：保存原文校验值、修订关系、修改原因和操作者。
DELIVERY_RECORD_KIND = 'drama_delivery_record'
# 正式稿口径：工作流产出的四阶段文档修订时默认启用完整性检查。
FINAL_DOC_TYPES = {'script', 'director_design', 'storyboard', 'director_analysis'}
SEGMENT_WRITE_ACTIONS = {'create_segment', 'create_segments', 'update_segment', 'move_segment',
                         'reorder_segments', 'delete_segment', 'delete_segments',
                         'set_segment_refs', 'set_segment_review_state'}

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

# 内部错误的完整堆栈写到本机控制日志：调用方仍只拿到脱敏信息。
_ERROR_SINK = None


# B8 交稿退回可读性：格式或完整性退回时补收到的类型、预期结构和局部正确示例。
JSON_TYPE_LABELS = {'dict': '对象', 'list': '数组', 'str': '字符串', 'bool': '布尔值',
                    'int': '数字', 'float': '数字', 'NoneType': '空值'}


def json_type_label(value):
    """把收到的值转成业务可读的 JSON 类型名。"""
    return JSON_TYPE_LABELS.get(type(value).__name__, type(value).__name__)


def delivery_shape_hint(result, error):
    """交稿退回时给出可照着改的三项：实际类型、预期结构、局部正确示例。

    只用于交稿前检查或正式交稿按本次正文退回的格式/完整性错误；已有错误码、
    字段和原因保持原样，新增字段只作补充。
    """
    message = str(getattr(error, 'message', '') or '')
    path, received = 'result', result
    expected = '对象（按本次任务交付项给出的 JSON 对象）'
    example = '{"resolutions": {}, "self_checked": true}'
    resolutions = result.get('resolutions') if isinstance(result, dict) else None
    if not isinstance(result, dict):
        expected = '对象（本次任务要求按交付项给出 JSON 对象）'
    elif message.startswith('自检说明只填写下发的') or isinstance(
            resolutions, (list, str, int, float, bool)):
        path, received = 'result.resolutions', resolutions
        expected = ('对象：键是本次下发审核问题的编号，值是该问题的实际处理说明；'
                    '本次没有审核问题时用空对象 {}')
        example = '{"resolutions": {}}'
    elif isinstance(result.get('issues'), list) and any(
            not isinstance(item, dict) or not all(
                isinstance(item.get(key), str) and item[key].strip()
                for key in ('location', 'evidence', 'change'))
            for item in result['issues']):
        path, received = 'result.issues', result.get('issues')
        expected = '数组：每条问题写 location（定位）、evidence（证据）、change（最小修复要求）'
        example = '{"issues": [{"location": "第 2 场", "evidence": "原句…", "change": "改为…"}]}'
    elif 'issues' in result and not isinstance(result['issues'], list):
        path, received = 'result.issues', result.get('issues')
        expected = '数组：有问题时逐条列出，没有问题时用空数组 []'
        example = '{"issues": [], "verdict": "pass", "reason": "逐条对照稿件的依据"}'
    elif isinstance(result.get('clauses'), list) and any(
            not isinstance(item, dict) for item in result['clauses']):
        path, received = 'result.clauses', result.get('clauses')
        expected = '数组：每项写 number、verdict（pass / issues / not_applicable）和 reason（依据）'
        example = '{"clauses": [{"number": "1.1", "verdict": "pass", "reason": "逐条对照稿件"}]}'
    elif 'design' in result and 'changes' in result:
        expected = 'design（完整终稿）与 changes（逐处修订）二选一，不要同时提交'
        example = '{"design": {"…": "完整终稿"}, "self_checked": true, "resolutions": {}}'
    elif '自检' in message or 'self_checked' in result:
        path, received = 'result.self_checked', result.get('self_checked')
        expected = '布尔值 true；自检结论和逐条处理说明放在稿件最外层'
        example = '{"self_checked": true, "checks": {"第 9 节": "逐项自检结论"}}'
    elif message.startswith('请交完整') or '完整最终稿' in message or '完整正式稿' in message \
            or '完整物理世界整理记录' in message:
        expected = '对象：按任务要求交完整终稿；只改局部时用 changes 逐处写明'
        example = '{"design": {"…": "完整终稿"}, "self_checked": true, "resolutions": {}}'
    hint = {'path': path, 'received_type': json_type_label(received),
            'expected': expected, 'example': example}
    if not getattr(error, 'field', None):
        hint['field'] = path
    return hint


def attach_delivery_hint(error, result):
    """把交稿退回可读性补充到错误详情；业务原字段优先，不被覆盖。"""
    if not isinstance(error, DramaError) or error.code != 'INVALID_ARGUMENT':
        return
    hint = delivery_shape_hint(result, error)
    error.extra = {**hint, **(error.extra or {})}


def internal_error(scope, exc):
    """内部错误只在本地留完整堆栈，返回给调用方的仍是脱敏信息。"""
    stack = traceback.format_exc()
    LOG.error('短剧 MCP %s 内部错误：%r\n%s', scope, exc, stack)
    sink = _ERROR_SINK
    if sink is not None:
        try:
            sink('drama_mcp.internal_error', tool=str(scope), message=stack[-2000:],
                 error_code='INTERNAL_ERROR')
        except Exception:
            LOG.warning('短剧 MCP 内部错误堆栈写入控制日志失败')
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
    if not knowledge_enabled(row.data) or rule_scope.skill_status(row) != 'enabled' or (
            stage and not rule_scope.skill_stage_matches(row, stage)):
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
        if not knowledge_enabled(item.data) or rule_scope.skill_status(item) != 'enabled' or (
                stage and not rule_scope.skill_stage_matches(item, stage)):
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
    visible_ids = {name, *(child['skill_id'] for child in children)}
    for item in database.list(db, SKILL_SNAPSHOT_KIND):
        if item.status == 'deleted' or item.data.get('group_id') != group_id:
            continue
        snapshots.append({'group_iteration': item.data.get('group_iteration'),
                          'items': [v for v in item.data.get('items') or [] if v.get('skill_id') in visible_ids],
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


def dispatch_reason_error(code, message, *, retryable=False, **extra):
    """身份、任务恢复和世界档案冲突的稳定错误：code + 中文原因 + 下一步动作。"""
    details = {**extra, 'reason_code': code,
               'next_action': extra.get('next_action') or DISPATCH_REASON_NEXT.get(code, '请核对后重试')}
    return DramaError(code, message, DISPATCH_REASON_STATUS.get(code, 409),
                      extra=details)


def world_release_validator():
    """取世界模块的只读发布校验器：优先用轮次侧同一入口，缺方法时直接查世界模块。"""
    for name in ('world_release_validator',):
        fn = getattr(pipeline_runs, name, None)
        if callable(fn):
            validator = fn()
            if callable(validator):
                return validator
    module = getattr(pipeline_runs, 'pipeline_world', None)
    for name in ('world_release_validate', 'validate_world_release'):
        validator = getattr(module, name, None)
        if callable(validator):
            return validator
    return None


def _pass_supported(fn, values):
    """按函数签名只传它声明的参数，参数名变化时保持兼容回退而不报类型错误。"""
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return dict(values)
    optional = {name: value for name, value in values.items() if name in parameters}
    required = [parameter.name for parameter in parameters.values()
                if parameter.default is inspect.Parameter.empty
                and parameter.kind not in (inspect.Parameter.VAR_POSITIONAL,
                                           inspect.Parameter.VAR_KEYWORD)]
    if any(name not in optional for name in required):
        return None
    return optional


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
        # 六位短编号登记表只在首次解析时绑定数据库；工作流定义由路由创建时注入。
        self._short_ids = None
        self.definition = None

    @property
    def short_ids(self):
        """六位短编号的登记与解析入口；数据库需在首次使用前就绪。"""
        if self._short_ids is None:
            self._short_ids = short_ids.ShortIds(self.db)
        return self._short_ids

    def _resolve_code(self, db, value, kind, field=None):
        """把入口收到的六位短编号换成内部编号；历史长编号原样返回。

        只返回目标编号，不回传对象详情；编号不存在、类型不符或格式不正确时按现有
        错误码给出可读提示，避免泄露无权对象的任何内容。
        """
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return value
        if not short_ids.is_valid(text):
            if SHORT_CODE_SHAPE.fullmatch(text):
                raise DramaError(
                    'INVALID_ARGUMENT',
                    '编号格式不正确：六位编号由大写字母和数字组成，不含 0、O、1、I',
                    field=field, reason='编号格式不正确',
                    allowed_values=['六位大写字母和数字，不含 0/O/1/I'])
            return value
        try:
            return self.short_ids.resolve(db, text, kind=kind)
        except DramaError as exc:
            raise DramaError(exc.code, exc.message, exc.status, field=field,
                             reason=exc.message) from None

    @staticmethod
    def _nested_code_hits(value):
        """嵌套引用里是否真有六位短编号：used_documents 与批量生图请求编号。"""
        if not isinstance(value, dict):
            return False
        raw = value.get('used_documents')
        if isinstance(raw, list):
            for item in raw:
                if short_ids.is_valid(item):
                    return True
                if isinstance(item, dict) and short_ids.is_valid(
                        item.get('id', item.get('document_id'))):
                    return True
        for field in NESTED_SHORT_CODE_FIELDS:
            items = value.get(field)
            if isinstance(items, list):
                if any(short_ids.is_valid(item) for item in items):
                    return True
            elif short_ids.is_valid(items):
                return True
        # 批量提交的 items[].request_id 也是明确对象类型的嵌套编号。
        for item in value.get('items') or []:
            if not isinstance(item, dict):
                continue
            if short_ids.is_valid(item.get('request_id')):
                return True
            nested = item.get('request_ids')
            if isinstance(nested, list) and any(short_ids.is_valid(code) for code in nested):
                return True
        return False

    def _has_short_code(self, value, action=None):
        """判断参数里是否真的有六位短编号，避免每次调用都多开一次只读事务。"""
        if not isinstance(value, dict):
            return False
        for field in SHORT_CODE_FIELDS:
            if short_ids.is_valid(value.get(field)):
                return True
        for field in SHORT_CODE_LIST_FIELDS:
            items = value.get(field)
            if isinstance(items, list) and any(short_ids.is_valid(item) for item in items):
                return True
        if self._nested_code_hits(value):
            return True
        chosen = str(action or value.get('action') or '')
        kind = SHORT_CODE_ID_KINDS.get(str(value.get('resource') or ''))
        if kind is None:
            kind = SHORT_CODE_WRITE_ID_KINDS.get(chosen)
        return bool(kind and short_ids.is_valid(value.get('id')))

    def _resolve_nested_code(self, db, value, kind, entity_kinds, field):
        """解析有明确对象类型的嵌套编号；格式像六位编号但未登记时报错，不回退长编号。"""
        if not short_ids.is_valid(value):
            return value
        text = value.strip()
        try:
            target = self.short_ids.resolve(db, text, kind=kind)
        except DramaError as exc:
            raise DramaError(exc.code, exc.message, exc.status, field=field,
                             reason=NESTED_SHORT_CODE_REASON) from None
        row = db.get(Entity, target)
        if row is None or row.kind not in entity_kinds or row.status == 'deleted':
            raise DramaError('SCOPE_MISMATCH', '编号与指定对象类型不符', 409, field=field,
                             reason=NESTED_SHORT_CODE_REASON)
        return target

    def _resolve_reference_code(self, db, code):
        """参考资料声明里的六位编号：必须能解析到可声明的文档、技能或素材。"""
        record = self.short_ids.lookup(db, code)
        if record is None:
            raise DramaError('NOT_FOUND', '编号不存在或已移除', 404, field='used_documents',
                             reason=NESTED_SHORT_CODE_REASON)
        target = self._declarable_target(db, record['target_id'])
        if target is None:
            raise DramaError('SCOPE_MISMATCH', '编号与可声明的参考资料类型不符', 409,
                             field='used_documents', reason=NESTED_SHORT_CODE_REASON)
        return target

    def _resolve_nested_params(self, db, result):
        """解析嵌套引用：used_documents 与生图请求编号；其余字段原样保留。"""
        raw = result.get('used_documents')
        if isinstance(raw, list) and raw:
            resolved = []
            for item in raw:
                if isinstance(item, dict):
                    key = item.get('id', item.get('document_id'))
                    if short_ids.is_valid(key):
                        item = {**item, 'id': self._resolve_reference_code(db, key)}
                        item.pop('document_id', None)
                    resolved.append(item)
                elif short_ids.is_valid(item):
                    resolved.append(self._resolve_reference_code(db, item))
                else:
                    resolved.append(item)
            result['used_documents'] = resolved
        for field, (kind, entity_kinds) in NESTED_SHORT_CODE_FIELDS.items():
            items = result.get(field)
            if isinstance(items, list):
                result[field] = [self._resolve_nested_code(db, item, kind, entity_kinds, field)
                                 for item in items]
            elif items is not None:
                result[field] = self._resolve_nested_code(db, items, kind, entity_kinds, field)
        # 批量提交 items[].request_id / request_ids：短编号解析成内部编号，长编号原样保留。
        items = result.get('items')
        if isinstance(items, list):
            resolved_items = []
            for item in items:
                if not isinstance(item, dict):
                    resolved_items.append(item)
                    continue
                item = dict(item)
                kind, entity_kinds = NESTED_SHORT_CODE_FIELDS['request_id']
                if item.get('request_id') is not None:
                    item['request_id'] = self._resolve_nested_code(
                        db, item['request_id'], kind, entity_kinds, 'request_id')
                request_ids = item.get('request_ids')
                if isinstance(request_ids, list):
                    item['request_ids'] = [self._resolve_nested_code(
                        db, code, kind, entity_kinds, 'request_ids') for code in request_ids]
                resolved_items.append(item)
            result['items'] = resolved_items
        return result

    def resolve_params(self, db, payload, action=None):
        """统一解析入口参数里的短编号：项目、集、文档、素材、轮次、任务和交接。

        顶层参数、批量列表（document_ids/source_ids/request_ids）和明确对象类型的
        嵌套引用（used_documents、生图请求编号）都先解析，再走原有业务逻辑；
        长编号不受影响，非短编号字段原样保留。
        """
        if not isinstance(payload, dict):
            return payload
        result = dict(payload)
        # 派工恢复入口允许用任务短码定位轮次，run_id 在这里不按轮次类型解析。
        chosen_action = str(result.get('action') or action or '')
        allow_task_run_ref = (chosen_action == 'dispatch_binding'
                              or chosen_action in DIRECTOR_TASK_ACTIONS)
        # 派工交稿/预检与绑定查询只要求任务短码：解析前保留原始编号，交给轮次侧按任务反查所属轮次。
        if chosen_action == 'dispatch_binding' or chosen_action in DIRECTOR_TASK_ACTIONS:
            for source, target in (('task_id', '_task_ref'), ('run_id', '_run_ref')):
                if result.get(source) is not None and result.get(target) is None:
                    result[target] = result[source]
        for field, kind in SHORT_CODE_FIELDS.items():
            if result.get(field) is None or (field == 'run_id' and allow_task_run_ref):
                continue
            result[field] = self._resolve_code(db, result[field], kind, field)
        for field, kind in SHORT_CODE_LIST_FIELDS.items():
            items = result.get(field)
            if isinstance(items, list):
                result[field] = [self._resolve_code(db, item, kind, field) for item in items]
        result = self._resolve_nested_params(db, result)
        chosen = str(result.get('action') or action or '')
        kind = SHORT_CODE_ID_KINDS.get(str(result.get('resource') or ''))
        if kind is None:
            kind = SHORT_CODE_WRITE_ID_KINDS.get(chosen)
        if kind is not None and result.get('id') is not None:
            result['id'] = self._resolve_code(db, result['id'], kind, 'id')
        return result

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
        payload = self.resolve_params(db, payload)
        action = payload.get('action')
        if action == 'dispatch_binding':
            # 任务级恢复查询：只读定位轮次与任务，不建轮次、不改状态、不补登记。
            return self.recovery_view(db, payload)
        if action == 'delivery_candidates':
            return self.delivery_candidates(db, payload)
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
        if resource in ('image_request', 'image_requests') or action == 'image_requests':
            return self.image_requests(db, payload)
        if resource == 'image_dependency' or action == 'image_dependencies':
            return self.image_dependency(db, payload)
        if resource == 'model_catalog' or action == 'models':
            return self.models(payload)
        if action == 'run_settings':
            return self.run_settings(payload)
        if action == 'repair_opinions':
            return self.repair_opinions(db, payload)
        if action == 'repair_impact':
            return self.repair_impact(db, payload)
        if action == 'repair_handoff':
            return self.repair_handoff(db, payload)
        if action == 'model_preview':
            return self.asset_model_preview(db, payload)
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
        if resource == 'kb':
            project = self._project(db, project_id)
            if action == 'directory':
                return self.drama.kb_directory(db, project.id)
            if action == 'search':
                return self.drama.kb_search(db, project.id, payload)
            if action in ('read', 'batch_read', 'detail'):
                return self.drama.kb_read(db, project.id, payload)
            if action == 'migrate_preview':
                return self.drama.kb_migrate_preview(db, project.id)
            if action == 'state':
                resource_id = payload.get('resource_id') or payload.get('id')
                return self.drama.kb_state_at(db, project.id, resource_id,
                                              payload.get('episode_id'),
                                              payload.get('point') or 'end')
            if action == 'relations':
                resource_id = payload.get('resource_id') or payload.get('id')
                return self.drama.kb_relations(db, project.id, resource_id)
            raise DramaError('INVALID_ARGUMENT',
                             '知识库查询动作只能是 directory、search、detail、read、batch_read、state、relations 或 migrate_preview',
                             field='action')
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
                if row.data.get('kind') != 'reference' or row.status == 'deleted' or not knowledge_enabled(row.data):
                    raise DramaError('NOT_FOUND', '参考资料不存在或未启用', 404)
                if not any(x.id == row.id for x in rows):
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
                if row.data.get('kind') != 'reference' or row.status == 'deleted' or not knowledge_enabled(row.data):
                    raise DramaError('NOT_FOUND', '参考资料不存在或未启用', 404)
                if not any(x.id == row.id for x in rows):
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
        if resource == 'review_request':
            # 查询已收结果只回历史状态与回执，不对新正文作出判定。
            request_id = payload.get('review_request_id') or payload.get('id')
            if not request_id:
                raise DramaError('INVALID_ARGUMENT', '查询审核交接需要 review_request_id',
                                 field='review_request_id', reason='不能为空')
            row = db.get(Entity, request_id)
            if row is None or row.kind != REVIEW_REQUEST_KIND:
                raise DramaError('NOT_FOUND', '审核交接未登记', 404,
                                 field='review_request_id')
            data = row.data or {}
            run = db.get(Entity, data['run_id']) if data.get('run_id') else None
            return {'review_request_id': row.id, 'stage': data.get('stage'),
                    'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
                    'target_id': data.get('target_id'), 'revision': data.get('revision'),
                    'status': data.get('status') or row.status,
                    'run_id': data.get('run_id'),
                    'run_status': run.status if run is not None else '',
                    'released': bool(run is not None and run.status == 'released'),
                    'written': bool(run is not None and (run.data or {}).get('documents')),
                    'started': bool(data.get('run_id')),
                    'history_only': True,
                    'note': '只回历史状态和回执，不对新正文作出判定；新内容请用只检查或正式提交'}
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
            # 停用条目不进上下文；按编号详情也不可读，维护请走管理员工具。
            rows = [x for x in rows if knowledge_enabled(x.data)]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '知识条目已删除', 404)
                if not knowledge_enabled(row.data):
                    raise DramaError('RULE_DISABLED',
                                     '该条目已停用，运行时不提供读取；维护请使用管理员工具', 403)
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
            if row.status == 'deleted' or not knowledge_enabled(row.data):
                raise DramaError('RULE_DISABLED', '停用或移除的条目不提供历史版本', 403)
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
                if row.status == 'deleted' or not knowledge_enabled(row.data):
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
        payload = self.resolve_params(db, payload)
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
            return self._start_preview(db, payload, definition, result)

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
                return self._start_preview(db, payload, definition, result)
            script = self.drama._production_document(db, episode_id, script_id, 'script')
            result['adopted_script'] = document_adoption(script)
            if linked and linked != result['adopted_script']:
                result['missing'].append('请选择与导演稿对应的采用剧本和修订')
                return self._start_preview(db, payload, definition, result)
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
            return self._start_preview(db, payload, definition,
                                       {**result, 'current_revision': adopted['revision']})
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
        return self._start_preview(db, payload, definition, {
            **result, 'entry': entry['name'], 'start_at': step['id'], 'start_name': step['name'],
            'adopted': adopted, 'rules': rules, 'missing': missing_rules})

    @staticmethod
    def _start_dispatch(payload, definition):
        """本次派发口径：开工参数优先，否则取平台配置默认值；与正式开工同一规则。"""
        defaults = definition.get('dispatch') or {}
        for field, allowed in (('write_granularity', ('per_scene', 'whole_episode')),
                               ('review_granularity', ('per_segment', 'full'))):
            value = payload.get(field)
            if value is not None and value not in allowed:
                raise DramaError('INVALID_ARGUMENT', '开工粒度参数不合法', field=field,
                                 reason='取值不在允许范围', allowed_values=list(allowed))
        write = payload.get('write_granularity') or defaults.get('storyboard') or 'per_scene'
        review = payload.get('review_granularity') or defaults.get('review') or 'per_segment'
        write = write if write in ('per_scene', 'whole_episode') else 'per_scene'
        review = review if review in ('per_segment', 'full') else 'per_segment'
        return {'write': write, 'review': review,
                'write_label': '整集' if write == 'whole_episode' else '逐场',
                'review_label': '全量' if review == 'full' else '按段'}

    @staticmethod
    def _start_chain(definition, start_at):
        """从实际起点起自动接续的工序范围，与插件开工预览使用同一配置和口径。"""
        steps = {item['id']: item for item in definition.get('steps') or []}
        chain = list(definition.get('chain') or [])
        if not start_at or not chain:
            return []
        if start_at in chain:
            chain = chain[chain.index(start_at):]
        else:
            groups = {}
            director = definition.get('director') or {}
            artistic = director.get('artistic') or {}
            groups['director'] = ({director.get(key) for key in ('ideas', 'analysis', 'design', 'review')}
                                  | {artistic.get(key) for key in ('draw', 'explore', 'text')})
            world = definition.get('world') or {}
            groups['world'] = {world.get('organize'), world.get('review')}
            for item in chain:
                if start_at in groups.get(item, set()):
                    chain = chain[chain.index(item):]
                    break
        return [{'id': item, 'name': (steps.get(item) or {}).get('name') or item,
                 'role': (steps.get(item) or {}).get('role')}
                for item in chain if item in steps]

    def _start_preview(self, db, payload, definition, result):
        """在开工准备结果上补只读预览：起点、集数、采用稿与修订、派发口径、接续范围和缺项。

        只读取现有资料，不创建轮次、不修改状态；与插件开工预览使用同一配置口径。
        """
        missing = list(result.get('missing') or [])
        start_at = result.get('start_at')
        step = next((item for item in definition.get('steps') or []
                     if item['id'] == start_at), None)
        project_id = result.get('project_id')
        episode_id = result.get('episode_id')
        episode_count, episode_no = 0, None
        if project_id:
            episodes = [row for row in self.db.list(db, 'drama_episode', project_id)
                        if row.status != 'deleted']
            episode_count = len(episodes)
            target = next((row for row in episodes if row.id == episode_id), None) if episode_id else None
            if target is not None:
                episode_no = target.data.get('no')
        adopted = dict(result.get('adopted') or {})
        row = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
        if row is not None:
            adopted.setdefault('title', row.data.get('title'))
            adopted.setdefault('type', row.data.get('type') or (
                '原文' if row.kind == 'drama_source_document' else ''))
        dispatch = self._start_dispatch(payload, definition)
        chain = self._start_chain(definition, start_at)
        preview = {
            'readonly': True,
            'status': 'waiting' if missing else 'ready',
            'start_at': start_at,
            'start_name': (step or {}).get('name') or result.get('start_name') or '',
            'episode_id': episode_id,
            'episode_no': episode_no,
            'episode_count': episode_count,
            'adopted': adopted or None,
            'dispatch': dispatch,
            'dispatch_text': '本次写作：%s；本次审核：%s'
                             % (dispatch['write_label'], dispatch['review_label']),
            'chain': chain,
            'auto_until': chain[-1]['name'] if chain else '',
            'missing': missing,
        }
        return {**result, 'preview': preview}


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
        payload = self.resolve_params(db, payload)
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
            if plan is not None and (not payload.get('conversation') or
                                     plan.data['conversation'] == payload.get('conversation')):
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
            from . import adoption

            segment_id = payload.get('segment_id')
            frames = self.drama.list_keyframes(db, scope_episode_id, project.id)
            # 图片/关键帧默认生效：有实际图片且未被用户打回即可用；字段名保留 confirmed_keyframes
            # 兼容插件，含义改为“可用关键帧”，不再要求人工确认。
            handoff['confirmed_keyframes'] = [
                frame for frame in frames
                if adoption.keyframe_usable(frame)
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
        image_entry, image_entry_reason = self._image_entry_view(db, project.id,
                                                                 scope_episode_id)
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
            'reading_boundary': self._reading_boundary_note(stage),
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
            'image_entry': image_entry,
            'image_entry_reason': image_entry_reason,
            'next_action': ('按 workflow 读取本集采用稿和所需资料，再登记本阶段产物。'
                            if input_document else self._next_action(purpose, hard_rules['text'])),
        }

    def _image_entry_view(self, db, project_id, episode_id):
        """开工时附加本集生图环节入口；无法确定集或判定失败时返回空值并说明原因，不阻塞开工。"""
        if not episode_id:
            return None, '本次开工没有指定具体集（新增用途或未传 episode_id），无法判定本集生图环节'
        try:
            return image_handoff.image_entry(self, db, project_id, episode_id), ''
        except DramaError as exc:
            return None, '生图入口判定失败：' + exc.message
        except Exception as exc:  # noqa: BLE001 入口判定失败只影响附加信息，不阻塞开工本身
            LOG.exception('生图入口判定失败')
            return None, '生图入口判定失败：' + str(exc)

    @staticmethod
    def _reading_boundary_note(stage):
        """开工时下发读取边界：只读本次装配的资料，不自行翻规则库和其他阶段提示词。"""
        return {
            'text': ('你只读本次开工发给你的资料：本阶段必读规则、适用技能、文档清单里的项目和本集资料，'
                     '以及可参考清单里本项目已读过的资料和前几集已放行的成稿。'
                     '其他阶段的规则与提示词、停用或旧版规则、未放行的过程稿一律不读；'
                     '需要别阶段的资料时，先向派工方说明，不要自己去规则库里翻。'),
            'allowed': ['本阶段必读规则（rules 全文）', '适用技能（skills）',
                        '本集与项目文档（documents）', '可参考清单（reference_options）',
                        '本项目前几集已放行的剧本、导演稿等成稿'],
            'forbidden': ['其他阶段的规则与提示词', '停用或旧版规则', '未放行的过程稿与草稿'],
            'stage': stage,
        }

    @staticmethod
    def _with_format(data):
        """保留项目展示的比例和像素摘要；生成规格不从这一摘要取值。"""
        if not isinstance(data, dict):
            return data
        fmt = data.get('format') or '横屏'
        aspect = DEFAULT_ASPECT.get(fmt, '16:9')
        return {**data, 'aspect': aspect,
                'resolution': ASPECT_PIXELS.get(aspect, {}).copy()}

    @staticmethod
    def _hard_rules(project, stage, maximum=SEGMENT_MAX_SECONDS):
        """发下分镜段时长和生成规格的取值来源，不将项目摘要写成出图规格。"""
        wanted = STAGE_HARD_RULES.get(stage)
        if not wanted:
            return {'rules': [], 'text': '本阶段没有额外的硬性参数限制。'}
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
                'value': 'workflow_default',
                'text': '生图和视频按所选工作流的画幅与分辨率出片，不用项目摘要覆盖。',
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

    # ------------------------------------------------- 分镜段落清单与正式稿完整性
    def _storyboard_segments(self, db, episode_id):
        """当前结构化分镜段清单：段号、顺序、时长，按 order 读取。"""
        if not episode_id:
            return []
        rows, _ = ordered_segment_rows(self.db, db, episode_id)
        result = []
        for index, row in enumerate(rows, 1):
            order = row.data.get('order')
            no = row.data.get('no')
            duration = row.data.get('duration')
            result.append({
                'order': order if isinstance(order, int) and not isinstance(order, bool) else index,
                'no': no if isinstance(no, int) and not isinstance(no, bool) else index,
                'duration': duration if isinstance(duration, int) and not isinstance(duration, bool) else None})
        return result

    @staticmethod
    def _requested_storyboard_segments(value):
        """取作者随正文提交的段落清单；兼容旧的 segment_snapshot（只有段号和时长）。"""
        raw = value.get(STORYBOARD_SEGMENTS_FIELD)
        if raw is None:
            raw = value.get(STORYBOARD_LEGACY_FIELD)
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise DramaError('INVALID_ARGUMENT', '段落清单须是数组，每项填写段号、顺序和时长',
                             field=STORYBOARD_SEGMENTS_FIELD, reason='须为数组')
        result = []
        for index, item in enumerate(raw, 1):
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', '段落清单每项须为 {no, order, duration}',
                                 field=STORYBOARD_SEGMENTS_FIELD,
                                 reason='第 %d 段不是段落对象' % index)
            no = item.get('no', item.get('段号'))
            order = item.get('order', item.get('顺序', index))
            duration = item.get('duration', item.get('时长'))
            if (type(no) is not int or type(order) is not int or type(duration) is not int):
                raise DramaError('INVALID_ARGUMENT', '段落清单须逐项填写整数段号、顺序和时长',
                                 field=STORYBOARD_SEGMENTS_FIELD,
                                 reason='第 %d 段缺少整数段号、顺序或时长' % index)
            result.append({'no': no, 'order': order, 'duration': duration})
        return result

    @staticmethod
    def _normalize_stored_snapshot(stored):
        """把文档里保存的旧快照补成段号/顺序/时长结构，便于与当前段清单比较。"""
        result = []
        for index, item in enumerate(stored or [], 1):
            if not isinstance(item, dict):
                result.append({'no': None, 'order': index, 'duration': None})
                continue
            result.append({'no': item.get('no'),
                           'order': item.get('order') if type(item.get('order')) is int else index,
                           'duration': item.get('duration')})
        return result

    @classmethod
    def _storyboard_mismatch(cls, submitted, current):
        """比较两份段落清单，返回能定位到具体段落的首处差异。"""
        submitted, current = submitted or [], current or []
        for index, (left, right) in enumerate(zip(submitted, current)):
            if left != right:
                fields = [key for key in ('no', 'order', 'duration')
                          if left.get(key) != right.get(key)]
                return {'kind': 'segment', 'index': index, 'position': index + 1,
                        'segment_no': left.get('no'), 'fields': fields,
                        'expected': left, 'actual': right}
        if len(submitted) != len(current):
            index = min(len(submitted), len(current))
            expected = submitted[index] if index < len(submitted) else None
            actual = current[index] if index < len(current) else None
            return {'kind': 'length', 'index': index, 'position': index + 1,
                    'segment_no': (expected or actual or {}).get('no'),
                    'expected': expected, 'actual': actual,
                    'expected_count': len(submitted), 'actual_count': len(current)}
        return None

    @staticmethod
    def _storyboard_mismatch_reason(mismatch):
        """把首处差异翻译成作者能直接核对的一句话。"""
        if not mismatch:
            return ''
        expected, actual = mismatch.get('expected') or {}, mismatch.get('actual') or {}
        position = mismatch.get('position')
        if mismatch.get('kind') == 'length':
            return ('段落数量不一致：作者核对版 %d 段，当前 %d 段，第 %d 段起不同'
                    % (mismatch.get('expected_count'), mismatch.get('actual_count'), position))
        labels = {'no': '段号', 'order': '顺序', 'duration': '时长'}
        changes = []
        for key in mismatch.get('fields') or []:
            changes.append('%s %s→%s' % (labels.get(key, key), expected.get(key), actual.get(key)))
        return '第 %d 段（段号 %s）不一致：%s' % (
            position, mismatch.get('segment_no'), '；'.join(changes) or '内容不同')

    def _storyboard_conflict(self, db, row, current, *, submitted=None, stored=None, mismatch=None):
        """分镜稿冲突：返回当前修订、原段数、当前段数、首处差异和完整清单入口。"""
        data = row.data or {}
        episode_id = data.get('episode_id')
        details = {
            'retryable': True, 'document_id': row.id,
            'current_revision': data.get('revision'),
            'original_segment_count': len(stored or []),
            'current_segment_count': len(current),
            'submitted_segment_count': len(submitted) if submitted is not None else None,
            'first_mismatch': mismatch,
            'current_segments': current,
            'full_list': {'tool': 'query_drama', 'action': 'detail', 'resource': 'segment',
                          'episode_id': episode_id,
                          'hint': '按 episode_id 读取本集完整分镜段清单（段号、顺序、时长）'}}
        field = STORYBOARD_SEGMENTS_FIELD if submitted is not None else 'document_id'
        raise DramaError(STORYBOARD_CONFLICT_CODE,
                         '分镜稿与结构化分镜段不一致，请先核对段号、顺序和时长：'
                         + self._storyboard_mismatch_reason(mismatch), 409,
                         field=field, reason=self._storyboard_mismatch_reason(mismatch),
                         extra=details)

    def _require_storyboard_snapshot(self, db, row, value, force=False):
        """核对分镜稿正文与当前段落清单：一致才允许同时保存正文与清单。"""
        if row.data.get('type') != 'storyboard' or force:
            return None
        submitted = self._requested_storyboard_segments(value)
        current = self._storyboard_segments(db, row.data.get('episode_id'))
        stored = self._normalize_stored_snapshot(row.data.get('segment_snapshot'))
        if submitted is None and not stored:
            return {'submitted': None, 'current': current}
        # 作者显式提交段落清单时以本次清单为准：清单与当前段一致即可保存，
        # 稿件原快照与当前段不一致属于「需要重新核对」，由本次清单一并校正。
        baseline = submitted if submitted is not None else stored
        mismatch = self._storyboard_mismatch(baseline, current)
        if mismatch is not None:
            self._storyboard_conflict(db, row, current, submitted=submitted,
                                      stored=stored, mismatch=mismatch)
        return {'submitted': submitted, 'current': current}

    def _final_delivery_context(self, value, data):
        """正式稿口径：工作流产出的文档，或调用方显式声明 final/change_reason/确认替换。"""
        if value.get('final') or value.get('confirm_replace') or value.get('change_reason'):
            return True
        return bool(data.get('pipeline_run_id'))

    def _delivery_integrity(self, db, row, value, text):
        """上传环节的正式稿完整性检查：结构缺失直接退回，大量删改先要求说明。"""
        data = row.data or {}
        if data.get('type') not in FINAL_DOC_TYPES or not self._final_delivery_context(value, data):
            return None
        previous = str(data.get('draft') or '')
        reason = str(value.get('change_reason') or value.get('replace_reason') or '').strip()
        operator = str(value.get('operator') or value.get('agent') or '').strip()
        summary = production.delivery_integrity(
            data.get('type'), text, previous=previous, reason=reason,
            confirm=bool(value.get('confirm_replace')))
        summary.update({'reason': reason, 'operator': operator,
                        'previous_revision': data.get('revision')})
        return summary

    def _record_delivery(self, db, document_id, data, summary, previous_text):
        """把本次整篇替换的原因、操作者和原文校验值留痕，原文仍在历史版本里。"""
        if not summary:
            return None
        record_id = 'delivery-%s-%s' % (
            document_id, hashlib.sha256(('%s:%s' % (document_id, data.get('revision'))).encode('utf-8')).hexdigest()[:16])
        payload = {'document_id': document_id, 'type': data.get('type'),
                   'previous_revision': summary.get('previous_revision'),
                   'revision': data.get('revision'),
                   'previous_sha256': hashlib.sha256((previous_text or '').encode('utf-8')).hexdigest(),
                   'sha256': hashlib.sha256((data.get('draft') or '').encode('utf-8')).hexdigest(),
                   'mode': summary.get('mode'), 'reason': summary.get('reason') or '',
                   'operator': summary.get('operator') or '',
                   'diff': summary.get('diff'), 'at': now()}
        if db.get(Entity, record_id) is None:
            self.db.add(db, DELIVERY_RECORD_KIND, payload, 'active', parent=document_id, id=record_id)
        return record_id

    def _upload_preview(self, db, resource, row, text, meta, force=False, value=None):
        """dry_run：只校验版本、分镜稿同步、正式稿结构和文件格式，不写库。"""
        value = value or {}
        data = row.data
        snapshot = final_check = None
        if resource == 'document':
            snapshot = self._require_storyboard_snapshot(db, row, value, force)
            final_check = self._delivery_integrity(db, row, value, text)
        versions = data.get('versions') or []
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        result = {'id': row.id, 'resource': resource,
                  'title': data.get('title') or data.get('pid'),
                  'revision': data.get('revision', 1) + 1,
                  'previous_revision': data.get('revision', 1),
                  'version': row.version,
                  'version_no': number,
                  'chars': len(text), 'lines': len(text.split('\n')),
                  'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                  'encoding': meta['encoding'], 'bytes': meta['bytes'],
                  'file_name': meta['name'], 'dry_run': True}
        if snapshot is not None:
            result['storyboard_segments'] = {
                'submitted_count': len(snapshot['submitted'] or []),
                'current_count': len(snapshot['current']),
                'current_segments': snapshot['current']}
        if final_check is not None:
            result['delivery_integrity'] = final_check
        return result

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
            # 保存事务内先锁住稿件行再重读，避免并发改段/改稿时用旧清单覆盖新内容。
            locked = db.scalar(select(Entity).where(Entity.id == row.id).with_for_update())
            if locked is not None:
                row = locked
            snapshot = self._require_storyboard_snapshot(db, row, value,
                                                        bool(value.get('force')))
            if snapshot is not None:
                # 入口已把作者核对版与当前段逐项核对过，保存时不再由业务层按旧快照重复拦截，
                # 由下方保存事务内的重读核对负责并发保护。
                normalized = {**normalized, 'force': True}
            if dry:
                return self._upload_preview(db, 'document', row, text, meta,
                                            bool(value.get('force')), value)
            previous_text = str(row.data.get('draft') or '')
            integrity = self._delivery_integrity(db, row, value, text)
            if integrity is not None and text == previous_text:
                # 无修改时按原修订确认原稿，不生成重复修订和历史版本。
                revision = row.data.get('revision', 1)
                return {'id': row.id, 'resource': 'document',
                        'title': row.data.get('title') or row.data.get('pid'),
                        'revision': revision, 'previous_revision': revision,
                        'confirmed_revision': revision, 'unchanged': True,
                        'version': row.version, 'version_no': row.data.get('version_no', 0),
                        'chars': len(text), 'lines': len(text.split('\n')),
                        'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                        'encoding': meta['encoding'], 'bytes': meta['bytes'],
                        'file_name': meta['name'], 'delivery_integrity': integrity}
            data = self.drama.upload_document(db, row.id, normalized, text)
            if snapshot is not None and not value.get('force'):
                # 保存事务内重读版本、段号、顺序和时长，确认与作者核对版一致。
                after = self._storyboard_segments(db, data.get('episode_id'))
                mismatch = self._storyboard_mismatch(snapshot['current'], after)
                if mismatch is not None:
                    fresh = db.scalar(select(Entity).where(Entity.id == row.id).with_for_update())
                    self._storyboard_conflict(db, fresh or row, after,
                                              submitted=snapshot.get('submitted'),
                                              stored=None, mismatch=mismatch)
            delivery = (self._delivery_check(db, data, task, project_id)
                        if task and project_id else None)
            result = self._upload_summary('document', data, text, meta, delivery)
            if snapshot is not None:
                result['storyboard_segments'] = {
                    'submitted_count': len(snapshot['submitted'] or []),
                    'saved_count': len(snapshot['current']),
                    'current_segments': snapshot['current']}
            if integrity is not None:
                result['delivery_integrity'] = integrity
                result['delivery_record'] = self._record_delivery(
                    db, row.id, data, integrity, previous_text)
            return result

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
            raise DramaError('ADMIN_REQUIRED', '规则正文请使用管理员工具维护', 403)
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
            # 嵌套的参考资料编号：六位编号先解析成内部编号，长编号继续按原口径判断。
            if short_ids.is_valid(text):
                text = self._resolve_reference_code(db, text)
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

    def _segment_episodes(self, db, action, value):
        """分镜段写入影响的集：建段/改段/删除/重排后都要提示分镜稿重新核对。"""
        episodes = []
        if action in ('create_segment', 'create_segments', 'reorder_segments'):
            if value.get('episode_id'):
                episodes.append(value['episode_id'])
            return episodes
        segment_ids = value.get('segment_ids') if action == 'delete_segments' else None
        if not isinstance(segment_ids, list):
            segment_ids = [value.get('segment_id')]
        for segment_id in segment_ids:
            row = db.get(Entity, segment_id) if isinstance(segment_id, str) else None
            if row is not None and row.kind == 'drama_segment' and row.parent not in episodes:
                episodes.append(row.parent)
        return episodes

    def _storyboard_recheck(self, db, episodes):
        """分镜段变化后标记分镜稿难以核对：列出需要重新核对的原稿和首处差异。"""
        items = []
        for episode_id in episodes:
            for doc in alive(self.db.list(db, 'drama_document', episode_id)):
                if doc.data.get('type') != 'storyboard' or doc.data.get('archived'):
                    continue
                stored = doc.data.get('segment_snapshot')
                current = self._storyboard_segments(db, episode_id)
                mismatch = (self._storyboard_mismatch(
                    self._normalize_stored_snapshot(stored), current)
                    if stored is not None else None)
                items.append({
                    'document_id': doc.id, 'document_revision': doc.data.get('revision'),
                    'needs_check': stored is None or mismatch is not None,
                    'original_segment_count': len(stored or []),
                    'current_segment_count': len(current),
                    'first_mismatch': mismatch,
                    'full_list': {'tool': 'query_drama', 'action': 'detail',
                                  'resource': 'segment', 'episode_id': episode_id,
                                  'hint': '按 episode_id 读取本集完整分镜段清单'}})
        if not items:
            return None
        needs = any(item['needs_check'] for item in items)
        return {'checked': False, 'needs_check': needs,
                'reason': ('分镜段已变化，分镜稿需要重新核对段号、顺序和时长；'
                           '上传时提交 storyboard_segments 清单')
                          if needs else '分镜稿与当前段清单一致',
                'items': items}

    def _segment_write(self, db, payload, value, action):
        """分镜段写入后标记分镜稿需要重新核对，不阻断段本身的保存。"""
        episodes = self._segment_episodes(db, action, value)
        if action == 'create_segment':
            result = self.drama.create_segment(db, value.get('episode_id'), value)
        elif action == 'create_segments':
            result = self.drama.create_segments(db, value.get('episode_id'), value)
        elif action == 'reorder_segments':
            result = self.drama.reorder_segments(db, value.get('episode_id'),
                                                 {**payload, **value})
        elif action == 'move_segment':
            result = self.drama.move_segment(db, value.get('segment_id'), {**payload, **value})
        elif action == 'update_segment':
            result = self.drama.update_segment(db, value.get('segment_id'), {**payload, **value})
        elif action == 'delete_segment':
            result = self.drama.delete_segment(db, value.get('segment_id'), {**payload, **value})
        elif action == 'delete_segments':
            options = {'force': bool(value.get('force'))}
            result = self._delete_many(value.get('segment_ids'), 'segment_ids',
                                       lambda item: self.drama.delete_segment(db, item, options))
        elif action == 'set_segment_refs':
            result = self.drama.set_segment_refs(db, value.get('segment_id'), {**payload, **value})
        else:
            result = self.drama.update_segment(db, value.get('segment_id'),
                                               {**value, 'version': payload.get('expected_version')})
        recheck = self._storyboard_recheck(db, episodes)
        if isinstance(result, dict) and recheck is not None:
            result['storyboard_check'] = recheck
        return result

    def write(self, db, payload, admin=False):
        action = payload.get('action')
        if action in ADMIN_WRITE_ACTIONS and not admin:
            raise DramaError('ADMIN_REQUIRED', '规则库维护请使用管理员工具，运行时写入不开放', 403)
        value = _merged(payload)
        # 短编号统一在入口换成内部编号后再走原动作逻辑；长编号原样保留。
        value = self.resolve_params(db, value, action=action)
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
        if str(action).startswith('kb_'):
            db.info['kb_actor'] = 'MCP'
        if action == 'kb_configure':
            return self.drama.kb_configure(db, value.get('project_id'), value)
        if action == 'kb_pair':
            return self.drama.kb_pair(db, value.get('project_id'), value)
        if action == 'kb_migrate':
            return self.drama.kb_migrate(db, value.get('project_id'))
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
        if action in SEGMENT_WRITE_ACTIONS:
            return self._segment_write(db, payload, value, action)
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
            target = self.drama._row(db, value.get('knowledge_id'), 'drama_knowledge_item')
            if target.data.get('kind') != 'reference':
                raise DramaError('ADMIN_REQUIRED', '规则维护请使用管理员工具', 403)
            from .reference import update_summary
            return update_summary(db, value.get('knowledge_id'), {**payload, **value},
                                  self.service)
        if action == 'bind_knowledge_item':
            return self.drama.bind_knowledge(db, value.get('project_id'), value)
        if action == 'precheck_image_requests':
            return self.precheck_image_requests(db, value)
        if action == 'create_asset_request':
            return self.create_asset_request(db, value)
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
        video = {}
        if not review_only:
            # 批量生成同样显式带引擎、参数和来源，进审核后随任务冻结。
            engine, engine_params, stage = self._video_engine(value)
            video = {'engine': engine, 'engine_params': engine_params, 'source': 'mcp'}
            value = {**value, 'stage': stage}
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
                    'wait': False, **video})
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

    # ------------------------------------------------------- 交稿前只检查
    def _stage_handoff_rows(self, db, result, value):
        """同一阶段、同一对象的审核交接记录；用于判断已有回执是否还能代表本次内容。"""
        target_id = result.get('target_id')
        stage = result.get('stage') or value.get('stage')
        rows = []
        for row in db.scalars(select(Entity).where(Entity.kind == REVIEW_REQUEST_KIND)):
            data = row.data or {}
            if data.get('stage') != stage or data.get('target_id') != target_id:
                continue
            if result.get('project_id') and data.get('project_id') not in (None, result['project_id']):
                continue
            rows.append(row)
        rows.sort(key=lambda row: row.created, reverse=True)
        return rows

    def _stage_review_state(self, db, result, value):
        """只检查的判定：已有回执也要按本次内容重新核对，区分检查通过/已收稿/已放行。"""
        rows = self._stage_handoff_rows(db, result, value)
        handoff = rows[0] if rows else None
        state = {'handoff_id': handoff.id if handoff is not None else None,
                 'handoff_revision': (handoff.data or {}).get('revision') if handoff is not None else None,
                 'receipt': None, 'state': 'passed', 'valid': True, 'checked_now': True,
                 'reason': '', 'stale': False}
        if handoff is not None and handoff.data.get('run_id'):
            run = db.get(Entity, handoff.data['run_id'])
            if run is not None and run.status == 'released':
                written = bool((run.data or {}).get('documents'))
                state.update({'state': 'written' if written else 'released',
                              'valid': False, 'checked_now': False,
                              'reason': '本轮已放行并写入项目，不能再按旧内容检查；如需修改请按运行主控台重跑'})
                return state
        if handoff is not None:
            same = (handoff.data.get('revision') == result.get('revision'))
            state.update({'state': 'received', 'valid': same,
                          'receipt': {'review_request_id': handoff.id,
                                      'revision': handoff.data.get('revision'),
                                      'status': handoff.data.get('status') or handoff.status},
                          'reason': ('本次正在审核同一修订，已有回执沿用；未签发新回执' if same
                                     else '已有回执针对修订 %s，当前稿件为修订 %s；旧回执不能用于本次内容，请按当前修订重新核对'
                                          % (handoff.data.get('revision'), result.get('revision'))),
                          'stale': not same})
            return state
        return state

    def check_stage_review(self, value):
        """阶段审核提交前只检查格式与完整性。

        与正式提交共用同一份交接检查（目标、采用版本、范围），只返回检查结果，
        不登记审核交接、不签发回执、不占审核次数、不推进流程。即使已有回执，
        也对本次输入重新检查，不直接按旧回执返回通过。
        """
        if self.stage_reviews is None:
            raise DramaError('NOT_IMPLEMENTED', '阶段审核未启用')
        stage = str(value.get('stage') or '').strip()
        if not stage:
            raise DramaError('INVALID_ARGUMENT', '请填写要提交审核的阶段',
                             field='stage', reason='不能为空',
                             allowed_values=list(REVIEW_TARGET_TYPES))
        if stage not in REVIEW_TARGET_TYPES:
            raise DramaError('INVALID_ARGUMENT', '检查阶段只能是写剧本、导演设计、转分镜或写提示词',
                             field='stage', reason='阶段不在允许范围',
                             allowed_values=list(REVIEW_TARGET_TYPES))
        target_field = 'prompt_id' if stage == '写提示词' else 'document_id'
        if not value.get(target_field):
            raise DramaError('INVALID_ARGUMENT', '请填写本集要送审的' + (
                '提示词' if target_field == 'prompt_id' else '稿件'),
                field=target_field, reason='不能为空')
        # submit=False 是正式提交之前的只读交接检查，写库动作全部跳过。
        with self.db.transaction() as db:
            result = self.stage_reviews.prepare(db, value)
            state = self._stage_review_state(db, result, value)
        check = {
            'stage': result.get('stage') or stage,
            'project_id': result.get('project_id'),
            'episode_id': result.get('episode_id'),
            'target_id': result.get('target_id'),
            target_field: result.get('target_id'),
            'revision': result.get('revision'),
            'status': result.get('status'),
            'already_delivered': bool(result.get('run_id')) or result.get('status') == 'released',
            'missing': [],
            'reason': result.get('reason') or '',
        }
        outcome = {'dry_run': True, 'valid': state['valid'],
                   'received': state['state'] == 'received', 'check': check,
                   'state': state['state'], 'state_label': CHECK_STATE_LABELS[state['state']],
                   'checked_now': state['checked_now'], 'stale_receipt': state['stale'],
                   'handoff': ({'review_request_id': state['handoff_id'],
                                'revision': state['handoff_revision']}
                               if state['handoff_id'] else None)}
        if state['receipt'] is not None:
            outcome['receipt'] = state['receipt']
        if not state['valid'] or not state['checked_now']:
            outcome['reason'] = state['reason']
            outcome['next_action'] = ('先按当前修订重新准备并提交，或先核对已有回执对应的是哪一版'
                                      if state['stale'] else
                                      '本轮已放行，如需修改请按运行主控台重跑；历史回执请按交接编号查询')
            return outcome
        outcome['reason'] = state['reason'] or '格式与完整性检查通过，未登记交接、未签发回执'
        outcome['next_action'] = '检查通过；正式提交时平台会再次核对身份、采用版本和范围并登记审核交接'
        return outcome

    def check_adopted_review(self, payload):
        """采用评审开工前只检查：核对审核交接、原作者和采用版本。

        只读校验，不建轮次、不写项目、不签发回执；交接已开工时提示继续原轮次。
        """
        review_id = payload.get('review_request_id')
        author = payload.get('author_session_id')
        conversation = payload.get('conversation')
        if not review_id:
            raise DramaError('INVALID_ARGUMENT', '请提供审核交接编号',
                             field='review_request_id', reason='不能为空')
        if not isinstance(author, str) or not author.strip():
            raise DramaError('INVALID_ARGUMENT', '请提供原作者子会话',
                             field='author_session_id', reason='不能为空')
        if not isinstance(conversation, str) or not conversation.strip():
            raise DramaError('INVALID_ARGUMENT', '采用评审开工须绑定 Harness 对话',
                             field='conversation', reason='不能为空')
        if len(author) > 128:
            raise DramaError('INVALID_ARGUMENT', '原作者子会话编号过长',
                             field='author_session_id', reason='最多 128 字')
        if author.strip() == conversation.strip():
            raise DramaError('INVALID_ARGUMENT', '原作者子会话不能与主对话相同',
                             field='author_session_id', reason='须为原作者实际子会话')
        with self.db.transaction() as db:
            row = db.get(Entity, review_id)
            if row is None or row.kind != REVIEW_REQUEST_KIND:
                raise DramaError('NOT_FOUND', '审核交接未登记', 404, field='review_request_id')
            data = row.data or {}
            stage = data.get('stage')
            kind = REVIEW_TARGET_TYPES.get(stage)
            if kind is None:
                raise DramaError('INVALID_ARGUMENT', '审核交接缺少可核对的阶段',
                                 field='review_request_id')
            if data.get('run_id'):
                run = db.get(Entity, data['run_id'])
                return {'dry_run': True, 'valid': True, 'check': {
                    'stage': stage, 'project_id': data.get('project_id'),
                    'episode_id': data.get('episode_id'), 'target_id': data.get('target_id'),
                    'revision': data.get('revision'), 'started': True,
                    'run_id': data.get('run_id'), 'status': run.status if run is not None else '',
                    'missing': []},
                    'next_action': '该审核交接已经开工，请在原轮次继续，不重复派工'}
            episode_id = data.get('episode_id') or ''
            if kind == 'prompt':
                target = self.drama._row(db, data.get('target_id'), 'drama_prompt')
                segment = self.drama._row(db, target.parent, 'drama_segment')
                episode_id = episode_id or segment.parent
                body = target.data.get('prompt') or ''
            else:
                target = self.drama._production_document(db, episode_id, data.get('target_id'), kind)
                body = target.data.get('draft') or ''
            actual = target.data.get('revision') or 1
            if data.get('revision') != actual:
                raise DramaError('CONFLICT', '交接后文稿版本有变化，请按当时的采用稿交接', 409,
                                 field='review_request_id',
                                 extra={'expected': data.get('revision'), 'current': actual})
            missing = []
            if not str(body).strip():
                missing.append('待审稿件正文为空')
            project_id = data.get('project_id') or ''
            if not project_id and episode_id:
                episode = db.get(Entity, episode_id)
                project_id = episode.parent if episode is not None else ''
            if self.definition and project_id:
                config = self.definition
                step_id = {'写剧本': config['production']['script']['review'],
                           '导演设计': config['director']['review'],
                           '转分镜': config['production']['storyboard']['review'],
                           '写提示词': config['production']['video_prompt']['review']}.get(stage)
                step = next((item for item in config['steps'] if item['id'] == step_id), None)
                if step is not None:
                    project = self._project(db, project_id)
                    rules, missing_rules = self._workflow_entry_rules(db, project, step['rules'])
                    missing.extend(missing_rules)
                    if not rules:
                        missing.append('审核规则尚不可用，无法生成审核条款')
            return {'dry_run': True, 'valid': not missing, 'check': {
                'stage': stage, 'project_id': project_id, 'episode_id': episode_id,
                'target_id': data.get('target_id'), 'revision': data.get('revision'),
                'started': False, 'missing': missing},
                'next_action': ('检查通过，可正式开工采用评审' if not missing
                                else '先补齐缺项，再正式开工采用评审')}

    # ------------------------------------------------ 导演工作流交稿前检查
    def _director_runs(self):
        """导演工作流服务实例：阶段审核或审核服务任一处挂上即可。"""
        for holder in (getattr(self, 'stage_reviews', None), getattr(self, 'reviews', None)):
            runs = getattr(holder, 'harness_reviews', None)
            if runs is not None:
                return runs
        return None

    # ------------------------------------------------ 派工身份恢复与任务定位
    def _dispatch_error(self, code, message, *, legacy=False, retryable=False, **extra):
        """身份/任务/停机错误：新入口给稳定原因码，旧入口保留原错误码并标 reason_code。"""
        next_action = extra.pop('next_action', None) or DISPATCH_REASON_NEXT.get(code, '请核对后重试')
        if legacy:
            legacy_code = LEGACY_REASON_CODES.get(code, code)
            return DramaError(legacy_code, message, DISPATCH_REASON_STATUS.get(code, 409),
                              extra={**extra, 'reason_code': code, 'next_action': next_action,
                                     'retryable': retryable})
        return dispatch_reason_error(code, message, retryable=retryable,
                                     next_action=next_action, **extra)

    def _stable_dispatch_error(self, exc, *, legacy=False):
        """把轮次侧旧错误码翻成身份/任务/档案原因码；已稳定的错误原样补下一步。"""
        code = getattr(exc, 'code', '') or ''
        message = getattr(exc, 'message', str(exc))
        extra = getattr(exc, 'extra', None) or {}
        # 轮次侧用原错误码保留兼容，真实原因放在 reason_code；授权与审核隔离原因优先采用。
        reason = extra.get('reason_code')
        if reason and reason in DISPATCH_REASON_NEXT:
            return self._dispatch_error(reason, message, legacy=legacy, **extra)
        if code in DISPATCH_REASON_NEXT or code in WORLD_RELEASE_CODES or code in (
                'WORKFLOW_STOPPED', 'WAITING_MATERIAL'):
            return self._dispatch_error(code, message, legacy=legacy, **extra)
        if code == 'NOT_FOUND':
            code = 'TASK_NOT_IN_RUN' if '任务' in message else 'RUN_NOT_FOUND'
            return self._dispatch_error(code, message, legacy=legacy)
        if code == 'SCOPE_MISMATCH':
            return self._dispatch_error(
                'AUTHOR_MISMATCH', message, legacy=legacy, **extra)
        if code == 'CONFLICT':
            if '尚未领取' in message:
                return self._dispatch_error('NOT_CLAIMED', message, legacy=legacy)
            if '暂停' in message or '废弃' in message:
                return self._dispatch_error('WORKFLOW_STOPPED', message, legacy=legacy)
        return exc

    def _existing_task_code(self, db, row, task):
        """取任务已登记的六位短编号；只查登记，不为查询补号。"""
        if task.get('code'):
            return task['code']
        runs = self._director_runs()
        short = getattr(runs, 'short_ids', None) or self.short_ids
        find = getattr(short, '_find', None)
        if not callable(find):
            return None
        try:
            return find(db, 'task', task['id'], row.parent)
        except Exception:  # noqa: BLE001 取展示编号失败不影响恢复结果
            return None

    def _existing_run_code(self, db, row):
        """取轮次已登记的六位短编号；只查登记，不为查询补号。"""
        if (row.data or {}).get('code'):
            return row.data['code']
        runs = self._director_runs()
        short = getattr(runs, 'short_ids', None) or self.short_ids
        find = getattr(short, '_find', None)
        if not callable(find):
            return None
        try:
            return find(db, 'run', row.id, row.parent)
        except Exception:  # noqa: BLE001 同上
            return None

    def _task_candidates(self, db, row, data, kind=None):
        """轮次内可核对的任务清单：只给任务短码与状态，不含正文和资料。"""
        items = []
        for task in (data.get('tasks') or [])[:20]:
            if kind and task.get('phase') != kind:
                continue
            items.append({'task_id': task['id'], 'task_code': self._existing_task_code(db, row, task),
                          'phase': task.get('phase'), 'state': task.get('state')})
        return items

    def _visible_run_fallback(self, data, conversation):
        """兼容回退：开工会话、当前调度者和本轮登记的身份可见，与提交授权范围一致。"""
        data = data or {}
        original, owner = data.get('conversation'), (data.get('dispatch_owner') or {}).get('agent_id')
        if original is None and owner is None:
            # 旧轮次或测试替身没有会话记录时以轮次服务已做的归属判定为准。
            return True
        return conversation in self._registered_identities(data)

    def _run_visible(self, runs, data, conversation):
        """轮次可见性优先用轮次侧判定（含原作者和审核员会话），缺方法时按旧口径回退。"""
        checker = getattr(runs, '_run_visible_for', None) if runs is not None else None
        if callable(checker):
            try:
                return bool(checker(data, conversation))
            except (TypeError, ValueError):
                pass
        return self._visible_run_fallback(data, conversation)

    def _caller_visible(self, runs, data, conversation, payload):
        """监督子会话等非归属调用者：由轮次侧按当前调度者匹配与登记关系判定。"""
        checker = getattr(runs, '_caller_allowed', None) if runs is not None else None
        if callable(checker):
            try:
                return bool(checker(data, conversation, payload))
            except (TypeError, ValueError):
                pass
        return False

    @staticmethod
    def _task_author(task):
        return task.get('author') or task.get('agent')

    @staticmethod
    def _takeover_generation(data):
        return int(((data or {}).get('dispatch_owner') or {}).get('takeovers') or 0)

    def _call_task(self, runs, data, task_id, db, row=None):
        """取轮次内任务：优先用轮次侧方法（短码、任务不在轮次的错误由平台给出）。"""
        method = getattr(runs, '_task', None)
        if method is None:
            raise DramaError('NOT_IMPLEMENTED', '导演工作流未提供任务解析')
        values = {'data': data, 'task_id': task_id, 'db': db}
        if row is not None and getattr(row, 'id', None):
            values['run_id'] = row.id
        call = _pass_supported(method, values)
        if call is not None:
            return method(**call)
        return method(data, task_id, db)

    # ------------------------------------------------ 交稿授权：身份解析与平台同一校验
    @staticmethod
    def _submission_identity(payload):
        """本次实际提交人：宿主会话标识优先，其次作者身份，最后调用对话。

        与轮次侧同一字段口径；交稿不再要求提交人等于任务原作者，只要属于本轮授权范围。
        """
        payload = payload or {}
        for key in SUBMISSION_IDENTITY_FIELDS:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _receipt_delivery(receipt):
        """回执里的实际提交人、原作者与自动接手关系；历史回执缺字段按原作者等于提交人展示。"""
        receipt = receipt if isinstance(receipt, dict) else {}
        changes = [item for item in receipt.get('writer_changes') or [] if isinstance(item, dict)]
        last = changes[-1] if changes else {}
        author = receipt.get('agent')
        submitted = receipt.get('submitted_by') or author
        original = receipt.get('original_author') or receipt.get('original_agent') or author
        takeover = None
        if last:
            takeover = {'from': last.get('from'), 'to': last.get('to') or submitted,
                        'reason': last.get('reason') or '交稿人自动登记',
                        'at': last.get('at'), 'generation': len(changes),
                        'automatic': bool(last.get('automatic'))}
        return {'submitted_by': submitted, 'original_author': original,
                'takeover': takeover, 'auto_takeover': bool(takeover),
                'writer_changes': changes}

    def _submission_task(self, runs, db, row, data, payload):
        """按任务短码或内部编号取本轮任务；优先复用轮次侧的同一解析方法。"""
        pick = getattr(runs, '_payload_task', None)
        if callable(pick):
            values = {'db': db, 'row': row, 'data': data, 'payload': payload, 'run_id': row.id}
            call = _pass_supported(pick, values)
            try:
                return pick(**call) if call is not None else pick(db, row, data, payload, row.id)
            except TypeError:
                pass
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
        ref = payload.get('task_id') or payload.get('task_code') or payload.get('_task_ref')
        try:
            return self._call_task(runs, data, ref, db, row)
        except DramaError as exc:
            raise self._stable_dispatch_error(exc) from None

    def _submission_scope(self, db, runs, payload, *, action='check'):
        """交稿/预检定位：任务短码反查所属轮次，授权与领取交给轮次侧同一校验器。

        身份取宿主会话标识或调用对话；与本轮无关的会话由轮次侧按轮次不存在拒绝，不在入口泄露。
        """
        conversation = payload.get('conversation') or self._submission_identity(payload) or ''
        submit = getattr(runs, '_submission_run', None)
        refs = []
        for key in ('_run_ref', '_task_ref', 'run_id'):
            value = payload.get(key)
            if isinstance(value, str) and value.strip() and value not in refs:
                refs.append(value)
        if callable(submit):
            last = None
            for ref in refs:
                values = {'db': db, 'run_id': ref, 'conversation': conversation,
                          'payload': payload}
                call = _pass_supported(submit, values)
                try:
                    row = submit(**call) if call is not None else submit(
                        db, ref, conversation, payload)
                except TypeError:
                    continue
                except DramaError as exc:
                    last = exc
                    continue
                data = deepcopy(row.data)
                task = self._submission_task(runs, db, row, data, payload)
                return {'run_id': row.id, 'task_id': task['id'], 'row': row,
                        'data': data, 'task': task}
            if refs and last is not None:
                raise self._stable_dispatch_error(last) from None
            # 没有可直接交给平台解析的编号：先只读定位，再用内部编号请平台复核授权。
            scope = self._resolve_dispatch_scope(db, runs, payload)
            values = {'db': db, 'run_id': scope['run_id'], 'conversation': conversation,
                      'payload': {**payload, 'task_id': scope['task_id']}}
            call = _pass_supported(submit, values)
            try:
                row = submit(**call) if call is not None else submit(
                    db, scope['run_id'], conversation, values['payload'])
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
            data = deepcopy(row.data)
            task = self._submission_task(runs, db, row, data, values['payload'])
            return {'run_id': row.id, 'task_id': task['id'], 'row': row,
                    'data': data, 'task': task}
        scope = self._resolve_dispatch_scope(db, runs, payload)
        # 旧平台没有提交授权方法：按同一登记口径只读核对，不放过无关会话和审核员越权。
        self._assert_dispatch_binding(scope['row'], scope['data'], scope['task'], payload,
                                      action=action)
        return scope

    def _director_row_task(self, db, runs, run_id, payload, *, legacy=False):
        """按轮次与任务编号取轮次、内容和任务，并把归属错误转成可读原因码。"""
        conversation = payload.get('conversation')
        try:
            row = runs._run(db, run_id, conversation)
        except DramaError as exc:
            if getattr(exc, 'code', '') != 'NOT_FOUND':
                raise
            target = run_id
            if short_ids.is_valid(run_id):
                record = self.short_ids.lookup(db, run_id)
                target = record['target_id'] if record and record.get('kind') == 'run' else None
            exists = db.get(Entity, target) if target else None
            if exists is not None and exists.kind == pipeline_runs.RUN_KIND:
                raise self._dispatch_error(
                    'DISPATCH_SESSION_MISMATCH',
                    '该轮次不由当前对话推进；请由原调度会话或当前接管者恢复', legacy=legacy) from None
            raise self._dispatch_error(
                'RUN_NOT_FOUND', '轮次不存在或已移除；请按轮次短编号确认所属轮次',
                legacy=legacy) from None
        data = deepcopy(row.data)
        task_id = payload.get('task_id')
        try:
            task = self._call_task(runs, data, task_id, db, row)
        except DramaError as exc:
            if getattr(exc, 'code', '') == 'NOT_FOUND':
                candidates = self._task_candidates(db, row, data)
                message = ('该任务不属于该轮次；请用该轮次内的任务短编号重新指定' if task_id
                           else '无法确定要处理的任务；请用任务短编号指定')
                raise self._dispatch_error('TASK_NOT_IN_RUN', message, legacy=legacy,
                                           candidates=candidates,
                                           run_code=self._existing_run_code(db, row)) from None
            raise self._stable_dispatch_error(exc, legacy=legacy) from None
        return row, data, task

    def _assert_dispatch_binding(self, row, data, task, payload, *, action, legacy=False):
        """核对本轮授权范围、领取记录、调度会话与接管代次；拒绝时给中文原因和下一步。"""
        if action in ('check', 'submit', 'stage'):
            label = {'check': '检查', 'submit': '交稿', 'stage': '暂存交稿'}[action]
            checker = getattr(self._director_runs(), '_check_submission_identity', None)
            if callable(checker):
                try:
                    checker(None, row, data, task, payload, action=label)
                except DramaError as exc:
                    raise self._stable_dispatch_error(exc, legacy=legacy) from None
            else:
                # 轮次侧尚未提供提交授权判定时，按同一登记口径做只读兼容回退，不放过无关会话。
                self._fallback_submission_authorization(row, data, task, payload, legacy=legacy)
            if action == 'stage':
                return
            if not (task.get('claimed_at') or task.get('state') in ('running', 'received')):
                raise self._dispatch_error(
                    'NOT_CLAIMED', '该任务尚未领取，不能正式交稿；先由调度会话领取',
                    legacy=legacy, field='task_id')
            if row.status not in ('running', 'released', 'paused') and task.get('state') != 'received':
                # 暂停分两种：可恢复暂停照常交稿；用户明确叫停时由轮次侧把迟到稿件
                # 保存为待处理内容，不在这里提前拒收，两者都不自动派工。
                raise self._dispatch_error(
                    'WORKFLOW_STOPPED', '本轮已结束或已废弃，不能交稿；如需改稿请走重跑',
                    legacy=legacy, field='run_id')
            return
        conversation = payload.get('conversation')
        if not self._run_visible(self._director_runs(), data, conversation):
            raise self._dispatch_error(
                'DISPATCH_SESSION_MISMATCH',
                '该轮次不由当前对话推进；请由原调度会话或当前接管者恢复', legacy=legacy)
        current = (data.get('dispatch_owner') or {}).get('agent_id') or data.get('conversation')
        generation = self._takeover_generation(data)
        declared_dispatcher = payload.get('dispatcher')
        if declared_dispatcher and current and declared_dispatcher != current:
            raise self._dispatch_error(
                'DISPATCH_SESSION_MISMATCH',
                '该轮次已由其他调度者接管，旧调度者不能继续推进', legacy=legacy,
                current_dispatcher=current, takeover_generation=generation)
        declared_generation = payload.get('takeover_generation')
        if declared_generation is not None and declared_generation != generation:
            raise self._dispatch_error(
                'DISPATCH_SESSION_MISMATCH',
                '接管代次已变化，请按当前接管者身份重新恢复', legacy=legacy,
                current_dispatcher=current, takeover_generation=generation)
        if action == 'view':
            return
        agent = payload.get('agent')
        if agent and task.get('agent') and agent != task.get('agent'):
            raise self._dispatch_error(
                'AUTHOR_MISMATCH', '领取与改派须由当前调度者发起；交稿请按本轮授权范围提交',
                legacy=legacy, field='agent', expected=task.get('agent'))
        author = payload.get('author') or payload.get('author_session_id')
        task_author = self._task_author(task)
        if author and task_author and author != task_author:
            raise self._dispatch_error(
                'AUTHOR_MISMATCH', '填写的作者与原任务记录不符；请在原任务或本轮登记身份下操作',
                legacy=legacy, field='author', expected=task_author)
        if action == 'submit' and not (
                task.get('claimed_at') or task.get('state') in ('running', 'received')):
            raise self._dispatch_error(
                'NOT_CLAIMED', '该任务尚未领取，不能正式交稿；先由调度会话领取', legacy=legacy,
                field='task_id')
        if action == 'submit' and row.status not in ('running', 'released', 'paused') and (
                task.get('state') != 'received'):
            raise self._dispatch_error(
                'WORKFLOW_STOPPED', '本轮已结束或已废弃，不能交稿；如需改稿请走重跑',
                legacy=legacy, field='run_id')

    def _fallback_submission_authorization(self, row, data, task, payload, *, legacy=False):
        """只读兼容回退：轮次侧缺少提交授权方法时，按本轮登记身份判定，不另写一套强绑定。

        本轮登记身份包括开工会话、当前调度者、各角色会话、任务责任人/领取人/改派接手人；
        独立审核员不能提交创作或返修稿；不在登记内的会话按无权处理。
        """
        submitter = self._submission_identity(payload)
        registered = list(self._registered_identities(data))
        # 当前任务记录本身也是本轮登记口径：任务责任人、领取人、原作者和改派接手人都可提交。
        for value in (self._task_author(task), task.get('agent'), task.get('original_agent'),
                      task.get('claim_agent')):
            if isinstance(value, str) and value not in registered:
                registered.append(value)
        if submitter is not None and submitter not in registered:
            raise self._dispatch_error(
                'SUBMITTER_NOT_AUTHORIZED',
                '本次提交人不在本轮授权范围内；请由原作者、主 Agent、当前调度者或本轮登记的责任人提交',
                legacy=legacy, submitted_by=submitter)
        reviewers = {value for role, value in (data.get('agents') or {}).items()
                     if str(role).startswith(REVIEWER_ROLE_PREFIX) and isinstance(value, str)}
        on_review_task = task.get('phase') in pipeline_runs.REVIEW_PHASES
        if on_review_task:
            try:
                pipeline_runs.assert_independent_review(data, task, submitter)
            except DramaError as error:
                raise self._stable_dispatch_error(error, legacy=legacy) from None
        if submitter in reviewers and not on_review_task:
            raise self._dispatch_error(
                'REVIEWER_CANNOT_CREATE',
                '本轮独立审核员不能提交创作或返修稿；请按其审核任务提交',
                legacy=legacy, submitted_by=submitter)

    @staticmethod
    def _registered_identities(data):
        """本轮登记过的身份：开工会话、当前调度者、各角色会话、任务责任/领取/改派接手人。"""
        identities = []

        def add(value):
            if isinstance(value, str) and value.strip() and value not in identities:
                identities.append(value)

        data = data or {}
        add(data.get('conversation'))
        add((data.get('dispatch_owner') or {}).get('agent_id'))
        for agent in (data.get('agents') or {}).values():
            add(agent)
        for task in data.get('tasks') or []:
            add(task.get('agent'))
            add(task.get('original_agent'))
            add(task.get('claim_agent'))
            for change in task.get('writer_changes') or []:
                add(change.get('from'))
                add(change.get('to'))
                add(change.get('by'))
            for entry in task.get('staging') or []:
                add(entry.get('author'))
                add(entry.get('submitted_agent'))
        return identities

    def _locate_platform_run(self, db, runs, run_ref, task_ref, payload, conversation):
        """优先用轮次侧定位方法：轮次长/短码或任务短码都能定位所属轮次。"""
        locate = getattr(runs, '_locate_run', None)
        if not callable(locate):
            return None
        for ref in (run_ref, task_ref):
            if not ref:
                continue
            values = {'db': db, 'run_id': ref, 'payload': payload}
            call = _pass_supported(locate, values)
            try:
                row = locate(**call) if call is not None else locate(db, ref, payload)
            except TypeError:
                row = locate(db, ref, payload)
            if row is not None and (self._run_visible(runs, row.data, conversation)
                                    or self._caller_visible(runs, row.data, conversation,
                                                            payload)):
                return row
        return None

    def _resolve_dispatch_scope(self, db, runs, payload):
        """定位要处理或要恢复的轮次与任务：任务短码定轮次，省略任务时唯一匹配自动关联。"""
        conversation = payload.get('conversation')
        project_id = payload.get('project_id')
        task_ref, run_ref = payload.get('task_id'), payload.get('run_id')
        task_hint, run_id, located = None, None, None
        # 优先交给轮次侧定位方法；缺方法或未命中时按同一口径只读兼容回退。
        located = self._locate_platform_run(db, runs, run_ref, task_ref, payload, conversation)
        if located is not None:
            run_id = located.id
            if isinstance(task_ref, str) and short_ids.is_valid(task_ref):
                record = self.short_ids.lookup(db, task_ref)
                task_hint = record['target_id'] if record else task_ref
            else:
                task_hint = task_ref
        if run_id is None:
            if isinstance(task_ref, str) and short_ids.is_valid(task_ref):
                record = self.short_ids.lookup(db, task_ref)
                if record is None:
                    raise self._dispatch_error('TASK_NOT_IN_RUN', '任务短编号不存在或已移除',
                                               candidates=[])
                task_hint = record['target_id']
            elif task_ref:
                task_hint = task_ref
            if isinstance(run_ref, str) and short_ids.is_valid(run_ref):
                record = self.short_ids.lookup(db, run_ref)
                if record is None:
                    raise self._dispatch_error('RUN_NOT_FOUND', '轮次短编号不存在或已移除')
                if record.get('kind') == 'task':
                    task_hint = task_hint or record['target_id']
                else:
                    run_id = record['target_id']
            elif run_ref:
                run_id = run_ref
        if run_id is None and task_hint:
            row = self._find_run_by_task(db, task_hint, conversation, project_id)
            if row is None:
                raise self._dispatch_error('RUN_NOT_FOUND', '未找到该任务所属的轮次；请确认任务短编号')
            run_id = row.id
        if run_id is None:
            matches = self._recoverable_matches(db, conversation, project_id, payload)
            if len(matches) > 1:
                raise self._dispatch_error(
                    'TASK_NOT_IN_RUN', '当前身份匹配到多个可恢复任务，请用任务短编号指定',
                    candidates=[{'task_id': task['id'],
                                 'task_code': self._existing_task_code(db, row, task),
                                 'phase': task.get('phase'), 'state': task.get('state')}
                                for row, task in matches[:20]])
            if not matches:
                raise self._dispatch_error(
                    'RUN_NOT_FOUND', '当前对话没有可恢复的派工任务；请提供轮次或任务短编号')
            row, task = matches[0]
            run_id = row.id
        row = db.get(Entity, run_id)
        if row is None or row.kind != pipeline_runs.RUN_KIND:
            raise self._dispatch_error('RUN_NOT_FOUND', '轮次不存在或已移除；请按轮次短编号确认')
        data = deepcopy(row.data)
        if not (self._run_visible(runs, data, conversation)
                or self._caller_visible(runs, data, conversation, payload)):
            raise self._dispatch_error(
                'DISPATCH_SESSION_MISMATCH',
                '该轮次不由当前对话推进；请由原调度会话或当前接管者恢复')
        tasks = data.get('tasks') or []
        if task_hint:
            task = next((item for item in tasks if item.get('id') == task_hint), None)
            if task is None:
                try:
                    task = self._call_task(runs, data, task_hint, db, row)
                except DramaError:
                    task = None
            if task is None:
                raise self._dispatch_error(
                    'TASK_NOT_IN_RUN', '该任务不属于该轮次；请用该轮次内的任务短编号重新指定',
                    candidates=self._task_candidates(db, row, data),
                    run_code=self._existing_run_code(db, row))
        else:
            active = [item for item in tasks if self._agent_matches(item, payload)
                      and item.get('state') in ('ready', 'running', 'received')]
            if len(active) > 1:
                raise self._dispatch_error(
                    'TASK_NOT_IN_RUN', '该轮次内匹配到多个任务，请用任务短编号指定',
                    candidates=self._task_candidates(db, row, data),
                    run_code=self._existing_run_code(db, row))
            if not active:
                raise self._dispatch_error(
                    'TASK_NOT_IN_RUN', '该轮次内没有可处理的任务；请确认任务短编号',
                    candidates=self._task_candidates(db, row, data),
                    run_code=self._existing_run_code(db, row))
            task = active[0]
        return {'run_id': row.id, 'task_id': task['id'], 'row': row, 'data': data, 'task': task}

    @staticmethod
    def _agent_matches(task, payload):
        """恢复匹配只按调用方声明的作者或领取人收窄，不猜身份。"""
        agent = payload.get('agent') or payload.get('author') or payload.get('author_session_id')
        if not agent:
            return True
        return agent in (task.get('agent'), task.get('author'), task.get('claim_agent'))

    def _find_run_by_task(self, db, task_id, conversation, project_id):
        """按任务内部编号找所属轮次；只返回对当前对话可见的轮次。"""
        query = select(Entity).where(Entity.kind == pipeline_runs.RUN_KIND)
        if project_id:
            query = query.where(Entity.parent == project_id)
        for row in db.scalars(query.order_by(Entity.created.desc()).limit(200)):
            if not self._run_visible(self._director_runs(), row.data, conversation):
                continue
            if any(task.get('id') == task_id for task in (row.data or {}).get('tasks') or []):
                return row
        return None

    def _recoverable_matches(self, db, conversation, project_id, payload):
        """当前对话可见、可恢复的轮次与任务：供省略任务时唯一匹配或列出候选。"""
        query = select(Entity).where(Entity.kind == pipeline_runs.RUN_KIND)
        if project_id:
            query = query.where(Entity.parent == project_id)
        matches = []
        for row in db.scalars(query.order_by(Entity.created.desc()).limit(200)):
            data = row.data or {}
            if not self._run_visible(self._director_runs(), data, conversation):
                continue
            if row.status in ('abandoned', 'deleted'):
                continue
            for task in data.get('tasks') or []:
                if task.get('state') in ('ready', 'running') and self._agent_matches(task, payload):
                    matches.append((row, task))
                    break
            if len(matches) > 20:
                break
        return matches

    def _delivery_mode(self, task):
        """交付方式：世界放行由插件收取最终正文，工具只做预检。"""
        return task.get('delivery') or ('document' if task.get('phase') in WORLD_RELEASE_PHASES
                                        else 'tool')

    def _recovery_category(self, row, data, task):
        if row.status == 'released':
            return 'released'
        if task.get('state') == 'received':
            return 'received'
        if task.get('waiting_material') or (data.get('waiting_material') or {}).get('task_id') == task.get('id'):
            return 'waiting_material'
        if row.status != 'running':
            return 'manual_stop'
        return 'running'

    def _binding_view(self, db, row, data, task):
        """派工绑定视图：字段口径与轮次侧 dispatch_binding 一致，缺字段按未提供处理。"""
        current = (data.get('dispatch_owner') or {}).get('agent_id') or data.get('conversation')
        category = self._recovery_category(row, data, task)
        claimed_at = task.get('claimed_at')
        claimed = bool(claimed_at or task.get('state') in ('running', 'received'))
        receipt = task.get('receipt') if isinstance(task.get('receipt'), dict) else {}
        delivery = self._receipt_delivery(receipt) if receipt else {}
        changes = [item for item in task.get('writer_changes') or [] if isinstance(item, dict)]
        submitted = (receipt.get('submitted_by') or (changes[-1].get('to') if changes else None)
                     or self._task_author(task))
        original = (task.get('original_agent') or receipt.get('original_author') or receipt.get('original_agent')
                    or self._task_author(task))
        return {'conversation': data.get('conversation'), 'run_id': row.id,
                'run_code': self._existing_run_code(db, row), 'task_id': task['id'],
                'task_code': self._existing_task_code(db, row, task),
                'author': self._task_author(task), 'original_author': original,
                'submitted_by': submitted, 'takeover': delivery.get('takeover'),
                'dispatcher': current,
                'takeover_generation': self._takeover_generation(data),
                'writer_generation': len(changes),
                # 派工代次、任务要求的交法、最近实际渠道与唯一交稿动作与轮次侧同一口径。
                'dispatch_generation': task.get('dispatch_generation')
                                       or (task.get('dispatch_binding') or {}).get('dispatch_generation'),
                'required_delivery': self._delivery_mode(task),
                'last_channel': task.get('last_delivery_channel'),
                'claimed': claimed, 'claimed_at': claimed_at,
                'delivery_mode': self._delivery_mode(task), 'state': task.get('state'),
                'established_at': task.get('assigned_at') or claimed_at, 'expired': False,
                'run_status': row.status, 'phase': task.get('phase'),
                'category': category, 'category_label': PRECHECK_STATE_LABELS.get(category, category),
                'auto_dispatch_allowed': category == 'running' and task.get('state') == 'ready'}

    @staticmethod
    def _flatten_binding(view, binding, payload):
        """把派工绑定字段平铺到恢复结果顶层，供调用方按字段名直接读取。"""
        result = {**view, 'binding': binding, 'dispatch_binding': binding}
        for key in ('conversation', 'run_id', 'run_code', 'task_id', 'task_code', 'author',
                    'original_author', 'submitted_by', 'takeover', 'dispatcher',
                    'writer_generation', 'takeover_generation', 'dispatch_generation',
                    'required_delivery', 'last_channel', 'submit_action', 'requested_delivery',
                    'claimed', 'claimed_at', 'delivery_mode', 'state', 'established_at',
                    'expired'):
            if key in binding:
                result.setdefault(key, binding[key])
        author = payload.get('author') or payload.get('author_session_id')
        result['author_matches'] = (None if not author or not binding.get('author')
                                    else author == binding['author'])
        result.setdefault('recovery_category', result.get('status'))
        result.setdefault('recovery_category_label', result.get('status_label'))
        return result

    def _enrich_binding_view(self, db, runs, payload, binding):
        """平台恢复视图缺实际提交人/原作者/接手关系时，按本地只读口径补齐，不覆盖已有值。"""
        try:
            scope = self._resolve_dispatch_scope(db, runs, payload)
        except DramaError:
            return binding
        derived = self._binding_view(db, scope['row'], scope['data'], scope['task'])
        return {**derived, **(binding or {})}

    def delivery_candidates(self, db, payload):
        """MCP 查询有效候选：定位与授权交给轮次侧，平台只返回候选与确认状态。"""
        runs = self._director_runs()
        if runs is None or not callable(getattr(runs, 'candidates', None)):
            raise DramaError('NOT_IMPLEMENTED', '导演工作流未启用，暂不能查询候选稿', 503)
        payload = dict(payload or {})
        identity = self._submission_identity(payload)
        conversation = payload.get('conversation') or identity or ''
        if not conversation:
            raise DramaError('INVALID_ARGUMENT', '查询候选须提供当前会话或提交人身份',
                             field='conversation')
        payload['conversation'] = conversation
        if identity and not payload.get('agent'):
            payload['agent'] = identity
        scope = self._submission_scope(db, runs, payload)
        try:
            return runs.candidates(scope['run_id'], conversation,
                                   {**payload, 'run_id': scope['run_id'],
                                    'task_id': scope['task_id']})
        except DramaError as exc:
            raise self._stable_dispatch_error(exc) from None

    def recovery_view(self, db, payload):
        """任务级恢复查询：已知任务短码定位轮次；省略任务唯一匹配自动关联，多项匹配列候选。"""
        runs = self._director_runs()
        if runs is None:
            raise DramaError('NOT_IMPLEMENTED', '导演工作流未启用，暂不能查询派工绑定')
        conversation = payload.get('conversation')
        if not isinstance(conversation, str) or not conversation.strip():
            raise DramaError('INVALID_ARGUMENT', '恢复派工须绑定当前 Harness 对话',
                             field='conversation', reason='不能为空')
        conversation = conversation.strip()
        payload = {**payload, 'conversation': conversation}
        recover = getattr(runs, 'recover', None)
        if callable(recover):
            # 优先调用轮次侧恢复查询：定位、身份、领取与接管代次由平台统一判定。
            run_ref = (payload.get('run_id') or payload.get('_run_ref')
                       or payload.get('_task_ref') or payload.get('task_id'))
            values = {'run_id': run_ref, 'conversation': conversation, 'payload': payload}
            call = _pass_supported(recover, values)
            if call is not None and run_ref:
                view = recover(**call)
                binding = dict((view or {}).get('dispatch_binding') or {})
                # 视图补实际提交人与原作者：平台旧绑定没有这两项时只读补齐，不覆盖平台值。
                missing = {'submitted_by', 'original_author', 'takeover'} - set(binding)
                if missing:
                    binding = self._enrich_binding_view(db, runs, payload, binding)
                    if isinstance(view, dict):
                        view = {**view, 'dispatch_binding': binding}
                return self._flatten_binding(view, binding, payload)
        scope = self._resolve_dispatch_scope(db, runs, payload)
        row, data, task = scope['row'], scope['data'], scope['task']
        self._assert_dispatch_binding(row, data, task, payload, action='view')
        view = self._binding_view(db, row, data, task)
        view['next_action'] = {
            'running': '可继续：先领取或按原交付方式补交，不另开轮次',
            'manual_stop': '本轮人工停机；按运行主控台恢复原轮次后再继续',
            'waiting_material': '等待补料；补齐后由原任务继续，不另开轮次',
            'received': '任务已收稿；核对正式回执，停止重复提交',
            'released': '本轮已放行；如需修改请按运行主控台重跑',
        }.get(view['category'], '核对任务短码与当前身份后再继续')
        return self._flatten_binding(view, view, payload)

    # ------------------------------------------------ 世界放行同一校验器
    def _world_view(self, db, runs, row, data, task, payload, final=None):
        """调用世界模块只读发布校验器；缺方法时如实说明未覆盖，不冒充通过。"""
        validator = world_release_validator()
        if validator is None:
            return {'available': False, 'valid': False,
                    'errors': [{'code': 'WORLD_VALIDATOR_MISSING', 'step': 'world_release',
                                'field': 'world', 'location': '物理世界整理',
                                'reason': '平台尚未提供完整的世界放行校验器，只完成格式检查，不能认定可放行'}],
                    'actions': [{'code': 'REOPEN_WITH_NEW_VERSION',
                                 'reason': '升级到带世界发布校验的平台版本后重新预检'}],
                    'diff': {}}
        author = (payload.get('author') or payload.get('author_session_id')
                  or payload.get('agent'))
        values = {'drama': self.drama, 'db': db, 'row': row, 'data': data, 'final': final,
                  'author': author, 'task': task}
        call = _pass_supported(validator, values)
        try:
            view = validator(**call) if call is not None else validator(
                self.drama, db, row, data, final)
        except DramaError:
            raise
        except TypeError:
            view = validator(self.drama, db, row, data, final)
        if not isinstance(view, dict):
            return {'available': False, 'valid': False, 'errors': [{
                'code': 'WORLD_VALIDATOR_INVALID', 'step': 'world_release', 'field': 'world',
                'location': '物理世界整理', 'reason': '世界校验器返回了无法识别的结果'}], 'actions': [], 'diff': {}}
        view.setdefault('available', True)
        return view

    @staticmethod
    def _world_error_detail(view):
        """取第一处世界错误的稳定 code、位置、中文原因和允许动作。"""
        errors = view.get('errors') or []
        first = errors[0] if errors and isinstance(errors[0], dict) else {}
        code = first.get('code') or 'WORLD_RELEASE_INVALID'
        actions = view.get('actions') or []
        labels = [WORLD_ACTION_LABELS.get(item.get('code'), item.get('reason') or item.get('code'))
                  for item in actions if isinstance(item, dict)]
        return {'code': code, 'field': first.get('field'), 'step': first.get('step'),
                'location': first.get('location'), 'reason': first.get('reason') or '世界放行资料未通过发布校验',
                'allowed_actions': labels,
                'next_action': DISPATCH_REASON_NEXT.get(code) or (
                    '允许的处理：' + '、'.join(labels) if labels else '按失败位置和原因修正后重新预检')}

    def _world_precheck(self, run_id, payload, base, *, legacy=False):
        """世界放行只检查：与正式发布同一校验器，不写库、不占回执，返回新差异。

        轮次侧检查已带世界校验结果时直接采用（同一校验器只跑一次）；只有旧平台缺少
        世界校验信息时才回退到世界模块只读校验器，缺失时如实说明未覆盖。
        """
        if not base.get('checked_now') or base.get('state') in ('received', 'released', 'written'):
            return base
        phase = (base.get('checked') or {}).get('phase')
        world_check = base.get('world_check') if isinstance(base.get('world_check'), dict) else None
        if world_check is not None:
            diff = world_check.get('diff') or {}
            preview = (world_check.get('reuse_preview')
                       if isinstance(world_check.get('reuse_preview'), dict) else None)
            view = {'valid': bool(world_check.get('valid', True)),
                    'errors': world_check.get('errors') or [], 'diff': diff,
                    'actions': world_check.get('actions') or [], 'available': True}
            precheck = {'world': view, 'world_check': world_check,
                        'errors': view['errors'], 'actions': view['actions'], 'diff': diff,
                        'reuse_preview': preview,
                        'preview_version': world_check.get('preview_version'),
                        'blockers': world_check.get('blockers') or [],
                        'precheck_token': base.get('precheck_token')
                        or diff.get('input_fingerprint')}
            if view['valid']:
                return {**base, **precheck, 'valid': True, 'received': False,
                        'state': 'prechecked',
                        'state_label': PRECHECK_STATE_LABELS['prechecked'],
                        'reason': ('仅预检，未收稿：世界放行资料已按正式发布同一校验器核对，'
                                   '未写入档案、未签发回执'),
                        'next_action': ('预检通过；正式提交仍由平台按同一校验器复核，'
                                        '资料变化会返回新差异')}
            detail = self._world_error_detail(view)
            return {**base, **precheck, 'valid': False, 'code': detail['code'],
                    'reason': detail['reason'], 'location': detail['location'],
                    'field': detail['field'], 'allowed_actions': detail['allowed_actions'],
                    'next_action': detail['next_action']}
        if base.get('precheck') and phase not in WORLD_RELEASE_PHASES:
            return base
        runs = self._director_runs()
        with self.db.transaction() as db:
            row, data, task = self._director_row_task(db, runs, run_id, payload, legacy=legacy)
            if task.get('phase') not in WORLD_RELEASE_PHASES:
                return base
            final = None
            try:
                if hasattr(runs, '_normalize_result'):
                    normalized = runs._normalize_result(data, task, payload.get('result'))
                    final = delivery_check_result(task, normalized, data)
            except Exception:  # noqa: BLE001 取不到候选时交给世界校验器按原数据预检
                final = None
            view = self._world_view(db, runs, row, data, task, payload, final)
            preview = None
            if not view.get('valid'):
                reuse = getattr(runs, '_world_reuse_preview', None)
                if callable(reuse):
                    preview = reuse(db, row, data, task, final)
        detail = self._world_error_detail(view)
        precheck = {'world': view, 'errors': view.get('errors') or [],
                    'actions': view.get('actions') or [], 'diff': view.get('diff') or {},
                    'reuse_preview': preview if isinstance(preview, dict) else None,
                    'preview_version': (preview or {}).get('preview_version')
                    if isinstance(preview, dict) else None,
                    'blockers': (preview or {}).get('blockers') if isinstance(preview, dict) else None,
                    'precheck_token': (view.get('diff') or {}).get('input_fingerprint')}
        if view.get('valid'):
            return {**base, **precheck, 'valid': True, 'received': False,
                    'state': 'prechecked', 'state_label': PRECHECK_STATE_LABELS['prechecked'],
                    'reason': ('仅预检，未收稿：世界放行资料已按正式发布同一校验器核对，'
                               '未写入档案、未签发回执'),
                    'next_action': '预检通过；正式提交仍由平台按同一校验器复核，资料变化会返回新差异'}
        return {**base, **precheck, 'valid': False, 'code': detail['code'],
                'reason': detail['reason'], 'location': detail['location'],
                'field': detail['field'], 'allowed_actions': detail['allowed_actions'],
                'next_action': detail['next_action']}

    # ------------------------------------------------ 导演工作流交稿前只检查
    def check_director_submission(self, run_id, payload, *, legacy=True):
        """导演工作流交稿前只检查：已有回执也要对本次输入重新检查。

        返回区分检查通过、已预检（未收稿）、已收稿、已放行、已写入项目；只检查不保存交付、
        不签发回执、不推进流程。世界放行走与正式发布相同的校验器。
        """
        result = self._director_check_core(run_id, payload, legacy=legacy)
        return self._world_precheck(run_id, payload, result, legacy=legacy)

    def _director_check_core(self, run_id, payload, *, legacy=True):
        runs = self._director_runs()
        if runs is None:
            raise DramaError('NOT_IMPLEMENTED', '导演工作流未启用')
        payload = dict(payload or {})
        if not payload.get('conversation'):
            identity = self._submission_identity(payload)
            if identity:
                payload['conversation'] = identity
        conversation = payload.get('conversation')
        if not isinstance(conversation, str) or not conversation.strip():
            raise DramaError('INVALID_ARGUMENT',
                             '无法确认本次提交人：平台按宿主会话标识或调用对话核对授权范围',
                             field='conversation', reason='不能为空')
        payload['conversation'] = conversation.strip()
        if payload.get('result') is None:
            raise DramaError('INVALID_ARGUMENT', '只检查也要交本次完整正文，不能只传检查请求',
                             field='result', reason='不能为空')
        with self.db.transaction() as db:
            if payload.get('run_id') or payload.get('_task_ref') or payload.get('_run_ref'):
                scope = self._submission_scope(db, runs, payload, action='check')
                row, data, task = scope['row'], scope['data'], scope['task']
            else:
                # 旧入口按显式轮次编号进入：定位与授权沿用原路径，口径与平台一致。
                row, data, task = self._director_row_task(db, runs, run_id, payload,
                                                          legacy=legacy)
                self._assert_dispatch_binding(row, data, task, payload, action='check',
                                              legacy=legacy)
            run_status = row.status
            received = task.get('state') == 'received'
            fingerprint = task.get('fingerprint')
            receipt = deepcopy(pipeline_runs.current_receipt(task))
            receipt_view = getattr(runs, '_receipt_view', None)
            if receipt and callable(receipt_view):
                # 按轮次快照同一口径补齐两类内容指纹，历史回执也可与本次预检直接比对。
                receipt = deepcopy(receipt_view(task))
            written = bool(data.get('documents'))
            checked = {'phase': task['phase'], 'task_id': task['id'], 'state': task['state'],
                       'task_code': self._existing_task_code(db, row, task),
                       'run_code': self._existing_run_code(db, row)}
        receipt_fields = self._receipt_delivery(receipt) if receipt else {}
        if run_status == 'released':
            state = 'written' if written else 'released'
            reason = ('本轮已放行并写入项目，不能再检查或改写新内容；如需修改请按运行主控台重跑'
                      if written else
                      '本轮已放行，不能再检查或改写新内容；如需修改请按运行主控台重跑')
            return {'valid': False, 'received': received, 'checked_now': False, 'state': state,
                    'state_label': CHECK_STATE_LABELS[state], 'check': checked,
                    'receipt': receipt, 'check_only': True, **receipt_fields, 'reason': reason,
                    'next_action': '按交接编号查询历史回执；需要修改时按运行主控台重跑'}
        if run_status != 'running':
            stop = pipeline_runs.user_stop_state(data)
            if received:
                return {'valid': False, 'received': True, 'checked_now': False, 'state': 'received',
                        'state_label': PRECHECK_STATE_LABELS.get('received', '已收稿'),
                        'check': checked, 'receipt': receipt, 'check_only': True,
                        **receipt_fields, 'run_status': run_status, 'stale_receipt': False,
                        'reason': '该任务已收稿；本轮已暂停或已结束，旧回执仍可只读查询',
                        'next_action': '按交接编号查询历史回执；如需改稿请按运行主控台重跑'}
            if stop['stopped']:
                return {'valid': False, 'received': False, 'checked_now': False,
                        'state': 'manual_stop',
                        'state_label': PRECHECK_STATE_LABELS.get('manual_stop', '人工停机'),
                        'check': checked, 'receipt': None, 'check_only': True, **receipt_fields,
                        'run_status': run_status, 'stale_receipt': True,
                        'user_stopped': True, 'stop': stop, 'code': 'WORKFLOW_STOPPED',
                        'reason_code': 'USER_STOPPED',
                        'reason': '本轮已由用户明确叫停，不是可恢复的暂停：暂不能收稿；'
                                  '迟到稿件只会保存为待处理内容',
                        'next_action': '需要用户在主对话明确继续（恢复调度）后再交稿'}
            # 待补料、超时、断线等可恢复暂停：交稿照常，先按同一检查器预检。
        if not received:
            result = runs.check(row.id, conversation,
                                {**payload, 'run_id': row.id, 'task_id': task['id']})
            if result.get('reason_code') in ('CANDIDATE_CONFIRMATION_REQUIRED',
                                             'CANDIDATE_SELECTION_MISMATCH',
                                             'CANDIDATE_SET_CHANGED'):
                # 候选未确认、选择不符或候选集变化：正文本身可能合法，不能报“预检通过”，
                # 也不能当成坏稿；原样返回候选与当前集合版本，作者确认后再提交。
                return {**result, 'valid': False, 'received': False, 'checked_now': True,
                        'receipt': None, 'check_only': True,
                        'state': result.get('state') or 'multiple',
                        'state_label': ('待作者确认采用哪份候选'
                                        if result.get('reason_code') == 'CANDIDATE_CONFIRMATION_REQUIRED'
                                        else '候选需重新确认'),
                        'delivery_mode': result.get('delivery_mode') or self._delivery_mode(task),
                        'reason': result.get('reason'),
                        'next_action': result.get('next_action') or '请先查询并明确确认候选后再提交'}
            phase = (result.get('checked') or {}).get('phase') or task.get('phase')
            prechecked = bool(result.get('precheck')) or bool(result.get('precheck_token'))
            state = 'prechecked' if prechecked else 'passed'
            response = {**result, 'received': bool(result.get('received')),
                        'state': state,
                        'state_label': (PRECHECK_STATE_LABELS['prechecked'] if prechecked
                                        else CHECK_STATE_LABELS['passed']),
                        'checked_now': True, 'receipt': result.get('receipt'),
                        'check_only': True,
                        'delivery_mode': result.get('delivery_mode') or self._delivery_mode(task)}
            response.setdefault('reason', '格式与完整性检查通过，未保存交付也未签发回执')
            response.setdefault('next_action',
                                '正式交稿时平台会再次核对身份、版本和内容并签发回执')
            if prechecked and phase in WORLD_RELEASE_PHASES:
                response.setdefault('reason',
                                    '仅预检，未收稿：世界放行资料按正式发布同一校验器核对，未写入档案、未签发回执')
            return response
        # 已收稿：旧回执不能替代本次判定；先按同一检查器复核本次输入，再比较内容是否同一份。
        verdict_fn = getattr(runs, 'submission_content_verdict', None)
        verdict = verdict_fn(data, task, payload['result']) if callable(verdict_fn) else None
        # 已签稿只比较内容，不套用后来新增的跨批规则，也不重复累计批次。
        if verdict is None:
            normalized = runs._normalize_result(data, task, payload['result'])
            delivery_check_result(task, normalized, data)
            current_fingerprint = delivery_digest(normalized)
        else:
            current_fingerprint = verdict.get('submitted_fingerprint') or delivery_digest(payload['result'])
        same_content = bool(verdict['same_content']) if verdict is not None \
            else current_fingerprint == fingerprint
        # 已收稿件的两类内容指纹与轮次快照回执同名返回，插件可直接比对，不必自己换算。
        received_raw = ((verdict or {}).get('raw_fingerprint')
                        or (verdict or {}).get('received_fingerprint') or fingerprint)
        received_normalized = ((verdict or {}).get('normalized_fingerprint')
                               or (verdict or {}).get('received_normalized_fingerprint')
                               or task.get('result_fingerprint') or fingerprint)
        if not same_content:
            received_fingerprint = (verdict or {}).get('received_fingerprint') or fingerprint
            submitted_fingerprint = (verdict or {}).get('submitted_fingerprint') or current_fingerprint
            return {'valid': False, 'received': False, 'checked_now': True, 'state': 'received',
                    'state_label': CHECK_STATE_LABELS['received'], 'check': checked,
                    'receipt': None, 'received_receipt': receipt, 'check_only': True,
                    'stale_receipt': True, 'already_received': True,
                    'same_content': False, 'content_match': 'different',
                    'reason_code': 'CONTENT_MISMATCH',
                    'raw_fingerprint': received_raw,
                    'normalized_fingerprint': received_normalized,
                    **({'content_verdict': verdict} if verdict is not None else {}),
                    'conflict': {'code': 'ALREADY_RECEIVED',
                                 'message': '本次正文与已收稿内容不同，旧回执不能用于新内容',
                                 'received_fingerprint': received_fingerprint,
                                 'submitted_fingerprint': submitted_fingerprint},
                    'reason': '该任务已收的是另一份稿子，本次内容与已收内容不同；'
                              '不能按已收稿通过，旧回执也不能用于本次内容',
                    'next_action': '核对是否应交给原任务；' + pipeline_runs.received_action(task)}
        return {'valid': True, 'received': True, 'checked_now': True, 'state': 'received',
                'state_label': CHECK_STATE_LABELS['received'], 'check': checked,
                'receipt': receipt, 'check_only': True, 'stale_receipt': False,
                'same_content': True, 'content_match': 'same',
                'raw_fingerprint': received_raw,
                'normalized_fingerprint': received_normalized,
                **({'content_verdict': verdict} if verdict is not None else {}),
                **receipt_fields,
                'reason': '本次正文与已收内容一致；沿用原回执，不签发新回执',
                'next_action': '已收稿，无需重复提交'}

    # ------------------------------------------------ MCP 任务恢复、预检与正式提交
    def director_route_guard(self, run_id, payload, action):
        """旧导演工作流路由的入口校验：保留原端点与请求形状，补身份、领取和接管核对。"""
        runs = self._director_runs()
        if runs is None or not isinstance(payload, dict):
            return payload
        conversation = payload.get('conversation')
        if not isinstance(conversation, str) or not conversation.strip():
            return payload
        with self.db.transaction() as db:
            row, data, task = self._director_row_task(db, runs, run_id, payload, legacy=True)
            self._assert_dispatch_binding(row, data, task, payload, action=action, legacy=True)
            return {**payload, 'run_id': row.id, 'task_id': task['id'],
                    'conversation': conversation.strip()}

    def director_task_action(self, action, payload):
        """MCP 派工任务动作：交稿只需任务短码和正文，定位、身份与授权交给平台同一校验器。"""
        runs = self._director_runs()
        if runs is None:
            raise DramaError('NOT_IMPLEMENTED', '导演工作流未启用，暂不能校验或提交派工任务')
        payload = dict(payload or {})
        # MCP 入口的实际传输渠道由平台登记：与插件聊天收件、工具补交区分开，
        # 两个入口重复通知同一份交付时按同一任务与内容指纹识别，不各记一次正式收稿。
        payload.setdefault('delivery_channel',
                           'mcp_claim' if action == 'claim' else 'mcp_submit')
        payload.setdefault('message_source', 'mcp')
        identity = self._submission_identity(payload)
        if action == 'confirm_reassign':
            target = (payload.get('conversation') or payload.get('agent')
                      or identity)
            if not isinstance(target, str) or not target.strip():
                raise DramaError('INVALID_ARGUMENT', '确认接手须提供目标真实会话',
                                 field='conversation', reason='不能为空')
            payload = {**payload, 'conversation': target.strip()}
            with self.db.transaction() as db:
                row = runs._locate_run(db, payload.get('run_id') or payload.get('task_code')
                                       or payload.get('task_id'), payload)
            if row is None:
                raise self._dispatch_error('RUN_NOT_FOUND', '轮次不存在或已移除')
            try:
                return runs.confirm_reassign(row.id, target.strip(), payload)
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
        if action == 'watch':
            conversation = (payload.get('conversation') or payload.get('dispatcher')
                            or identity)
            if not isinstance(conversation, str) or not conversation.strip():
                raise DramaError('INVALID_ARGUMENT', '登记监督须提供当前会话',
                                 field='conversation', reason='不能为空')
            payload = {**payload, 'conversation': conversation.strip()}
            with self.db.transaction() as db:
                scope = self._resolve_dispatch_scope(db, runs, payload)
            payload = {**payload, 'run_id': scope['run_id']}
            try:
                return runs.watch(scope['run_id'], payload['conversation'], payload)
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
        if action == 'ack_notices':
            conversation = (payload.get('conversation') or payload.get('dispatcher')
                            or identity)
            if not isinstance(conversation, str) or not conversation.strip():
                raise DramaError('INVALID_ARGUMENT', '确认恢复通知须提供当前调度会话',
                                 field='conversation', reason='不能为空')
            payload = {**payload, 'conversation': conversation.strip()}
            with self.db.transaction() as db:
                row = runs._locate_run(
                    db, payload.get('run_id') or payload.get('run_code')
                    or payload.get('task_code') or payload.get('task_id'), payload)
            if row is None:
                raise self._dispatch_error('RUN_NOT_FOUND', '轮次不存在或已移除')
            try:
                return runs.ack_notices(row.id, conversation.strip(), payload)
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
        if action in ('check', 'submit') and payload.get('result') is None:
            raise DramaError('INVALID_ARGUMENT', '请交本次完整正文，不能只传检查或提交请求',
                             field='result', reason='不能为空')
        if action == 'claim':
            conversation = (payload.get('conversation') or payload.get('dispatcher')
                            or identity)
            if not isinstance(conversation, str) or not conversation.strip():
                raise DramaError('INVALID_ARGUMENT', '领取或改派须由当前调度会话发起',
                                 field='conversation', reason='不能为空')
            payload = {**payload, 'conversation': conversation.strip()}
            with self.db.transaction() as db:
                scope = self._resolve_dispatch_scope(db, runs, payload)
            payload = {**payload, 'run_id': scope['run_id'], 'task_id': scope['task_id']}
            try:
                return runs.claim(scope['run_id'], payload['conversation'], payload)
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
        if not identity:
            raise DramaError(
                'INVALID_ARGUMENT',
                '无法确认本次提交人：交稿只需任务短码和正文，平台还需宿主会话标识（agent）'
                '或本轮所属对话来核对授权范围',
                field='agent', reason='不能为空')
        payload = {**payload,
                   'conversation': (payload.get('conversation') or identity)}
        if not payload.get('agent'):
            payload['agent'] = identity
        with self.db.transaction() as db:
            scope = self._submission_scope(db, runs, payload)
        payload = {**payload, 'run_id': scope['run_id'], 'task_id': scope['task_id']}
        if action == 'confirm_candidate':
            try:
                return runs.confirm_candidate(scope['run_id'], payload['conversation'], payload)
            except DramaError as exc:
                raise self._stable_dispatch_error(exc) from None
        if action == 'check':
            return self._check_director_task(runs, scope['run_id'], payload)
        if action == 'world_reuse':
            return self._confirm_world_reuse(runs, scope['run_id'], payload)
        return self._submit_director_task(runs, scope['run_id'], payload)

    def _confirm_world_reuse(self, runs, run_id, payload):
        """放行任务内确认沿用档案：调用轮次侧同一确认动作，返回确认记录、阻塞项与新差异。"""
        confirm = getattr(runs, 'confirm_world_reuse', None)
        if not callable(confirm):
            raise DramaError('NOT_IMPLEMENTED', '平台尚未提供档案确认动作，暂时只能按预检差异修正',
                             503, extra={'reason_code': 'NOT_IMPLEMENTED'})
        try:
            result = confirm(run_id, payload.get('conversation'), payload)
        except DramaError as exc:
            if getattr(exc, 'code', '') in WORLD_RELEASE_CODES:
                extra = getattr(exc, 'extra', None) or {}
                preview = extra.get('reuse_preview') or extra.get('preview') or {}
                return self._world_reuse_view({
                    'confirmed': False, 'valid': False,
                    'code': exc.code, 'reason': exc.message,
                    'errors': extra.get('errors') or [],
                    'diff': extra.get('diff') or {},
                    'actions': extra.get('actions') or [],
                    'blockers': extra.get('blockers') or preview.get('blockers') or [],
                    'preview_version': extra.get('preview_version') or preview.get('preview_version'),
                    'reuse_preview': preview or None,
                    'next_action': extra.get('next_action')
                    or DISPATCH_REASON_NEXT.get(exc.code)})
            raise self._stable_dispatch_error(exc) from None
        return self._world_reuse_view(result)

    def _world_reuse_view(self, result):
        """把确认结果整理成模型可读口径：状态、确认记录、仍阻塞项与下一步。"""
        result = result if isinstance(result, dict) else {}
        confirmed = bool(result.get('confirmed'))
        blockers = [item for item in result.get('blockers') or [] if isinstance(item, dict)]
        preview = result.get('reuse_preview') if isinstance(result.get('reuse_preview'), dict) \
            else None
        view = {**result,
                'confirmed': confirmed,
                'valid': bool(result.get('valid', confirmed)),
                'state': 'world_reuse_confirmed' if confirmed else 'world_conflict',
                'state_label': ('沿用已确认' if confirmed else '档案冲突待确认'),
                'blockers': blockers,
                'blocker_count': len(blockers),
                'preview_version': result.get('preview_version'),
                'reuse_preview': preview,
                'reuse_confirmed': confirmed,
                'already_confirmed': bool(result.get('already_confirmed')),
                'next_action': result.get('next_action') or (
                    '确认已记录；正式提交时平台按同一校验器复核'
                    if confirmed else
                    '按预检返回的候选档案、当前版本与依据逐项确认沿用；不要按名称自动合并或新建重名档案')}
        if not confirmed:
            detail = self._world_error_detail({'errors': result.get('errors') or [{
                'code': result.get('code') or 'WORLD_ASSET_CONFLICT',
                'location': result.get('location'), 'reason': result.get('reason')}]})
            view.update({'code': result.get('code') or detail['code'],
                         'reason': result.get('reason') or detail['reason'],
                         'allowed_actions': result.get('allowed_actions') or detail['allowed_actions']})
        return view

    def _check_director_task(self, runs, run_id, payload):
        """MCP 世界放行/导演任务预检：只验不收，返回已预检或新差异。

        世界放行不通过时同时返回只读差异预览：每个资产的候选档案、当前版本、原因、允许操作
        与下游影响；确认沿用用同一份预览与预览令牌，预检本身不写库。
        """
        try:
            check = self.check_director_submission(run_id, payload, legacy=False)
        except DramaError as exc:
            if getattr(exc, 'code', '') in WORLD_RELEASE_CODES:
                # 世界档案校验不通过：按稳定错误码返回全部错项、差异和允许处理方式。
                extra = getattr(exc, 'extra', None) or {}
                errors = extra.get('errors') or []
                preview = extra.get('reuse_preview') or extra.get('preview')
                preview = preview if isinstance(preview, dict) else None
                detail = self._world_error_detail({'errors': errors or [{
                    'code': exc.code, 'location': extra.get('location'),
                    'reason': exc.message}]})
                return {'valid': False, 'checked_now': True, 'received': False,
                        'dry_run': True, 'check_only': True,
                        'state': 'world_conflict',
                        'state_label': PRECHECK_STATE_LABELS['world_conflict'],
                        'code': detail['code'], 'reason': detail['reason'],
                        'location': detail['location'], 'field': detail['field'],
                        'errors': errors, 'diff': extra.get('diff') or {},
                        'actions': extra.get('actions') or [],
                        'allowed_actions': detail['allowed_actions'],
                        'reuse_preview': preview,
                        'preview_version': extra.get('preview_version')
                        or (preview or {}).get('preview_version'),
                        'blockers': extra.get('blockers') or (preview or {}).get('blockers') or [],
                        'next_action': extra.get('next_action') or detail['next_action']}
            raise self._stable_dispatch_error(exc) from None
        data = {**check, 'dry_run': True, 'check_only': True,
                'delivery_mode': check.get('delivery_mode') or 'document',
                'received': bool(check.get('received'))}
        if check.get('state') == 'prechecked':
            data['state_label'] = PRECHECK_STATE_LABELS['prechecked']
        return data

    def _submit_director_task(self, runs, run_id, payload):
        """MCP 正式提交：交给轮次侧同一校验器（身份、预检令牌与正式收稿都在事务内复核）。

        提交人不再要求等于原作者：轮次侧按本轮授权范围收稿，自动登记实际提交人和接手关系。
        """
        conversation = payload.get('conversation') or self._submission_identity(payload) or ''
        with self.db.transaction() as db:
            scope = self._submission_scope(db, runs, payload, action='submit')
            run_id, task_id = scope['run_id'], scope['task_id']
        payload = {**payload, 'run_id': run_id, 'task_id': task_id,
                   'conversation': conversation}
        try:
            receipt = runs.submit(run_id, conversation, payload)
        except DramaError as exc:
            raise self._stable_dispatch_error(exc) from None
        receipt = receipt if isinstance(receipt, dict) else {}
        if receipt.get('received') is False and (
                receipt.get('held') or receipt.get('saved_pending')):
            # 用户叫停期间迟到的正式交稿只保存为待处理内容：不能回成“已收稿”，
            # 也不能让插件误以为可以自动重试或继续推进。
            return {'submitted': False, 'received': False, 'checked_now': False,
                    'held': True, 'saved_pending': True,
                    'state': receipt.get('state') or 'held_user_stop',
                    'state_label': receipt.get('state_label') or '已叫停，稿件已保存为待处理内容',
                    'receipt': None, 'pending': receipt.get('pending'),
                    'held_count': receipt.get('held_count'),
                    'user_stopped': True, 'stop': receipt.get('stop'),
                    'reason_code': receipt.get('reason_code') or 'USER_STOPPED',
                    'retryable': False, 'auto_retry_allowed': False,
                    'delivery_mode': (receipt.get('pending') or {}).get('delivery_mode') or 'document',
                    'check_only': False,
                    'reason': receipt.get('reason') or '本轮已由用户明确叫停；本次正文只保存为待处理内容',
                    'next_action': receipt.get('next_action')
                    or '需要用户明确继续（恢复调度）后才能转正式收稿；不要自动重试'}
        delivery = self._receipt_delivery(receipt)
        binding = receipt.get('dispatch_binding') if isinstance(receipt.get('dispatch_binding'),
                                                               dict) else {}
        return {'submitted': True, 'received': True, 'state': 'received',
                'state_label': CHECK_STATE_LABELS['received'], 'receipt': receipt,
                **delivery,
                'delivery_mode': receipt.get('delivery') or 'document',
                'delivery_channel': receipt.get('delivery_channel') or payload.get('delivery_channel'),
                'submit_action': binding.get('submit_action'),
                'check_only': False,
                'reason': '正式收稿已由平台按同一套校验器复核并签发回执',
                'next_action': '已收稿；' + pipeline_runs.received_action(receipt)}

    def _guard_stage_handoff(self, db, value):
        """正式提交前核对已有回执对应的修订；内容不同返回冲突，相同才沿用。"""
        stage = str(value.get('stage') or '').strip()
        target_field = 'prompt_id' if stage == '写提示词' else 'document_id'
        target_id = value.get(target_field)
        if not target_id:
            return
        target = db.get(Entity, target_id)
        if target is None:
            return
        current = (target.data or {}).get('revision') or 1
        for handoff in db.scalars(select(Entity).where(Entity.kind == REVIEW_REQUEST_KIND)):
            data = handoff.data or {}
            if data.get('stage') != stage or data.get('target_id') != target_id:
                continue
            if data.get('run_id') or data.get('revision') == current:
                return
            raise DramaError(
                'CONFLICT',
                '已有回执针对修订 %s，当前稿件为修订 %s；内容不同不能沿用旧回执，请先核对'
                % (data.get('revision'), current), 409, field=target_field,
                reason='已有回执与当前修订不一致',
                extra={'retryable': True, 'review_request_id': handoff.id,
                       'expected_revision': data.get('revision'),
                       'current_revision': current})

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
        dry_run = bool(payload.get('dry_run') or payload.get('check_only'))
        if action == 'submit_image_requests':
            # 批量提交自己逐条解析需求编号：缺号或无效号整单聚合拒绝，避免单条解析错误先抛出。
            return self.batch_submit_images_action(value)
        if self._has_short_code(value, action):
            with self.db.transaction() as db:
                value = self.resolve_params(db, value, action=action)
        target = DIRECTOR_TASK_ACTIONS.get(action)
        if target is not None:
            if action == 'reassign_director_task':
                # 改派与领取共用入口；缺目标时也必须按改派校验，不得降级为普通领取。
                value.setdefault('reassign_to', None)
            # 派工任务恢复、预检与正式提交：定位、身份和校验器都交给轮次侧统一实现。
            return self.director_task_action(target, value)
        if action == 'replace_image_request':
            return self.replace_image_action(value)
        if action == 'restore_image_request':
            return self.restore_image_action(value)
        if action == 'change_image_positions':
            return self.change_positions_action(value)
        if action == 'submit_videos':
            return self.submit_videos(value)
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
            if isinstance(value.get('items'), list):
                # 新版批量提交：逐项带目标修订、去重请求号，返回复用与跳过原因。
                return self.batch_submit_images_action(value)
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
            if action == 'submit_generation':
                # 视频提交由 MCP 显式带上引擎、参数和来源，旧调用方不传时取默认 Tela。
                engine, engine_params, stage = self._video_engine(value)
                value = {**value, 'engine': engine, 'engine_params': engine_params,
                         'source': 'mcp', 'stage': stage}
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
            if dry_run:
                # 只检查格式和完整性：不登记交接、不占审核次数、不推进流程。
                return self.check_stage_review(value)
            if self.stage_reviews is None:
                raise DramaError('NOT_IMPLEMENTED', '阶段审核未启用')
            if value.get('wait') is None and self._review_backlogged():
                value = {**value, 'wait': False}
            with self.db.transaction() as db:
                # 正式提交复核内容与当前任务：已有回执对应同一修订才沿用，不同则报冲突。
                self._guard_stage_handoff(db, value)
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
        if not knowledge_enabled(row.data) or row.data.get('scope_mode') == 'categories':
            return {**skill_summary(row), 'revision': row.data.get('revision'), 'id': row.id,
                    'status': rule_scope.skill_status(row), 'group_iteration': row.data.get('group_iteration')}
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

    # ------------------------------------------------ v1.6.2 模型清单、生成与返修入口

    VIDEO_ENGINES = ('comfyui', 'tela')
    VIDEO_ENGINE_LABELS = {'comfyui': 'ComfyUI', 'tela': 'Tela'}
    VIDEO_ENGINE_DEFAULT = 'tela'
    IMAGE_ENGINE = 'comfyui'
    REPAIR_DECISION_LABELS = {'redo': '确定重做', 'needs_review': '需人工判断', 'reuse': '可沿用'}

    @staticmethod
    def _model_catalog_items(catalog):
        """归一宿主上报的模型清单：同名不同服务商分开列，缺少能力信息不猜等级。"""
        items = []
        for raw in catalog if isinstance(catalog, list) else []:
            if not isinstance(raw, dict):
                continue
            model = raw.get('model') or raw.get('name') or raw.get('id')
            if not isinstance(model, str) or not model.strip():
                continue
            model = model.strip()
            provider = raw.get('provider')
            provider = provider.strip() if isinstance(provider, str) and provider.strip() else None
            levels = []
            for level in raw.get('levels') or []:
                if isinstance(level, (str, int)) and str(level).strip():
                    level = str(level).strip()
                    if level not in levels:
                        levels.append(level)

            def flag(key):
                value = raw.get(key)
                return value if isinstance(value, bool) else None

            capabilities_known = raw.get('capabilities_known')
            if not isinstance(capabilities_known, bool):
                capabilities_known = bool(levels or flag('supports_off') is not None
                                          or flag('supports_auto') is not None)
            current = raw.get('current')
            items.append({'provider': provider, 'model': model,
                          'name': raw.get('name') if isinstance(raw.get('name'), str) else model,
                          'available': flag('available'),
                          'levels': levels,
                          'supports_off': flag('supports_off'),
                          'supports_auto': flag('supports_auto'),
                          'capabilities_known': capabilities_known,
                          'current': current if isinstance(current, bool) else None,
                          'availability_basis': (raw.get('availability_basis')
                                                 or raw.get('basis') or 'not_reported')})
        return items

    @staticmethod
    def _run_settings_view(row):
        """轮次保存的发起设置、实际设置与用户授权视图；旧轮次缺字段按未提供处理。"""
        from .pipeline_runs import (authorization_view, effective_task_settings,
                                    settings_text, task_settings_view)
        data = row.data or {}
        effective = effective_task_settings(data)
        return {'task_settings': task_settings_view(data),
                'task_settings_effective': effective,
                'task_settings_authorization': authorization_view(data),
                'task_settings_text': settings_text(effective),
                'task_settings_verification': data.get('task_settings_verification')}

    def models(self, value):
        """查询可核实的模型清单：只读平台保存的宿主上报，不探测宿主、不发推理请求。"""
        from .pipeline_runs import RUN_KIND
        run_id = value.get('run_id')
        reported = value.get('available_models')
        catalog, source, run = None, 'not_reported', None
        if run_id:
            with self.db.transaction() as db:
                run = db.get(Entity, run_id)
                if run is None or run.kind != RUN_KIND:
                    raise DramaError('NOT_FOUND', '运行轮次不存在', 404, field='run_id',
                                     reason='请核对轮次六位编号或历史长编号')
                catalog = run.data.get('available_models')
                if catalog is None:
                    catalog = (run.data.get('task_settings_verification') or {}).get('catalog')
        if isinstance(reported, list):
            # 外部平台自报的宿主清单只用于本次核对，标明来源，不当成平台探测结果。
            catalog, source = reported, 'caller_reported'
        elif catalog is not None:
            source = 'run_record'
        items = self._model_catalog_items(catalog)
        complete = source != 'not_reported'
        if source == 'run_record':
            note = ('本次清单取自运行轮次保存的宿主上报，不保证覆盖全部已接入模型；'
                    '未上报的模型和思考等级不猜测。')
        elif source == 'caller_reported':
            note = ('本次清单由调用方提供，只用于核对；不代表平台探测结果，'
                    '外部平台无法查询宿主清单时应自行说明范围。')
        else:
            note = ('平台尚未保存宿主上报的模型清单，无法确认完整性，也不猜测模型和思考等级；'
                    '外部平台无法查询宿主清单时应明确说明范围。')
        result = {'source': source, 'complete': complete, 'count': len(items),
                  'available_models': items,
                  'level_options': sorted({level for item in items for level in item['levels']}),
                  'unavailable_models': [item['model'] for item in items
                                         if item['available'] is False],
                  'capabilities_unknown': [item['model'] for item in items
                                           if not item['capabilities_known']],
                  'note': note,
                  'scope': '平台保存的模型清单；MCP 不直接查询 Harness 宿主环境，也不发推理请求'}
        if len(items) == 1:
            result['single'] = True
            result['note'] += '当前只查到一个模型，无法据此确认清单完整性。'
        if run is not None:
            result.update(run_id=run.id, run_status=run.status,
                          run_settings=self._run_settings_view(run))
        return result

    def run_settings(self, value):
        """按轮次读取任务发起设置、实际设置、用户授权来源与范围。"""
        from .pipeline_runs import RUN_KIND
        run_id = value.get('run_id')
        if not run_id:
            raise DramaError('INVALID_ARGUMENT', '查询任务执行设置需要 run_id（轮次编号）',
                             field='run_id', reason='不能为空', allowed_values=[])
        with self.db.transaction() as db:
            row = db.get(Entity, run_id)
            if row is None or row.kind != RUN_KIND:
                raise DramaError('NOT_FOUND', '运行轮次不存在', 404, field='run_id',
                                 reason='请核对轮次六位编号或历史长编号')
            view = self._run_settings_view(row)
            view.update(run_id=row.id, run_code=row.data.get('code'), status=row.status,
                        project_id=row.parent,
                        available_models=row.data.get('available_models')
                        if isinstance(row.data.get('available_models'), list) else None)
        view['text'] = view['task_settings_text']
        view['note'] = ('发起设置取自用户派工时保存的值；实际设置已按用户授权和阶段建议计算。'
                        '平台无法核实的项标为未核实，不猜模型和思考等级；外部平台无法读取宿主设置时应说明范围。')
        return view

    # ---- 图片需求、依赖与批量提交

    def _resolve_episode(self, db, value, *, required=True):
        """按集编号定位图片需求所在集；带项目编号时核对归属。"""
        episode_id = value.get('episode_id')
        project_id = value.get('project_id')
        if episode_id:
            episode = db.get(Entity, episode_id)
            if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
                raise DramaError('NOT_FOUND', '集不存在或已删除', 404, field='episode_id')
            if project_id and episode.parent != project_id:
                raise DramaError('SCOPE_MISMATCH', '该集不属于指定项目', 409)
            return episode
        if required:
            raise DramaError('INVALID_ARGUMENT', '图片需求查询需要 episode_id（集编号）',
                             field='episode_id', reason='不能为空', allowed_values=[])
        return None

    # ---- 生图交接：只读预检、入口拦截与正式回执登记

    def _image_handoff_run(self, db, value):
        """解析预检绑定的轮次：run_id/task_id 定位轮次，核对任务归属、阶段与对话可见性。"""
        run_ref, task_ref = value.get('run_id'), value.get('task_id')
        if not run_ref and not task_ref:
            return None
        row = None
        if run_ref:
            row = db.get(Entity, run_ref) if isinstance(run_ref, str) else None
            if row is None or row.kind != pipeline_runs.RUN_KIND:
                raise DramaError('RUN_NOT_FOUND', '轮次不存在或已移除；请核对轮次短编号', 404,
                                 field='run_id', reason='轮次不存在或已移除',
                                 extra={'next_action': '省略 run_id/task_id 按实时库预检，'
                                                       '或按本集重新开工取得轮次编号'})
        else:
            for candidate in db.scalars(select(Entity).where(
                    Entity.kind == pipeline_runs.RUN_KIND).order_by(
                    Entity.created.desc()).limit(200)):
                if any(item.get('id') == task_ref
                       for item in (candidate.data or {}).get('tasks') or []):
                    row = candidate
                    break
            if row is None:
                raise DramaError('RUN_NOT_FOUND', '任务编号所属轮次不存在或已移除', 404,
                                 field='task_id', reason='任务编号所属轮次不存在或已移除',
                                 extra={'next_action': '省略 run_id/task_id 按实时库预检，'
                                                       '或按本集重新开工取得任务编号'})
        data = row.data or {}
        if task_ref and not any(item.get('id') == task_ref
                                for item in data.get('tasks') or []):
            raise DramaError('TASK_NOT_IN_RUN',
                             '该任务不属于该轮次；请用该轮次内的任务编号重新指定', 409,
                             field='task_id', reason='任务不属于该轮次',
                             extra={'next_action': '用轮次内任务编号重试，'
                                                   '或省略 run_id/task_id 按实时库预检'})
        conversation = value.get('conversation')
        if isinstance(conversation, str) and conversation.strip() and not self._run_visible(
                self._director_runs(), data, conversation.strip()):
            raise DramaError('DISPATCH_SESSION_MISMATCH',
                             '该轮次不由当前对话推进；请由原调度会话或当前接管者恢复', 409,
                             field='conversation', reason='轮次对当前对话不可见',
                             extra={'next_action': '由原调度会话或当前接管者继续，'
                                                   '或省略 run_id/task_id 按实时库预检'})
        if data.get('production_stage') not in ('image_prepare', 'image_review'):
            raise DramaError('SCOPE_MISMATCH',
                             '该轮次不是生图备图或成品审核轮次，不能作为本次交稿的冻结上下文',
                             409, field='run_id', reason='轮次阶段不是生图环节',
                             extra={'next_action': '按本集重新开工生图环节取得轮次，'
                                                   '或省略 run_id/task_id 按实时库预检'})
        return row

    def precheck_image_requests(self, db, value):
        """只读预检备图交稿：无 requests 先给空白模板；有 requests 一次返回全部问题。

        预检不写需求、不签发回执、不创建推理任务；给了 run_id/task_id 时按该轮次冻结的
        采用版本与可用素材核对，取不到有效轮次或身份不可见时直接报错。
        """
        episode = self._resolve_episode(db, value)
        project_id = episode.parent
        run = self._image_handoff_run(db, value)
        if run is not None:
            data = run.data or {}
            run_episode = ((data.get('request') or {}).get('episode_id')
                           or (data.get('inputs') or {}).get('episode_id'))
            if run_episode and run_episode != episode.id:
                raise DramaError('SCOPE_MISMATCH',
                                 '该轮次不属于本集，不能作为本次交稿的冻结上下文', 409,
                                 field='run_id', reason='轮次所属集与入参集不一致',
                                 extra={'next_action': '核对集编号，或省略 run_id/task_id 按实时库预检'})
            if run.parent and run.parent != project_id:
                raise DramaError('SCOPE_MISMATCH',
                                 '该轮次不属于本项目，不能作为本次交稿的冻结上下文', 409,
                                 field='run_id', reason='轮次所属项目与集所属项目不一致',
                                 extra={'next_action': '核对项目与集编号，或省略 run_id/task_id 按实时库预检'})
        requests = value.get('requests')
        if not isinstance(requests, list) or not requests:
            template = image_handoff.submission_template(self, db, project_id, episode.id, run=run)
            return {'project_id': project_id, 'episode_id': episode.id,
                    'stage': 'image_prepare', 'valid': None, 'received': False,
                    'receipt': None, 'template': template,
                    'segments': template.get('segments') or [],
                    'segment_list': template.get('segment_list'),
                    'segment_list_version': template.get('segment_list_version') or '',
                    'checklist': template.get('checks') or [],
                    'note': '已生成空白模板，尚未预检；预检不写入、不签发回执、不发起推理',
                    'next_action': '按 template 的 segments、request_template 和 checks 逐图填写 requests'
                                   '（每条带「图号绑定表」「路线记录」「生成前检查表」），未核实项写 waiting、'
                                   '可复用写 reused，再调用 precheck_image_requests 一次取回全部问题'}
        report = image_handoff.validate_submission(
            self, db, episode.id,
            {'requests': requests, 'waiting': value.get('waiting'),
             'reused': value.get('reused'),
             'segment_list_version': value.get('segment_list_version') or ''}, run=run)
        # 登记不以素材规划为前置：规划缺失只作为补料提示，不再阻断正式登记。
        hints = [*(report.get('hints') or []),
                 *[item for item in report.get('errors') or []
                   if item.get('code') == 'IMAGE_PLAN_REQUIRED']]
        blocking = [item for item in report.get('errors') or []
                    if item.get('code') != 'IMAGE_PLAN_REQUIRED']
        valid = not blocking and (bool(report.get('ok')) or bool(hints))
        normalized = report.get('normalized') or {}
        return {'project_id': project_id, 'episode_id': episode.id,
                'stage': 'image_prepare', 'valid': valid,
                'errors': blocking,
                'hints': hints,
                'preview': report.get('preview') or {},
                'template': report.get('template'),
                # 段清单版本、范围与逐段短编号原样带给作者：段号错误详情之外，
                # 还要能看到本次核对的是哪一版清单、覆盖哪些段，才能按同一版本修正。
                'segments': report.get('segments') or [],
                'segment_list': report.get('segment_list'),
                'segment_list_version': report.get('segment_list_version') or '',
                'missing': normalized.get('missing') or [],
                'waiting': normalized.get('waiting') or [],
                'reused': normalized.get('reused') or [],
                'received': False, 'receipt': None,
                'run': ({'run_id': run.id,
                         'stage': (run.data or {}).get('production_stage'),
                         'task_id': value.get('task_id') or ''} if run is not None else None),
                'note': '仅预检，未正式登记：未写入需求、未签发回执、未发起推理',
                'next_action': ('按同一内容用 write_drama create_asset_request（submission=image_prepare）'
                                '正式登记；取得回执后按需求编号用 query_drama image_requests verify=true 回读；'
                                '登记不发起推理' if valid else
                                '按 errors 逐项修正后重新调用 precheck_image_requests；'
                                '预检未通过不写入、不签发回执')}

    @staticmethod
    def _request_items(value, requests):
        """登记请求清单：批量用 requests 列表，单条直接用请求本身。"""
        if isinstance(requests, list) and requests:
            return [item for item in requests if isinstance(item, dict)]
        return [value]

    @staticmethod
    def _registration_positions(db, items, fallback_segment_id=''):
        """从登记请求中取出可定位的生成段：带所属集、段与镜帧，用于入口冲突拦截。"""
        positions = []
        for item in items:
            if not isinstance(item, dict):
                continue
            segment_ids = []
            if isinstance(item.get('segment_ids'), list):
                segment_ids.extend(item['segment_ids'])
            if item.get('segment_id'):
                segment_ids.append(item['segment_id'])
            elif fallback_segment_id:
                segment_ids.append(fallback_segment_id)
            for segment_id in dict.fromkeys(segment_ids):
                segment = db.get(Entity, segment_id) if isinstance(segment_id, str) else None
                if segment is None or segment.kind != 'drama_segment' \
                        or segment.status == 'deleted':
                    continue
                positions.append({'episode_id': segment.parent, 'segment_id': segment.id,
                                  'shot': item.get('shot'), 'frame': item.get('frame')})
        return positions

    def _image_prepare_submission(self, db, value, items):
        """判断本次 create_asset_request 是否走生图备图正式登记（三项表或已采用规划）。"""
        if value.get('submission') == 'image_prepare':
            return True
        for item in items:
            if any(key in item for key in image_handoff.DELIVERY_FIELDS):
                return True
        for item in items:
            if 'shot' not in item and 'frame' not in item:
                continue
            positions = self._registration_positions(
                db, [item], fallback_segment_id=value.get('segment_id') or '')
            for position in positions:
                try:
                    adoption = pipeline_images.image_adoption(
                        self.drama, db, position['episode_id'])
                except DramaError:
                    continue
                if adoption.get('plan') is not None:
                    return True
        return False

    @staticmethod
    def _entry_conflict(guard):
        return DramaError('ENTRY_CONFLICT', guard.get('reason') or '所选图位与进行中的插件任务重叠',
                          409,
                          extra={'overlaps': guard.get('overlaps') or [],
                                 'actions': guard.get('actions') or [],
                                 'next_action': '续作原任务避免重复登记；确需改由普通登记时'
                                                '先完成正式移交'})

    def create_asset_request(self, db, value):
        """素材需求登记：生图备图交稿走正式登记并签发回执，其余走原普通登记。"""
        requests = value.get('requests')
        items = self._request_items(value, requests)
        if self._image_prepare_submission(db, value, items):
            return self._register_image_prepare(db, value, items)
        positions = self._registration_positions(
            db, items, fallback_segment_id=value.get('segment_id') or '')
        episodes = list(dict.fromkeys(item['episode_id'] for item in positions
                                      if item.get('episode_id')))
        for episode_id in episodes:
            scope = [{'segment_id': item['segment_id']} for item in positions
                     if item.get('episode_id') == episode_id]
            guard = image_handoff.entry_guard(self, db, episode_id,
                                              positions=scope, action='register')
            if guard.get('blocked'):
                raise self._entry_conflict(guard)
        return self.drama.create_asset_request(db, value.get('segment_id'), value)

    def _register_image_prepare(self, db, value, items):
        """生图备图正式登记：先入口拦截，再只读复检、建需求并签发回执。"""
        fallback = value.get('segment_id')
        if fallback:
            # 兼容旧调用：批量请求省略 segment_id 时按顶层段编号补齐，再按逐条需求校验。
            items = [{**item, 'segment_id': item.get('segment_id') or fallback}
                     if isinstance(item, dict) and not item.get('segment_id') else item
                     for item in items]
        positions = self._registration_positions(db, items)
        episode_id = value.get('episode_id')
        if not episode_id:
            episodes = list(dict.fromkeys(item['episode_id'] for item in positions
                                          if item.get('episode_id')))
            if len(episodes) == 1:
                episode_id = episodes[0]
        if not episode_id:
            raise DramaError('INVALID_ARGUMENT',
                             '登记生图备图需求需要 episode_id（集编号），或能从 segment_id 定位所属集',
                             field='episode_id', reason='无法确定所属集', allowed_values=[])
        episode = self._episode(db, episode_id)
        project_id = value.get('project_id')
        if project_id and project_id != episode.parent:
            raise DramaError('SCOPE_MISMATCH', '该集不属于指定项目', 409)
        outside = sorted({item['episode_id'] for item in positions
                          if item['episode_id'] != episode.id})
        if outside:
            raise DramaError('SCOPE_MISMATCH',
                             '一次只能登记一集的生图备图需求；请求里有其他集的生成段', 409,
                             field='requests', reason='请求跨越多个集',
                             extra={'next_action': '按集拆成多次 create_asset_request，'
                                                   '每次只交本集图位'})
        # 正式登记按逐图图位判定重叠：同一生成段内无关镜位不互相锁死，同镜帧才拦截。
        guard = image_handoff.entry_guard(self, db, episode.id, positions=positions,
                                          action='register')
        if guard.get('blocked'):
            raise self._entry_conflict(guard)
        payload = {'requests': items, 'waiting': value.get('waiting'),
                   'reused': value.get('reused')}
        # 正式登记带上调用方声明的段清单版本：带轮次时按开工冻结清单复核，开工后清单
        # 变化或预检后版本漂移都会退回并列出变化项，不静默按新清单登记。
        if value.get('segment_list_version'):
            payload['segment_list_version'] = value.get('segment_list_version')
        run = self._image_handoff_run(db, value)
        result = image_handoff.register_submission(
            self, db, episode.id, payload,
            submit_request_no=value.get('submit_request_no'), run=run)
        if isinstance(result, dict):
            # 登记成功即进入流程：返回值给出可回读、可在分镜台定位的入口。
            result.setdefault('read_back', {
                'tool': 'query_drama', 'action': 'list', 'resource': 'image_request',
                'episode_id': episode.id, 'verify': True,
                'hint': '按登记返回的需求编号回读状态、实际引用与分镜台位置'})
            result.setdefault('next_action', (
                '登记成功即生效，不需要再执行确认或采用动作；'
                '需要生成时按图片需求编号批量提交；用户明确打回时转待返修'))
        return result

    def _image_request_issue(self, code, index, current, location, reason, fix):
        """提交前需求编号问题：补齐下标、当前值、期望值和下一步，交给 raise_issues 聚合。"""
        issue = error_issue(code, f'{location}：{reason}',
                            field=f'items[{index}].request_id', reason=reason,
                            status=400 if code == 'IMAGE_REQUEST_REQUIRED' else 404)
        issue.update({'index': index, 'location': location, 'current': current,
                      'expected': '本集有效的正式生图需求编号', 'fix': fix,
                      'next_action': (
                          '先按模板调用 write_drama create_asset_request 登记生图需求，'
                          '再用返回的需求编号提交' if code == 'IMAGE_REQUEST_REQUIRED' else
                          '按 query_drama image_requests 回读本集需求编号后再提交')})
        return issue

    def _image_submission_items(self, db, items):
        """逐条解析提交用需求编号；缺号或无法解析时整单拒绝，不创建任何推理任务。"""
        issues, resolved = [], []
        for index, item in enumerate(items if isinstance(items, list) else []):
            location = f'第 {index + 1} 条提交'
            if not isinstance(item, dict):
                issues.append(self._image_request_issue(
                    'IMAGE_REQUEST_REQUIRED', index, item, location,
                    '提交项须是包含 request_id 的对象', '改成对象并填写本集正式需求编号'))
                resolved.append(item)
                continue
            item = dict(item)
            current = item.get('request_id')
            text = current.strip() if isinstance(current, str) else ''
            if not text:
                issues.append(self._image_request_issue(
                    'IMAGE_REQUEST_REQUIRED', index, current, location,
                    '缺少生图需求编号 request_id',
                    '先登记生图需求取得需求编号，再按编号提交'))
                resolved.append(item)
                continue
            target = None
            if short_ids.is_valid(text):
                record = self.short_ids.lookup(db, text)
                if record is not None and record.get('kind') == 'asset_request':
                    target = record['target_id']
            else:
                target = text
            row = db.get(Entity, target) if target else None
            if row is None or row.kind != 'drama_asset_request' \
                    or row.status in ('deleted', 'ignored'):
                issues.append(self._image_request_issue(
                    'IMAGE_REQUEST_NOT_FOUND', index, current, location,
                    '需求编号不存在、已移除或不是生图需求',
                    '按集回读本集正式需求编号，或先登记需求再提交'))
                resolved.append(item)
                continue
            item['request_id'] = row.id
            resolved.append(item)
        return issues, resolved

    def image_requests(self, db, value):
        """按集查看图片需求：状态、实际引用、缺项、复用来源、可选原因与历史入口。"""
        episode = self._resolve_episode(db, value)
        items = image_request_view(self.drama, db, episode.id)
        request_id = value.get('request_id') or value.get('id')
        if request_id:
            items = [item for item in items if item['request_id'] == request_id]
        image_no = value.get('image_no')
        if image_no:
            items = [item for item in items if item['image_no'] == image_no]
        shot = value.get('shot')
        if shot:
            items = [item for item in items if item['shot'] == shot]
        frame = value.get('frame')
        if frame is not None:
            items = [item for item in items if item['frame'] == frame]
        segment_ids = value.get('segment_ids')
        if isinstance(segment_ids, list) and segment_ids:
            wanted = set(segment_ids)
            items = [item for item in items if wanted & set(item['segment_ids'])]
        status = value.get('status')
        if status:
            items = [item for item in items if item['status'] == status]
        level = value.get('level')
        if level is not None:
            items = [item for item in items if item['level'] == level]
        selectable = value.get('selectable')
        if isinstance(selectable, bool):
            items = [item for item in items if item['selectable'] is selectable]
        revision = value.get('revision')
        if revision is not None:
            items = [item for item in items if item['revision'] == revision]
        summary = image_summary(self.drama, db, episode.id)
        result = {'project_id': episode.parent, 'episode_id': episode.id,
                  'target_revision': revision, 'count': len(items), 'items': items,
                  'filters': {key: value.get(key) for key in
                              ('request_id', 'image_no', 'shot', 'frame', 'segment_ids',
                               'status', 'level', 'selectable')
                              if value.get(key) not in (None, [], '')},
                  'summary': summary,
                  'plan_items': summary['plan_items'],
                  'waiting_items': summary['waiting_items'],
                  'unmatched': summary['unmatched'],
                  'counts': summary['counts'],
                  'history_access': {'tool': 'query_drama',
                                     'action': 'list', 'resource': 'keyframe',
                                     'hint': '历史入口按 item.history 的 asset_id/media_key 或 job_id 读取；'
                                             '需要回填旧图时用 write_drama restore_image_request'},
                  'note': '正式需求 items 与规划占位 summary 分开统计，不能相加；'
                          '状态、可选原因和缺项按当前采用稿与实际文件计算；未出图的需求不出现在可提交列表。'}
        if value.get('verify'):
            # 按集回读本次过滤命中的正式需求；只核对当前修订，不写库、不修复差异。
            request_ids = [item['request_id'] for item in items if item.get('request_id')]
            report = image_handoff.read_back(self, db, episode.id, request_ids)
            result['verified'] = report['verified']
            result['read_back'] = {key: report[key] for key in
                                   ('count', 'missing', 'missing_detail', 'note')}
        return result

    def image_dependency(self, db, value):
        """按图位查看引用层级、循环引用与受阻图位。"""
        episode = self._resolve_episode(db, value)
        data = image_dependencies(self.drama, db, episode.id)
        return {'project_id': episode.parent, 'episode_id': episode.id, **data,
                'note': '层级从没有上游依赖的图位开始；循环引用标出路径，涉及的图位不可提交。'}

    def batch_submit_images_action(self, value):
        """批量提交图片：按唯一任务计数，逐项返回新任务、复用、跳过与延后原因。"""
        if self.queue is None:
            raise DramaError('QUEUE_UNAVAILABLE', '图片生成队列尚未就绪，请稍后再试', 409)
        episode_id = value.get('episode_id')
        if not episode_id:
            raise DramaError('INVALID_ARGUMENT', '批量提交需要 episode_id（集编号）',
                             field='episode_id', reason='不能为空', allowed_values=[])
        items = value.get('items')
        if isinstance(items, list) and items:
            with self.db.transaction() as db:
                if short_ids.is_valid(value.get('episode_id')):
                    value = {**value, 'episode_id': self._resolve_code(
                        db, value['episode_id'], 'episode', 'episode_id')}
                issues, resolved = self._image_submission_items(db, items)
            if issues:
                raise_issues(issues)
            value = {**value, 'items': resolved}
        engine = value.get('engine') or self.IMAGE_ENGINE
        result = batch_submit_images(
            self.drama, episode_id, value,
            lambda request_id, options: self.queue.enqueue_image(request_id, options))
        return {**result, 'engine': engine, 'engine_label': 'ComfyUI',
                'source': 'mcp',
                'note': '图片固定走 ComfyUI；相同输入只保留唯一任务，复用与跳过逐项列出原因，'
                        '等待本批上游的图位记为延后。'}

    # ---- 返修：意见、影响、恢复与交回作者

    def _repair_scope(self, db, value):
        """返修查询范围：优先集，其次项目；两者都没有时拒绝。"""
        episode_id = value.get('episode_id')
        project_id = value.get('project_id')
        if episode_id:
            episode = db.get(Entity, episode_id)
            if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
                raise DramaError('NOT_FOUND', '集不存在或已删除', 404, field='episode_id')
            if project_id and episode.parent != project_id:
                raise DramaError('SCOPE_MISMATCH', '该集不属于指定项目', 409)
            return episode.parent, episode.id
        if not project_id:
            raise DramaError('INVALID_ARGUMENT', '返修查询需要 project_id 或 episode_id',
                             field='project_id', reason='不能为空', allowed_values=[])
        project = self._project(db, project_id)
        return project.id, None

    def _run_short_code(self, db, row):
        """轮次短编号：已有直接返回，没有则按现有登记口径补号；不修改轮次内容。"""
        if self.short_ids is None:
            return (row.data or {}).get('code')
        try:
            return self.short_ids.code_for(db, 'run', row.id, scope=row.parent)
        except DramaError:
            return (row.data or {}).get('code')

    def _image_review_context(self, db, project_id):
        """最近一次图片审核/备图轮次的原作者与执行人线索；取不到时如实标无法核实。"""
        rows = [row for row in self.db.list(db, 'drama_pipeline_run', project_id)
                if (row.data or {}).get('production_stage') in ('image_review', 'image_prepare')]
        if not rows:
            return None
        rank = {'image_review': 0, 'image_prepare': 1}
        rows.sort(key=lambda row: (rank.get((row.data or {}).get('production_stage'), 9),
                                   -row.created, row.id))
        row = rows[0]
        data = row.data or {}
        agents = []
        for task in data.get('tasks') or []:
            agent = task.get('agent')
            if not isinstance(agent, str) or not agent.strip():
                continue
            if any(item['agent'] == agent for item in agents):
                continue
            agents.append({'agent': agent, 'phase': task.get('phase'),
                           'state': task.get('state'), 'task_id': task.get('id'),
                           'code': self._task_short_code(db, row, task),
                           'received_at': task.get('received_at')})
        return {'run_id': row.id, 'run_code': self._run_short_code(db, row),
                'status': row.status, 'stage': data.get('production_stage'),
                'conversation': data.get('conversation'),
                'author_session_id': data.get('author_session_id') or '',
                'episode_id': (data.get('request') or {}).get('episode_id'),
                'agents': agents,
                'recorded': bool(agents or data.get('conversation'))}

    def _task_short_code(self, db, row, task):
        if self.short_ids is None:
            return task.get('code')
        try:
            return self.short_ids.code_for(db, 'task', task.get('id'), scope=row.parent)
        except (DramaError, KeyError):
            return task.get('code')

    def _repair_position_map(self, db, episode_id):
        """图片需求按(段, 镜, 帧)定位，用于把关键帧意见挂回实际需求编号。"""
        mapping = {}
        for item in image_request_view(self.drama, db, episode_id):
            segment_ids = item.get('segment_ids') or []
            for segment_id in segment_ids or ['']:
                mapping[(segment_id, item.get('shot') or '', item.get('frame'))] = item
        return mapping

    def _repair_request_ids(self, db, value, episode_id):
        """定位返修对象：显式编号优先，否则按图号/镜头/图位反查图片需求。"""
        request_ids = value.get('request_ids')
        if not isinstance(request_ids, list):
            request_ids = []
        single = value.get('request_id')
        if single and single not in request_ids:
            request_ids = [single, *request_ids]
        query = {**value, 'episode_id': episode_id}
        return [item['request_id'] for item in image_request_view(
            self.drama, db, self._resolve_episode(db, query).id)
            if (not request_ids or item['request_id'] in request_ids)
            and (not value.get('image_no') or item['image_no'] == value.get('image_no'))
            and (not value.get('shot') or item['shot'] == value.get('shot'))
            and (value.get('frame') is None or item['frame'] == value.get('frame'))
            and (not value.get('segment_id') or value['segment_id'] in item['segment_ids'])]

    def repair_opinions(self, db, value):
        """按项目、集、目标与处理状态合并查询返修意见；与插件入口同源，只读。

        合并已存意见、关键帧/参考图存量备注与图片需求打回记录，同一条只计一次；
        旧字段保留，新字段补充意见编号、目标位置、处理状态、版本核对与精确关联线索。
        """
        return opinions.query_opinions(self.drama, db, value, short_ids=self.short_ids)


    def repair_impact(self, db, value):
        """返修影响清单：确定重做、需人工判断、可沿用及理由。"""
        project_id, episode_id = self._repair_scope(db, value)
        if episode_id is None:
            request_ids = value.get('request_ids') or []
            first = request_ids[0] if isinstance(request_ids, list) and request_ids else None
            row = db.get(Entity, first) if first else None
            episode_id = (row.data or {}).get('episode_id') if row is not None else None
            if not episode_id:
                raise DramaError('INVALID_ARGUMENT', '返修影响清单需要 episode_id（集编号）',
                                 field='episode_id', reason='不能为空', allowed_values=[])
        request_ids = self._repair_request_ids(db, value, episode_id)
        if not request_ids:
            raise DramaError('INVALID_ARGUMENT', '请给出要返修的图片需求编号或图号、镜头',
                             field='request_ids', reason='没有定位到图片需求',
                             allowed_values=[])
        impact = image_impact(db, episode_id, request_ids)
        for group in ('redo', 'needs_review', 'reuse'):
            for item in impact.get(group) or []:
                item['decision_label'] = self.REPAIR_DECISION_LABELS[group]
        summary = {self.REPAIR_DECISION_LABELS[key]: len(impact.get(key) or [])
                   for key in ('redo', 'needs_review', 'reuse')}
        return {'project_id': project_id, 'episode_id': episode_id,
                'changed': impact['changed'], 'request_ids': request_ids,
                'redo': impact.get('redo') or [],
                'needs_review': impact.get('needs_review') or [],
                'reuse': impact.get('reuse') or [],
                'affected': impact.get('affected') or [], 'summary': summary,
                'author_context': self._image_review_context(db, project_id),
                'note': '确定重做表示提示词、生成形式或实际参考图版本已变化；需人工判断表示缺少实际生成记录；'
                        '可沿用表示实际输入未变化。受影响图位需用户确认后才能批量重出。'}

    def repair_handoff(self, db, value):
        """返回交回原作者的可执行信息；平台无法寻址原会话时给出人工交接口径。"""
        project_id, episode_id = self._repair_scope(db, value)
        context = self._image_review_context(db, project_id)
        request_ids = self._repair_request_ids(db, value, episode_id) if episode_id else []
        target = {'project_id': project_id, 'episode_id': episode_id,
                  'request_ids': request_ids}
        if context and context.get('conversation'):
            agent = (context['agents'][0]['agent'] if context.get('agents') else '')
            message = ('请继续本集图片返修：项目 %s，集 %s，图片需求 %s。先读返修意见和影响清单，'
                       '按《返修》Skill 判断起点，执行后回填并交给用户确认。'
                       % (project_id, episode_id or '按实际集',
                          '、'.join(request_ids) or '按查询结果'))
            return {'available': True, 'mode': 'original_session',
                    'original_author': context, 'target': target,
                    'handoff': {'conversation': context.get('conversation'), 'agent': agent,
                                'run_id': context.get('run_id'),
                                'run_code': context.get('run_code'),
                                'message': message,
                                'next_action': '在原 Harness 对话继续，并把上面的返修说明发给原作者子会话'}}
        message = ('平台没有找到本集图片审核/备图的派工轮次，无法自动寻址原作者会话。'
                   '请在平台分镜台按项目 %s、集 %s 找到该图位，交回实际作者；'
                   '若无法确认原作者，按项目、集和图片需求编号人工交接，并保留本次返修记录。'
                   % (project_id, episode_id or '按实际集'))
        return {'available': False, 'mode': 'manual', 'original_author': None,
                'target': target, 'reason': '平台未记录可寻址的原作者会话',
                'handoff': {'conversation': None, 'agent': '', 'run_id': None,
                            'run_code': '', 'message': message,
                            'next_action': '人工确认原作者后交接；不要静默改用其他会话或新建失败会话'}}

    def replace_image_action(self, value):
        """替换图位：旧图入历史，主位置转为待生成占位。"""
        request_id = value.get('request_id') or value.get('image_request_id')
        if not request_id:
            raise DramaError('INVALID_ARGUMENT', '替换图片需要 request_id（图片需求编号）',
                             field='request_id', reason='不能为空', allowed_values=[])
        with self.service.lock, self.db.transaction() as db:
            return replace_image_request(self.drama, db, request_id, value)

    def restore_image_action(self, value):
        """恢复旧图：简单恢复直接切回，复杂恢复交 Agent 提交修改清单并等用户确认。"""
        request_id = value.get('request_id') or value.get('image_request_id')
        if not request_id:
            raise DramaError('INVALID_ARGUMENT', '恢复旧图需要 request_id（图片需求编号）',
                             field='request_id', reason='不能为空', allowed_values=[])
        mode = value.get('restore_mode') or value.get('mode')
        if mode not in ('simple', 'complex'):
            mode = 'simple' if value.get('simple') is not False else 'complex'
        payload = {**value, 'mode': mode}
        with self.service.lock, self.db.transaction() as db:
            return restore_image_request(self.drama, db, request_id, payload)

    def change_positions_action(self, value):
        """图位调整：插镜、重排、拆合与删镜，保留需求标识和历史。"""
        episode_id = value.get('episode_id')
        if not episode_id:
            raise DramaError('INVALID_ARGUMENT', '图位调整需要 episode_id（集编号）',
                             field='episode_id', reason='不能为空', allowed_values=[])
        with self.service.lock, self.db.transaction() as db:
            return change_image_positions(self.drama, db, episode_id, value)

    def asset_model_preview(self, db, value):
        """模型预览清单：返回受权文件与预览地址，不直接回传二进制。"""
        from .pipeline_materials import MODEL_ERROR_CODES, model_preview
        asset_id = value.get('asset_id')
        if not asset_id:
            raise DramaError('INVALID_ARGUMENT', '模型预览需要 asset_id（素材编号）',
                             field='asset_id', reason='不能为空', allowed_values=[])
        return {'preview': model_preview(self.service, self.drama, db, asset_id,
                                         project_id=value.get('project_id'),
                                         version=value.get('version')),
                'error_codes': list(MODEL_ERROR_CODES),
                'note': 'MCP 只返回模型清单和受权预览地址，不传二进制；文件由平台按素材权限下发。'}

    # ---- 视频提交：引擎与参数随任务保存

    def _video_engine(self, value):
        """校验视频引擎与参数：默认 Tela，可切 ComfyUI；参数只允许 seed。"""
        engine = value.get('engine') or self.VIDEO_ENGINE_DEFAULT
        if engine not in self.VIDEO_ENGINES:
            raise DramaError('INVALID_ARGUMENT', '视频引擎只能是 ComfyUI 或 Tela',
                             field='engine', reason='不支持的引擎',
                             allowed_values=list(self.VIDEO_ENGINES))
        params = value.get('engine_params')
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise DramaError('INVALID_ARGUMENT', '引擎参数必须是对象', field='engine_params')
        extra = set(params) - {'seed'}
        if extra:
            raise DramaError('INVALID_ARGUMENT', '引擎参数只允许保存 seed，其他参数由任务冻结',
                             field='engine_params', reason='包含不支持的参数',
                             allowed_values=['seed'])
        seed = params.get('seed')
        if seed is not None and type(seed) is not int:
            raise DramaError('INVALID_ARGUMENT', '引擎参数 seed 必须是整数', field='engine_params')
        stage = value.get('stage') or 'pass1'
        if stage not in ('pass1', 'pass2', 'full'):
            raise DramaError('INVALID_ARGUMENT', '生成阶段只能是 pass1、pass2 或 full',
                             field='stage', allowed_values=['pass1', 'pass2', 'full'])
        if stage == 'pass2' and engine != 'comfyui':
            raise DramaError('INVALID_ARGUMENT', 'Tela 不支持二采，二采只能用 ComfyUI',
                             field='engine', reason='Tela 一次出片没有二采',
                             allowed_values=['comfyui'])
        return engine, dict(params), stage

    def submit_videos(self, value):
        """视频提交：默认 Tela，可切 ComfyUI；引擎、参数和来源随任务保存。"""
        if self.queue is None:
            raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
        engine, params, stage = self._video_engine(value)
        rerun = bool(value.get('rerun'))
        prompt_ids = value.get('prompt_ids')
        targets = []
        with self.db.transaction() as db:
            if isinstance(prompt_ids, list) and prompt_ids:
                for prompt_id in prompt_ids:
                    prompt = db.get(Entity, prompt_id)
                    if prompt is None or prompt.kind != 'drama_prompt' or prompt.status == 'deleted':
                        raise DramaError('NOT_FOUND', '提示词不存在或已删除', 404,
                                         field='prompt_ids')
                    targets.append({'prompt_id': prompt.id, 'segment_id': prompt.parent})
            else:
                segment_id = value.get('segment_id')
                if not segment_id:
                    raise DramaError('INVALID_ARGUMENT',
                                     '视频提交需要 segment_id 或 prompt_ids',
                                     field='segment_id', reason='不能为空', allowed_values=[])
                segment = db.get(Entity, segment_id)
                if segment is None or segment.kind != 'drama_segment' or segment.status == 'deleted':
                    raise DramaError('NOT_FOUND', '分镜段不存在', 404, field='segment_id')
                prompt_id = value.get('prompt_id') or segment.data.get('selected_prompt_id')
                targets.append({'prompt_id': prompt_id, 'segment_id': segment.id})
        tasks, skipped = [], []
        for target in targets:
            options = {'prompt_id': target['prompt_id'], 'stage': stage,
                       'engine': engine, 'engine_params': dict(params),
                       'source': 'mcp', 'rerun': rerun,
                       'batch': bool(isinstance(prompt_ids, list) and prompt_ids)}
            try:
                tasks.append(self.queue.enqueue(target['segment_id'], options))
            except DramaError as exc:
                skipped.append({'segment_id': target['segment_id'],
                                'prompt_id': target['prompt_id'],
                                'code': exc.code, 'reason': exc.message})
        return {'engine': engine, 'engine_label': self.VIDEO_ENGINE_LABELS.get(engine, engine),
                'engine_params': dict(params), 'source': 'mcp', 'source_label': 'MCP 提交',
                'stage': stage, 'total': len(targets), 'accepted': len(tasks),
                'tasks': tasks, 'skipped': skipped,
                'note': '引擎、参数和提交来源随任务保存；之后改默认配置不影响已排队任务。'
                        '图片固定走 ComfyUI，不在此入口。'}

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
                   'submit_image_requests', 'replace_image_request', 'restore_image_request',
                   'change_image_positions', 'submit_videos',
                   'generate_sound_prompt', 'submit_sound_generation',
                   'submit_sound_generations', 'cancel_sound_generation',
                   'second_pass', 'cancel_generation', 'pause_generation', 'export_episode',
                   'fetch_reference', 'compile_workflow', 'validate_workflow',
                   'submit_stage_review', 'issues_query', 'issue_submit',
                   'issue_batch_submit', 'issue_merge_request',
                   'feedback_query', 'feedback_create', 'feedback_update',
                   'claim_director_task', 'check_director_task', 'submit_director_task',
                   'confirm_delivery_candidate', 'watch_director_run', 'ack_notices',
                   'confirm_director_reassign', 'confirm_reassign', 'reassign_director_task',
                   'confirm_world_reuse', 'world_reuse_confirm'}
# 规则库维护动作只走管理员工具；运行时的写入工具不开放这些动作。
ADMIN_WRITE_ACTIONS = {'create_knowledge_item', 'edit_knowledge_item',
                       'delete_knowledge_item', 'restore_knowledge_revision',
                       'bind_knowledge_item', 'unbind_knowledge_item'}
ADMIN_WRITE_MAP = {'create': 'create_knowledge_item', 'edit': 'edit_knowledge_item',
                   'delete': 'delete_knowledge_item', 'restore': 'restore_knowledge_revision',
                   'bind': 'bind_knowledge_item', 'unbind': 'unbind_knowledge_item'}
ADMIN_PASSWORD_DEFAULT = '123456'
# B12 研发验收：管理工具动作映射到验收记录动作；只登记研发验收，不写生产审核结果。
ADMIN_ACCEPTANCE_ACTIONS = {'acceptance_start': 'start', 'acceptance_finish': 'finish',
                            'acceptance_list': 'list', 'acceptance_detail': 'detail'}
ACCEPTANCE_ADMIN_HINT = ('研发验收记录用 acceptance_start / acceptance_finish / '
                         'acceptance_list / acceptance_detail 四个动作维护')
# 四阶段内容写入后的审核决策：所有写入默认只保存，显式 review=true 才提交审核。
AUTO_REVIEW_ACTIONS = {'create_document', 'edit_document', 'save_document',
                       'sync_storyboard', 'upload_document'}
STAGE_BY_DOCUMENT = {'script': '写剧本', 'director_design': '导演设计',
                     'storyboard': '转分镜'}


def _director_closure(fn, name):
    """读取导演工作流路由处理函数绑定到的参数名（如 action、run_id）。

    `/director-run/{run_id}/{action}` 的处理函数由工作流服务注册，这里只读它的
    闭包参数，用于把「交稿前只检查」交给短剧 MCP 的判定逻辑，不改工作流服务。
    """
    try:
        cells = dict(zip(fn.__code__.co_freevars,
                         (cell.cell_contents for cell in (fn.__closure__ or ()))))
    except Exception:  # noqa: BLE001 闭包结构变化时退回原处理函数
        return None
    return cells.get(name)


def create_router(service, queue=None, reference=None, reviews=None, stage_reviews=None,
                  issues=None, suggestions=None, diagnostics=None, feedback=None):
    api = APIRouter(prefix='/api/drama-mcp')
    workflow_definition = load_pipeline().export()
    mcp = DramaMcp(service, queue, reference, reviews, stage_reviews, issues, suggestions,
                   feedback)
    # 派工归属与收件日志沿用本机控制日志出口：导演轮次侧通过同一诊断源写事件，
    # 不新建日志目录，也不因为日志写失败改变交稿结果。
    mcp.diagnostics = diagnostics
    # 内部错误的完整堆栈写入本机控制日志，便于按调用时间定位；对外仍返回脱敏信息。
    global _ERROR_SINK
    if diagnostics is not None:
        def report_internal(kind, **fields):
            _emit(diagnostics, kind, **fields)
        _ERROR_SINK = report_internal
    # 开工预览和采用评审检查都要用与插件相同的配置口径。
    mcp.definition = workflow_definition
    # 未关闭状态集合以问题库定义为准，避免两处维护。
    if issues is not None:
        mcp.open_states = set(issues.OPEN_STATES)

    def resolved(payload):
        """导演工作流入口也统一解析六位短编号；没有数据库时交给业务层报错。"""
        if not isinstance(payload, dict) or service.db is None:
            return payload
        if payload.get('action') == 'submit_image_requests':
            # 批量提交在业务层逐条解析需求编号并整单聚合缺号/无效号，入口不做单条解析。
            return payload
        if not mcp._has_short_code(payload):
            return payload
        with service.db.transaction() as db:
            return mcp.resolve_params(db, payload)

    def failed(fn, payload):
        try:
            payload = resolved(payload)
            action = _director_closure(fn, 'action')
            run_id = _director_closure(fn, 'run_id')
            if action in ('submit', 'claim') and isinstance(payload, dict) and run_id:
                # 旧入口原样保留，只在交给轮次侧之前补身份、领取和接管核对。
                payload = mcp.director_route_guard(run_id, payload, action)
            if action == 'check':
                # 导演工作流交稿前只检查：保持原端点不变，改由平台重新核对本次输入。
                # 夹具或独立路由未挂导演工作流服务时回退到原检查路径，业务主链路始终走新判定。
                if mcp._director_runs() is not None:
                    return {'ok': True, 'data': mcp.check_director_submission(run_id, payload)}
                return {'ok': True, 'data': fn(payload)}
            if isinstance(payload, dict) and (payload.get('dry_run') or payload.get('check_only')):
                # 开工只检查：正式开工前看预览，不建轮次、不改状态。
                if str(getattr(fn, '__name__', '')) == 'start':
                    if payload.get('stage') == 'adopted_review':
                        return {'ok': True, 'data': mcp.check_adopted_review(payload)}
                    return {'ok': True, 'data': fn({**payload, 'preview_only': True})}
            return {'ok': True, 'data': fn(payload)}
        except DramaError as exc:
            # B8：交稿前检查与正式交稿按本次正文退回时，补收到的类型、预期结构和局部示例。
            if _director_closure(fn, 'action') in ('check', 'submit') or (
                    isinstance(payload, dict)
                    and payload.get('action') in ('check_director_task', 'submit_director_task')):
                attach_delivery_hint(exc, payload.get('result') if isinstance(payload, dict) else None)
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
                payload = mcp.resolve_params(db, payload)
                action = payload.get('action') or ('detail' if payload.get('skill_id') else 'list')
                project_id = payload.get('project_id')
                task_id = payload.get('creation_task_id')
                stage = payload.get('stage')
                if action in ('list', 'detail') and stage is not None and not isinstance(stage, str):
                    raise DramaError('INVALID_ARGUMENT', '请填写技能适用的业务阶段', field='stage')
                task_context = bool(task_id) and action in ('list', 'detail', 'versions')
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
                    raise DramaError('ADMIN_REQUIRED', '技能维护请使用管理员工具', 403)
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
                    data = skill_detail(service.db, db, payload['skill_id'], project, stage=stage)
                    return {'ok': True, 'data': {
                        'skill_id': data.get('skill_id'), 'revision': data.get('revision'),
                        'versions': data.get('versions') or [],
                        'snapshots': data.get('snapshots') or []}}
                if action != 'list':
                    raise DramaError('INVALID_ARGUMENT', '技能动作只能是 list、detail 或 versions',
                                     field='action')
                status = 'enabled'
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
                data = dict(workflow_definition)
                data['dispatch_rule'] = {
                    'text': ('派工时只把本阶段需要的资料交给子 Agent：本阶段规则、适用技能、'
                             '文档清单和项目已有成稿，并明确告诉对方只读这些，其他阶段规则和'
                             '提示词不读。规则正文由开工动作按阶段装配下发，不要让子 Agent '
                             '自己去规则库里翻；停用和旧版规则不可读。'),
                }
                return {'ok': True, 'data': data}
            with service.db.transaction() as db:
                if payload.get('action') == 'prepare_workflow':
                    payload = mcp.resolve_params(db, payload)
                    data = mcp.prepare_workflow(db, payload, workflow_definition)
                    # 与导演开工共用同一阶段判断：世界整理已放行时，预览起点改为转分镜。
                    runs = mcp.stage_reviews.harness_reviews if mcp.stage_reviews else None
                    if runs is not None:
                        data = runs.annotate_start_progress(db, payload, data)
                    return {'ok': True, 'data': data}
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

    def _repair_opinions_query(payload):
        """插件返修意见查询：筛选条件直接放在请求体，与 query_drama 的 repair_opinions 同源。"""
        payload = {key: value for key, value in (payload or {}).items() if key != 'action'}
        try:
            with service.db.transaction() as db:
                payload = mcp.resolve_params(db, payload)
                data = opinions.query_opinions(mcp.drama, db, payload,
                                               short_ids=mcp.short_ids)
            return {'ok': True, 'data': data}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception as exc:
            return internal_error('query', exc)

    @api.post('/repair-opinions/query')
    def repair_opinions_query(payload: dict):
        return _repair_opinions_query(payload)

    def _write(payload):
        if payload.get('action') in MANAGED_ACTIONS:
            return failed(lambda value: mcp.managed(value), payload)
        try:
            with service.db.transaction() as db:
                # 短编号先统一解析，后续写入、采用清单和自动审核都使用内部编号。
                payload = mcp.resolve_params(db, payload)
                data = mcp.write(db, payload)
                data = mcp.attach_used_skills(db, payload, data)
            if payload.get('action') in ('abandon_run', 'rerun_stage', 'set_serial_plan') and not data.get('preview'):
                runs = mcp.stage_reviews.harness_reviews if mcp.stage_reviews else None
                if runs:
                    for key in [data.get('run_id'), *data.get('updated_runs', []),
                                *(r['run_id'] for r in data.get('downstream', []))]:
                        if key:
                            runs._notify(key)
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

    def _admin_password():
        drama_config = (service.config or {}).get('drama', {}) or {}
        return str(drama_config.get('admin_password') or ADMIN_PASSWORD_DEFAULT)

    def _local_control_ok(request):
        """研发验收入口额外核对本机控制令牌；中间件已校验，这里再明确一层。"""
        token = getattr(getattr(request.app, 'state', None), 'token', None)
        if not token:
            return True
        return secrets.compare_digest(request.headers.get('x-control-token', ''), token)

    def _admin(payload, request=None):
        payload = payload or {}
        action = payload.get('action')
        acceptance_action = ADMIN_ACCEPTANCE_ACTIONS.get(action)
        password_ok = str(payload.get('password') or '') == _admin_password()
        if acceptance_action:
            # B12：研发验收走本机控制凭证（MCP 桥接自动携带），也接受管理员口令。
            if not password_ok and not (request is not None and _local_control_ok(request)):
                return error_response('CONTROL_TOKEN_REQUIRED',
                                      '研发验收记录只能从本机控制入口维护')
        elif not password_ok:
            return error_response('ADMIN_PASSWORD_REQUIRED',
                                  '管理员口令不正确；规则库维护仅限开发维护使用')
        try:
            if action == 'restore_scheduler':
                runs = mcp._director_runs()
                if runs is None:
                    raise DramaError('NOT_IMPLEMENTED', '工作流未启用')
                return {'ok': True, 'data': runs.restore_scheduler(payload)}
            if acceptance_action:
                if not str(payload.get('conversation') or '').strip():
                    raise DramaError('INVALID_ARGUMENT', '请在 Harness 对话中维护研发验收记录',
                                     field='conversation')
                runs = mcp._director_runs()
                if runs is None:
                    raise DramaError('NOT_IMPLEMENTED', '导演工作流未启用，暂不能维护研发验收记录')
                return {'ok': True, 'data': runs.acceptance(acceptance_action, payload)}
            if action == 'list':
                with service.db.transaction() as db:
                    items = mcp.drama.list_knowledge(
                        db, kind=payload.get('kind'), project_id=payload.get('project_id'),
                        category=payload.get('category'), include_disabled=True)
                    return {'ok': True, 'data': items}
            if action == 'detail':
                with service.db.transaction() as db:
                    row = mcp.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                         'drama_knowledge_item')
                    data = read_knowledge(row, payload)
                    data.update(enabled_view(row.data))
                    return {'ok': True, 'data': data}
            if action == 'skill_upload':
                with service.db.transaction() as db:
                    project = mcp._project(db, payload['project_id']) if payload.get('project_id') else None
                    return {'ok': True, 'data': mcp.skill_upload(db, payload, project)}
            mapped = ADMIN_WRITE_MAP.get(action) or (
                action if action in ADMIN_WRITE_ACTIONS else None)
            if not mapped:
                raise DramaError('INVALID_ARGUMENT', '不支持的管理动作', reason=ACCEPTANCE_ADMIN_HINT)
            with service.db.transaction() as db:
                data = mcp.write(db, {**payload, 'action': mapped}, admin=True)
            return {'ok': True, 'data': data}
        except DramaError as exc:
            return error_response(exc.code, exc.message, details=exc)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception as exc:
            return internal_error('admin', exc)

    @api.post('/admin')
    def admin(request: Request, payload: dict | None = None):
        return _call(diagnostics, 'admin', payload or {},
                     lambda value: _admin(value, request), _queue_wait_from(request))

    def _suggestion(payload):
        payload = payload or {}
        try:
            if service.db is not None and mcp._has_short_code(payload):
                with service.db.transaction() as db:
                    payload = mcp.resolve_params(db, payload)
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

