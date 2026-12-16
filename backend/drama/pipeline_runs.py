"""Durable director execution and event-driven delivery to a bound Harness chat."""

import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from ..database import Database, Entity
from . import pipeline_director as director_work
from . import pipeline_materials as materials
from . import pipeline_world
from . import short_ids
from .image_handoff import segment_list_version as image_segment_list_version
from .image_handoff import validate_submission as validate_image_submission
from .pipeline_images import fresh_review_run_id, image_batch_delivery, image_review_owners
from .pipeline_production import (confirm_media, confirmed_inputs, director_parts, image_review_candidates, merge_storyboard, prepared_requests, production_batch, production_inputs,
                                  publish_production, scene_profile_inputs, seconds, source_script, storyboard_edits,
                                  storyboard_locations, storyboard_scope, storyboard_shots, structured, validate_image_preparation,
                                  asset_inputs, document_body, save_stage_document, white_capture_inputs)
from .pipeline_world import current_document, nonempty_text, normalize_world, publish_world, validate_world, world_assets
from .service import ASSET_PROFILE_KIND, DramaError, alive, doc_scope, ordered_segment_rows, raise_issues

RUN_KIND = 'drama_pipeline_run'
ACTIVE_TASKS = {'ready', 'running'}
REVIEW_REQUEST_KIND = 'drama_harness_review_request'
SERIAL_PLAN_KIND = 'drama_serial_plan'
REVIEW_TARGET_TYPES = {'写剧本': 'script', '导演设计': 'director_design', '转分镜': 'storyboard',
                       '写提示词': 'prompt', '物理世界整理': 'world'}
# 换司机（调度者交接）除四个独立审核阶段外，素材规划、生图备图和物理世界整理也可换人；
# 未收稿任务连同已有领取和审核留痕保留，已收稿任务不改责任人。
HANDOVER_EXTRA_STAGES = ('world', 'image_plan', 'image_prepare')
ACTIVE_IMAGE_JOBS = {'queued', 'preparing', 'submitting', 'running', 'unknown', 'collecting'}
MAX_RESULT_BYTES = 512 * 1024
CLAUSE = re.compile(r'^#{2,6}\s+(\d+\.\d+)(?!\.\d)(?=\s|[、.：:]|$)', re.M)
TABLE_CLAUSE = re.compile(r'^\|\s*(\d+\.\d+)\s*\|[^\n]+$', re.M)
SEGMENT_MARK = re.compile(r'【(全局说明|[A-Z])段(开始|结束)】')
REVIEW_VERDICTS = ('pass', 'issues', 'not_applicable')
REVIEW_PHASES = {'review', 'world_review', 'production_review', 'production_evidence_review'}
# 世界放行按文稿交付：插件收取最终正文，交稿工具只做预检；缺少交付名单时仍按此推断。
WORLD_RELEASE_PHASES = ('world_release',)
TASK_RETRYABLE_FAILURES = {'disconnect', 'timeout', 'provider_error', 'host_cancel', 'child_ended', 'output_limit'}
TASK_AUTOMATIC_RETRY_LIMIT = 2
# 中断原因：只有明确的用户停止证据才判人工打断，其余按实际来源分别记录。
# 作者回合达到输出上限属于自动中断，按可恢复暂停记录，不进入 USER_STOP_KINDS。
PAUSE_KINDS = ('user_stop', 'host_cancel', 'timeout', 'disconnect', 'output_limit', 'child_ended',
               'rejected', 'unknown')
PAUSE_LABELS = {'child_ended': '待补交', 'user_stop': '人工打断', 'host_cancel': '宿主取消中断',
                'disconnect': '连接中断', 'timeout': '等待超时', 'rejected': '校验退回',
                'output_limit': '作者输出上限'}
# 用户明确叫停与「待补料、超时、断线」等可恢复暂停分开：叫停中止自动推进，
# 迟到正式交稿只保存为待处理内容；可恢复暂停仍按原流程收稿并恢复运行。
USER_STOP_KINDS = ('user_stop', 'host_cancel')
HELD_SUBMISSION_LIMIT = 20
# 恢复范围：插件历史上用过 only_current 与 recover_only/stop_after_release 两套拼写，含义一致。
RECOVER_SCOPE_ALIASES = ('only_current', 'recover_only', 'stop_after_release')
# 开工输入签名：复用旧轮次前先核对采用稿、导演稿、分镜稿、素材规划与物理世界放行版本。
INPUT_SIGNATURE_DOCUMENTS = (('script_document_id', '采用剧本'), ('director_document_id', '导演稿'),
                             ('storyboard_document_id', '分镜稿'), ('image_plan_document_id', '素材规划'),
                             ('source_document_id', '原文'))
INPUT_SIGNATURE_REQUEST = ('project_id', 'episode_id', 'stage', 'start', 'end', 'segment_id',
                           'image_preparation_run_id', 'image_request_id', 'revision',
                           'write_granularity', 'review_granularity')
STEP_PHASE = {'release': 'design', 'world_revision': 'world', 'world_release': 'world',
              'production_revision': 'production', 'production_release': 'production',
              'production_evidence_release': 'production'}
# 大量长稿下的恢复查询：先只取排序必需列，再按主键分批取整行，顺序按第一步还原。
ROW_BATCH = 50

# 独立审核交接和研发验收记录分别落在轮次之外，与生产审核回执分开保存。
ACCEPTANCE_KIND = 'drama_acceptance_record'
REVIEW_CORRECTION_KINDS = ('placeholder', 'trial', 'missing_material')
REVIEW_CORRECTION_LABELS = {'placeholder': '占位结论', 'trial': '试交结论',
                            'missing_material': '缺少审核材料'}
ACCEPTANCE_RESULTS = ('pass', 'fail', 'unverifiable')
ACCEPTANCE_RESULT_LABELS = {'pass': '通过', 'fail': '未通过', 'unverifiable': '无法验证'}
DISPATCHER_LIMIT = 128
# 任务级恢复与派工绑定：身份、领取、调度代次、输入修订和交付方式随任务保存，任务收稿后清理。
DISPATCH_BINDING_FIELDS = ('conversation', 'run_id', 'run_code', 'task_id', 'task_code',
                           'author', 'original_author', 'dispatcher', 'writer_generation',
                           'takeover_generation', 'input_revision', 'claimed', 'claimed_at',
                           'delivery_mode', 'required_delivery', 'submit_action',
                           'dispatch_generation', 'turn_id', 'episode_id', 'scope',
                           'last_channel', 'state', 'established_at', 'expired')
# 交法、派工核对与日志：每次派工只给一个有效交稿动作；任务要求的交法、实际传输渠道和
# 预检/暂存/正式收稿结果分别记录。日志沿用控制日志出口，只写元数据，不写正文和凭据。
DISPATCH_LOG_KIND = 'drama_dispatch.event'
DISPATCH_LOG_LIMIT = 100
BINDING_HISTORY_LIMIT = 20
DELIVERY_ACTIONS = {'document': 'chat_final_reply', 'tool': 'submit_document'}
DELIVERY_ACTION_LABELS = {'document': '把本回合最终完整正文交回聊天',
                          'tool': '调用交稿工具提交完整正文'}
DELIVERY_CHANNEL_LABELS = {'chat_final_reply': '聊天最终正文自动收件', 'tool_submit': '交稿工具',
                           'mcp_submit': 'MCP 交稿入口', 'mcp_claim': 'MCP 领取入口',
                           'unknown': '未上报'}
DELIVERY_CHANNEL_ALIASES = {'chat': 'chat_final_reply', 'document': 'chat_final_reply',
                            'auto': 'chat_final_reply', 'chat_receipt': 'chat_final_reply',
                            'tool': 'tool_submit', 'mcp': 'mcp_submit'}
# 恢复/断线重连/领取/状态变化时的派工核对触发来源，只用于日志与恢复视图，不改变业务判定。
DISPATCH_CHECK_TRIGGERS = ('startup', 'reconnect', 'claim', 'recover', 'resume', 'takeover',
                           'reassign', 'submit', 'stage', 'state_change', 'fail')
RECOVERY_CATEGORY_LABELS = {'running': '可继续', 'interrupted': '可继续（上次执行被打断）',
                            'manual_stop': '人工停机', 'waiting_material': '等待补料',
                            'identity_error': '身份错误', 'world_conflict': '档案冲突',
                            'prechecked': '已预检', 'received': '已收稿', 'released': '已放行'}
# 事务提交后的恢复通知挂在 Session 类级事件上，只在会话 info 里登记待唤醒项；
# 不在事务内临时增删监听器，避免 SQLAlchemy 在派发过程中迭代监听器集合时被修改。
_NOTIFY_LISTENERS_READY = False
_NOTIFY_LISTENERS_LOCK = threading.Lock()


def _ensure_notify_listeners():
    global _NOTIFY_LISTENERS_READY
    if _NOTIFY_LISTENERS_READY:
        return
    with _NOTIFY_LISTENERS_LOCK:
        if _NOTIFY_LISTENERS_READY:
            return
        from sqlalchemy import event as sa_event
        from sqlalchemy.orm import Session

        @sa_event.listens_for(Session, 'after_commit')
        def _after_commit_notify(session):
            callbacks = session.info.pop('_drama_after_commit', None)
            if callbacks:
                for callback in callbacks:
                    callback()

        @sa_event.listens_for(Session, 'after_rollback')
        def _after_rollback_notify(session):
            session.info.pop('_drama_after_commit', None)

        _NOTIFY_LISTENERS_READY = True
# 新增入口使用稳定原因码；旧路由为兼容保留原错误码，并在详情里带同一 reason_code。
RECOVERY_REASON_CODES = ('RUN_NOT_FOUND', 'INVALID_CODE', 'TASK_NOT_IN_RUN', 'DISPATCH_SESSION_MISMATCH',
                         'AUTHORIZATION_EXPIRED', 'AUTHOR_MISMATCH', 'NOT_CLAIMED',
                         'WORLD_SNAPSHOT_MISSING', 'WORLD_SNAPSHOT_INVALID',
                         'WORLD_VERSION_CHANGED', 'WORLD_LEGACY_FIELD_RESIDUE')
WORLD_RELEASE_CODES = ('WORLD_SNAPSHOT_MISSING', 'WORLD_SNAPSHOT_INVALID', 'WORLD_VERSION_CHANGED',
                       'WORLD_LEGACY_FIELD_RESIDUE',
                       'WORLD_ASSET_CONFLICT', 'WORLD_REFERENCE_CONFLICT', 'WORLD_INPUT_CHANGED')
# 暂存隔离原因：只有网络中断类允许自动重传，其余留痕后交原作者确认或按原因重做。
ISOLATION_REASON_CODES = {'author_mismatch': '作者不符', 'dispatch_mismatch': '调度会话不符',
                          'submitter_not_authorized': '提交人不在本轮授权范围',
                          'not_claimed': '任务未领取', 'validation_failed': '业务校验未通过',
                          'stale_input': '输入版本已过期', 'superseded': '已有不同正式回执',
                          'manual_stop': '人工冻结或暂停',
                          'task_not_in_run': '任务不属于该轮次', 'run_not_found': '轮次不存在',
                          'invalid_code': '编号无法识别',
                          'authorization_expired': '派工授权已过期',
                          'world_snapshot_missing': '缺少开工档案快照',
                          'world_snapshot_invalid': '开工快照不可用',
                          'world_version_changed': '档案版本已变化',
                          'world_legacy_residue': '沿用档案残留旧字段',
                          'world_conflict': '档案同名或类型冲突',
                          'transport_interrupted': '网络中断可重试'}
RETRYABLE_ISOLATION_CODES = ('transport_interrupted', 'network', 'timeout', 'disconnect')
# 有效候选只排除确定性内容退稿：网络中断、权限异常、未领取、旧调度和人工暂停都不是坏稿。
DRAFT_REJECTION_CODES = ('validation_failed', 'world_snapshot_missing', 'world_snapshot_invalid',
                         'world_version_changed', 'world_legacy_residue', 'world_conflict')
# 权限类失败不自动重试：即使任务后来补交成功，也需调度者明确续跑。
PERMISSION_FAILURE_CODES = ('AUTHOR_MISMATCH', 'SCOPE_MISMATCH', 'SUBMITTER_NOT_AUTHORIZED',
                            'REVIEWER_CANNOT_CREATE', 'AUTHORIZATION_EXPIRED',
                            'DISPATCH_SESSION_MISMATCH', 'TARGET_NOT_VERIFIED',
                            'TARGET_IS_REVIEWER', 'PERMISSION_DENIED', 'authorization_expired',
                            'author_mismatch', 'dispatch_mismatch', 'submitter_not_authorized')
AUTO_RESUME_RETRY_LIMIT = 3
REASSIGN_PENDING_TTL = 600
DISPATCH_HANDOVER_TTL = 600
RECOVERY_NOTICE_LIMIT = 100
RECOVERY_ERROR_LIMIT = 10
RECOVERY_PAUSE_LIMIT = 10
DELIVERY_LOG_LIMIT = 50
RECOVERY_CURSOR_BASE = '0000000000000||0000'
# 监督退出原因：宿主侧手动停止监督与用户整轮叫停分开；平台只把明确叫停视为停机。
SUPERVISOR_EXIT_REASONS = {
    'normal': '正常结束', 'owner_released': '负责人释放', 'host_restart': '宿主重启',
    'user_stop': '用户叫停', 'dispatch_failed': '无法派发', 'manual_stop': '手动停止监督',
    'superseded': '被新监督取代', 'run_paused': '轮次暂停', 'unknown': '未知'}
SUPERVISOR_EXIT_REASON_ALIASES = {
    'normal': 'normal', 'done': 'normal', 'completed': 'normal', 'finished': 'normal',
    '正常结束': 'normal', '正常退出': 'normal',
    'owner_released': 'owner_released', 'released': 'owner_released',
    'owner_exit': 'owner_released', '负责人释放': 'owner_released',
    'host_restart': 'host_restart', 'restart': 'host_restart', '宿主重启': 'host_restart',
    'user_stop': 'user_stop', 'user_stopped': 'user_stop', 'user_cancel': 'user_stop',
    '用户叫停': 'user_stop', '人工停机': 'user_stop',
    'dispatch_failed': 'dispatch_failed', 'dispatch_fail': 'dispatch_failed',
    '无法派发': 'dispatch_failed',
    'manual_stop': 'manual_stop', 'manual': 'manual_stop', '手动停止监督': 'manual_stop',
    'superseded': 'superseded', '被新监督取代': 'superseded',
    'run_paused': 'run_paused', 'paused': 'run_paused', '轮次暂停': 'run_paused',
    'unknown': 'unknown', 'lost': 'unknown', 'unreachable': 'unknown', '未知': 'unknown'}
# 派工投递事实：未发、已发、已送达、失败和未知互不冒充；已送达只表示宿主已接受本次派工，
# 不等于作者已开始，也不等于已收到正式回执。旧记录没有上报时按未知处理，不推断已发或失败。
DISPATCH_DELIVERY_STATES = ('not_sent', 'sent', 'delivered', 'failed', 'unknown')
DISPATCH_DELIVERY_LABELS = {'not_sent': '派工尚未发出',
                            'sent': '派工已发出，尚未确认送达',
                            'delivered': '派工已送达', 'failed': '派工投递失败',
                            'unknown': '派工投递结果未知'}
DISPATCH_DELIVERY_ALIASES = {
    'not_sent': 'not_sent', 'unsent': 'not_sent', 'pending': 'not_sent', '未发': 'not_sent',
    'sent': 'sent', '已发': 'sent',
    'delivered': 'delivered', 'accepted': 'delivered', '成功': 'delivered',
    'failed': 'failed', 'fail': 'failed', '失败': 'failed',
    'unknown': 'unknown', '未知': 'unknown'}
DISPATCH_DELIVERY_HISTORY_LIMIT = 20
# 活动监督在无事件时保持静默的时限；超时且仍有未完成任务时，平台按监督中断登记等待宿主恢复。
SUPERVISOR_STALE_SECONDS = 300
SUPERVISOR_HISTORY_LIMIT = 10
STAGING_LIMIT = 50
ISOLATION_LIMIT = 50
# 占位、试交和缺料依据的识别：只拦明确无实际依据的结论，不评价具体判断内容。
PLACEHOLDER_EVIDENCE = re.compile(
    r'(占位|待补|待填|TODO|todo|xxx|XXX|示例文字|测试文字|模板占位|同上|见聊天|'
    r'无法判断|暂时空着|（略）|\(略\)|略过)')
TRIAL_EVIDENCE = re.compile(r'(试交|测试提交|试验提交|先交一版|走个流程|试提交)')
MISSING_EVIDENCE = re.compile(r'(缺稿|缺资料|材料缺失|未提供|读不到|无法读取|没有收到|缺少稿件)')
GENERIC_EVIDENCE = re.compile(r'(已审|通过|无问题|没问题|已看|已阅|检查完毕|已完成|OK|ok|同上)')


def user_stop_state(data):
    """读取用户明确叫停状态：只有暂停原因是用户停止才中止推进，其余按可恢复暂停处理。

    返回稳定结构供收稿、恢复视图和预检共用；老数据没有暂停记录时按未叫停处理。
    """
    data = data or {}
    pause = data.get('pause') or {}
    kind = pause.get('kind')
    stopped = (pause['manual_interrupt'] if type(pause.get('manual_interrupt')) is bool
               else kind in USER_STOP_KINDS)
    return {'stopped': stopped, 'kind': kind,
            'label': PAUSE_LABELS.get(kind) or ('人工打断' if stopped else '暂停'),
            'message': pause.get('message'), 'task_id': pause.get('task_id'),
            'at': pause.get('at'), 'source': 'pause' if pause else None}


def recover_scope(payload):
    """统一恢复范围：only_current 与 recover_only/stop_after_release 两套拼写等价。

    只有“当前节点”表示本次恢复放行即停；显式 false 或缺省表示恢复全流程。
    """
    payload = payload or {}
    for key in RECOVER_SCOPE_ALIASES:
        if payload.get(key) is True:
            return 'current_node'
    return 'full'


def recovery_cursor(at_ms, run_id, seq):
    """恢复通知游标：毫秒时间、轮次与轮内序号定长拼接，字符串顺序即发生顺序。"""
    return '%013d|%s|%04d' % (int(at_ms or 0), run_id or '', int(seq or 0))


def recovery_cursor_key(cursor):
    """解析游标用于比较；格式不可识别时返回 None，调用方按失效处理。"""
    if not isinstance(cursor, str):
        return None
    parts = cursor.split('|')
    if len(parts) != 3 or not parts[0].isdigit() or not parts[2].isdigit():
        return None
    return (int(parts[0]), parts[1], int(parts[2]))


def candidate_short_code(fingerprint, normalized_fingerprint, used=None):
    """候选短码：取规范化指纹前缀；同一集合内碰撞时向外扩展，保持同一内容短码稳定。"""
    base = optional_id(normalized_fingerprint) or optional_id(fingerprint) or ''
    if not base:
        return None
    used = used or set()
    length = 8
    while length <= len(base) and base[:length] in used:
        length += 2
    if length > len(base):
        length = min(len(base), 12)
    code = base[:length]
    return code or None


DIAGNOSTIC_ERROR_KEYS = ('code', 'reason_code', 'field', 'location', 'message', 'reason',
                         'fixable', 'step', 'allowed_values')


def diagnostic_error(item):
    """日志和错误历史里只保留可排查的字段，不带原始正文、快照明细或凭据。"""
    if not isinstance(item, dict):
        return None
    safe = {key: item.get(key) for key in DIAGNOSTIC_ERROR_KEYS if item.get(key) is not None}
    return safe or None


def first_actionable_error(error):
    """取错误里第一条可修项：优先 errors 中明确可修的第一条，否则第一条，不混入状态说明。"""
    extra = getattr(error, 'extra', None) or {}
    issues = [item for item in extra.get('errors') or [] if isinstance(item, dict)]
    if not issues:
        return None
    found = next((item for item in issues if item.get('fixable') not in (False, None)), issues[0])
    return diagnostic_error(found)


STATUS_NOTE_RE = re.compile(
    r'正式提交已按|按定稿原样|已按定稿|已按原样|提交已按|提交已按原样|'
    r'已按.*原样(?:收下|提交|处理)|正式提交.*(?:完成|成功|原样)|交稿.*(?:完成|成功|已按)')


def is_status_note_text(value):
    """聊天摘要/状态说明不是交稿正文：只匹配短的状态叙述，不把长正文误判。"""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or len(text) > 2000 or text.startswith(('{', '[')):
        return False
    return bool(STATUS_NOTE_RE.search(text))


def raise_status_note_error():
    raise DramaError(
        'STATUS_NOTE_NOT_BODY',
        '收到的是交稿工具之后的聊天摘要/状态说明，不是正文；正文须为本次完整内容',
        400, field='result', reason='状态说明不能作为交稿正文',
        extra={'reason_code': 'STATUS_NOTE_NOT_BODY', 'isolated': None,
               'retryable': False, 'needs_author_confirmation': False,
               'status_note': '状态说明已单独记录，不进入正文解析，也不产生回执',
               'next_action': '请把真正的正文作为 result 重新预检或提交；状态说明放在 status_note'})

def actionable_fields(errors):
    """从错误清单汇总可修字段，按出现顺序去重；不保存正文。"""
    fields = []
    for item in errors or []:
        if not isinstance(item, dict):
            continue
        field = optional_id(item.get('field'))
        if field and field not in fields:
            fields.append(field)
    return fields


def load_ordered(db, ids_statement):
    """按 ids_statement 的排序只取编号，再按主键分批取整行，返回顺序与排序一致。

    排序缓冲里只出现编号、创建时间等窄列，不会让 MySQL 对含整篇正文的整行做 filesort。
    """
    ids = list(db.scalars(ids_statement))
    if not ids:
        return []
    rows = {}
    for start in range(0, len(ids), ROW_BATCH):
        chunk = ids[start:start + ROW_BATCH]
        for row in db.scalars(select(Entity).where(Entity.id.in_(chunk))):
            rows[row.id] = row
    return [rows[item] for item in ids if item in rows]


def review_correction_kinds(result):
    """按已生效回执的审核依据识别占位、试交或缺料结论，供旧回执纠正时核对失效原因。"""
    kinds = []
    if not isinstance(result, dict):
        return kinds
    reasons = [str(result.get('reason') or '').strip()]
    details = result.get('clauses')
    if isinstance(details, list):
        reasons += [str(item.get('reason') or '').strip()
                    for item in details if isinstance(item, dict)]
    texts = [text for text in reasons if text]
    all_placeholder = bool(texts) and all(PLACEHOLDER_EVIDENCE.search(text) for text in texts)
    repeated = (len(texts) >= 3 and len(set(texts)) == 1
                and (bool(PLACEHOLDER_EVIDENCE.search(texts[0]))
                     or bool(GENERIC_EVIDENCE.search(texts[0])) or len(texts[0]) <= 4))
    if not texts or all_placeholder or repeated:
        kinds.append('placeholder')
    joined = ' '.join(texts)
    if TRIAL_EVIDENCE.search(joined):
        kinds.append('trial')
    if MISSING_EVIDENCE.search(joined):
        kinds.append('missing_material')
    return kinds


def review_evidence_issues(result):
    """检查审核结论是否属于占位、试交或把缺料当不适用，返回问题列表；空列表表示可受理。

    只拦明确没有实际依据的结论；判断内容本身是否成立仍由审核员负责。
    """
    problems = []
    if not isinstance(result, dict):
        return problems
    detected = review_correction_kinds(result)
    if 'placeholder' in detected:
        problems.append('审核依据是占位或重复文字，不能作为正式结论')
    if 'trial' in detected:
        problems.append('试交或测试提交的结论不能作为正式回执')
    if result.get('verdict') == 'not_applicable' and 'missing_material' in detected:
        problems.append('缺少审核材料不能判为不适用；请登记缺项并等待补料')
    return problems


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


# ---------------------------------------------------------------- 身份、绑定与暂存隔离
def optional_id(value):
    """取可空的标识文字：去空格后为空按未提供处理，避免把空串当成一次身份声明。"""
    return value.strip() if isinstance(value, str) and value.strip() else None


def service_build_version():
    """控制服务的构建版本，只用于派工日志；取不到时返回 None，不影响业务结果。"""
    try:
        from ..main import BUILD_VERSION
        return BUILD_VERSION
    except Exception:  # noqa: BLE001 独立运行或测试环境可能没有控制入口
        return None


def delivery_channel(payload):
    """实际传输渠道：插件上报优先；没有上报记 unknown，不拿任务要求的交法反推渠道。"""
    payload = payload or {}
    for key in ('delivery_channel', 'channel', 'transport'):
        value = optional_id(payload.get(key))
        if value:
            value = value.lower()
            return DELIVERY_CHANNEL_ALIASES.get(value, value)
    return 'unknown'


def candidate_type(value):
    """候选类型：回执、正文、列表、文字或空，用于在日志里区分误收的上一场回执。"""
    if value is None:
        return 'empty'
    if isinstance(value, str):
        return 'text'
    if isinstance(value, list):
        return 'list'
    if isinstance(value, dict):
        keys = set(value)
        if {'receipt_id', 'task_id'} <= keys and 'phase' in keys and not (
                keys & {'design', 'candidate', 'body', 'clauses', 'schema', 'records'}):
            return 'receipt'
        if keys & {'design', 'candidate', 'body', 'clauses', 'records', 'assets', 'requests',
                   'schema'}:
            return 'document'
        return 'object'
    return type(value).__name__


def content_length(value):
    """候选正文长度：文字按字符数，结构按规范化 JSON 字节的字符数；不保存正文本身。"""
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
    except (TypeError, ValueError):
        return None


def delivery_action(mode):
    """一种交付方式只对应一个有效交稿动作；MCP 与工具入口是同一平台的另一入口。"""
    action = DELIVERY_ACTIONS.get(mode, 'submit_document')
    return {'action': action, 'mode': mode,
            'label': DELIVERY_ACTION_LABELS.get(mode, DELIVERY_ACTION_LABELS['tool']),
            'requires_full_text': True,
            'accepts_chat_final_reply': mode == 'document',
            'tool_entry_available': True}


def delivery_matches(required, channel):
    """任务要求的交法与实际渠道是否一致：未上报渠道或未知交法返回 None。

    不一致只记录，不据此拒绝交稿：显式改派、工具补交和 MCP 入口都可能改变实际渠道，
    交法不同不能单独判定为交稿错误。
    """
    if not required or channel in (None, 'unknown'):
        return None
    if channel in ('tool_submit', 'mcp_submit'):
        return required == 'tool'
    if channel == 'chat_final_reply':
        return required == 'document'
    return None


def invalid_code_ref(value):
    """形似六位短编号但格式不合法的编号：用于区分“编号无效”和“编号有效但查无对象”。

    只按六位短编号长度判断，不把内部长编号或普通名字误判成短编号；归一化后合法的不算无效。
    """
    code = optional_id(value)
    if code is None or len(code) != short_ids.CODE_LENGTH:
        return None
    return None if short_ids.is_valid(code) else code


def invalid_code_error(code):
    """编号无效的系统错误：状态 400，提示格式要求，不查库也不暗示编号是否存在。"""
    return DramaError('INVALID_CODE',
                      '编号“%s”不是有效的六位短编号；六位编号由大写字母和数字组成，'
                      '不含 0/O/1/I' % code, 400,
                      extra={'reason_code': 'INVALID_CODE', 'ref': code,
                             'next_action': '核对派工消息里的轮次或任务短编号；'
                                            '内部完整编号仍可直接使用'})


def isolation_code(error):
    """把提交失败映射成暂存隔离原因码：身份、过期输入、校验失败和档案冲突分开留痕。"""
    mapping = {'SCOPE_MISMATCH': 'author_mismatch', 'AUTHOR_MISMATCH': 'author_mismatch',
               'SUBMITTER_NOT_AUTHORIZED': 'submitter_not_authorized',
               'REVIEWER_CANNOT_CREATE': 'author_mismatch',
               'DISPATCH_SESSION_MISMATCH': 'dispatch_mismatch', 'NOT_CLAIMED': 'not_claimed',
               'ALREADY_RECEIVED': 'superseded', 'TASK_NOT_IN_RUN': 'task_not_in_run',
               'RUN_NOT_FOUND': 'run_not_found', 'INVALID_CODE': 'invalid_code',
               'AUTHORIZATION_EXPIRED': 'authorization_expired', 'CONFLICT': 'stale_input',
               'INVALID_ARGUMENT': 'validation_failed',
               'WORLD_SNAPSHOT_MISSING': 'world_snapshot_missing',
               'WORLD_SNAPSHOT_INVALID': 'world_snapshot_invalid',
               'WORLD_VERSION_CHANGED': 'world_version_changed',
               'WORLD_LEGACY_FIELD_RESIDUE': 'world_legacy_residue',
               'WORLD_ASSET_CONFLICT': 'world_conflict'}
    return mapping.get(getattr(error, 'code', ''), 'validation_failed')


# 对外原因码与隔离原因之间的别名：交稿拒绝沿用稳定原因码，隔离摘要统一用可读原因。
ISOLATION_CODE_ALIASES = {'MANUAL_STOP': 'manual_stop',
                          'SUBMITTER_NOT_AUTHORIZED': 'submitter_not_authorized',
                          'REVIEWER_CANNOT_CREATE': 'author_mismatch',
                          'RUN_NOT_FOUND': 'run_not_found',
                          'INVALID_CODE': 'invalid_code',
                          'TASK_NOT_IN_RUN': 'task_not_in_run',
                          'DISPATCH_SESSION_MISMATCH': 'dispatch_mismatch',
                          'AUTHORIZATION_EXPIRED': 'authorization_expired',
                          'NOT_CLAIMED': 'not_claimed',
                          'AUTHOR_MISMATCH': 'author_mismatch',
                          'ALREADY_RECEIVED': 'superseded',
                          'WORLD_SNAPSHOT_MISSING': 'world_snapshot_missing',
                          'WORLD_SNAPSHOT_INVALID': 'world_snapshot_invalid',
                          'WORLD_VERSION_CHANGED': 'world_version_changed',
                          'WORLD_LEGACY_FIELD_RESIDUE': 'world_legacy_residue',
                          'WORLD_ASSET_CONFLICT': 'world_conflict'}


def isolation_reason_code(error):
    """把交稿错误的稳定原因码映射成隔离原因码；未登记的原因码按错误类型推断。"""
    extra = getattr(error, 'extra', None) or {}
    reason = extra.get('reason_code')
    reason = ISOLATION_CODE_ALIASES.get(reason, reason)
    if reason in ISOLATION_REASON_CODES:
        return reason
    return isolation_code(error)


def isolation_next_action(code):
    """隔离原因对应的下一步：有权限的人按此恢复，无权限的人不接触其他会话资料。"""
    return {'author_mismatch': '请由原作者、当前调度者或本轮登记的责任人交稿',
            'submitter_not_authorized': '请由本轮登记的身份提交；原调度会话不可用时先由获授权负责人接管原轮次',
            'dispatch_mismatch': '请司机按当前接管代次恢复调度后再交稿',
            'not_claimed': '先由司机恢复调度并派工，原作者再交稿',
            'manual_stop': '未经用户授权解冻前不继续；解冻后由当前调度者只恢复当前节点，放行即停',
            'validation_failed': '按退回原因修正本稿后重新交稿，不需要删除暂存文件',
            'stale_input': '按当前轮次输入版本重新生成稿件后提交',
            'superseded': '保留正式回执。只有独立审核结论可纠正；创作稿请负责人先预览重跑影响。',
            'task_not_in_run': '请按任务短码确认所属轮次后重试',
            'run_not_found': '请核对派工消息里的轮次短码；编号无误时确认当前会话是否在本轮授权范围',
            'invalid_code': '请核对派工消息里的六位轮次或任务短码；非法编号不会自动当成长编号使用',
            'authorization_expired': '派工绑定已按当前接管代次失效；请由司机按最新绑定恢复后再操作',
            'world_snapshot_missing': '由原作者核实身份后显式采用当前档案，并重新登记本轮档案版本',
            'world_snapshot_invalid': '开工快照不可用（原值已保留）；逐项核对当前档案版本后显式采用',
            'world_version_changed': '刷新档案资料后重新预检，再正式提交',
            'world_legacy_residue': '沿用档案去掉新建初始状态、保留公用说明后重新预检',
            'world_conflict': '同名或类型不符的档案交人工判断，确认复用后再提交',
            'transport_interrupted': '内容与身份已核对，可安全重传一次'}.get(code, '请核对后重新提交')


def world_release_validator():
    """取世界模块提供的只读发布校验器；导入存在就用，缺失返回 None 由轮次侧回退本地检查。"""
    for name in ('world_release_validate', 'validate_world_release'):
        validator = getattr(pipeline_world, name, None)
        if callable(validator):
            return validator
    return None


def _snapshot_state_of(data):
    """只读判断开工快照状态：空列表是已知状态，字段缺失与类型错误分开，不把空清单当缺快照。"""
    data = data if isinstance(data, dict) else {}
    if 'world' not in data:
        return 'missing'
    raw = data.get('world')
    if not isinstance(raw, list):
        return 'invalid'
    if not raw:
        return 'empty'
    return 'present'


def _snapshot_problems_of(data):
    """开工快照中不可用的条目摘要：只列位置、缺失字段和原值，不展开整份档案。"""
    raw = (data or {}).get('world')
    if not isinstance(raw, list):
        return [{'field': 'world', 'reason': '开工快照不是列表'}]
    problems = []
    for number, item in enumerate(raw):
        if not isinstance(item, dict):
            problems.append({'field': 'world', 'location': '开工快照[%d]' % number,
                             'reason': '条目不是对象', 'raw_value': str(item)[:80]})
            continue
        if not isinstance(item.get('id'), str) or not item['id'].strip():
            problems.append({'field': 'id', 'location': '开工快照[%d]' % number,
                             'reason': '条目缺少档案编号', 'raw_value': None})
        elif 'version' not in item or type(item.get('version')) is not int:
            problems.append({'field': 'version', 'profile_id': item.get('id'),
                             'location': '开工快照[%d] %s' % (number, item.get('name') or ''),
                             'reason': '条目缺少可用版本', 'raw_value': item.get('version')})
    return problems


# ---------------------------------------------------------------- 任务执行设置
# 根任务保存发起设置与用户授权；旧轮次没有该字段时按“未提供”处理，不猜模型、不阻断读取。
SETTING_SOURCES = ('user', 'agent', 'config', 'unknown')
SETTING_TEXT_LIMIT = 200
SETTING_NOTE_LIMIT = 500
REASONING_AUTO = 'auto'
REASONING_OFF = 'off'
# 零问题放行只发布原稿；正文短到此比例以下判为全文缩写，不按局部修改受理。
ABBREVIATION_RATIO = 0.6
DEFAULT_SETTINGS_NOTE = '未提供当前模型清单，实际设置无法核实'


def _setting_text(value, label, limit=SETTING_TEXT_LIMIT):
    if value is None:
        return None
    if not isinstance(value, str):
        raise DramaError('INVALID_ARGUMENT', f'{label}必须是文字', field=label)
    value = value.strip()
    if not value:
        return None
    if len(value) > limit:
        raise DramaError('INVALID_ARGUMENT', f'{label}过长，请控制在 {limit} 字以内', field=label)
    return value


def reasoning_state(value):
    """思考强度区分未提供、自动、关闭和指定等级；不猜等级。"""
    if value is None:
        return 'not_provided'
    if value == REASONING_AUTO:
        return 'auto'
    if value == REASONING_OFF:
        return 'off'
    return 'level'


def normalize_task_settings(payload):
    """把入口传来的任务执行设置归一成可保存结构；未传返回 None（按未提供处理）。"""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise DramaError('INVALID_ARGUMENT', '任务执行设置必须是对象', field='task_settings')
    provider = _setting_text(payload.get('provider'), '服务商')
    model = _setting_text(payload.get('model'), '模型')
    reasoning = _setting_text(payload.get('reasoning_effort'), '思考强度', 64)
    source = payload.get('source') if payload.get('source') in SETTING_SOURCES else 'unknown'
    workflow_version = _setting_text(payload.get('workflow_version'), '工作流版本')
    initiator = _setting_text(payload.get('initiator'), '发起人', 128)
    return {'provided': any(value is not None for value in (provider, model, reasoning)),
            'provider': provider, 'model': model,
            'model_key': f'{provider}/{model}' if provider and model else model,
            'reasoning_effort': reasoning, 'reasoning_state': reasoning_state(reasoning),
            'source': source, 'workflow_version': workflow_version,
            'workflow_version_source': 'request' if workflow_version else 'platform',
            'initiator': initiator}


def normalize_authorization(payload, task_settings=None):
    """用户单独授权切换目标、范围、时间和来源；未传返回 None（按无授权处理）。"""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise DramaError('INVALID_ARGUMENT', '用户授权记录必须是对象', field='task_settings_authorization')
    target = payload.get('target')
    if target is None:
        target = {}
    if not isinstance(target, dict):
        raise DramaError('INVALID_ARGUMENT', '授权目标必须是对象', field='target')
    target = {'provider': _setting_text(target.get('provider'), '授权服务商'),
              'model': _setting_text(target.get('model'), '授权模型'),
              'reasoning_effort': _setting_text(target.get('reasoning_effort'), '授权思考强度', 64)}
    if not any(value is not None for value in target.values()):
        raise DramaError('INVALID_ARGUMENT', '授权须明确目标服务商、模型或思考强度', field='target')
    authorized_at = payload.get('authorized_at')
    if authorized_at is not None and (type(authorized_at) is not int or authorized_at <= 0):
        raise DramaError('INVALID_ARGUMENT', '授权时间须是秒级时间戳', field='authorized_at')
    expires_at = payload.get('expires_at')
    if expires_at is not None and (type(expires_at) is not int or expires_at <= 0):
        raise DramaError('INVALID_ARGUMENT', '授权到期时间须是秒级时间戳', field='expires_at')
    source = payload.get('source') if payload.get('source') in SETTING_SOURCES else 'unknown'
    return {'target': target,
            'scope': _setting_text(payload.get('scope'), '授权范围') or 'run',
            'source': source, 'authorized_at': authorized_at, 'expires_at': expires_at,
            'reason': _setting_text(payload.get('reason'), '授权原因', SETTING_NOTE_LIMIT),
            'on_expiry': 'restore'}


def apply_task_settings(data):
    """把本次开工请求里的执行设置和授权登记到轮次上；旧请求没有这两项时不写。"""
    request = data.get('request') or {}
    settings = request.get('task_settings')
    if isinstance(settings, dict) and settings:
        saved = dict(settings)
        saved['recorded_at'] = int(time.time())
        if not saved.get('workflow_version'):
            saved['workflow_version'] = data.get('fingerprint')
            saved['workflow_version_source'] = 'platform'
        data['task_settings'] = saved
    authorization = request.get('task_settings_authorization')
    if isinstance(authorization, dict) and authorization:
        saved = dict(authorization)
        if not saved.get('authorized_at'):
            saved['authorized_at'] = int(time.time())
        data['task_settings_authorization'] = saved
    return effective_task_settings(data)


def task_settings_view(data):
    """发起设置的对外视图；旧轮次没有设置时也给同名空字段，标明未提供。"""
    settings = data.get('task_settings')
    if not isinstance(settings, dict):
        return {'provided': False, 'provider': None, 'model': None, 'model_key': None,
                'reasoning_effort': None, 'reasoning_state': 'not_provided', 'source': None,
                'workflow_version': data.get('fingerprint'),
                'workflow_version_source': 'platform',
                'initiator': data.get('conversation'), 'recorded_at': None}
    return {key: settings.get(key) for key in
            ('provided', 'provider', 'model', 'model_key', 'reasoning_effort', 'reasoning_state',
             'source', 'workflow_version', 'workflow_version_source', 'initiator', 'recorded_at')}


def authorization_view(data, *, now=None):
    """用户授权记录的对外视图；无授权返回 None，到期单独标明。"""
    auth = data.get('task_settings_authorization')
    if not isinstance(auth, dict) or not auth:
        return None
    now = int(time.time()) if now is None else now
    expires_at = auth.get('expires_at')
    expired = bool(expires_at) and now >= int(expires_at)
    return {'target': dict(auth.get('target') or {}), 'scope': auth.get('scope'),
            'source': auth.get('source'), 'authorized_at': auth.get('authorized_at'),
            'expires_at': expires_at, 'reason': auth.get('reason'),
            'on_expiry': auth.get('on_expiry') or 'restore',
            'expired': expired, 'active': not expired}


def effective_task_settings(data, *, now=None):
    """实际执行设置：发起设置为准，用户授权在有效期内覆盖；阶段配置只作建议。"""
    now = int(time.time()) if now is None else now
    settings = data.get('task_settings')
    suggestion = data.get('stage_suggestion') or {}
    verification = data.get('task_settings_verification') or {}
    verified = verification.get('verified') or 'unverified'
    if not isinstance(settings, dict):
        # 旧轮次没有发起设置：沿用原有阶段配置派工，但如实标为无法核实，不冒充用户选择。
        authorization = authorization_view(data, now=now)
        provider, model = None, suggestion.get('model')
        reasoning = suggestion.get('reasoning_effort')
        basis, source, scope = 'stage_config', 'config', 'run'
        if authorization and authorization['active']:
            target = authorization['target']
            provider = target.get('provider') or provider
            model = target.get('model') or model
            reasoning = target.get('reasoning_effort') or reasoning
            basis, source = 'authorization', authorization.get('source') or source
            scope = authorization.get('scope') or scope
        return {'provided': False, 'provider': provider,
                'model': model, 'model_key': (f'{provider}/{model}' if provider and model else model),
                'reasoning_effort': reasoning,
                'reasoning_state': reasoning_state(reasoning),
                'basis': basis, 'source': source, 'scope': scope,
                'stage_suggestion': suggestion, 'authorization': authorization,
                'authorization_active': bool(authorization and authorization['active']),
                'verified': 'unverified',
                'verified_at': verification.get('at'), 'verification_note': DEFAULT_SETTINGS_NOTE}
    provider = settings.get('provider')
    model = settings.get('model')
    reasoning = settings.get('reasoning_effort')
    basis, source, scope = 'task', settings.get('source'), 'run'
    authorization = authorization_view(data, now=now)
    if authorization and authorization['active']:
        target = authorization['target']
        if target.get('provider') is not None:
            provider = target['provider']
        if target.get('model') is not None:
            model = target['model']
        if target.get('reasoning_effort') is not None:
            reasoning = target['reasoning_effort']
        basis, source = 'authorization', authorization.get('source') or source
        scope = authorization.get('scope') or scope
    note = verification.get('note')
    return {'provided': bool(settings.get('provided')),
            'provider': provider, 'model': model,
            'model_key': f'{provider}/{model}' if provider and model else model,
            'reasoning_effort': reasoning, 'reasoning_state': reasoning_state(reasoning),
            'basis': basis, 'source': source, 'scope': scope,
            'stage_suggestion': suggestion,
            'authorization': authorization,
            'authorization_active': bool(authorization and authorization['active']),
            'verified': verified, 'verified_at': verification.get('at'),
            'verification_note': note or (None if verified == 'verified' else DEFAULT_SETTINGS_NOTE)}


def settings_text(effective):
    """执行设置的中文摘要，供运行一览、轮次视图和派工包直接展示。"""
    effective = effective or {}
    if not effective.get('provided') and not effective.get('authorization_active') \
            and not (effective.get('provider') or effective.get('model')):
        return '发起执行设置未提供，不猜模型；实际设置无法核实，如需指定请由用户明确选择'
    parts = []
    provider, model, reasoning = (effective.get('provider'), effective.get('model'),
                                  effective.get('reasoning_effort'))
    if provider:
        parts.append('服务商 %s' % provider)
    if model:
        parts.append('模型 %s' % model)
    state = effective.get('reasoning_state')
    parts.append({'not_provided': '思考强度未指定', 'auto': '思考强度自动',
                  'off': '关闭思考', 'level': '思考强度 %s' % reasoning}[state])
    text = '；'.join(parts)
    if effective.get('basis') == 'authorization':
        authorization = effective.get('authorization') or {}
        text += '（用户授权切换，来源 %s，范围 %s' % (authorization.get('source') or 'unknown',
                                                authorization.get('scope') or 'run')
        if authorization.get('expires_at'):
            text += '，到期时间 %s' % authorization['expires_at']
        text += ')'
    if effective.get('verified') == 'verified':
        text += '；执行前已核对目标模型与思考等级可用'
    else:
        text += '；实际设置无法核实：%s' % (effective.get('verification_note') or DEFAULT_SETTINGS_NOTE)
    return text


def verify_task_settings(effective, catalog):
    """按宿主上报的当前模型清单核对目标组合；清单缺失时不猜、不阻断，只标无法核实。"""
    if catalog is None:
        return {'verified': 'unverified', 'blocked': [], 'source': 'not_reported',
                'note': DEFAULT_SETTINGS_NOTE}
    if not isinstance(catalog, list):
        raise DramaError('INVALID_ARGUMENT', '可用模型清单必须是列表', field='available_models')
    effective = effective or {}
    if not effective.get('provided') and not (effective.get('provider') or effective.get('model')):
        return {'verified': 'unverified', 'blocked': [], 'source': 'not_reported',
                'note': '发起设置未提供，无法按清单核对'}
    model = effective.get('model')
    if model is None:
        return {'verified': 'unverified', 'blocked': [], 'source': 'catalog',
                'note': '未指定模型，无法核对思考等级'}
    provider = effective.get('provider')
    matches = [item for item in catalog if isinstance(item, dict) and item.get('model') == model
               and (provider is None or item.get('provider') == provider)]
    if not matches:
        return {'verified': 'unverified', 'source': 'catalog',
                'blocked': ['目标模型 %s 不在当前可用清单，派工前已阻止；请让用户重新选择可用模型'
                            % (f'{provider}/{model}' if provider else model)]}
    if len(matches) > 1:
        return {'verified': 'unverified', 'source': 'catalog',
                'blocked': ['可用清单里有多个同名模型，无法确定服务商；请让用户明确指定服务商后再派']}
    item = matches[0]
    blocked = []
    name = f"{item.get('provider') or provider or ''}/{model}"
    if item.get('available') is False:
        blocked.append('目标模型 %s 当前不可用，派工前已阻止' % name)
    if item.get('capabilities_known') is not False:
        state, reasoning = effective.get('reasoning_state'), effective.get('reasoning_effort')
        levels = item.get('levels')
        if state == 'level' and isinstance(levels, list) and levels and reasoning not in levels:
            blocked.append('目标模型 %s 不支持思考等级 %s；支持的等级：%s'
                           % (name, reasoning, '、'.join(str(level) for level in levels)))
        if state == 'off' and item.get('supports_off') is False:
            blocked.append('目标模型 %s 不支持关闭思考' % name)
        if state == 'auto' and item.get('supports_auto') is False:
            blocked.append('目标模型 %s 不支持自动思考强度' % name)
    if blocked:
        return {'verified': 'unverified', 'blocked': blocked, 'source': 'catalog'}
    return {'verified': 'verified', 'blocked': [], 'source': 'catalog',
            'model_key': effective.get('model_key') or name}


# ------------------------------------------------------------ 问题短序号映射
def issue_table(issues):
    """放行/返修任务的问题填写表：短序号 1..n 对应本轮完整问题编号。"""
    table = []
    for number, item in enumerate(issues or [], 1):
        row = {'number': number}
        for key in ('clause', 'location', 'evidence', 'change', 'problem'):
            if item.get(key) is not None:
                row[key] = item.get(key)
        table.append(row)
    return table


def resolutions_sample(issues):
    """给作者的可直接填写样例：零问题是空对象，有问题时预列实际条数。"""
    if not issues:
        return {}
    return {str(number): '已按第 %d 项处理并核对前后衔接' % number
            for number in range(1, len(issues) + 1)}


def expand_issue_resolutions(result, issues):
    """把作者按短序号填写的自检说明映射回本轮完整问题编号，并分类报告缺项与错项。"""
    if not isinstance(result, dict):
        raise DramaError('INVALID_ARGUMENT', '任务产物必须是 JSON 对象')
    issues = list(issues or [])
    resolutions = result.get('resolutions')
    if resolutions is None:
        if not issues:
            # 零问题放行自动提供空对象 {}，复用原稿，不要求另交自检说明。
            return {}
        raise DramaError('INVALID_ARGUMENT',
                         '本轮有 %d 条审核问题，请按短序号 1..%d 逐项填写处理说明（resolutions）'
                         % (len(issues), len(issues)),
                         extra={'required_numbers': list(range(1, len(issues) + 1)),
                                'resolutions_sample': resolutions_sample(issues),
                                'issue_table': issue_table(issues)})
    if isinstance(resolutions, dict):
        entries = list(resolutions.items())
    elif isinstance(resolutions, list):
        if not issues:
            # 零问题只能交空对象 {}；数组形式无法表达「没有需要处理的问题」，按样例退回。
            raise DramaError('INVALID_ARGUMENT',
                             '本轮有 0 条审核问题，请将最外层的 resolutions 改为 {}',
                             extra={'required_numbers': [], 'resolutions_sample': {},
                                    'issue_table': []})
        entries = []
        for item in resolutions:
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT',
                                 '请按短序号填写处理说明，例如 {"1": "已修正镜头落点"}',
                                 extra={'resolutions_sample': resolutions_sample(issues)})
            entries.append((item.get('number', item.get('序号')), item.get('note', item.get('处理说明'))))
    else:
        sample = resolutions_sample(issues)
        message = ('本轮有 0 条审核问题，请将最外层的 resolutions 改为 {}' if not issues
                   else '本轮有 %d 条审核问题，请按短序号 1..%d 填写，例如 %s'
                        % (len(issues), len(issues), json.dumps(sample, ensure_ascii=False)))
        raise DramaError('INVALID_ARGUMENT', message,
                         extra={'required_numbers': list(range(1, len(issues) + 1)),
                                'resolutions_sample': sample, 'issue_table': issue_table(issues)})
    current_ids = {item['id'] for item in issues if item.get('id')}
    mapped, seen, missing_notes = {}, {}, []
    extra_keys, duplicate_numbers, wrong_round = [], [], []
    for key, note in entries:
        if not nonempty_text(note):
            missing_notes.append(str(key))
            continue
        text = str(key).strip() if key is not None else ''
        if text in current_ids:
            issue_id = text
        elif text.isdigit() and 1 <= int(text) <= len(issues):
            issue_id = issues[int(text) - 1]['id']
        elif text.isdigit() or re.fullmatch(r'[^:\s]{1,64}:\d{1,4}', text):
            # 序号超出本轮范围，或带来其他轮次/任务的完整问题编号：按错轮拒绝，不写入。
            wrong_round.append(text)
            continue
        else:
            extra_keys.append(text)
            continue
        number = next(index for index, item in enumerate(issues, 1) if item.get('id') == issue_id)
        if issue_id in seen:
            duplicate_numbers.append(number)
            continue
        seen[issue_id] = note
        mapped[issue_id] = note
    missing = [number for number, item in enumerate(issues, 1) if item.get('id') not in seen]
    if not issues:
        return {}
    if missing or extra_keys or duplicate_numbers or wrong_round or missing_notes:
        parts = []
        if missing:
            parts.append('缺失第 %s 项' % '、'.join(str(number) for number in missing))
        if missing_notes:
            parts.append('第 %s 项未填处理说明' % '、'.join(missing_notes))
        if extra_keys:
            parts.append('多填了不属于本轮的字段 %s' % '、'.join(extra_keys))
        if duplicate_numbers:
            parts.append('重复填写第 %s 项' % '、'.join(str(number) for number in duplicate_numbers))
        if wrong_round:
            parts.append('第 %s 项不属于本轮审核问题（错轮）' % '、'.join(wrong_round))
        raise DramaError('INVALID_ARGUMENT',
                         '自检说明须与本轮 %d 个审核问题逐项对应：%s。请按短序号 1..%d 填写，例如 %s'
                         % (len(issues), '；'.join(parts), len(issues),
                            json.dumps(resolutions_sample(issues), ensure_ascii=False)),
                         extra={'missing': missing, 'extra': extra_keys,
                                'duplicate': duplicate_numbers, 'wrong_round': wrong_round,
                                'missing_notes': missing_notes,
                                'required_numbers': list(range(1, len(issues) + 1)),
                                'resolutions_sample': resolutions_sample(issues),
                                'issue_table': issue_table(issues)})
    return mapped


def content_text(value):
    """把稿件里所有文字按固定顺序拼起来，用于全文长度对比和逐字校验。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return '\n'.join(content_text(value[key]) for key in sorted(value, key=str))
    if isinstance(value, list):
        return '\n'.join(content_text(item) for item in value)
    return '' if value is None else str(value)


def change_batches(draft, final):
    """结构化稿件按批比较，返回实际变化的批次序号（1 起）；无法按批比较时返回 None。"""
    if not isinstance(draft, list) or not isinstance(final, list) or len(draft) != len(final):
        return None
    return [index + 1 for index, (before, after) in enumerate(zip(draft, final))
            if digest(before) != digest(after)]


def issue_batches(draft, issues, batch_field):
    """按问题定位文字匹配到受影响批次；无法判定范围时返回 None，不误拦。"""
    if not isinstance(draft, list):
        return None
    try:
        locations = scene_locations(draft, batch_field)
    except (KeyError, TypeError, IndexError):
        return None
    allowed, known = set(), False
    for issue in issues or []:
        text = ' '.join(str(issue.get(key) or '')
                        for key in ('clause', 'location', 'evidence', 'change', 'problem'))
        for index, spots in enumerate(locations):
            for spot in spots:
                names = [spot.get('场段'), *(spot.get('设计单元') or [])]
                for name in names:
                    if not name or name not in text:
                        continue
                    allowed.add(index + 1)
                    known = True
    return allowed if known else None


def verify_release_changes(result, draft, final, issues, *, batch_field=None):
    """放行交稿的正文保护：拦截全文缩写；有问题时拦截与问题位置无关的改动。

    零问题时只发布原稿；正文确有变化须用逐处修订另提修改并说明原因，不能整稿替换。
    """
    original, changed = content_text(draft), content_text(final)
    if original and len(changed) < len(original) * ABBREVIATION_RATIO:
        raise DramaError('INVALID_ARGUMENT',
                         '本次正文明显短于原稿，疑似全文缩写或漏项；请保留原有内容，只改需要修改的位置')
    if not issues:
        if digest(final) != digest(draft):
            if 'design' in result:
                raise DramaError('INVALID_ARGUMENT',
                                 '零问题放行直接发布原稿；正文有变化请另提修改，用逐处修订说明位置和原因，不接收整稿替换')
            related = result.get('related_changes')
            if related is not None:
                if (not isinstance(related, list) or
                        not all(isinstance(item, dict) and nonempty_text(item.get('reason'))
                                for item in related)):
                    raise DramaError('INVALID_ARGUMENT', '无关改动须逐条说明原因（related_changes）')
        return
    batches = change_batches(draft, final)
    if not batches or not batch_field:
        return
    allowed = issue_batches(draft, issues, batch_field)
    if allowed is None:
        return
    related = {item.get('batch') for item in result.get('related_changes') or []
               if isinstance(item, dict) and nonempty_text(item.get('reason'))}
    unrelated = [batch for batch in batches if batch not in allowed and batch not in related]
    if unrelated:
        raise DramaError('INVALID_ARGUMENT',
                         '第 %s 批的改动与本轮审核问题的位置无关，属于无关改动；如为连带调整，请用 related_changes 列明批次和原因'
                         % '、'.join(str(batch) for batch in unrelated),
                         extra={'unrelated_batches': unrelated,
                                'issue_batches': sorted(allowed)})


def script_ranges(body, count):
    lines = body.splitlines()
    start, end = 1, len(lines) + 1
    for index, line in enumerate(lines, 1):
        heading = re.match(r'^\s*(#{1,6})\s+.*剧本正文\s*$', line)
        if not heading:
            continue
        level = len(heading[1])
        start = index + 1
        end = next((i for i in range(start, end) if re.match(r'^\s*#{1,%d}\s+' % level, lines[i - 1])), end)
        break
    if not any(line.strip() for line in lines[start - 1:end - 1]):
        raise DramaError('INVALID_ARGUMENT', '采用剧本没有可分派的正文')
    boundaries = [i for i in range(start, end)
                  if re.match(r'^\s*(?:#{2,6}\s*)?场(?:景)?[一二三四五六七八九十百\d]+(?=\s|[：:、｜|])', lines[i - 1])]
    if len(boundaries) > 1:
        cuts = [boundaries[i * len(boundaries) // count] for i in range(1, count)
                if 0 < i * len(boundaries) // count < len(boundaries)]
    else:
        blanks = [i for i in range(start + 1, end) if not lines[i - 2].strip() and lines[i - 1].strip()]
        cuts = []
        for i in range(1, count):
            target = start + i * (end - start) // count
            near = min(blanks, key=lambda line: abs(line - target), default=target)
            cuts.append(near if abs(near - target) <= max(2, (end - start) // (count * 3)) else target)
    limits = sorted({start, end, *cuts})
    return [{'start': start, 'end': stop - 1} for start, stop in zip(limits, limits[1:])]


def review_clauses(rules, *, table_based=False, sections=None):
    clauses = []
    for rule in rules:
        body = rule['body']
        table = list(TABLE_CLAUSE.finditer(body)) if table_based else []
        if table and sections is None:
            first_heading = re.search(r'^##\s+2\s', body, re.M)
            shared = body[:first_heading.start() if first_heading else table[0].start()].strip()
            clauses.extend({'id': f"{rule['knowledge_id']}:{match[1]}", 'number': match[1],
                            'rule': rule['title'], 'revision': rule['revision'],
                            'body': match[0], 'shared': shared, 'start': match.start()} for match in table)
            continue
        matches = list(CLAUSE.finditer(body))
        shared = body[:next((m.start() for m in matches if not m[1].startswith('1.')), len(body))]
        for index, match in enumerate(matches):
            number = match[1]
            if (number not in sections if sections is not None else number.startswith('1.') and number != '1.6'):
                continue
            end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
            clauses.append({'id': f"{rule['knowledge_id']}:{number}", 'number': number,
                            'rule': rule['title'], 'revision': rule['revision'],
                            'body': body[match.start():end].strip(), 'shared': shared.strip(),
                            'start': match.start()})
    if not clauses or len({clause['id'] for clause in clauses}) != len(clauses):
        raise DramaError('INVALID_ARGUMENT', '审核规则缺少可识别的条款或条款编号重复')
    if sections is not None and set(sections) != {clause['number'] for clause in clauses}:
        raise DramaError('INVALID_ARGUMENT', '主白模审核规则缺少工作流配置的检查章节')
    return clauses


def rule_segments(body, title):
    """解析规则正文的【全局说明段】与【X段】标记；没有分段标记时返回 None。"""
    marks = list(SEGMENT_MARK.finditer(body))
    if not marks:
        return None
    opened, global_span, segments = {}, None, []
    for mark in marks:
        label, kind = mark.group(1), mark.group(2)
        if kind == '开始':
            if label in opened:
                raise DramaError('INVALID_ARGUMENT', f'审核规则《{title}》的分段标记重复开始：{label}')
            opened[label] = mark.end()
            continue
        start = opened.pop(label, None)
        if start is None:
            raise DramaError('INVALID_ARGUMENT', f'审核规则《{title}》的分段标记缺少配对的开始：{label}')
        content = body[start:mark.start()].strip()
        if label == '全局说明':
            if global_span is not None:
                raise DramaError('INVALID_ARGUMENT', f'审核规则《{title}》有多个全局说明段')
            global_span = (start, mark.start())
        else:
            segments.append((label, start, mark.start(), content))
    if opened:
        raise DramaError('INVALID_ARGUMENT', f'审核规则《{title}》的分段标记没有结束：{"、".join(opened)}')
    global_text = body[global_span[0]:global_span[1]].strip() if global_span else ''
    return global_text, global_span, segments


def grouped_clause(rule, number, body, numbers, shared):
    return {'id': f"{rule['knowledge_id']}:{number}", 'number': number, 'rule': rule['title'],
            'revision': rule['revision'], 'body': body, 'shared': shared, 'numbers': list(numbers)}


def review_outputs(clause):
    outputs = ['clause', 'verdict', 'reason', 'issues']
    if clause.get('numbers'):
        outputs.append('clauses')
    return outputs


def issue_number(task):
    """问题默认挂到哪一条：单条任务用该条款号，其余用组号。"""
    numbers = task['clause'].get('numbers') or []
    return numbers[0] if len(numbers) == 1 else task['clause']['number']


def review_groups(rules, *, table_based=False, sections=None, granularity='per_segment', only_numbers=None):
    """把一个审核工序的规则拆成审核任务：有分段标记按段一个，否则整份一次。

    sections / only_numbers 表示只审挑选后的条款，分组发生在条款筛选之后，按整份一次审。
    """
    groups, filtered = [], sections is not None or only_numbers is not None
    for rule in rules:
        units = review_clauses([rule], table_based=table_based, sections=sections)
        if only_numbers is not None:
            wanted = set(only_numbers)
            units = [unit for unit in units if unit['number'] in wanted]
            if not units:
                continue
        markers = rule_segments(rule['body'], rule['title']) if not filtered and granularity == 'per_segment' else None
        if markers and markers[2]:
            global_text, global_span, segments = markers
            spans = [item for item in (global_span,) if item]
            spans += [(start, end) for _, start, end, _ in segments]
            for unit in units:
                if not any(start < unit['start'] < end for start, end in spans):
                    raise DramaError('INVALID_ARGUMENT',
                                     f"审核规则《{rule['title']}》的条款 {unit['number']} 不在任何分段标记内")
            made = []
            for label, start, end, content in segments:
                members = [unit for unit in units if start < unit['start'] < end]
                if not members:
                    raise DramaError('INVALID_ARGUMENT',
                                     f"审核规则《{rule['title']}》的 {label} 段没有可识别的条款")
                body = '\n\n'.join(part for part in (global_text, content) if part)
                made.append(grouped_clause(rule, label, body, [unit['number'] for unit in members],
                                           global_text))
            # 全局说明段内的条款也要有结论；并入第一段，避免只在每段正文里当参考、没有人判。
            if global_span:
                shared_numbers = [unit['number'] for unit in units
                                  if global_span[0] < unit['start'] < global_span[1]]
                if shared_numbers:
                    made[0]['numbers'] = shared_numbers + made[0]['numbers']
            covered = {number for group in made for number in group['numbers']}
            missing = [unit['number'] for unit in units if unit['number'] not in covered]
            if missing:
                raise DramaError('INVALID_ARGUMENT',
                                 f"审核规则《{rule['title']}》的条款未落入审核任务：" + '、'.join(missing))
            groups.extend(made)
            continue
        numbers = [unit['number'] for unit in units]
        if filtered:
            body = '\n\n'.join(unit['body'] for unit in units)
            shared = ''
        else:
            body = rule['body'].strip()
            shared = ''
        groups.append(grouped_clause(rule, '全篇', body, numbers, shared))
    if not groups or len({group['id'] for group in groups}) != len(groups):
        raise DramaError('INVALID_ARGUMENT', '审核规则缺少可识别的条款或条款分组重复')
    return groups


def complete_outputs(result, fields):
    return (isinstance(result, dict) and set(result) == set(fields) and bool(result[fields[0]])
            and all(isinstance(result[field], (dict, list)) for field in fields))


def normalize_design(result, fields):
    if complete_outputs(result, fields):
        return result
    # The director template nests its production handoff in the design document.
    main = fields[0]
    if not isinstance(result.get(main), dict):
        return result
    design = dict(result[main])
    for key, value in result.items():
        if key not in fields:
            if key in design and design[key] != value:
                raise DramaError('INVALID_ARGUMENT', f'正式导演设计重复提交且不一致的字段：{key}')
            design[key] = value
    return {main: design, **{field: result.get(field, design.get(field)) for field in fields[1:]}}


def repaired_design(result, draft):
    if 'design' in result:
        if 'changes' in result:
            raise DramaError('INVALID_ARGUMENT', '请提交最终稿或逐处修订之一')
        return result['design']
    changes = result.get('changes')
    if not isinstance(changes, list):
        raise DramaError('INVALID_ARGUMENT', '请提交最终稿或逐处修订清单')
    final = deepcopy(draft)
    for change in changes:
        batch, path = None, None
        try:
            batch, path = change['batch'], change['path']
            if type(batch) is not int or not 1 <= batch <= len(final) or not isinstance(path, list) or not path:
                raise KeyError
            parent, key = repair_target(final, batch, path)
            if isinstance(parent, dict) and change.get('value') is None:
                # 逐处修订里把字段填 null 表示撤下该字段（例如沿用档案时不再写初始状态），
                # 与“整体覆盖”区分开，避免标题里写着“删掉”却留下空值。
                parent.pop(key, None)
            elif isinstance(parent, list) and key == len(parent):
                if change.get('value') is not None:
                    parent.append(change['value'])
            else:
                parent[key] = change['value']
        except (KeyError, TypeError, IndexError) as exc:
            raise DramaError('INVALID_ARGUMENT', f'返修位置不在原稿中，请核对第 {batch} 批的字段路径 {path}') from exc
    return final


def repair_target(parts, batch, path):
    try:
        return design_location(parts[batch - 1], path)
    except (KeyError, TypeError, IndexError):
        if not any(isinstance(key, dict) for key in path):
            raise
        # A scene or unit identifier can locate a different batch when the path has only one match.
        matches = []
        for part in parts:
            try:
                matches.append(design_location(part, path))
            except (KeyError, TypeError, IndexError):
                continue
        if len(matches) != 1:
            raise
        return matches[0]


def design_location(parent, path):
    ancestors = []
    for key in path[:-1]:
        if isinstance(parent, list):
            key = design_index(parent, key)
        elif key not in parent and ancestors and isinstance(ancestors[-1], dict) and key in ancestors[-1]:
            # A production-handoff field may be a sibling of the section in the original draft.
            parent = ancestors[-1]
        ancestors.append(parent)
        parent = parent[key]
    key = path[-1]
    if isinstance(parent, list):
        key = design_index(parent, key)
        if key > len(parent):
            raise IndexError
    elif not isinstance(parent, dict):
        raise TypeError
    return parent, key


def design_index(items, value):
    if isinstance(value, dict) and value:
        indices = [i for i, item in enumerate(items) if isinstance(item, dict)
                   and all(key in item and item[key] == match for key, match in value.items())]
        if len(indices) != 1:
            raise KeyError
        return indices[0]
    if isinstance(value, str) and re.fullmatch(r'0|[1-9][0-9]{0,6}', value):
        value = int(value)
    if type(value) is not int or value < 0:
        raise KeyError
    return value


def scene_locations(draft, main_field):
    locations = []
    for part in draft:
        design = part[main_field]
        scenes = design.get('一_逐段连续拍法') if isinstance(design, dict) else None
        batch = []
        locations.append(batch)
        if not isinstance(scenes, list):
            continue
        for scene in scenes:
            if not isinstance(scene, dict) or not scene.get('场段'):
                continue
            units = scene.get('设计单元')
            numbers = ([unit['单元编号'] for unit in units if isinstance(unit, dict) and '单元编号' in unit]
                       if isinstance(units, list) else [])
            batch.append({'场段': scene['场段'], '设计单元': numbers})
    return locations


def received_action(task):
    if (task or {}).get('phase') in REVIEW_PHASES:
        return '如需改判，请按旧回执纠正流程补交独立审核结论'
    return '如需改稿，请负责人先在运行主控台预览本阶段重跑影响；创作稿不适用审核回执纠正'


def current_receipt(task):
    """历史回执保留，不能让待纠正任务被误认成新结论已收。"""
    return task.get('receipt') if task and not task.get('correction_pending') else None


def assert_independent_review(data, task, submitter):
    """调度负责派工、上报故障；审核结论只能由本次派工的独立审核员本人交。"""
    if not submitter or task.get('phase') not in REVIEW_PHASES or task.get('state') == 'received':
        return
    principals = {data.get('conversation'), (data.get('dispatch_owner') or {}).get('agent_id'),
                  data.get('review_handover_author'), (data.get('request') or {}).get('author_session_id')}
    principals.update((data.get('agents') or {}).get(role) for role in ('production', 'creative', 'director', 'world'))
    for item in data.get('tasks') or []:
        if item.get('phase') in REVIEW_PHASES:
            continue
        receipt = item.get('receipt') or {}
        principals.update((item.get('agent'), item.get('original_agent'),
                           receipt.get('agent'), receipt.get('submitted_by')))
    if submitter in principals or submitter != task.get('agent'):
        raise DramaError('SCOPE_MISMATCH', '审核结论须由本任务的独立审核员提交，作者和调度者不能代审', 403,
                         extra={'reason_code': 'REVIEWER_REQUIRED', 'expected_author': task.get('agent'),
                                'next_action': '请当前负责人核对领取、投递和开工记录，按原轮次恢复监督；不能以交接代替派工。'})


def _check_script_order(data, task, candidate=None):
    # 避免后批声明“本集结束”后把此前未交的批次也标成不用。
    tasks = [item for item in data.get('tasks') or [] if item['phase'] == 'production']
    index = next((i for i, item in enumerate(tasks) if item['id'] == task['id']), None)
    if index is None:
        return
    pending = next((i for i, item in enumerate(tasks[:index]) if item['state'] != 'received'), None)
    if pending is not None:
        raise DramaError('CONFLICT', f'剧本第{pending + 1}批尚未收稿，第{index + 1}批尚不能领取或提交', 409,
                         extra={'reason_code': 'PREVIOUS_SCRIPT_BATCH_PENDING', 'retryable': True,
                                'next_action': '先核对上一批回执，再按原文范围提交本批'})
    closed = next((i for i, item in enumerate(tasks[:index])
                   if (item.get('result') or {}).get('episode_complete')), None)
    if closed is not None:
        raise DramaError('CONFLICT', f'本集剧本已在第{closed + 1}批结束，后续原文归下一集', 409,
                         extra={'reason_code': 'SCRIPT_ALREADY_COMPLETE', 'retryable': False,
                                'next_action': '核对本集已收结束行，不要继续向本集交后续批次'})
    ranges = (data.get('inputs') or {}).get('ranges') or []
    for number, prior in enumerate(tasks[:index], 1):
        if number > len(ranges):
            break  # 无冻结范围的历史轮次不推测边界。
        if not current_receipt(prior):
            raise DramaError('CONFLICT', f'剧本第{number}批标记已收但缺有效回执', 409,
                             extra={'reason_code': 'RECEIVED_SCRIPT_CONFLICT', 'retryable': False,
                                    'conflicting_batch': number,
                                    'next_action': '请由负责人先核对已收批次和原文范围，不要重试本批。'})
        try:
            production_batch('script', prior.get('result') or {}, ranges[number - 1])
        except (DramaError, TypeError, KeyError) as error:
            raise DramaError('CONFLICT', f'已收剧本第{number}批与冻结原文范围不一致，不是本批造成', 409,
                             extra={'reason_code': 'RECEIVED_SCRIPT_CONFLICT', 'retryable': False,
                                    'conflicting_batch': number, 'source_scope': ranges[number - 1],
                                    'next_action': '请先预览从错误批次重跑的影响；不覆盖已收稿和旧回执。'}) from error
    if candidate is None:
        return
    if candidate['episode_complete'] and any(item['state'] == 'received' or current_receipt(item)
                                             for item in tasks[index + 1:]):
        raise DramaError('CONFLICT', '后面已有正式收稿，不能在前批提前结束本集', 409,
                         extra={'reason_code': 'SCRIPT_LATER_BATCH_RECEIVED', 'retryable': False,
                                'next_action': '核对本集已收原文范围，不要覆盖已收批次'})
    if index == len(tasks) - 1 and not candidate['episode_complete']:
        raise DramaError('INVALID_ARGUMENT', '本集尚未结束，已到最后一批，请核对本集需要的连续原文范围')


def _check_storyboard_batches(data, task, candidate):
    """按派发顺序对齐已收稿和本批；既不以收件顺序拼稿，也不把历史冲突算成新稿错误。"""
    if data.get('production_stage') != 'storyboard' or task['phase'] != 'production':
        return
    tasks = [item for item in data.get('tasks', []) if item['phase'] == 'production']
    received = [(i, item.get('result')) for i, item in enumerate(tasks, 1)
                if item['state'] == 'received' and item['id'] != task['id']]
    if not received:
        return
    def check(rows):
        merge_storyboard([draft for _, draft in rows], batch_numbers=[i for i, _ in rows])
    if candidate is not None:
        position = next((i for i, item in enumerate(tasks, 1) if item['id'] == task['id']), len(tasks) + 1)
        check(sorted(received + [(position, candidate)], key=lambda entry: entry[0]))
        return
    try:
        for number, draft in received:
            if not isinstance(draft, dict):
                raise DramaError('INVALID_ARGUMENT', f'第{number}批缺少可核对的已收正文')
            try:
                storyboard_shots(draft)
            except DramaError as error:
                raise DramaError('INVALID_ARGUMENT', f'第{number}批：{error.message}') from error
        check(received)
    except DramaError as error:
        action = '停止反复改本批编号；请负责人核对已收分镜，预览本阶段重跑影响后再决定。创作稿不能用审核回执纠正。'
        raise DramaError('CONFLICT', f'已收分镜之间存在冲突，并非本批造成：{error.message}。{action}', 409,
                         extra={'reason_code': 'RECEIVED_STORYBOARD_CONFLICT',
                                'next_action': action, 'retryable': False}) from error


def _storyboard_history_problem(data):
    if data.get('production_stage') != 'storyboard':
        return None
    active = next((task for task in data.get('tasks') or []
                   if task.get('phase') == 'production' and task.get('state') in ACTIVE_TASKS), None)
    if active:
        try:
            _check_storyboard_batches(data, active, None)
        except DramaError as error:
            return error.message
    return None


def check_result(task, result, data):
    if not isinstance(result, dict) or len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > MAX_RESULT_BYTES:
        raise DramaError('INVALID_ARGUMENT', '任务产物必须是大小合规的 JSON 对象')
    phase = task['phase']
    artistic = data.get('artistic')
    if artistic and phase in director_work.ART_PHASES:
        if phase == 'artistic_text':
            return director_work.validate_artwork(result, artistic['plan'])
        director_work.validate_plan(result, artistic.get('initial_plan') if phase == 'artistic_explore' else None)
        return
    if artistic and phase == 'analysis':
        director_work.validate_analysis(result)
        return
    if artistic and phase == 'design':
        director_work.validate_design(result.get(task['outputs'][0]))
        return
    if phase in {'ideas', 'analysis', 'design'}:
        if not complete_outputs(result, task['outputs']):
            raise DramaError('INVALID_ARGUMENT', '任务产物需与派发要求的交付项一致')
        return
    if phase == 'world':
        validate_world(result, task['outputs'])
        return
    if phase == 'production':
        stage = data['production_stage']
        if stage == 'storyboard':
            _check_storyboard_batches(data, task, None)
        scope = (storyboard_scope(data.get('inputs') or {}, task['scope'])
                 if stage == 'storyboard' else task['scope'])
        batch = production_batch(stage, result, scope)
        if stage == 'script':
            _check_script_order(data, task, batch)
        elif stage == 'storyboard':
            _check_storyboard_batches(data, task, batch)
        return batch
    if phase in REVIEW_PHASES:
        verdict, issues = result.get('verdict'), result.get('issues')
        clause = task['clause']
        if result.get('clause') not in (clause['number'], clause['id']) or verdict not in REVIEW_VERDICTS:
            raise DramaError('INVALID_ARGUMENT', '请提交实际派发条款的通过、问题或不适用结论')
        if not isinstance(issues, list) or bool(issues) != (verdict == 'issues'):
            raise DramaError('INVALID_ARGUMENT', '审核结论须与问题清单一致')
        if not isinstance(result.get('reason'), str) or not result['reason'].strip():
            raise DramaError('INVALID_ARGUMENT', '请填写审核依据')
        numbers = clause.get('numbers')
        if numbers and len(numbers) > 1:
            details = result.get('clauses')
            if not isinstance(details, list):
                raise DramaError('INVALID_ARGUMENT', '请按本任务的条款编号清单逐条给出结论（clauses）')
            found = []
            for detail in details:
                if not isinstance(detail, dict):
                    raise DramaError('INVALID_ARGUMENT',
                                     '逐条结论须按条款编号给 verdict（pass / issues / not_applicable）和依据，不得漏条或重复')
                number = detail.get('number')
                if number is None:
                    number = detail.get('clause')
                if (not isinstance(number, str) or number not in numbers or number in found
                        or detail.get('verdict') not in REVIEW_VERDICTS
                        or not isinstance(detail.get('reason'), str) or not detail['reason'].strip()):
                    raise DramaError('INVALID_ARGUMENT',
                                     '逐条结论须按条款编号给 verdict（pass / issues / not_applicable）和依据，不得漏条或重复')
                found.append(number)
            missing = [number for number in numbers if number not in found]
            if missing:
                raise DramaError('INVALID_ARGUMENT', '逐条结论缺少条款：' + '、'.join(missing))
            any_issue = any(detail['verdict'] == 'issues' for detail in details)
            if any_issue != (verdict == 'issues'):
                raise DramaError('INVALID_ARGUMENT', '总判定须与逐条结论一致：任一条有问题时为 issues，全部通过或不适用时不是 issues')
        group_number = clause['number']
        for issue in issues:
            if not isinstance(issue, dict) or not all(isinstance(issue.get(key), str) and issue[key].strip()
                                                      for key in ('location', 'evidence', 'change')):
                raise DramaError('INVALID_ARGUMENT', '每条问题需有定位、证据和最小修复要求')
            if numbers and len(numbers) > 1 and issue.get('clause') not in set(numbers) | {group_number}:
                raise DramaError('INVALID_ARGUMENT',
                                 '每条问题须标明实际条款号；没有具体条款时填组号 ' + group_number)
        problems = review_evidence_issues(result)
        if problems:
            raise DramaError('INVALID_ARGUMENT', '；'.join(problems))
        return
    if phase in ('world_revision', 'world_release'):
        candidate, checks = result.get('world'), result.get('checks')
        if phase == 'world_release' and candidate is None and 'changes' not in result and (
                data.get('world_resolutions') or not data.get('issues')):
            # 零问题放行直接复用原稿：不要求作者重交整份物理世界整理记录。
            candidate = data['world_draft']
        if 'changes' in result and 'world' not in result:
            changes = deepcopy(result.get('changes'))
            if isinstance(changes, list):
                locations = {f'outputs[{index}]': field for index, field in enumerate(task['outputs'])}
                for change in changes:
                    path = change.get('path') if isinstance(change, dict) else None
                    if isinstance(path, list) and path and isinstance(path[0], str):
                        path[0] = locations.get(path[0], path[0])
            candidate = repaired_design({'changes': changes}, [data['world_draft']])[0]
        if not isinstance(candidate, dict):
            raise DramaError('INVALID_ARGUMENT', '请交自检后的完整物理世界整理记录')
        candidate = normalize_world(candidate, task['outputs'])
        records, handoff = validate_world(candidate, task['outputs'])
        if phase == 'world_revision':
            validate_resolutions(result, {'issues': issue_scope(data, task)})
            return candidate
        blocked = [item['location'] for item in handoff['pending'] if item['blocking']]
        if blocked:
            locations = '、'.join(blocked)
            raise DramaError('INVALID_ARGUMENT', f'以下位置仍有待确认项，分镜暂不能开工：{locations}')
        validate_resolutions(result, data)
        verify_release_changes(result, data['world_draft'], candidate, data.get('issues') or [])
        if result.get('self_checked') is not True or not isinstance(checks, dict):
            raise DramaError('INVALID_ARGUMENT', '请交原作者的第 9 节逐项自检结论与依据')
        return {'candidate': candidate, 'records': records, 'checks': checks}
    if phase in ('production_revision', 'production_release', 'production_evidence_release'):
        validate_resolutions(result, {'issues': issue_scope(data, task)})
        if phase in ('production_release', 'production_evidence_release') and result.get('self_checked') is not True:
            raise DramaError('INVALID_ARGUMENT', '须由原作者自检最终交付')
        final = result.get('candidate')
        if data['production_stage'] == 'storyboard' and 'edits' in result and not result.get('changes') and final is None:
            draft = data['production_draft']
            final = repaired_design({'changes': storyboard_edits(draft, result['edits'])}, [draft])[0]
        phase_issues = (data.get('evidence_issues') if phase == 'production_evidence_release'
                        else data.get('issues')) or []
        if final is None and (data.get('production_resolutions') or not phase_issues
                              or phase == 'production_evidence_release') and 'changes' not in result:
            # 零问题放行直接复用原稿：不要求作者重交整份制作成稿。
            final = data['production_draft']
        if 'changes' in result and final is None:
            draft = data['production_draft']
            draft = repaired_design({'changes': result['changes']}, draft if isinstance(draft, list) else [draft])
            final = draft if data['production_stage'] == 'script' else draft[0]
        stage = data['production_stage']
        if stage == 'script':
            source_script(final, data['inputs']['ranges'])
        else:
            if not isinstance(final, dict):
                raise DramaError('INVALID_ARGUMENT', '请交完整最终稿')
            scope = storyboard_scope(data['inputs']) if stage == 'storyboard' else None
            production_batch(stage, final, scope)
        if phase in ('production_release', 'production_evidence_release') and stage != 'image_review':
            verify_release_changes(result, data['production_draft'], final, phase_issues)
        return final
    issues = list(data.get('issues') or [])
    validate_resolutions(result, data)
    if not issues:
        if 'changes' in result:
            raise DramaError('INVALID_ARGUMENT',
                             '零问题放行直接发布原稿；正文有变化请另提修改，用逐处修订说明位置和原因')
        final = result.get('design')
        if final is None:
            final = deepcopy(data['draft'])
    else:
        final = repaired_design(result, data['draft'])
    verify_release_changes(result, data['draft'], final, issues, batch_field=task['outputs'][0])
    if ((issues and result.get('self_checked') is not True) or not isinstance(final, list) or
            len(final) != len(data['draft']) or any(not complete_outputs(part, task['outputs']) for part in final)):
        raise DramaError('INVALID_ARGUMENT', '原导演须提交完整正式稿并逐条自检全部审核问题')
    analysis = result.get('analysis', data.get('analysis')) if artistic else data.get('analysis')
    if artistic:
        director_work.validate_analysis(analysis)
        analysis = {**analysis, '编号': data['analysis']['编号'], '修订': data['analysis']['修订']}
        director_work.validate_design(final[0][task['outputs'][0]])
    if issues and result.get('resolutions') and digest(final) == digest(data['draft']) and analysis == data.get('analysis'):
        raise DramaError('INVALID_ARGUMENT', '原导演须提交处理审核问题后的实际修订稿')
    return final


def validate_resolutions(result, data):
    """自检说明按短序号 1..n 填写后映射到本轮完整问题编号，再核对缺失、多填、重复和错轮。

    零问题放行自动按空对象 {} 受理，不要求作者重交全文；映射结果写回产物，
    供后续轮次补交和回执引用同一套完整问题编号。
    """
    issues = [item for item in (data.get('issues') or []) if isinstance(item, dict)]
    mapped = expand_issue_resolutions(result, issues)
    if result.get('resolutions') != mapped:
        result['resolutions'] = mapped
    return mapped


def expand_resolutions(result, issues):
    groups = result.get('resolution_groups')
    if groups is None:
        return result
    if not isinstance(groups, list) or 'resolutions' in result:
        raise DramaError('INVALID_ARGUMENT', '请选择逐条自检说明或按编号合并填写')
    resolved = {}
    for group in groups:
        numbers = group.get('numbers') if isinstance(group, dict) else None
        if not isinstance(numbers, list) or not numbers or not nonempty_text(group.get('note')):
            raise DramaError('INVALID_ARGUMENT', '合并说明需要问题序号和实际处理结果')
        for number in numbers:
            if type(number) is not int or not 1 <= number <= len(issues) or number in resolved:
                raise DramaError('INVALID_ARGUMENT', '问题序号必须对应本轮意见且只能归入一项')
            resolved[number] = group['note']
    return {**result, 'resolutions': {issues[number - 1]['id']: note for number, note in resolved.items()}}


def issue_scope(data, task):
    if task['phase'] == 'production_evidence_release':
        return data['evidence_issues']
    if task['phase'] in ('world_revision', 'production_revision'):
        start, end = task['scope']['start'], task['scope']['end']
        return data['issues'][start:end]
    return data['issues']


def ensure_evidence_scope(previous, current, *, replacing=False):
    for number, item in current.items():
        saved = previous.get(number)
        if (saved is None or any(saved[key] != item[key] for key in ('segment_id', 'shot', 'frame'))
                or bool(saved['captures']) != bool(item['captures'])
                or (not replacing and saved['captures'] != item['captures'])):
            raise DramaError('CONFLICT', '返修须保持原审核的镜头和帧序。新增需求或更换已放行的白模截图，请重新按范围开工', 409)


class DirectorRuns:
    def __init__(self, mcp, definition):
        self.mcp = mcp
        self.database = mcp.db
        self.definition = definition
        self.lock = threading.RLock()
        self.subscribers = defaultdict(set)
        # 独立恢复通知通道的等待者：不绑定单个轮次的监督生命周期，提交后统一唤醒查变更。
        self.recovery_subscribers = set()
        # 对外展示和转交统一使用六位短编号；内部仍按原编号读写，存量对象按需补号。
        self.short_ids = short_ids.ShortIds(self.database) if isinstance(self.database, Database) else None

    def _caller_allowed(self, data, conversation, payload):
        """监督子会话等非轮次归属调用者：仅当声明当前调度者匹配且已登记监督关系时放行。"""
        if not isinstance(payload, dict):
            return False
        declared = self._dispatcher_id(payload)
        if declared is None:
            return False
        current = self._current_dispatcher(data, data.get('conversation'))
        if declared != current:
            # 旧调度者/旧监督的迟到请求也要进入平台校验器，得到明确的 409 代次失效，
            # 而不是被当成不存在；不会因此获得任何推进或读取权限。
            prior_supervisors = {item.get('supervisor_id') for item in self._supervisor_exits(data)}
            raw_watch = data.get('dispatch_watch') if isinstance(data.get('dispatch_watch'), dict) else {}
            if raw_watch.get('supervisor_id'):
                prior_supervisors.add(raw_watch.get('supervisor_id'))
            if (optional_id(payload.get('supervisor_id')) == conversation
                    and conversation in prior_supervisors):
                return True
            return False
        if conversation in (current, data.get('conversation')):
            return True
        if optional_id(payload.get('supervisor_id')) == conversation:
            return True
        watch = self._current_watch(data)
        if watch and watch.get('supervisor_id') == conversation:
            return True
        return conversation in self._registered_identities(data)

    def _run(self, db, run_id, conversation, *, write=False, payload=None):
        """按编号取轮次并核对所属对话。

        轮次编号同时接受历史长编号和六位短编号；短编号只在本次查询中解析成内部编号。
        接管或独立审核交接后，实际推进工作的是接管时登记的调度者会话，它同样属于本次派工；
        原作者会话可交稿和查看本任务资料，其他对话仍按轮次不存在处理。
        原领取人、原作者和审核员不因放行而改变。
        """
        invalid = invalid_code_ref(run_id)
        if invalid is not None:
            raise invalid_code_error(invalid)
        precise = optional_id(run_id)
        if precise is not None and self.short_ids is not None and short_ids.is_valid(precise):
            record = self._lookup_code(db, precise)
            if record is not None and record['kind'] == 'task':
                # 交稿可只传任务短码：先按任务定位所属轮次，任务本身仍按任务编号核对。
                located = self._locate_run(db, precise, {'task_id': precise})
                if located is None:
                    raise DramaError('NOT_FOUND', '该工作流不属于当前 Harness 对话', 404,
                                     extra={'reason_code': 'RUN_NOT_FOUND',
                                            'next_action': '请向用户确认任务短码'})
                precise = located.id
            elif record is not None and record['kind'] == 'run':
                precise = record['target_id']
        query = select(Entity).where(Entity.id == precise, Entity.kind == RUN_KIND)
        row = db.scalar(query.with_for_update() if write else query)
        if row is None or not (self._run_visible_for(row.data, conversation)
                               or self._caller_allowed(row.data, conversation, payload)):
            raise DramaError('NOT_FOUND', '该工作流不属于当前 Harness 对话', 404,
                             extra={'reason_code': 'RUN_NOT_FOUND',
                                    'next_action': '请向用户确认轮次短码，并回到原调度会话恢复'})
        return row

    @staticmethod
    def _run_visible_for(data, conversation):
        """轮次对哪些对话可见：原开工会话、接管后登记的当前调度者会话、本轮任务作者和历史作者。"""
        data = data or {}
        if data.get('conversation') == conversation:
            return True
        if conversation and any(
                task.get('agent') == conversation
                or any(change.get('from') == conversation
                       for change in task.get('writer_changes') or [])
                for task in data.get('tasks', [])):
            return True
        owner = (data.get('dispatch_owner') or {}).get('agent_id')
        if isinstance(owner, str) and owner and owner == conversation:
            return True
        # 原作者和审核员以本会话标识交稿、补领资料；其他同级成员不在轮次记录里，仍按不存在处理。
        return any(isinstance(agent, str) and agent and agent == conversation
                   for agent in (data.get('agents') or {}).values())

    def _lookup_code(self, db, value):
        """解析轮次或任务短码：先查短编号登记；存量轮次只在内容里存了短码时按内容兜底。

        返回与短编号登记相同的 {kind, target_id, scope}；格式不合法或确实查不到返回 None。
        登记行缺失不能让恢复入口把已存在的历史轮次判成“认不出编号”。
        """
        precise = short_ids.normalize_code(value) if isinstance(value, str) else ''
        if not short_ids.is_valid(precise):
            return None
        if self.short_ids is not None:
            record = self.short_ids.lookup(db, precise)
            if record is not None:
                return record
        rows = db.scalars(select(Entity).where(Entity.kind == RUN_KIND)
                          .order_by(Entity.created.desc()))
        for row in rows:
            data = row.data or {}
            if data.get('code') == precise:
                return {'code': precise, 'kind': 'run', 'target_id': row.id, 'scope': row.parent}
            for task in data.get('tasks') or []:
                if task.get('code') == precise:
                    return {'code': precise, 'kind': 'task', 'target_id': task.get('id'),
                            'scope': row.parent}
        return None

    def _locate_run(self, db, run_id, payload=None):
        """按轮次长/短编号或任务短码定位轮次：任务短码先解析到任务，再找所属轮次。

        轮次编号缺失时依次尝试恢复请求里的任务短码和任务编号，插件重启后只记得任务短码
        也能定位所属轮次；编号是否属于该轮次由后续任务核对判定。短编号登记行缺失时按
        轮次和任务内容里保存的短码兜底。
        """
        payload = payload or {}
        for value in (run_id, payload.get('task_code'), payload.get('task_id')):
            invalid = invalid_code_ref(value)
            if invalid is not None:
                raise invalid_code_error(invalid)
        precise = (optional_id(run_id) or optional_id(payload.get('task_code'))
                   or optional_id(payload.get('task_id')))
        if not precise:
            return None
        record = self._lookup_code(db, precise)
        if record is not None:
            if record['kind'] == 'run':
                row = db.get(Entity, record['target_id'])
                return row if row is not None and row.kind == RUN_KIND else None
            if record['kind'] != 'task':
                return None
            target = record['target_id']
            for row in self.database.list(db, RUN_KIND, record.get('scope')):
                if any(task.get('id') == target for task in (row.data or {}).get('tasks') or []):
                    return row
            return None
        row = db.get(Entity, precise)
        return row if row is not None and row.kind == RUN_KIND else None

    def _run_code(self, db, row):
        """取轮次短编号；没有则登记一个。只在有数据库会话时分配，不改写轮次本身。

        存量轮次内容里已有短码而登记行缺失时优先沿用该短码，既不新造编号也不补写登记。
        """
        saved = (row.data or {}).get('code')
        if db is None or self.short_ids is None:
            return saved
        if saved:
            record = self.short_ids.lookup(db, saved)
            if record is None or (record.get('kind') == 'run' and record.get('target_id') == row.id):
                return saved
        try:
            return self.short_ids.code_for(db, 'run', row.id, scope=row.parent)
        except DramaError:
            return saved

    def _task_code(self, db, row, task):
        """取任务短编号；任务存放在轮次内容里，登记独立成行，不改任务状态。

        存量任务内容里已有短码而登记行缺失时优先沿用该短码，不因登记缺失改发新编号。
        """
        saved = task.get('code')
        if db is None or self.short_ids is None:
            return saved
        if saved:
            record = self.short_ids.lookup(db, saved)
            if record is None or (record.get('kind') == 'task' and record.get('target_id') == task.get('id')):
                return saved
        try:
            return self.short_ids.code_for(db, 'task', task['id'], scope=row.parent)
        except DramaError:
            return saved

    def _notify(self, run_id):
        for loop, wake in tuple(self.subscribers.get(run_id, ())):
            if not loop.is_closed():
                loop.call_soon_threadsafe(wake.set)
        # 独立恢复通道的订阅者不绑定某个轮次：任一轮次提交后唤醒，由通道按游标补发通知。
        for loop, wake in tuple(self.recovery_subscribers):
            if not loop.is_closed():
                loop.call_soon_threadsafe(wake.set)

    def _notify_after_commit(self, db, run_id):
        """在事务真正提交后唤醒等待者，避免它们读到尚未提交的旧状态。"""
        _ensure_notify_listeners()
        pending = db.info.setdefault('_drama_after_commit', [])
        if any(getattr(item, 'run_id', None) == run_id for item in pending):
            return
        callback = lambda: self._notify(run_id)
        callback.run_id = run_id
        pending.append(callback)

    def _dispatch(self, request):
        """本次实际派发口径：开工参数优先，否则用平台配置默认值。"""
        defaults = self.definition.get('dispatch') or {}
        write = request.get('write_granularity') or defaults.get('storyboard') or 'per_scene'
        review = request.get('review_granularity') or defaults.get('review') or 'per_segment'
        write = write if write in ('per_scene', 'whole_episode') else 'per_scene'
        review = review if review in ('per_segment', 'full') else 'per_segment'
        return {'write': write, 'review': review}

    @staticmethod
    def _dispatch_labels(dispatch):
        dispatch = dispatch or {}
        return {'write': '整集' if dispatch.get('write') == 'whole_episode' else '逐场',
                'review': '全量' if dispatch.get('review') == 'full' else '按段'}

    @classmethod
    def _dispatch_text(cls, data):
        labels = cls._dispatch_labels((data or {}).get('dispatch'))
        return f"本次写作：{labels['write']}；本次审核：{labels['review']}"

    # ------------------------------------------------------- 任务执行设置核对
    @staticmethod
    def _inherit_task_settings(request, *sources):
        """续作、重建或连写新轮次沿用根任务已保存的执行设置和授权，不重新要用户选模。"""
        if not isinstance(request, dict):
            return request
        for source in sources:
            data = source.data if hasattr(source, 'data') else (source or {})
            if not isinstance(data, dict):
                continue
            if not request.get('task_settings') and isinstance(data.get('task_settings'), dict):
                request['task_settings'] = dict(data['task_settings'])
            if not request.get('task_settings_authorization') and isinstance(
                    data.get('task_settings_authorization'), dict):
                request['task_settings_authorization'] = dict(data['task_settings_authorization'])
            if not request.get('task_settings_verification') and isinstance(
                    data.get('task_settings_verification'), dict):
                request['task_settings_verification'] = dict(data['task_settings_verification'])
            if request.get('task_settings'):
                break
        return request

    def _record_task_settings(self, data, catalog=None):
        """把开工请求里的执行设置、用户授权和核对结果登记到轮次，阶段配置只作建议。"""
        request = data.get('request') or {}
        inherited = request.pop('task_settings_verification', None)
        data['stage_suggestion'] = {key: data.get(key) for key in ('provider', 'model', 'reasoning_effort')
                                    if data.get(key) is not None}
        effective = apply_task_settings(data)
        if catalog is not None:
            verification = verify_task_settings(effective, catalog)
        elif isinstance(inherited, dict) and inherited:
            # 续作和重建沿用原轮次已核对的结果；没有清单时不凭空重降为无法核实。
            verification = dict(inherited)
        else:
            verification = verify_task_settings(effective, None)
        data['task_settings_verification'] = {**verification, 'at': int(time.time())}
        return effective

    def _settings_verification(self, data, catalog):
        """执行前重新核对有效设置；清单缺失只标无法核实，目标失效或权限不足时阻止派工。"""
        saved = data.get('task_settings_verification')
        if catalog is None and isinstance(saved, dict) and saved:
            verification = saved
        else:
            verification = {**verify_task_settings(effective_task_settings(data), catalog),
                            'at': int(time.time())}
            data['task_settings_verification'] = verification
        if verification.get('blocked'):
            effective = effective_task_settings(data)
            raise DramaError('CONFLICT',
                             '执行设置无法执行：' + '；'.join(verification['blocked']), 409,
                             extra={'settings_verification': verification,
                                    'task_settings': task_settings_view(data),
                                    'task_settings_authorization': authorization_view(data),
                                    'task_settings_effective': {**effective, 'text': settings_text(effective)},
                                    'settings_text': settings_text(effective),
                                    'next_action': '保留当前任务和已收成果；请用户明确重新选择服务商、模型与思考强度并授权后再派工'})
        return verification

    def _settings_state(self, data):
        """轮次视图和派工包共用的执行设置状态。"""
        effective = effective_task_settings(data)
        text = settings_text(effective)
        return {'task_settings': task_settings_view(data),
                'task_settings_authorization': authorization_view(data),
                'task_settings_effective': {**effective, 'text': text},
                'task_settings_text': text,
                'settings_verification': data.get('task_settings_verification') or {}}

    @staticmethod
    def _dispatch_settings(data, task, effective=None, verification=None):
        """派工记录：发起设置、实际设置、授权来源、适用范围、执行时间和核对结果。"""
        effective = effective or effective_task_settings(data)
        verification = verification or data.get('task_settings_verification') or {}
        authorization = effective.get('authorization') or {}
        return {'requested': task_settings_view(data),
                'effective': {key: effective.get(key) for key in
                              ('provider', 'model', 'model_key', 'reasoning_effort',
                               'reasoning_state', 'basis', 'verified')},
                'authorization_source': authorization.get('source'),
                'scope': effective.get('scope'),
                'dispatched_at': task.get('assigned_at') or task.get('claimed_at'),
                'verification': verification.get('verified') or effective.get('verified') or 'unverified',
                'verification_note': effective.get('verification_note')}

    def _delivery_type(self, data, task):
        """回执的交付类型：文档交稿或工具交稿，与领取包口径一致。

        显式改派后由接手者走工具提交；交稿时自动登记提交人不改变原交付方式。
        交付名单缺省时按任务书类型和阶段推断：世界放行固定按文稿交付，其他按阶段配置；
        恢复查询、预检和正式回执共用这一处口径，错误路径与正常路径不出现两种说法。
        """
        changes = task.get('writer_changes') or []
        if any(not change.get('automatic') for change in changes):
            return 'tool'
        delivery = data.get('document_delivery')
        if delivery is None:
            delivery = (self.definition.get('director') or {}).get('document_delivery') or []
        if (task.get('phase') in WORLD_RELEASE_PHASES or task.get('delivery') == 'document'
                or task.get('phase') in delivery):
            return 'document'
        return 'tool'

    def _submit_action(self, data, task):
        """本次派工唯一的有效交稿动作：任务要求的交法、是否接收聊天回执和切换原因。

        显式改派可能把文稿交付转成工具交稿，这是交法变化而不是交稿错误；MCP 与工具
        正式提交保留入口，共用平台校验和正式回执，不因入口不同另起一套判定。
        """
        mode = self._delivery_type(data, task)
        rewritten = any(not change.get('automatic') for change in task.get('writer_changes') or [])
        action = delivery_action(mode)
        if rewritten:
            action['switched_by_reassignment'] = True
            action['reason'] = '显式改派后由接手者走工具交稿'
        else:
            action['switched_by_reassignment'] = False
            action['reason'] = '按任务配置、阶段和交付名单确定的唯一有效交稿动作'
        action['note'] = (
            '本次派工只把本回合最终完整正文交回聊天；交稿工具正式提交只用于无监听补交或 MCP 入口，'
            '正式收稿成功后不再接收聊天里的重复回执'
            if mode == 'document' else
            '本次派工只调用交稿工具提交完整正文；不依赖聊天自动收件，聊天里的回执不作为正文')
        return action

    # ------------------------------------------------ 派工绑定、身份核对与恢复查询
    def _dispatch_binding(self, data, task, *, db=None, row=None):
        """重建并返回任务派工绑定：调度会话、原作者、调度者、任务、接管代次、领取与交付方式。

        任务上已有绑定时以平台记录为准，只刷新当前调度代次和短编号；老轮次没有绑定时
        按轮次和任务记录重建。调度会话只取轮次登记的开工会话或接管后的调度者，不使用
        调用方会话（顶层根会话、同级成员和模型填写的对话号都不能成为轮次归属）。
        派工代次是本任务第几次建立生效绑定；任务要求的交法与实际最近渠道分开记录。
        """
        saved = task.get('dispatch_binding') if isinstance(task.get('dispatch_binding'), dict) else {}
        run_conversation = data.get('conversation') or (data.get('dispatch_owner') or {}).get('agent_id')
        mode = self._delivery_type(data, task)
        action = delivery_action(mode)
        if any(not change.get('automatic') for change in task.get('writer_changes') or []):
            action['switched_by_reassignment'] = True
        binding = {
            'conversation': run_conversation,
            'run_id': row.id if row is not None else saved.get('run_id'),
            'run_code': (self._run_code(db, row) if db is not None and row is not None
                         else saved.get('run_code')),
            'task_id': task.get('id'),
            'task_code': (self._task_code(db, row, task) if db is not None and row is not None
                          else saved.get('task_code')),
            'author': task.get('agent'),
            'original_author': task.get('original_agent') or task.get('agent'),
            'writer_generation': len(task.get('writer_changes') or []),
            'dispatcher': self._current_dispatcher(
                data, data.get('conversation') or run_conversation),
            'takeover_generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
            'input_revision': (data.get('adopted') or {}).get('revision'),
            'claimed': bool(task.get('claimed_at')),
            'claimed_at': task.get('claimed_at'),
            'delivery_mode': mode,
            'required_delivery': mode,
            'submit_action': action,
            'dispatch_generation': int(saved.get('dispatch_generation')
                                       or task.get('dispatch_generation') or 0),
            # 同一会话可以同时负责多个任务：待收回合、集和任务范围随任务分别记录。
            'turn_id': saved.get('turn_id') or task.get('dispatch_turn'),
            'episode_id': (data.get('request') or {}).get('episode_id'),
            'scope': deepcopy(task.get('scope')) if isinstance(task.get('scope'), dict) else None,
            'last_channel': saved.get('last_channel') or task.get('last_delivery_channel'),
            'state': task.get('state'),
            'established_at': saved.get('established_at') or task.get('claimed_at') or int(time.time()),
            'expired': task.get('state') not in ACTIVE_TASKS,
        }
        return binding

    @staticmethod
    def _binding_summary(binding):
        """绑定历史里保留的判定要素：身份、代次、领取、交法和时间，不保存正文。"""
        binding = binding or {}
        return {key: binding.get(key) for key in
                ('task_id', 'task_code', 'conversation', 'author', 'original_author',
                 'dispatcher', 'writer_generation', 'takeover_generation',
                 'dispatch_generation', 'turn_id', 'episode_id', 'claimed', 'claimed_at',
                 'delivery_mode', 'last_channel', 'state', 'established_at')}

    @staticmethod
    def _binding_changed(previous, current):
        """两份绑定是否要算作新一代：只比较会影响交稿归属和交法的字段。"""
        if not previous:
            return True
        keys = ('conversation', 'author', 'dispatcher', 'writer_generation',
                'takeover_generation', 'claimed', 'claimed_at', 'delivery_mode', 'state')
        return any(previous.get(key) != current.get(key) for key in keys)

    def _record_binding_history(self, task, event, reason, by, previous=None, current=None,
                                detail=None):
        """把绑定建立、重建或清理的原因和历史追加到任务上；只留最近若干条，不存正文。"""
        history = task.get('dispatch_binding_history')
        if not isinstance(history, list):
            history = []
        entry = {'at': int(time.time()), 'event': event, 'reason': reason, 'by': by,
                 'task_id': task.get('id'),
                 'generation': ((current or previous) or {}).get('dispatch_generation'),
                 'previous': self._binding_summary(previous),
                 'current': self._binding_summary(current)}
        if detail:
            entry['detail'] = detail
        history.append(entry)
        task['dispatch_binding_history'] = history[-BINDING_HISTORY_LIMIT:]

    def _clear_dispatch_binding(self, data, task, *, reason, by=None, detail=None):
        """清理活动绑定并保留原因与历史；任务收稿、改派或结束时都走这一处。"""
        previous = task.pop('dispatch_binding', None)
        if not isinstance(previous, dict):
            return None
        self._record_binding_history(task, 'cleared', reason, by or previous.get('dispatcher'),
                                     previous, None, detail=detail)
        return previous

    def _store_dispatch_binding(self, data, task, *, db=None, row=None, reason=None, by=None):
        """把当前派工绑定写入任务；建立/重建都留原因和派工代次，收稿或结束时清理。"""
        if task.get('state') not in ACTIVE_TASKS:
            self._clear_dispatch_binding(data, task, reason=reason or 'task_ended', by=by)
            return None
        previous = task.get('dispatch_binding') if isinstance(task.get('dispatch_binding'), dict) else None
        binding = self._dispatch_binding(data, task, db=db, row=row)
        if previous is None or self._binding_changed(previous, binding):
            task.pop('author_start_evidence', None)
            task.pop('dispatch_delivery', None)
            generation = max(int(task.get('dispatch_generation') or 0),
                             int((previous or {}).get('dispatch_generation') or 0)) + 1
            task['dispatch_generation'] = generation
            binding = {**binding, 'dispatch_generation': generation,
                       'established_at': int(time.time())}
            task['dispatch_binding'] = binding
            self._record_binding_history(
                task, 'established' if previous is None else 'rebuilt',
                reason or ('claimed' if previous is None else 'binding_changed'),
                by or binding.get('dispatcher'), previous, binding,
                detail={'previous_claimed_at': (previous or {}).get('claimed_at')})
        else:
            task['dispatch_binding'] = binding
        return task.get('dispatch_binding')

    def _dispatch_check_trigger(self, payload, default='recover'):
        """派工核对的触发来源：启动、断线重连、领取、恢复、续跑、状态变化等统一登记。"""
        payload = payload or {}
        for key in ('trigger', 'recover_reason', 'check_trigger'):
            value = optional_id(payload.get(key))
            if value in DISPATCH_CHECK_TRIGGERS:
                return value
        return default

    def _binding_check(self, data, task, *, trigger='recover', payload=None, db=None, row=None):
        """核对平台任务、活动派工与调用方本地记录：一致、仅缺本地记录或需要重新接手。

        平台记录是唯一归属来源；本地记录缺失时按有效派工恢复，不要求现场重新领取；
        平台也没有认领记录时明确提示需要司机恢复调度或登记接手，不自动代领。
        """
        payload = payload or {}
        declared = payload.get('dispatch_binding') if isinstance(payload.get('dispatch_binding'),
                                                                 dict) else None
        binding = self._dispatch_binding(data, task, db=db, row=row) if task is not None else None
        issues = []
        if task is None:
            issues.append({'code': 'TASK_MISSING', 'reason': '未指定任务，无法核对派工关系',
                           'next_action': '请按任务短编号重新定位'})
        else:
            claimed = bool(task.get('claimed_at'))
            if task.get('state') in ACTIVE_TASKS and not claimed:
                issues.append({'code': 'NOT_CLAIMED', 'reason': '平台记录尚未领取',
                               'next_action': '请司机恢复调度并派工后再交稿'})
            if binding.get('writer_generation') != len(task.get('writer_changes') or []):
                issues.append({'code': 'WRITER_GENERATION_MISMATCH',
                               'reason': '任务改派代次与派工记录不一致',
                               'next_action': '按当前派工绑定重新领取并核对作者'})
            if declared is not None:
                for key in ('task_id', 'run_id'):
                    expected = binding.get(key)
                    if declared.get(key) is not None and expected is not None \
                            and declared.get(key) != expected:
                        issues.append({'code': 'LOCAL_%s_MISMATCH' % key.upper(),
                                       'field': key, 'expected': expected,
                                       'actual': declared.get(key),
                                       'reason': '本地派工记录与本任务不一致',
                                       'next_action': '按派工短编号重新定位任务'})
                if declared.get('dispatcher') not in (None, binding.get('dispatcher')):
                    issues.append({'code': 'LOCAL_DISPATCHER_STALE',
                                   'expected': binding.get('dispatcher'),
                                   'actual': declared.get('dispatcher'),
                                   'reason': '本地派工记录对应的调度者已被接管',
                                   'next_action': '按当前接管代次恢复调度后再交稿'})
                generation = declared.get('takeover_generation')
                if type(generation) is int and generation < binding.get('takeover_generation', 0):
                    issues.append({'code': 'LOCAL_GENERATION_STALE',
                                   'expected': binding.get('takeover_generation'),
                                   'actual': generation,
                                   'reason': '本地派工记录是旧接管代次',
                                   'next_action': '按当前接管代次重新恢复并领取'})
        claimed = bool(task is not None and task.get('claimed_at'))
        received = bool(task is not None and task.get('state') == 'received')
        claim_state = 'received' if received else ('claimed' if claimed else 'unclaimed')
        claim_required = bool(task is not None and not claimed and not received
                              and task.get('state') in ACTIVE_TASKS)
        return {'trigger': trigger, 'checked_at': int(time.time()),
                'consistent': not issues, 'issues': issues,
                'platform': binding, 'local_binding': declared,
                'local_binding_missing': declared is None,
                'restored_from': ('platform_dispatch'
                                  if declared is None and binding and claim_state == 'claimed'
                                  else None),
                'claim_state': claim_state,
                'claim_required': claim_required,
                'takeover_hint': ('平台也没有认领记录：请司机在原轮次恢复调度并派工；'
                                  '原调度会话不可用时先由获授权负责人接管原轮次再派工'
                                  if claim_required else None),
                'next_action': ('按平台派工记录继续，不需要重新领取'
                                if declared is None and claim_state == 'claimed' else None)}

    def _emit_control_event(self, kind, **fields):
        """沿用本机控制日志出口写派工事件；日志失败不改变业务结果，也不新建日志目录。"""
        source = getattr(self.mcp, 'diagnostics', None)
        try:
            target = source() if callable(source) else source
        except Exception:  # noqa: BLE001 诊断源不可用时只跳过日志
            target = None
        if target is None:
            return
        try:
            target.emit(kind, **fields)
        except Exception:  # noqa: BLE001 日志写入失败不影响交稿与恢复结果
            pass

    def _runtime_versions(self, data, payload):
        """后端与已加载插件版本：插件版本优先取本次自报，其次取轮次或验收记录里的版本。"""
        payload = payload or {}
        data = data or {}
        request = data.get('request') if isinstance(data.get('request'), dict) else {}
        plugin = (optional_id(payload.get('plugin_version'))
                  or optional_id(request.get('plugin_version'))
                  or optional_id(data.get('plugin_version')))
        return {'backend_version': service_build_version(), 'plugin_version': plugin}

    def _task_recorded_check_version(self, data, task):
        """该任务已记录的交付校验版本：新字段优先，旧数据从暂存、回执与成功派工事件回溯。

        只回溯该任务自己的记录；隔离记录属于失败尝试，不作为当前交付版本，避免旧版本重试
        把版本钉回旧值。任务没有记录时返回 None，由调用方按本轮唯一值或旧回退规则处理。
        """
        if not isinstance(task, dict):
            return None
        recorded = optional_id(task.get('delivery_check_version'))
        if recorded:
            return recorded
        task_id = task.get('id')
        found = []
        for key in ('staging', 'held_submissions'):
            for item in task.get(key) or []:
                if isinstance(item, dict):
                    version = optional_id(item.get('check_version'))
                    if version:
                        found.append((int(item.get('at') or 0), version))
        if isinstance(task.get('receipt'), dict):
            version = optional_id(task['receipt'].get('check_version'))
            if version:
                found.append((int(task['receipt'].get('at') or 0), version))
        for item in data.get('dispatch_log') or []:
            if not isinstance(item, dict) or task_id is None:
                continue
            if item.get('task_id') != task_id or item.get('event') not in ('stage', 'submit'):
                continue
            if item.get('result') not in ('staged', 'duplicate', 'accepted'):
                continue
            version = optional_id(item.get('check_version'))
            if version:
                found.append((int(item.get('at') or 0), version))
        if not found:
            return None
        found.sort(key=lambda pair: pair[0])
        return found[-1][1]

    def _run_recorded_check_version(self, data):
        """本轮唯一有记录的交付校验版本；任务记录不一致时不猜，交给旧回退规则。"""
        versions = set()
        for item in data.get('tasks') or []:
            if isinstance(item, dict):
                version = self._task_recorded_check_version(data, item)
                if version:
                    versions.add(version)
        return next(iter(versions)) if len(versions) == 1 else None

    def _check_version_detail(self, data, payload, task=None):
        """校验规则版本及来源：显式上报 → 该任务记录 → 本轮唯一记录 → 旧工作流回退。"""
        payload = payload or {}
        data = data or {}
        request = data.get('request') if isinstance(data.get('request'), dict) else {}
        explicit = optional_id(payload.get('check_version'))
        if explicit:
            return explicit, 'payload'
        recorded = self._task_recorded_check_version(data, task)
        if recorded:
            return recorded, 'task_recorded'
        run_recorded = self._run_recorded_check_version(data)
        if run_recorded:
            return run_recorded, 'run_recorded'
        workflow = optional_id(request.get('workflow_version'))
        if workflow:
            return workflow, 'request_workflow_version'
        workflow = optional_id(data.get('workflow_version'))
        if workflow:
            return workflow, 'run_workflow_version'
        definition = optional_id((self.definition or {}).get('version'))
        if definition:
            return definition, 'definition_version'
        return optional_id(data.get('fingerprint')), 'fingerprint'

    def _check_version(self, data, payload, task=None):
        """校验规则版本：显式上报优先，其次该任务/本轮已记录的交付校验版本，最后旧回退。

        旧插件查询候选项时不带校验版本；只要该任务曾按某版本暂存或收稿，就沿用该版本，
        不再因工作流版本与插件校验版本不同而把所有暂存稿误判为旧版本。显式上报不同版本时
        仍以本次上报为准，旧版本稿件进入排除项并提示需重新预检。
        """
        return self._check_version_detail(data, payload, task=task)[0]

    @staticmethod
    def _resend_reason(payload, *, duplicate=False, duplicate_receipt=False):
        """重送理由：优先用调用方说明；否则区分同内容重新捕获、旧文件重送与双入口重复通知。"""
        payload = payload or {}
        declared = optional_id(payload.get('resend_reason') or payload.get('resend'))
        if declared:
            return declared
        if not (duplicate or duplicate_receipt):
            return None
        if duplicate_receipt:
            return 'entry_duplicate'
        origin = optional_id(payload.get('candidate_origin') or payload.get('origin'))
        if origin in ('spool', 'file', 'old_file', 'staging', 'cached'):
            return 'old_file_resend'
        return 'same_content_recapture'

    def _dispatch_event(self, data, task, payload, *, event, result, persist=False,
                        channel=None, content=None, raw_fingerprint=None,
                        normalized_fingerprint=None, receipt_id=None, reason_code=None,
                        resend_reason=None, duplicate=False, duplicate_receipt=False,
                        required_delivery=None, db=None, row=None, extra=None):
        """记录一次派工/收件事件：只写编号、代次、来源、类型、长度、指纹与结果。

        不含正文和凭据；控制日志始终写一条，轮次内只保留最近若干条同类元数据，
        便于从固定日志解释每次重送，不需要定时查库。
        """
        payload = payload or {}
        binding = self._dispatch_binding(data, task, db=db, row=row) if task is not None else {}
        content = payload.get('result') if content is None else content
        fingerprint = raw_fingerprint or (digest(content) if content is not None else None)
        versions = self._runtime_versions(data, payload)
        actual_channel = channel or delivery_channel(payload)
        required_delivery = required_delivery or binding.get('required_delivery')
        entry = {
            'at': int(time.time()), 'event': event, 'result': result,
            'run_id': binding.get('run_id') or (row.id if row is not None else None),
            'run_code': binding.get('run_code'),
            'task_id': (task or {}).get('id') or payload.get('task_id'),
            'task_code': binding.get('task_code'),
            'dispatch_generation': binding.get('dispatch_generation'),
            'writer_generation': binding.get('writer_generation'),
            'takeover_generation': binding.get('takeover_generation'),
            'turn_id': optional_id(payload.get('turn_id') or payload.get('turn')
                                   or payload.get('host_turn_id')) or binding.get('turn_id'),
            'episode_id': binding.get('episode_id'),
            'scope': binding.get('scope') or task and task.get('scope'),
            'message_source': optional_id(payload.get('message_source')
                                          or payload.get('source')),
            'delivery_channel': actual_channel,
            'required_delivery': required_delivery,
            'delivery_matches': delivery_matches(required_delivery, actual_channel),
            'candidate_type': candidate_type(content),
            'length': content_length(content),
            'raw_fingerprint': fingerprint,
            'normalized_fingerprint': normalized_fingerprint,
            'resend_reason': resend_reason,
            'check_version': self._check_version(data, payload, task=task),
            'reason_code': reason_code, 'receipt_id': receipt_id,
            **versions,
        }
        if extra:
            for key, value in extra.items():
                if value is not None and (key not in entry or entry.get(key) is None):
                    entry[key] = value
        # 交付归并键：同一任务、同一内容、同一渠道的预检/暂存/正式提交共享一次交付；
        # 没有正文的领取、恢复等事件按本次派工单独成次。插件已带 delivery_id 时以插件为准。
        seed = {'run_id': entry['run_id'], 'task_id': entry['task_id'],
                'fingerprint': fingerprint, 'channel': actual_channel,
                'input_revision': binding.get('input_revision'),
                'dispatch_generation': binding.get('dispatch_generation')}
        if not fingerprint:
            seed.update(event=event, turn_id=entry['turn_id'])
        delivery_id = optional_id(payload.get('delivery_id')) or (
            'dl_' + digest(seed)[:20])
        errors = [item for item in payload.get('errors') or [] if isinstance(item, dict)]
        first_error = payload.get('first_error')
        if first_error is None and errors:
            first_error = next((item for item in errors if item.get('fixable') is not False),
                               errors[0])
        if first_error is None and isinstance(extra, dict):
            first_error = extra.get('first_error')
        first_error = diagnostic_error(first_error)
        entry.update({
            'delivery_id': delivery_id,
            'operation': optional_id(payload.get('operation')) or event,
            'entry': optional_id(payload.get('operation')) or event,
            'source': entry.get('message_source') or optional_id(payload.get('source')) or 'platform',
            'response_reason': (optional_id(payload.get('response_reason'))
                                or reason_code or result),
            'recovery_trigger': (optional_id(payload.get('recovery_trigger'))
                                 or optional_id((extra or {}).get('recovery_trigger'))),
            'supervisor_exit': bool(payload.get('supervisor_exit')
                                    or (extra or {}).get('supervisor_exit')),
            'first_error': first_error,
            # 状态说明是独立字段：只留档，不进入正文、不覆盖正文被拒原因。
            'status_note': ((optional_id(payload.get('status_note')) or '')[:500] or None),
        })
        if persist and data is not None:
            history = data.get('dispatch_log')
            if not isinstance(history, list):
                history = []
            history.append(dict(entry))
            data['dispatch_log'] = history[-DISPATCH_LOG_LIMIT:]
            # 按一次交付归并日志：重送、预检、正式提交和拒绝都记到同一条交付上，
            # 统计稿件数看这里的交付键，不看日志行数；这里同样不保存正文和凭据。
            ledger = data.get('delivery_log')
            if not isinstance(ledger, dict):
                ledger = {}
            item = ledger.get(delivery_id)
            if not isinstance(item, dict):
                item = {'delivery_id': delivery_id, 'run_id': entry['run_id'],
                        'task_id': entry['task_id'], 'task_code': entry['task_code'],
                        'fingerprint': fingerprint,
                        'normalized_fingerprint': normalized_fingerprint,
                        'channel': actual_channel, 'first_seen_at': entry['at'],
                        'events': []}
            if normalized_fingerprint and not item.get('normalized_fingerprint'):
                item['normalized_fingerprint'] = normalized_fingerprint
            event_item = {'at': entry['at'], 'event': event, 'result': result,
                          'reason_code': reason_code, 'receipt_id': receipt_id,
                          'operation': entry['operation'], 'source': entry['source'],
                          'response_reason': entry['response_reason'],
                          'dispatch_generation': entry['dispatch_generation'],
                          'turn_id': entry['turn_id'],
                          'first_error': entry['first_error'],
                          'recovery_trigger': entry['recovery_trigger'],
                          'supervisor_exit': entry['supervisor_exit']}
            last_event = item['events'][-1] if item['events'] else None
            if not last_event or any(last_event.get(key) != event_item.get(key)
                                     for key in ('event', 'result', 'reason_code', 'receipt_id')):
                item['events'] = (item['events'] + [event_item])[-20:]
            item.update({'last_event': event, 'last_result': result,
                         'last_reason_code': reason_code, 'last_at': entry['at'],
                         'last_operation': entry['operation'],
                         'last_response_reason': entry['response_reason'],
                         'last_error': first_error,
                         'receipt_id': receipt_id or item.get('receipt_id'),
                         'recovery_trigger': entry['recovery_trigger'],
                         'supervisor_exit': entry['supervisor_exit']})
            ledger[delivery_id] = item
            data['delivery_log'] = dict(list(ledger.items())[-DELIVERY_LOG_LIMIT:])
        self._emit_control_event(DISPATCH_LOG_KIND, **entry)
        return entry


    @staticmethod
    def _release_task_claim(task):
        for key in ('claim_agent', 'claimed_at', 'platform_acceptance', 'dispatch_turn',
                    'dispatch_delivery', 'last_delivery_channel', 'author_start_evidence'):
            task.pop(key, None)
        task['state'] = 'ready'

    def _reset_taken_over_tasks(self, data, *, by, reason):
        """转交调度时重置未收稿执行权，不改已收回执、资料或暂停授权。"""
        replacements, retired, reset = {}, set(data.get('retired_dispatch_agents') or []), []
        owner = data.get('dispatch_owner') or {}
        generation = int(owner.get('takeovers') or 0)

        def replacement(agent):
            if not agent:
                return None
            retired.add(agent)
            if agent not in replacements:
                replacements[agent] = str(uuid4())
            return replacements[agent]

        for role, agent in list((data.get('agents') or {}).items()):
            # 未来同工序使用新调度方子会话；已收任务自己的作者字段保持历史。
            data['agents'][role] = replacement(agent)
            if str(role).startswith('review_') and agent:
                data['historical_reviewers'] = list(dict.fromkeys(
                    [*(data.get('historical_reviewers') or []), agent]))
        for task in data.get('tasks') or []:
            if task.get('state') not in ACTIVE_TASKS or current_receipt(task):
                continue
            previous = task.get('agent')
            target = replacement(previous)
            if task.get('claim_agent'):
                retired.add(task['claim_agent'])
            if previous:
                task.setdefault('original_agent', previous)
            self._clear_dispatch_binding(data, task, reason=reason, by=by,
                                         detail={'from': previous, 'to': target})
            task.update(agent=target, takeover_reset_generation=generation)
            if 'author' in task:
                task['author'] = target
            task.pop('agent_display_name', None)
            pending = task.get('interruption') or {}
            if pending and pending.get('kind') in TASK_RETRYABLE_FAILURES:
                task.pop('interruption', None)
                task.pop('interruption_retry_count', None)
            for entry in task.get('staging') or []:
                if not entry.get('superseded'):
                    entry.update(superseded=True, retryable=False, reason_code='dispatcher_changed')
            selection = task.pop('candidate_selection', None)
            if selection:
                task.setdefault('candidate_selection_history', []).append(
                    {**selection, 'invalidated_at': int(time.time()), 'invalidated_by': reason})
            task.pop('candidate_set_version', None)
            self._release_task_claim(task)
            reset.append({'task_id': task['id'], 'from': previous, 'to': target,
                          'takeover_generation': generation})
        if reset:
            self._runtime(data).update(next_task_claimed=False, next_task_id=None,
                                       trigger=reason, at=int(time.time()))
        for entry in self._pending_reassigns(data):
            if entry.get('status') == 'pending_target_confirm':
                entry.update(status='superseded', superseded_at=int(time.time()), superseded_by=reason)
        data['retired_dispatch_agents'] = sorted(retired)
        return reset

    def _handover_resume_if_safe(self, db, row, data, *, by, reason):
        """只释放因旧执行端掉线停住的任务，不覆盖用户停机、缺料或续跑范围。"""
        pause = data.get('pause') or {}
        if row.status != 'paused' or pause.get('kind') not in TASK_RETRYABLE_FAILURES:
            return row.status
        task = next((item for item in data.get('tasks') or []
                     if item.get('id') == pause.get('task_id')), None)
        if task is None or not self._auto_resume_decision(data, row, task).get('allowed'):
            return row.status
        self._archive_pause(data, by=by, trigger=reason, db=db, row=row)
        runtime = self._runtime(data)
        runtime.update(run_resumed=True, next_task_claimed=False, next_task_id=None,
                       resume_generation=int(runtime.get('resume_generation') or 0) + 1,
                       trigger=reason, at=int(time.time()))
        return 'running'

    def _registered_identities(self, data, task=None):
        """本轮登记过的身份：开工会话、当前调度者、各角色会话、任务责任/领取/改派接手人。

        交稿授权只认这些身份，不再要求实际提交人与任务责任人完全一致；与本轮无关的
        会话不在此表内，按无权限拒绝。身份来自平台轮次记录，不采用模型自填的编号。
        """
        identities = []

        def add(value):
            value = optional_id(value)
            if value and value not in identities:
                identities.append(value)

        add((data or {}).get('conversation'))
        owner = (data or {}).get('dispatch_owner') or {}
        add(owner.get('agent_id'))
        for agent in ((data or {}).get('agents') or {}).values():
            add(agent)
        tasks = [task] if isinstance(task, dict) else ((data or {}).get('tasks') or [])
        for item in tasks:
            add(item.get('agent'))
            add(item.get('original_agent'))
            add(item.get('claim_agent'))
            for change in item.get('writer_changes') or []:
                add(change.get('from'))
                add(change.get('to'))
                add(change.get('by'))
            for entry in item.get('staging') or []:
                add(entry.get('author'))
                add(entry.get('submitted_agent'))
        return identities

    @staticmethod
    def _submission_identity(payload):
        """本次实际提交人：宿主带来的会话身份优先，其次作者身份和调用对话。"""
        payload = payload or {}
        for key in ('agent', 'author', 'author_session_id'):
            value = optional_id(payload.get(key))
            if value:
                return value
        return optional_id(payload.get('conversation'))

    def _check_submission_identity(self, db, row, data, task, payload, *, action='交稿'):
        """按本轮登记身份核对提交授权、调度代次和任务归属；错误或过期绑定拒绝提交。

        原作者、主对话、当前调度者、本轮登记的其他责任人和改派接手人可提交创作稿；
        独立审核结论须由本次实际指派的审核员提交；
        独立审核员不能提交创作或返修稿；与本轮无关的会话按作者不符拒绝。
        旧入口保持原错误码并在详情里带 reason_code；新恢复入口直接使用稳定原因码。
        """
        recorded = self._dispatch_binding(data, task, db=db, row=row)
        submitter = self._submission_identity(payload)
        registered = self._registered_identities(data, task)
        if (task.get('takeover_reset_generation') and task.get('state') in ACTIVE_TASKS
                and submitter is not None and submitter in (data.get('retired_dispatch_agents') or [])
                and submitter not in (task.get('agent'), recorded.get('dispatcher'))):
            raise DramaError('DISPATCH_SESSION_MISMATCH', '旧调度方的工作授权已结束，请由新调度方重新登记接手者',
                             409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                         'current_generation': recorded['takeover_generation']})
        if submitter is not None and submitter not in registered:
            raise DramaError('SCOPE_MISMATCH', '该%s须由本轮登记过的身份提交' % action, 403,
                             extra={'reason_code': 'AUTHOR_MISMATCH',
                                    'expected_author': recorded.get('author'),
                                    'submitted_agent': submitter,
                                    'next_action': '请由原作者、当前调度者或本轮登记的责任人提交；'
                                                   '与本轮无关的会话不能代交'})
        if action != '报告失败':
            assert_independent_review(data, task, submitter)
        if (submitter is not None and task.get('phase') not in REVIEW_PHASES
                and submitter in self._reviewer_identities(data)):
            raise DramaError('SCOPE_MISMATCH', '本轮独立审核员不能提交创作或返修稿，请按其审核任务提交',
                             403, extra={'reason_code': 'REVIEWER_CANNOT_CREATE',
                                         'submitted_agent': submitter,
                                         'next_action': '创作与返修稿由原作者或本轮登记的责任人提交，'
                                                        '独立审核员只提交审核结论'})
        # 已被显式换下的旧作者不再按最新绑定提交；本轮主对话和当前调度者保留其职责入口。
        replaced = {optional_id(change.get('from')) for change in task.get('writer_changes') or []
                    if not change.get('automatic') and optional_id(change.get('from'))}
        if (action in ('交稿', '确认候选')
                and submitter is not None and submitter in replaced
                and submitter != optional_id(task.get('agent'))
                and submitter not in (recorded.get('dispatcher'), data.get('conversation'))):
            raise DramaError('SCOPE_MISMATCH',
                             '该任务已改派，旧作者不能再按最新绑定提交；请由接手者提交', 403,
                             extra={'reason_code': 'AUTHOR_MISMATCH',
                                    'expected_author': recorded.get('author'),
                                    'submitted_agent': submitter,
                                    'current_writer_generation': recorded.get('writer_generation'),
                                    'next_action': '请由当前接手者提交；旧稿保留备查但不作为新交稿'})
        declared = payload.get('dispatch_binding')
        strict_advance = action == '报告失败'
        if isinstance(declared, dict):
            mismatched = next((key for key in ('task_id', 'run_id')
                               if declared.get(key) is not None and declared.get(key) != recorded.get(key)), None)
            if mismatched is not None:
                raise DramaError('TASK_NOT_IN_RUN', '交稿绑定的%s与平台记录不一致，请重新定位任务' % mismatched,
                                 409, extra={'reason_code': 'TASK_NOT_IN_RUN',
                                             'expected': recorded.get(mismatched),
                                             'next_action': '按派工包里的任务短码重新定位所属轮次'})
            if (strict_advance and declared.get('dispatcher') is not None
                    and declared['dispatcher'] != recorded['dispatcher']):
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '交稿绑定的调度会话已过期：该轮已由其他调度者接管，请恢复调度后再交稿',
                                 409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                             'current_dispatcher': recorded['dispatcher'],
                                             'next_action': '请司机按当前接管代次恢复调度后重新领取'})
            generation = declared.get('takeover_generation')
            if type(generation) is int and generation < recorded['takeover_generation']:
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '派工绑定已过期：轮次已再次接管，请按当前绑定恢复后再交稿',
                                 409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                             'current_generation': recorded['takeover_generation'],
                                             'next_action': '请司机按当前接管代次恢复调度后重新领取'})
            dispatch_generation = declared.get('dispatch_generation')
            if (task.get('interruption_history') and type(dispatch_generation) is int
                    and dispatch_generation < recorded['dispatch_generation']):
                raise DramaError('DISPATCH_SESSION_MISMATCH', '异常后任务已重新派发，旧执行回合不能再写入',
                                 409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                             'current_dispatch_generation': recorded['dispatch_generation']})
            writer_generation = declared.get('writer_generation')
            if task.get('writer_changes') and type(writer_generation) is int:
                if writer_generation < recorded['writer_generation']:
                    raise DramaError('CONFLICT', '任务已改派，请使用最新领取记录交稿', 409,
                                     extra={'reason_code': 'DISPATCH_SESSION_MISMATCH',
                                            'current_writer_generation': recorded['writer_generation'],
                                            'next_action': '请按最新派工绑定恢复后再交稿'})
        dispatcher = optional_id(payload.get('dispatcher'))
        if strict_advance and dispatcher is not None and dispatcher != recorded['dispatcher']:
            raise DramaError('DISPATCH_SESSION_MISMATCH',
                             '调度会话不符：该轮次已由其他调度者接管，旧调度者不能继续推进',
                             409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                         'current_dispatcher': recorded['dispatcher'],
                                         'next_action': '请司机按当前接管代次恢复调度'})
        return recorded

    def _register_submitter(self, data, task, submitter):
        """正式收稿时把实际提交人自动登记为当前责任人，保留原作者和历次接手关系。

        不要求先调用改派工具：不是当前责任人但属于授权范围时，任务里自动追加一条
        “交稿人自动登记”的接手记录，后续派工、恢复查询和回执都以实际提交人为准。
        """
        previous = optional_id(task.get('agent'))
        submitter = optional_id(submitter)
        if not submitter or not previous or submitter == previous:
            return False
        task.setdefault('original_agent', previous)
        task.setdefault('writer_changes', []).append({
            'from': previous, 'to': submitter, 'by': submitter,
            'reason': '交稿人自动登记', 'at': int(time.time()),
            'previous_claimed_at': task.get('claimed_at'), 'automatic': True})
        task['agent'] = submitter
        if task.get('author') == previous:
            task['author'] = submitter
        # 后续同角色新建节点优先延续实际提交人，其他已派任务保留自己的领取记录。
        for role, agent in (data.get('agents') or {}).items():
            if agent == previous and not str(role).startswith('review_'):
                data['agents'][role] = submitter
        return True

    def _submission_run(self, db, run_id, conversation, payload, *, write=False):
        """交稿类入口取轮次：调用会话不在轮次归属时，按登记身份放行，不因根会话直接拒绝。

        交稿/预检/暂存的授权按本轮登记身份判定，草稿和正式写入都不改轮次归属；
        与本轮无关的会话仍按轮次不存在处理，不泄露其他会话和项目资料。
        """
        payload = payload or {}
        try:
            return self._run(db, run_id, conversation, write=write)
        except DramaError as error:
            if getattr(error, 'code', '') != 'NOT_FOUND' or write is None:
                raise
        located = self._locate_run(db, run_id, payload)
        if located is None:
            raise DramaError('NOT_FOUND', '该工作流不属于当前 Harness 对话', 404,
                             extra={'reason_code': 'RUN_NOT_FOUND',
                                    'next_action': '请核对轮次或任务短码'})
        query = select(Entity).where(Entity.id == located.id, Entity.kind == RUN_KIND)
        row = db.scalar(query.with_for_update() if write else query)
        identity = self._submission_identity(payload)
        if row is None:
            raise DramaError('NOT_FOUND', '轮次不存在或已移除', 404,
                             extra={'reason_code': 'RUN_NOT_FOUND',
                                    'next_action': '请核对轮次或任务短码'})
        if identity is None or identity not in self._registered_identities(row.data):
            # 无权提交统一按“编号或授权待核对”提示，不确认轮次是否存在、是否仍在等收稿。
            raise DramaError('SUBMITTER_NOT_AUTHORIZED',
                             '无法确认本次提交人有权提交该任务：请核对任务短编号与所属项目，'
                             '或按本轮授权范围提交',
                             403, extra={'reason_code': 'SUBMITTER_NOT_AUTHORIZED',
                                         'submitted_agent': identity,
                                         'next_action': '任务编号无误且确在本轮时，由原作者、主 Agent、'
                                                        '当前调度者或本轮登记的责任人提交；'
                                                        '原调度会话不可用时，由获授权的新负责人接管原轮次后再提交'})
        return row

    def _payload_task(self, db, row, data, payload, run_id=None):
        """按任务短码取任务：交稿可只传任务短码，轮次路径参数本身是任务短码时也可解析。"""
        ref = optional_id(payload.get('task_id')) or optional_id(payload.get('task_code'))
        if ref is None:
            precise = optional_id(run_id)
            record = self._lookup_code(db, precise) if precise else None
            if record is not None and record['kind'] == 'task':
                ref = precise
        return self._task(data, ref, db, run_id=row.id)

    def _is_author_session(self, data, conversation):
        """当前会话是否只是本轮任务的作者：作者可交稿，调度仍由司机负责。

        原作者、历史作者和改派接手人都属于创作侧，不能借恢复或领取接口恢复派工。
        """
        if conversation in (data.get('conversation'), self._current_dispatcher(data, data.get('conversation'))):
            return False
        for task in data.get('tasks') or []:
            if conversation in (task.get('agent'), task.get('original_agent')):
                return True
            if any(conversation in (change.get('from'), change.get('to'))
                   for change in task.get('writer_changes') or []):
                return True
        return False

    def _assert_scheduler(self, data, conversation, *, action='推进'):
        """领取、恢复与接管由司机或当前调度者发起；原作者只负责交稿，不能自行恢复派工。"""
        if self._is_author_session(data, conversation):
            binding = self._dispatch_binding(data, {'agent': conversation, 'phase': None, 'state': 'running'})
            raise DramaError('DISPATCH_SESSION_MISMATCH',
                             '原作者只负责交稿；请由司机在原调度会话或当前接管会话%s' % action,
                             403, extra={'reason_code': 'DISPATCH_SESSION_MISMATCH',
                                         'dispatch_conversation': data.get('conversation'),
                                         'next_action': '请司机恢复调度后派工，作者再交稿'})
        return conversation

    def _recovery_status(self, data, task, row):
        """恢复状态：用户叫停、上次执行被打断、等待补料、身份错误、档案冲突、已预检、已收稿和已放行分开。

        用户明确叫停与待补料、超时、断线等可恢复暂停分开：叫停中止自动推进，迟到交稿只保存
        为待处理内容；可恢复暂停仍可直接交稿。老数据里的 frozen/pause 读时按历史记录处理。
        """
        pause = data.get('pause') or {}
        stop = user_stop_state(data)
        if row.status == 'released':
            category = 'released'
        elif task is not None and task.get('state') == 'received':
            category = 'received'
        elif stop['stopped']:
            category = 'manual_stop'
        elif data.get('frozen') or pause.get('kind'):
            category = 'interrupted'
        elif data.get('waiting_material'):
            category = 'waiting_material'
        elif task is not None and task.get('precheck'):
            category = 'prechecked'
        elif any(item.get('reason_code', '').startswith('world_') or item.get('reason_code') in
                 ('world_snapshot_missing', 'world_version_changed', 'world_legacy_residue')
                 for item in data.get('staging_isolation') or []):
            category = 'world_conflict'
        elif any(item.get('reason_code') in ('author_mismatch', 'dispatch_mismatch', 'not_claimed')
                 for item in data.get('staging_isolation') or []):
            category = 'identity_error'
        else:
            category = 'running'
        label = RECOVERY_CATEGORY_LABELS.get(category, category)
        if category == 'manual_stop':
            label = '已叫停（%s）；需用户明确继续后才恢复推进' % stop['label']
        elif category == 'interrupted':
            label = '可继续（%s）' % PAUSE_LABELS.get(pause.get('kind'), '上次执行被打断')
        return {'category': category, 'label': label}

    def _recovery_view(self, db, row, data, task, payload=None):
        """任务级恢复视图：一次给出身份、绑定、领取、回执、等待原因与下一步。"""
        binding = self._dispatch_binding(data, task, db=db, row=row) if task is not None else None
        status = self._recovery_status(data, task, row)
        inference = self._stage_inference(data)
        pause = data.get('pause') or {}
        stop = user_stop_state(data)
        world = data.get('world')
        snapshot_state = _snapshot_state_of(data)
        snapshot_problems = _snapshot_problems_of(data) if snapshot_state in ('invalid', 'present') else []
        blockers = [item for item in data.get('world_release_blockers') or [] if isinstance(item, dict)]
        reuse = data.get('world_reuse') if isinstance(data.get('world_reuse'), dict) else None
        isolation = [item for item in data.get('staging_isolation') or []
                     if task is None or item.get('task_id') == task.get('id')]
        staged = [item for item in (task or {}).get('staging') or [] if not item.get('superseded')]
        candidates = list({item.get('fingerprint'): item for item in staged if item.get('fingerprint')}.values())
        # 回读与候选查询/确认共用同一校验版本口径：本次显式版本优先，否则按任务记录。
        candidate_view = (self._candidate_view(data, task, row=row, payload=payload)
                          if task is not None else None)
        needs_confirmation = bool(candidate_view and candidate_view.get('needs_author_confirmation'))
        recovery_state = self._recovery_state(data, row, task)
        explicit = (payload or {}).get('task_id') or (payload or {}).get('task_code')
        recovery_summary = self._recovery_summary(data, row, task if explicit else None, db=db)
        receipt = current_receipt(task)
        interrupted = status['category'] == 'interrupted'
        held = [item for item in (task or {}).get('held_submissions') or [] if not item.get('resolved')]
        if status['category'] == 'manual_stop':
            next_action = ('本轮已由用户明确叫停：不再自动推进；需要用户在主对话明确继续（恢复调度）'
                           '后，才能把已保存的待处理稿件转正式收稿。预检可以照常做，迟到的正式交稿'
                           '只会保存为待处理内容')
        elif row.status == 'released':
            next_action = '本轮已放行；如需改稿请走重跑，不要重复提交'
        elif status['category'] == 'received':
            next_action = '已收稿；同稿复用原回执。' + received_action(task)
        elif 'RECEIVED_STORYBOARD_CONFLICT' in (recovery_summary.get('blocked_by') or []):
            next_action = recovery_summary['next_action']
        elif interrupted:
            next_action = '上次执行被打断只影响自动派工；人工交稿不受影响，可直接预检或交稿'
        elif data.get('waiting_material'):
            next_action = '等待补料：' + '；'.join((data['waiting_material'] or {}).get('missing') or [])
        elif needs_confirmation:
            next_action = '存在多份不同的有效候选稿，请原作者确认采用哪一份后交稿'
        elif task is None:
            next_action = '请按任务短码确认要恢复的任务'
        elif not (task.get('claimed_at')):
            next_action = ('任务尚未领取：请司机在原轮次恢复调度并派工；平台也没有认领记录时'
                           '须先由获授权负责人登记接手，不能凭旧记录自动交稿')
        elif blockers:
            next_action = ('仍有 %d 项档案差异未确认：先按预检返回的候选与版本逐项确认沿用，'
                           '确认记录才会放行' % len(blockers))
        elif snapshot_state == 'missing':
            next_action = ('开工快照字段缺失（老轮次）：放行前须由原作者核实身份，'
                           '按当前档案逐项确认沿用并登记版本')
        elif snapshot_state == 'invalid':
            next_action = ('开工快照类型或条目不可用（原值已保留）：放行前须逐项核对当前档案版本并显式采用')
        elif snapshot_state == 'empty':
            next_action = ('本轮开工时资产清单为空（字段存在，按未知处理）；放行前须由原作者'
                           '逐项核对当前档案并显式采用')
        else:
            next_action = '可继续：请按原交付方式交稿，预检通过后才正式收稿'
        receipt_view = self._receipt_view(task) if receipt else None
        return {
            'recovered': True, 'sequence': row.version, 'run_id': row.id, 'run_code': self._run_code(db, row),
            'project_id': row.parent, 'run_status': row.status,
            'stage': inference['stage'] or data.get('production_stage'),
            'stage_source': inference['source'],
            'episode_id': (data.get('request') or {}).get('episode_id'),
            'status': status['category'], 'status_label': status['label'],
            'status_info': status,
            # 运行中 auto_resume_allowed 恒为 false（只表示“暂停后能否自动续跑”），
            # 是否可继续推进看 blocked_by 与 eligibility.advance，不能把前者误读成不可推进。
            'state': recovery_summary.get('state'),
            'paused': row.status == 'paused',
            'blocked_by': recovery_summary.get('blocked_by') or [],
            'blockers': recovery_summary.get('blockers') or [],
            'auto_resume_allowed': recovery_summary.get('auto_resume_allowed'),
            'recovery_state': recovery_state, 'recovery': recovery_summary,
            'waiting': recovery_summary.get('waiting'),
            'lifecycle': recovery_summary.get('lifecycle'),
            'dispatch_delivery': recovery_summary.get('dispatch_delivery'),
            'recovery_situation': recovery_summary.get('recovery_situation'),
            'supervisor': recovery_summary.get('supervisor'),
            'target': recovery_summary.get('target'),
            'notifications': recovery_summary.get('notifications'),
            'recipient': recovery_summary.get('recipient'),
            'eligibility': self._eligibility_view(data, row, task, recovery_summary),
            'error': data.get('error'),
            'error_history': (data.get('error_history') or [])[-10:],
            'members': self._member_list(data),
            'watch': self._watch_for_task(data, task) if explicit else self._watch_view(data),
            'candidate_summary': None if candidate_view is None else {
                'state': candidate_view.get('state'),
                'count': len(candidate_view.get('candidates') or []),
                'candidate_set_version': candidate_view.get('candidate_set_version'),
                'check_version': candidate_view.get('check_version'),
                'check_version_source': candidate_view.get('check_version_source'),
                'needs_author_confirmation': candidate_view.get('needs_author_confirmation'),
                'selected_candidate_code': candidate_view.get('selected_candidate_code'),
                'selection_stale': candidate_view.get('selection_stale'),
                'excluded_count': len(candidate_view.get('excluded') or [])},
            'delivery_candidates': [] if candidate_view is None else candidate_view.get('candidates') or [],
            'candidate_set_version': (candidate_view.get('candidate_set_version')
                                      if candidate_view is not None else None),
            'check_version': (candidate_view.get('check_version')
                              if candidate_view is not None else None),
            'check_version_source': (candidate_view.get('check_version_source')
                                     if candidate_view is not None else None),
            'candidate_excluded': (candidate_view.get('excluded') or []
                                   if candidate_view is not None else []),
            'dispatch_binding': binding,
            'required_delivery': binding['required_delivery'] if binding else None,
            # 本次派工唯一的有效交稿动作：文稿交稿只收本回合完整正文，工具交稿不再收聊天回执。
            'submit_action': self._submit_action(data, task) if task is not None else None,
            'author': binding['author'] if binding else None,
            'task_id': binding['task_id'] if binding else None,
            'task_code': binding['task_code'] if binding else None,
            'delivery_mode': binding['delivery_mode'] if binding else None,
            'task': None if task is None else {
                'task_id': task.get('id'), 'task_code': self._task_code(db, row, task),
                'phase': task.get('phase'), 'name': task.get('name'),
                'state': task.get('state'), 'author': task.get('agent'),
                'claimed': bool(task.get('claimed_at')), 'claimed_at': task.get('claimed_at'),
                'scope': task.get('scope'), 'turn_id': binding.get('turn_id') if binding else None,
                'delivery_mode': self._delivery_type(data, task),
                'waiting_material': task.get('waiting_material'),
                'correction_pending': task.get('correction_pending')},
            'receipt': None if not receipt else {'receipt_id': receipt.get('receipt_id'),
                                                 'task_id': receipt.get('task_id'),
                                                 'phase': receipt.get('phase'),
                                                 'input_revision': receipt.get('input_revision'),
                                                 'delivery': receipt.get('delivery'),
                                                 'check_version': receipt.get('check_version'),
                                                 # 恢复视图与轮次快照用同一对指纹字段，历史回执从任务记录回填。
                                                 'raw_fingerprint': receipt_view['raw_fingerprint'],
                                                 'normalized_fingerprint':
                                                     receipt_view['normalized_fingerprint']},
            'received': status['category'] == 'received',
            'released': row.status == 'released',
            'claimed': bool((task or {}).get('claimed_at')),
            'pause': None if not pause else {'kind': pause.get('kind'),
                                             'label': PAUSE_LABELS.get(pause.get('kind'), '暂停'),
                                             'message': pause.get('message'),
                                             'task_id': pause.get('task_id'),
                                             # 人工中断单独标记，与超时、断线等可恢复暂停区分。
                                             'manual_interrupt': bool(pause.get('manual_interrupt')
                                                                      or stop['stopped']),
                                             'interrupt_class': pause.get('interrupt_class') or (
                                                 'manual' if stop['stopped'] else 'automatic'),
                                             'error_code': self._error_code_for(data, task, pause),
                                             'recovery_scope': pause.get('recovery_scope'),
                                             'blocked_by': pause.get('blocked_by')
                                             or recovery_summary.get('blocked_by') or [],
                                             'retry_count': pause.get('retry_count'),
                                             'receipt_accepted': bool(pause.get('receipt_accepted')),
                                             'last_error': pause.get('last_error')},
            # 人工中断只在用户明确叫停时成立；定时查库不是状态推进方式。
            'interrupt': {'manual': stop['stopped'],
                          'class': ('manual' if stop['stopped'] else
                                    ('automatic' if pause else None)),
                          'kind': pause.get('kind'),
                          'label': pause.get('label') or PAUSE_LABELS.get(pause.get('kind')),
                          'at': pause.get('at')},
            # 最近的派工/收件事件与绑定历史：只给元数据，不含正文，便于解释每次重送。
            'recent_events': (data.get('dispatch_log') or [])[-8:],
            'binding_history': ((task or {}).get('dispatch_binding_history') or [])[-5:],
            'waiting_material': data.get('waiting_material'),
            # 开工快照与当前状况分开：空列表、字段缺失、类型或条目不可用各有自己的状态和原因。
            'world': {'snapshot_assets': len(world) if isinstance(world, list) else 0,
                      'snapshot_state': snapshot_state,
                      'snapshot_empty': snapshot_state == 'empty',
                      'snapshot_missing': snapshot_state in ('missing', 'invalid'),
                      'snapshot_problems': snapshot_problems,
                      'adopted': data.get('adopted'), 'adopted_script': data.get('adopted_script'),
                      'adoptions': data.get('world_adoptions') or [],
                      'reuse_fingerprint': (reuse or {}).get('fingerprint'),
                      'confirmation_id': (reuse or {}).get('confirmation_id'),
                      'confirmed_by': (reuse or {}).get('confirmed_by'),
                      'confirmed_at': (reuse or {}).get('confirmed_at'),
                      'reason': (reuse or {}).get('reason'),
                      'preview_version': (reuse or {}).get('preview_version'),
                      'blockers': blockers,
                      'confirmed': bool(reuse and data.get('world_adoptions'))},
            'takeover_generation': binding['takeover_generation'] if binding else 0,
            'auto_dispatch_allowed': not interrupted and status['category'] != 'manual_stop'
                                    and not data.get('serial_paused'),
            'only_current_node': True,
            # 用户明确叫停与可恢复暂停分开；叫停期间迟到的正式交稿只保存为待处理内容。
            'user_stopped': stop['stopped'],
            'stop': None if not stop['stopped'] else stop,
            'held_submissions': [self._held_view(item) for item in held[:5]],
            'held_pending': len(held),
            # 恢复范围与放行即停标记：只在本次恢复和对应任务内生效，明确恢复全流程时解除。
            'resume_scope': data.get('resume_scope'),
            'release_stop': data.get('release_stop'),
            'needs_author_confirmation': needs_confirmation,
            'candidates': [{'fingerprint': item.get('fingerprint'),
                            'input_revision': item.get('input_revision'),
                            'author': item.get('author'), 'at': item.get('at'),
                            'delivery_mode': item.get('delivery_mode')} for item in candidates],
            'isolated': [self._isolation_view(item) for item in isolation[-5:]],
            'staging': [self._staging_view(item) for item in staged[-5:]],
            **({'stage_conflict': inference['conflict']} if inference['conflict'] else {}),
            'next_action': next_action,
        }

    @staticmethod
    def _staging_view(entry):
        """暂存交稿的对外摘要：正文指纹、输入修订、作者、调度代次、交付方式与状态。"""
        entry = entry or {}
        return {key: entry.get(key) for key in
                ('id', 'task_id', 'fingerprint', 'normalized_fingerprint', 'input_revision',
                 'author', 'takeover_generation', 'dispatch_generation', 'delivery_mode',
                 'delivery_channel', 'check_version', 'resend_reason', 'status', 'at',
                 'superseded', 'retryable', 'reason_code')}

    @staticmethod
    def _held_view(entry):
        """叫停期间待处理交稿的对外摘要；只给指纹与处理状态，不把正文带出轮次。"""
        entry = entry or {}
        return {key: entry.get(key) for key in
                ('id', 'task_id', 'fingerprint', 'input_revision', 'author', 'delivery_mode',
                 'status', 'reason_code', 'at', 'resolved', 'resolved_at', 'receipt_id',
                 'retryable', 'auto_retry_allowed')}

    @staticmethod
    def _receipt_view(task):
        """正式回执的对外视图：补齐原始内容指纹与规范化内容指纹，历史回执从任务记录回填。"""
        task = task or {}
        receipt = task.get('receipt') or {}
        raw = receipt.get('raw_fingerprint') or task.get('fingerprint')
        normalized = (receipt.get('normalized_fingerprint') or task.get('result_fingerprint')
                      or raw)
        view = {**receipt, 'raw_fingerprint': raw, 'normalized_fingerprint': normalized}
        # 收稿当时的恢复与授权范围快照随回执保存；快照回读时附回同一组字段，
        # 保证“收稿当下看到的恢复结论”和“以后查回执看到的结论”一致，且不改变回执正文。
        receipt_views = task.get('receipt_views') if isinstance(task.get('receipt_views'), dict) else {}
        recovery = receipt_views.get(receipt.get('receipt_id'))
        if isinstance(recovery, dict):
            view.update(recovery)
        return view

    def _receipt_with_supervision(self, view, data, row, task, db):
        """收件回执与监督状态分开：原回执字段保留不变，监督生命周期另列。"""
        view = dict(view or {})
        # 回执快照已保存过收件当下的监督与等待结论：原样返回，保证重复回读一致。
        if isinstance(view.get('supervision'), dict):
            return view
        summary = self._recovery_summary(data, row, task, db=db)
        watch = self._watch_view(data)
        eligibility = self._eligibility_view(data, row, task, summary)
        supervision = {
            'separate': True, 'receipt_preserved': True,
            'receipt_id': (view.get('receipt_id')
                           or (task or {}).get('receipt', {}).get('receipt_id')),
            'received': True, 'watch': watch,
            'supervisor': summary.get('supervisor'),
            'lifecycle': summary.get('lifecycle'),
            'waiting': summary.get('waiting'),
            'target': summary.get('target'),
            'notifications': summary.get('notifications'),
            'recipient': summary.get('recipient'),
            'state': summary.get('state'),
            'paused': row.status == 'paused',
            'blocked_by': summary.get('blocked_by') or [],
            'blockers': summary.get('blockers') or [],
            'auto_resume_allowed': summary.get('auto_resume_allowed'),
            'eligibility': eligibility,
            'next_action': summary.get('next_action')}
        view.update({
            'supervision': supervision,
            'lifecycle': summary.get('lifecycle'),
            'waiting': summary.get('waiting'),
            'supervisor': summary.get('supervisor'),
            'target': summary.get('target'),
            'notifications': summary.get('notifications'),
            'recipient': summary.get('recipient'),
            'state': summary.get('state'),
            'paused': row.status == 'paused',
            'blocked_by': summary.get('blocked_by') or [],
            'blockers': summary.get('blockers') or [],
            'auto_resume_allowed': summary.get('auto_resume_allowed'),
            'eligibility': eligibility})
        return view

    def submission_content_verdict(self, data, task, result):
        """核对本次正文是否就是该任务已收的那份：原始内容与规范化内容分别比对，结论客户端可读。

        只做判定不改写：格式不合法的正文按“不同稿”返回，不抛出，避免把已收稿件和旧回执
        一起判死；同一份内容换一种等价写法（例如短序号与完整问题编号）仍按同稿处理。
        已收稿件的原始与规范化指纹同时以 received_* 和 raw_fingerprint/normalized_fingerprint
        两组字段返回，客户端可用后一组与轮次快照回执直接比对。
        """
        task = task or {}
        received_raw = task.get('fingerprint')
        received_normalized = task.get('result_fingerprint') or received_raw
        receipt = task.get('receipt') or {}
        verdict = {'same_content': False, 'content_match': 'different', 'matched_by': None,
                   'submitted_fingerprint': digest(result),
                   'raw_fingerprint': received_raw,
                   'normalized_fingerprint': received_normalized,
                   'submitted_normalized_fingerprint': None,
                   'received_fingerprint': received_raw,
                   'received_normalized_fingerprint': received_normalized,
                   'receipt_id': receipt.get('receipt_id'), 'invalid_content': None,
                   'reason_code': 'CONTENT_MISMATCH',
                   'reason': '本次正文与已收稿件不同'}
        try:
            normalized = self._normalize_result(data, task, result)
        except DramaError as error:
            extra = getattr(error, 'extra', None) or {}
            verdict.update(invalid_content={'code': error.code, 'message': error.message,
                                            'reason_code': extra.get('reason_code')},
                           reason='本次正文不符合提交格式，且不是已收稿件：不能按已收稿通过')
            return verdict
        submitted_normalized = digest(normalized)
        verdict['submitted_normalized_fingerprint'] = submitted_normalized
        if received_normalized and submitted_normalized == received_normalized:
            verdict.update(same_content=True, content_match='same', matched_by='normalized',
                           reason_code=None, reason='本次正文与已收稿件是同一份内容（写法归一后一致）')
        elif received_raw and verdict['submitted_fingerprint'] == received_raw:
            verdict.update(same_content=True, content_match='same', matched_by='raw',
                           reason_code=None, reason='本次正文与已收稿件是同一份内容')
        return verdict

    @staticmethod
    def _content_verdict_extra(verdict):
        """把同稿核对结论展开到接口与错误详情：插件不用自己猜是否同一份稿。"""
        verdict = verdict or {}
        return {'same_content': bool(verdict.get('same_content')),
                'content_match': verdict.get('content_match') or 'different',
                'matched_by': verdict.get('matched_by'),
                'submitted_fingerprint': verdict.get('submitted_fingerprint'),
                'submitted_normalized_fingerprint': verdict.get('submitted_normalized_fingerprint'),
                'received_fingerprint': verdict.get('received_fingerprint'),
                'received_normalized_fingerprint': verdict.get('received_normalized_fingerprint'),
                'raw_fingerprint': verdict.get('raw_fingerprint',
                                               verdict.get('received_fingerprint')),
                'normalized_fingerprint': verdict.get('normalized_fingerprint',
                                                      verdict.get('received_normalized_fingerprint')),
                'content_verdict': verdict}

    def _hold_submission(self, data, task, payload, stop):
        """用户叫停期间收到的正式交稿：按任务保存为待处理内容，等用户明确继续后再处理。

        保存正文本身，但对外摘要只给指纹与处理状态，不把正文带出轮次；同一指纹重复投递
        只保留一条，避免迟到重传堆积。
        """
        result = payload.get('result')
        fingerprint = digest(result)
        entries = task.setdefault('held_submissions', [])
        existing = next((item for item in entries
                         if item.get('fingerprint') == fingerprint and not item.get('resolved')), None)
        if existing is not None:
            existing.update(at=int(time.time()), retry_count=int(existing.get('retry_count') or 0) + 1)
            return existing
        entry = {'id': uuid4().hex, 'task_id': task.get('id'), 'at': int(time.time()),
                 'status': 'pending_user_stop', 'reason_code': 'USER_STOPPED',
                 'fingerprint': fingerprint,
                 'input_revision': (data.get('adopted') or {}).get('revision'),
                 'author': task.get('agent'),
                 'submitted_agent': self._submission_identity(payload),
                 'delivery_mode': self._delivery_type(data, task),
                 'stop': deepcopy(stop), 'result': deepcopy(result),
                 'resolved': False, 'retryable': False, 'auto_retry_allowed': False,
                 'note': '用户已叫停本轮；本次正文只保存为待处理内容，未收稿、未推进、未发布、未触发连写'}
        entries.append(entry)
        task['held_submissions'] = entries[-HELD_SUBMISSION_LIMIT:]
        return entry

    @staticmethod
    def _isolation_view(record):
        """隔离留痕的对外摘要；不包含正文，避免把其他会话资料带出去。"""
        record = record or {}
        return {key: record.get(key) for key in
                ('id', 'task_id', 'reason_code', 'reason_label', 'reason', 'at', 'input_revision',
                 'check_version', 'author', 'takeover_generation', 'delivery_mode', 'fingerprint',
                 'retryable', 'superseded', 'next_action', 'first_error', 'fixable', 'status_note')}

    def _record_isolation(self, data, task, *, reason_code, reason, payload=None, error=None):
        """把身份不符、过期输入、校验失败或已被修订的稿件隔离留痕，不保存正文。"""
        result = (payload or {}).get('result')
        raw_errors = []
        if isinstance(getattr(error, 'extra', None), dict):
            raw_errors = [item for item in (error.extra.get('errors') or [])
                          if isinstance(item, dict)]
        if not raw_errors:
            raw_errors = [item for item in (payload or {}).get('errors') or []
                          if isinstance(item, dict)]
        first = diagnostic_error(next((item for item in raw_errors
                                       if item.get('fixable') is not False),
                                      raw_errors[0] if raw_errors else None))
        fixable = actionable_fields([item for item in raw_errors
                                     if item.get('fixable') is not False])
        record = {
            'id': uuid4().hex, 'at': int(time.time()), 'task_id': (task or {}).get('id'),
            'phase': (task or {}).get('phase'), 'reason_code': reason_code,
            'reason_label': ISOLATION_REASON_CODES.get(reason_code, reason_code), 'reason': reason,
            'input_revision': (data.get('adopted') or {}).get('revision'),
            'check_version': self._check_version(data, payload or {}, task=task),
            'author': (task or {}).get('agent'),
            'submitted_agent': optional_id((payload or {}).get('agent')),
            'dispatch_generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
            'delivery_mode': self._delivery_type(data, task) if task else None,
            'fingerprint': digest(result) if result is not None else None,
            'first_error': first, 'fixable': fixable,
            'status_note': (optional_id((payload or {}).get('status_note')) or '')[:500] or None,
            'retryable': reason_code in RETRYABLE_ISOLATION_CODES,
            'superseded': False,
            'next_action': isolation_next_action(reason_code),
        }
        records = data.get('staging_isolation')
        if not isinstance(records, list):
            records = []
        records.append(record)
        data['staging_isolation'] = records[-ISOLATION_LIMIT:]
        return record

    def _error_isolation(self, error, payload=None):
        """无法落库留痕时的只读隔离摘要：任何拒收都带稳定原因码、一句话原因和下一步。

        轮次或任务定位不到、留痕事务失败时也不能返回空的 isolated，否则现场只看到
        “平台判定不能提交”却无从判断原因。摘要不包含正文和项目资料。
        """
        extra = getattr(error, 'extra', None) or {}
        code = isolation_reason_code(error)
        message = getattr(error, 'message', None) or str(error) or '平台未收稿'
        next_action = extra.get('next_action') or isolation_next_action(code)
        raw_errors = [item for item in extra.get('errors') or [] if isinstance(item, dict)]
        first = diagnostic_error(next((item for item in raw_errors
                                       if item.get('fixable') is not False),
                                      raw_errors[0] if raw_errors else None))
        fixable = actionable_fields([item for item in raw_errors
                                     if item.get('fixable') is not False])
        return {'id': None, 'at': int(time.time()), 'task_id': (payload or {}).get('task_id'),
                'reason_code': code, 'reason_label': ISOLATION_REASON_CODES.get(code, code),
                'reason': message, 'submitted_agent': self._submission_identity(payload),
                'first_error': first, 'fixable': fixable,
                'status_note': (optional_id((payload or {}).get('status_note')) or '')[:500] or None,
                'retryable': code in RETRYABLE_ISOLATION_CODES, 'superseded': code == 'superseded',
                'persisted': False, 'next_action': next_action}

    def _world_release_check(self, db, row, data, task, final, certificate=None):
        """世界放行预检与正式提交共用的只读校验：导入世界校验器即用，缺失回退本地只读检查。

        校验不通过时附带只读差异预览（候选档案、版本、依据、允许操作、下游影响），
        供原作者在放行任务内逐项确认沿用；预览不写库、不占回执。
        """
        validator = world_release_validator()
        if validator is not None:
            # 服务实例由 MCP 入口提供；隔离用例等没有服务实例时传 None，校验器按无服务兜底。
            drama = getattr(self.mcp, 'drama', None)
            try:
                report = validator(drama, db, row, data, final, task=task)
            except TypeError:
                report = validator(drama, db, row, data, final)
            if not isinstance(report, dict):
                raise DramaError('CONFLICT', '世界档案校验器返回结果不可识别', 409)
        else:
            report = self._world_release_fallback(db, row, data, final)
        report.setdefault('errors', [])
        report.setdefault('actions', [])
        report.setdefault('diff', {})
        errors = [item for item in report['errors'] if isinstance(item, dict)]
        if not report.get('valid') and not errors:
            errors = [{'code': 'WORLD_VERSION_CHANGED', 'step': 'snapshot', 'field': None,
                       'location': '世界放行', 'reason': '世界档案校验未通过'}]
        report = {**report, 'errors': errors}
        if not report.get('valid') and validator is not None:
            preview = self._world_reuse_preview(db, row, data, task, final)
            if preview is not None:
                report['preview'] = preview
                report['preview_version'] = preview.get('preview_version')
        return report

    def _world_reuse_preview(self, db, row, data, task, final):
        """只读差异预览的轮次侧入口：与放行校验共用同一次求值，失败时如实返回 None。"""
        preview = getattr(pipeline_world, 'world_asset_reuse_preview', None)
        if not callable(preview):
            return None
        drama = getattr(self.mcp, 'drama', None)
        try:
            result = preview(drama, db, row, data, final, task=task)
        except TypeError:
            try:
                result = preview(drama, db, row, data, final)
            except Exception:  # noqa: BLE001 旧签名或缺失服务时不冒充有预览
                return None
        except Exception:  # noqa: BLE001 预览失败只说明未提供候选，不影响正式校验结论
            return None
        if not isinstance(result, dict):
            return None
        result.setdefault('preview_version', (result.get('diff') or {}).get('input_fingerprint'))
        return result

    def _world_release_fallback(self, db, row, data, final):
        """世界模块校验器缺失时的本地只读回退：只核对快照、沿用字段与重复登记，不写库。"""
        snapshot_state = _snapshot_state_of(data)
        snapshot = [item for item in (data.get('world') if isinstance(data.get('world'), list) else [])
                    if isinstance(item, dict) and item.get('id')]
        records = (final or {}).get('records') if isinstance(final, dict) else None
        assets = (records or {}).get('assets') or []
        errors = []
        if snapshot_state == 'missing':
            errors.append({'code': 'WORLD_SNAPSHOT_MISSING', 'step': 'snapshot', 'field': 'world',
                           'location': '开工资产清单',
                           'reason': '开工快照字段缺失（老轮次），无法核对沿用档案；请重新读取并登记核实过的档案版本'})
        elif snapshot_state == 'invalid':
            errors.append({'code': 'WORLD_SNAPSHOT_INVALID', 'step': 'snapshot', 'field': 'world',
                           'location': '开工资产清单',
                           'reason': '开工快照类型或条目不可用（原值已保留），无法核对沿用档案；'
                                     '请逐项核对当前档案后显式采用'})
        by_id = {item.get('id'): item for item in snapshot if isinstance(item, dict) and item.get('id')}
        seen = set()
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            profile_id = asset.get('profile_id')
            name = asset.get('name')
            if not profile_id:
                continue
            known = by_id.get(profile_id)
            if known is None:
                errors.append({'code': 'WORLD_SNAPSHOT_MISSING', 'step': 'assets', 'field': 'profile_id',
                               'location': name, 'reason': '沿用档案不在本轮开工快照中，请刷新档案后重新确认'})
                continue
            if profile_id in seen:
                errors.append({'code': 'WORLD_ASSET_CONFLICT', 'step': 'assets', 'field': 'profile_id',
                               'location': name, 'reason': '同一档案在本稿中重复登记'})
                continue
            seen.add(profile_id)
            if asset.get('initial_state'):
                errors.append({'code': 'WORLD_LEGACY_FIELD_RESIDUE', 'step': 'assets',
                               'field': 'initial_state', 'location': name,
                               'reason': '沿用已有档案不得再写新建初始状态'})
            description = asset.get('description')
            if (isinstance(description, str) and description.strip()
                    and isinstance(known.get('description'), str)
                    and description.strip() != known['description'].strip()):
                errors.append({'code': 'WORLD_LEGACY_FIELD_RESIDUE', 'step': 'assets',
                               'field': 'description', 'location': name,
                               'reason': '沿用档案须保留公用说明，不能改写'})
        diff = {'snapshot_version': digest(snapshot) if snapshot else '',
                'candidate_version': digest(records) if records else '',
                'input_fingerprint': self._world_input_fingerprint(data, final),
                'conflicts': [], 'missing_snapshot': snapshot_state in ('missing', 'invalid'),
                'snapshot_state': snapshot_state, 'snapshot_empty': snapshot_state == 'empty',
                'snapshot_problems': _snapshot_problems_of(data)
                if snapshot_state in ('present', 'invalid') else [],
                'snapshot': [{'profile_id': item.get('id'), 'name': item.get('name'),
                              'type': item.get('type'), 'version': item.get('version')}
                             for item in snapshot if isinstance(item, dict)],
                'candidate': [{'name': item.get('name'), 'type': item.get('type'),
                               'profile_id': item.get('profile_id')}
                              for item in assets if isinstance(item, dict)]}
        actions = [{'code': 'REUSE_CURRENT', 'reason': '核实身份后显式采用当前档案'},
                   {'code': 'REFRESH_SNAPSHOT', 'reason': '刷新开工资产清单版本'},
                   {'code': 'REMOVE_STALE_FIELDS', 'reason': '沿用档案去掉新建初始状态'},
                   {'code': 'MANUAL_REVIEW', 'reason': '同名、类型或资料冲突交人工判断'}]
        return {'valid': not errors, 'errors': errors, 'diff': diff, 'actions': actions}

    def _world_input_fingerprint(self, data, final):
        """世界放行的输入指纹：预检令牌与正式提交的事务内重查共用同一计算。"""
        adopted = data.get('adopted') or {}
        script = data.get('adopted_script') or {}
        snapshot = data.get('world') or []
        records = (final or {}).get('records') if isinstance(final, dict) else None
        return digest({'adopted': [adopted.get('document_id'), adopted.get('revision')],
                       'adopted_script': [script.get('document_id'), script.get('revision')],
                       'snapshot': [[item.get('id'), item.get('version'), item.get('description')]
                                    for item in snapshot if isinstance(item, dict)],
                       'candidate': records})

    def _raise_world_report(self, report):
        """世界档案校验不通过时按首条错误码拒绝，并带回全部同类错项、差异和可处理方式。"""
        if report.get('valid'):
            return report
        errors = report.get('errors') or []
        first = errors[0] if errors and isinstance(errors[0], dict) else {}
        code = first.get('code') if first.get('code') in WORLD_RELEASE_CODES else 'WORLD_VERSION_CHANGED'
        isolation = {'WORLD_SNAPSHOT_MISSING': 'world_snapshot_missing',
                     'WORLD_SNAPSHOT_INVALID': 'world_snapshot_invalid',
                     'WORLD_VERSION_CHANGED': 'world_version_changed',
                     'WORLD_LEGACY_FIELD_RESIDUE': 'world_legacy_residue'}.get(code, 'validation_failed')
        extra = {'reason_code': code, 'errors': errors,
                 'diff': report.get('diff') or {}, 'actions': report.get('actions') or [],
                 'next_action': isolation_next_action(isolation)}
        if isinstance(report.get('preview'), dict):
            # 放行前确认用：候选档案、版本、依据、允许操作与下游影响；只读，不写库。
            extra['preview'] = report['preview']
            extra['preview_version'] = report.get('preview_version') or report['preview'].get('preview_version')
            extra['blockers'] = report['preview'].get('blockers') or []
            extra['reuse_preview'] = report['preview']
        raise DramaError(code, first.get('reason') or '世界档案校验未通过', 409, extra=extra)

    @staticmethod
    def _review_slot_eligible(task):
        interruption = task.get('interruption') or {}
        return (task.get('phase') in REVIEW_PHASES and task.get('state') in ACTIVE_TASKS
                and interruption.get('state') != 'needs_attention'
                and (interruption.get('state') != 'retry_wait'
                     or (interruption.get('retry_at') or 0) <= time.time()))

    @staticmethod
    def _review_claim_wait(data, task):
        """排进队列不是占到执行权；手动领取也须遵守同一审核员一次只审一项。"""
        if not task or task.get('phase') not in REVIEW_PHASES or task.get('state') not in ACTIVE_TASKS:
            return None
        if not task.get('agent'):
            return '等待平台按审核容量分配独立审核员'
        if task.get('claimed_at'):
            return None
        earlier = True
        for item in data.get('tasks') or []:
            if item.get('id') == task.get('id'):
                earlier = False
            elif (item.get('phase') in REVIEW_PHASES and item.get('agent') == task['agent']
                  and item.get('state') in ACTIVE_TASKS and not item.get('interruption')
                  and (earlier or item.get('claimed_at') or item.get('state') == 'running')):
                return '同一审核员须先完成当前审核，再按队列领取下一项'
        return None

    def _review_stats(self, db, data=None):
        """一次统计所有运行中轮次的审核名额：并行审核员总数与未分配的审核任务数。"""
        stats = {'waiting_reviews': 0, 'active_reviewers': 0,
                 'reviewer_limit': self.definition['review']['concurrent_reviewers']}
        reviewers, claimed, started = set(), set(), set()
        # B3：先只取编号和创建时间排序，再按主键分批取整行；审核容量仍按全部有效轮次统一计算。
        snapshots = ([row.data for row in load_ordered(
            db, select(Entity.id).where(Entity.kind == RUN_KIND, Entity.status == 'running')
            .order_by(Entity.created, Entity.id))]
            if db is not None else [data or {}])
        for snapshot in snapshots:
            for task in (snapshot or {}).get('tasks') or []:
                if not self._review_slot_eligible(task):
                    continue
                if task.get('agent'):
                    reviewers.add(task['agent'])
                    if task.get('claimed_at'):
                        claimed.add(task['agent'])
                        if self._author_evidence(snapshot, task).get('author_started_at'):
                            started.add(task['agent'])
                elif task.get('state') == 'ready':
                    stats['waiting_reviews'] += 1
        stats.update(active_reviewers=len(reviewers), reserved_reviewers=len(reviewers),
                     claimed_reviewers=len(claimed), started_reviewers=len(started),
                     reviewer_count_note='全局预留名额不等于已开工人数；已开工只代表本次派工收到启动证据')
        return stats

    def _queue_view(self, db, data):
        stats = self._review_stats(db, data)
        stats['reviewer_capacity'] = (data.get('policy') or {}).get('reviewer_capacity')
        return stats

    def _timeline(self, data, row=None, db=None):
        """任务时间线：只保留精简的派工、领取和收稿时间，缺省字段省略。"""
        timeline = []
        effective = effective_task_settings(data)
        for task in (data or {}).get('tasks') or []:
            if task.get('state') not in ACTIVE_TASKS | {'received'}:
                continue
            item = {'task_id': task.get('id'), 'phase': task.get('phase'), 'state': task.get('state'),
                    'agent': task.get('agent')}
            if task.get('waiting_material'):
                item['waiting_material'] = task['waiting_material']
            if task.get('correction_pending'):
                item['correction_pending'] = task['correction_pending']
            if row is not None:
                item['code'] = self._task_code(db, row, task)
            # 派工记录：可查看发起设置、实际设置、授权来源、范围、执行时间和核对结果。
            item['dispatch_settings'] = self._dispatch_settings(data, task, effective)
            # 派工绑定：司机、原作者、调度者、任务短码、接管代次与领取状态随任务可查。
            item['dispatch_binding'] = self._dispatch_binding(data, task, db=db, row=row) \
                if row is not None else None
            item.update({key: task[key] for key in ('assigned_at', 'claimed_at', 'received_at') if key in task})
            timeline.append(item)
        return timeline

    @classmethod
    def _stage_inference(cls, data):
        """按步骤与任务推断轮次阶段：两者一致才正常推断，冲突时停止并按事实报告。

        单阶段世界整理轮次没有 production_stage 属于正常情况，按步骤里的物理世界审核
        推断；步骤和任务指向不同阶段时返回冲突原因，不按默认导演流程继续。
        """
        data = data or {}
        stage = data.get('production_stage')
        if stage in cls.CONSOLE_STAGE_ORDER:
            return {'stage': stage, 'source': 'production_stage', 'conflict': None}
        steps = data.get('steps') if isinstance(data.get('steps'), dict) else {}
        tasks = [item for item in data.get('tasks') or [] if isinstance(item, dict)]
        phases = [str(item.get('phase')) for item in tasks if item.get('phase')]
        from_steps = 'world' if 'world_review' in steps else ('director' if steps else None)
        from_tasks = None
        if phases:
            world_phases = [phase for phase in phases if phase.startswith('world')]
            if len(world_phases) == len(phases):
                from_tasks = 'world'
            elif not world_phases:
                from_tasks = 'director'
            else:
                from_tasks = 'mixed'
        if from_steps and from_tasks and from_steps != from_tasks:
            return {'stage': None, 'source': 'conflict',
                    'conflict': {'steps': sorted(steps), 'tasks': phases,
                                 'reason': '本轮的步骤与任务指向不同阶段，无法判断应走世界整理还是导演流程；'
                                           '请核对派工记录后恢复，不要按默认流程继续'}}
        stage = from_steps or from_tasks
        return {'stage': stage, 'source': ('steps' if from_steps else
                                           ('tasks' if from_tasks else 'unknown')),
                'conflict': None}

    # ------------------------------------------------ 恢复事件、候选与诊断（P0-1/P0-3/P1）
    def _runtime(self, data):
        """恢复运行态：是否已恢复、监督是否建立、下一任务是否已领取及各自代次。"""
        runtime = data.get('recovery_runtime')
        if not isinstance(runtime, dict):
            runtime = {}
            data['recovery_runtime'] = runtime
        return runtime

    def _current_watch(self, data):
        """当前生效的单监督记录；接管、管理员重建或显式退出后不再生效。"""
        watch = data.get('dispatch_watch')
        if not isinstance(watch, dict) or not watch.get('active'):
            return None
        if watch.get('state') not in ('watching', 'established'):
            return None
        return watch

    @staticmethod
    def _watch_view(data):
        watch = data.get('dispatch_watch') if isinstance(data.get('dispatch_watch'), dict) else {}
        active = bool(watch.get('active') and watch.get('state') in ('watching', 'established'))
        last_exit = None if active else DirectorRuns._last_supervisor_exit(data)
        exit_reason = watch.get('exit_reason') or (last_exit or {}).get('exit_reason')
        return {'active': active,
                'supervisor_id': watch.get('supervisor_id'),
                'generation': int(watch.get('generation') or 0),
                'supervisor_generation': int(watch.get('generation') or 0),
                'state': watch.get('state'),
                'takeover_generation': watch.get('takeover_generation'),
                'established_at': watch.get('established_at'),
                'exited_at': watch.get('exited_at') or (last_exit or {}).get('exited_at'),
                'exit_reason': exit_reason,
                'exit_reason_label': (SUPERVISOR_EXIT_REASONS.get(exit_reason)
                                      if exit_reason else None),
                'exit_source': watch.get('exit_source') or (last_exit or {}).get('exit_source'),
                'interrupted': bool(watch.get('interrupted') or (last_exit or {}).get('interrupted')),
                'last_confirmed_sequence': watch.get('last_confirmed_sequence',
                                                     (last_exit or {}).get('last_confirmed_sequence')),
                'last_seen_at': watch.get('last_seen_at') or watch.get('at'),
                'host_sender': watch.get('host_sender') or (last_exit or {}).get('host_sender'),
                'reported_by': watch.get('reported_by') or (last_exit or {}).get('reported_by'),
                'author_started': watch.get('author_started'),
                'author_started_at': watch.get('author_started_at'),
                'author_started_source': watch.get('author_started_source'),
                'author_session': watch.get('author_session'),
                'dispatch_delivery': deepcopy(watch.get('dispatch_delivery')
                                              if isinstance(watch.get('dispatch_delivery'), dict)
                                              else (data.get('dispatch_delivery')
                                                    if isinstance(data.get('dispatch_delivery'), dict)
                                                    else None)),
                'superseded_by': watch.get('superseded_by'),
                'superseded_previous': watch.get('superseded_previous'),
                'last_exit': last_exit}

    @staticmethod
    def _supervisor_exit_reason(value):
        """把宿主上报的退出原因归一为稳定原因码；无法识别时按未知处理，不猜正常结束。"""
        text = optional_id(value)
        if not text:
            return 'unknown'
        key = text.strip().lower().replace('-', '_').replace(' ', '_')
        return SUPERVISOR_EXIT_REASON_ALIASES.get(key) or SUPERVISOR_EXIT_REASON_ALIASES.get(text) \
            or 'unknown'

    @staticmethod
    def _supervisor_exits(data):
        exits = data.get('supervisor_exits') if isinstance(data.get('supervisor_exits'), list) else []
        return [item for item in exits if isinstance(item, dict)]

    @staticmethod
    def _last_supervisor_exit(data):
        """最近一次监督退出记录：当前监督已退出时取当前记录，否则取历史末条。"""
        watch = data.get('dispatch_watch') if isinstance(data.get('dispatch_watch'), dict) else {}
        if watch and watch.get('exited_at') and not watch.get('active'):
            return DirectorRuns._exit_record_from_watch(watch)
        exits = DirectorRuns._supervisor_exits(data)
        return dict(exits[-1]) if exits else None

    @staticmethod
    def _exit_record_from_watch(watch):
        watch = watch or {}
        reason = watch.get('exit_reason') or 'unknown'
        return {'known': True, 'supervisor_id': watch.get('supervisor_id'),
                'generation': int(watch.get('generation') or 0),
                'exited_at': watch.get('exited_at'), 'at': watch.get('exited_at'),
                'exit_reason': reason, 'exit_reason_label': SUPERVISOR_EXIT_REASONS.get(reason, '未知'),
                'last_confirmed_sequence': watch.get('last_confirmed_sequence'),
                'interrupted': bool(watch.get('interrupted')),
                'exit_source': watch.get('exit_source'), 'source': watch.get('exit_source'),
                'reported_by': watch.get('reported_by'), 'host_sender': watch.get('host_sender'),
                'superseded_by': watch.get('superseded_by')}

    def _refresh_supervisor_activity(self, data, payload, now=None):
        """同一监督再次登记/领取时刷新最近活动；旧代次不能借刷新复活。"""
        watch = self._current_watch(data)
        supervisor_id = optional_id((payload or {}).get('supervisor_id'))
        if watch is None or supervisor_id is None or watch.get('supervisor_id') != supervisor_id:
            return watch
        supplied = (payload or {}).get('supervisor_generation')
        if type(supplied) is int and supplied != int(watch.get('generation') or 0):
            return watch
        watch['last_seen_at'] = int(now or time.time())
        sequence = (payload or {}).get('last_confirmed_sequence',
                                       (payload or {}).get('after_sequence'))
        if type(sequence) is int and sequence >= 0:
            watch['last_confirmed_sequence'] = sequence
        host_sender = optional_id((payload or {}).get('host_sender')
                                  or (payload or {}).get('host_root_id'))
        if host_sender:
            watch['host_sender'] = host_sender
        return watch

    def _record_supervisor_exit(self, data, watch, *, reason, at=None, source='reported',
                                reported_by=None, last_confirmed_sequence=None,
                                superseded_by=None, interrupted=None):
        """登记监督退出：只改监督生命周期，不改变轮次状态，也不把宿主停止写成平台停机。"""
        if watch is None:
            return None
        now = int(at or time.time())
        canonical = self._supervisor_exit_reason(reason)
        interrupted = (canonical in ('owner_released', 'host_restart', 'unknown')
                       if interrupted is None else bool(interrupted))
        record = {'supervisor_id': watch.get('supervisor_id'),
                  'generation': int(watch.get('generation') or 0),
                  'at': now, 'exited_at': now, 'exit_reason': canonical,
                  'exit_reason_label': SUPERVISOR_EXIT_REASONS.get(canonical, '未知'),
                  'last_confirmed_sequence': (last_confirmed_sequence
                                              if last_confirmed_sequence is not None
                                              else watch.get('last_confirmed_sequence')),
                  'interrupted': interrupted, 'exit_source': source, 'source': source,
                  'reported_by': reported_by, 'host_sender': watch.get('host_sender'),
                  'superseded_by': superseded_by}
        watch.update(active=False, state='exited', exited_at=now, exit_reason=canonical,
                     exit_reason_label=record['exit_reason_label'], exit_source=source,
                     interrupted=interrupted, reported_by=reported_by,
                     last_confirmed_sequence=record['last_confirmed_sequence'])
        if superseded_by:
            watch['superseded_by'] = superseded_by
        watch.setdefault('last_seen_at', watch.get('at'))
        runtime = self._runtime(data)
        runtime['supervisor_state'] = 'exited'
        runtime['supervisor_exit'] = record
        runtime['at'] = now
        if source.startswith('detected'):
            runtime['trigger'] = 'supervisor_interrupted'
        exits = self._supervisor_exits(data)
        exits = [item for item in exits
                 if not (int(item.get('generation') or 0) == record['generation']
                         and item.get('exited_at') == record['exited_at']
                         and item.get('exit_reason') == record['exit_reason'])]
        data['supervisor_exits'] = (exits + [record])[-SUPERVISOR_HISTORY_LIMIT:]
        return record

    def _recovery_flags(self, data, row, task=None):
        """轮次已恢复、监督已建立、下一任务已领取是三个独立事实，不能互相代替。"""
        runtime = self._runtime(data)
        tasks = data.get('tasks') or []
        watch = self._current_watch(data)
        # “下一任务”指当前已受理/已收稿任务之后的下一批：首个任务被受理不等于下一批已领取；
        # 若前面已有收稿任务，则其后第一个活动任务就是下一任务。避免把首任务领取误报成下一批。
        # 并发交稿不一定按派发顺序；后发先收不能遮住更早的未完任务。
        active = [item for item in tasks if item.get('state') in ACTIVE_TASKS]
        offset = 0 if any(item.get('state') == 'received' for item in tasks) else 1
        next_task = active[offset] if len(active) > offset else None
        next_claimed = bool(next_task is not None
                            and next_task.get('state') == 'running'
                            and next_task.get('claimed_at'))
        run_resumed = bool(row is not None and row.status == 'running'
                           and int(runtime.get('resume_generation') or 0) > 0
                           and runtime.get('run_resumed') is not False)
        supervisor_established = bool(
            watch and watch.get('state') == 'established'
            and int(watch.get('generation') or 0)
            == int(runtime.get('supervisor_generation') or watch.get('generation') or 0))
        return {'run_resumed': run_resumed,
                'supervisor_established': supervisor_established,
                'next_task_claimed': next_claimed,
                'resume_generation': int(runtime.get('resume_generation') or 0),
                'supervisor_generation': int(runtime.get('supervisor_generation') or 0),
                'next_task': next_task, 'watch': watch}

    def _error_code_for(self, data, task=None, pause=None):
        """当前暂停的错误码：失败时显式登记优先，其次未解决历史里的最近一条。"""
        pause = pause if isinstance(pause, dict) else (data.get('pause') or {})
        task = task if isinstance(task, dict) else next(
            (item for item in data.get('tasks') or [] if item.get('id') == pause.get('task_id')), None)
        code = optional_id(pause.get('error_code')) or optional_id((task or {}).get('error_code'))
        if code:
            return code
        for item in reversed(data.get('error_history') or []):
            if item.get('resolved_at'):
                continue
            if task is not None and item.get('task_id') not in (None, task.get('id')):
                continue
            if optional_id(item.get('error_code')):
                return optional_id(item.get('error_code'))
        return None

    def _recovery_scope_value(self, data, pause=None):
        """本次恢复范围：失败时登记的恢复范围优先，其次沿用既有范围；默认全流程。"""
        pause = pause if isinstance(pause, dict) else (data.get('pause') or {})
        declared = pause.get('recovery_scope')
        if isinstance(declared, dict) and declared.get('scope') in ('current_node', 'resubmit_only', 'full'):
            return declared.get('scope'), declared
        if declared in ('current_node', 'resubmit_only', 'full'):
            return declared, {'scope': declared}
        existing = data.get('resume_scope') if isinstance(data.get('resume_scope'), dict) else {}
        if existing.get('scope') == 'current_node':
            return 'current_node', existing
        return 'full', existing or {'scope': 'full'}

    def _advance_limits(self, data, scope=None):
        """原授权范围对继续推进的限制：放行即停、只恢复当前节点和仅补交都不能自动越过。"""
        if scope is None:
            scope, _ = self._recovery_scope_value(data)
        release_stop = data.get('release_stop') if isinstance(data.get('release_stop'), dict) else {}
        limits = []
        conflict = _storyboard_history_problem(data)
        if conflict:
            limits.append(('RECEIVED_STORYBOARD_CONFLICT', conflict))
        if release_stop.get('requested_stop') or scope == 'current_node':
            limits.append(('RELEASE_STOP',
                           '已设置放行即停或只恢复当前节点，收稿后不自动推进下游；'
                           '需用户明确恢复全流程后才能继续'))
        if scope == 'resubmit_only':
            limits.append(('RESUBMIT_ONLY', '本轮仅接受补交，收稿后不自动推进'))
        return limits

    def _auto_resume_decision(self, data, row, resolved_task=None):
        """正式收稿后能否自动续跑：只对可恢复暂停、且全部阻塞已解除时放行。

        人工叫停、待补料、权限拒绝、反复失败达上限、仅补交、放行即停和其他任务未解除的
        错误都保持暂停，交稿照收但不自动推进，须由调度者明确续跑。
        """
        pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
        scope, scope_record = self._recovery_scope_value(data, pause)
        resolved_id = (resolved_task or {}).get('id')
        blockers = []
        details = []
        if row.status != 'paused':
            return {'paused': False, 'allowed': False, 'blocked_by': [], 'blockers': [],
                    'scope': scope, 'scope_record': scope_record, 'retry_count': 0,
                    'pause_task_id': pause.get('task_id'), 'release_stop': False}
        stop = user_stop_state(data)
        if stop.get('stopped'):
            blockers.append('USER_STOPPED')
            details.append({'code': 'USER_STOPPED', 'message': '本轮已由用户明确叫停，须用户明确继续'})
        if data.get('waiting_material') or any(
                item.get('waiting_material') for item in data.get('tasks') or []):
            blockers.append('WAITING_MATERIAL')
            details.append({'code': 'WAITING_MATERIAL', 'message': '仍有资料待补领，补交后也不自动续跑'})
        pause_task_id = pause.get('task_id')
        if pause_task_id and resolved_id and pause_task_id != resolved_id:
            paused = next((item for item in data.get('tasks') or []
                           if item.get('id') == pause_task_id), None)
            if paused is None or paused.get('state') in ACTIVE_TASKS:
                blockers.append('OTHER_BLOCKERS')
                details.append({'code': 'OTHER_BLOCKERS', 'task_id': pause_task_id,
                                'message': '暂停不是当前收稿任务造成的，其他任务仍待处理'})
        for item in data.get('tasks') or []:
            if resolved_id and item.get('id') == resolved_id:
                continue
            if item.get('state') in ACTIVE_TASKS and item.get('error'):
                blockers.append('OTHER_BLOCKERS')
                details.append({'code': 'OTHER_BLOCKERS', 'task_id': item.get('id'),
                                'message': '其他任务仍有未解除的错误'})
        error_code = self._error_code_for(data, resolved_task, pause)
        retry_count = int(pause.get('retry_count') or 0)
        history = data.get('error_history') or []
        unresolved = [item for item in history if not item.get('resolved_at')
                      and item.get('task_id') in (None, pause_task_id or resolved_id)]
        retry_count = max(retry_count, len(unresolved))
        permission = bool(pause.get('permission_denied')
                          or pause.get('source') == 'permission'
                          or error_code in PERMISSION_FAILURE_CODES)
        if permission:
            blockers.append('PERMISSION_DENIED')
            details.append({'code': 'PERMISSION_DENIED', 'error_code': error_code,
                            'message': '授权或身份不符，不能自动重试，须调度者核对后明确续跑'})
        if retry_count >= AUTO_RESUME_RETRY_LIMIT:
            blockers.append('RETRY_LIMIT_REACHED')
            details.append({'code': 'RETRY_LIMIT_REACHED', 'retry_count': retry_count,
                            'message': '同一任务反复失败已达上限，须人工处理后明确续跑'})
        release_stop = data.get('release_stop') if isinstance(data.get('release_stop'), dict) else {}
        has_release_stop = bool(release_stop.get('requested_stop'))
        for code, message in self._advance_limits(data, scope):
            blockers.append(code)
            details.append({'code': code, 'message': message})
        deduped = []
        for code in blockers:
            if code not in deduped:
                deduped.append(code)
        return {'paused': True, 'allowed': not deduped, 'blocked_by': deduped,
                'blockers': details, 'scope': scope, 'scope_record': scope_record,
                'retry_count': retry_count, 'pause_task_id': pause_task_id,
                'release_stop': has_release_stop, 'permission_denied': permission,
                'error_code': error_code}

    def _recovery_state(self, data, row, task=None):
        """恢复状态三段：轮次是否已续跑、监督是否建立、下一任务是否领取。"""
        flags = self._recovery_flags(data, row, task)
        return {'run_resumed': flags['run_resumed'],
                'supervisor_established': flags['supervisor_established'],
                'next_task_claimed': flags['next_task_claimed'],
                'resume_generation': flags['resume_generation'],
                'supervisor_generation': flags['supervisor_generation']}

    def _recovery_summary(self, data, row, task=None, db=None):
        """恢复与推进口径：自动续跑是否允许、被什么阻塞、恢复范围、下一步与负责角色。"""
        flags = self._recovery_flags(data, row, task)
        runtime = self._runtime(data)
        watch = self._current_watch(data)
        pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
        decision = self._auto_resume_decision(data, row, task)
        scope, scope_record = self._recovery_scope_value(data, pause)
        resume_scope = data.get('resume_scope') if isinstance(data.get('resume_scope'), dict) else None
        blocked_by = decision.get('blocked_by') or []
        blockers = list(decision.get('blockers') or [])
        if row.status == 'running':
            # 运行中也如实展示原授权范围限制，避免把“可收稿”误当成“可继续推进”。
            limit_items = self._advance_limits(data, scope)
            blocked_by = [code for code, _ in limit_items]
            blockers = [{'code': code, 'message': message} for code, message in limit_items]
        if row.status == 'paused' and not blocked_by and decision.get('allowed'):
            blockers = []
        error = data.get('error')
        pause_error = pause.get('message') if pause else None
        current_error = error or pause_error
        # 下一任务以实际任务记录为准：已领取但仍在进行中时不再催领取。
        next_task = flags.get('next_task')
        next_task_view = None if next_task is None else {
            'task_id': next_task.get('id'), 'task_code': self._task_code(db, row, next_task) if db is not None else next_task.get('code'),
            'phase': next_task.get('phase'), 'name': next_task.get('name'),
            'agent': next_task.get('agent'), 'state': next_task.get('state'),
            'claimed': bool(next_task.get('claimed_at'))}
        last_receipt = None
        item = self._last_received_task(data)
        if item:
            receipt = item['receipt']
            last_receipt = {'receipt_id': receipt.get('receipt_id'), 'task_id': item.get('id'),
                            'task_code': self._task_code(db, row, item) if db is not None else item.get('code'),
                            'agent': receipt.get('agent') or item.get('agent'),
                            'at': receipt.get('at')}
        next_action = None
        if row.status == 'released':
            next_action = '本轮已放行；如需改稿请走重跑'
        elif user_stop_state(data).get('stopped'):
            next_action = '用户已叫停：须由用户明确继续后才恢复推进'
        elif 'RECEIVED_STORYBOARD_CONFLICT' in blocked_by:
            next_action = next((item['message'] for item in blockers
                                if item.get('code') == 'RECEIVED_STORYBOARD_CONFLICT'),
                               '已收分镜互相冲突，请先核对历史批次和重跑影响')
        elif row.status == 'paused':
            if blocked_by:
                labels = {'USER_STOPPED': '用户叫停', 'WAITING_MATERIAL': '等待补料',
                          'RETRY_LIMIT_REACHED': '反复失败达上限', 'PERMISSION_DENIED': '权限或身份不符',
                          'RESUBMIT_ONLY': '仅接受补交', 'RELEASE_STOP': '放行即停',
                          'OTHER_BLOCKERS': '其他任务未解除'}
                next_action = '仍暂停，未自动续跑：' + '、'.join(labels.get(code, code) for code in blocked_by)
            else:
                next_action = '可自动续跑：请调度者恢复派工并领取下一任务'
        elif blocked_by:
            labels = {'RESUBMIT_ONLY': '仅接受补交', 'RELEASE_STOP': '放行即停或只恢复当前节点'}
            next_action = ('受原授权范围限制，未自动推进：'
                           + '、'.join(labels.get(code, code) for code in blocked_by))
        elif flags['next_task_claimed']:
            next_action = '下一任务已领取；等待按当前绑定交稿'
        elif review_wait := self._review_claim_wait(data, next_task):
            next_action = review_wait
        elif next_task is not None:
            next_action = '轮次已恢复，下一任务尚未领取；请调度者按当前绑定领取'
        elif flags['supervisor_established']:
            next_action = '监督已建立；等待调度者核对任务与交稿'
        else:
            next_action = '等待调度者恢复派工并领取任务'
        responsible = {'dispatcher': self._current_dispatcher(data, data.get('conversation')),
                       'author': (task or next_task or {}).get('agent') if (task or next_task) else None,
                       'supervisor': watch.get('supervisor_id') if watch else None}
        waiting = self._waiting_view(data, row, task, db=db)
        if (waiting.get('state') in ('waiting_host', 'no_executor')
                and not blocked_by and not user_stop_state(data).get('stopped')
                and row.status not in ('paused', 'released')):
            next_action = waiting.get('next_action') or next_action
        lifecycle = self._lifecycle_view(data, row, task, db=db)
        situation = waiting.get('recovery_situation') or lifecycle.get('recovery_situation')
        current = self._current_dispatcher(data, data.get('conversation'))
        return {'state': ('paused' if row.status == 'paused' else
                          ('resumed' if flags['run_resumed'] else
                           ('ready' if next_task is not None else 'idle'))),
                'run_resumed': flags['run_resumed'],
                'supervisor_established': flags['supervisor_established'],
                'next_task_claimed': flags['next_task_claimed'],
                'auto_resume_allowed': bool(decision.get('allowed')),
                'blocked_by': blocked_by,
                'blockers': blockers,
                'scope': scope,
                'scope_record': scope_record,
                'resume_scope': resume_scope,
                'release_stop': data.get('release_stop'),
                'trigger': runtime.get('trigger'),
                'resume_generation': flags['resume_generation'],
                'supervisor_generation': flags['supervisor_generation'],
                'last_receipt': last_receipt,
                'next_task': next_task_view,
                'target': self._target_view(data, row, task, db=db),
                'responsible': responsible,
                'error': current_error,
                'error_code': self._error_code_for(data, task, pause),
                'waiting_material': data.get('waiting_material'),
                'waiting': waiting,
                'dispatch_delivery': waiting.get('dispatch_delivery'),
                'recovery_situation': situation,
                'supervisor': self._supervisor_view(data),
                'lifecycle': lifecycle,
                'notifications': self._notifications_summary(data, current),
                'recipient': current,
                'notices': (data.get('recovery_notices') or [])[-5:],
                'cursor': data.get('recovery_cursor'),
                'next_action': next_action,
                'at': runtime.get('at')}

    def _member_list(self, data):
        """轮次成员与角色：真实会话标识与展示名分开，历史作者保留但不再获得新权限。"""
        data = data or {}
        members, seen = [], {}

        def add(agent, role, display_name=None, at=None, source=None):
            agent = optional_id(agent)
            if not agent:
                return
            if agent in seen:
                item = seen[agent]
                if role not in item['roles']:
                    item['roles'].append(role)
                if display_name and not item.get('display_name'):
                    item['display_name'] = display_name
                return
            item = {'agent': agent, 'role': role, 'roles': [role],
                    'display_name': optional_id(display_name), 'at': at, 'source': source}
            seen[agent] = item
            members.append(item)

        add(data.get('conversation'), 'owner', source='run')
        owner = data.get('dispatch_owner') if isinstance(data.get('dispatch_owner'), dict) else {}
        add(owner.get('agent_id'), 'dispatcher', display_name=owner.get('display_name'),
            at=owner.get('at'), source='dispatch_owner')
        for item in data.get('tasks') or []:
            add(item.get('agent'), 'writer', source='task')
            add(item.get('original_agent'), 'original_writer', source='task')
            add(item.get('claim_agent'), 'claimant', source='task')
            for change in item.get('writer_changes') or []:
                add(change.get('from'), 'previous_writer', display_name=change.get('from_display_name'),
                    at=change.get('at'), source='writer_change')
                add(change.get('to'), 'writer', display_name=change.get('to_display_name'),
                    at=change.get('at'), source='writer_change')
                add(change.get('by'), 'dispatcher', at=change.get('at'), source='writer_change')
            receipt = item.get('receipt')
            if receipt:
                add(receipt.get('submitted_by') or receipt.get('agent'), 'submitter',
                    source='receipt')
        for role, agent in (data.get('agents') or {}).items():
            role_text = 'reviewer' if str(role).startswith('review') else 'role:%s' % role
            add(agent, role_text, source='agents')
        for explicit in data.get('members') or []:
            if isinstance(explicit, dict):
                add(explicit.get('agent') or explicit.get('agent_id'),
                    explicit.get('role') or 'member',
                    display_name=explicit.get('display_name'), at=explicit.get('at'),
                    source=explicit.get('source') or 'member')
        return members

    def _remember_failure(self, data, task, message, *, payload=None, source='supervisor',
                          db=None, row=None):
        """登记一次失败：保留历史错误、首个可修项与可修字段，当前错误另行清空。"""
        payload = payload or {}
        now = int(time.time())
        errors = [dict(item) for item in payload.get('errors') or [] if isinstance(item, dict)]
        first = diagnostic_error(next((item for item in errors if item.get('fixable') is not False),
                                      errors[0] if errors else None))
        fixable = payload.get('fixable')
        if not isinstance(fixable, list):
            fixable = actionable_fields([item for item in errors
                                         if item.get('fixable') is not False]) or []
        error_code = (optional_id(payload.get('error_code'))
                      or optional_id(payload.get('reason_code'))
                      or optional_id((first or {}).get('code'))
                      or optional_id((first or {}).get('reason_code')))
        task_id = (task or {}).get('id')
        history = data.get('error_history') if isinstance(data.get('error_history'), list) else []
        prior = [item for item in history
                 if not item.get('resolved_at') and item.get('task_id') == task_id]
        entry = {'at': now, 'source': optional_id(payload.get('source')) or source,
                 'error': message, 'error_code': error_code, 'task_id': task_id,
                 'task_code': (self._task_code(db, row, task)
                               if task and db is not None and row is not None
                               else (task or {}).get('code')),
                 'fixable': fixable, 'first_error': first, 'error_count': len(errors),
                 'permission_denied': bool(error_code in PERMISSION_FAILURE_CODES),
                 'retry_count': len(prior) + 1,
                 'resolved_by': None, 'resolved_at': None}
        data['error_history'] = (history + [entry])[-RECOVERY_ERROR_LIMIT:]
        if task is not None:
            task_history = task.get('error_history') if isinstance(task.get('error_history'), list) else []
            task['error_history'] = (task_history + [entry])[-RECOVERY_ERROR_LIMIT:]
            task['error'] = message
            task['error_at'] = now
            if error_code:
                task['error_code'] = error_code
            task['error_fixable'] = fixable
        return entry

    def _resolve_task_errors(self, data, task, *, by, receipt_id=None):
        """任务收到有效交稿后清除当前错误并把历史条目标记已解除；旧错误仍可追溯。"""
        now = int(time.time())
        task_id = (task or {}).get('id')
        prior_error = (task or {}).get('error')
        if task is not None:
            task.pop('error', None)
            task.pop('error_code', None)
            task.pop('error_fixable', None)
            history = task.get('error_history') if isinstance(task.get('error_history'), list) else []
            unresolved = any(not entry.get('resolved_at') for entry in history)
            for entry in history:
                if not entry.get('resolved_at'):
                    entry.update(resolved_by=by, resolved_at=now,
                                 resolved_receipt_id=receipt_id)
            if prior_error and not unresolved:
                # 旧版本只留当前错误、没留历史时补一条已解除记录，旧原因不因收稿丢失。
                entry = {'at': task.get('error_at') or now, 'source': 'task_error',
                         'error': prior_error, 'error_code': task.get('error_code'),
                         'task_id': task_id, 'fixable': task.get('error_fixable') or [],
                         'resolved_by': by, 'resolved_at': now,
                         'resolved_receipt_id': receipt_id}
                task['error_history'] = (history + [entry])[-RECOVERY_ERROR_LIMIT:]
                data_history = data.get('error_history') if isinstance(data.get('error_history'), list) else []
                if not any(item.get('error') == prior_error and item.get('task_id') == task_id
                           for item in data_history):
                    data['error_history'] = (data_history + [dict(entry)])[-RECOVERY_ERROR_LIMIT:]
        for entry in data.get('error_history') or []:
            if entry.get('resolved_at'):
                continue
            if task_id is not None and entry.get('task_id') not in (None, task_id):
                continue
            entry.update(resolved_by=by, resolved_at=now, resolved_receipt_id=receipt_id)
        pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
        if data.get('error') and (task_id is None or pause.get('task_id') in (None, task_id)):
            data.pop('error', None)

    def _archive_pause(self, data, *, by, trigger=None, receipt_id=None, db=None, row=None):
        """把暂停归档进历史后解除；历史保留原错误、阻塞与恢复范围。"""
        pause = data.pop('pause', None) if isinstance(data.get('pause'), dict) else None
        data.pop('frozen', None)
        if not pause:
            return None
        record = {**pause, 'archived_at': int(time.time()), 'resolved_by': by,
                  'trigger': trigger, 'receipt_id': receipt_id,
                  'task_code': (self._task_code(db, row, self._task(data, pause.get('task_id')))
                                if db is not None and row is not None and pause.get('task_id') else None)}
        history = data.get('pause_history') if isinstance(data.get('pause_history'), list) else []
        data['pause_history'] = (history + [record])[-RECOVERY_PAUSE_LIMIT:]
        return record

    def _record_notice(self, data, row, kind, *, task=None, receipt_id=None, trigger=None,
                       source=None, db=None, extra=None, dedupe_key=None):
        """记录一条可回放的恢复通知：带游标、三个恢复事实与下一步，不存正文。"""
        notices = data.get('recovery_notices') if isinstance(data.get('recovery_notices'), list) else []
        if dedupe_key:
            existing = next((item for item in notices
                             if item.get('dedupe_key') == dedupe_key), None)
            if existing is not None:
                return existing
        now_ms = int(time.time() * 1000)
        seq = int(data.get('recovery_notice_clock') or 0) + 1
        data['recovery_notice_clock'] = seq
        cursor = recovery_cursor(now_ms, row.id, seq)
        dispatcher = self._current_dispatcher(data, data.get('conversation'))
        # 通知内嵌的恢复摘要不回放通知列表本身：通知列表由快照和事件通道提供，
        # 逐条通知再嵌套历史通知会随通知数量指数膨胀。
        summary = self._recovery_summary(data, row, task, db=db)
        summary.pop('notices', None)
        summary.pop('cursor', None)
        eligibility = self._eligibility_view(data, row, task, summary)
        current_key = '%s|%s|%s|%s' % (row.id, (task or {}).get('id') or '-',
                                       int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
                                       kind)
        notice = {'event': kind, 'kind': kind, 'cursor': cursor, 'notice_id': cursor,
                  'at': now_ms // 1000, 'at_ms': now_ms,
                  'run_id': row.id,
                  'run_code': self._run_code(db, row) if db is not None else data.get('code'),
                  'episode_id': (data.get('request') or {}).get('episode_id'),
                  'task_id': (task or {}).get('id'),
                  'task_code': (self._task_code(db, row, task)
                                if task and db is not None and row is not None
                                else (task or {}).get('code')),
                  'receipt_id': receipt_id, 'status': row.status,
                  'dispatch_generation': (task or {}).get('dispatch_generation'),
                  'takeover_generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
                  'recovery_state': self._recovery_state(data, row, task),
                  'recovery': summary,
                  'state': summary.get('state'),
                  'paused': row.status == 'paused',
                  'blocked_by': summary.get('blocked_by') or [],
                  'blockers': summary.get('blockers') or [],
                  'auto_resume_allowed': summary.get('auto_resume_allowed'),
                  'eligibility': eligibility,
                  'source': optional_id(source) or optional_id(trigger) or 'platform',
                  'trigger': optional_id(trigger),
                  'audience': {'agent_id': dispatcher,
                               'takeover_generation': int(
                                   (data.get('dispatch_owner') or {}).get('takeovers') or 0)},
                  'dedupe_key': dedupe_key or current_key,
                  'delivery': {'state': 'pending', 'attempts': 0, 'last_attempt_at': None,
                               'delivered_at': None, 'result': None, 'channel': None,
                               'recipient': dispatcher},
                  'consumed': {'at': None, 'by': None, 'cursor': None},
                  'acked_at': None, 'acked_by': None}
        notice['next_action'] = notice['recovery'].get('next_action')
        notice['waiting'] = notice['recovery'].get('waiting')
        notice['lifecycle'] = notice['recovery'].get('lifecycle')
        notice['supervisor'] = notice['recovery'].get('supervisor')
        notice['target'] = notice['recovery'].get('target')
        if extra:
            notice.update({key: value for key, value in extra.items() if value is not None})
        data['recovery_cursor'] = cursor
        data['recovery_notices'] = (notices + [notice])[-RECOVERY_NOTICE_LIMIT:]
        return notice

    def _last_notice_is(self, data, kind, *, task_id=None, receipt_id=None, trigger=None,
                        blocked_by=None, resume_generation=None):
        """同一事实的重复重送不重复写通知；按任务、回执号与代次判断。"""
        notices = data.get('recovery_notices') or []
        if not notices:
            return False
        last = notices[-1]
        if last.get('event') != kind:
            return False
        if task_id is not None and last.get('task_id') != task_id:
            return False
        if receipt_id is not None and last.get('receipt_id') != receipt_id:
            return False
        if trigger is not None and last.get('trigger') != trigger:
            return False
        if blocked_by is not None and last.get('blocked_by') != blocked_by:
            return False
        if resume_generation is not None and (last.get('recovery_state') or {}).get(
                'resume_generation') != resume_generation:
            return False
        return True

    def _apply_receipt_recovery(self, db, row, data, task, *, conversation, receipt,
                                trigger='receipt_accepted', source='receipt'):
        """正式收稿后统一核对阻塞：可恢复暂停自动续跑，否则保留暂停并说明阻塞。

        自动续跑只对可恢复暂停、全部阻塞已解除且未越过仅补交/放行即停限制时成立；
        交稿本身始终按原回执收下，不因不能自动推进而丢稿。
        """
        prior_paused = row.status == 'paused'
        decision = self._auto_resume_decision(data, row, task) if prior_paused else {
            'allowed': False, 'blocked_by': [], 'blockers': [], 'scope': 'full',
            'scope_record': {'scope': 'full'}, 'retry_count': 0}
        receipt_id = (receipt or {}).get('receipt_id')
        self._resolve_task_errors(data, task, by='receipt', receipt_id=receipt_id)
        if not prior_paused:
            return {'status': row.status, 'resumed': False, 'blocked_by': [],
                    'decision': decision}
        runtime = self._runtime(data)
        if not decision.get('allowed'):
            blocked = decision.get('blocked_by') or []
            pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
            old_message = pause.get('message')
            data['pause'] = {**pause, 'blocked_by': blocked, 'receipt_accepted': True,
                             'receipt_id': receipt_id,
                             'receipt_accepted_at': int(time.time()),
                             'last_error': pause.get('last_error') or old_message,
                             'message': '交稿已收；仍有阻塞未解除，未自动续跑：' + '、'.join(blocked)}
            runtime.update(run_resumed=False, next_task_claimed=False, next_task_id=None,
                           trigger='receipt_blocked', at=int(time.time()))
            if not self._last_notice_is(data, 'run_paused', task_id=task.get('id'),
                                        receipt_id=receipt_id, trigger='receipt_blocked',
                                        blocked_by=blocked):
                self._record_notice(data, row, 'run_paused', task=task, receipt_id=receipt_id,
                                    trigger='receipt_blocked', source=source, db=db,
                                    extra={'blocked_by': blocked})
            return {'status': 'paused', 'resumed': False, 'blocked_by': blocked,
                    'decision': decision}
        archived = self._archive_pause(data, by=conversation, trigger=trigger,
                                       receipt_id=receipt_id, db=db, row=row)
        runtime.update(run_resumed=True,
                       resume_generation=int(runtime.get('resume_generation') or 0) + 1,
                       next_task_claimed=False, next_task_id=None,
                       trigger=trigger, at=int(time.time()))
        scope = decision.get('scope') or 'full'
        scope_record = decision.get('scope_record') or {'scope': scope}
        data['resume_scope'] = {**scope_record, 'scope': scope, 'run_id': row.id,
                                'task_id': task.get('id'), 'at': int(time.time()),
                                'by': conversation, 'downstream_started': False,
                                'trigger': trigger}
        status = self._advance(db, row, data, task.get('phase'))
        if status == 'paused':
            status = 'running'
        runtime['run_resumed'] = status in ('running', 'released')
        if not self._last_notice_is(data, 'run_recovered', task_id=task.get('id'),
                                    receipt_id=receipt_id,
                                    resume_generation=runtime['resume_generation']):
            notice_row = SimpleNamespace(id=row.id, data=data, parent=row.parent, status=status)
            self._record_notice(data, notice_row, 'run_recovered', task=task, receipt_id=receipt_id,
                                trigger=trigger, source=source, db=db,
                                extra={'previous_pause': (archived or {}).get('kind'),
                                       'scope': scope})
        return {'status': status, 'resumed': True, 'blocked_by': [],
                'decision': decision, 'scope': scope, 'previous_pause': archived}

    def _handover_supervision(self, data, row, *, new_dispatcher, by, source, db=None):
        """调度权交接时旧监督失效、旧待领通知不再投递，并通知新调度者接管事实。"""
        old_watch = self._current_watch(data)
        record = None
        if old_watch is not None:
            record = self._record_supervisor_exit(
                data, old_watch, reason='superseded', at=int(time.time()), source=source,
                reported_by=by, superseded_by=new_dispatcher, interrupted=False)
        self._retire_pending_notices(data, keep_audience=new_dispatcher, reason=source)
        if record is not None:
            self._record_supervisor_exit_notice(data, row, record, db=db, trigger=source)
        key = '%s|-|%s|takeover|%s' % (
            row.id, int((data.get('dispatch_owner') or {}).get('takeovers') or 0), source)
        existing = next((item for item in data.get('recovery_notices') or []
                         if item.get('dedupe_key') == key), None)
        if existing is None:
            self._record_notice(
                data, row, 'takeover', trigger=source, source=by, db=db, dedupe_key=key,
                extra={'from_dispatcher': by, 'to_dispatcher': new_dispatcher,
                       'takeover_generation': int(
                           (data.get('dispatch_owner') or {}).get('takeovers') or 0),
                       'next_action': '已接管本轮：请按当前绑定领取下一任务或恢复在办任务交稿'})
        return record

    # ------------------------------------------------------------ 候选稿与选择
    @staticmethod
    def _match_rejection(records, fingerprint, normalized_fingerprint):
        for item in records or []:
            if fingerprint and item.get('fingerprint') == fingerprint:
                return item
            if normalized_fingerprint and item.get('normalized_fingerprint') == normalized_fingerprint:
                return item
        return None

    @staticmethod
    def _match_candidate(candidates, fingerprint, normalized_fingerprint):
        for item in candidates or []:
            if normalized_fingerprint and item.get('normalized_fingerprint') == normalized_fingerprint:
                return item
        for item in candidates or []:
            if fingerprint and item.get('fingerprint') == fingerprint:
                return item
        return None

    @staticmethod
    def _candidate_view_extra(view):
        """确认/提交/回读失败时复用同一组候选、排除项、当前选择与版本字段。

        插件无需二次拼装或猜字段：失败后可直接展示有效候选与短码、排除原因及是否需预检、
        当前选择、集合版本和下一步，再从最新集合重新确认。
        """
        view = view or {}
        return {'candidate_set_version': view.get('candidate_set_version'),
                'candidate_set_version_basis': view.get('candidate_set_version_basis'),
                'state': view.get('state'),
                'candidates': view.get('candidates') or [],
                'candidate_count': view.get('candidate_count',
                                           len(view.get('candidates') or [])),
                'selected': view.get('selected'),
                'selected_candidate_code': view.get('selected_candidate_code'),
                'selection': view.get('selection'),
                'selection_consumed': view.get('selection_consumed'),
                'selection_history': view.get('selection_history') or [],
                'selection_stale': bool(view.get('selection_stale')),
                'excluded': view.get('excluded') or [],
                'excluded_count': view.get('excluded_count', len(view.get('excluded') or [])),
                'excluded_rule': view.get('excluded_rule'),
                'needs_author_confirmation': bool(view.get('needs_author_confirmation')),
                'pending_candidate': view.get('pending_candidate'),
                'content_policy': view.get('content_policy'),
                'input_revision': view.get('input_revision'),
                'raw_staging': view.get('raw_staging') or [],
                'raw_staging_count': view.get('raw_staging_count', 0),
                'receipt': view.get('receipt'),
                'writer_generation': view.get('writer_generation'),
                'dispatch_generation': view.get('dispatch_generation'),
                'check_version': view.get('check_version'),
                'check_version_source': view.get('check_version_source')}

    def _candidate_view(self, data, task, *, row=None, payload=None, extra_entry=None):
        """统一计算有效候选：本轮、本任务、当前输入修订、当前作者绑定与当前检查版本。

        仅确定性内容退稿按指纹排除；网络中断、权限异常、未领取、旧调度和人工暂停都不是坏稿。
        历史证据不足（缺规范化指纹、缺校验版本或隔离记录无法按指纹关联）时保留原文并标记需预检。
        """
        task = task or {}
        revision = (data.get('adopted') or {}).get('revision')
        writer_generation = len(task.get('writer_changes') or [])
        current_agent = optional_id(task.get('agent'))
        check_version, check_version_source = self._check_version_detail(
            data, payload or {}, task=task)
        binding = task.get('dispatch_binding') if isinstance(task.get('dispatch_binding'), dict) else {}
        dispatch_generation = int(binding.get('dispatch_generation')
                                  or task.get('dispatch_generation') or 0)
        isolation = [item for item in data.get('staging_isolation') or []
                     if item.get('task_id') == task.get('id')]
        deterministic_all = [item for item in isolation
                             if item.get('reason_code') in DRAFT_REJECTION_CODES]
        # 只有同一输入修订、同一校验版本的确定性退稿才能按指纹直接排除；修订或校验版本
        # 不一致、或缺版本的历史记录只能作为“需重新预检”的线索，不能据此判坏当前稿件。
        deterministic, uncertain = [], []
        for item in deterministic_all:
            record_check = optional_id(item.get('check_version'))
            same_revision = item.get('input_revision') == revision
            same_check = bool(record_check and check_version and record_check == check_version)
            (deterministic if same_revision and same_check else uncertain).append(item)
        unlinked_evidence = any(not item.get('fingerprint') and not item.get('normalized_fingerprint')
                                for item in deterministic)
        entries = list(task.get('staging') or [])
        if extra_entry:
            entries = entries + [extra_entry]
        clean, excluded, seen, used = [], [], {}, set()
        for entry in entries:
            if entry.get('superseded'):
                continue
            fingerprint = optional_id(entry.get('fingerprint'))
            normalized = optional_id(entry.get('normalized_fingerprint'))
            if not fingerprint and not normalized:
                continue
            base = {'fingerprint': fingerprint, 'normalized_fingerprint': normalized,
                    'input_revision': entry.get('input_revision'),
                    'submitted_at': entry.get('at'),
                    'submitted_by': entry.get('submitted_agent') or entry.get('author'),
                    'author': entry.get('author'),
                    'delivery_mode': entry.get('delivery_mode'),
                    'delivery_channel': entry.get('delivery_channel'),
                    'check_version': entry.get('check_version'),
                    'length': entry.get('length'), 'content_ref': entry.get('content_ref'),
                    'source': entry.get('origin') or 'staged'}
            if entry.get('input_revision') != revision:
                excluded.append({**base, 'source': base['source'],
                                 'reason_code': 'INPUT_CHANGED',
                                 'reason': '旧输入修订下的稿件，不进入本轮候选',
                                 'needs_precheck': False})
                continue
            if current_agent and entry.get('author') and entry.get('author') != current_agent:
                excluded.append({**base, 'source': base['source'],
                                 'reason_code': 'DISPATCH_CHANGED',
                                 'reason': '旧作者派工下的稿件，不进入当前候选',
                                 'needs_precheck': False})
                continue
            if (entry.get('writer_generation') is not None
                    and int(entry.get('writer_generation') or 0) != writer_generation):
                excluded.append({**base, 'source': base['source'],
                                 'reason_code': 'DISPATCH_CHANGED',
                                 'reason': '旧作者代次下的稿件，不进入当前候选',
                                 'needs_precheck': False})
                continue
            entry_check = optional_id(entry.get('check_version'))
            if entry_check and check_version and entry_check != check_version:
                excluded.append({**base, 'source': base['source'],
                                 'reason_code': 'CHECK_VERSION_CHANGED',
                                 'reason': '旧校验版本下的稿件，需按当前规则重新预检后使用',
                                 'needs_precheck': True})
                continue
            matched = self._match_rejection(deterministic, fingerprint, normalized)
            if matched is not None:
                excluded.append({**base, 'source': base['source'],
                                 'reason_code': matched.get('reason_code'),
                                 'reason': matched.get('reason') or '确定性内容退稿，不进入候选',
                                 'excluded_at': matched.get('at'), 'excluded_by': matched.get('by'),
                                 'first_error': matched.get('first_error'),
                                 'fixable': matched.get('fixable'),
                                 'evidence_usable': True,
                                 'needs_precheck': False,
                                 'evidence': {'input_revision': matched.get('input_revision'),
                                              'check_version': matched.get('check_version')}})
                continue
            matched_uncertain = self._match_rejection(uncertain, fingerprint, normalized)
            key = normalized or fingerprint
            if key in seen:
                continue
            needs_precheck = bool(not normalized or not entry_check
                                  or (unlinked_evidence and not normalized)
                                  or matched_uncertain is not None)
            record = {**base, 'needs_precheck': needs_precheck}
            if matched_uncertain is not None:
                record['precheck_reason'] = ('确定性退稿证据的输入修订或校验版本与当前不一致，'
                                             '须重新预检确认，保留原文')
                record['rejection_evidence'] = {
                    'reason_code': matched_uncertain.get('reason_code'),
                    'input_revision': matched_uncertain.get('input_revision'),
                    'check_version': matched_uncertain.get('check_version'),
                    'at': matched_uncertain.get('at')}
            seen[key] = record
            clean.append(record)
        # 已记录但未对应暂存行的确定性退稿也单独列出（保留原文位置，但不算候选）。
        linked_fps = {item.get('fingerprint') for item in clean + excluded if item.get('fingerprint')}
        linked_norm = {item.get('normalized_fingerprint') for item in clean + excluded
                       if item.get('normalized_fingerprint')}
        applicable_ids = {id(item) for item in deterministic}
        for record in deterministic_all:
            fingerprint = optional_id(record.get('fingerprint'))
            normalized = optional_id(record.get('normalized_fingerprint'))
            if (fingerprint and fingerprint in linked_fps) or (normalized and normalized in linked_norm):
                continue
            if self._match_rejection(excluded, fingerprint, normalized) is not None:
                continue
            usable = id(record) in applicable_ids
            excluded.append({'fingerprint': fingerprint, 'normalized_fingerprint': normalized,
                             'input_revision': record.get('input_revision'),
                             'check_version': record.get('check_version'),
                             'submitted_at': record.get('at'), 'author': record.get('author'),
                             'source': 'isolation', 'reason_code': record.get('reason_code'),
                             'reason': record.get('reason') or '确定性内容退稿，不进入候选',
                             'excluded_at': record.get('at'), 'excluded_by': record.get('by'),
                             'first_error': record.get('first_error'),
                             'fixable': record.get('fixable'),
                             'evidence_usable': usable,
                             'needs_precheck': (not normalized) or (not usable)})
            if fingerprint:
                linked_fps.add(fingerprint)
            if normalized:
                linked_norm.add(normalized)
        clean.sort(key=lambda item: (item.get('submitted_at') or 0, item.get('fingerprint') or ''))
        candidates = []
        for item in clean:
            code = candidate_short_code(item.get('fingerprint'), item.get('normalized_fingerprint'), used)
            if not code:
                continue
            used.add(code)
            candidates.append({'candidate_code': code, 'short_code': code, **item})
        # 排除项也带稳定短码：插件确认一个刚刚失效或被排除的候选时能直接指出是哪一份，
        # 不必只凭原因猜测；短码与有效候选共用同一套生成与去重规则。
        for item in excluded:
            if not item.get('candidate_code'):
                code = candidate_short_code(item.get('fingerprint'),
                                            item.get('normalized_fingerprint'), used)
                if code:
                    used.add(code)
                    item.update(candidate_code=code, short_code=code)
            elif not item.get('short_code'):
                item['short_code'] = item.get('candidate_code')
            item['requires_precheck'] = bool(item.get('needs_precheck'))
        selection = task.get('candidate_selection') if isinstance(
            task.get('candidate_selection'), dict) else None
        matched_selection = None
        if selection:
            matched_selection = self._match_candidate(
                candidates, optional_id(selection.get('fingerprint')),
                optional_id(selection.get('normalized_fingerprint')))
            if matched_selection is None and selection.get('candidate_code'):
                by_code = next((item for item in candidates
                                if item['candidate_code'] == selection.get('candidate_code')), None)
                if by_code is not None and not optional_id(selection.get('normalized_fingerprint')):
                    matched_selection = by_code
        # 候选集版本同时覆盖候选内容、输入修订、作者代次与当前选择；集合变化后旧确认失效。
        basis = {'run_id': row.id if row is not None else None,
                 'task_id': task.get('id'), 'input_revision': revision,
                 'check_version': check_version, 'writer_generation': writer_generation,
                 'dispatch_generation': dispatch_generation,
                 'candidates': [{'candidate_code': item['candidate_code'],
                                 'fingerprint': item.get('fingerprint'),
                                 'normalized_fingerprint': item.get('normalized_fingerprint')}
                                for item in candidates],
                 'selected': (matched_selection.get('normalized_fingerprint')
                              or matched_selection.get('fingerprint'))
                             if matched_selection else None}
        version = digest(basis)[:16]
        confirmed_version = optional_id((selection or {}).get('candidate_set_version'))
        selection_stale = bool(selection and (
            matched_selection is None
            or (confirmed_version and confirmed_version != version)))
        selected = None if selection_stale else matched_selection
        for item in candidates:
            others = [other['candidate_code'] for other in candidates
                      if other['candidate_code'] != item['candidate_code']]
            item['selectable'] = not bool(current_receipt(task))
            item['selected'] = bool(selected and selected['candidate_code'] == item['candidate_code'])
            item['status'] = ('received' if current_receipt(task) else
                              ('selected' if item['selected'] else 'candidate'))
            item['content_fingerprint'] = item.get('normalized_fingerprint') or item.get('fingerprint')
            item['diff'] = {'available': False,
                            'reason': '平台不保存正文；差异由插件按本地原文或指纹比对',
                            'other_candidate_codes': others}
            item['readable_location'] = {
                'in_platform': False, 'lookup_by': 'content_fingerprint',
                'fingerprint': item['content_fingerprint'],
                'content_ref': item.get('content_ref'),
                'fallback': 'content_ref/local_spool'}
        selected_view = next((item for item in candidates if selected
                              and item['candidate_code'] == selected['candidate_code']), None)
        receipt = current_receipt(task)
        if receipt:
            state = 'received'
        elif not candidates:
            state = 'none'
        elif selected_view is not None:
            state = 'selected'
        elif len(candidates) == 1:
            state = 'single'
        else:
            state = 'multiple'
        pending_view = None
        if extra_entry is not None:
            pending_view = next(
                (item for item in candidates
                 if (extra_entry.get('fingerprint')
                     and item.get('fingerprint') == extra_entry.get('fingerprint'))
                 or (extra_entry.get('normalized_fingerprint')
                     and item.get('normalized_fingerprint')
                     == extra_entry.get('normalized_fingerprint'))), None)
        return {'candidate_set_version': version,
                'pending_candidate': pending_view,
                'candidate_set_version_basis': basis,
                'state': state,
                'candidates': candidates,
                'selected': selected_view,
                'selected_candidate_code': selected_view['candidate_code'] if selected_view else None,
                'selection_stale': selection_stale,
                'needs_author_confirmation': state == 'multiple',
                'excluded': excluded,
                'excluded_count': len(excluded),
                'excluded_rule': ('仅将当前任务、当前输入修订、当前校验版本下，按指纹关联到'
                                  '确定性内容退稿的稿件排除；网络中断、权限异常、旧派工与'
                                  '证据不足的旧记录不当作坏稿'),
                'receipt': self._receipt_view(task) if receipt else None,
                'input_revision': revision, 'check_version': check_version,
                'check_version_source': check_version_source,
                'selection': deepcopy(selection) if selection else None,
                # 已随正式回执消费的选择：收稿后不再有“当前选择”，但能回读当时采用的是哪一份。
                'selection_consumed': (deepcopy(task.get('candidate_selection_consumed'))
                                       if isinstance(task.get('candidate_selection_consumed'), dict)
                                       else None),
                'selection_history': (task.get('candidate_selection_history') or [])[-5:],
                'candidate_count': len(candidates),
                # 原始暂存单独列出（含被取代记录），不与有效候选混用，便于解释“同稿为何不计两份”。
                'raw_staging': [self._staging_view(item)
                                for item in (task.get('staging') or [])[-10:]],
                'raw_staging_count': len(task.get('staging') or []),
                'writer_generation': writer_generation,
                'dispatch_generation': dispatch_generation,
                'content_policy': {'stores_body': False, 'lookup_by': 'content_fingerprint',
                                   'fallback': 'content_ref/local_spool'}}

    def _candidate_gate(self, data, task, raw_fp, normalized_fp, *, row=None, payload=None,
                        extra_entry=None, selection=None):
        """候选闸门：多份且无选择要求确认；选择与本次正文不符拒绝；失效选择要求重查。"""
        view = self._candidate_view(data, task, row=row, payload=payload,
                                    extra_entry=extra_entry)
        chosen = view.get('selected')
        if view.get('state') == 'received':
            return {'action': 'received', 'view': view, 'candidate': None}
        if chosen is not None:
            match = self._match_candidate([chosen], raw_fp, normalized_fp)
            if match is not None:
                return {'action': 'accept', 'view': view, 'candidate': match}
            return {'action': 'mismatch', 'view': view,
                    'candidate': self._match_candidate(view['candidates'], raw_fp, normalized_fp)}
        if view.get('selection_stale'):
            return {'action': 'stale', 'view': view,
                    'candidate': self._match_candidate(view['candidates'], raw_fp, normalized_fp)}
        if view['state'] == 'multiple':
            return {'action': 'confirm', 'view': view,
                    'candidate': self._match_candidate(view['candidates'], raw_fp, normalized_fp)}
        return {'action': 'accept', 'view': view,
                'candidate': self._match_candidate(view['candidates'], raw_fp, normalized_fp)}

    def _candidate_gate_error(self, action, view, *, submitted=None):
        extra = self._candidate_view_extra(view)
        # 候选未确认、选稿不符或候选集变化都不是坏稿，不隔离、不写失败历史。
        extra['isolated'] = None
        if submitted:
            extra.update({'submitted_fingerprint': submitted.get('fingerprint'),
                          'submitted_normalized_fingerprint': submitted.get('normalized_fingerprint')})
        if action == 'confirm':
            return DramaError(
                'CANDIDATE_CONFIRMATION_REQUIRED',
                '存在多份不同的有效候选稿，请先明确确认采用哪一份，再正式提交', 409,
                extra={**extra, 'reason_code': 'CANDIDATE_CONFIRMATION_REQUIRED',
                       'next_action': '请先查询候选稿并确认采用哪一份；确认前任何一份都不会被正式收稿'})
        if action == 'mismatch':
            return DramaError(
                'CANDIDATE_SELECTION_MISMATCH',
                '本次正文与已确认采用的候选稿不一致，未收稿', 409,
                extra={**extra, 'reason_code': 'CANDIDATE_SELECTION_MISMATCH',
                       'next_action': '请提交已确认的那份正文，或重新确认候选后再提交'})
        return DramaError(
            'CANDIDATE_SET_CHANGED', '候选稿已变化或已确认的候选已失效，请重新查询并确认', 409,
            extra={**extra, 'reason_code': 'CANDIDATE_SET_CHANGED',
                   'next_action': '请重新查询当前候选列表并确认采用哪一份'})

    def _stage_candidate_entry(self, data, task, payload, raw, normalized, *, origin='submit',
                               binding=None):
        """把已通过校验的正文登记为候选暂存（供候选冲突后确认），同内容只登记一次。"""
        revision = (data.get('adopted') or {}).get('revision')
        normalized_fp = digest(normalized)
        check_version = self._check_version(data, payload, task=task)
        entries = task.get('staging') if isinstance(task.get('staging'), list) else []
        # 同内容但校验版本不同的暂存不算重复：显式新版本要按当前规则重新预检，
        # 旧版本记录留作排除项，不能被直接复用为当前候选。
        duplicate = next((item for item in entries if not item.get('superseded')
                          and item.get('input_revision') == revision
                          and optional_id(item.get('check_version')) == check_version
                          and (item.get('normalized_fingerprint') == normalized_fp
                               or item.get('fingerprint') == raw)), None)
        if duplicate is not None:
            return duplicate
        binding = binding or (task.get('dispatch_binding') if isinstance(
            task.get('dispatch_binding'), dict) else self._dispatch_binding(data, task))
        entry = {'id': uuid4().hex, 'at': int(time.time()), 'task_id': task['id'],
                 'fingerprint': raw, 'normalized_fingerprint': normalized_fp,
                 'input_revision': revision,
                 'author': task.get('agent'),
                 'submitted_agent': optional_id(payload.get('agent')),
                 'dispatcher': binding.get('dispatcher'),
                 'takeover_generation': binding.get('takeover_generation'),
                 'dispatch_generation': binding.get('dispatch_generation'),
                 'writer_generation': binding.get('writer_generation'),
                 'delivery_mode': binding.get('delivery_mode'),
                 'delivery_channel': delivery_channel(payload),
                 'check_version': check_version,
                 'resend_reason': self._resend_reason(payload),
                 'length': content_length(payload.get('result')),
                 'content_ref': optional_id(payload.get('content_ref')),
                 'origin': origin, 'status': 'staged', 'retryable': False,
                 'superseded': False, 'reason_code': None,
                 'note': str(payload.get('note') or '')[:200]}
        entries.append(entry)
        task['staging'] = entries[-STAGING_LIMIT:]
        if check_version:
            task['delivery_check_version'] = check_version
        return entry

    def _record_selection(self, data, task, candidate, *, by, reason=None,
                          acknowledge_unavailable=False, set_changed=True):
        """登记作者明确选择：保留历史选择，只让当前选择生效。"""
        now = int(time.time())
        previous = task.get('candidate_selection') if isinstance(
            task.get('candidate_selection'), dict) else None
        selection = {'candidate_code': candidate.get('candidate_code'),
                     'fingerprint': candidate.get('fingerprint'),
                     'normalized_fingerprint': candidate.get('normalized_fingerprint'),
                     'input_revision': candidate.get('input_revision'),
                     'check_version': candidate.get('check_version'),
                     'selected_at': now, 'selected_by': by,
                     'reason': optional_id(reason),
                     'acknowledged_unavailable': bool(acknowledge_unavailable),
                     'set_changed': bool(set_changed and previous
                                         and previous.get('normalized_fingerprint')
                                         != candidate.get('normalized_fingerprint'))}
        task['candidate_selection'] = selection
        history = task.get('candidate_selection_history') if isinstance(
            task.get('candidate_selection_history'), list) else []
        task['candidate_selection_history'] = (history + [selection])[-20:]
        return selection

    def _initial_watch_record(self, data, row, supervisor_id, *, state='watching', by=None,
                              payload=None):
        clock = int(data.get('supervisor_clock') or 0) + 1
        now = int(time.time())
        payload = payload or {}
        watch = {'supervisor_id': supervisor_id, 'generation': clock, 'state': state,
                 'active': True, 'at': now, 'last_seen_at': now,
                 'established_at': now if state == 'established' else None,
                 'by': by or supervisor_id,
                 'takeover_generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0)}
        host_sender = optional_id(payload.get('host_sender') or payload.get('host_root_id'))
        # 宿主侧发送者只作唤醒/诊断归属；未上报时以当前监督会话作为可联系对象，不推断宿主在线。
        watch['host_sender'] = host_sender or supervisor_id
        sequence = payload.get('last_confirmed_sequence', payload.get('after_sequence'))
        if type(sequence) is int and sequence >= 0:
            watch['last_confirmed_sequence'] = sequence
        data['supervisor_clock'] = clock
        data['dispatch_watch'] = watch
        self._runtime(data)['supervisor_generation'] = clock
        return watch

    @staticmethod
    def _epoch_seconds(value):
        """把上报时间归一为整数秒：接受整数、浮点、数字字符串或 ISO-8601；不可解析返回 None。"""
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            if value != value or value in (float('inf'), float('-inf')):
                return None
            return int(value)
        text = optional_id(value)
        if not text:
            return None
        if text.isdigit():
            return int(text)
        try:
            parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())

    @classmethod
    def _apply_author_started(cls, watch, payload):
        """作者启动由插件上报；未上报时保持未知，不用领取时间冒充作者已开工。"""
        payload = payload or {}
        started = payload.get('author_started')
        at = cls._epoch_seconds(payload.get('author_started_at'))
        if started is False:
            # 插件明确纠正为“尚未开始”：撤掉之前的上报时间与来源，不留下看似已开始的旧字段。
            watch['author_started'] = False
            for key in ('author_started_at', 'author_started_source',
                        'author_started_reported_at', 'author_session'):
                watch.pop(key, None)
            return
        if started is True or at is not None:
            watch['author_started'] = True
            watch['author_started_at'] = at if at is not None else int(time.time())
            session = optional_id(payload.get('author_session') or payload.get('author'))
            if session:
                watch['author_session'] = session
            watch['author_started_source'] = 'plugin_report'
            watch['author_started_reported_at'] = int(time.time())

    @staticmethod
    def _last_received_task(data):
        return max((task for task in reversed(data.get('tasks') or []) if task.get('receipt')
                    and task.get('state') == 'received'),
                   key=lambda task: task.get('received_at') or task['receipt'].get('at') or 0, default=None)

    @staticmethod
    def _current_dispatch_fact(task, fact):
        if not isinstance(fact, dict) or not task or task.get('id') != fact.get('task_id'):
            return False
        generation = (task.get('dispatch_binding') or {}).get('dispatch_generation') or task.get('dispatch_generation')
        if generation and fact.get('dispatch_generation') != generation:
            return False
        if task.get('state') in ACTIVE_TASKS and not task.get('dispatch_binding') and generation:
            return False
        return True

    def _author_evidence(self, data, task):
        if not task:
            return {}
        evidence = task.get('author_start_evidence')
        if self._current_dispatch_fact(task, evidence):
            return evidence
        # 升级前的整轮记录只在能唯一归因且未换代时读取。
        watch = data.get('dispatch_watch') or {}
        session = watch.get('author_session')
        if (not watch.get('author_task_id') and watch.get('author_started_at')
                and session and session == task.get('agent')
                and not task.get('interruption') and not task.get('writer_changes')
                and not task.get('takeover_reset_generation') and not task.get('interruption_history')
                and int(task.get('dispatch_generation') or 0) <= 1
                and sum(item.get('agent') == session for item in data.get('tasks') or []) == 1):
            return watch
        return {}

    def _watch_for_task(self, data, task):
        view = self._watch_view(data)
        if not view or not task:
            return view
        view = dict(view)
        evidence = self._author_evidence(data, task)
        for key in ('author_started_at', 'author_started_source', 'author_session', 'author_started_reported_at'):
            view[key] = evidence.get(key)
        view['author_started'] = bool(evidence.get('author_started'))
        delivery = self._dispatch_delivery_view(data, task)
        view['dispatch_delivery'] = delivery if delivery.get('recorded') else None
        return view

    @staticmethod
    def _check_fact_generation(task, raw):
        binding = task.get('dispatch_binding') or {}
        for key in ('dispatch_generation', 'writer_generation'):
            generation = binding.get(key, task.get(key))
            if generation is not None and raw.get(key) is not None and raw[key] != generation:
                raise DramaError('VERSION_CONFLICT', '本次上报不属于当前派工，不能覆盖新任务执行状态', 409,
                                 extra={'reason_code': 'DISPATCH_SUPERSEDED',
                                        'next_action': '请按当前任务和派工代次回读，不要重发旧派工'})

    def _record_author_start(self, db, row, data, watch, payload, delivery):
        if payload.get('author_started') is None and not payload.get('author_started_at'):
            return
        ref = payload.get('task_id') or payload.get('task_code') or (delivery or {}).get('task_id')
        session = optional_id(payload.get('author_session') or payload.get('author'))
        if not ref:
            targets = [item for item in data.get('tasks') or [] if item.get('state') in ACTIVE_TASKS
                       and item.get('claimed_at') and (not session or item.get('agent') == session)]
            if len(targets) == 1:
                ref = targets[0]['id']
        task = self._resolve_dispatch_task(data, {'task_id': ref}, db=db, row=row)
        self._check_fact_generation(task, payload)
        if delivery and delivery.get('task_id') != task['id']:
            raise DramaError('INVALID_ARGUMENT', '开工和投递须属于同一任务')
        if task.get('state') not in ACTIVE_TASKS or not task.get('claimed_at'):
            return
        evidence = {'task_id': task['id'], 'dispatch_generation': task.get('dispatch_generation')}
        self._apply_author_started(evidence, payload)
        if not evidence.get('author_started'):
            task.pop('author_start_evidence', None)
        else:
            task['author_start_evidence'] = evidence
        watch['author_task_id'] = task['id']
        self._apply_author_started(watch, {'author_started': False})
        self._apply_author_started(watch, payload)

    @staticmethod
    def _short_report_text(value, limit):
        """上报的步骤/错误摘要：去掉控制字符并限长，避免把长日志或私密内容带进运行记录。"""
        text = optional_id(value)
        if not text:
            return None
        text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', str(text)).strip()
        return text[:limit] or None

    def _resolve_dispatch_task(self, data, raw, *, db=None, row=None):
        """定位派工投递事实所属任务；编号不存在或本轮有多个活动任务却不指明时拒绝，不猜任务。"""
        ref = optional_id(raw.get('task_id')) or optional_id(raw.get('task_code'))
        if ref:
            try:
                return self._task(data, ref, db, run_id=(row.id if row is not None else None))
            except DramaError as error:
                raise DramaError(error.code, error.message, error.status, field='task_id',
                                 extra={**(error.extra or {}),
                                        'reason_code': 'DISPATCH_TASK_NOT_IN_RUN',
                                        'reported_task_id': ref,
                                        'next_action': '请按当前轮次的任务编号或任务短码上报派工投递情况'})
        active = [item for item in data.get('tasks') or [] if item.get('state') in ACTIVE_TASKS]
        if len(active) == 1:
            return active[0]
        raise DramaError('INVALID_ARGUMENT', '上报派工投递情况须指明任务编号或任务短码',
                         field='task_id',
                         extra={'reason_code': 'DISPATCH_TASK_REQUIRED',
                                'active_tasks': [{'task_id': item.get('id'),
                                                  'task_code': item.get('code'),
                                                  'state': item.get('state')}
                                                 for item in active],
                                'next_action': '请带任务编号或任务短码重新上报'})

    def _apply_dispatch_delivery(self, data, watch, payload, *, db=None, row=None,
                                 conversation=None, now=None):
        """保存插件上报的派工投递事实：未发/已发/已送达/失败/未知互不冒充。

        已送达只表示宿主接受了本次派工，不代表作者已开始或已交稿；没有上报时不推断。
        同一状态、步骤、失败原因和来源的重复上报只更新最近一次；旧载荷没有该字段时不改动。
        """
        payload = payload or {}
        if 'dispatch_delivery' not in payload or payload.get('dispatch_delivery') is None:
            return None
        raw = payload.get('dispatch_delivery')
        if isinstance(raw, list):
            raise DramaError('INVALID_ARGUMENT', '一次只上报一条派工投递事实，请逐条调用',
                             field='dispatch_delivery',
                             extra={'reason_code': 'DISPATCH_DELIVERY_SINGLE_REQUIRED',
                                    'next_action': '请把 dispatch_delivery 作为单个对象上报'})
        if not isinstance(raw, dict):
            raise DramaError('INVALID_ARGUMENT', '派工投递情况须为对象',
                             field='dispatch_delivery',
                             extra={'reason_code': 'DISPATCH_DELIVERY_INVALID'})
        raw_state = optional_id(raw.get('state'))
        state = DISPATCH_DELIVERY_ALIASES.get(str(raw_state or '').strip().lower()) \
            or DISPATCH_DELIVERY_ALIASES.get(str(raw_state or '').strip())
        if state is None:
            raise DramaError('INVALID_ARGUMENT', '派工投递状态无法识别',
                             field='dispatch_delivery.state',
                             allowed_values=list(DISPATCH_DELIVERY_STATES),
                             extra={'reason_code': 'DISPATCH_DELIVERY_STATE_INVALID',
                                    'reported_state': raw_state,
                                    'allowed_values': list(DISPATCH_DELIVERY_STATES),
                                    'next_action': '请上报 not_sent/sent/delivered/failed/unknown 之一'})
        # 时间统一为 epoch 秒：优先 at；显式 at_ms 或误传的毫秒值按毫秒换算。
        if raw.get('at_ms') is not None:
            at = self._epoch_seconds(raw.get('at_ms'))
            at = int(at / 1000) if at is not None and at > 10 ** 11 else at
        else:
            at = self._epoch_seconds(raw.get('at'))
            if at is not None and at > 10 ** 11:
                at = int(at / 1000)
        now = int(now if now is not None else time.time())
        if at is None or at <= 0:
            at = now
        task = self._resolve_dispatch_task(data, raw, db=db, row=row)
        self._check_fact_generation(task, raw)
        watch = watch if isinstance(watch, dict) else None
        current_watch = data.get('dispatch_watch') if isinstance(
            data.get('dispatch_watch'), dict) else None
        authority = watch or current_watch
        reported_generation = raw.get('supervisor_generation')
        reported_generation = (int(reported_generation)
                               if type(reported_generation) is int else None)
        current_generation = int((authority or {}).get('generation') or 0)
        # 监督退出请求可以带下一代代次（退出本身已由 watch 规则核验）；退出补报投递事实
        # 时不能再按当前代次拒绝，但仍拒绝活动监督的旧代次/他人代报。
        exited_authority = bool(authority and (authority.get('state') == 'exited'
                                               or not authority.get('active', True)))
        if not exited_authority and reported_generation is not None and \
                current_generation and reported_generation != current_generation:
            raise DramaError('VERSION_CONFLICT',
                             '监督代次已过期：不能以旧代次上报派工投递情况', 409,
                             field='dispatch_delivery.supervisor_generation',
                             extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                    'current_supervisor_generation': current_generation,
                                    'reported_supervisor_generation': reported_generation,
                                    'next_action': '请由当前监督重新上报派工投递情况'})
        reported_supervisor = optional_id(raw.get('supervisor_id'))
        current_supervisor = optional_id((authority or {}).get('supervisor_id'))
        if not exited_authority and reported_supervisor and current_supervisor and \
                reported_supervisor != current_supervisor:
            raise DramaError('VERSION_CONFLICT',
                             '上报监督与当前有效监督不一致：不能替其他监督登记派工投递情况', 409,
                             field='dispatch_delivery.supervisor_id',
                             extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                    'current_supervisor_id': current_supervisor,
                                    'reported_supervisor_id': reported_supervisor,
                                    'next_action': '请由当前监督重新上报派工投递情况'})
        binding = task.get('dispatch_binding') if isinstance(
            task.get('dispatch_binding'), dict) else {}
        dispatch_generation = raw.get('dispatch_generation')
        dispatch_generation = (int(dispatch_generation)
                               if type(dispatch_generation) is int else
                               binding.get('dispatch_generation'))
        writer_generation = raw.get('writer_generation')
        writer_generation = (int(writer_generation)
                             if type(writer_generation) is int else
                             binding.get('writer_generation'))
        task_code = (self._task_code(db, row, task)
                     if db is not None and row is not None else task.get('code'))
        record = {'task_id': task.get('id'), 'task_code': task_code,
                  'state': state, 'state_label': DISPATCH_DELIVERY_LABELS[state],
                  'at': at, 'step': self._short_report_text(raw.get('step'), 64),
                  'error': self._short_report_text(raw.get('error'), 300),
                  'source': self._short_report_text(raw.get('source'), 40) or 'plugin',
                  'dispatch_generation': dispatch_generation,
                  'writer_generation': writer_generation,
                  'supervisor_id': reported_supervisor or current_supervisor,
                  'supervisor_generation': (reported_generation
                                            if reported_generation is not None
                                            else current_generation),
                  'turn_id': self._short_report_text(raw.get('turn_id'), 80),
                  'author_session': self._short_report_text(raw.get('author_session'), 120),
                  'reported_task_code': self._short_report_text(raw.get('task_code'), 40),
                  'reported_by': (self._short_report_text(raw.get('reported_by'), 120)
                                  or optional_id(conversation)
                                  or optional_id((authority or {}).get('supervisor_id'))),
                  'recorded_at': now}
        if isinstance(raw.get('author_started'), bool):
            record['author_started_reported'] = raw.get('author_started')
        history = data.get('dispatch_delivery_history') if isinstance(
            data.get('dispatch_delivery_history'), list) else []
        history = [item for item in history if isinstance(item, dict)]
        # 同状态、同步骤、同失败原因、同来源的重复上报不堆历史：替换最近一次，保留变化轨迹。
        same = next((index for index in range(len(history) - 1, -1, -1)
                     if history[index].get('task_id') == record.get('task_id')
                     and history[index].get('dispatch_generation') == record.get('dispatch_generation')
                     and history[index].get('state') == record.get('state')
                     and history[index].get('step') == record.get('step')
                     and history[index].get('error') == record.get('error')
                     and history[index].get('source') == record.get('source')), None)
        if same is not None:
            history.pop(same)
        history.append(record)
        data['dispatch_delivery'] = record
        data['dispatch_delivery_history'] = history[-DISPATCH_DELIVERY_HISTORY_LIMIT:]
        task['dispatch_delivery'] = record
        if watch is not None:
            watch['dispatch_delivery'] = record
        if current_watch is not None and current_watch is not watch:
            current_watch['dispatch_delivery'] = record
        return record

    def _dispatch_delivery_view(self, data, task=None, *, db=None, row=None):
        """派工投递的回读视图：区分“没有上报（未知）”与“上报为未知”，并附该任务历史。"""
        data = data or {}
        history = [item for item in (data.get('dispatch_delivery_history') or [])
                   if isinstance(item, dict)]
        record = None
        if isinstance(task, dict):
            if isinstance(task.get('dispatch_delivery'), dict):
                record = task['dispatch_delivery']
            else:
                record = next((item for item in reversed(history)
                               if item.get('task_id') == task.get('id')), None)
        elif isinstance(data.get('dispatch_delivery'), dict):
            record = data['dispatch_delivery']
        elif history:
            record = history[-1]
        if task is None and record is not None:
            task = next((item for item in data.get('tasks') or []
                         if isinstance(item, dict) and item.get('id') == record.get('task_id')), None)
        if task is not None:
            history = [item for item in history if self._current_dispatch_fact(task, item)]
            if not self._current_dispatch_fact(task, record):
                record = history[-1] if history else None
        task_id = (task or {}).get('id') or (record or {}).get('task_id')
        task_code = (self._task_code(db, row, task)
                     if task is not None and db is not None and row is not None
                     else (record or {}).get('task_code') or (task or {}).get('code'))
        base = {'task_id': task_id, 'task_code': task_code,
                'dispatch_generation': ((task or {}).get('dispatch_binding') or {}).get(
                    'dispatch_generation') if isinstance((task or {}).get('dispatch_binding'), dict)
                else None}
        if record is None:
            return {**base, 'known': False, 'recorded': False, 'state': 'unknown',
                    'state_label': '派工投递情况尚未上报', 'at': None, 'step': None,
                    'error': None, 'source': None, 'supervisor_id': None,
                    'supervisor_generation': None, 'turn_id': None, 'author_session': None,
                    'reported_by': None, 'recorded_at': None, 'history': [],
                    'message': '插件尚未上报派工投递结果；不代表派工已发出或已失败'}
        matched = [item for item in history if item.get('task_id') == record.get('task_id')]
        state = record.get('state') or 'unknown'
        known = state in ('not_sent', 'sent', 'delivered', 'failed')
        view = {**base, **record,
                'task_code': task_code or record.get('task_code'),
                'dispatch_generation': record.get('dispatch_generation',
                                                  base.get('dispatch_generation')),
                'known': known, 'recorded': True,
                'state_label': DISPATCH_DELIVERY_LABELS.get(state, record.get('state_label')),
                'history': matched[-5:],
                'message': (DISPATCH_DELIVERY_LABELS.get(state, '派工投递结果未知')
                            + ('；已收到插件上报，结果仍为未知' if state == 'unknown' else ''))}
        return view

    def _situation_view(self, data, row, task=None, *, db=None, watch=None, last_exit=None):
        """把平台可验证的事实合成一句话现状：已收、未派、已发、已送达、作者已开始或未知。

        平台不替宿主确认送达或作者开始；状态未知时明确标未知并保留领取记录，不自动再派。
        """
        flags = self._recovery_flags(data, row, task)
        runtime = self._runtime(data)
        watch = watch if watch is not None else self._current_watch(data)
        raw_watch = data.get('dispatch_watch') if isinstance(data.get('dispatch_watch'), dict) else {}
        last_exit = last_exit if last_exit is not None else self._last_supervisor_exit(data)
        stop = user_stop_state(data)
        tasks = data.get('tasks') or []
        target = self._target_task_for(data, row, task, flags) or task
        receipt_task = (task if task.get('receipt') and task.get('state') == 'received' else None
                        ) if task is not None else self._last_received_task(data)
        claimed_active = bool(target and (target.get('claimed_at')
                                          or target.get('state') == 'running'))
        if receipt_task is not None and not claimed_active:
            focus = receipt_task
        else:
            focus = target if target is not None else receipt_task
        delivery = self._dispatch_delivery_view(data, focus, db=db, row=row)
        evidence = self._author_evidence(data, focus)
        started_at = evidence.get('author_started_at')
        started = bool(evidence.get('author_started') and started_at)
        supervisor_active = watch is not None
        # 观察中（watching）只表示监督已登记，尚未建立；不能显示成“监督已建立”。
        established = bool(watch and watch.get('state') == 'established')
        ever_established = bool(established or last_exit
                                or (raw_watch.get('established_at') or raw_watch.get('exited_at'))
                                or self._supervisor_exits(data))
        next_task = flags.get('next_task')
        next_task_view = None if next_task is None else {
            'task_id': next_task.get('id'),
            'task_code': (self._task_code(db, row, next_task)
                          if db is not None else next_task.get('code')),
            'phase': next_task.get('phase'), 'name': next_task.get('name'),
            'state': next_task.get('state'), 'claimed': bool(next_task.get('claimed_at'))}
        focus_code = (self._task_code(db, row, focus)
                      if focus is not None and db is not None and row is not None
                      else (focus or {}).get('code'))
        next_task_unclaimed = bool(next_task is not None and not next_task.get('claimed_at')
                                   and next_task.get('state') in ACTIVE_TASKS)
        # 下一批已收但尚未领取：单独提示，避免把“本批已收”误当成整轮结束。
        receipt_next_note = ('；下一批尚未领取，请单独确认是领取还是终止'
                             if receipt_task is not None and next_task_unclaimed else '')
        facts = {'platform_accepted': bool(focus and (focus.get('platform_acceptance')
                                                      or focus.get('claimed_at'))),
                 'supervisor_established': established,
                 'supervisor_active': supervisor_active,
                 'supervisor_exited': bool(last_exit),
                 'dispatch_delivery_recorded': bool(delivery.get('recorded')),
                 'dispatch_delivery_known': bool(delivery.get('known')),
                 'dispatch_state': delivery.get('state'),
                 'author_started': started,
                 'receipt_received': bool(receipt_task),
                 'next_task_claimed': bool(flags.get('next_task_claimed'))}
        code, label, next_action, responsible = 'idle', '当前没有待处理任务', \
            '按平台配置继续推进或确认整轮已结束', 'dispatcher'
        if receipt_task is not None and focus is receipt_task:
            code, label = 'receipt_signed', '平台已签正式回执，本批已收'
            next_action = ('插件未收到响应时按原任务回读正文指纹与回执：匹配则沿用原回执，'
                           '同稿重送只读复用，' + ('异稿走旧回执纠正' if focus.get('phase') in REVIEW_PHASES
                                              else '创作稿变更请负责人先核对重跑影响') + receipt_next_note)
            responsible = 'platform'
        elif row.status == 'released':
            code, label = 'run_released', '本轮已放行，无需继续推进'
            next_action = '如需继续后续环节，请按平台配置另开任务'
            responsible = 'dispatcher'
        elif stop.get('stopped'):
            code, label = 'user_stopped', '用户已明确叫停'
            next_action = '不会自动恢复；需用户明确继续后再推进'
            responsible = 'user'
        elif row.status not in ('running', 'paused'):
            code, label = 'run_closed', '本轮已结束'
            next_action = '如需继续请按平台流程另开任务'
        elif focus is None:
            code, label = 'idle', '当前没有待处理任务'
        elif focus.get('interruption'):
            interruption = focus['interruption']
            retry = interruption.get('state') == 'retry_wait'
            code, label = ('task_retry_wait', '任务中断，等待重试') if retry else ('task_needs_attention', '任务中断，等待负责人处理')
            next_action = interruption.get('next_action') or '请负责人核对中断原因，按任务短码恢复'
            responsible = 'supervisor' if retry and established else 'dispatcher'
        elif review_wait := self._review_claim_wait(data, focus):
            code, label = 'review_queued', '审核排队中，尚未领取'
            next_action = review_wait
            responsible = 'supervisor' if established else 'dispatcher'
        elif not (focus.get('claimed_at') or focus.get('state') == 'running'):
            if focus.get('state') not in ACTIVE_TASKS:
                code, label = 'task_not_ready', '当前任务尚未就绪，不能领取'
                next_action = '先按平台提示处理资料或阻塞项，再领取任务'
            elif established:
                code, label = 'supervisor_established_task_not_claimed', '任务已准备好，监督已建立但尚未领取'
                next_action = '由当前监督领取一次，不重复创建任务；领取后核对派工是否发出'
                responsible = 'supervisor'
            elif ever_established:
                code, label = 'supervisor_lost_task_not_claimed', '监督已退出，任务尚未领取'
                next_action = ('重连或授权恢复时核对人工停止、授权和已有作业，再领取一次；'
                               '不自动领取，不自动重建任务')
                responsible = 'dispatcher'
            else:
                code, label = 'supervisor_not_established_task_not_claimed', '监督未建立，任务尚未领取'
                next_action = ('尚未派工：控制器恢复后核对人工停止、授权和已有作业，再领取一次；'
                               '不自动领取，不重复创建任务')
                responsible = 'dispatcher'
        elif started:
            if supervisor_active:
                code, label = 'author_started_waiting_receipt', '作者已开始执行，等待交稿与正式回执'
                next_action = ('等待作者交稿；只收到其他集消息、作业结束或等待超时都不算本任务进展；'
                               '交稿后核对正式回执')
                responsible = 'author'
            else:
                code, label = 'author_started_supervisor_lost', '作者已开始，但监督已退出'
                next_action = ('作者晚交时由有效监督收件；无监督时按轮次、任务、输入修订、'
                               '派工代次和回合核对原稿，能取回就核验并续交，无法定位时说明缺原文还是权限')
                responsible = 'dispatcher'
        elif delivery.get('state') == 'failed':
            code, label = 'dispatch_failed', '派工投递失败'
            next_action = ('先核对宿主是否接受本次派工；确认未送达才补发，已送达则查询对应回合；'
                           '结果未知时保留领取记录，避免并发再派一人')
            responsible = 'supervisor' if supervisor_active else 'dispatcher'
        elif delivery.get('state') == 'unknown' and delivery.get('recorded'):
            code, label = 'dispatch_unknown', '派工投递结果未知'
            next_action = ('保留领取记录并核对宿主是否接受本次派工；结果未确认前不要并发再派一人')
            responsible = 'supervisor' if supervisor_active else 'dispatcher'
        elif delivery.get('state') == 'sent':
            code, label = 'dispatch_sent_unconfirmed', '派工已发出，尚未确认送达'
            next_action = ('先核对宿主是否接受本次派工；确认未送达才补发，已送达则查询对应回合；'
                           '结果未知时保留领取记录，避免并发再派一人')
            responsible = 'supervisor' if supervisor_active else 'dispatcher'
        elif delivery.get('state') == 'delivered':
            code, label = 'delivered_awaiting_start', '派工已送达，尚未观察到作者开始'
            next_action = ('查询宿主对应回合；没有开始记录时不要并发再派一人；'
                           '作者开始须由插件实际上报，不能仅凭已送达推断')
            responsible = 'supervisor' if supervisor_active else 'dispatcher'
        elif delivery.get('state') == 'not_sent' and delivery.get('recorded'):
            code, label = 'claimed_not_sent', '任务已领取，派工尚未发出'
            next_action = ('由当前监督发出派工，不重复领取或再派一人'
                           if supervisor_active else
                           '当前监督已退出；核对领取记录与宿主作业后，由有效监督发出派工，不并发再派一人')
            responsible = 'supervisor' if supervisor_active else 'dispatcher'
        else:
            code, label = 'claimed_delivery_unrecorded', '任务已领取，派工投递情况尚未上报'
            next_action = ('先核对宿主是否接受本次派工：确认未送达才补发，已送达则查询对应回合；'
                           '结果未知时保留领取记录并报告，避免并发再派一人')
            responsible = 'supervisor' if supervisor_active else 'dispatcher'
        return {'code': code, 'label': label, 'next_action': next_action,
                'responsible': responsible,
                'task_id': (focus or {}).get('id'), 'task_code': focus_code,
                'phase': (focus or {}).get('phase'), 'name': (focus or {}).get('name'),
                'task_state': (focus or {}).get('state'),
                'focus': ('receipt' if focus is receipt_task and receipt_task is not None and
                          focus is not target else ('next' if next_task is not None and
                                                    focus is next_task and next_task is not target
                                                    else 'task')),
                'dispatch_delivery': delivery,
                'author_started': {'known': started, 'at': started_at if started else None,
                                   'session': evidence.get('author_session') if started else None,
                                   'source': 'plugin_report' if started else 'unknown'},
                'receipt': ({'known': True, 'receipt_id': (receipt_task.get('receipt') or {}).get('receipt_id'),
                             'task_id': receipt_task.get('id'),
                             'task_code': (self._task_code(db, row, receipt_task)
                                           if db is not None and row is not None
                                           else receipt_task.get('code'))}
                            if receipt_task is not None else {'known': False, 'receipt_id': None,
                                                              'task_id': None, 'task_code': None}),
                'can_readback_receipt': bool(receipt_task),
                'can_claim': bool(focus is not None and focus.get('state') in ACTIVE_TASKS
                                  and not self._review_claim_wait(data, focus)
                                  and not stop.get('stopped') and row.status in ('running', 'paused')
                                  and not focus.get('claimed_at')),
                'next_task': next_task_view,
                'facts': facts,
                'at': int(time.time())}

    def _ensure_supervisor_for_claim(self, data, payload):
        """领取时核对当前监督：带代次的旧监督不能再领取；无监督时可按领取自动登记。"""
        supervisor_id = optional_id(payload.get('supervisor_id'))
        supplied = payload.get('supervisor_generation')
        supplied = int(supplied) if type(supplied) is int else None
        watch = self._current_watch(data)
        runtime = self._runtime(data)
        if supervisor_id is None:
            if supplied is not None:
                current = int(watch.get('generation') or 0) if watch else 0
                if supplied != current:
                    raise DramaError('VERSION_CONFLICT',
                                     '监督代次已过期：监督已退出或被新监督接管，请重新登记',
                                     409, extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                 'current_supervisor_generation': current,
                                                 'next_action': '请当前调度者重新登记监督后再领取'})
            return watch
        clock = int(data.get('supervisor_clock') or 0)
        if watch is not None:
            if watch.get('supervisor_id') == supervisor_id:
                if supplied is not None and supplied != int(watch.get('generation') or 0):
                    raise DramaError('VERSION_CONFLICT',
                                     '监督代次已过期：该监督已被新监督取代或已退出，请重新登记',
                                     409, extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                 'current_supervisor_generation':
                                                     int(watch.get('generation') or 0),
                                                 'next_action': '请重新登记监督后再领取'})
                runtime['supervisor_generation'] = int(watch.get('generation') or 0)
                return watch
            raise DramaError('VERSION_CONFLICT',
                             '已有其他监督在负责本轮，不能重复建立监督；请先接管监督或等待其退出',
                             409, extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                         'current_supervisor_id': watch.get('supervisor_id'),
                                         'current_supervisor_generation':
                                             int(watch.get('generation') or 0),
                                         'next_action': '请由当前监督继续领取，或先完成监督接管'})
        expected = clock + 1
        prior_exit = bool(self._supervisor_exits(data)) or bool(
            (data.get('dispatch_watch') or {}).get('exited_at'))
        if prior_exit:
            # 已有监督退出/被接管：迟到旧监督必须显式给出下一代代次；未带代次或旧代次不能靠领取复活。
            if supplied is None or supplied != expected:
                raise DramaError('VERSION_CONFLICT',
                                 '监督代次已过期：原监督已失效，请由当前调度者重新登记监督',
                                 409, extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                             'current_supervisor_generation': clock,
                                             'next_action': '请当前调度者重新登记监督后再领取'})
        elif supplied is not None and supplied not in (0, expected):
            raise DramaError('VERSION_CONFLICT',
                             '监督代次已过期：原监督已失效，请由当前调度者重新登记监督',
                             409, extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                         'current_supervisor_generation': clock,
                                         'next_action': '请当前调度者重新登记监督后再领取'})
        return self._initial_watch_record(
            data, None, supervisor_id, state='established', payload=payload,
            by=optional_id(payload.get('dispatcher')) or optional_id(payload.get('conversation')))

    def _watch_response(self, data, row, db, *, notices=None):
        current = self._current_dispatcher(data, data.get('conversation'))
        watch = self._watch_view(data)
        last_exit = self._last_supervisor_exit(data)
        summary = self._recovery_summary(data, row, None, db=db)
        waiting = summary.get('waiting') or self._waiting_view(data, row, None, db=db)
        lifecycle = summary.get('lifecycle') or self._lifecycle_view(data, row, None, db=db)
        situation = (summary.get('recovery_situation')
                     or waiting.get('recovery_situation')
                     or lifecycle.get('recovery_situation'))
        delivery = (summary.get('dispatch_delivery')
                    or waiting.get('dispatch_delivery')
                    or (situation or {}).get('dispatch_delivery'))
        return {'run_id': row.id, 'run_code': self._run_code(db, row),
                'sequence': row.version, 'status': row.status,
                'watch': watch,
                'supervisor': self._supervisor_view(data),
                'recovery_state': self._recovery_state(data, row),
                'recovery': summary,
                'lifecycle': lifecycle,
                'waiting': waiting,
                'dispatch_delivery': delivery,
                'recovery_situation': situation,
                'notifications': self._notifications_summary(data, current),
                'notices': (data.get('recovery_notices') or [])[-5:] if notices is None else notices,
                'cursor': data.get('recovery_cursor'),
                'recipient': current,
                'supervisor_exit': last_exit,
                'exit_reason': (last_exit or {}).get('exit_reason'),
                'exit_reason_label': (last_exit or {}).get('exit_reason_label'),
                'interrupted': bool((last_exit or {}).get('interrupted')),
                'waiting_host': bool(waiting.get('waiting_host'))}

    @staticmethod
    def _notice_audience(notice):
        audience = (notice or {}).get('audience')
        if isinstance(audience, dict):
            return audience.get('agent_id')
        return audience or None

    def _pending_notices(self, data, current=None):
        """未消费且仍待领的通知：只保留当前调度者可消费的；被接管淘汰的不再补发。"""
        current = current or self._current_dispatcher(data, data.get('conversation'))
        pending = []
        for notice in data.get('recovery_notices') or []:
            if not isinstance(notice, dict):
                continue
            audience = self._notice_audience(notice)
            if audience and audience != current:
                continue
            if notice.get('acked_at') or (notice.get('consumed') or {}).get('at'):
                continue
            delivery = notice.get('delivery') if isinstance(notice.get('delivery'), dict) else {}
            if delivery.get('state') == 'superseded':
                continue
            pending.append(notice)
        return pending

    def _notifications_summary(self, data, current=None):
        current = current or self._current_dispatcher(data, data.get('conversation'))
        pending = self._pending_notices(data, current)
        ack = data.get('recovery_ack') if isinstance(data.get('recovery_ack'), dict) else {}
        notices = data.get('recovery_notices') or []
        return {'recipient': current, 'pending': len(pending),
                'pending_notice_ids': [item.get('notice_id') or item.get('cursor')
                                       for item in pending[-20:]],
                'cursor': data.get('recovery_cursor'),
                'acked_cursor': ack.get('cursor'),
                'last_ack_at': ack.get('at'), 'last_ack_by': ack.get('by'),
                'dedupe': 'run+task+generation+event'}

    @staticmethod
    def _target_task_for(data, row, task, flags):
        """目标任务：显式任务优先，其次暂停任务、当前已领取任务，最后下一任务；不跨轮次。"""
        candidates = [task]
        pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
        if pause.get('task_id'):
            candidates.append(next((item for item in data.get('tasks') or []
                                    if item.get('id') == pause.get('task_id')), None))
        candidates.extend(item for item in data.get('tasks') or []
                          if item.get('state') in ACTIVE_TASKS and item.get('claimed_at'))
        candidates.extend(item for item in data.get('tasks') or []
                          if item.get('state') in ACTIVE_TASKS)
        candidates.append((flags or {}).get('next_task'))
        for item in candidates:
            if isinstance(item, dict) and item.get('id'):
                if task is item or item.get('state') in ACTIVE_TASKS or task is not None:
                    return item
        return None

    def _target_view(self, data, row, task=None, db=None):
        flags = self._recovery_flags(data, row, task)
        target_task = self._target_task_for(data, row, task, flags)
        if target_task is None and task is not None:
            target_task = task
        return {'run_id': row.id,
                'run_code': self._run_code(db, row) if db is not None else data.get('code'),
                'episode_id': (data.get('request') or {}).get('episode_id'),
                'task_id': (target_task or {}).get('id'),
                'task_code': (self._task_code(db, row, target_task)
                              if target_task is not None and db is not None
                              else (target_task or {}).get('code')),
                'phase': (target_task or {}).get('phase'),
                'name': (target_task or {}).get('name'),
                'state': (target_task or {}).get('state'),
                'claimed': bool((target_task or {}).get('claimed_at')),
                'agent': (target_task or {}).get('agent'),
                'dispatcher': self._current_dispatcher(data, data.get('conversation'))}

    def _supervisor_view(self, data):
        watch = self._watch_view(data)
        last_exit = self._last_supervisor_exit(data)
        return {'active': watch.get('active'), 'state': watch.get('state'),
                'supervisor_id': watch.get('supervisor_id'),
                'generation': watch.get('generation'),
                'supervisor_generation': watch.get('supervisor_generation'),
                'established_at': watch.get('established_at'),
                'exited_at': watch.get('exited_at') or (last_exit or {}).get('exited_at'),
                'exit_reason': watch.get('exit_reason'),
                'exit_reason_label': watch.get('exit_reason_label'),
                'interrupted': watch.get('interrupted'),
                'last_confirmed_sequence': watch.get('last_confirmed_sequence'),
                'last_seen_at': watch.get('last_seen_at'),
                'host_sender': watch.get('host_sender'),
                'reported_by': watch.get('reported_by'),
                'last_exit': last_exit,
                'history': self._supervisor_exits(data)[-5:]}

    def _lifecycle_view(self, data, row, task=None, *, db=None):
        """监督生命周期分层：平台受理、监督建立、作者启动、正式收稿、下一任务领取、监督退出。"""
        flags = self._recovery_flags(data, row, task)
        runtime = self._runtime(data)
        watch = data.get('dispatch_watch') if isinstance(data.get('dispatch_watch'), dict) else {}
        last_exit = self._last_supervisor_exit(data)
        tasks = data.get('tasks') or []
        accepted_task = None
        for item in ([task] if task is not None else [flags.get('next_task'), *reversed(tasks)]):
            if isinstance(item, dict) and (item.get('platform_acceptance') or item.get('claimed_at')):
                accepted_task = item
                break
        acceptance = (accepted_task or {}).get('platform_acceptance') if accepted_task else None
        accepted = {'known': bool(accepted_task and (acceptance or accepted_task.get('claimed_at'))),
                    'at': (acceptance or {}).get('at') or (accepted_task or {}).get('claimed_at'),
                    'by': (acceptance or {}).get('by') or (accepted_task or {}).get('claim_agent'),
                    'dispatcher': (acceptance or {}).get('dispatcher'),
                    'generation': (acceptance or {}).get('generation'),
                    'task_id': (accepted_task or {}).get('id'),
                    'task_code': (self._task_code(db, row, accepted_task)
                                  if accepted_task is not None and db is not None
                                  else (accepted_task or {}).get('code')),
                    'mode': 'claim'}
        established_at = watch.get('established_at')
        supervisor_established = {'known': bool(established_at),
                                  'at': established_at,
                                  'supervisor_id': watch.get('supervisor_id'),
                                  'generation': int(watch.get('generation') or 0),
                                  'state': watch.get('state'),
                                  'takeover_generation': watch.get('takeover_generation')}
        start_task = task or self._target_task_for(data, row, task, flags) or self._last_received_task(data)
        evidence = self._author_evidence(data, start_task)
        started_at = evidence.get('author_started_at')
        author_started = {'known': bool(evidence.get('author_started') and started_at),
                          'at': started_at, 'session': evidence.get('author_session'),
                          'source': 'plugin_report' if started_at else 'unknown',
                          'task_id': (start_task or {}).get('id')}
        # 生命周期保留上一批回执作为历史节点，但明确标注归属。当前任务状态只看本任务回执。
        receipt_task = task if task and task.get('state') == 'received' and task.get('receipt') else self._last_received_task(data)
        receipt = (receipt_task or {}).get('receipt') or {}
        received = {'known': bool(receipt_task), 'at': receipt.get('at') or (receipt_task or {}).get('received_at'),
                    'for_current_task': bool(task and receipt_task and receipt_task['id'] == task['id']),
                    'task_id': (receipt_task or {}).get('id'),
                    'task_code': (self._task_code(db, row, receipt_task)
                                  if receipt_task is not None and db is not None
                                  else (receipt_task or {}).get('code')),
                    'receipt_id': receipt.get('receipt_id'), 'agent': receipt.get('agent')}
        next_task = flags.get('next_task')
        next_claimed = {'known': bool(flags['next_task_claimed']),
                        'at': (next_task or {}).get('claimed_at'),
                        'task_id': (next_task or {}).get('id'),
                        'task_code': (self._task_code(db, row, next_task)
                                      if next_task is not None and db is not None
                                      else (next_task or {}).get('code')),
                        'by': ((next_task or {}).get('platform_acceptance') or {}).get('by')
                        or (next_task or {}).get('claim_agent'),
                        'generation': (next_task or {}).get('dispatch_generation')}
        exited = {'known': bool(last_exit), 'at': (last_exit or {}).get('exited_at'),
                  'reason': (last_exit or {}).get('exit_reason'),
                  'reason_label': (last_exit or {}).get('exit_reason_label'),
                  'generation': (last_exit or {}).get('generation'),
                  'supervisor_id': (last_exit or {}).get('supervisor_id'),
                  'last_confirmed_sequence': (last_exit or {}).get('last_confirmed_sequence'),
                  'interrupted': bool((last_exit or {}).get('interrupted')),
                  'source': (last_exit or {}).get('exit_source'),
                  'reported_by': (last_exit or {}).get('reported_by')}
        situation = self._situation_view(data, row, task, db=db,
                                         watch=self._current_watch(data), last_exit=last_exit)
        return {'platform_accepted': accepted,
                'supervisor_established': supervisor_established,
                'author_started': author_started,
                'receipt_received': received,
                'next_task_claimed': next_claimed,
                'supervisor_exited': exited,
                'dispatch_delivery': situation.get('dispatch_delivery'),
                'recovery_situation': situation,
                'supervisor_generation': flags['supervisor_generation'],
                'resume_generation': flags['resume_generation'],
                'dispatcher': self._current_dispatcher(data, data.get('conversation')),
                'takeover_generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
                'at': int(time.time())}

    def _waiting_view(self, data, row, task=None, *, db=None, next_action=None):
        """平台侧只读等待诊断：只看平台事实；宿主等待工具与在线状态不由平台伪造。"""
        flags = self._recovery_flags(data, row, task)
        runtime = self._runtime(data)
        watch = self._current_watch(data)
        last_exit = self._last_supervisor_exit(data)
        pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
        stop = user_stop_state(data)
        tasks = data.get('tasks') or []
        target_task = self._target_task_for(data, row, task, flags) or task
        unfinished = [item for item in tasks if item.get('state') in ACTIVE_TASKS]
        has_unfinished = bool(unfinished or flags.get('next_task'))
        current = self._current_dispatcher(data, data.get('conversation'))
        author = (target_task or {}).get('agent')
        host_sender = ((watch or {}).get('host_sender')
                       or (last_exit or {}).get('host_sender'))
        supervisor_id = ((watch or {}).get('supervisor_id')
                         or (last_exit or {}).get('supervisor_id'))
        state = 'idle'
        reason_code = 'IDLE'
        reason = '当前没有待处理任务'
        expected = {'role': 'dispatcher', 'agent_id': current}
        waiting_since = None
        supervisor_valid = bool(watch)
        waiting_host = False
        if row.status == 'released':
            state, reason_code, reason = 'released', 'RUN_RELEASED', '本轮已放行，无需继续推进'
            expected = {'role': None, 'agent_id': None}
        elif stop.get('stopped'):
            state, reason_code = 'user_stopped', 'USER_STOPPED'
            reason = '用户已明确叫停：不会自动解锁，需用户明确继续'
            expected = {'role': 'user', 'agent_id': None}
            waiting_since = pause.get('at') or stop.get('at')
        elif row.status == 'paused':
            state = 'paused'
            blocked = (pause.get('blocked_by') or flags.get('blocked_by') or [])
            reason_code = blocked[0] if blocked else 'PAUSED'
            reason = '轮次暂停：' + ('、'.join(blocked) if blocked else (pause.get('message') or '等待恢复'))
            if data.get('waiting_material'):
                expected = {'role': 'material', 'agent_id': author}
            elif task is not None and task.get('agent'):
                expected = {'role': 'author', 'agent_id': author}
            else:
                expected = {'role': 'dispatcher', 'agent_id': current}
            waiting_since = pause.get('at') or runtime.get('at')
        elif row.status != 'running':
            state, reason_code, reason = row.status, 'RUN_CLOSED', '本轮已结束'
            expected = {'role': None, 'agent_id': None}
        elif watch is not None and has_unfinished:
            running_or_claimed = bool(target_task and target_task.get('state') in ACTIVE_TASKS
                                      and target_task.get('claimed_at'))
            if running_or_claimed:
                state, reason_code = 'waiting_author', 'AWAITING_AUTHOR_DELIVERY'
                reason = '监督有效，等待作者按当前绑定交稿'
                expected = {'role': 'author', 'agent_id': author}
                waiting_since = (target_task or {}).get('claimed_at') or watch.get('at')
            else:
                state, reason_code = 'waiting_dispatch', 'AWAITING_NEXT_TASK_CLAIM'
                reason = '监督有效，等待调度者领取下一任务'
                expected = {'role': 'dispatcher', 'agent_id': current}
                waiting_since = (flags.get('next_task') or {}).get('assigned_at') or watch.get('at')
        elif watch is not None:
            state, reason_code, reason = 'supervised', 'SUPERVISED', '监督有效，当前没有未完成任务'
            expected = {'role': 'author', 'agent_id': author}
            waiting_since = watch.get('at')
        elif has_unfinished:
            supervisor_valid = False
            interrupted = bool(last_exit and last_exit.get('interrupted'))
            waiting_host = interrupted
            if interrupted:
                state = 'waiting_host'
                reason_code = ('HOST_SESSION_NOT_READY'
                               if last_exit.get('exit_reason') in ('owner_released', 'host_restart')
                               else 'SUPERVISOR_INTERRUPTED')
                reason = ('监督已中断：' + (last_exit.get('exit_reason_label') or '未知')
                          + '；等待宿主恢复或当前调度者重新登记监督')
                expected = {'role': 'host', 'agent_id': host_sender or current}
                waiting_since = last_exit.get('exited_at')
            else:
                state, reason_code = 'no_executor', 'NO_ACTIVE_SUPERVISOR'
                exit_reason = (last_exit or {}).get('exit_reason')
                if exit_reason == 'manual_stop':
                    reason_code = 'SUPERVISOR_MANUAL_STOP'
                    reason = ('监督已手动停止：不会自动重建或解锁，不自动领取下一任务，'
                              '需当前调度者重新登记监督')
                elif exit_reason == 'normal':
                    reason_code = 'SUPERVISOR_EXITED_NORMALLY'
                    reason = '监督已正常结束；仍有未完成任务，不会自动重建，需当前调度者重新登记监督'
                elif exit_reason == 'dispatch_failed':
                    reason_code = 'DISPATCH_FAILED'
                    reason = '监督因无法派发而退出；不会自动重建，需当前调度者重新登记监督'
                elif exit_reason == 'user_stop':
                    reason_code = 'SUPERVISOR_USER_STOP_REPORTED'
                    reason = '宿主侧上报用户叫停；平台不会据此自动解锁或重建监督'
                else:
                    reason = ('当前没有有效监督：' + (last_exit.get('exit_reason_label')
                                                   if last_exit else '尚未登记')
                              + '；不自动领取下一任务')
                expected = {'role': 'dispatcher', 'agent_id': current}
                waiting_since = ((last_exit or {}).get('exited_at')
                                 or (flags.get('next_task') or {}).get('assigned_at'))
        else:
            state, reason_code, reason = 'idle', 'IDLE', '当前没有待处理任务'
            expected = {'role': 'dispatcher', 'agent_id': current}
        business = self._last_business_change(data, row, flags, watch, last_exit, pause)
        next_action = next_action or {
            'waiting_host': '等待宿主恢复或当前调度者重新登记监督；恢复前不自动领取下一任务',
            'no_executor': '当前无有效监督；请当前调度者重新登记监督后继续',
            'waiting_author': '等待作者按当前绑定交稿；监督有效，收稿后按规则推进',
            'waiting_dispatch': '请当前调度者按当前绑定领取下一任务',
            'user_stopped': '用户已明确叫停：等待用户明确继续，不自动解锁',
            'paused': '等待阻塞解除；人工交稿仍可收，自动推进须满足条件',
            'released': '本轮已放行', 'idle': '当前没有待处理任务',
            'supervised': '监督有效；等待下一步业务事件'}.get(state, '等待下一步业务事件')
        if state == 'no_executor':
            exit_reason = (last_exit or {}).get('exit_reason')
            next_action = {
                'manual_stop': ('监督已手动停止；不会自动重建或解锁，不自动领取下一任务，'
                                '需当前调度者重新登记监督'),
                'normal': ('监督已正常结束；仍有未完成任务，不自动领取下一任务，'
                           '需当前调度者重新登记监督'),
                'dispatch_failed': ('监督因无法派发而退出；不自动领取下一任务，'
                                    '需当前调度者重新登记监督'),
                'user_stop': '宿主侧上报用户叫停；平台停机以轮次停止状态为准，不自动解锁或重建',
            }.get(exit_reason, next_action)
        # 派工投递单独列事实：等待状态仍由既有平台口径决定，投递是否送达/未知不改变等待结论。
        delivery = self._dispatch_delivery_view(data, target_task, db=db, row=row)
        situation = self._situation_view(data, row, task, db=db, watch=watch,
                                         last_exit=last_exit)
        return {'state': state, 'reason_code': reason_code, 'reason': reason,
                'since': waiting_since, 'task_id': (target_task or {}).get('id'),
                'task_code': (self._task_code(db, row, target_task)
                              if target_task is not None and db is not None
                              else (target_task or {}).get('code')),
                'episode_id': (data.get('request') or {}).get('episode_id'),
                'dispatch_delivery': delivery,
                'recovery_situation': situation,
                'supervisor_valid': supervisor_valid,
                'supervisor_generation': flags['supervisor_generation'],
                'waiting_host': waiting_host,
                'expected_reply_from': expected,
                'responsible': {'dispatcher': current, 'author': author,
                                'supervisor': supervisor_id, 'host_sender': host_sender},
                'next_action': next_action,
                'last_business_change': business,
                'last_confirmed_sequence': ((watch or {}).get('last_confirmed_sequence')
                                            or (last_exit or {}).get('last_confirmed_sequence')),
                'host_wait_known': False,
                'host_wait': {'known': False,
                              'reason': '平台不接收宿主等待工具调用、在线状态和等待时限；由插件本地记录'},
                'source': 'platform', 'dispatcher_online_known': False,
                'unfinished_count': len(unfinished),
                'at': int(time.time())}

    def _last_business_change(self, data, row, flags, watch, last_exit, pause):
        """最后一次平台业务变化：通知、收稿、领取、暂停或监督事件中最新的一项。"""
        choices = []
        for notice in data.get('recovery_notices') or []:
            if isinstance(notice, dict):
                choices.append((int(notice.get('at_ms') or 0) or int(notice.get('at') or 0) * 1000,
                                'notice', notice))
        for item in data.get('tasks') or []:
            if item.get('received_at'):
                choices.append((int(item['received_at']) * 1000, 'receipt', item))
            if item.get('claimed_at'):
                choices.append((int(item['claimed_at']) * 1000, 'claim', item))
        if pause.get('at'):
            choices.append((int(pause['at']) * 1000, 'pause', pause))
        if watch and watch.get('at'):
            choices.append((int(watch['at']) * 1000, 'supervisor', watch))
        if last_exit and last_exit.get('exited_at'):
            choices.append((int(last_exit['exited_at']) * 1000, 'supervisor_exit', last_exit))
        if not choices:
            return {'known': False, 'at': None, 'event': None, 'task_id': None}
        at_ms, kind, item = max(choices, key=lambda pair: pair[0])
        task_id = None
        if isinstance(item, dict):
            task_id = item.get('task_id') or item.get('id')
        return {'known': True, 'at': at_ms // 1000, 'event': kind,
                'task_id': task_id,
                'notice_id': item.get('notice_id') if kind == 'notice' else None,
                'source': 'platform'}

    def _retire_pending_notices(self, data, *, keep_audience, reason='takeover'):
        """接管/管理员重建后旧调度者的待领通知不再投递；快照保留当前事实。"""
        now = int(time.time())
        for notice in data.get('recovery_notices') or []:
            if not isinstance(notice, dict):
                continue
            if notice.get('acked_at') or (notice.get('consumed') or {}).get('at'):
                continue
            audience = self._notice_audience(notice)
            if audience == keep_audience:
                continue
            delivery = notice.get('delivery') if isinstance(notice.get('delivery'), dict) else {}
            if delivery.get('state') == 'superseded':
                continue
            notice['delivery'] = {**delivery, 'state': 'superseded', 'result': reason,
                                  'superseded_at': now}
            notice['delivery_result'] = reason

    def _record_supervisor_exit_notice(self, data, row, record, *, db=None, trigger='watch_exit'):
        """监督退出写可恢复通知；同一代次同原因的退出只通知一次。"""
        if not record:
            return None
        key = '%s|%s|%s|supervisor_exit|%s|%s' % (
            row.id, '-', record.get('generation'), record.get('exit_reason'),
            record.get('exited_at'))
        existing = next((item for item in data.get('recovery_notices') or []
                         if item.get('dedupe_key') == key), None)
        if existing is not None:
            return existing
        return self._record_notice(
            data, row, 'supervisor_exit', trigger=trigger, source='platform', db=db,
            dedupe_key=key,
            extra={'supervisor_exit': record,
                   'exit_reason': record.get('exit_reason'),
                   'exit_reason_label': record.get('exit_reason_label'),
                   'interrupted': bool(record.get('interrupted')),
                   'waiting_host': bool(record.get('interrupted')),
                   'reason_code': ('SUPERVISOR_INTERRUPTED' if record.get('interrupted')
                                   else None)})

    def _detect_supervisor_interruption(self, data, row, trigger, *, db=None, now=None,
                                        persist=False):
        """活动监督 + 未完任务 + 静默超时/代次丢失：补记监督中断，返回等待宿主恢复。"""
        if row.status != 'running' or user_stop_state(data).get('stopped'):
            return None
        watch = self._current_watch(data)
        if watch is None:
            return None
        flags = self._recovery_flags(data, row)
        tasks = data.get('tasks') or []
        unfinished = any(item.get('state') in ACTIVE_TASKS for item in tasks)
        if not (unfinished or flags.get('next_task')):
            return None
        now = int(now or time.time())
        last_seen = int(watch.get('last_seen_at') or watch.get('at') or 0)
        stale = bool(last_seen and now - last_seen > SUPERVISOR_STALE_SECONDS)
        takeover_lost = int(watch.get('takeover_generation') or 0) < int(
            (data.get('dispatch_owner') or {}).get('takeovers') or 0)
        runtime_generation = int(self._runtime(data).get('supervisor_generation') or 0)
        generation_lost = bool(runtime_generation
                               and runtime_generation != int(watch.get('generation') or 0))
        if not (stale or takeover_lost or generation_lost):
            return None
        reason = 'unknown'
        sequence = watch.get('last_confirmed_sequence')
        if sequence is None:
            sequence = int(watch.get('last_sequence') or 0) or None
        if sequence is None:
            # 平台最后确认到的轮次序号：用于说明退出前看到的位置，不冒充作者已交稿序号。
            sequence = int(getattr(row, 'version', 0) or 0) or None
        record = self._record_supervisor_exit(
            data, watch, reason=reason, at=now, source='detected:%s' % trigger,
            reported_by='platform', last_confirmed_sequence=sequence, interrupted=True)
        self._record_supervisor_exit_notice(data, row, record, db=db,
                                            trigger='supervisor_interrupted:%s' % trigger)
        if persist:
            self.database.change(row, data)
            if db is not None:
                self._notify_after_commit(db, row.id)
        return record

    def _feed_visible(self, data, conversation, payload):
        """恢复通知只投当前有权调度者：接管后旧父会话不再接收，原负责人/作者不能越权订阅。"""
        current = self._current_dispatcher(data, data.get('conversation'))
        if not nonempty_text(conversation):
            return False
        if conversation == current:
            return True
        declared = self._dispatcher_id(payload)
        if declared is None or declared != current:
            return False
        watch = self._current_watch(data)
        return bool(watch and watch.get('supervisor_id') == conversation)

    def _recovery_feed(self, conversation, payload, since, *, with_snapshot=False):
        """按游标取恢复通知：只投当前调度者，待领可补收，目标轮次与事件可区分。"""
        payload = payload or {}
        since_key = recovery_cursor_key(since)
        with self.lock, self.database.transaction() as db:
            rows = self.database.list(db, RUN_KIND)
            wanted = None
            run_ref = (payload.get('run_id') or payload.get('task_id')
                       or payload.get('run_code') or payload.get('task_code'))
            if run_ref:
                wanted = self._locate_run(db, run_ref, payload)
                if wanted is None:
                    raise self._recovery_run_missing()
            visible = []
            for row in rows:
                if wanted is not None and row.id != wanted.id:
                    continue
                if not self._feed_visible(row.data or {}, conversation, payload):
                    continue
                if payload.get('project_id') is not None and row.parent != payload.get('project_id'):
                    continue
                visible.append(row)
            # 重连时识别“活动监督 + 未完任务 + 静默超时/代次丢失”；只补记事实，不自动解锁或领取。
            for row in visible:
                data = deepcopy(row.data or {})
                if self._detect_supervisor_interruption(data, row, 'reconnect', db=db,
                                                        persist=True):
                    row.data = data
            event_rows = []
            pending_rows = []
            all_notices = []
            target_run_id = wanted.id if wanted is not None else None
            target_task_id = None
            target_view = None
            for row in visible:
                data = row.data or {}
                current = self._current_dispatcher(data, data.get('conversation'))
                target_task = None
                if payload.get('task_id') or payload.get('task_code'):
                    try:
                        target_task = self._task(data, payload.get('task_id') or payload.get('task_code'),
                                                 db, run_id=row.id)
                    except DramaError:
                        target_task = None
                if target_task is None:
                    target_task = self._target_task_for(
                        data, row, None, self._recovery_flags(data, row))
                row_target_task_id = (target_task or {}).get('id')
                if target_run_id == row.id:
                    target_task_id = row_target_task_id
                notices = [item for item in (data.get('recovery_notices') or [])
                           if isinstance(item, dict)]
                for notice in notices:
                    key = recovery_cursor_key(notice.get('cursor'))
                    if key is None:
                        continue
                    audience = self._notice_audience(notice) or current
                    if audience != current:
                        continue
                    all_notices.append((key, notice, row, current, row_target_task_id))
                pending = self._pending_notices(data, current)
                pending_rows.append((row, current, pending, row_target_task_id))
            all_notices.sort(key=lambda item: item[0])
            known = {key for key, *_ in all_notices}
            baseline = recovery_cursor_key(RECOVERY_CURSOR_BASE)
            reset = True
            if since_key is not None and (since_key in known or since_key == baseline):
                reset = False
            if since_key is None:
                reset = True
            target = None
            if wanted is not None:
                data = wanted.data or {}
                target = self._target_view(data, wanted, None, db=db)
                if target_task_id is not None:
                    target['task_id'] = target_task_id
                    target_task_obj = next((item for item in data.get('tasks') or []
                                            if item.get('id') == target_task_id), None)
                    target['task_code'] = (self._task_code(db, wanted, target_task_obj)
                                           if target_task_obj is not None else target.get('task_code'))
                    target['phase'] = (target_task_obj or {}).get('phase') or target.get('phase')
                    target['name'] = (target_task_obj or {}).get('name') or target.get('name')
                    target['state'] = (target_task_obj or {}).get('state') or target.get('state')
                    target['claimed'] = bool((target_task_obj or {}).get('claimed_at'))
                    target['agent'] = (target_task_obj or {}).get('agent') or target.get('agent')
            def event_payload(key, notice, row, current, target_task_id):
                item = dict(notice)
                item['is_target'] = bool(
                    target_run_id in (None, row.id)
                    and (target_task_id is None or notice.get('task_id') in (None, target_task_id)))
                item['target_task_id'] = target_task_id
                item['recipient'] = current
                data = row.data or {}
                if notice.get('event') == 'task_interrupted':
                    active = next((entry for entry in data.get('tasks') or []
                                   if entry.get('id') == notice.get('task_id')), {})
                    failure = notice.get('interruption') or {}
                    item['interruption_current'] = bool(
                        failure.get('report_id') and active.get('state') in ACTIVE_TASKS
                        and (active.get('interruption') or {}).get('report_id') == failure['report_id'])
                summary = item.get('recovery') or {}
                # 恢复事件也带齐“是否暂停、被什么阻塞、能否推进”，与恢复查询同一口径；
                # 运行中 auto_resume_allowed=false 只是“暂停后能否自动续跑”的语义。
                if item.get('state') is None:
                    item['state'] = summary.get('state')
                if 'paused' not in item:
                    item['paused'] = row.status == 'paused'
                if item.get('blocked_by') is None:
                    item['blocked_by'] = summary.get('blocked_by') or []
                if item.get('blockers') is None:
                    item['blockers'] = summary.get('blockers') or []
                if item.get('auto_resume_allowed') is None:
                    item['auto_resume_allowed'] = summary.get('auto_resume_allowed')
                if item.get('eligibility') is None:
                    event_task = next((entry for entry in data.get('tasks') or []
                                       if entry.get('id') == target_task_id), None)
                    item['eligibility'] = self._eligibility_view(
                        data, row, event_task, summary)
                if item.get('waiting') is None:
                    item['waiting'] = summary.get('waiting')
                if item.get('lifecycle') is None:
                    item['lifecycle'] = summary.get('lifecycle')
                if item.get('supervisor') is None:
                    item['supervisor'] = summary.get('supervisor')
                if item.get('target') is None:
                    item['target'] = target if target is not None else summary.get('target')
                return item
            missed = []
            if reset or (with_snapshot and payload.get('replay_unacked') is True):
                for row, current, pending, target_task_id in pending_rows:
                    for notice in pending:
                        key = recovery_cursor_key(notice.get('cursor'))
                        if key is None:
                            continue
                        missed.append(event_payload(key, notice, row, current, target_task_id))
                missed.sort(key=lambda item: recovery_cursor_key(item.get('cursor')) or (0, '', 0))
            else:
                for key, notice, row, current, target_task_id in all_notices:
                    if key <= since_key or notice.get('acked_at') or (notice.get('consumed') or {}).get('at'):
                        continue
                    if target_run_id is not None and notice.get('run_id') != target_run_id:
                        continue
                    delivery = notice.get('delivery') if isinstance(notice.get('delivery'), dict) else {}
                    if delivery.get('state') == 'superseded':
                        continue
                    missed.append(event_payload(key, notice, row, current, target_task_id))
            runs = []
            if with_snapshot or reset:
                for row in visible:
                    if row.status not in ('running', 'paused'):
                        continue
                    data = row.data or {}
                    tasks = data.get('tasks') or []
                    pause = data.get('pause') if isinstance(data.get('pause'), dict) else {}
                    pause_task = next((item for item in tasks
                                       if item.get('id') == pause.get('task_id')), None)
                    current = self._current_dispatcher(data, data.get('conversation'))
                    summary = self._recovery_summary(data, row, pause_task, db=db)
                    target_here = self._target_view(data, row, pause_task, db=db)
                    runs.append({'run_id': row.id, 'run_code': self._run_code(db, row),
                                 'episode_id': (data.get('request') or {}).get('episode_id'),
                                 'status': row.status,
                                 'stage': self._stage_inference(data)['stage'],
                                 'dispatcher': current,
                                 'recipient': current,
                                 'is_target': bool(target_run_id in (None, row.id)),
                                 'target': target_here,
                                 'dispatch_generation': max(
                                     [int(item.get('dispatch_generation') or 0) for item in tasks]
                                     or [0]),
                                 'takeover_generation': int(
                                     (data.get('dispatch_owner') or {}).get('takeovers') or 0),
                                 'recovery_state': self._recovery_state(data, row, pause_task),
                                 'recovery': summary,
                                 'state': summary.get('state'),
                                 'paused': row.status == 'paused',
                                 'blocked_by': summary.get('blocked_by') or [],
                                 'blockers': summary.get('blockers') or [],
                                 'auto_resume_allowed': summary.get('auto_resume_allowed'),
                                 'eligibility': self._eligibility_view(data, row, pause_task, summary),
                                 'waiting': summary.get('waiting'),
                                 'lifecycle': summary.get('lifecycle'),
                                 'supervisor': summary.get('supervisor'),
                                 'notifications': summary.get('notifications'),
                                 'next_action': summary.get('next_action')})
            cursor_key = all_notices[-1][0] if all_notices else baseline
            cursor_text = all_notices[-1][1].get('cursor') if all_notices else RECOVERY_CURSOR_BASE
            ack_choices = []
            pending_count = 0
            for row, current, pending, target_task_id in pending_rows:
                pending_count += len(pending)
                ack = (row.data or {}).get('recovery_ack') if isinstance(
                    (row.data or {}).get('recovery_ack'), dict) else {}
                if ack.get('cursor'):
                    ack_choices.append((recovery_cursor_key(ack.get('cursor')) or (0, '', 0),
                                        ack.get('cursor')))
            ack_cursor = max(ack_choices)[1] if ack_choices else None
            recipient = conversation
            if visible and conversation not in (
                    self._current_dispatcher(visible[0].data or {},
                                             (visible[0].data or {}).get('conversation')),):
                recipient = self._current_dispatcher(visible[0].data or {},
                                                     (visible[0].data or {}).get('conversation'))
            return {'reset': reset, 'snapshot': runs, 'events': missed,
                    'cursor': cursor_text,
                    'acked_cursor': ack_cursor,
                    'pending_count': pending_count,
                    'recipient': recipient,
                    'target': target,
                    'known_cursor_found': bool(since_key is not None and since_key in known)}

    def _recovery_check(self, conversation, payload):
        """恢复通道的同步校验：只能订阅当前对话可见的轮次，错误在建立连接前返回。"""
        payload = payload or {}
        if not nonempty_text(conversation):
            raise DramaError('INVALID_ARGUMENT', '恢复通知须绑定当前 Harness 对话', field='conversation')
        with self.lock, self.database.transaction() as db:
            if payload.get('run_id'):
                row = self._locate_run(db, payload.get('run_id'), payload)
                if row is None or not self._feed_visible(row.data or {}, conversation, payload):
                    raise self._recovery_run_missing()
        return {'ok': True}

    def _mark_notices_delivered(self, conversation, payload, notice_ids, run_id=None):
        """记录 SSE 投递结果；投递不等于消费，确认前仍保留待领。"""
        payload = payload or {}
        notice_ids = {item for item in (notice_ids or []) if item}
        if not notice_ids:
            return None
        with self.lock, self.database.transaction() as db:
            row = self._locate_run(db, run_id or payload.get('run_id'), payload) if (
                run_id or payload.get('run_id')) else None
            if row is None:
                return None
            data = deepcopy(row.data)
            if not self._feed_visible(data, conversation, payload):
                return None
            current = self._current_dispatcher(data, data.get('conversation'))
            now = int(time.time())
            changed = False
            for notice in data.get('recovery_notices') or []:
                if not isinstance(notice, dict):
                    continue
                if (notice.get('notice_id') or notice.get('cursor')) not in notice_ids:
                    continue
                if (self._notice_audience(notice) or current) != current:
                    continue
                delivery = notice.get('delivery') if isinstance(notice.get('delivery'), dict) else {}
                if delivery.get('state') == 'superseded':
                    continue
                attempts = int(delivery.get('attempts') or 0) + 1
                notice['delivery'] = {**delivery, 'state': 'delivered', 'attempts': attempts,
                                      'last_attempt_at': now,
                                      'delivered_at': delivery.get('delivered_at') or now,
                                      'result': 'sent', 'channel': 'sse',
                                      'recipient': current}
                changed = True
            if changed:
                self.database.change(row, data)
            return changed

    def _ack_notices(self, run_id, conversation, payload):
        """消费确认：只允许当前调度者确认自己的待领通知；幂等，可按游标或通知编号。"""
        payload = payload or {}
        run_ref = run_id or payload.get('run_id')
        with self.lock, self.database.transaction() as db:
            row = self._locate_run(db, run_ref, payload)
            if row is None:
                raise self._recovery_run_missing()
            data = deepcopy(row.data)
            current = self._current_dispatcher(data, data.get('conversation'))
            declared = self._dispatcher_id(payload)
            watch = self._current_watch(data)
            allowed = (conversation == current
                       or (declared == current and watch is not None
                           and watch.get('supervisor_id') == conversation))
            if not allowed:
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '通知只可由当前有权调度者确认；接管后旧父会话不能消费',
                                 409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                             'current_dispatcher': current,
                                             'next_action': '请由当前调度者重新订阅并确认通知'})
            if declared is not None and declared != current:
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '调度会话不符：请用当前调度者身份确认通知',
                                 409, extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                             'current_dispatcher': current,
                                             'next_action': '请由当前调度者重新订阅并确认通知'})
            cursor = payload.get('cursor')
            cursor_key = recovery_cursor_key(cursor) if cursor is not None else None
            if cursor is not None and cursor_key is None:
                raise DramaError('INVALID_ARGUMENT', '确认游标不可识别', field='cursor')
            ids = {item for item in (payload.get('notice_ids') or []) if item}
            if ids:
                ids = {str(item) for item in ids}
            now = int(time.time())
            acked = []
            for notice in data.get('recovery_notices') or []:
                if not isinstance(notice, dict):
                    continue
                if notice.get('acked_at') or (notice.get('consumed') or {}).get('at'):
                    continue
                if (self._notice_audience(notice) or current) != current:
                    continue
                delivery = notice.get('delivery') if isinstance(notice.get('delivery'), dict) else {}
                if delivery.get('state') == 'superseded':
                    continue
                notice_ref = notice.get('notice_id') or notice.get('cursor')
                if ids and str(notice_ref) not in ids:
                    continue
                if cursor_key is not None:
                    key = recovery_cursor_key(notice.get('cursor'))
                    if key is None or key > cursor_key:
                        continue
                acked.append(notice)
            for notice in acked:
                delivery = notice.get('delivery') if isinstance(notice.get('delivery'), dict) else {}
                notice.update(acked_at=now, acked_by=conversation,
                              consumed={'at': now, 'by': conversation,
                                        'cursor': notice.get('cursor')},
                              delivery={**delivery, 'state': 'acked', 'result': 'acked',
                                        'recipient': current})
            previous_ack = data.get('recovery_ack') if isinstance(
                data.get('recovery_ack'), dict) else {}
            ack_cursor = previous_ack.get('cursor')
            if acked:
                latest = max(acked, key=lambda item: recovery_cursor_key(
                    item.get('cursor')) or (0, '', 0))
                ack_cursor = latest.get('cursor')
                if (recovery_cursor_key(previous_ack.get('cursor')) or (0, '', 0)) > recovery_cursor_key(ack_cursor):
                    ack_cursor = previous_ack['cursor']
                data['recovery_ack'] = {'cursor': ack_cursor, 'at': now, 'by': conversation,
                                        'takeover_generation': int(
                                            (data.get('dispatch_owner') or {}).get('takeovers') or 0)}
                history = data.get('recovery_ack_history') if isinstance(
                    data.get('recovery_ack_history'), list) else []
                data['recovery_ack_history'] = (history + [{
                    'cursor': ack_cursor, 'at': now, 'by': conversation,
                    'acked_notice_ids': [item.get('notice_id') or item.get('cursor')
                                         for item in acked]}])[-20:]
                self.database.change(row, data)
            pending = self._pending_notices(data, current)
            return {'run_id': row.id,
                    'run_code': self._run_code(db, row),
                    'acked': len(acked),
                    'acked_notice_ids': [item.get('notice_id') or item.get('cursor')
                                         for item in acked],
                    'acked_cursor': ack_cursor,
                    'cursor': data.get('recovery_cursor'),
                    'pending_count': len(pending),
                    'recipient': current,
                    'target': self._target_view(data, row, None, db=db),
                    'consumed': bool(acked),
                    'next_action': ('通知已确认；继续按当前任务推进' if acked
                                    else '没有可确认的待领通知；请核对游标或由当前调度者订阅')}

    def _parse_cursor(self, value):
        key = recovery_cursor_key(value)
        return key

    def _record_watch_event(self, data, row, payload, *, event, result, extra=None):
        self._dispatch_event(
            data, None, payload, event=event, result=result, persist=True,
            channel=delivery_channel(payload), db=None, row=row,
            extra={'supervisor_id': (data.get('dispatch_watch') or {}).get('supervisor_id'),
                   'supervisor_generation': (data.get('dispatch_watch') or {}).get('generation'),
                   'supervisor_exit': (data.get('dispatch_watch') or {}).get('state') == 'exited',
                   **(extra or {})})

    def _pending_reassigns(self, data):
        items = data.get('reassign_pending')
        if isinstance(items, dict):
            items = [items]
        return [item for item in items or [] if isinstance(item, dict)]

    def _active_pending_reassign(self, data, pending_id=None, *, task_id=None):
        now = int(time.time())
        for item in self._pending_reassigns(data):
            if task_id is not None and item.get('task_id') != task_id:
                continue
            if item.get('status') != 'pending_target_confirm':
                continue
            if int(item.get('expires_at') or 0) <= now:
                continue
            if pending_id is None or item.get('pending_id') == pending_id:
                return item
        return None

    @staticmethod
    def _reassign_target_info(data, task, payload):
        """核对改派目标：真实 ID 与宿主核实结果为准，展示名不授予权限。"""
        target = optional_id(payload.get('reassign_to'))
        display_name = optional_id(payload.get('reassign_display_name'))
        label_only = bool(display_name and not target)
        if label_only:
            if payload.get('confirm_required') is not True:
                raise DramaError('INVALID_ARGUMENT', '仅提供显示名时必须带 confirm_required=true 等待目标本人确认',
                                 field='confirm_required')
            target = display_name
        resolution = payload.get('target_resolution')
        resolution = resolution if isinstance(resolution, dict) else None
        verified = None
        if resolution is not None:
            agent_id = optional_id(resolution.get('agent_id'))
            if resolution.get('verified') is True and agent_id and target and agent_id == target:
                verified = True
            elif resolution.get('verified') is False or (agent_id and target and agent_id != target):
                verified = False
            else:
                verified = None
        return {'target': target, 'display_name': display_name,
                'label_only': label_only,
                'verified': verified, 'resolution': resolution,
                'resolution_source': optional_id((resolution or {}).get('source')
                                                 or (resolution or {}).get('resolution_source'))}

    def _reviewer_identities(self, data):
        identities = set((data or {}).get('historical_reviewers') or [])
        for role, agent in (data.get('agents') or {}).items():
            if str(role).startswith('review') and optional_id(agent):
                identities.add(optional_id(agent))
        for task in (data or {}).get('tasks') or []:
            if task.get('phase') in REVIEW_PHASES and optional_id(task.get('agent')):
                identities.add(optional_id(task.get('agent')))
        return identities

    def _target_problem(self, data, task, target, target_info, *, pending=False):
        """改派目标核验：真实、非审核员、非当前作者、无其他活动任务。"""
        target = optional_id(target)
        if not target:
            raise DramaError('INVALID_ARGUMENT', '请提供接手会话或展示名', field='reassign_to')
        if target in self._reviewer_identities(data):
            raise DramaError('SCOPE_MISMATCH', '本轮独立审核人不能接手创作', 403,
                             extra={'reason_code': 'TARGET_IS_REVIEWER',
                                    'next_action': '请改派给其他创作会话；独立审核人保持隔离'})
        if optional_id(task.get('agent')) == target:
            return 'current'
        busy = next((item for item in data.get('tasks') or []
                     if item is not task and item.get('agent') == target
                     and item.get('state') in ACTIVE_TASKS), None)
        if busy is not None:
            raise DramaError('CONFLICT', '接手人已有本轮未完成任务，请先完成或另选接手人', 409,
                             extra={'reason_code': 'TARGET_BUSY',
                                    'task_id': busy.get('id'),
                                    'next_action': '请等待该任务完成或另选接手人'})
        return None

    def _apply_writer_change(self, data, task, target, *, target_info, reason, by,
                             previous=None, pending=False):
        """原子更新作者、成员与旧稿失效状态；真实接手会话与展示名分开保存。"""
        previous = previous or task.get('agent')
        now = int(time.time())
        task.setdefault('original_agent', previous)
        change = {'from': previous, 'to': target, 'by': by, 'reason': reason, 'at': now,
                  'to_display_name': target_info.get('display_name'),
                  'from_display_name': task.get('agent_display_name'),
                  'previous_claimed_at': task.get('claimed_at'),
                  'target_verified': target_info.get('verified'),
                  'resolution_source': target_info.get('resolution_source'),
                  'pending': False}
        task.setdefault('writer_changes', []).append(change)
        for entry in task.get('staging') or []:
            if not entry.get('superseded'):
                entry.update(superseded=True, retryable=False, reason_code='writer_changed')
        # 旧作者、旧选择与旧绑定不再生效；历史选择保留备查。
        if task.get('candidate_selection'):
            task.setdefault('candidate_selection_history', []).append(
                {**task['candidate_selection'], 'invalidated_at': now,
                 'invalidated_by': 'writer_changed'})
            task.pop('candidate_selection', None)
        task.pop('candidate_set_version', None)
        task.update(agent=target, state='ready', agent_display_name=target_info.get('display_name'))
        self._clear_dispatch_binding(data, task, reason='reassigned', by=by,
                                     detail={'from': previous, 'to': target, 'reason': reason})
        for key in ('claim_agent', 'claimed_at'):
            task.pop(key, None)
        if task.get('author') == previous:
            task['author'] = target
        for role, agent in data.get('agents', {}).items():
            if agent == previous and target != by and not role.startswith('review_'):
                data['agents'][role] = target
        # 成员登记：只登记真实会话 ID；展示名仅展示，不参与权限判断。
        members = data.get('members') if isinstance(data.get('members'), list) else []
        members.append({'agent': target, 'role': 'writer',
                        'display_name': target_info.get('display_name'), 'at': now,
                        'source': 'reassign'})
        data['members'] = members[-50:]
        return change

    def _reassign_writer(self, row, data, task, conversation, payload):
        """当前调度者显式改派单个创作任务；先核资格与目标，再原子换人；失败不改旧稿。"""
        target_info = self._reassign_target_info(data, task, payload)
        target = target_info['target']
        reason = optional_id(payload.get('reason'))
        if 'confirm_required' in payload and type(payload['confirm_required']) is not bool:
            raise DramaError('INVALID_ARGUMENT', 'confirm_required 须为布尔值', field='confirm_required')
        confirm_required = payload.get('confirm_required') is True
        dispatcher = self._dispatcher_id(payload) or conversation
        if not target or not reason:
            raise DramaError('INVALID_ARGUMENT', '请提供接手会话和原因')
        if dispatcher != self._current_dispatcher(data, data['conversation']):
            raise DramaError('SCOPE_MISMATCH', '只有当前调度者可改派任务', 403,
                             extra={'reason_code': 'SCOPE_MISMATCH',
                                    'next_action': '请由当前调度者发起改派'})
        paused = row.status == 'paused'
        stop = user_stop_state(data)
        waiting = data.get('waiting_material') or any(
            item.get('waiting_material') for item in data.get('tasks') or [])
        if (row.status not in ('running', 'paused') or stop.get('stopped') or waiting
                or data.get('serial_paused')):
            code = 'USER_STOPPED' if stop.get('stopped') else (
                'WAITING_MATERIAL' if waiting else 'RUN_CLOSED')
            raise DramaError('WORKFLOW_STOPPED', '当前轮次已停止或等待补料，不能改派', 409,
                             extra={'reason_code': code,
                                    'next_action': '请先由用户明确继续或补齐资料后再改派'})
        if task['state'] not in ACTIVE_TASKS or current_receipt(task):
            raise DramaError('ALREADY_RECEIVED' if task.get('receipt') else 'CONFLICT',
                             '仅可改派尚未收稿的活动任务', 409,
                             extra={'reason_code': 'ALREADY_RECEIVED' if task.get('receipt')
                                    else 'TASK_NOT_ACTIVE',
                                    'next_action': '已收稿任务不能改派；' + received_action(task)})
        if task['phase'] in REVIEW_PHASES:
            raise DramaError('SCOPE_MISMATCH', '独立审核任务不能用创作改派。调度交接不是改派单个审核员。', 403,
                             extra={'reason_code': 'REVIEWER_CANNOT_CREATE',
                                    'next_action': '未领取时由当前负责人按原轮次恢复监督并派工；仅更换负责人时才交接给具备派工能力的非作者。'})
        if not task.get('agent'):
            raise DramaError('CONFLICT', '请先按常规派工领取未分配任务', 409)
        # 主持人已核实的真实目标优先；展示名/未核实目标只进入待确认，不能直接换人。
        if target_info.get('verified') is False:
            raise DramaError('CONFLICT', '接手目标未核实或解析结果不一致，不能改派', 409,
                             extra={'reason_code': 'TARGET_NOT_VERIFIED',
                                    'target': target_info.get('display_name') or target,
                                    'next_action': '请由宿主确认真实会话后再改派'})
        known = target in self._registered_identities(data, task)
        # 兼容旧调用：宿主未传解析结果且给出的是明确的真实会话 ID（纯 ASCII 标识、不含
        # 空白和路径分隔符）时，按真实目标处理。带“/”“:”“\\”的标识视为别名/路径标签，
        # 必须由宿主核实真实 ID 或走待确认改派，不能凭别名直接换人并赋权。
        legacy_real = (target_info.get('resolution') is None and not confirm_required
                       and target.isascii() and not any(char.isspace() for char in target)
                       and not any(char in target for char in '/\\:'))
        expected_writer = payload.get('expected_writer_generation')
        if (type(expected_writer) is int
                and expected_writer != len(task.get('writer_changes') or [])):
            raise DramaError('VERSION_CONFLICT', '任务作者代次已变化，请刷新后重新改派', 409,
                             extra={'reason_code': 'WRITER_GENERATION_CHANGED',
                                    'current_writer_generation': len(
                                        task.get('writer_changes') or []),
                                    'next_action': '请重新查询当前作者与绑定后再发起改派'})
        if confirm_required or (target_info.get('verified') is not True and not known and not legacy_real):
            if not confirm_required:
                raise DramaError('CONFLICT', '接手目标不是已确认的真实会话，不能直接改派', 409,
                                 extra={'reason_code': 'TARGET_NOT_VERIFIED',
                                        'target': target_info.get('display_name') or target,
                                        'next_action': '请传真实会话 ID，或走待确认改派由目标本人确认'})
            return {'pending': True, 'target': target, 'target_info': target_info,
                    'reason': reason, 'dispatcher': dispatcher}
        if legacy_real and target_info.get('verified') is None:
            target_info = {**target_info, 'verified': True,
                           'resolution_source': 'legacy_reassign_to'}
        current_check = self._target_problem(data, task, target, target_info)
        if current_check == 'current':
            return {'noop': True, 'target': target, 'target_info': target_info,
                    'dispatcher': dispatcher}
        pending_old = self._active_pending_reassign(data, task_id=task['id'])
        if pending_old is not None:
            for item in self._pending_reassigns(data):
                if item.get('task_id') == task['id'] and item.get('status') == 'pending_target_confirm':
                    item.update(status='superseded', superseded_at=int(time.time()),
                                superseded_by='reassign')
        change = self._apply_writer_change(
            data, task, target, target_info=target_info, reason=reason, by=dispatcher)
        return {'pending': False, 'target': target, 'target_info': target_info,
                'change': change, 'pending_replaced': pending_old,
                'dispatcher': dispatcher}

    def _create_pending_reassign(self, row, data, task, conversation, payload, target_info,
                                 reason):
        """登记待确认改派：不换作者、不失效旧稿、不授予目标权限，只等目标真实身份确认。"""
        now = int(time.time())
        pending_id = 'rp_' + uuid4().hex[:16]
        raw_target = target_info.get('target') or ''
        # 只有宿主已给出的真实会话标识才写入待确认目标的核对值；别名/展示名仍是待本人确认的标签。
        real_target = (raw_target.isascii() and not any(char.isspace() for char in raw_target)
                       and not any(char in raw_target for char in '/\\:'))
        candidates = []
        resolution = target_info.get('resolution') if isinstance(target_info.get('resolution'), dict) else {}
        for item in resolution.get('candidates') or []:
            value = optional_id(item.get('agent_id') if isinstance(item, dict) else item)
            if value and value not in candidates:
                candidates.append(value)
        pending = {'pending_id': pending_id, 'run_id': row.id, 'task_id': task.get('id'),
                   'task_code': task.get('code'),
                   'target_label': target_info.get('display_name') or target_info.get('target'),
                   'target_id': raw_target if not target_info.get('label_only')
                   and (real_target or target_info.get('verified') is True) else None,
                   'target_candidate_ids': candidates,
                   'reason': reason, 'requested_by': conversation,
                   'writer_generation': len(task.get('writer_changes') or []),
                   'dispatch_generation': int((task.get('dispatch_binding') or {}).get(
                       'dispatch_generation') or task.get('dispatch_generation') or 0),
                   'status': 'pending_target_confirm', 'created_at': now,
                   'expires_at': now + REASSIGN_PENDING_TTL}
        items = self._pending_reassigns(data)
        # 并行派工不能互相撤单。丢回包重试重用原编号，改目标时才作废同一任务的旧邀请。
        previous = self._active_pending_reassign(data, task_id=task['id'])
        if previous and all(previous.get(key) == pending.get(key) for key in (
                'requested_by', 'writer_generation', 'dispatch_generation',
                'target_id', 'target_label', 'target_candidate_ids')):
            return previous, True
        for item in items:
            if item.get('status') == 'pending_target_confirm':
                if int(item.get('expires_at') or 0) <= now:
                    item.update(status='expired', resolved_at=now)
                elif item.get('task_id') == task['id']:
                    item.update(status='superseded', superseded_at=now, superseded_by='reassign')
        items.append(pending)
        data['reassign_pending'] = [item for i, item in enumerate(items)
                                    if item.get('status') == 'pending_target_confirm' or i >= len(items) - 5]
        return pending, False

    def _clear_pending_reassign(self, data, pending, *, status, by=None):
        for item in self._pending_reassigns(data):
            if item.get('pending_id') == pending.get('pending_id'):
                item.update(status=status, resolved_at=int(time.time()), resolved_by=by)
        return pending

    def _packet_with_materials(self, data, task, *, db, full_context=False):
        packet = self._packet(data, task, full_context=full_context, db=db)
        packet['materials'] = materials.public_materials(self._materials(data, task, packet))
        return packet

    def _packet_with_recovery(self, data, row, db, task):
        packet = self._packet_with_materials(data, task, full_context=True, db=db)
        packet['task_code'] = self._task_code(db, row, task)
        packet['run_code'] = self._run_code(db, row)
        packet['dispatch_binding'] = task.get('dispatch_binding')
        packet['recovery_state'] = self._recovery_state(data, row, task)
        packet['recovery'] = self._recovery_summary(data, row, task, db=db)
        packet['members'] = self._member_list(data)
        return packet

    def _eligibility_view(self, data, row, task, recovery_summary=None):
        """交稿资格与推进资格分开给：旧调度者仍可交稿，但不能据旧身份自动推进。"""
        summary = recovery_summary or self._recovery_summary(data, row, task)
        stop = user_stop_state(data)
        submit = {'allowed': False, 'reason_code': None, 'reason': None,
                  'next_action': None, 'held_on_user_stop': False}
        if task is None:
            submit.update(reason_code='TASK_NOT_FOUND', reason='没有可提交的任务',
                          next_action='请按任务短码确认任务')
        elif row.status not in ('running', 'paused'):
            submit.update(reason_code='RUN_CLOSED', reason='轮次已结束，不能继续交稿',
                          next_action='如需改稿请走重跑')
        elif task.get('receipt') and not task.get('correction_pending'):
            submit.update(reason_code='ALREADY_RECEIVED', reason='任务已有正式回执',
                          next_action='同稿重送只复用原回执；' + received_action(task))
        elif 'RECEIVED_STORYBOARD_CONFLICT' in (summary.get('blocked_by') or []) and not stop.get('stopped'):
            submit.update(reason_code='RECEIVED_STORYBOARD_CONFLICT', reason='已收分镜互相冲突',
                          next_action=summary.get('next_action'))
        elif task.get('state') not in ACTIVE_TASKS:
            submit.update(reason_code='NOT_CLAIMED', reason='任务尚未领取或已结束',
                          next_action='请先由当前调度者领取或改派')
        elif review_wait := self._review_claim_wait(data, task):
            submit.update(reason_code='REVIEW_QUEUE_WAIT', reason='审核排队中，尚未领取',
                          next_action=review_wait)
        elif not task.get('claimed_at'):
            submit.update(reason_code='NOT_CLAIMED', reason='任务尚未领取',
                          next_action=('请先由当前调度者派给独立审核员' if task.get('phase') in REVIEW_PHASES
                                       else '请先由当前调度者领取或改派'))
        elif task.get('correction_pending') and not stop.get('stopped'):
            submit.update(allowed=True, reason='已登记纠正，可按纠正记录补交',
                          next_action='按纠正记录补交新结论')
        else:
            submit.update(allowed=True,
                          reason=('用户已叫停：交稿只保存为待处理内容' if stop.get('stopped')
                                  else '任务已领取且待交稿'),
                          next_action=('用户已叫停：交稿只保存为待处理内容，恢复须用户明确继续'
                                       if stop.get('stopped') else '请按当前绑定交稿'),
                          held_on_user_stop=bool(stop.get('stopped')))
        blocked = summary.get('blocked_by') or []
        if row.status == 'running':
            if blocked:
                advance = {'allowed': False, 'reason_code': blocked[0],
                           'reason': ('已收分镜互相冲突，不能通过变更当前批次解决'
                                      if 'RECEIVED_STORYBOARD_CONFLICT' in blocked else
                                      '运行中但受原授权范围限制，收稿后不自动推进'),
                           'next_action': summary.get('next_action')}
            else:
                advance = {'allowed': True, 'reason_code': None,
                           'reason': '轮次运行中，收稿后按原流程推进', 'next_action': None}
        elif row.status == 'paused':
            if not blocked:
                advance = {'allowed': True, 'reason_code': None,
                           'reason': '可恢复暂停且阻塞已解除，收稿后可自动续跑',
                           'next_action': '收稿后请刷新恢复状态并领取下一任务'}
            else:
                advance = {'allowed': False, 'reason_code': blocked[0],
                           'reason': '仍暂停，未自动续跑',
                           'next_action': summary.get('next_action')}
        else:
            advance = {'allowed': False, 'reason_code': 'RUN_CLOSED', 'reason': '轮次已结束',
                       'next_action': summary.get('next_action')}
        return {'submit': submit, 'advance': advance,
                'auto_resume_allowed': summary.get('auto_resume_allowed'),
                'blocked_by': blocked, 'scope': summary.get('scope'),
                'resume_generation': summary.get('resume_generation'),
                'supervisor_generation': summary.get('supervisor_generation'),
                'next_action': summary.get('next_action')}

    def _view(self, row, db=None):
        data = row.data
        documents = data.get('documents')
        if row.status == 'released' and data.get('production_stage') == 'image_prepare' and documents is not None:
            if 'batch_delivery' not in documents:
                delivery = image_batch_delivery(row, data, documents['image_requests'], documents.get('waiting', []))
                documents = {**documents, 'batch_delivery': delivery}
        pending = [task for task in data['tasks'] if task['state'] in ACTIVE_TASKS]
        first_by_agent = {}
        interrupted_tasks = []
        for task in pending:
            if task.get('interruption'):
                interrupted_tasks.append(task)
            elif task['agent'] is not None:
                first_by_agent.setdefault(task['agent'], task)
        inference = self._stage_inference(data)
        pause_data = data.get('pause') if isinstance(data.get('pause'), dict) else {}
        primary_task = next((task for task in pending if task.get('id') == pause_data.get('task_id')),
                            pending[0] if pending else None)
        view = {'run_id': row.id, 'code': self._run_code(db, row), 'sequence': row.version, 'status': row.status,
                'stage': inference['stage'], 'stage_source': inference['source'],
                'project_id': row.parent, 'episode_id': data['request']['episode_id'], 'adopted': data['adopted'],
                'workflow': data['fingerprint'],
                'active': [{'task_id': task['id'], 'agent': task['agent'],
                            'code': self._task_code(db, row, task),
                            **({'interruption': task['interruption']} if task.get('interruption') else {})}
                           for task in [*first_by_agent.values(),
                                        *(item for item in interrupted_tasks if item.get('agent'))]],
                'task_interruptions': [{'task_id': task['id'], **task['interruption']}
                                       for task in pending if task.get('interruption')],
                'completed': sum(task['state'] == 'received' for task in data['tasks']),
                'receipts': [self._receipt_view(task) for task in data['tasks'] if current_receipt(task)],
                'documents': documents, 'error': data.get('error'),
                'error_history': (data.get('error_history') or [])[-10:],
                'pause': data.get('pause'),
                'pause_history': (data.get('pause_history') or [])[-5:],
                'recovery_state': self._recovery_state(data, row, primary_task),
                'recovery': self._recovery_summary(data, row, primary_task, db=db),
                'watch': self._watch_view(data),
                'members': self._member_list(data),
                'delivery_log': list((data.get('delivery_log') or {}).values())[-10:],
                'dispatch_owner': data.get('dispatch_owner'),
                'waiting_material': data.get('waiting_material'),
                'corrections': data.get('corrections') or [],
                'timeline': self._timeline(data, row, db), 'queue': self._queue_view(db, data),
                # 派工/收件事件与绑定核对：只给元数据，便于运行一览追溯每次重送与接手。
                'dispatch_log': (data.get('dispatch_log') or [])[-10:],
                'binding_checks': data.get('binding_checks') or [],
                'dispatch_bindings': [{**self._dispatch_binding(data, task, db=db, row=row),
                                       'delivery_state': self._dispatch_delivery_view(data, task).get('state'),
                                       'author_started': bool(self._author_evidence(data, task).get('author_started_at')),
                                       'correction_pending': task.get('correction_pending')}
                                      for task in pending if task.get('agent')],
                'staging': [self._staging_view(item) for task in data['tasks']
                            for item in (task.get('staging') or [])][-10:],
                # 用户叫停期间迟到的正式交稿只保存为待处理内容，供恢复后确认或直接收稿。
                'held_submissions': [self._held_view(item) for task in data['tasks']
                                     for item in (task.get('held_submissions') or [])][-10:],
                'staging_isolation': [self._isolation_view(item)
                                      for item in (data.get('staging_isolation') or [])][-10:],
                **{'release_stop': data.get('release_stop'), 'resume_scope': data.get('resume_scope'),
                   'world_adoptions': data.get('world_adoptions') or [],
                   'world_reuse': data.get('world_reuse') or None},
                **self._settings_state(data)}
        if inference['conflict']:
            # 步骤与任务冲突：明确报告，不默认按导演流程继续。
            view['stage_conflict'] = inference['conflict']
        if data.get('dispatch'):
            labels = self._dispatch_labels(data['dispatch'])
            view['dispatch'] = {**data['dispatch'], 'write_label': labels['write'],
                                'review_label': labels['review']}
            view['dispatch_text'] = self._dispatch_text(data)
        if data.get('serial'):
            view.update(serial=data['serial'], started=data.get('started', []))
        draw = data.get('artistic', {}).get('draw')
        if draw:
            view['inspiration'] = {**{key: draw[key] for key in ('version', 'sha256', 'seed')},
                                   'modules': [{key: item[key] for key in ('id', 'name')} for item in draw['modules']]}
        return view

    def start(self, payload):
        conversation = str(payload.get('conversation') or '').strip()
        # 发起设置与用户授权随开工保存；阶段配置只能建议，不能覆盖这里的选择。
        settings = normalize_task_settings(payload.get('task_settings'))
        authorization = normalize_authorization(payload.get('task_settings_authorization'), settings)
        catalog = payload.get('available_models')
        if settings is not None or authorization is not None:
            probe = {'task_settings': settings, 'task_settings_authorization': authorization}
            effective = effective_task_settings(probe)
            verification = verify_task_settings(effective, catalog)
            if verification.get('blocked'):
                # 目标模型不可用或权限不足时先阻止派工，保留原任务与已收成果，不静默降级。
                return {'status': 'waiting', 'missing': verification['blocked'],
                        'settings_verification': verification,
                        'task_settings': task_settings_view(probe),
                        'task_settings_authorization': authorization_view(probe),
                        'task_settings_text': settings_text(effective),
                        'next_action': '请用户明确重新选择服务商、模型与思考强度并授权后再开工'}
        if payload.get('stage') == 'adopted_review':
            if payload.get('preview_only'):
                raise DramaError('INVALID_ARGUMENT', '存量稿件采用评审按审核交接编号开工，不提供只读预览')
            if not conversation or len(conversation) > 128:
                raise DramaError('INVALID_ARGUMENT', '开工须绑定 Harness 对话')
            return self.start_adopted_review(payload, conversation, settings=settings,
                                             authorization=authorization, catalog=catalog)
        request_id = str(payload.get('request_id') or '').strip()
        preview_only = bool(payload.get('preview_only'))
        if not conversation or (not request_id and not preview_only) or len(conversation) > 128 or len(request_id) > 128:
            raise DramaError('INVALID_ARGUMENT', '开工须绑定 Harness 对话并提供有效的提交编号')
        request = {key: payload.get(key) for key in ('project_id', 'episode_id', 'script_document_id', 'revision')}
        for key, allowed in (('write_granularity', ('per_scene', 'whole_episode')),
                             ('review_granularity', ('per_segment', 'full'))):
            if payload.get(key) is None:
                continue
            if payload[key] not in allowed:
                raise DramaError('INVALID_ARGUMENT', '开工粒度参数不合法')
            request[key] = payload[key]
        if payload.get('stage'):
            request.update({key: payload[key] for key in ('stage', 'start', 'end', 'source_document_id',
                'storyboard_document_id', 'image_plan_document_id', 'workflow_profile_id', 'segment_id',
                'image_preparation_run_id', 'image_request_id')
                            if payload.get(key) is not None})
        if payload.get('director_document_id'):
            request['director_document_id'] = payload['director_document_id']
        if settings is not None:
            request['task_settings'] = settings
        if authorization is not None:
            request['task_settings_authorization'] = authorization
        if preview_only:
            with self.lock, self.database.transaction() as db:
                return self._preview_start(db, conversation, request, catalog=catalog)
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{conversation}:{request_id}").hex}'
        with self.lock, self.database.transaction() as db:
            if request.get('stage') in ('image_review', 'video_prompt'):
                # Serialize ownership before opening the read snapshot.
                db.scalar(select(Entity.id).where(Entity.id == request['episode_id'],
                                                  Entity.kind == 'drama_episode').with_for_update())
            if request.get('stage') == 'video_prompt':
                # 视频提示词不在开工入口直接复用旧结果：先由生产开工路径按当前关键帧重新核对，
                # 关键帧没变才按同一请求复用，变了按当前关键帧重新开工。
                return self._start_production(db, run_id, conversation, request, catalog=catalog)
            existing = db.get(Entity, run_id)
            if existing is not None:
                if existing.data['request'] != request:
                    raise DramaError('CONFLICT', '开工编号已用于不同的资料', 409)
                return {**self._view(existing, db), 'reused': True}
            reused, changed = self._reuse_run(db, conversation, request)
            if changed is not None:
                return changed
            if reused is not None:
                return {**self._view(reused, db), 'reused': True}
            # 单一阶段判断：显式阶段与继续/重跑意图先于采用依据，最后才判断是否复用已有轮次。
            decision = self._start_decision(db, conversation, request)
            refusal = self._start_refusal(db, decision)
            if refusal is not None:
                return refusal
            stage = decision['stage']
            if stage == self.WORLD_STAGE:
                return self._start_world(db, run_id, conversation, request, catalog=catalog)
            if stage == self.STORYBOARD_STAGE or stage in self.definition['production']:
                return self._start_production(db, run_id, conversation, request, catalog=catalog)
            if stage == self.DIRECTOR_STAGE:
                if not request.get('script_document_id'):
                    raise DramaError('INVALID_ARGUMENT', '导演工作流需要选定本集采用剧本')
                return self._start_director_run(db, run_id, conversation, request, catalog=catalog)
            raise DramaError('INVALID_ARGUMENT', '此工序尚未配置自动派工')

    def _input_signature(self, db, request):
        """计算本轮开工输入的当前签名：请求参数、引用文稿的当前修订与物理世界放行状态。

        只读当前资料，不修改任何轮次；复用旧轮次前用它确认开工依据没有变化。
        """
        request = request or {}
        documents = {}
        for field, label in INPUT_SIGNATURE_DOCUMENTS:
            document_id = request.get(field)
            if not document_id:
                continue
            document = db.get(Entity, document_id)
            documents[field] = {
                'document_id': document_id, 'label': label,
                'revision': (document.data or {}).get('revision') if document is not None else None,
                'exists': document is not None}
        world_release = {}
        episode_id = request.get('episode_id')
        if episode_id:
            episode = db.get(Entity, episode_id)
            if episode is not None:
                world_release = {key: (episode.data or {}).get(key)
                                 for key in ('physical_world_check', 'physical_world_started')}
        return {'request': digest({key: request.get(key) for key in INPUT_SIGNATURE_REQUEST}),
                'documents': documents,
                'world_release': digest(world_release)}

    def _input_changed_view(self, db, row, stored, current):
        """开工依据相对原轮次已变化的说明：列出差异，旧进度只供用户明确继续。"""
        differences = []
        stored_documents = (stored or {}).get('documents') or {}
        current_documents = (current or {}).get('documents') or {}
        for field, label in INPUT_SIGNATURE_DOCUMENTS:
            before = (stored_documents.get(field) or {}).get('revision')
            after = (current_documents.get(field) or {}).get('revision')
            if before == after:
                continue
            differences.append({
                'field': field, 'label': label, 'previous_revision': before,
                'current_revision': after,
                'reason_code': 'revision_changed' if after is not None else 'document_missing',
                'message': ('%s版本已变化：原轮次按第%s版开工，现在是第%s版'
                            % (label, before if before is not None else '未知',
                               after if after is not None else '缺失'))})
        if (stored or {}).get('world_release') != (current or {}).get('world_release'):
            differences.append({'field': 'physical_world', 'label': '物理世界放行',
                                'reason_code': 'world_changed',
                                'message': '物理世界放行的采用稿或版本已变化'})
        if (stored or {}).get('request') != (current or {}).get('request'):
            differences.append({'field': 'request', 'label': '开工参数',
                                'reason_code': 'request_changed',
                                'message': '开工参数（阶段、范围或分段）已变化'})
        return {'status': 'waiting', 'reused': False, 'duplicate': True,
                'run_id': row.id, 'run_code': self._run_code(db, row),
                'stage': (row.data or {}).get('production_stage'),
                'existing_round': {'run_id': row.id, 'run_code': self._run_code(db, row),
                                   'status': row.status, 'in_progress': True},
                'input_changed': True, 'blockers': differences,
                'missing': [item['message'] for item in differences],
                'reason_code': 'INPUT_VERSION_CHANGED',
                'reason': '本次开工依据与原轮次不同：不能直接沿用原轮次进度',
                'next_action': '请按当前资料重新预览再开工；确实要用旧进度时，由用户明确继续原轮次',
                'continue': {'action': 'resume', 'run_id': row.id,
                             'note': '仅在用户明确继续旧进度时使用；不要为绕过版本变化自动接续'}}

    def _reuse_run(self, db, conversation, request):
        """同一对话下已受理且开工输入一致的运行中或暂停轮次直接接续，不重复派工。

        复用前先核对开工输入签名：采用稿、导演稿、分镜稿、素材规划、物理世界放行或请求参数
        变化后不直接沿用旧进度，返回差异说明；老轮次没有开工签名时按原行为接续。
        """
        rows = db.scalars(select(Entity).where(
            Entity.kind == RUN_KIND, Entity.status.in_(('running', 'paused')),
            Entity.data['conversation'].as_string() == conversation))
        current = None
        for row in rows:
            data = row.data or {}
            if data.get('request') != request:
                continue
            stored = data.get('input_signature')
            if stored is None:
                return row, None
            if current is None:
                current = self._input_signature(db, request)
            if stored == current:
                return row, None
            return None, self._input_changed_view(db, row, stored, current)
        return None, None

    # ------------------------------------------------------------ 开工阶段判断
    # 预览、正式开工、自动接续和 MCP 开工预览共用这一套判断：先确认显式阶段与「继续/重跑」
    # 意图，再解析采用依据，最后才判断是否复用已有轮次。显式转分镜不会被附带的导演稿编号
    # 改道；世界整理已放行时不再重复建世界轮次；重做世界整理只能由明确重跑发起。
    WORLD_STAGE = 'world'
    DIRECTOR_STAGE = 'director'
    STORYBOARD_STAGE = 'storyboard'

    @classmethod
    def _start_stage(cls, value):
        """把开工阶段统一成工作流内部标识；中文阶段名也接受。"""
        text = str(value or '').strip()
        if not text:
            return None
        return cls.CONSOLE_STAGE_NAMES.get(text, text)

    @classmethod
    def _start_blocker(cls, reason_code, message, stage):
        return {'reason_code': reason_code, 'message': message, 'stage': stage,
                'stage_label': cls.CONSOLE_STAGE_LABELS.get(stage, stage)}

    @classmethod
    def _start_decision_view(cls, decision):
        return {'requested_stage': decision.get('requested_stage'),
                'stage': cls.CONSOLE_STAGE_LABELS.get(decision.get('stage'), decision.get('stage')),
                'stage_id': decision.get('stage'),
                'intent': decision.get('intent'),
                'needs_stage': bool(decision.get('needs_stage')),
                'existing_release': decision.get('release'),
                'existing_round': decision.get('existing'),
                'next_action': decision.get('next_action')}

    def _physical_world_state(self, db, episode):
        """本集物理世界放行的只读状态：区分未整理、检查未通过、放行后改稿和稿件缺失。"""
        data = (episode.data or {}) if episode is not None else {}
        check = data.get('physical_world_check') or {}
        started = data.get('physical_world_started') or {}
        state = {'present': bool(check) or bool(started), 'check_released': bool(check.get('released')),
                 'released': False, 'check': check, 'started': started, 'release': None,
                 'missing': list(check.get('missing') or []), 'failed': list(check.get('failed') or []),
                 'documents_missing': [], 'revision_changed': []}
        if not check.get('released'):
            return state
        drama = self.mcp.drama
        try:
            director = drama._production_document(db, episode.id, check.get('director_id'), 'director_design')
            world = drama._production_document(db, episode.id, check.get('world_id'), 'world')
        except DramaError:
            state['documents_missing'].append('放行采用的导演稿或物理世界整理已被删除、停用或清空')
            return state
        state['release'] = {
            'director': {'document_id': director.id, 'title': director.data.get('title') or '',
                         'revision': director.data.get('revision') or 1},
            'world': {'document_id': world.id, 'title': world.data.get('title') or '',
                      'revision': world.data.get('revision') or 1},
        }
        for key, row in (('director', director), ('world', world)):
            expected = check.get('%s_revision' % key)
            current = row.data.get('revision') or 1
            if expected is not None and expected != current:
                state['revision_changed'].append(
                    '%s（放行时修订 %s，当前修订 %s）'
                    % (state['release'][key]['title'] or '采用稿', expected, current))
                state['release'][key]['expected_revision'] = expected
        state['released'] = not state['documents_missing'] and not state['revision_changed']
        return state

    def _world_blockers(self, state, episode):
        """把世界放行状态翻成用户能执行的缺项，并标明应回到哪个制作阶段处理。"""
        number = (episode.data or {}).get('no') if episode is not None else None
        label = '第%s集' % number if number is not None else '本集'
        if not state['check_released'] and not state['documents_missing']:
            if state['present'] and (state['missing'] or state['failed']):
                detail = []
                if state['missing']:
                    detail.append('缺少检查 %s' % '、'.join(state['missing']))
                if state['failed']:
                    detail.append('未通过检查 %s' % '、'.join(state['failed']))
                return [self._start_blocker(
                    'world_check_failed',
                    '%s物理世界整理检查未通过（%s）；请先在世界整理阶段返修并重新放行'
                    % (label, '；'.join(detail)), self.WORLD_STAGE)]
            return [self._start_blocker(
                'world_not_ready',
                '%s还没有通过检查的物理世界整理；请先在世界整理阶段完成整理、检查并放行'
                % label, self.WORLD_STAGE)]
        blockers = []
        for text in state['documents_missing']:
            blockers.append(self._start_blocker(
                'document_missing',
                '%s物理世界整理放行采用的稿件已失效：%s；请在世界整理阶段重新整理并放行'
                % (label, text), self.WORLD_STAGE))
        if state['revision_changed']:
            blockers.append(self._start_blocker(
                'revision_changed',
                '%s物理世界整理放行后采用稿又被修改（%s）；请复核后重新放行，再开工转分镜'
                % (label, '、'.join(state['revision_changed'])), self.WORLD_STAGE))
        return blockers

    def _world_error_missing(self, db, episode, error):
        blockers = self._world_blockers(self._physical_world_state(db, episode), episode)
        if blockers:
            return blockers
        return [self._start_blocker('world_not_ready', error.message, self.WORLD_STAGE)]

    def _stage_progress_runs(self, db, project_id, episode_id, stage, adopted=None):
        """同项目、同集、同阶段的有效进度轮次；已废弃和被重跑替代的轮次不参与复用。"""
        active, released = [], []
        if not project_id or not episode_id:
            return active, released
        for row in self.database.list(db, RUN_KIND, project_id):
            data = row.data or {}
            if row.status in ('deleted', 'abandoned') or data.get('superseded_by'):
                continue
            request = data.get('request') or {}
            if request.get('episode_id') != episode_id:
                continue
            if data.get('production_stage') == 'adopted_review':
                continue
            if self._console_stage_of(data) != stage:
                continue
            if adopted is not None and isinstance(data.get('adopted'), dict) and data['adopted'].get('document_id'):
                if ((data['adopted'].get('document_id'), data['adopted'].get('revision') or 1)
                        != (adopted.get('document_id'), adopted.get('revision') or 1)):
                    continue
            if row.status in ('running', 'paused'):
                active.append(row)
            elif row.status == 'released':
                released.append(row)
        active.sort(key=lambda row: (row.created, row.id))
        released.sort(key=lambda row: (row.created, row.id))
        return active, released

    def _attach_existing_stage_run(self, db, conversation, request, decision, *, stage=None, adopted=None,
                                   include_released=True):
        """已有同阶段轮次优先复用；无权查看时只说明已有轮次，不泄露其他会话内容。"""
        stage = stage or decision.get('stage')
        if stage not in (self.WORLD_STAGE, self.STORYBOARD_STAGE):
            return
        active, released = self._stage_progress_runs(db, request.get('project_id'),
                                                     request.get('episode_id'), stage, adopted)
        rows = active or (released if include_released else [])
        if not rows:
            return
        row = rows[-1]
        if not self._run_visible_for(row.data, conversation):
            decision['existing'] = {'visible': False, 'in_progress': row.status in ('running', 'paused'),
                                    'stage': stage,
                                    'stage_label': self.CONSOLE_STAGE_LABELS.get(stage, stage)}
            return
        summary = {'run_id': row.id, 'status': row.status,
                   'status_label': self.CONSOLE_STATUS_LABELS.get(row.status, row.status),
                   'in_progress': row.status in ('running', 'paused'), 'visible': True,
                   'stage': stage, 'stage_label': self.CONSOLE_STAGE_LABELS.get(stage, stage)}
        if self.short_ids is not None:
            summary['code'] = self._run_code(db, row)
        decision['existing'] = summary
        decision['existing_row'] = row

    def _world_start_decision(self, db, conversation, request, decision, *, rerun=False):
        """显式物理世界整理：已放行时不再重复整理；未放行时列出检查缺项。"""
        decision['stage'] = self.WORLD_STAGE
        episode = db.get(Entity, request['episode_id']) if request.get('episode_id') else None
        if episode is None or episode.status == 'deleted':
            return decision
        state = self._physical_world_state(db, episode)
        decision['release_present'] = state['present']
        decision['release'] = state['release']
        if rerun:
            return decision
        if state['check_released']:
            blockers = self._world_blockers(state, episode)
            if not blockers:
                release = state['release'] or {}
                blockers = [self._start_blocker(
                    'already_released',
                    '本集物理世界整理已放行（采用导演稿修订 %s，整理结果修订 %s），不需要重新整理；'
                    '可直接按转分镜阶段开工，确需重做请使用“从指定阶段重跑”明确重跑物理世界整理'
                    % ((release.get('director') or {}).get('revision') or state['check'].get('director_revision'),
                       (release.get('world') or {}).get('revision') or state['check'].get('world_revision')),
                    self.WORLD_STAGE)]
            decision['blockers'] = blockers
            decision['missing'] = [item['message'] for item in blockers]
            decision['blocking'] = True
            decision['next_action'] = '按已放行版本开工转分镜；重做世界整理请明确重跑'
            if state['release']:
                decision['adopted'] = dict(state['release']['director'])
            return decision
        decision['blockers'] = self._world_blockers(state, episode)
        decision['missing'] = [item['message'] for item in decision['blockers']]
        decision['next_action'] = '可开工物理世界整理；检查未通过的项需在世界整理阶段返修后重新放行'
        self._attach_existing_stage_run(db, conversation, request, decision, stage=self.WORLD_STAGE)
        return decision

    def _continue_start_decision(self, db, conversation, request, decision):
        """未指定阶段但提供了导演稿：按已有进度判断下一步，不静默改道也不静默改稿。"""
        decision['intent'] = 'continue'
        episode = db.get(Entity, request['episode_id']) if request.get('episode_id') else None
        if episode is None or episode.status == 'deleted' or not request.get('project_id'):
            decision['stage'] = self.WORLD_STAGE
            return decision
        try:
            director = self.mcp.drama._production_document(
                db, episode.id, request['director_document_id'], 'director_design')
        except DramaError:
            decision['stage'] = self.WORLD_STAGE
            blocker = self._start_blocker(
                'document_missing', '提供的导演稿不属于本集或已停用；请重新选择本集采用导演稿后预览',
                self.WORLD_STAGE)
            decision['blockers'] = [blocker]
            decision['missing'] = [blocker['message']]
            decision['blocking'] = True
            return decision
        current = director.data.get('revision') or 1
        decision['adopted'] = {'document_id': director.id, 'revision': current}
        state = self._physical_world_state(db, episode)
        decision['release_present'] = state['present']
        decision['release'] = state['release']
        expected = request.get('revision')
        if expected is not None and expected != current:
            decision['stage'] = self.WORLD_STAGE
            blocker = self._start_blocker(
                'revision_changed',
                '采用导演稿已更新：当前修订 %s，本次请求修订 %s；请重新预览并指定阶段'
                % (current, expected), self.WORLD_STAGE)
            decision['blockers'] = [blocker]
            decision['missing'] = [blocker['message']]
            decision['needs_stage'] = True
            decision['blocking'] = True
            decision['next_action'] = '重新预览后按返回的实际阶段指定开工阶段'
            return decision
        if not state['check_released']:
            # 世界整理尚未放行：正式开工仍可走世界整理（旧客户端只有导演稿时的兼容路径）。
            decision['stage'] = self.WORLD_STAGE
            decision['blockers'] = self._world_blockers(state, episode)
            decision['missing'] = [item['message'] for item in decision['blockers']]
            decision['next_action'] = '物理世界整理尚未放行；可先预览世界整理，完成后按转分镜阶段继续'
            self._attach_existing_stage_run(db, conversation, request, decision,
                                            stage=self.WORLD_STAGE, adopted=decision['adopted'])
            return decision
        if state['documents_missing'] or state['revision_changed'] or not state['released']:
            decision['stage'] = self.WORLD_STAGE
            decision['blockers'] = self._world_blockers(state, episode)
            decision['missing'] = [item['message'] for item in decision['blockers']]
            decision['needs_stage'] = True
            decision['blocking'] = True
            decision['next_action'] = '放行采用的稿件已变化；请复核后重新放行世界整理，或明确重跑'
            return decision
        release_director = state['release']['director']
        if release_director['document_id'] != director.id or release_director['revision'] != current:
            decision['stage'] = self.WORLD_STAGE
            blocker = self._start_blocker(
                'revision_changed',
                '本集已放行的物理世界整理采用导演稿修订 %s，与本次提供的导演稿修订 %s 不一致；'
                '请按已放行版本继续转分镜，或使用“从指定阶段重跑”重做世界整理'
                % (release_director['revision'], current), self.WORLD_STAGE)
            decision['blockers'] = [blocker]
            decision['missing'] = [blocker['message']]
            decision['needs_stage'] = True
            decision['blocking'] = True
            decision['next_action'] = '按已放行版本开工转分镜（指定转分镜阶段），或明确重跑世界整理'
            return decision
        # 与本集有效放行同一版导演稿：下一步为转分镜，采用依据取放行记录。
        decision['stage'] = self.STORYBOARD_STAGE
        decision['adopted'] = {'document_id': release_director['document_id'],
                               'revision': release_director['revision']}
        decision['needs_stage'] = True
        decision['next_action'] = ('本集物理世界整理已放行，下一步为转分镜；正式开工请指定转分镜阶段，'
                                   '可用导演稿编号校对采用版本')
        self._attach_existing_stage_run(db, conversation, request, decision,
                                        stage=self.STORYBOARD_STAGE, adopted=decision['adopted'])
        return decision

    def _start_decision(self, db, conversation, request):
        """单一开工阶段判断（只读）：预览、正式开工、自动接续和 MCP 预览共用同一结果。

        顺序：显式阶段与「继续/重跑」意图 → 采用依据和放行状态 → 是否复用已有轮次。
        """
        decision = {'requested_stage': None, 'requested_stage_id': None, 'stage': None,
                    'intent': None, 'adopted': None, 'release': None, 'release_present': False,
                    'existing': None, 'existing_row': None, 'missing': [], 'blockers': [],
                    'next_action': None, 'conflict': None, 'needs_stage': False, 'blocking': False}
        stage = self._start_stage(request.get('stage'))
        rerun = bool(request.get('console_rerun'))
        if stage is not None:
            if stage not in self.CONSOLE_STAGE_ORDER:
                raise DramaError('INVALID_ARGUMENT', '此工序尚未配置自动派工', field='stage')
            decision['requested_stage_id'] = stage
            decision['requested_stage'] = self.CONSOLE_STAGE_LABELS.get(stage, stage)
            decision['intent'] = 'rerun' if rerun else 'explicit'
            if stage == self.WORLD_STAGE:
                return self._world_start_decision(db, conversation, request, decision, rerun=rerun)
            if stage == self.DIRECTOR_STAGE:
                decision['stage'] = self.DIRECTOR_STAGE
                return decision
            decision['stage'] = stage
            # 显式转分镜：附带的导演稿编号与修订只用于校对采用版本，不改变开工阶段。
            if stage == self.STORYBOARD_STAGE:
                episode = db.get(Entity, request['episode_id']) if request.get('episode_id') else None
                if episode is not None:
                    state = self._physical_world_state(db, episode)
                    decision['release_present'] = state['present']
                    decision['release'] = state['release']
                    if state['released'] and state['release']:
                        release_director = state['release']['director']
                        decision['adopted'] = dict(release_director)
                        self._attach_existing_stage_run(db, conversation, request, decision,
                                                        stage=stage, adopted=decision['adopted'],
                                                        include_released=False)
                        offered = request.get('director_document_id')
                        if offered and offered != release_director['document_id']:
                            decision['blockers'].append(self._start_blocker(
                                'director_mismatch',
                                '提供的导演稿与本集物理世界整理放行采用的导演稿不一致；转分镜按放行版本采用，'
                                '如确需改用新导演稿，请先重做物理世界整理并重新放行', self.WORLD_STAGE))
                        expected = request.get('revision')
                        if expected is not None and expected != release_director['revision']:
                            decision['blockers'].append(self._start_blocker(
                                'revision_changed',
                                '导演稿修订已变化：放行采用修订 %s，本次请求为修订 %s；'
                                '请核对采用版本后重新预览'
                                % (release_director['revision'], expected), self.STORYBOARD_STAGE))
                        if decision['blockers']:
                            decision['missing'] = [item['message'] for item in decision['blockers']]
                            decision['blocking'] = True
                            decision['next_action'] = ('按本集已放行的导演稿版本开工转分镜；'
                                                       '如确需改用新导演稿，请先重做物理世界整理并重新放行')
            return decision
        if rerun:
            decision['intent'] = 'rerun'
            if request.get('director_document_id'):
                decision['stage'] = self.WORLD_STAGE
            elif request.get('script_document_id'):
                decision['stage'] = self.DIRECTOR_STAGE
            return decision
        if request.get('director_document_id'):
            return self._continue_start_decision(db, conversation, request, decision)
        if request.get('script_document_id'):
            decision['intent'] = 'explicit'
            decision['stage'] = self.DIRECTOR_STAGE
            return decision
        decision['intent'] = 'invalid'
        decision['conflict'] = {'reason_code': 'missing_input',
                                'message': '开工需要指定阶段或选定本集采用剧本、导演稿'}
        return decision

    def _start_refusal(self, db, decision):
        """正式开工遇到阶段不明、已有在途轮次或放行失效时给出可执行反馈，不建重复轮次。"""
        existing = decision.get('existing') or {}
        if existing and decision.get('intent') != 'rerun' and existing.get('in_progress'):
            if existing.get('visible') and decision.get('existing_row') is not None:
                return {**self._view(decision['existing_row'], db), 'reused': True,
                        'note': '本集该阶段已有在途轮次，优先继续原轮次'}
            return {'status': 'waiting', 'duplicate': True,
                    'requested_stage': decision.get('requested_stage'),
                    'stage': self.CONSOLE_STAGE_LABELS.get(decision.get('stage'), decision.get('stage')),
                    'stage_id': decision.get('stage'),
                    'missing': ['本集该阶段已有其他会话的轮次，当前会话无权查看其内容；'
                                '请等待该轮次完成或回到原会话继续，不能重复开工'],
                    'next_action': '回到原会话继续该轮次'}
        if decision.get('conflict'):
            return {'status': 'waiting', 'requested_stage': decision.get('requested_stage'),
                    'stage': None, 'stage_id': None, 'conflict': decision['conflict'],
                    'missing': [decision['conflict']['message']],
                    'next_action': '请指定制作阶段或提供本集采用剧本、导演稿后再开工'}
        if decision.get('blocking') or decision.get('needs_stage'):
            payload = {'status': 'waiting',
                       'requested_stage': decision.get('requested_stage'),
                       'stage': self.CONSOLE_STAGE_LABELS.get(decision.get('stage'), decision.get('stage')),
                       'stage_id': decision.get('stage'),
                       'intent': decision.get('intent'),
                       'needs_stage': bool(decision.get('needs_stage')),
                       'adopted': decision.get('adopted'),
                       'blockers': decision.get('blockers') or [],
                       'missing': decision.get('missing') or [],
                       'next_action': decision.get('next_action')}
            if decision.get('release') is not None:
                payload['existing_release'] = decision['release']
            if decision.get('existing'):
                payload['existing_round'] = decision['existing']
            return payload
        return None

    def annotate_start_progress(self, db, payload, data):
        """MCP 开工预览与导演开工共用同一阶段判断：已放行世界整理时起点改为转分镜。"""
        director_id = payload.get('director_document_id')
        if not director_id or not payload.get('episode_id') or not payload.get('project_id'):
            return data
        request = {'project_id': payload.get('project_id'), 'episode_id': payload.get('episode_id'),
                   'director_document_id': director_id}
        if payload.get('revision') is not None:
            request['revision'] = payload.get('revision')
        try:
            decision = self._start_decision(db, '', request)
        except DramaError:
            return data
        if (decision.get('intent') == 'continue' and decision.get('stage') == self.WORLD_STAGE
                and not decision.get('blocking')):
            # 世界整理尚未放行时，这条预览本来就是整理开工预览，缺项由按阶段准备给出。
            return data
        if decision.get('blocking') or decision.get('missing'):
            extra = [item['message'] for item in decision.get('blockers') or []]
            extra += [text for text in decision.get('missing') or [] if text not in extra]
            missing = list(dict.fromkeys([*(data.get('missing') or []), *extra]))
            preview = {**(data.get('preview') or {})}
            preview.update(status='waiting', missing=missing,
                           blockers=[*(preview.get('blockers') or []), *(decision.get('blockers') or [])],
                           next_action=decision.get('next_action') or preview.get('next_action'))
            return {**data, 'missing': missing, 'preview': preview,
                    'start_decision': self._start_decision_view(decision)}
        if decision.get('stage') != self.STORYBOARD_STAGE:
            return data
        project = self.mcp._project(db, request['project_id'])
        step_id = self.definition['production']['storyboard']['step']
        step = next(item for item in self.definition['steps'] if item['id'] == step_id)
        rules, rule_missing = self.mcp._workflow_entry_rules(db, project, list(step['rules']))
        adopted = dict(decision.get('adopted') or data.get('adopted') or {})
        row = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
        if row is not None:
            adopted.setdefault('title', row.data.get('title'))
            adopted.setdefault('type', row.data.get('type'))
        missing = list(dict.fromkeys([*(data.get('missing') or []), *rule_missing]))
        dispatch = self.mcp._start_dispatch(payload, self.definition)
        chain = self.mcp._start_chain(self.definition, step_id)
        preview = {**(data.get('preview') or {})}
        preview.update(status='waiting' if missing else 'ready', start_at=step_id,
                       start_name=step['name'], adopted=adopted, dispatch=dispatch,
                       chain=chain, auto_until=chain[-1]['name'] if chain else '',
                       missing=missing)
        return {**data, 'start_at': step_id, 'start_name': step['name'], 'rules': rules,
                'adopted': adopted, 'adopted_script': data.get('adopted_script'),
                'dispatch': dispatch, 'chain': chain,
                'auto_until': chain[-1]['name'] if chain else '',
                'missing': missing, 'preview': preview,
                'start_decision': self._start_decision_view(decision)}

    def _preview_start(self, db, conversation, request, catalog=None):
        """只读开工预览：复用正式开工的阶段判断，不创建、不修改任何轮次。"""
        decision = self._start_decision(db, conversation, request)
        stage_key = decision.get('stage')
        if stage_key is None:
            raise DramaError('INVALID_ARGUMENT', '开工需要指定阶段或选定本集采用剧本、导演稿')
        missing = list(decision.get('missing') or [])
        blockers = list(decision.get('blockers') or [])
        adopted = decision.get('adopted')
        episode = db.get(Entity, request.get('episode_id')) if request.get('episode_id') else None
        if stage_key in (self.DIRECTOR_STAGE, self.WORLD_STAGE):
            if stage_key == self.DIRECTOR_STAGE and not request.get('script_document_id'):
                raise DramaError('INVALID_ARGUMENT', '导演工作流需要选定本集采用剧本')
            if stage_key == self.WORLD_STAGE and not request.get('director_document_id'):
                missing.append('物理世界整理需要选择本集采用导演稿')
            elif not decision.get('blocking'):
                starting = self.mcp.prepare_workflow(db, dict(request), self.definition)
                for text in starting.get('missing') or []:
                    if text not in missing:
                        missing.append(text)
                adopted = adopted or starting.get('adopted')
        elif stage_key in self.definition['production']:
            plan = self.definition['production'][stage_key]
            project = self.mcp._project(db, request.get('project_id'))
            episode = self.mcp._episode(db, request.get('episode_id'))
            if episode.parent != project.id or project.status == 'deleted' or episode.status == 'deleted':
                raise DramaError('SCOPE_MISMATCH', '本集不属于指定项目或已移除')
            try:
                if stage_key == self.STORYBOARD_STAGE:
                    state = self._physical_world_state(db, episode)
                    if not state['released']:
                        state_blockers = self._world_blockers(state, episode)
                        for item in state_blockers:
                            if item not in blockers:
                                blockers.append(item)
                            if item['message'] not in missing:
                                missing.append(item['message'])
                inputs = (production_inputs(self.mcp, db, project, episode, stage_key, request,
                                           self.definition, plan, conversation)
                          if not (stage_key == self.STORYBOARD_STAGE and blockers)
                          else {'missing': list(missing)})
            except DramaError as error:
                if error.code != 'PHYSICAL_WORLD_NOT_READY':
                    raise
                inputs = {'missing': [item['message']
                                      for item in self._world_error_missing(db, episode, error)]}
            for text in inputs.get('missing') or []:
                if text not in missing:
                    missing.append(text)
            if stage_key == self.STORYBOARD_STAGE and inputs.get('missing') and not blockers:
                blockers.append(self._start_blocker(
                    'storyboard_basis_changed', '；'.join(inputs['missing']), self.STORYBOARD_STAGE))
            adopted = adopted or inputs.get('adopted')
            if adopted is None:
                document_id = (request.get('storyboard_document_id') or request.get('image_plan_document_id')
                               or request.get('script_document_id') or request.get('director_document_id'))
                if document_id:
                    document = db.get(Entity, document_id)
                    revision_value = request.get('revision')
                    if revision_value is None:
                        revision_value = ((document.data or {}).get('revision') or 1
                                          if document is not None else 1)
                    adopted = {'document_id': document_id, 'revision': revision_value}
        else:
            raise DramaError('INVALID_ARGUMENT', '此工序尚未配置自动派工')
        # 开工预览的采用稿版本必须带真实修订号：缺省时按稿件当前修订补齐，不能显示为 null。
        if isinstance(adopted, dict) and adopted.get('document_id') and adopted.get('revision') is None:
            document = db.get(Entity, adopted['document_id'])
            adopted = {**adopted, 'revision': ((document.data or {}).get('revision') or 1
                                               if document is not None else 1)}
        dispatch = self._dispatch(request)
        labels = self._dispatch_labels(dispatch)
        steps = {item['id']: item for item in self.definition['steps']}
        chain = list(self.definition['chain'])
        if stage_key in chain:
            chain = chain[chain.index(stage_key):]
        # 预览里使用的采用稿和集也给出六位短编号，方便用户按短编号核对将要使用哪一版。
        scope = request.get('project_id') or (episode.parent if episode is not None else None)
        adopted_document = adopted.get('document_id') if isinstance(adopted, dict) else None
        adopted_code = (self.short_ids.code_for(db, 'document', adopted_document, scope=scope)
                        if self.short_ids is not None and adopted_document else None)
        episode_code = (self.short_ids.code_for(db, 'episode', episode.id, scope=scope)
                        if self.short_ids is not None and episode is not None else None)
        preview_settings = {'task_settings': request.get('task_settings'),
                            'task_settings_authorization': request.get('task_settings_authorization')}
        preview_effective = effective_task_settings(preview_settings)
        preview_verification = verify_task_settings(preview_effective, catalog)
        preview_version = digest({'project_id': request.get('project_id'),
                                  'episode_id': request.get('episode_id'),
                                  'requested_stage': decision.get('requested_stage_id'),
                                  'stage': stage_key, 'adopted': adopted,
                                  'release': decision.get('release'),
                                  'blockers': blockers})
        return {'preview': True,
                'status': 'waiting' if (missing or blockers) else 'ready',
                'requested_stage': decision.get('requested_stage'),
                'requested_stage_id': decision.get('requested_stage_id'),
                'stage': self.CONSOLE_STAGE_LABELS.get(stage_key, stage_key),
                'stage_id': stage_key,
                'stage_source': 'requested' if decision.get('requested_stage_id') else 'progress',
                'intent': decision.get('intent'),
                'needs_stage': bool(decision.get('needs_stage')),
                'blockers': blockers,
                'existing_release': decision.get('release'),
                'existing_round': decision.get('existing'),
                'next_action': decision.get('next_action'),
                'preview_version': preview_version,
                'episode_no': episode.data.get('no') if episode is not None else None,
                'episode_code': episode_code,
                'adopted': ({'document_id': adopted.get('document_id'),
                             'revision': adopted.get('revision') or 1}
                            if adopted_document else None),
                'adopted_code': adopted_code,
                'dispatch': {**dispatch, 'write_label': labels['write'], 'review_label': labels['review']},
                'task_settings': task_settings_view(preview_settings),
                'task_settings_authorization': authorization_view(preview_settings),
                'task_settings_effective': {**preview_effective,
                                            'text': settings_text(preview_effective)},
                'task_settings_text': settings_text(preview_effective),
                'settings_verification': preview_verification,
                'chain': [{'id': item, 'name': steps[item]['name'], 'role': steps[item].get('role')}
                          for item in chain if item in steps],
                'missing': missing}

    def _start_director_run(self, db, run_id, conversation, request, *, frozen_run=None, catalog=None):
        """从采用剧本起导演管线：开工检查通过后建轮并派首批任务。"""
        entry = dict(request)
        if frozen_run:
            entry.pop('revision', None)
        starting = self.mcp.prepare_workflow(db, entry, self.definition)
        if frozen_run:
            starting['adopted'] = deepcopy(frozen_run.data['adopted'])
            if frozen_run.data.get('adopted_script'):
                starting['adopted_script'] = deepcopy(frozen_run.data['adopted_script'])
        if starting['missing']:
            return {'status': 'waiting', 'missing': starting['missing']}
        script = self.mcp.drama._production_document(db, request['episode_id'], request['script_document_id'], 'script')
        steps = {item['id']: item for item in self.definition['steps']}
        config = self.definition['director']
        selected = {key: steps[config[key]] for key in ('ideas', 'analysis', 'design', 'review')}
        artistic = config.get('artistic')
        if artistic:
            selected.update(artistic_explore=steps[artistic['explore']], artistic_text=steps[artistic['text']])
        project = self.mcp._project(db, request['project_id'])
        if artistic:
            resolved = starting['rules']
        else:
            titles = list(dict.fromkeys(title for step in selected.values() for title in step['rules']))
            resolved, missing = self.mcp._workflow_entry_rules(db, project, titles)
            if missing:
                return {'status': 'waiting', 'missing': missing}
        frozen = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']}
                  for rule in resolved}
        episode = self.mcp._episode(db, request['episode_id'])
        world = []
        for asset in alive(self.database.list(db, ASSET_PROFILE_KIND, project.id)):
            if asset.status == 'active':
                detail = self.mcp.drama.asset_profile_detail(db, asset, episode)
                fields = ('id', 'version', 'name', 'type', 'description', 'adopted_state')
                world.append({key: detail.get(key) for key in (*fields, 'relations') if artistic or key in fields})
        data = {'conversation': conversation, 'request': request,
                'input_signature': self._input_signature(db, request),
                'adopted': starting['adopted'],
                'fingerprint': self.definition['fingerprint'], 'script': frozen_run.data['script'] if frozen_run else script.data['draft'],
                'world': world, 'project': {'name': project.data.get('name'), 'format': project.data.get('format')},
                'rules': frozen, 'steps': selected, 'policy': self.definition['review'],
                'reasoning_effort': config['reasoning_effort'],
                'document_delivery': config['document_delivery'],
                'dispatch': self._dispatch(request),
                'clauses': review_groups([frozen[title] for title in selected['review']['rules']],
                                         granularity=self._dispatch(request)['review']),
                'ranges': [] if artistic else script_ranges(script.data['draft'], config['batches']), 'tasks': [],
                'agents': {role: str(uuid4()) for role in ('creative', 'director')}}
        data['source_adopted'] = materials.adopted_source(script)
        if artistic:
            try:
                library_hash, _ = director_work.inspiration_library(artistic)
            except DramaError as error:
                return {'status': 'waiting', 'missing': [error.message]}
            data['artistic'] = {'settings': artistic, 'library_hash': library_hash}
            data['project'].update({key: project.data.get(key) for key in ('intro', 'style', 'image_style', 'target_duration')})
            data['production_context'] = {'assets': [
                {key: item[key] for key in ('id', 'name', 'type', 'version') if key in item}
                for item in asset_inputs(self.mcp.drama, db, project.id)],
                'episode': {'id': episode.id, 'number': episode.data.get('no'), 'title': episode.data.get('title')},
                'sound_plan': self.mcp.sound.get_plan(db, episode.id)}
            if data['source_adopted']:
                adoption = data['source_adopted']
                source = db.get(Entity, adoption['document_id'])
                if source and source.parent == project.id:
                    try:
                        excerpt = self.mcp.sources.read_range(db, adoption['document_id'], adoption['start'],
                                                              adoption['end'], adoption['revision'])
                        if not excerpt['truncated']:
                            data['source_excerpt'] = excerpt
                    except DramaError:
                        pass
        self._enqueue(data, 'ideas', 'creative', [None] if artistic else data['ranges'])
        self._record_task_settings(data, catalog=catalog)
        row = self.database.add(db, RUN_KIND, data, status='running', parent=project.id, id=run_id)
        return self._view(row, db)

    def serial_plan_id(self, project_id):
        return 'drama-serial-%s' % project_id

    def serial_plan(self, db, project_id):
        return db.get(Entity, self.serial_plan_id(project_id))

    def serial_plan_view(self, row):
        data = row.data
        return {'project_id': row.parent, 'script_target': data.get('script_target'),
                'downstream_target': data.get('downstream_target'),
                'status': row.status, 'current_episode': data.get('current_episode'),
                'reason': data.get('reason', ''),
                'skipped_downstream': list(data.get('skipped_downstream') or [])}

    def set_serial_plan(self, db, project_id, payload):
        """登记或调整多集连写目标：剧本写到第几集、下游做到第几集；stop 停掉。"""
        project = self.mcp._project(db, project_id)
        conversation = str(payload.get('conversation') or '').strip()
        if not conversation or len(conversation) > 128:
            raise DramaError('INVALID_ARGUMENT', '请在 Harness 对话中设置连写目标')
        row = self.serial_plan(db, project.id)
        if row and row.data.get('conversation') != conversation and row.status != 'done':
            raise DramaError('SCOPE_MISMATCH', '请回到设置连写的原对话调整目标', 403)
        if payload.get('stop'):
            if row is not None:
                self.database.change(row, {**row.data, 'reason': '用户叫停'}, 'done')
            paused = self._serial_limit(db, project.id, row, 0, 0) if row else []
            return {'serial': self.serial_plan_view(row) if row is not None else None,
                    'started': [], 'updated_runs': paused}
        try:
            script_target = int(payload.get('script_target') or 0)
            downstream_target = int(payload.get('downstream_target') or 0)
        except (TypeError, ValueError):
            raise DramaError('INVALID_ARGUMENT', '请给出剧本写到第几集（数字）')
        if script_target < 1:
            raise DramaError('INVALID_ARGUMENT', '请给出剧本写到第几集')
        if downstream_target < 0 or downstream_target > script_target:
            raise DramaError('INVALID_ARGUMENT', '下游集数不能超过剧本集数')
        # 连写继承发起任务的执行设置与授权：后续各集沿用同一服务商、模型和思考强度。
        settings = normalize_task_settings(payload.get('task_settings'))
        authorization = normalize_authorization(payload.get('task_settings_authorization'), settings)
        row = self.serial_plan(db, project.id)
        data = {'script_target': script_target, 'downstream_target': downstream_target,
                'conversation': conversation, 'reason': '',
                'skipped_downstream': list((row.data.get('skipped_downstream') or [])
                                           if row is not None else [])}
        if settings is not None:
            data['task_settings'] = settings
        if authorization is not None:
            data['task_settings_authorization'] = authorization
        if row is None:
            row = self.database.add(db, SERIAL_PLAN_KIND, data, status='active',
                                    parent=project.id, id=self.serial_plan_id(project.id))
        else:
            self.database.change(row, {**row.data, **data}, 'active')
        updated = self._serial_limit(db, project.id, row, script_target, downstream_target)
        started = self._serial_catch_up(db, project, row)
        active = [{'run_id': r.id, 'kind': self._console_stage_of(r.data),
                   'episode_no': self._console_episode_no(db, r)}
                  for r in self._console_runs(db, project.id, conversation)
                  if r.status == 'running' and r.data.get('serial_owner') == row.id]
        return {'serial': self.serial_plan_view(row), 'started': started, 'pending': active,
                'updated_runs': updated}

    def _serial_limit(self, db, project_id, plan, script, downstream):
        changed = []
        for run in self._console_runs(db, project_id, plan.data['conversation']):
            if run.data.get('serial_owner') != plan.id or run.status not in ('running', 'paused'):
                continue
            no = self._console_episode_no(db, run)
            limit = script if self._console_stage_of(run.data) == 'script' else downstream
            if not no or no > limit:
                if run.status == 'running':
                    self.database.change(run, {**run.data, 'serial_paused': True}, 'paused')
                    changed.append(run.id)
            elif run.data.get('serial_paused'):
                data = deepcopy(run.data)
                data.pop('serial_paused')
                for task in data['tasks']:
                    if task['phase'] in REVIEW_PHASES and task['state'] == 'running':
                        task['state'] = 'ready'
                self.database.change(run, data, 'running')
                changed.append(run.id)
        if changed:
            self._review_queue(db)
        return changed

    def _serial_episodes(self, db, project_id):
        rows = [row for row in self.database.list(db, 'drama_episode', project_id)
                if row.status != 'deleted' and isinstance(row.data.get('no'), int)]
        return sorted(rows, key=lambda row: row.data['no'])

    def _serial_milestones(self, db, project, conversation=None):
        """已完成的剧本：采用评审已放行，或生产轮已放行；按集号返回最新一条。"""
        buckets = {}
        for row in self.database.list(db, RUN_KIND, project.id):
            data = row.data or {}
            if row.status != 'released' or (conversation and data.get('conversation') != conversation):
                continue
            if data.get('production_stage') == 'adopted_review':
                if (data.get('inputs') or {}).get('review_stage') != '写剧本':
                    continue
            elif data.get('production_stage') != 'script':
                continue
            episode = db.get(Entity, (data.get('request') or {}).get('episode_id'))
            if episode is None or episode.status == 'deleted':
                continue
            no = episode.data.get('no')
            if isinstance(no, int):
                buckets.setdefault(no, []).append(row)
        return {no: max(rows, key=lambda item: (item.created, item.id))
                for no, rows in buckets.items()}

    def _serial_script_origin(self, db, row):
        """下一集的来源与作者：生产轮用发布产物记的实际消费断点，采用轮读采用稿的出处。"""
        data = row.data or {}
        if data.get('production_stage') == 'script':
            adopted = data.get('adopted') or {}
            if not adopted.get('document_id'):
                return None, None
            published = (data.get('documents') or {}).get('script') or {}
            script = db.get(Entity, published.get('id')) if published.get('id') else None
            if script is None or script.status == 'deleted':
                return None, None
            source = dict(adopted)
            nxt = script.data.get('source_next_start')
            if isinstance(nxt, int) and nxt > 0:
                source['end'] = nxt - 1
            return source, (data.get('agents') or {}).get('production')
        adopted = data.get('adopted') or {}
        script = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
        if script is None or script.status == 'deleted':
            return None, None
        source = materials.adopted_source(script)
        if not source:
            return None, None
        return source, (data.get('agents') or {}).get('production')

    def _serial_script_identity(self, db, row):
        """本集采用剧本的编号与修订：生产轮用发布产物，采用轮用采用稿当前版本。"""
        data = row.data or {}
        if data.get('production_stage') == 'script':
            published = (data.get('documents') or {}).get('script') or {}
            script = db.get(Entity, published.get('id')) if published.get('id') else None
            if script is None or script.status == 'deleted':
                return None, None
            return script.id, script.data.get('revision') or 1
        adopted = data.get('adopted') or {}
        script = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
        if script is None or script.status == 'deleted':
            return None, None
        return script.id, script.data.get('revision') or 1

    def _serial_catch_up(self, db, project, plan):
        """按当前进度补齐该开的轮次：下一集剧本、未覆盖的下游。返回新建轮次摘要。"""
        data = plan.data
        adopted = self._serial_milestones(db, project, data['conversation'])
        if not adopted:
            return []
        latest = max(adopted)
        self.database.change(plan, {**data, 'current_episode': latest,
                                    'conversation': data.get('conversation')}, 'active')
        started = []
        if latest < data['script_target']:
            result = self._serial_start_script(db, project, plan, adopted[latest], latest + 1)
            if result:
                started.append(result)
        for no in sorted(adopted):
            if no <= data['downstream_target'] and no not in (data.get('skipped_downstream') or []):
                result = self._serial_start_director(db, project, plan, adopted[no], no)
                if result:
                    started.append(result)
        if plan.status == 'active' and latest >= data['script_target'] and all(
                no > data['downstream_target'] or no in (data.get('skipped_downstream') or [])
                or self._serial_downstream_covered(db, project, adopted[no])
                for no in adopted):
            self.database.change(plan, {**plan.data, 'current_episode': latest}, 'done')
        return started

    def _serial_script_run_exists(self, db, project_id, episode_id):
        for row in self.database.list(db, RUN_KIND, project_id):
            data = row.data or {}
            if (data.get('production_stage') == 'script'
                    and (data.get('request') or {}).get('episode_id') == episode_id
                    and row.status in ('running', 'paused', 'released')):
                return True
        return False

    def _serial_downstream_covered(self, db, project, adopted_row):
        """该集导演已起轮或剧本已不可用时，不再重复覆盖。"""
        identity = self._serial_script_identity(db, adopted_row)
        if identity is None:
            return True
        return self._serial_director_exists(db, project, identity[0])

    def _serial_director_exists(self, db, project, script_id):
        for row in self.database.list(db, RUN_KIND, project.id):
            data = row.data or {}
            request = data.get('request') or {}
            if (data.get('production_stage') not in ('adopted_review',)
                    and 'script_document_id' in request
                    and request.get('script_document_id') == script_id
                    and row.status in ('running', 'paused', 'released')):
                return True
        return False

    def _serial_start_script(self, db, project, plan, adopted_row, next_no):
        """用同一写手开下一集剧本：沿用来源与下一段起点，缺出处时暂停计划并报缺。"""
        data = plan.data
        source, author = self._serial_script_origin(db, adopted_row)
        if not source:
            self.database.change(plan, {**data,
                'reason': '第%s集剧本无原文出处，无法自动开下一集；请补充后重新设置连写目标' % (next_no - 1)}, 'paused')
            return None
        script_id, rev = self._serial_script_identity(db, adopted_row)
        previous = db.get(Entity, script_id) if script_id else None
        published = adopted_row.data.get('documents') or {}
        released = published.get('script') or published.get('reviewed_work') or adopted_row.data.get('adopted') or {}
        if not previous or not author or released.get('revision') != rev:
            self.database.change(plan, {**data, 'reason': '上集采用稿版本不一致或缺少原写手'}, 'paused')
            return None
        doc = db.get(Entity, source['document_id'])
        if not doc or doc.status == 'deleted' or doc.parent != project.id:
            self.database.change(plan, {**data, 'reason': '原文已移除，请补充后继续'}, 'paused')
            return None
        if source['revision'] != (doc.data.get('revision') or 1):
            old = self.mcp.sources.read_range(db, doc.id, 1, source['end'], source['revision'])
            new = self.mcp.sources.read_range(db, doc.id, 1, source['end'])
            if old['content'] != new['content']:
                self.database.change(plan, {**data, 'reason': '前集已采用的原文段落已变化，请核对出处'}, 'paused')
                return None
        text = previous.data.get('draft') or ''
        ending, _, notes = text.partition('## 结束状态与后续接续')
        handoff = {'document_id': previous.id, 'revision': rev, 'episode_no': next_no - 1,
                   'source': source, 'ending': ending.rstrip().split('\n\n')[-1],
                   'handoff': previous.data.get('episode_handoff') or notes.strip() or ending.strip()}
        episodes = {row.data['no']: row for row in self._serial_episodes(db, project.id)}
        episode = episodes.get(next_no)
        if episode is None:
            episode = self.database.add(db, 'drama_episode', {'no': next_no, 'title': '第%02d集' % next_no},
                                        'active', parent=project.id)
        if self._serial_script_run_exists(db, project.id, episode.id):
            return None
        start = int(source['end']) + 1
        request_id = 'serial-script-%s-%s-%s-%s-%s' % (
            project.id, next_no, source['document_id'], source['revision'], start)
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, "%s:%s" % (data["conversation"], request_id)).hex}'
        if db.get(Entity, run_id) is not None:
            return None
        request = {'project_id': project.id, 'episode_id': episode.id, 'stage': 'script',
                   'source_document_id': source['document_id'], 'start': start, 'previous_episode': handoff}
        self._inherit_task_settings(request, plan.data)
        try:
            view = self._start_production(db, run_id, data['conversation'], request, author=author)
        except DramaError as error:
            self.database.change(plan, {**plan.data, 'reason': '第%s集开工失败：%s' % (next_no, error.message)},
                                 'paused')
            return None
        if isinstance(view, dict) and view.get('status') == 'waiting':
            self.database.change(plan, {**plan.data,
                'reason': '第%s集开工缺料：%s' % (next_no, '；'.join(view.get('missing') or []))}, 'paused')
            return None
        child = db.get(Entity, run_id)
        self.database.change(child, {**child.data, 'serial_owner': plan.id})
        return {'kind': 'script', 'episode_no': next_no, 'run_id': run_id}

    def _serial_start_director(self, db, project, plan, adopted_row, no):
        """该集剧本采用后按正常流程进导演：目标集内未起轮即起一轮。"""
        data = plan.data
        identity = self._serial_script_identity(db, adopted_row)
        if identity is None:
            return None
        script_id, revision = identity
        if self._serial_director_exists(db, project, script_id):
            return None
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, "%s:serial-director-%s-%s-%s-%s" % (data["conversation"], project.id, no, script_id, revision)).hex}'
        request = {'project_id': project.id,
                   'episode_id': (adopted_row.data.get('request') or {}).get('episode_id'),
                   'script_document_id': script_id, 'revision': revision}
        self._inherit_task_settings(request, plan.data, adopted_row.data)
        existing = db.get(Entity, run_id)
        if existing is not None:
            return None
        try:
            view = self._start_director_run(db, run_id, data['conversation'], request)
            if view.get('status') == 'waiting':
                self.database.change(plan, {**plan.data, 'reason': '第%s集导演缺料：%s' % (
                    no, '；'.join(view.get('missing') or []))}, 'paused')
                return None
        except DramaError as error:
            self.database.change(plan, {**plan.data, 'reason': '第%s集导演开工失败：%s' % (no, error.message)},
                                 'paused')
            return None
        child = db.get(Entity, run_id)
        self.database.change(child, {**child.data, 'serial_owner': plan.id})
        return {'kind': 'director', 'episode_no': no, 'run_id': run_id}

    def _maybe_continue_serial(self, db, row, data, status):
        """轮次放行后的连写衔接：剧本生产放行或采用评审放行写剧本，即按计划续下一集与下游。失败只暂停计划，不影响本次交稿。

        恢复范围只在本次恢复和对应任务内生效：明确“只恢复当前节点、放行即停”时，
        本步放行不自动续写下一集或下游；用户明确恢复全流程后再解除。
        """
        try:
            if status != 'released':
                return
            scope = (data.get('resume_scope') or {})
            if scope.get('scope') == 'current_node':
                # 放行即停：只记录本次未自动续写，不改连写计划目标，等用户明确恢复全流程。
                self.database.change(row, {**row.data, 'serial_skipped': {
                    'reason': '恢复范围仅限当前节点，放行即停，未自动续写下一集或下游',
                    'resume_scope': scope, 'at': int(time.time()),
                    'next_action': '需要继续连写时，由用户明确恢复全流程后按连写目标补开轮次'}})
                return
            release_stop = data.get('release_stop') if isinstance(
                data.get('release_stop'), dict) else {}
            if release_stop.get('requested_stop'):
                # 放行即停优先于连写：只有用户明确恢复全流程才会解除，自动恢复或普通收稿不能绕过。
                self.database.change(row, {**row.data, 'serial_skipped': {
                    'reason': '已设置放行即停，未自动续写下一集或下游',
                    'release_stop': release_stop, 'at': int(time.time()),
                    'next_action': '需要继续连写时，由用户明确恢复全流程后再按连写目标补开轮次'}})
                return
            stage = data.get('production_stage')
            if stage == 'script':
                pass
            elif stage == 'adopted_review' and (data.get('inputs') or {}).get('review_stage') == '写剧本':
                pass
            else:
                return
            plan = self.serial_plan(db, row.parent)
            if plan is None or plan.status != 'active':
                return
            if plan.data.get('conversation') != data.get('conversation'):
                return
            with db.begin_nested():
                started = self._serial_catch_up(db, self.mcp._project(db, row.parent), plan)
                self.database.change(row, {**row.data, 'serial': self.serial_plan_view(plan), 'started': started})
        except Exception as error:
            plan = self.serial_plan(db, row.parent)
            if plan is not None and plan.status == 'active':
                reason = getattr(error, 'message', str(error)) or '自动续写失败'
                self.database.change(plan, {**plan.data, 'reason': '连写暂停：%s' % reason}, 'paused')
                self.database.change(row, {**row.data, 'serial': self.serial_plan_view(plan), 'started': []})

    # ------------------------------------------------------------ 运行主控台
    CONSOLE_STAGE_LABELS = {'script': '写剧本', 'director': '导演设计', 'world': '物理世界整理',
                            'storyboard': '转分镜', 'image_plan': '素材规划', 'image_prepare': '生图备图',
                            'image_review': '图片审核', 'video_prompt': '写提示词'}
    CONSOLE_STAGE_NAMES = {**{v: k for k, v in CONSOLE_STAGE_LABELS.items()},
                           **{k: k for k in CONSOLE_STAGE_LABELS}}
    CONSOLE_STAGE_ORDER = {k: i for i, k in enumerate(CONSOLE_STAGE_LABELS)}
    CONSOLE_STATUS_LABELS = {'running': '进行中', 'paused': '暂停', 'released': '已放行', 'abandoned': '已废弃'}

    class _ConsoleWaiting(Exception):
        """主控台缺料：不建轮，只报缺什么。"""

        def __init__(self, missing):
            super().__init__('；'.join(missing))
            self.missing = list(missing)

    @classmethod
    def _console_stage_of(cls, data):
        """按实际工序识别轮次，采用评审归入对应阶段；步骤与任务冲突时不猜阶段。"""
        data = data or {}
        stage = data.get('production_stage')
        if stage in cls.CONSOLE_STAGE_ORDER:
            return stage
        if stage == 'adopted_review':
            return cls.CONSOLE_STAGE_NAMES.get((data.get('inputs') or {}).get('review_stage'))
        inference = cls._stage_inference(data)
        return inference['stage'] if inference['stage'] in cls.CONSOLE_STAGE_ORDER else None

    def _console_runs(self, db, project_id, conversation=None, *, include_dispatcher=False):
        rows = []
        for row in self.database.list(db, RUN_KIND, project_id):
            if row.status == 'deleted':
                continue
            if (conversation and (row.data.get('conversation') or '') != conversation
                    and not (include_dispatcher and (row.data.get('dispatch_owner') or {}).get('agent_id') == conversation)):
                continue
            rows.append(row)
        return rows

    @staticmethod
    def _console_task_summary(data):
        for task in (data or {}).get('tasks') or []:
            if task.get('state') in ACTIVE_TASKS:
                return task
        return None

    @staticmethod
    def _console_adopted(data):
        adopted = (data or {}).get('adopted')
        if isinstance(adopted, dict) and adopted.get('document_id'):
            return adopted.get('document_id'), adopted.get('revision') or 0
        return None, None

    def _console_latest_adopted_revision(self, db, project_id, document_id):
        """该稿件最新采用修订：已放行采用评审里的最大修订；没有则返回 None。"""
        latest = None
        for row in self.database.list(db, RUN_KIND, project_id):
            data = row.data or {}
            if row.status != 'released' or data.get('production_stage') != 'adopted_review':
                continue
            adopted = data.get('adopted') or {}
            if adopted.get('document_id') == document_id:
                revision = adopted.get('revision') or 0
                latest = revision if latest is None else max(latest, revision)
        return latest

    def _console_episode_no(self, db, row):
        episode = db.get(Entity, ((row.data or {}).get('request') or {}).get('episode_id'))
        if episode is None or episode.kind != 'drama_episode':
            return None
        return episode.data.get('no')

    def _console_wait_text(self, db, row):
        data = row.data or {}
        waiting = data.get('waiting_on') or {}
        if not waiting:
            return None
        target = db.get(Entity, waiting.get('run_id')) if waiting.get('run_id') else None
        state = '（已暂停）' if target is not None and target.status == 'paused' else ''
        return '等第%s集%s%s' % (waiting.get('episode_no'), waiting.get('stage_label') or '上游', state)

    def console_overview(self, db, project_id, conversation=None):
        """运行一览：本项目本对话的全部轮次，含状态、当前任务、缺料、采用稿版本与过时标注。"""
        project = self.mcp._project(db, project_id)
        stats = self._review_stats(db)
        items = []
        for row in self._console_runs(db, project.id, conversation, include_dispatcher=True):
            data = row.data or {}
            stage = self._console_stage_of(data)
            episode_no = self._console_episode_no(db, row)
            status = row.status
            display = self.CONSOLE_STATUS_LABELS.get(status, status)
            source = self._console_task_summary(data)
            active = None
            if source:
                situation = self._situation_view(data, row, source, db=db)
                active = {'phase': source.get('phase'), 'agent': source.get('agent'),
                          'task_id': source['id'], 'code': self._task_code(db, row, source),
                          'state': source.get('state'), 'claimed': bool(source.get('claimed_at')),
                          'delivery_state': situation['dispatch_delivery']['state'],
                          'author_started': situation['author_started']['known'],
                          'situation': situation['code'], 'situation_label': situation['label'],
                          'next_action': situation.get('next_action')}
            adopted_id, adopted_rev = self._console_adopted(data)
            stale = False
            if adopted_id:
                latest = self._console_latest_adopted_revision(db, project.id, adopted_id)
                stale = latest is not None and adopted_rev < latest
            wait_text = self._console_wait_text(db, row)
            pause = data.get('pause') or None
            waiting_reviews = sum(1 for task in data.get('tasks') or []
                                  if task.get('phase') in REVIEW_PHASES and task.get('state') == 'ready'
                                  and not task.get('agent'))
            if status == 'paused' and pause:
                # 暂停原因分开展示：人工打断、连接中断、待补交和校验退回不能混成一个"暂停"。
                display = PAUSE_LABELS.get(pause.get('kind'), '暂停')
                wait_text = wait_text or pause.get('message')
            elif status == 'running' and data.get('waiting_material'):
                wait_text = wait_text or ('等补料：' + '；'.join(
                    data['waiting_material'].get('missing') or []))
            elif status == 'running' and (active is None or not active.get('agent')) and waiting_reviews:
                display = '排队'
                wait_text = wait_text or '等审核名额'
            elif status == 'running' and active is None:
                display = '等待'
                wait_text = wait_text or '等任务派发'
            elif status == 'running' and active:
                if source.get('interruption'):
                    display = '等待重试' if source['interruption'].get('state') == 'retry_wait' else '待负责人处理'
                elif not active['claimed']:
                    display = '待领取'
                elif not active['author_started']:
                    display = '投递失败' if active['delivery_state'] == 'failed' else '待确认开工'
                # waiting_on 只表示工作流阻塞/依赖。领取与开工诊断在 current_task 中单列。
            abandoned = data.get('abandoned') or {}
            labels = self._dispatch_labels(data.get('dispatch'))
            received = [task for task in data.get('tasks') or [] if task.get('state') == 'received']
            last = (max(enumerate(received), key=lambda pair: (pair[1].get('received_at') or 0, pair[0]))[1]
                    if received else None)
            documents = data.get('documents') or {}
            project_write = ([value['id'] for value in documents.values()
                              if isinstance(value, dict) and value.get('id')]
                             if status == 'released' else None)
            items.append({'run_id': row.id, 'code': self._run_code(db, row), 'episode_no': episode_no,
                          'stage': self.CONSOLE_STAGE_LABELS.get(stage, data.get('production_stage') or ''),
                          'status': display, 'raw_status': status,
                          'current_task': active, 'adopted_document_id': adopted_id,
                          'adopted_revision': adopted_rev if adopted_id else None,
                          'stale': stale, 'waiting_on': wait_text,
                          'waiting_material': data.get('waiting_material'),
                          'corrections': data.get('corrections') or [],
                          'dispatch_owner': data.get('dispatch_owner'),
                          **self._settings_state(data),
                          'dispatch': labels if data.get('dispatch') else None,
                          'dispatch_text': self._dispatch_text(data) if data.get('dispatch') else None,
                          'supersedes': (data.get('supersedes') or {}).get('run_id'),
                          'superseded_by': (data.get('superseded_by') or {}).get('run_id'),
                          'abandoned': {'by': abandoned.get('by'), 'at': abandoned.get('at'),
                                        'reason': abandoned.get('reason')} if abandoned else None,
                          'pause': pause,
                          'queue': {**stats, 'reviewer_capacity': (data.get('policy') or {}).get('reviewer_capacity')},
                          'received_range': [{'phase': task.get('phase'), 'scope': task.get('scope'),
                                              'agent': task.get('agent'), 'received_at': task.get('received_at')}
                                             for task in received],
                          'last_receipt': ({'task_id': last['id'], 'phase': last.get('phase'),
                                            'receipt_id': (last.get('receipt') or {}).get('receipt_id')}
                                           if last else None),
                          'project_write': project_write,
                          'conversation': data.get('conversation')})
        items.sort(key=lambda item: (item['episode_no'] if isinstance(item['episode_no'], int) else 10 ** 9,
                                     item['run_id']))
        return items

    def _console_resolve_episode(self, db, project, payload):
        if payload.get('episode_id'):
            episode = self.mcp._episode(db, payload['episode_id'])
            if episode.parent != project.id:
                raise DramaError('SCOPE_MISMATCH', '本集不属于指定项目')
            return episode
        try:
            no = int(payload.get('episode_no') or 0)
        except (TypeError, ValueError):
            no = 0
        if no < 1:
            raise DramaError('INVALID_ARGUMENT', '请指定要操作的集号')
        for row in self.database.list(db, 'drama_episode', project.id):
            if row.status != 'deleted' and row.data.get('no') == no:
                return row
        raise DramaError('NOT_FOUND', '第%s集不存在' % no, 404)

    @staticmethod
    def _console_outputs(row):
        data = row.data
        if data.get('production_stage') == 'adopted_review':
            adopted = data.get('adopted', {})
            work = (data.get('documents') or {}).get('reviewed_work') or {}
            return {(adopted.get('document_id'), work.get('revision', adopted.get('revision')))}
        return {(v['id'], v['revision']) for v in (data.get('documents') or {}).values()
                if isinstance(v, dict) and v.get('id') and v.get('revision')}

    def _console_downstream(self, db, project, conversation, episode_id, stage, base):
        """同集更靠后阶段、还在跑的轮次：重跑或废弃时需要联动的对象。"""
        linked = self._console_outputs(base)
        parents = {base.id}
        found = []
        rows = self._console_runs(db, project.id, conversation)
        for row in sorted(rows, key=lambda r: self.CONSOLE_STAGE_ORDER.get(self._console_stage_of(r.data), 99)):
            if row.status == 'abandoned' or (row.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            other = self._console_stage_of(row.data)
            if other is None or self.CONSOLE_STAGE_ORDER[other] <= self.CONSOLE_STAGE_ORDER[stage]:
                continue
            inputs = row.data.get('inputs') or {}
            used = [row.data.get('adopted'), row.data.get('adopted_script'),
                    inputs.get('world_adopted'), inputs.get('image_plan_adopted')]
            refs = {(r.get('document_id'), r.get('revision')) for r in used if r}
            if not refs.intersection(linked) and (row.data.get('request') or {}).get('image_preparation_run_id') not in parents:
                continue
            parents.add(row.id)
            linked.update(self._console_outputs(row))
            if row.status in ('running', 'paused'):
                found.append(row)
        return found

    def _console_impact(self, db, project, conversation, row, stage, episode_no):
        downstream = [{'run_id': item.id, 'episode_no': episode_no,
                       'stage': self.CONSOLE_STAGE_LABELS.get(self._console_stage_of(item.data), ''),
                       'status': self.CONSOLE_STATUS_LABELS.get(item.status, item.status)}
                      for item in self._console_downstream(
                          db, project, conversation, (row.data.get('request') or {}).get('episode_id'), stage, row)]
        effect = None
        plan = self.serial_plan(db, project.id)
        if (plan is not None and plan.status in ('active', 'done') and plan.data.get('conversation') == conversation and stage != 'script'
                and isinstance(episode_no, int) and episode_no <= int(plan.data.get('downstream_target') or 0)):
            effect = '第%s集下游在连写计划内，废弃后计划将跳过自动重建' % episode_no
        return {'downstream_runs': downstream, 'serial_plan_effect': effect}

    @staticmethod
    def _console_conversation(payload):
        conversation = str(payload.get('conversation') or '').strip()
        if not conversation or len(conversation) > 128:
            raise DramaError('INVALID_ARGUMENT', '主控台操作须绑定 Harness 对话')
        return conversation

    def abandon_run(self, db, project_id, payload):
        """叫停整轮：预览先给影响，确认后废弃留痕；连写覆盖的下游记跳过，不再自动重建。"""
        project = self.mcp._project(db, project_id)
        conversation = self._console_conversation(payload)
        run_id = str(payload.get('run_id') or '').strip()
        if not run_id:
            raise DramaError('INVALID_ARGUMENT', '请指定要叫停的轮次')
        row = db.get(Entity, run_id)
        if row is None or row.kind != RUN_KIND or row.parent != project.id or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '轮次不存在', 404)
        if (row.data.get('conversation') or '') != conversation:
            raise DramaError('NOT_FOUND', '该轮次不属于当前 Harness 对话', 404)
        if row.status == 'released':
            raise DramaError('INVALID_ARGUMENT', '已放行的轮次不能叫停，只能重跑')
        stage = self._console_stage_of(row.data)
        episode_no = self._console_episode_no(db, row)
        impact = self._console_impact(db, project, conversation, row, stage, episode_no) if stage else {
            'downstream_runs': [], 'serial_plan_effect': None}
        if row.status == 'abandoned':
            return {'run_id': row.id, 'status': 'abandoned', 'impact': impact,
                    'abandoned': row.data.get('abandoned')}
        if payload.get('preview_only'):
            return {'run_id': row.id, 'status': row.status, 'impact': impact, 'preview': True}
        reason = str(payload.get('reason') or '').strip()
        if not reason:
            raise DramaError('INVALID_ARGUMENT', '请说明叫停原因，用于留痕')
        data = deepcopy(row.data)
        data['abandoned'] = {'by': conversation, 'at': int(time.time()), 'reason': reason}
        self.database.change(row, data, 'abandoned')
        self._review_queue(db)
        skipped = None
        plan = self.serial_plan(db, project.id)
        if (plan is not None and plan.status in ('active', 'done') and plan.data.get('conversation') == conversation and stage != 'script'
                and isinstance(episode_no, int) and episode_no <= int(plan.data.get('downstream_target') or 0)):
            skipped = sorted(set((plan.data.get('skipped_downstream') or []) + [episode_no]))
            self.database.change(plan, {**plan.data, 'skipped_downstream': skipped})
        return {'run_id': row.id, 'status': 'abandoned', 'impact': impact,
                'abandoned': data['abandoned'], 'skipped_downstream': skipped}

    def _console_superseded(self, db, project, conversation, episode_id, stage):
        """重跑基准：同集同阶段最新已放行的轮次；剧本以采用评审为准。"""
        candidates = []
        for row in self._console_runs(db, project.id, conversation):
            if row.status != 'released':
                continue
            if (row.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            if stage == 'script':
                if row.data.get('production_stage') == 'script' or (
                        row.data.get('production_stage') == 'adopted_review'
                        and (row.data.get('inputs') or {}).get('review_stage') == '写剧本'):
                    candidates.append(row)
            elif self._console_stage_of(row.data) == stage and row.data.get('production_stage') != 'adopted_review':
                candidates.append(row)
        candidates.sort(key=lambda row: (row.created, row.id))
        if candidates:
            return candidates[-1]
        for row in self._console_runs(db, project.id, conversation):
            if row.status not in ('running', 'paused'):
                continue
            if (row.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            if self._console_stage_of(row.data) == stage:
                raise DramaError('INVALID_ARGUMENT', '该轮还在跑，请先叫停再重跑')
        raise DramaError('NOT_FOUND', '该集该阶段还没有可重跑的轮次', 404)

    def _console_latest_adopted_script(self, db, project, conversation, episode_id):
        """该集最新采用剧本：同对话已放行采用评审指向的剧本稿。"""
        episode = db.get(Entity, episode_id)
        latest = self._serial_milestones(db, project, conversation).get(episode.data['no'])
        if latest:
            key, rev = self._serial_script_identity(db, latest)
            return db.get(Entity, key) if key else None
        return None

    def rerun_stage(self, db, project_id, payload):
        """从指定集与阶段重跑：新编号、与被替代轮次留链；下游必须二选一；缺料不建轮。"""
        project = self.mcp._project(db, project_id)
        conversation = self._console_conversation(payload)
        raw_stage = str(payload.get('stage') or '').strip()
        stage = self.CONSOLE_STAGE_NAMES.get(raw_stage)
        if stage is None:
            raise DramaError('INVALID_ARGUMENT', '请选择工作流中已有的制作阶段')
        downstream = payload.get('downstream')
        if downstream not in ('wait_new', 'keep_old'):
            raise DramaError('INVALID_ARGUMENT', '请明确下游怎么办：等新版还是继续旧版')
        reason = str(payload.get('reason') or '').strip()
        if not reason:
            raise DramaError('INVALID_ARGUMENT', '请说明重跑原因，用于留链')
        episode = self._console_resolve_episode(db, project, payload)
        episode_no = episode.data.get('no')
        base = self._console_superseded(db, project, conversation, episode.id, stage)
        try:
            request = self._console_rerun_request(db, project, episode, stage, base, payload)
        except self._ConsoleWaiting as waiting:
            return {'episode_no': episode_no, 'stage': stage, 'status': 'waiting',
                    'missing': waiting.missing}
        # 重建沿用被替代轮次保存的执行设置与授权；阶段配置不能借重跑改动模型。
        self._inherit_task_settings(request, base.data)
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, "rerun:%s:%s:%s" % (conversation, base.id, digest(request))).hex}'
        existing = db.get(Entity, run_id)
        downstream_rows = self._console_downstream(db, project, conversation, episode.id, stage, base)
        impact = self._console_impact(db, project, conversation, base, stage, episode_no)
        if payload.get('preview_only'):
            return {'run_id': run_id, 'episode_no': episode_no, 'stage': stage, 'impact': impact,
                    'preview': True, 'exists': existing is not None}
        if existing is not None:
            return {**self._view(existing, db), 'note': '沿用已重跑的轮次'}
        prior = None
        if payload.get('adopted_revision') is not None:
            wanted = int(payload['adopted_revision'])
            candidates = [r for r in self._console_runs(db, project.id, conversation)
                          if self._console_stage_of(r.data) == stage and r.status == 'released'
                          and r.data.get('production_stage') != 'adopted_review'
                          and r.data['request'].get('episode_id') == episode.id
                          and r.data['request'].get('segment_id') == request.get('segment_id')
                          and r.data['adopted'].get('revision') == wanted
                          and r.data['adopted']['document_id'] == (request.get('script_document_id')
                              or request.get('source_document_id') or request.get('director_document_id')
                              or base.data['adopted']['document_id'])]
            prior = max(candidates, key=lambda r: (r.created, r.id), default=None)
            adopted_doc = db.get(Entity, prior.data['adopted']['document_id']) if prior else None
            if prior and (not adopted_doc or adopted_doc.status == 'deleted'):
                return {'status': 'waiting', 'missing': ['采用稿已移除']}
        request['console_rerun'] = True
        if stage == 'image_review':
            return {'status': 'waiting', 'missing': ['同一张图只独立审核一轮，返修由原作者自检，换图后方可发审']}
        if stage == 'director':
            view = self._start_director_run(db, run_id, conversation, request, frozen_run=prior)
        elif stage == 'world':
            view = self._start_world(db, run_id, conversation, request, frozen_run=prior)
        else:
            prepared = deepcopy(prior.data['inputs']) if prior else None
            if not prepared and payload.get('adopted_revision') is not None and stage != 'script':
                return {'status': 'waiting', 'missing': ['该修订没有可追查的采用记录']}
            view = self._start_production(db, run_id, conversation, request, prepared_inputs=prepared)
        if isinstance(view, dict) and view.get('status') == 'waiting':
            return {'run_id': run_id, 'episode_no': episode_no, 'stage': stage,
                    'status': 'waiting', 'missing': view.get('missing') or []}
        data = deepcopy(db.get(Entity, run_id).data)
        if prior:
            data['pinned_to'] = deepcopy(prior.data['adopted'])
        data['supersedes'] = {'run_id': base.id, 'reason': reason, 'at': int(time.time()), 'by': conversation}
        self.database.change(db.get(Entity, run_id), data)
        base_data = deepcopy(base.data)
        base_data['superseded_by'] = {'run_id': run_id, 'reason': reason,
                                      'at': int(time.time()), 'by': conversation}
        self.database.change(base, base_data)
        handled = []
        for item in downstream_rows:
            item_data = deepcopy(item.data)
            if downstream == 'wait_new':
                item_data['waiting_on'] = {'run_id': run_id, 'episode_no': episode_no,
                                           'stage': stage,
                                           'stage_label': self.CONSOLE_STAGE_LABELS[stage]}
                self.database.change(item, item_data, 'paused')
            else:
                adopted_id, adopted_rev = self._console_adopted(item_data)
                item_data['pinned_to'] = {'document_id': adopted_id, 'revision': adopted_rev,
                                          'note': '钉死旧修订，等新版请重跑本阶段'}
                self.database.change(item, item_data)
            handled.append({'run_id': item.id,
                            'stage': self.CONSOLE_STAGE_LABELS.get(self._console_stage_of(item.data), ''),
                            'action': 'paused_wait_new' if downstream == 'wait_new' else 'pinned_keep_old'})
        self._review_queue(db)
        plan_note = self._console_rerun_plan(db, project, conversation, stage, episode_no, reason)
        return {'run_id': run_id, 'episode_no': episode_no, 'stage': stage,
                'supersedes': base.id, 'downstream': handled, 'impact': impact, 'plan': plan_note}

    def _console_rerun_request(self, db, project, episode, stage, base, payload):
        override = payload.get('adopted_revision')
        if override is not None:
            try:
                override = int(override)
            except (TypeError, ValueError):
                raise DramaError('INVALID_ARGUMENT', '采用修订须是数字')
            if override < 1:
                raise DramaError('INVALID_ARGUMENT', '采用修订须是数字')
        if stage == 'script':
            script = self._console_latest_adopted_script(
                db, project, (base.data.get('conversation') or ''), episode.id)
            if script is None:
                raise self._ConsoleWaiting(['该集没有可用的采用剧本'])
            source = materials.adopted_source(script)
            if not source:
                raise self._ConsoleWaiting(['采用剧本无原文出处，重跑前请先补充'])
            source_doc = db.get(Entity, source['document_id'])
            if source_doc is None or source_doc.status == 'deleted':
                raise self._ConsoleWaiting(['原文已移除，重跑前请先补料'])
            revision = override if override is not None else (source_doc.data.get('revision') or 1)
            request = {'project_id': project.id, 'episode_id': episode.id, 'stage': 'script',
                       'source_document_id': source['document_id'], 'start': source['start']}
            if source.get('end'):
                request['end'] = source['end']
            if override is not None:
                request['revision'] = revision
            return request
        if stage == 'director':
            script = self._console_latest_adopted_script(
                db, project, (base.data.get('conversation') or ''), episode.id)
            if script is None:
                key = (base.data.get('adopted') or {}).get('document_id')
                script = db.get(Entity, key) if key else None
            if not script or script.status == 'deleted':
                raise self._ConsoleWaiting(['该集没有可用的采用剧本'])
            revision = override if override is not None else (script.data.get('revision') or 1)
            request = {'project_id': project.id, 'episode_id': episode.id,
                       'script_document_id': script.id, 'revision': revision}
            # 重跑沿用原开工的派发粒度，避免审核粒度在重跑时回落配置默认。
            for key in ('write_granularity', 'review_granularity'):
                if base.data['request'].get(key):
                    request[key] = base.data['request'][key]
            return request
        request = dict(base.data['request'])
        if override is None:
            rows = self._console_runs(db, project.id, base.data['conversation'])
            rows = sorted((r for r in rows if r.status == 'released' and
                           r.data['request'].get('episode_id') == episode.id), key=lambda r: (r.created, r.id), reverse=True)
            for key, doc in (('director_document_id', 'director_design'), ('storyboard_document_id', 'storyboard'),
                             ('image_plan_document_id', 'image_plan')):
                if key not in request:
                    continue
                latest = next((r.data['documents'][doc] for r in rows if (r.data.get('documents') or {}).get(doc)), None)
                if latest:
                    request[key] = latest['id']
        if override is not None:
            request['revision'] = override
        else:
            request.pop('revision', None)
        return request

    def _console_rerun_plan(self, db, project, conversation, stage, episode_no, reason):
        """剧本重跑导致集号倒退时暂停连写计划，等用户确认方向；其他情况不动计划。"""
        plan = self.serial_plan(db, project.id)
        if plan is None or plan.status != 'active' or stage != 'script':
            return None
        if not isinstance(episode_no, int) or episode_no > int(plan.data.get('current_episode') or 0):
            return None
        note = '第%s集剧本重跑导致集号倒退，计划暂停：%s；请确认继续按原计划走还是改目标' % (episode_no, reason)
        self.database.change(plan, {**plan.data, 'reason': note}, 'paused')
        return note

    def review_target(self, db, payload):
        stage = payload.get('stage')
        kind = REVIEW_TARGET_TYPES.get(stage)
        episode = self.mcp._episode(db, payload.get('episode_id'))
        project_id = payload.get('project_id') or episode.parent
        if kind is None or episode.status == 'deleted' or episode.parent != project_id:
            raise DramaError('INVALID_ARGUMENT', '请选择本集可审核的实际版本')
        if kind == 'prompt':
            target = self.mcp.drama._row(db, payload.get('prompt_id'), 'drama_prompt')
            segment = self.mcp.drama._row(db, target.parent, 'drama_segment')
            if target.status == 'deleted' or segment.status == 'deleted' or segment.parent != episode.id:
                raise DramaError('SCOPE_MISMATCH', '提示词不属于本集或已删除', 409)
        else:
            target = self.mcp.drama._production_document(db, episode.id, payload.get('document_id'), kind)
            if doc_scope(target.data) != 'episode':
                raise DramaError('INVALID_ARGUMENT', '项目级文档不能作为本集创作作品')
        return target, project_id, episode.id

    def existing_review(self, db, target):
        run = db.get(Entity, target.data.get('pipeline_run_id')) if target.data.get('pipeline_run_id') else None
        return (run if run and run.status == 'released' and any(
            isinstance(document, dict) and document.get('id') == target.id
            and document.get('revision') == target.data.get('revision')
            for document in (run.data.get('documents') or {}).values()) else None)

    def _target_scope(self, db, payload):
        """只传稿件编号时反推所属集（兼容旧调用：凭证只带项目时按稿件找集）。"""
        if payload.get('document_id'):
            row = self.mcp.drama._row(db, payload['document_id'], 'drama_document')
            episode_id = row.data.get('episode_id') or row.parent
            return {'episode_id': episode_id}
        if payload.get('prompt_id'):
            prompt = self.mcp.drama._row(db, payload['prompt_id'], 'drama_prompt')
            segment = self.mcp.drama._row(db, prompt.parent, 'drama_segment')
            return {'episode_id': segment.parent}
        return {}

    def handoff_review(self, db, payload, *, submit=False):
        payload = dict(payload)
        if not payload.get('episode_id'):
            payload.update(self._target_scope(db, payload))
        target, project_id, episode_id = self.review_target(db, payload)
        result = {'provider': 'deepseek_harness', 'stage': payload['stage'], 'rounds': 1,
                  'project_id': project_id, 'episode_id': episode_id, 'target_id': target.id,
                  'revision': target.data.get('revision')}
        # 入口侧能提供所属对话和原作者子会话时一并登记，供后续独立审核交接复核。
        for key in ('conversation', 'author_session_id'):
            if nonempty_text(payload.get(key)):
                result[key] = payload[key].strip()
        if run := self.existing_review(db, target):
            return {**result, 'status': 'released', 'run_id': run.id, 'reason': '已由原作者自检放行，沿用原审核记录。'}
        request_id = f'drama-harness-review-{uuid5(NAMESPACE_URL, target.id).hex}'
        # 交接编号也对外给六位短编号，主 Agent 转交和用户核对都用它；原编号继续有效。
        handoff_code = (self.short_ids.code_for(db, 'handoff', request_id, scope=project_id)
                        if self.short_ids is not None else None)
        previous = db.get(Entity, request_id)
        if previous and previous.data.get('run_id'):
            run = db.get(Entity, previous.data['run_id'])
            return {**result, 'status': 'waiting' if run.status == 'released' else run.status,
                    'run_id': run.id, 'review_request_id': request_id, 'review_request_code': handoff_code,
                    'reason': '请在原 DeepSeek Harness 对话继续本轮审核或原作者自检。'}
        if target.data.get('pipeline_run_id'):
            return {**result, 'status': 'waiting', 'reason': '稿件已在 Harness 工作流中交付。请回原作者会话处理当前修订。'}
        if submit:
            db.scalar(select(Entity.id).where(Entity.id == target.id).with_for_update())
            previous = db.get(Entity, request_id)
            if previous is None:
                self.database.add(db, REVIEW_REQUEST_KIND, result, status='queued', parent=project_id, id=request_id)
            elif not previous.data.get('run_id') and previous.data['revision'] != result['revision']:
                # 只更新版本相关字段，保留已登记的作者和所属对话。
                self.database.change(previous, {**previous.data, **result})
        return {**result, 'status': 'awaiting_harness' if submit or previous else 'ready', 'review_request_id': request_id,
                'review_request_code': handoff_code,
                'reason': '请在原 DeepSeek Harness 对话交接此审核。独立审核一轮，返修由原作者自检。'}

    def start_adopted_review(self, payload, conversation, *, settings=None, authorization=None, catalog=None):
        review_id, author = payload.get('review_request_id'), payload.get('author_session_id')
        if self.short_ids is not None and isinstance(review_id, str) and short_ids.is_valid(review_id):
            # 交接编号同样接受六位短编号，先解析成内部交接编号。
            with self.lock, self.database.transaction() as db:
                review_id = self.short_ids.resolve(db, review_id, kind='handoff')
        if not nonempty_text(review_id) or not nonempty_text(author) or len(author) > 128 or author == conversation:
            raise DramaError('INVALID_ARGUMENT', '请提供审核交接编号和原作者子会话')
        with self.lock, self.database.transaction() as db:
            handoff = db.scalar(select(Entity).where(Entity.id == review_id, Entity.kind == REVIEW_REQUEST_KIND).with_for_update())
            if not handoff:
                raise DramaError('NOT_FOUND', '审核交接未登记', 404)
            request = handoff.data
            if request.get('conversation') and request['conversation'] != conversation:
                raise DramaError('NOT_FOUND', '该审核交接不属于当前 Harness 对话', 404)
            if request.get('run_id'):
                # 重复交接沿用原审核轮次，不重复开工。
                return {**self._view(self._run(db, request['run_id'], conversation), db), 'reused': True}
            actual_author, author_source = self._review_author(db, None, request)
            if actual_author is not None and actual_author != author:
                return {'status': 'waiting', 'missing_kinds': ['author_link'],
                        'missing': ['交接填写的原作者与实际创作该稿的子会话不符，不能按此交接开工'],
                        'continue': {'action': 'resume',
                                     'conversation': request.get('conversation') or conversation,
                                     'review_request_id': review_id, 'author_session_id': actual_author,
                                     'note': '请回原负责人按原审核交接继续'}}
            key = 'prompt_id' if request['stage'] == '写提示词' else 'document_id'
            target, project_id, _ = self.review_target(db, {**request, key: request['target_id']})
            if request['revision'] != target.data.get('revision'):
                raise DramaError('CONFLICT', '交接后文稿版本有变化，请按当时的采用稿交接', 409)
            config = self.definition
            options = {'写剧本': config['production']['script']['review'], '导演设计': config['director']['review'],
                       '转分镜': config['production']['storyboard']['review'], '写提示词': config['production']['video_prompt']['review']}
            step = next(step for step in config['steps'] if step['id'] == options[request['stage']])
            project = self.mcp._project(db, project_id)
            resolved, missing = self.mcp._workflow_entry_rules(db, project, step['rules'])
            if missing:
                return {'status': 'waiting', 'missing': missing}
            rules = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']} for rule in resolved}
            dispatch = self._dispatch(request)
            clauses = review_groups(list(rules.values()), granularity=dispatch['review'])
            body_field = 'prompt' if key == 'prompt_id' else 'draft'
            if not clauses or not nonempty_text(target.data.get(body_field)):
                raise DramaError('INVALID_ARGUMENT', '审核规则缺条款或稿件为空')
            run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, review_id).hex}'
            adopted = {'document_id': target.id, 'revision': request['revision']}
            inputs = {'adopted': adopted, 'review_stage': request['stage'], 'body_field': body_field,
                      'original_body': target.data[body_field]}
            package = self.mcp.stage_reviews.build(db, {**request, key: target.id})['package'] if self.mcp.stage_reviews else {}
            if package.get('stale_sources'):
                return {'status': 'waiting', 'missing': ['审核采用的原文行段已变化，请先核对采用版本']}
            inputs.update({field: package[field] for field in ('upstream', 'attachments', 'source_decisions', 'missing_note')
                           if package.get(field)})
            required_docs = [item for item in package.get('required', [])
                             if item.get('kind') == 'document' and item.get('role') == 'required']
            if required_docs:
                inputs['required_documents'] = [
                    {key: item.get(key) for key in ('id', 'title', 'doc_type', 'revision', 'content', 'scope')}
                    for item in required_docs]
            if body_field == 'prompt':
                storyboard = target.data.get('adopted_storyboard')
                if not storyboard:
                    docs = [doc for doc in self.database.list(db, 'drama_document', request['episode_id'])
                            if doc.status != 'deleted' and doc.data.get('type') == 'storyboard'
                            and nonempty_text(doc.data.get('draft')) and not doc.data.get('archived')]
                    if len(docs) != 1:
                        return {'status': 'waiting', 'missing': ['请确定本段采用的分镜稿及关键帧版本']}
                    storyboard = {'document_id': docs[0].id, 'revision': docs[0].data.get('revision') or 1}
                frames = confirmed_inputs(self.mcp.drama, db, request['episode_id'], project_id, target.parent, storyboard)
                if not frames:
                    return {'status': 'waiting', 'missing': ['请先交付并确认本段段首成品和其他当前关键帧']}
                inputs.update(adopted_storyboard=storyboard, confirmed_keyframes=frames, first_picture=frames[0]['image']['asset_id'])
            stored_request = dict(request)
            if settings is not None:
                stored_request['task_settings'] = settings
            if authorization is not None:
                stored_request['task_settings_authorization'] = authorization
            data = {'conversation': conversation, 'request': stored_request,
                    'input_signature': self._input_signature(db, stored_request),
                    'adopted': adopted, 'production_stage': 'adopted_review',
                    'review_request': review_id,
                    'inputs': inputs,
                    'fingerprint': config['fingerprint'], 'policy': config['review'], 'rules': rules,
                    'steps': {'production': {**step, 'outputs': ['body']}, 'production_review': step},
                    'project': {'name': project.data.get('name')}, 'reasoning_effort': 'off', 'document_delivery': [],
                    'dispatch': dispatch, 'clauses': clauses, 'tasks': [], 'agents': {'production': author},
                    'production_draft': {'body': target.data[body_field]}}
            self._record_task_settings(data, catalog=catalog)
            self._enqueue_production_review(data)
            row = self.database.add(db, RUN_KIND, data, status='running', parent=project_id, id=run_id)
            # 首次开工把宿主核实的原作者与所属对话登记到交接记录，后续交接按此复核。
            self.database.change(handoff, {**request, 'run_id': run_id, 'author_session_id': author,
                                           'author_source': author_source or 'host',
                                           'conversation': conversation, 'review_owner': conversation,
                                           'started_revision': request['revision']}, 'claimed')
            self._review_queue(db)
            return self._view(row, db)

    def _start_world(self, db, run_id, conversation, request, *, frozen_run=None, catalog=None):
        config = self.definition.get('world')
        if not config:
            raise DramaError('INVALID_ARGUMENT', '当前工作流未配置物理世界整理')
        entry = dict(request)
        if frozen_run:
            entry.pop('revision', None)
        starting = self.mcp.prepare_workflow(db, entry, self.definition)
        if frozen_run:
            starting['adopted'] = deepcopy(frozen_run.data['adopted'])
            if frozen_run.data.get('adopted_script'):
                starting['adopted_script'] = deepcopy(frozen_run.data['adopted_script'])
        if starting['missing']:
            return {**starting, 'status': 'waiting'}
        project = self.mcp._project(db, request['project_id'])
        episode = self.mcp._episode(db, request['episode_id'])
        drama = self.mcp.drama
        director = db.get(Entity, starting['adopted']['document_id'])
        script = db.get(Entity, starting['adopted_script']['document_id'])
        steps = {item['id']: item for item in self.definition['steps']}
        selected = {'world': steps[config['organize']], 'world_review': steps[config['review']]}
        frozen = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']}
                  for rule in starting['rules']}
        clauses = review_groups([frozen[title] for title in selected['world_review']['rules']],
                                table_based=True, granularity=self._dispatch(request)['review'])
        data = {'conversation': conversation, 'request': request,
                'input_signature': self._input_signature(db, request),
                'adopted': starting['adopted'],
                'adopted_script': starting['adopted_script'], 'fingerprint': self.definition['fingerprint'],
                'source_adopted': frozen_run.data.get('source_adopted') if frozen_run else materials.adopted_source(script),
                'director': frozen_run.data['director'] if frozen_run else director.data['draft'], 'script': frozen_run.data['script'] if frozen_run else script.data['draft'],
                'world': world_assets(drama, db, project, episode),
                'project': {'name': project.data.get('name'), 'format': project.data.get('format'),
                            'episode_no': episode.data.get('no')},
                'prior_adoption': episode.data.get('physical_world_started'),
                'prior_check': episode.data.get('physical_world_check'),
                'steps': selected, 'rules': frozen, 'policy': self.definition['review'],
                'reasoning_effort': config['reasoning_effort'], 'document_delivery': config['document_delivery'],
                'revision_batch_size': config['revision_batch_size'],
                'dispatch': self._dispatch(request), 'clauses': clauses,
                'tasks': [], 'agents': {'world': str(uuid4())}}
        self._enqueue(data, 'world', 'world', [None])
        self._record_task_settings(data, catalog=catalog)
        row = self.database.add(db, RUN_KIND, data, status='running', parent=project.id, id=run_id)
        return self._view(row, db)

    def _start_production(self, db, run_id, conversation, request, *, prepared_inputs=None, author=None,
                          catalog=None):
        stage = request['stage']
        plan = self.definition['production'].get(stage)
        if not plan:
            raise DramaError('INVALID_ARGUMENT', '此工序尚未配置自动派工')
        project = self.mcp._project(db, request['project_id'])
        episode = self.mcp._episode(db, request['episode_id'])
        if project.status == 'deleted' or episode.status == 'deleted' or episode.parent != project.id:
            raise DramaError('SCOPE_MISMATCH', '本集不属于指定项目或已移除')
        if stage == self.STORYBOARD_STAGE and prepared_inputs is None:
            # 转分镜开工前先按本集世界放行状态列出实际缺项，不在下游猜阶段或静默改道。
            state = self._physical_world_state(db, episode)
            if not state['released']:
                blockers = self._world_blockers(state, episode)
                return {'status': 'waiting', 'stage': stage,
                        'missing': [item['message'] for item in blockers], 'blockers': blockers,
                        'next_action': '请先在世界整理阶段处理缺项并重新放行，再开工转分镜'}
        try:
            inputs = prepared_inputs or production_inputs(self.mcp, db, project, episode, stage, request,
                                                          self.definition, plan, conversation)
        except DramaError as error:
            if error.code != 'PHYSICAL_WORLD_NOT_READY':
                raise
            blockers = self._world_error_missing(db, episode, error)
            return {'status': 'waiting', 'stage': stage,
                    'missing': [item['message'] for item in blockers], 'blockers': blockers,
                    'next_action': '请先在世界整理阶段处理缺项并重新放行，再开工转分镜'}
        if inputs.get('missing'):
            return {'status': 'waiting', 'missing': inputs['missing'], 'stage': stage,
                    'next_action': '请按采用版本核对后重新预览，再按阶段开工'}
        # 生图段清单一开工就冻结版本并分配段短编号，派工即可下发，预检和正式提交沿用同版。
        if stage in ('image_prepare', 'image_review'):
            self._freeze_segment_list(db, inputs, run_id)
        if stage == 'script' and request.get('previous_episode'):
            inputs['previous_episode'] = request['previous_episode']
        if stage == 'video_prompt' and not request.get('console_rerun'):
            segment = inputs['segment']
            fields = ('id', 'duration', 'shot_coverage', 'storyboard', 'dialogue', 'workflow_profile_id')
            comparable = {key: segment.get(key) for key in fields}
            for row in self._video_prompt_candidates(db, project.id, conversation, segment['id']):
                used = row.data['inputs']
                if (used['adopted'] == inputs['adopted']
                        and {key: used['segment'].get(key) for key in fields} == comparable
                        and confirm_media(used['confirmed_keyframes'], inputs['confirmed_keyframes'])):
                    return self._view(row, db)
            images = [{key: frame[key] for key in ('id', 'shot', 'frame', 'image', 'grid') if key in frame}
                      for frame in inputs['confirmed_keyframes']]
            version = digest([project.id, episode.id, inputs['adopted'], comparable, images])
            run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{conversation}:video:{version}").hex}'
        reviews = []
        if stage == 'image_review':
            if not inputs['images'] and inputs.get('reused_keyframes'):
                return {'run_id': inputs['image_preparation_run_id'], 'status': 'released', 'stage': 'image_review',
                        'project_id': project.id, 'episode_id': episode.id, 'adopted': inputs['adopted'],
                        'documents': {'keyframes': inputs['reused_keyframes'], 'waiting': inputs['batch_waiting']}}
            owners = self._image_review_owners(db, project.id, episode.id, conversation)
            previous = {owners[item['request_id']].id: owners[item['request_id']]
                        for item in inputs['images'] if item['request_id'] in owners}
            reviews = [self._view(row, db) for row in previous.values()]
            fresh = [item for item in inputs['images'] if item['request_id'] not in owners]
            if not fresh:
                return {**self._image_review_view(reviews), 'batch_waiting': inputs['batch_waiting']}
            inputs['comparison_images'] = [item for item in inputs['images'] if item['request_id'] in owners]
            inputs['images'] = fresh
            target = digest(sorted(item['request_id'] for item in fresh))
            run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{conversation}:image-review:{target}").hex}'
            # 编号撞上已废弃、已删除或被替代的审核轮次时换新编号，避免主键冲突挡住重新发审。
            run_id = fresh_review_run_id(db, run_id)
        steps = {item['id']: item for item in self.definition['steps']}
        selected = {'production': steps[plan['step']]}
        if plan.get('review'):
            selected['production_review'] = steps[plan['review']]
        evidence_step = steps.get(plan.get('evidence_review'))
        if evidence_step:
            selected['production_evidence_review'] = evidence_step
        titles = list(dict.fromkeys(title for name, step in selected.items() if name != 'production_evidence_review'
                                    for title in step['rules']))
        resolved, missing = self.mcp._workflow_entry_rules(db, project, titles)
        if missing:
            return {'status': 'waiting', 'missing': missing}
        frozen = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']} for rule in resolved}
        dispatch = self._dispatch(request)
        clauses = (review_groups([frozen[title] for title in selected['production_review']['rules']],
                                 table_based=stage in ('image_prepare', 'image_review'),
                                 granularity=dispatch['review']) if plan.get('review') else [])
        data = {'conversation': conversation, 'request': request,
                'input_signature': self._input_signature(db, request),
                'adopted': inputs['adopted'],
                'production_stage': stage, 'inputs': inputs, 'steps': selected, 'rules': frozen,
                'project': {'name': project.data.get('name'), 'format': project.data.get('format'),
                            'episode_no': episode.data.get('no')},
                'policy': self.definition['review'], 'fingerprint': self.definition['fingerprint'],
                'reasoning_effort': plan['reasoning_effort'], 'document_delivery': ['production', 'production_release'],
                'model': plan.get('model'),
                'max_output_tokens': plan['max_output_tokens'],
                'revision_batch_size': plan['revision_batch_size'], 'dispatch': dispatch,
                'clauses': clauses, 'tasks': [], 'agents': {'production': author or str(uuid4())}}
        if evidence_step:
            data['evidence_model_sections'] = plan['evidence_model_sections']
            data['evidence_comparison_sections'] = plan['evidence_comparison_sections']
            data['document_delivery'].append('production_evidence_release')
        if stage == 'image_review':
            data['production_draft'] = {'images': inputs['images']}
            data['agents']['production'] = inputs['image_author']
            self._enqueue(data, 'production_review', None, [None] * len(clauses), clauses)
        else:
            self._enqueue(data, 'production', 'production', inputs['ranges'])
        self._record_task_settings(data, catalog=catalog)
        row = self.database.add(db, RUN_KIND, data, status='running', parent=project.id, id=run_id)
        if stage == 'image_review':
            self._review_queue(db)
        view = self._view(row, db)
        if reviews:
            view = self._image_review_view([view, *reviews])
        return {**view, 'batch_waiting': inputs['batch_waiting']} if stage == 'image_review' else view

    @staticmethod
    def _video_prompt_candidates(db, project_id, conversation, segment_id):
        """视频提示词复用候选：先按创建时间倒序取编号，再分批取整行，顺序不变。"""
        return load_ordered(db, select(Entity.id).where(
            Entity.kind == RUN_KIND, Entity.parent == project_id,
            Entity.status.in_(('running', 'paused', 'released')),
            Entity.data['production_stage'].as_string() == 'video_prompt',
            Entity.data['conversation'].as_string() == conversation,
            Entity.data['request']['segment_id'].as_string() == segment_id,
        ).order_by(Entity.created.desc(), Entity.id))

    @staticmethod
    def _image_review_owners(db, project_id, episode_id, conversation=None):
        """图片审核归属：按项目和集的有效轮次沿革计算，规则见 pipeline_images.image_review_owners。"""
        return image_review_owners(db, project_id, episode_id, conversation)

    @staticmethod
    def _image_review_view(reviews):
        if len(reviews) == 1:
            return reviews[0]
        return {**reviews[0], 'review_runs': reviews}

    def _enqueue(self, data, phase, agent, ranges, clauses=None):
        step = data['steps'][STEP_PHASE.get(phase, phase)]
        name = {'release': '原导演自检', 'world_release': '物理世界整理自检',
                'production_evidence_release': '白模与摆位自检'}.get(phase, step['name'])
        for index, scope in enumerate(ranges):
            task = {'id': uuid4().hex, 'phase': phase,
                    'name': name, 'outputs': step['outputs'],
                    'scope': scope, 'agent': data['agents'].get(agent), 'state': 'ready', 'order': index}
            if clauses is not None:
                task['clause'] = clauses[index]
            data['tasks'].append(task)

    def _review_queue(self, db):
        """所有运行中轮次一次统计审核任务，按共享的并发上限和每人容量统一分配名额。"""
        db.flush()
        # B3：先按编号和创建时间取候选轮次，再分批按主键读取内容，避免整行大字段排序。
        rows = load_ordered(db, select(Entity.id).where(
            Entity.kind == RUN_KIND, Entity.status == 'running').order_by(Entity.created, Entity.id))
        if not rows:
            return
        limit = self.definition['review']['concurrent_reviewers']
        working, loads = [], Counter()
        for row in rows:
            data = deepcopy(row.data)
            tasks = [task for task in data['tasks'] if self._review_slot_eligible(task)]
            if not tasks:
                continue
            working.append((row, data, tasks))
            for task in tasks:
                if task['agent']:
                    loads[task['agent']] += 1
        for row, data, tasks in working:
            capacity = (data.get('policy') or {}).get('reviewer_capacity') or 1
            reviewers = [agent for role, agent in data['agents'].items() if role.startswith('review_')]

            def release(agent):
                if agent in loads:
                    loads[agent] -= 1
                    if loads[agent] <= 0:
                        del loads[agent]

            for task in (item for item in tasks if item['state'] == 'ready'):
                reserved = task['agent']
                if reserved:
                    release(reserved)
                available = None
                # 优先沿用任务已预留的审核员；已执行的审核不换人。
                if reserved and loads.get(reserved, 0) < capacity and (reserved in loads or len(loads) < limit):
                    available = reserved
                if available is None:
                    candidates = [agent for agent in reviewers
                                  if loads.get(agent, 0) < capacity and (agent in loads or len(loads) < limit)]
                    available = next((agent for agent in candidates if not loads.get(agent)), None)
                    if available is None and candidates:
                        available = candidates[0]
                if available is None and len(loads) < limit:
                    available = str(uuid4())
                    data['agents'][f'review_{len(reviewers) + 1}'] = available
                    reviewers.append(available)
                task['agent'] = available
                if available:
                    if 'assigned_at' not in task:
                        task['assigned_at'] = int(time.time())
                    loads[available] += 1
            if data != row.data:
                self.database.change(row, data)
                # Readers take the same lock, so they only see committed assignments.
                self._notify(row.id)

    def _revision_batches(self, data, author, batch_size):
        total = len(data['issues'])
        if total <= batch_size:
            return False
        phase = f'{author}_revision'
        if phase not in data['document_delivery']:
            data['document_delivery'].append(phase)
        self._enqueue(data, phase, author, [{'start': start, 'end': min(start + batch_size, total)}
                                          for start in range(0, total, batch_size)])
        return True

    def _enqueue_production_review(self, data):
        self._enqueue(data, 'production_review', None, [None] * len(data['clauses']), data['clauses'])

    def _enqueue_evidence_review(self, db, row, data, checked):
        capture_ids = {key for item in checked.values() for key in item['captures']}
        if not capture_ids:
            data['white_evidence'] = checked
            return False
        step = data['steps'].get('production_evidence_review')
        if not step:
            raise DramaError('INVALID_ARGUMENT', '当前工作流未配置白模与摆位审核')
        project = self.mcp._project(db, row.parent)
        rules, missing = self.mcp._workflow_entry_rules(db, project, step['rules'])
        if missing:
            raise DramaError('INVALID_ARGUMENT', '；'.join(missing))
        rules = [{**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']} for rule in rules]
        data['rules'].update({rule['title']: rule for rule in rules})
        granularity = (data.get('dispatch') or {}).get('review') or 'per_segment'
        model_groups = review_groups(rules[:1], sections=data['evidence_model_sections'])
        capture_rules = rules[1:]
        all_capture = review_clauses(capture_rules, table_based=True)
        comparison = set(data.get('evidence_comparison_sections', []))
        compare_numbers = [clause['number'] for clause in all_capture if clause['number'] in comparison]
        if set(compare_numbers) != comparison:
            raise DramaError('INVALID_ARGUMENT', '摆位审核规则缺少工作流配置的跨帧或机位检查章节')
        capture_numbers = [clause['number'] for clause in all_capture if clause['number'] not in comparison]
        capture_groups = (review_groups(capture_rules, table_based=True, only_numbers=capture_numbers,
                                        granularity=granularity) if capture_numbers else [])
        compare_groups = (review_groups(capture_rules, table_based=True, only_numbers=compare_numbers,
                                        granularity=granularity) if compare_numbers else [])
        models, scenes = defaultdict(list), defaultdict(list)
        for capture in data['inputs']['white_model_captures']:
            if capture['id'] not in capture_ids:
                continue
            models[capture['source_chain'][-1]['id']].append(capture['id'])
            scenes[capture['scene_id']].append(capture['id'])
            scope = {'kind': 'capture', 'capture_ids': [capture['id']]}
            self._enqueue(data, 'production_evidence_review', None, [scope] * len(capture_groups), capture_groups)
        for model_id, captures in models.items():
            scope = {'kind': 'model', 'model_id': model_id, 'capture_ids': captures}
            self._enqueue(data, 'production_evidence_review', None, [scope] * len(model_groups), model_groups)
        for scene_id, captures in scenes.items():
            scope = {'kind': 'scene', 'scene_id': scene_id, 'capture_ids': captures}
            self._enqueue(data, 'production_evidence_review', None, [scope] * len(compare_groups), compare_groups)
        data['white_evidence'] = checked
        return True

    def _advance(self, db, row, data, phase):
        # 用户明确叫停后不再推进：迟到提交只保存为待处理内容，恢复必须由用户明确发起。
        if user_stop_state(data)['stopped'] and row.status == 'paused':
            return row.status
        tasks = [task for task in data['tasks'] if task['phase'] == phase]
        if phase == 'production' and data['production_stage'] == 'script':
            finished = next((i for i, item in enumerate(tasks)
                             if item['state'] == 'received' and item['result']['episode_complete']), None)
            if finished is not None:
                _check_script_order(data, tasks[finished], tasks[finished]['result'])
                # 旧轮次可能抢先领取了后批。结束行之后不再等它交本集；保留已有稿件和历史。
                for task in tasks[finished + 1:]:
                    if task['state'] in ACTIVE_TASKS:
                        self._clear_dispatch_binding(data, task, reason='script_episode_complete')
                        self._release_task_claim(task)
                        task['state'] = 'unused'
        if any(task['state'] in ACTIVE_TASKS for task in tasks):
            return row.status
        result = [task['result'] for task in tasks if task['state'] == 'received']
        artistic = data.get('artistic')
        if artistic and phase == 'ideas':
            artistic['initial_plan'] = result[0]
            self._enqueue(data, 'artistic_explore', 'creative', [None])
        elif phase == 'artistic_explore':
            artistic['plan'] = result[0]
            self._enqueue(data, 'artistic_text', 'creative', [None])
        elif phase == 'artistic_text':
            artistic.update(plan=result[0]['plan'], text=result[0]['text'])
            self._enqueue(data, 'analysis', 'director', [None])
        elif phase == 'ideas':
            data['ideas'] = result
            self._enqueue(data, 'analysis', 'director', [None])
        elif phase == 'analysis':
            data['analysis'] = result[0]
            if artistic:
                artistic['analysis_ref'], data['analysis'] = self._save_director_document(
                    db, row, '导演分析稿', 'director_analysis', result[0], {'adopted_script': data['adopted']})
            self._enqueue(data, 'design', 'director', [None] if artistic else data['ranges'])
        elif phase == 'design':
            data['draft'] = result
            self._enqueue(data, 'review', None, [None] * len(data['clauses']), data['clauses'])
        elif phase == 'world':
            data['world_draft'] = result[0]
            self._enqueue(data, 'world_review', None, [None] * len(data['clauses']), data['clauses'])
        elif phase == 'production':
            stage = data['production_stage']
            final = result if stage == 'script' else merge_storyboard(result) if stage == 'storyboard' else result[0]
            if stage == 'image_prepare' and final['requests']:
                checked = validate_image_preparation(self.mcp, db, data, final)
                data['production_draft'] = final
                if self._enqueue_evidence_review(db, row, data, checked):
                    return 'running'
            if not data['clauses'] or (stage == 'image_prepare' and not final['requests']):
                data['documents'] = publish_production(self.mcp, db, row, data, final)
                return 'released'
            data['production_draft'] = final
            self._enqueue_production_review(data)
        elif phase == 'production_evidence_review':
            data['evidence_issues'] = [{**issue, 'id': f"{task['id']}:{index + 1}",
                                        'clause': issue.get('clause') or issue_number(task),
                                        'scope': task['scope']}
                                       for task in tasks for index, issue in enumerate(task['result']['issues'])]
            self._enqueue(data, 'production_evidence_release', 'production', [None])
        elif phase == 'production_evidence_release':
            final = data['production_draft']
            if not final['requests']:
                data['documents'] = publish_production(self.mcp, db, row, data, final)
                return 'released'
            self._enqueue_production_review(data)
        elif phase in REVIEW_PHASES:
            data['issues'] = [{**issue, 'id': f"{task['id']}:{index + 1}",
                               'clause': issue.get('clause') or issue_number(task)}
                              for task in tasks for index, issue in enumerate(task['result']['issues'])]
            release, author = ('world_release', 'world') if phase == 'world_review' else ('release', 'director')
            if phase == 'production_review':
                release, author = 'production_release', 'production'
            if author in ('world', 'production') and data.get('production_stage') != 'image_review' and self._revision_batches(
                    data, author, data.get('revision_batch_size', 12)):
                return 'running'
            self._enqueue(data, release, author, [None])
        elif phase == 'world_revision':
            self._enqueue(data, 'world_release', 'world', [None])
        elif phase == 'production_revision':
            self._enqueue(data, 'production_release', 'production', [None])
        elif phase == 'world_release':
            data['documents'] = result[0]['documents']
            return 'released'
        elif phase == 'production_release':
            documents = result[-1]['documents']
            if data['production_stage'] == 'image_review':
                documents = {**documents, 'keyframes': [*data.get('documents', {}).get('keyframes', []),
                                                         *documents['keyframes']]}
                remaining = documents['remaining_requests']
                data['image_remaining'] = remaining
                if remaining:
                    data['documents'] = documents
                    data['error'] = '剩余成品需返修，原作者可复核实际新图'
                    self._enqueue(data, 'production_release', 'production', [None])
                    return 'paused'
            data['documents'] = documents
            return 'released'
        else:
            data['documents'] = self._publish(db, row, data, result[0]['design'])
            return 'released'
        return 'running'

    def _save_director_document(self, db, row, title, kind, result, references):
        document = save_stage_document(self.mcp.drama, db, row, title, kind, document_body(title, result), references)
        body = {**result, '编号': document['id'], '修订': document['revision']}
        record = db.get(Entity, document['id'])
        self.database.change(record, {**record.data, 'draft': document_body(title, body)})
        return document, body

    def _publish(self, db, row, data, final):
        if data.get('artistic'):
            episode_id = data['request']['episode_id']
            drama = self.mcp.drama
            if not data.get('pinned_to'):
                current_document(drama, db, episode_id, data['adopted'], 'script')
            analysis = data['artistic']['analysis_ref']
            record = current_document(drama, db, episode_id,
                                      {'document_id': analysis['id'], 'revision': analysis['revision']}, 'director_analysis')
            if data['final_analysis'] != data['analysis']:
                revised = {**data['final_analysis'], '编号': record.id, '修订': analysis['revision'] + 1}
                drama.upload_document(db, record.id, {'version': record.version, 'revision': analysis['revision']},
                                      document_body('导演分析稿', revised))
                analysis = {'id': record.id, 'revision': record.data['revision']}
            design = deepcopy(final[0][data['steps']['design']['outputs'][0]])
            design['首部']['关联分析稿'] = f"{analysis['id']}（修订 {analysis['revision']}）"
            adopted = {'adopted_script': data['adopted'],
                       'adopted_analysis': {'document_id': analysis['id'], 'revision': analysis['revision']}}
            document, _ = self._save_director_document(db, row, '导演设计', 'director_design', design, adopted)
            return {'director_analysis': analysis, 'director_design': document}
        published = {}
        for field, title, result in [('director_analysis', '导演分析稿', data['analysis']),
                                     ('director_design', '导演设计', final)]:
            content = json.dumps(result, ensure_ascii=False, indent=2)
            document = self.mcp.drama.create_document(db, {'project_id': row.parent,
                'episode_id': data['request']['episode_id'], 'type': field, 'title': title,
                'draft': f'# {title}\n\n```json\n{content}\n```\n'})
            record = db.get(Entity, document['id'])
            self.database.change(record, {**record.data, 'pipeline_run_id': row.id,
                                 'adopted_script': data['adopted']})
            published[field] = {'id': record.id, 'revision': record.data['revision']}
        return published

    def _storyboard_segment_list(self, db, data):
        """当前结构化分镜段清单：段号、顺序和时长，按 order 排列。

        数据取本集现有分镜段，不新建清单、不轮询；与交稿时提交的段落清单同一口径，
        供分镜整篇交稿时原样带回并和当前段清单核对。
        """
        episode_id = (data.get('request') or {}).get('episode_id')
        if not episode_id:
            return []
        rows, _ = ordered_segment_rows(self.database, db, episode_id)
        result = []
        for index, row in enumerate(rows, 1):
            order = row.data.get('order')
            no = row.data.get('no')
            duration = row.data.get('duration')
            result.append({
                'no': no if type(no) is int else index,
                'order': order if type(order) is int else index,
                'duration': duration if type(duration) is int else None})
        return result

    def _freeze_segment_list(self, db, inputs, run_id):
        """开工下发段清单：写入清单版本并按本轮范围给段分配短编号。

        版本与冻结段清单一起写入轮次输入，预检、正式登记都按同一版本核对开工后是否变化；
        段短编号在派工时统一分配，插件和作者不必等预检再补发。分配失败只跳过短编号，
        不挡开工，预检仍会退回可读的段号提示。
        """
        segments = inputs.get('segments')
        if not isinstance(segments, list) or not segments:
            return
        version = image_segment_list_version(segments)
        inputs['segment_list_version'] = version
        segment_ids = [item['id'] for item in segments
                       if isinstance(item, dict) and item.get('id')]
        if self.short_ids is None or not segment_ids:
            return
        assign = getattr(self.short_ids, 'segment_codes', None)
        if assign is None:
            return
        try:
            codes = assign(db, run_id, version, segment_ids)
        except DramaError:
            return
        for item in segments:
            if isinstance(item, dict) and item.get('id') in codes:
                item['short_code'] = codes[item['id']]

    def _packet(self, data, task, full_context=False, db=None):
        phase = task['phase']
        step = data['steps'][STEP_PHASE.get(phase, phase)]
        scope = task['scope']
        previous = [item for item in data['tasks'] if item['agent'] == task['agent'] and item['state'] == 'received']
        initial = full_context or not previous
        if phase == 'production_review':
            initial = full_context or not any(item['phase'] == phase for item in previous)
        packet = {'task_id': task['id'], 'agent': task['agent'], 'phase': phase, 'name': task['name'],
                  'instruction': step['instructions'], 'outputs': task['outputs'], 'scope': scope,
                  'adopted': data['adopted'],
                  'delivery': self._delivery_type(data, task)}
        settings = effective_task_settings(data)
        settings_text_value = settings_text(settings)
        packet.update(task_settings=task_settings_view(data),
                      task_settings_authorization=authorization_view(data),
                      task_settings_effective={**settings, 'text': settings_text_value},
                      task_settings_text=settings_text_value,
                      settings_verification=data.get('task_settings_verification') or {},
                      dispatch_settings=self._dispatch_settings(data, task, settings))
        # 发起设置优先：阶段配置里的模型与思考强度只作为建议，不得覆盖用户选择。
        if settings.get('provided'):
            if settings.get('model'):
                packet['model'] = settings['model']
            if settings.get('reasoning_state') == 'level':
                packet['reasoning_effort'] = settings.get('reasoning_effort')
            elif settings.get('reasoning_state') in ('auto', 'off'):
                packet['reasoning_effort'] = settings['reasoning_state']
            else:
                packet.pop('reasoning_effort', None)
        elif data.get('reasoning_effort') not in (None, '', 'off'):
            packet['reasoning_effort'] = data['reasoning_effort']
        issues = self._task_issues(data, task)
        if issues is not None:
            # 问题填写表：短序号 1..n 对应本轮完整问题编号；零问题时给空对象样例。
            packet['issue_table'] = issue_table(issues)
            packet['resolutions_sample'] = resolutions_sample(issues)
        # 纠正后的补交、缺料等待和分镜段落清单随领取包下发给插件，缺失时插件按无此字段处理。
        if task.get('correction_pending'):
            packet['correction_pending'] = task['correction_pending']
        waiting = task.get('waiting_material')
        if waiting:
            missing = waiting.get('missing') if isinstance(waiting, dict) else waiting
            if missing:
                # 插件按字符串清单展示“平台登记本任务在等补料”；条款范围仍留在轮次等待记录里。
                packet['waiting_material'] = [str(item) for item in missing]
        if db is not None and data.get('production_stage') == 'storyboard' and phase not in REVIEW_PHASES:
            packet['storyboard_segments'] = self._storyboard_segment_list(db, data)
        if initial:
            packet['project'] = data['project']
            if 'world' in data:
                packet['world'] = data['world']
        if data.get('artistic'):
            return self._artistic_packet(data, task, packet, initial)
        if phase.startswith('production'):
            return self._production_packet(data, task, packet, previous, initial)
        if phase in REVIEW_PHASES:
            clause = dict(task['clause'])
            if initial and phase == 'review':
                packet.update(script=data['script'], analysis=data['analysis'], design=data['draft'])
            elif initial:
                packet.update(script=data['script'], director=data['director'], adopted_script=data['adopted_script'],
                              candidate=data['world_draft'], rules=list(data['rules'].values()))
            elif any(item.get('clause', {}).get('rule') == clause['rule'] for item in previous):
                clause.pop('shared', None)
            return {**packet, 'outputs': review_outputs(clause), 'clause': clause}
        if phase == 'release':
            return {**packet, 'design': data['draft'], 'issues': data['issues'], 'delivery_error': task.get('error'),
                    'scene_locations_by_batch': scene_locations(data['draft'], task['outputs'][0])}
        if phase in {'world', 'world_revision', 'world_release'}:
            packet.update(adopted_script=data['adopted_script'], delivery_error=task.get('error'))
            if phase == 'world' or initial:
                packet.update(script=data['script'], director=data['director'],
                              rules=[data['rules'][title] for title in step['rules']])
            if phase in {'world_revision', 'world_release'}:
                packet.update(candidate=data['world_draft'], issues=[{**item, 'no': i}
                              for i, item in enumerate(issue_scope(data, task), 1)],
                              check_numbers=self.mcp.drama.PHYSICAL_CHECKS,
                              revisions_complete=phase == 'world_release' and bool(data.get('world_resolutions')))
            return packet
        known = {title for item in previous for title in data['steps'][item['phase']]['rules']} if not initial else set()
        packet['rules'] = [data['rules'][title] for title in step['rules'] if title not in known]
        packet['script'] = ('\n'.join(data['script'].splitlines()[scope['start'] - 1:scope['end']])
                            if scope else data['script'])
        if phase == 'analysis' or (phase == 'design' and initial):
            packet['ideas'] = data['ideas']
        if phase == 'design' and initial:
            packet['analysis'] = data['analysis']
        return packet

    def _artistic_packet(self, data, task, packet, initial):
        phase, artistic = task['phase'], data['artistic']
        packet['artistic_flow'] = True
        packet['max_output_tokens'] = artistic['settings'].get('max_output_tokens', 32768)
        packet['delivery_error'] = task.get('error')
        if initial:
            packet.update(script=data['script'], production_context=data['production_context'])
        if phase in director_work.ART_PHASES:
            if initial:
                packet['rules'] = [data['rules'][title] for title in data['steps'][phase]['rules']]
            if phase == 'artistic_explore':
                packet.update(initial_plan=artistic['initial_plan'], inspiration_modules=artistic['draw']['modules'])
            if phase == 'artistic_text':
                packet['plan'] = artistic['plan']
                if initial:
                    packet['inspiration_modules'] = artistic['draw']['modules']
            return packet
        if phase == 'review':
            clause = dict(task['clause'])
            if initial:
                packet.update(analysis=data['analysis'], analysis_ref=artistic['analysis_ref'], design=data['draft'],
                              plan=artistic['plan'], artwork=artistic['text'],
                              rules=[data['rules'][title] for title in data['steps']['design']['rules']])
                if data.get('source_excerpt'):
                    packet['source_excerpt'] = data['source_excerpt']
                else:
                    packet['missing_evidence'] = ['未取得与本次采用剧本对应的确定原文范围']
            else:
                clause.pop('shared', None)
            return {**packet, 'outputs': review_outputs(clause), 'clause': clause}
        if phase == 'release':
            packet.update(analysis=data['analysis'], analysis_ref=artistic['analysis_ref'], design=data['draft'],
                          issues=data['issues'], scene_locations_by_batch=scene_locations(data['draft'], task['outputs'][0]))
        elif phase == 'analysis' or initial:
            packet.update(plan=artistic['plan'], artwork=artistic['text'],
                          rules=[data['rules'][title] for title in data['steps'][phase]['rules']])
        if phase == 'design':
            packet.update(analysis=data['analysis'], analysis_ref=artistic['analysis_ref'])
        return packet

    def _production_packet(self, data, task, packet, previous, initial):
        phase, stage, scope = task['phase'], data['production_stage'], task['scope']
        inputs = {key: value for key, value in data['inputs'].items() if key not in ('ranges', 'units', 'original_body')}
        packet.update(production_stage=stage, delivery_error=task.get('error'),
                      model=packet.get('model') or data.get('model'),
                      max_output_tokens=data.get('max_output_tokens'))
        if phase == 'production_evidence_review':
            captures = [item for item in inputs['white_model_captures'] if item['id'] in scope['capture_ids']]
            allowed = set(scope['capture_ids'])
            requests = [item for item in data['production_draft']['requests'] if allowed.intersection(
                        data['white_evidence'][item['image_no'].strip()]['captures'])]
            evidence = {'white_model_captures': captures}
            if initial:
                evidence.update({key: inputs.get(key) for key in ('storyboard', 'world', 'director', 'image_plan', 'scene_profiles')})
            return {**packet, 'inputs': evidence, 'candidate': {'requests': requests}, 'clause': task['clause'],
                    'media_count': len(self._automatic_media(data, task)),
                    'outputs': review_outputs(task['clause'])}
        if phase == 'production_review':
            clause = dict(task['clause'])
            if initial:
                packet.update(inputs=inputs, candidate=data['production_draft'], rules=list(data['rules'].values()))
                packet['media_count'] = len(self._automatic_media(data, task))
            else:
                clause.pop('shared', None)
            return {**packet, 'outputs': review_outputs(clause), 'clause': clause}
        if phase in ('production_revision', 'production_release', 'production_evidence_release'):
            if not initial:
                inputs = {key: value for key, value in inputs.items() if key not in ('source', 'director', 'world', 'storyboard')}
            complete = phase == 'production_release' and bool(data.get('production_resolutions'))
            packet.update(inputs=inputs, candidate=data['production_draft'], revisions_complete=complete,
                          issues=[{**item, 'no': i} for i, item in enumerate(issue_scope(data, task), 1)] if not complete else [],
                          required_units=data['inputs'].get('units', []))
            if stage == 'image_review' and 'image_remaining' in data:
                packet['remaining_image_requests'] = data['image_remaining']
            if initial or stage in ('image_prepare', 'image_review'):
                packet['media_count'] = len(self._automatic_media(data, task))
            if stage == 'storyboard':
                packet['storyboard_locations'] = storyboard_locations(data['production_draft'])
                packet['handoff_locations'] = [[index, item['类别'], item['事项或实际编号']]
                    for index, item in enumerate(data['production_draft']['二_制作交接'])]
            return packet
        step = data['steps']['production']
        if initial:
            packet['rules'] = [data['rules'][title] for title in step['rules']]
            packet['media_count'] = len(self._automatic_media(data, task))
        if stage == 'script':
            source = dict(inputs['source'])
            first = scope['start'] - source['start']
            text = '\n'.join(source['content'].split('\n')[first:first + scope['end'] - scope['start'] + 1])
            total = source.get('total_lines') or source['end']
            source.update(content=text, start=scope['start'], end=scope['end'],
                          requested_start=scope['start'], requested_end=scope['end'],
                          lines=scope['end'] - scope['start'] + 1, truncated=False,
                          at_end=scope['end'] >= total,
                          next_start=scope['end'] + 1 if scope['end'] < total else None,
                          sha256=hashlib.sha256(text.encode('utf-8')).hexdigest())
            if previous and not initial:
                inputs = {}
            inputs['source'] = source
            tasks = [item for item in data.get('tasks') or [] if item['phase'] == 'production']
            index = next((i for i, item in enumerate(tasks) if item['id'] == task['id']), 0)
            if index:
                prior = tasks[index - 1]
                receipt = current_receipt(prior)
                prior_result = prior.get('result') or {}
                # 不按写手编号找：同批完整恢复、改派或确认接手都拿相同的上一批交接。
                if (prior['state'] == 'received' and receipt
                        and prior_result.get('end') == scope['start'] - 1
                        and 'handoff' in prior_result):
                    inputs['previous_handoff'] = deepcopy(prior_result['handoff'])
                    inputs['previous_handoff_ref'] = {'task_id': prior['id'],
                                                     'receipt_id': receipt.get('receipt_id'),
                                                     'end': prior_result['end']}
        elif stage == 'storyboard' and scope:
            packet['scope'] = storyboard_scope(data['inputs'], scope)
            if not scope.get('whole_episode'):
                inputs['director'] = director_parts(inputs['director'])[scope['batch']]
            # 改派后也要继承整轮已收编号，而非只看当前作者自己的历史。
            received = [item for item in data['tasks'] if item['phase'] == 'production'
                        and item.get('state') == 'received' and item['id'] != task['id']]
            if received:
                earlier = [item for item in received if (item.get('scope') or {}).get('batch', -1) < scope.get('batch', 0)]
                if earlier:
                    inputs['previous_storyboard_tail'] = earlier[-1]['result']['场'][-1]['组'][-1]
                inputs['previous_storyboard_locations'] = [
                    {'batch': (item.get('scope') or {}).get('batch'), 'locations': storyboard_locations(item['result'])}
                    for item in received]
                if not initial:
                    inputs.pop('world', None)
        elif stage == 'image_plan':
            inputs['shot_manifest'] = [
                {'scene': scene, 'shot': shot['镜号'], 'source_duration': seconds(shot['采用秒数'])}
                for scene, shot in storyboard_shots(structured(inputs['storyboard']))
            ]
        return {**packet, 'inputs': inputs}

    @staticmethod
    def _media_refs(data, task, *, include_comparison=True):
        stage, phase = data.get('production_stage'), task['phase']
        inputs = data.get('inputs') or {}
        if stage == 'image_review':
            images = inputs.get('replacement_images', inputs['images']) if phase == 'production_release' else inputs['images']
            if phase == 'production_review' and include_comparison:
                images = [*images, *inputs.get('comparison_images', [])]
            return list({(ref['asset_id'], ref['media_key']): ref for item in images
                         for ref in (item['image'], *item['references']) if ref.get('asset_id') and ref.get('media_key')}.values())
        if stage == 'video_prompt' or (stage == 'adopted_review' and inputs.get('confirmed_keyframes')):
            return [frame['image'] for frame in inputs['confirmed_keyframes']]
        if stage == 'image_prepare' and phase in ('production', 'production_evidence_review', 'production_evidence_release'):
            only = set(task['scope']['capture_ids']) if phase == 'production_evidence_review' else None
            images = [item['image'] for item in inputs.get('white_model_captures', []) if only is None or item['id'] in only]
            return list({(image['asset_id'], image['media_key']): image for image in images}.values())
        if stage == 'image_prepare' and phase in REVIEW_PHASES | {'production_release'}:
            refs = [item for request in (data.get('white_evidence') or {}).values() for item in request['bindings']]
            return list({(item['asset_id'], item['media_key']): item for item in refs}.values())
        return []

    def evidence(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation)
            task = self._task(row.data, payload.get('task_id'), db)
            if row.status != 'running' or task['state'] != 'running':
                raise DramaError('CONFLICT', '只有执行中的任务可领取采用图片', 409)
            files = [self._material_file(db, row, ref) for ref in self._automatic_media(row.data, task)]
        return self._read_images(files)

    def _automatic_media(self, data, task):
        refs = self._media_refs(data, task, include_comparison=False)
        return refs[:2] if data.get('production_stage') == 'image_prepare' else refs

    @staticmethod
    def _material_file(db, row, ref):
        asset = db.get(Entity, ref['asset_id'])
        version = ref.get('version', ref.get('asset_version'))
        if (not asset or asset.kind != 'drama_asset' or asset.parent != row.parent or asset.status != 'active'
                or asset.data.get('media_key') != ref['media_key']
                or (version is not None and version != asset.version)):
            raise DramaError('CONFLICT', '采用图片版本已变化', 409)
        return asset.id, ref['media_key'], asset.data.get('mime')

    def _read_images(self, files):
        store = getattr(self.mcp.service, 'store', None)
        limit, blocks = 32 * 1024 * 1024, []
        for asset_id, key, mime in files:
            if not store or mime not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}:
                raise DramaError('INVALID_ARGUMENT', '采用图片无法读取或格式不受支持')
            try:
                with store.get(key) as source:
                    raw = source.read(limit + 1)
            except OSError as exc:
                raise DramaError('NOT_FOUND', '采用图片文件缺失', 404) from exc
            if not raw or len(raw) > limit:
                raise DramaError('INVALID_ARGUMENT', '当前任务的图片资料为空或超过读取上限，请按图拆分')
            limit -= len(raw)
            blocks.append({'type': 'image', 'name': asset_id, 'mediaType': mime,
                           'data': base64.b64encode(raw).decode('ascii')})
        return blocks

    def _materials(self, data, task, packet):
        return materials.catalog(data, task, packet, self._media_refs(data, task),
                                 include_project_assets=task['phase'] not in REVIEW_PHASES)

    def read_material(self, run_id, conversation, payload):
        key = payload.get('material_id')
        if not isinstance(key, str) or not key:
            raise DramaError('INVALID_ARGUMENT', '请选择已派发的资料编号')
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation)
            task = self._task(row.data, payload.get('task_id'), db)
            if not task['agent'] or task['agent'] != payload.get('agent'):
                raise DramaError('SCOPE_MISMATCH', '只能由本任务的子 Agent 领取资料', 403)
            if row.status != 'running' or task['state'] != 'running':
                raise DramaError('CONFLICT', '只有执行中的任务可领取资料', 409)
            item = self._materials(row.data, task, self._packet(row.data, task, db=db)).get(key)
            if not item:
                raise DramaError('NOT_FOUND', '资料不在本任务的领取范围内', 404,
                                 extra={'reason_code': 'MATERIAL_NOT_IN_TASK',
                                        'next_action': '只用当前任务 materials 中的资料编号。派工和候选确认请使用工作流工具，'
                                                       '不要把任务、作业或轮次编号填作资料编号。'})
            if 'knowledge' in payload:
                query = payload['knowledge']
                if (item.get('kind') != 'Skill' or item.get('name') != '知识中心使用'
                        or not materials.skill_at_adopted_version(db, item)):
                    raise DramaError('SCOPE_MISMATCH', '请先领取本任务可用的知识中心使用技能', 403)
                if not isinstance(query, dict) or query.get('action') not in (
                        'directory', 'search', 'read', 'batch_read', 'detail', 'state', 'relations'):
                    raise DramaError('INVALID_ARGUMENT', '请指定知识中心读取方式')
                if query.get('project_id') not in (None, row.parent):
                    raise DramaError('SCOPE_MISMATCH', '只可查询本次派工所属项目', 403)
                return self.mcp.query(db, {**query, 'project_id': row.parent, 'resource': 'kb'})
            public = materials.public_materials({key: item})[0]
            if payload.get('view_model') is True:
                return {**public, 'model_chain': materials.model_chain(self.mcp, db, item)}
            if item['kind'] != '图片':
                return {**public, **materials.read_text(self.mcp, db, item, payload)}
            file = self._material_file(db, row, item)
        return {**public, 'media': self._read_images([file])}

    def submit_images(self, payload):
        queue = self.mcp.queue
        with self.lock, self.database.transaction() as db:
            run, rows = prepared_requests(db, payload.get('image_preparation_run_id'), payload.get('conversation'),
                                          payload.get('project_id'), payload.get('episode_id'))
            if 'expected_request_ids' in payload and (payload['expected_request_ids'] != [row.id for row in rows]
                                                      or run.data.get('continued_in')):
                raise DramaError('CONFLICT', '生图批次已变化，请使用原对话最新批次的执行脚本', 409)
            ids = [row.id for row in rows if row.status not in ('uploaded', 'applied') and
                   not row.data.get('pipeline_route_recheck') and not row.data.get('pipeline_reused') and
                   row.data.get('generation_status') not in ACTIVE_IMAGE_JOBS | {'failed', 'oom', 'cancelled'}]
        if ids and (queue is None or not queue.config['enabled']):
            status = self.image_status(payload)
            return {**status, 'status': 'waiting', 'missing': ['生图执行队列当前未启用', *status['missing']]}
        response = queue.submit_images(request_ids=ids) if ids else {'submitted': [], 'skipped': []}
        status = self.image_status(payload)
        if status['status'] == 'waiting' and response.get('skipped'):
            status['missing'] = list(dict.fromkeys([*status['missing'], *(item['reason'] for item in response['skipped'])]))
        return {**response, **status}

    def image_status(self, payload):
        with self.lock, self.database.transaction() as db:
            run, rows = prepared_requests(db, payload.get('image_preparation_run_id'), payload.get('conversation'),
                                          payload.get('project_id'), payload.get('episode_id'))
            active, reviewable = [], []
            reused = run.data['documents'].get('reused_keyframes', [])
            missing = [f"{item.get('scope', '')}：{item.get('reason') or item.get('need', '')}"
                       if isinstance(item, dict) else str(item) for item in run.data['documents'].get('waiting', [])]
            if not rows and not missing and not reused:
                missing = ['当前没有可出图的生图需求']
            for row in rows:
                state = row.data.get('generation_status')
                if row.data.get('pipeline_reused'):
                    continue
                if row.status in ('uploaded', 'applied'):
                    if row.data.get('shot') or row.data.get('frame') is not None or row.data.get('pipeline_camera'):
                        reviewable.append(row.id)
                    continue
                if state in ACTIVE_IMAGE_JOBS:
                    active.append(row.id)
                elif row.data.get('pipeline_route_recheck'):
                    missing.append(f"{row.data.get('image_no') or row.id}：参考资料已更新，待回判路线")
                else:
                    reason = row.data.get('generation_error') or '尚未获得可用于出图的资料'
                    missing.append(f"{row.data.get('image_no') or row.id}：{reason}")
        if active and getattr(self.mcp.queue, 'paused', False):
            return {'status': 'waiting', 'pending': active, 'missing': ['生图执行队列已暂停', *missing],
                    'reviewable': reviewable, 'reused_keyframes': reused}
        return {'status': 'generating' if active else 'waiting' if missing else 'ready',
                'pending': active, 'missing': missing, 'reviewable': reviewable, 'reused_keyframes': reused}

    async def image_events(self, payload):
        loop, wake = asyncio.get_running_loop(), asyncio.Event()
        queue = self.mcp.queue

        def notify():
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

        queue.image_result_hooks.add(notify)
        try:
            while True:
                wake.clear()
                view = await asyncio.to_thread(self.image_status, payload)
                yield f'data: {json.dumps(view, ensure_ascii=False)}\n\n'
                if view['status'] != 'generating':
                    return
                await wake.wait()
        finally:
            queue.image_result_hooks.discard(notify)

    def _task(self, data, task_id, db=None, *, run_id=None):
        """按长/短编号取任务；短码有效但任务不在本轮时给出“任务不属于该轮次”而非泛泛未找到。

        短编号登记行缺失时（历史轮次只在任务内容里保存了短码），按本轮任务内容兜底解析，
        不因登记缺失把已在轮次里的任务判成编号不存在。
        """
        invalid = invalid_code_ref(task_id)
        if invalid is not None:
            raise invalid_code_error(invalid)
        precise = optional_id(task_id)
        if precise is None:
            raise DramaError('INVALID_ARGUMENT', '请指定任务编号或任务短码', field='task_id',
                             extra={'reason_code': 'TASK_NOT_IN_RUN'})
        tasks = data.get('tasks') or []
        if db is not None and self.short_ids is not None and short_ids.is_valid(precise):
            record = self.short_ids.lookup(db, precise)
            if record is None:
                saved = next((item for item in tasks if item.get('code') == precise), None)
                if saved is not None:
                    return saved
                raise DramaError('NOT_FOUND', '编号不存在或已移除', 404,
                                 extra={'reason_code': 'TASK_NOT_IN_RUN',
                                        'next_action': '请向司机确认任务短码'})
            if record['kind'] != 'task':
                raise DramaError('SCOPE_MISMATCH', '编号与指定对象类型不符', 409,
                                 extra={'reason_code': 'TASK_NOT_IN_RUN'})
            precise = record['target_id']
        task = next((item for item in tasks if item['id'] == precise), None)
        if task is None and db is not None and short_ids.is_valid(optional_id(task_id)):
            raise DramaError('TASK_NOT_IN_RUN', '任务不属于该轮次或已清理，请按任务短码核对所属轮次',
                             404, extra={'reason_code': 'TASK_NOT_IN_RUN', 'run_id': run_id,
                                         'next_action': '按任务短码定位所属轮次后重试'})
        if task is None:
            raise DramaError('NOT_FOUND', '导演任务不存在', 404,
                             extra={'reason_code': 'TASK_NOT_IN_RUN', 'run_id': run_id,
                                    'next_action': '请按派工包里的任务短码重试'})
        return task

    def _refresh_white_evidence(self, db, project_id, data):
        inputs = data['inputs']
        assets = asset_inputs(self.mcp.drama, db, project_id)
        captures = white_capture_inputs(self.mcp.drama, db, inputs['segments'], inputs['adopted'], assets)
        if captures == inputs.get('white_model_captures') and assets == inputs['available_assets']:
            return False
        inputs.update(white_model_captures=captures, available_assets=assets)
        return True

    @staticmethod
    def _task_issues(data, task):
        """本任务实际下发的审核问题：放行走本轮问题，分批返修只取本批范围。"""
        phase = task.get('phase')
        if phase == 'release':
            return list(data.get('issues') or [])
        if phase == 'production_evidence_release':
            return list(data.get('evidence_issues') or [])
        if phase in ('world_revision', 'world_release', 'production_revision', 'production_release'):
            try:
                return list(issue_scope(data, task))
            except (KeyError, TypeError):
                return []
        return None

    @classmethod
    def _normalize_result(cls, data, task, result):
        """交稿前的统一解析：修阶段化的字段形态和自检说明，正式提交与只检查共用。"""
        if task['phase'] == 'design' and isinstance(result, dict):
            if data.get('artistic') and result.get('结构版本') == '导演设计v1':
                result = {task['outputs'][0]: result}
            elif not data.get('artistic'):
                result = normalize_design(result, task['outputs'])
        if task['phase'] == 'world' and isinstance(result, dict):
            result = normalize_world(result, task['outputs'])
        if not isinstance(result, dict):
            return result
        issues = cls._task_issues(data, task)
        if issues is None:
            return result
        if task['phase'] in ('world_release', 'production_release') and (
                data.get('world_resolutions') or data.get('production_resolutions')):
            saved = data.get('world_resolutions') or data.get('production_resolutions')
            result = {**result, 'resolutions': saved}
        else:
            result = expand_resolutions(result, issues)
        # 自检说明无论按短序号、合并序号还是完整问题编号提交，都统一映射成完整问题编号。
        return {**result, 'resolutions': expand_issue_resolutions(result, issues)}

    def check(self, run_id, conversation, payload):
        """交稿前只检查：记录本次候选的交法、渠道、指纹与校验结果，不改轮次数据。

        预检不签发正式回执，也不占用正式交稿机会；预检被拒时同样落日志，便于区分
        “同内容重新捕获”和“旧文件重送”，正文不写入日志。
        """
        try:
            response = self._check_impl(run_id, conversation, payload)
        except DramaError as error:
            self._dispatch_event(None, None, payload or {}, event='precheck', result='rejected',
                                 channel=delivery_channel(payload or {}),
                                 reason_code=isolation_reason_code(error))
            raise
        matched = response.get('receipt') or {}
        checked = response.get('checked') or {}
        self._dispatch_event(
            None, None, payload or {}, event='precheck',
            result='passed' if response.get('valid') else 'rejected',
            channel=delivery_channel(payload or {}),
            required_delivery=checked.get('required_delivery') or checked.get('delivery_mode'),
            receipt_id=matched.get('receipt_id'),
            reason_code=response.get('reason_code'),
            resend_reason=self._resend_reason(payload or {}, duplicate=bool(response.get('received'))),
            extra={'run_id': response.get('run_id'), 'task_id': response.get('task_id'),
                   'precheck': True, 'received': bool(response.get('received')),
                   'dispatch_generation': checked.get('dispatch_generation'),
                   'same_content': response.get('same_content'),
                   'candidate_set_version': response.get('candidate_set_version'),
                   'candidate_codes': [item.get('candidate_code')
                                       for item in response.get('candidates') or []],
                   'needs_author_confirmation': response.get('needs_author_confirmation'),
                   'state': response.get('state')})
        return response

    @staticmethod
    def _assert_active_script_source(db, row, data):
        """剧本用冻结原文；版本已变化时在预检或首次推进前报实际阻塞，不重试同一旧稿。"""
        if data.get('production_stage') != 'script' or data.get('pinned_to'):
            return
        adoption = (data.get('inputs') or {}).get('adopted') or {}
        source_id, expected = adoption.get('document_id'), adoption.get('revision')
        if not source_id or not expected:
            return  # 兼容无来源绑定的历史夹具与已开放的旧入口。
        source = db.get(Entity, source_id)
        available = (source is not None and source.kind == 'drama_source_document'
                     and source.status != 'deleted' and source.parent == row.parent)
        latest = (source.data.get('revision') or 1) if available else None
        if latest != expected:
            raise DramaError('CONFLICT', '原文修订已变化或不可用，本轮不会自动改用新原文', 409,
                             extra={'reason_code': 'SCRIPT_SOURCE_VERSION_CHANGED', 'retryable': False,
                                    'adopted_revision': expected, 'latest_revision': latest,
                                    'next_action': '请负责人核对原文的新版本和实际行段，预览后重新开工；保留旧稿与旧回执。'})

    def _check_impl(self, run_id, conversation, payload):
        """交稿前只检查格式与完整性：不写工作流、不写回执、不推进流程、不写项目。

        放行任务在这里与正式提交共用同一套世界档案校验器；返回“仅预检，未收稿”和预检令牌，
        正式提交用同一校验器在事务内加锁重查，预检后资料变化会返回新的差异。
        交稿参数可只传任务短码，轮次、调度会话和身份由平台按任务归属解析。
        """
        with self.lock, self.database.transaction() as db:
            row = self._submission_run(db, run_id, conversation, payload)
            data = deepcopy(row.data)
            task = self._payload_task(db, row, data, payload, run_id)
            if is_status_note_text(payload.get('result')):
                raise_status_note_error()
            checked = {'phase': task['phase'], 'task_id': task['id'], 'state': task['state'],
                       # 预检与正式提交共用同一交法口径：日志里能直接看到任务要求怎么交。
                       'delivery_mode': self._delivery_type(data, task),
                       'required_delivery': self._delivery_type(data, task),
                       'dispatch_generation': int(task.get('dispatch_generation') or 0)}
            if task['state'] == 'received':
                # 已收稿后的预检只核“这次正文是不是已收那一份”：同稿只读返回原回执，
                # 不同稿不得按已收稿通过，也不得借用旧回执。
                verdict = self.submission_content_verdict(data, task, result=payload.get('result'))
                checked['content_match'] = verdict['content_match']
                if verdict['same_content']:
                    return {'valid': True, 'received': True, 'precheck': True,
                            'same_content': True, 'content_match': 'same',
                            'receipt': self._receipt_view(task), 'checked': checked,
                            'content_verdict': verdict,
                            'note': '该任务已收稿，本次正文就是已收那份；只读返回原回执，不签发新回执'}
                return {'valid': False, 'received': False, 'precheck': True,
                        'already_received': True, 'stale_receipt': True,
                        **self._content_verdict_extra(verdict),
                        'checked': checked, 'code': 'CONTENT_MISMATCH',
                        'reason_code': 'CONTENT_MISMATCH',
                        'reason': '该任务已收的是另一份稿子，本次正文与已收稿件不同：'
                                  '不能按已收稿通过，旧回执也不能用于本次内容',
                        'next_action': '核对是否应交给原任务；本稿可保留为待处理内容。' + received_action(task)}
            binding = self._check_submission_identity(db, row, data, task, payload, action='检查')
            if row.status not in ('running', 'paused') or task['state'] not in ACTIVE_TASKS:
                raise DramaError('CONFLICT', '任务尚未领取或已结束，不能检查', 409)
            if not task.get('claimed_at'):
                raise DramaError('NOT_CLAIMED', '任务尚未领取，请先由司机恢复调度并派工', 409,
                                 extra={'reason_code': 'NOT_CLAIMED',
                                        'next_action': '请司机恢复调度并派工，原作者再交稿'})
            self._assert_active_script_source(db, row, data)
            result = self._normalize_result(data, task, payload.get('result'))
            final = check_result(task, result, data)
            if data.get('production_stage') == 'image_prepare' and task['phase'] in (
                    'production_evidence_release', 'production_revision', 'production_release'):
                # 只在内存副本上按当前证据复核，和正式提交保持同一套只读校验。
                replacing = task['phase'] == 'production_evidence_release'
                if replacing:
                    self._refresh_white_evidence(db, row.parent, data)
                if isinstance(final, dict):
                    # 先按同一份交稿结构一次列全问题；既有放行校验器仍是否放行的最终口径。
                    report = validate_image_submission(self.mcp, db, data['request']['episode_id'],
                                                       final, run=data)
                    if not report['ok']:
                        try:
                            prepared = validate_image_preparation(self.mcp, db, data, final)
                        except DramaError:
                            raise_issues(report['issues'])
                        # 既有放行校验器能通过时以它为准，不能因新预检误拒合法交稿。
                    else:
                        prepared = validate_image_preparation(self.mcp, db, data, final)
                else:
                    prepared = validate_image_preparation(self.mcp, db, data, final)
                previous = data.get('white_evidence')
                if previous is None and prepared:
                    raise DramaError('CONFLICT', '本轮备图按旧交付口径开工，请补齐资料后重新开工', 409)
                ensure_evidence_scope(previous or {}, prepared, replacing=replacing)
            raw_result = payload.get('result')
            raw_fp = digest(raw_result)
            norm_fp = digest(result)
            preview_task = deepcopy(task)
            pending_entry = self._stage_candidate_entry(
                data, preview_task, payload, raw_fp, norm_fp, origin='submit')
            gate = self._candidate_gate(
                data, task, raw_fp, norm_fp, row=row, payload=payload,
                extra_entry=pending_entry)
            if gate['action'] in ('confirm', 'mismatch', 'stale'):
                view = gate['view']
                code = {'confirm': 'CANDIDATE_CONFIRMATION_REQUIRED',
                        'mismatch': 'CANDIDATE_SELECTION_MISMATCH',
                        'stale': 'CANDIDATE_SET_CHANGED'}[gate['action']]
                reason = {'confirm': '同一任务有多份有效候选且尚无明确选择；本次内容合法，'
                                     '已列为候选，需原作者先确认采用哪一份，预检不代替确认',
                          'mismatch': '本次正文与已确认采用的那一份不一致；'
                                      '要改选或改稿请重新确认候选',
                          'stale': '原先确认的候选已因输入修订、改派或新候选失效；'
                                   '请重新查询候选并明确选择'}[gate['action']]
                return {'valid': False, 'received': False, 'precheck': True,
                        'code': code, 'reason_code': code, 'reason': reason,
                        'next_action': view.get('next_action'),
                        'candidates': view.get('candidates') or [],
                        'delivery_candidates': view.get('candidates') or [],
                        'candidate_set_version': view.get('candidate_set_version'),
                        'state': view.get('state'),
                        'selected': view.get('selected'),
                        'selected_candidate_code': view.get('selected_candidate_code'),
                        'pending_candidate': view.get('pending_candidate'),
                        'excluded': view.get('excluded') or [],
                        'needs_author_confirmation': gate['action'] == 'confirm',
                        'content_policy': view.get('content_policy'),
                        'checked': checked, 'dispatch_binding': binding,
                        'delivery_mode': binding['delivery_mode'],
                        'note': '仅预检，未收稿；候选未确认或选择不符时不会写回执'}
            response = {'valid': True, 'precheck': True, 'received': False,
                        'checked': checked, 'dispatch_binding': binding,
                        'delivery_mode': binding['delivery_mode'],
                        'state': gate['view'].get('state'),
                        'candidates': gate['view'].get('candidates') or [],
                        'delivery_candidates': gate['view'].get('candidates') or [],
                        'candidate_set_version': gate['view'].get('candidate_set_version'),
                        'selected': gate['view'].get('selected'),
                        'selected_candidate_code': gate['view'].get('selected_candidate_code'),
                        'excluded': gate['view'].get('excluded') or [],
                        'needs_author_confirmation': False,
                        'content_policy': gate['view'].get('content_policy'),
                        'note': '仅预检，未收稿：不写回执、不推进流程'}
            if task['phase'] == 'world_release':
                report = self._world_release_check(db, row, data, task, final)
                self._raise_world_report(report)
                diff = report.get('diff') or {}
                checked['world_check'] = {'valid': True, 'diff': diff,
                                          'actions': report.get('actions') or []}
                response['world_check'] = checked['world_check']
                response['precheck_token'] = (diff.get('input_fingerprint')
                                              or self._world_input_fingerprint(data, final))
            stop = user_stop_state(data)
            if stop['stopped']:
                # 预检照常做，但明确告知：叫停期间的正式交稿只会保存为待处理内容。
                response.update(stopped=True, user_stopped=True, stop=stop,
                                reason_code='USER_STOPPED',
                                note='本轮已由用户明确叫停：预检通过不代表已收稿；'
                                     '正式交稿只会保存为待处理内容，等用户明确继续后再收稿',
                                next_action='需要用户在主对话明确继续（恢复调度）后才能把稿件转正式收稿')
            return response

    @staticmethod
    def _world_adoptions_of(payload):
        """取本次确认的采用项：只保留与档案版本、集末状态和字段处理相关的字段。"""
        adoptions = payload.get('adoptions')
        if adoptions is None:
            adoptions = payload.get('world_adoptions')
        if adoptions is None:
            return None
        if not isinstance(adoptions, list):
            raise DramaError('INVALID_ARGUMENT', '采用项须为列表，逐项填写要沿用的档案与版本',
                             field='adoptions')
        keys = ('name', 'profile_id', 'type', 'adopted_version', 'snapshot_version',
                'episode_end_state', 'abstract', 'record', 'remove')
        cleaned = []
        for number, entry in enumerate(adoptions):
            if not isinstance(entry, dict):
                raise DramaError('INVALID_ARGUMENT', '采用项必须是对象',
                                 field=f'adoptions[{number}]')
            cleaned.append({key: entry[key] for key in keys if key in entry
                            and entry[key] is not None})
        return cleaned

    def _world_confirm_final(self, data, task, payload):
        """取本次确认用的候选记录：优先本次交稿，其次本轮已保存的原稿；不要求重交整份记录。"""
        result = payload.get('result')
        if result is None and isinstance(data.get('world_draft'), dict):
            candidate = normalize_world(data['world_draft'], task['outputs'])
            validate_world(candidate, task['outputs'])
            return {'candidate': candidate, 'records': None, 'checks': {}}
        normalized = self._normalize_result(data, task, result)
        return check_result(task, normalized, data)

    def confirm_world_reuse(self, run_id, conversation, payload):
        """放行任务内确认沿用当前档案：写采用记录、保留原稿与回执，重复确认幂等。

        只处理写回：候选档案、版本、预览令牌与采用项都由调用方带回；预检本身仍不写库。
        确认成功时把采用记录、确认人和确认依据写进轮次，并清空阻塞项；仍有差异时记录阻塞项
        并返回新差异，不静默放行。档案版本或预览令牌在预览后变化时按新差异退回。
        """
        payload = payload or {}
        adoptions = self._world_adoptions_of(payload)
        with self.lock, self.database.transaction() as db:
            row = self._submission_run(db, run_id, conversation, payload, write=True)
            data = deepcopy(row.data)
            task = self._payload_task(db, row, data, payload, run_id)
            if task.get('phase') not in WORLD_RELEASE_PHASES:
                raise DramaError('INVALID_ARGUMENT', '只有世界放行任务可以确认沿用档案',
                                 field='task_id', reason='任务阶段不是世界放行')
            binding = self._check_submission_identity(db, row, data, task, payload,
                                                      action='确认沿用档案')
            if row.status not in ('running', 'paused'):
                raise DramaError('CONFLICT', '本轮已结束，不能再确认沿用档案', 409)
            if task.get('state') not in ACTIVE_TASKS:
                raise DramaError('CONFLICT', '任务已结束，不能再确认沿用档案', 409,
                                 extra={'reason_code': 'CONFLICT'})
            if not task.get('claimed_at'):
                raise DramaError('NOT_CLAIMED', '任务尚未领取，请先由司机恢复调度并派工', 409,
                                 extra={'reason_code': 'NOT_CLAIMED',
                                        'next_action': '请司机恢复调度并派工后再确认沿用档案'})
            if adoptions is None:
                raise DramaError('INVALID_ARGUMENT',
                                 '请按预检返回的候选逐项填写要沿用的档案编号与版本（adoptions）',
                                 field='adoptions', reason='不能为空')
            final = self._world_confirm_final(data, task, payload)
            current = self._world_reuse_preview(db, row, data, task, final)
            if current is None:
                raise DramaError('NOT_IMPLEMENTED', '平台尚未提供档案差异预览，不能确认沿用', 503)
            preview_version = optional_id(payload.get('preview_version')) or optional_id(
                payload.get('input_fingerprint'))
            current_version = current.get('preview_version')
            if preview_version and current_version and preview_version != current_version:
                # 预览后档案版本或采用稿已变化：退回新差异，不按旧令牌确认。
                raise DramaError(
                    'WORLD_VERSION_CHANGED',
                    '预览后档案版本或采用稿已变化，请按新的候选、版本与依据重新确认', 409,
                    extra={'reason_code': 'WORLD_VERSION_CHANGED',
                           'preview_version': current_version,
                           'reuse_preview': current,
                           'preview': current,
                           'blockers': current.get('blockers') or [],
                           'errors': current.get('errors') or [],
                           'diff': current.get('diff') or {},
                           'actions': current.get('actions') or [],
                           'next_action': '按新的候选与预览令牌重新确认，不需要重新开工'})
            # 采用项按档案编号合并历史确认：重复交同一份或分批确认都只累加，不丢已确认项。
            prior_adoptions = [item for item in data.get('world_adoptions') or []
                               if isinstance(item, dict)]
            merged_adoptions = {item.get('profile_id'): item for item in prior_adoptions
                                if item.get('profile_id')}
            for entry in adoptions:
                if entry.get('profile_id'):
                    merged_adoptions[entry['profile_id']] = entry
            merged = list(merged_adoptions.values())
            attempt = pipeline_world.world_asset_reuse_apply(
                getattr(self.mcp, 'drama', None), db, row, data, final, adoptions=merged,
                author=binding.get('author') if binding else None, task=task,
                reason=optional_id(payload.get('reason')), preview_version=current_version)
            prior_reuse = data.get('world_reuse') if isinstance(data.get('world_reuse'), dict) else None
            if attempt.get('valid') and prior_reuse is not None and prior_reuse.get(
                    'confirmation_id') == (attempt.get('reuse') or {}).get('confirmation_id'):
                # 同一份资料重复确认：返回原记录，不新增确认历史。
                return {**self._world_confirm_view(row, data, task, prior_reuse, current),
                        'confirmed': True, 'already_confirmed': True, 'reused': False}
            if not attempt.get('valid'):
                errors = [item for item in attempt.get('errors') or [] if isinstance(item, dict)]
                blockers = current.get('blockers') or []
                # 未确认也记录阻塞项与两侧版本，保留开工原稿，方便下次按同一依据继续确认。
                data['world_release_blockers'] = blockers
                data['world_release_conflict'] = {
                    'at': int(time.time()), 'preview_version': current_version,
                    'task_id': task.get('id'), 'adoptions': merged,
                    'errors': errors, 'blockers': blockers,
                    'snapshot': (attempt.get('diff') or {}).get('snapshot') or [],
                    'candidates': [item for item in (attempt.get('diff') or {}).get('conflicts') or []
                                   if isinstance(item, dict)][:20]}
                self.database.change(row, data)
                first = errors[0] if errors else {}
                code = first.get('code') if first.get('code') in WORLD_RELEASE_CODES else \
                    'WORLD_VERSION_CHANGED'
                return {**self._world_confirm_view(row, data, task, prior_reuse, current),
                        'confirmed': False, 'valid': False, 'code': code,
                        'reason': first.get('reason') or '档案差异尚未全部确认，暂不能放行',
                        'blockers': blockers, 'errors': errors,
                        'diff': attempt.get('diff') or {},
                        'actions': attempt.get('actions') or [],
                        'next_action': ('按预览逐项补充确认仍未解决的差异；全部确认后重新预检并提交'
                                        if blockers else '按失败原因修正采用项后重新确认')}
            reuse = dict(attempt.get('reuse') or {})
            reuse.update({'confirmed_by': binding.get('author') if binding else conversation,
                          'confirmed_at': int(time.time()),
                          'reason': optional_id(payload.get('reason')),
                          'preview_version': current_version})
            data['world_adoptions'] = merged
            data['world_reuse'] = reuse
            history = data.get('world_reuse_history')
            history = history if isinstance(history, list) else []
            history.append({'confirmation_id': reuse.get('confirmation_id'),
                            'at': reuse['confirmed_at'], 'by': reuse['confirmed_by'],
                            'reason': reuse.get('reason'), 'preview_version': current_version,
                            'task_id': task.get('id'),
                            'profiles': [{'profile_id': item.get('profile_id'),
                                          'adopted_version': item.get('adopted_version'),
                                          'snapshot_version': item.get('snapshot_version')}
                                         for item in merged]})
            data['world_reuse_history'] = history[-20:]
            # 已确认项写回后重新只读预览，仍未解决的差异继续作为阻塞项保留。
            remaining = self._world_reuse_preview(db, row, data, task, final)
            blockers = (remaining or {}).get('blockers') or []
            data['world_release_blockers'] = blockers
            data.pop('world_release_conflict', None)
            self.database.change(row, data)
            return {**self._world_confirm_view(row, data, task, reuse, remaining),
                    'confirmed': True, 'valid': True, 'reused': False,
                    'blockers': blockers,
                    'reuse_preview': remaining,
                    'preview_version': (remaining or {}).get('preview_version'),
                    'next_action': ('确认已记录；正式提交时平台按同一校验器复核，版本再变化会返回新差异'
                                    if not blockers else
                                    '本次确认已记录；仍有差异需继续逐项确认后才能放行')}

    @staticmethod
    def _world_confirm_view(row, data, task, reuse, preview):
        """确认结果的只读摘要：确认记录、当前采用项、预览版本与下一步，不含正文。"""
        reuse = reuse or {}
        return {'run_id': row.id, 'run_code': None, 'task_id': task.get('id'),
                'task_code': (task.get('dispatch_binding') or {}).get('task_code'),
                'world_reuse': reuse, 'adoptions': data.get('world_adoptions') or [],
                'confirmation_id': reuse.get('confirmation_id'),
                'confirmed_by': reuse.get('confirmed_by'), 'confirmed_at': reuse.get('confirmed_at'),
                'preview_version': (preview or {}).get('preview_version') or reuse.get('preview_version'),
                'reuse_preview': preview, 'blockers': (preview or {}).get('blockers') or []}

    def restore_scheduler(self, payload):
        """管理员授权失联轮次的新调度者。由目标本人接管前，不切换现任。"""
        target = optional_id(payload.get('dispatcher'))
        reason = optional_id(payload.get('reason'))
        if not target or not reason or not payload.get('project_id') or not payload.get('run_id'):
            raise DramaError('INVALID_ARGUMENT', '请提供项目、轮次、新调度会话和接管原因')
        with self.lock, self.database.transaction() as db:
            found = self._locate_run(db, payload['run_id'])
            if not found or found.parent != payload['project_id']:
                raise DramaError('NOT_FOUND', '项目或轮次不匹配', 404)
            row = db.scalar(select(Entity).where(Entity.id == found.id).with_for_update()
                            .execution_options(populate_existing=True))
            if row.status not in ('running', 'paused'):
                raise DramaError('CONFLICT', '只能恢复未完成轮次的调度权', 409)
            data = deepcopy(row.data)
            current = self._current_dispatcher(data, data['conversation'])
            if target != current:
                self._assert_dispatch_acceptor(db, row, data, target)
                return self._prepare_dispatch_handover(
                    db, row, data, target, 'admin', 'restore_scheduler', payload)
            return {'run_id': row.id, 'dispatcher': target, 'status': row.status,
                    'takeovers': (data.get('dispatch_owner') or {}).get('takeovers', 0),
                    'supervisor_exit': None, 'reused': True,
                    'watching': self._watch_view(data),
                    'waiting': self._waiting_view(data, row, None, db=db)}

    def claim(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            data = deepcopy(row.data)
            task = self._task(data, payload.get('task_id'), db, run_id=row.id)
            dispatcher = self._dispatcher_id(payload) or conversation
            sequence = payload.get('expected_sequence')
            if type(sequence) is int and sequence != row.version:
                raise DramaError('VERSION_CONFLICT',
                                 '轮次状态已变化，请先刷新当前任务和绑定后再操作', 409,
                                 extra={'reason_code': 'VERSION_CONFLICT',
                                        'current_sequence': row.version,
                                        'next_action': '请重新查询当前状态后再领取或改派'})
            reassign_outcome = None
            if ('reassign_to' in payload or 'reassign_display_name' in payload
                    or payload.get('confirm_required')):
                reassign_outcome = self._reassign_writer(
                    row, data, task, conversation, payload)
                if reassign_outcome.get('pending'):
                    pending, reused = self._create_pending_reassign(
                        row, data, task, dispatcher, payload,
                        reassign_outcome['target_info'], reassign_outcome['reason'])
                    pending['task_code'] = self._task_code(db, row, task)
                    if not reused:
                        self._record_notice(data, row, 'reassign', task=task,
                                            trigger='reassign_pending', source=dispatcher, db=db,
                                            extra={'pending_id': pending['pending_id'],
                                                   'target_label': pending['target_label'],
                                                   'pending_status': 'pending_target_confirm'})
                        self.database.change(row, data)
                    pending_packet = {
                        'run_id': row.id, 'run_code': self._run_code(db, row),
                        'task_id': task['id'], 'task_code': pending['task_code'],
                        'pending': True, 'reassign_pending': pending, 'reused': reused,
                        'dispatch_binding': self._dispatch_binding(data, task, db=db, row=row),
                        'writer_change': None, 'agent': task.get('agent'),
                        'target': {'target_label': pending['target_label'],
                                   'verified': False},
                        'recovery_state': self._recovery_state(data, row, task),
                        'recovery': self._recovery_summary(data, row, task, db=db),
                        'notices': (data.get('recovery_notices') or [])[-5:],
                        'next_action': '待确认改派已登记：旧稿和旧作者保持有效；'
                                       '请让目标会话以真实身份确认接手，确认前不会换人或失效旧稿'}
                    self._notify_after_commit(db, row.id)
                    return pending_packet
                if not reassign_outcome.get('noop'):
                    payload = {**payload, 'full_context': True}
            elif task.get('writer_changes') and dispatcher != self._current_dispatcher(data, data['conversation']):
                raise DramaError('SCOPE_MISMATCH', '仅当前调度者可重新领取改派任务', 403)
            self._assert_scheduler(data, dispatcher, action='领取任务')
            if user_stop_state(data).get('stopped'):
                raise DramaError('USER_STOPPED',
                                 '本轮已由用户明确叫停，须用户明确继续后才能重新领取或继续推进', 409,
                                 extra={'reason_code': 'USER_STOPPED',
                                        'next_action': '请用户明确继续（恢复调度）后再领取，不自动解锁'})
            # 同一监督再次领取视为活跃并刷新；旧监督静默超时后，新监督/新调度者接管前先补记中断。
            if (row.status == 'running' and task['state'] == 'ready' and self._review_slot_eligible(task)
                    and (not task.get('agent') or task.get('interruption'))):
                # 中断期间可能让出了名额。用全局队列补位，不可直接领取空身份。
                self._review_queue(db)
                data = deepcopy(row.data)
                task = self._task(data, task['id'], db, run_id=row.id)
            self._refresh_supervisor_activity(data, payload)
            self._detect_supervisor_interruption(data, row, 'claim', db=db)
            if (payload.get('supervisor_id') is not None
                    or payload.get('supervisor_generation') is not None):
                self._ensure_supervisor_for_claim(data, payload)
            declared = payload.get('dispatch_binding')
            if isinstance(declared, dict):
                recorded = self._dispatch_binding(data, task, db=db, row=row)
                # 认领时核对派工关系：本地记录里的任务、轮次与本任务不符时不能沿用。
                for key in ('task_id', 'run_id'):
                    if (declared.get(key) is not None and recorded.get(key) is not None
                            and declared[key] != recorded[key]):
                        raise DramaError('TASK_NOT_IN_RUN',
                                         '本地派工记录属于其他任务或轮次，请按本任务短编号重新领取', 409,
                                         extra={'reason_code': 'TASK_NOT_IN_RUN',
                                                'expected': recorded.get(key),
                                                'actual': declared.get(key),
                                                'next_action': '按派工消息里的任务短编号重新定位'})
                generation = declared.get('takeover_generation')
                writer_generation = declared.get('writer_generation')
                stale_writer = (task.get('writer_changes') and type(writer_generation) is int
                                and writer_generation < recorded['writer_generation'])
                if (declared.get('dispatcher') not in (None, recorded['dispatcher'])
                        or (type(generation) is int and generation < recorded['takeover_generation'])
                        or stale_writer):
                    raise DramaError('DISPATCH_SESSION_MISMATCH',
                                     '派工绑定已过期：该轮已由其他调度者接管或任务已改派，'
                                     '请按当前绑定恢复调度', 409,
                                     extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                            'current_dispatcher': recorded['dispatcher'],
                                            'current_generation': recorded['takeover_generation'],
                                            'current_writer_generation': recorded['writer_generation'],
                                            'next_action': '请司机按当前接管代次重新恢复并领取'})
            if task['state'] == 'received':
                return {'receipt': self._receipt_view(task)}
            self._assert_active_script_source(db, row, data)
            _check_storyboard_batches(data, task, None)
            if (data.get('production_stage') == 'script' and task['phase'] == 'production'
                    and isinstance(task.get('scope'), dict) and 'start' in task['scope']):
                _check_script_order(data, task)
            # 同一作者可同时负责多场，独立审核则按队列串行领取。
            if row.status not in ('running', 'paused') or task['state'] not in ACTIVE_TASKS:
                raise DramaError('CONFLICT', '当前任务尚不能领取', 409)
            interrupted = task.get('interruption') or {}
            if interrupted.get('state') == 'needs_attention' and not reassign_outcome:
                raise DramaError('TASK_NEEDS_ATTENTION', '该任务的异常待当前负责人处理，其他任务可继续', 409,
                                 extra={'reason_code': 'TASK_NEEDS_ATTENTION', 'interruption': interrupted})
            if (interrupted.get('state') == 'retry_wait'
                    and (interrupted.get('retry_at') or 0) > time.time() and not reassign_outcome):
                raise DramaError('TASK_RETRY_WAIT', '该任务尚在重试等待，其他任务可继续', 409,
                                 extra={'reason_code': 'TASK_RETRY_WAIT', 'interruption': interrupted})
            if review_wait := self._review_claim_wait(data, task):
                raise DramaError('CONFLICT', f'审核任务尚不能领取：{review_wait}', 409,
                                 extra={'reason_code': 'REVIEW_QUEUE_WAIT', 'retryable': True,
                                        'next_action': review_wait + '，不要重复发起审核或改派'})
            if interrupted:
                task.pop('interruption', None)
            # 领取即派工：按宿主最新模型清单重新核对执行设置，失效或权限不足时阻止派工并保留任务。
            settings_verification = self._settings_verification(data, payload.get('available_models'))
            changed = payload.get('available_models') is not None
            if task['phase'] == 'artistic_explore' and 'draw' not in data['artistic']:
                artistic = data['artistic']
                artistic['draw'] = director_work.draw_inspiration(artistic['settings'], artistic['library_hash'])
                changed = True
            if data.get('production_stage') == 'image_plan' and 'scene_profiles' not in data['inputs']:
                data['inputs']['scene_profiles'] = scene_profile_inputs(self.mcp.drama, db, row.parent)
                changed = True
            if 'skill_refs' not in data:
                project = self.mcp._project(db, row.parent)
                stage = data['inputs']['review_stage'] if data.get('production_stage') == 'adopted_review' else self._view(row, db)['stage']
                data['skill_refs'] = materials.skill_refs(self.database, db, project, stage)
                changed = True
            elif any('description' not in ref for ref in data['skill_refs']):
                materials.fill_legacy_skill_metadata(db, data['skill_refs'])
                changed = True
            if task['state'] == 'ready' or not task.get('claimed_at'):
                task['state'] = 'running'
                # 领取记录只记一次：重复领取同一任务不刷新时间和原责任人。
                accepted_at = int(time.time())
                if not task.get('claimed_at'):
                    task['claimed_at'] = accepted_at
                    task['claim_agent'] = task['agent']
                task['platform_acceptance'] = {
                    'at': task.get('claimed_at') or accepted_at,
                    'by': conversation, 'dispatcher': dispatcher,
                    'generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0)}
                changed = True
            if task['phase'] == 'production_release' and data.get('production_stage') == 'image_review':
                actual, waiting = image_review_candidates(db, data, row.parent)
                if not waiting and actual and actual != data['inputs'].get('replacement_images', data['inputs']['images']):
                    data['inputs']['replacement_images'] = actual
                    changed = True
            if task['phase'] == 'production_evidence_release' and self._refresh_white_evidence(db, row.parent, data):
                changed = True
            # 首次领取或老轮次补建绑定：派工绑定随任务保存，后续交稿按同一记录核对；
            # 改派后重建绑定，原因、上一代和作者变化都写入绑定历史。
            reassigned = bool('reassign_to' in payload
                              and not (reassign_outcome or {}).get('noop'))
            binding_reason = 'reassigned' if reassigned else 'claimed'
            # 本次领取对应的宿主回合随任务分别记录：同一会话同时负责多场时按任务判回合。
            turn = optional_id(payload.get('turn_id') or payload.get('turn')
                               or payload.get('host_turn_id'))
            if turn:
                task['dispatch_turn'] = turn
            if task['state'] in ACTIVE_TASKS:
                self._store_dispatch_binding(data, task, db=db, row=row,
                                             reason=binding_reason, by=conversation)
                changed = True
            channel = delivery_channel(payload)
            action = self._submit_action(data, task)
            self._dispatch_event(
                data, task, payload, event='claim', result='dispatched', persist=True,
                channel=channel, db=db, row=row,
                extra={'delivery_mode': action['mode'], 'submit_action': action['action'],
                       'reassigned': reassigned,
                       'claimed_at': task.get('claimed_at'),
                       'claim_agent': task.get('claim_agent'),
                       'candidate_set_version': self._candidate_view(
                           data, task, row=row, payload=payload).get('candidate_set_version')})
            now = int(time.time())
            runtime = self._runtime(data)
            runtime.update(next_task_claimed=True, next_task_id=task['id'],
                           trigger='reassign' if reassigned else 'claim', at=now)
            claim_trigger = 'reassign' if reassigned else 'claim'
            if reassigned:
                change = task['writer_changes'][-1]
                self._record_notice(
                    data, row, 'reassign', task=task, trigger='reassign',
                    source=dispatcher, db=db,
                    extra={'from': change.get('from'), 'to': change.get('to'),
                           'to_display_name': change.get('to_display_name'),
                           'target_verified': change.get('target_verified'),
                           'pending': False})
            if not self._last_notice_is(data, 'task_claimed', task_id=task['id'],
                                        trigger=claim_trigger):
                self._record_notice(data, row, 'task_claimed', task=task,
                                    trigger=claim_trigger, source=dispatcher, db=db,
                                    extra={'reassigned': reassigned})
            self.database.change(row, data)
            packet = self._packet_with_materials(data, task, full_context=payload.get('full_context') is True, db=db)
            # 对外只给六位短编号；内部编号继续用于读写，子 Agent 交稿时插件自动关联。
            packet['task_code'] = self._task_code(db, row, task)
            packet['run_code'] = self._run_code(db, row)
            packet['dispatch_binding'] = task.get('dispatch_binding')
            # 本次派工唯一的有效交稿动作与领取时核对结果，插件和 MCP 按同一份口径展示。
            packet['submit_action'] = self._submit_action(data, task)
            packet['binding_check'] = self._binding_check(
                data, task, trigger=self._dispatch_check_trigger(
                    payload, 'reassign' if 'reassign_to' in payload else 'claim'),
                payload=payload, db=db, row=row)
            if task.get('writer_changes'):
                packet['writer_change'] = task['writer_changes'][-1]
            if reassigned:
                change = task['writer_changes'][-1]
                target_info = (reassign_outcome or {}).get('target_info') or {}
                packet['target'] = {'agent_id': change.get('to'),
                                    'display_name': change.get('to_display_name'),
                                    'verified': change.get('target_verified') is not False,
                                    'resolution_source': change.get('resolution_source')}
                packet['member_registration'] = {
                    'agent': change.get('to'), 'display_name': change.get('to_display_name'),
                    'role': 'writer', 'registered': True, 'added': True,
                    'generation': len(task.get('writer_changes') or []),
                    'at': change.get('at')}
            packet['recovery_state'] = self._recovery_state(data, row, task)
            packet['recovery'] = self._recovery_summary(data, row, task, db=db)
            packet['lifecycle'] = packet['recovery'].get('lifecycle')
            packet['waiting'] = packet['recovery'].get('waiting')
            packet['dispatch_delivery'] = packet['recovery'].get('dispatch_delivery')
            packet['recovery_situation'] = packet['recovery'].get('recovery_situation')
            packet['supervisor'] = packet['recovery'].get('supervisor')
            if not isinstance(packet.get('target'), dict) or 'agent_id' not in packet['target']:
                packet['target'] = packet['recovery'].get('target')
            packet['notifications'] = packet['recovery'].get('notifications')
            packet['recipient'] = packet['recovery'].get('recipient')
            packet['members'] = self._member_list(data)
            packet['notices'] = (data.get('recovery_notices') or [])[-5:]
            packet.update(self._settings_state(data))
            packet['settings_verification'] = settings_verification
            packet['dispatch_settings'] = self._dispatch_settings(
                data, task, effective_task_settings(data), settings_verification)
            # 放行与返修任务下发问题填写表：短序号 1..n 对应本轮完整问题编号，零问题时给出空对象。
            issues = self._task_issues(data, task)
            if issues is not None:
                packet['issue_table'] = issue_table(issues)
                packet['resolutions_sample'] = resolutions_sample(issues)
            resolved_run_id = row.id
            self._notify_after_commit(db, row.id)
        if 'reassign_to' in payload and changed:
            self._notify(resolved_run_id)
        return packet

    def ack_notices(self, run_id, conversation, payload):
        """恢复通知消费确认入口：只允许当前有权调度者确认，幂等且按游标/通知编号。"""
        return self._ack_notices(run_id, conversation, payload)

    def watch(self, run_id, conversation, payload):
        """登记或更新本轮监督：同一派工代次只有一个有效监督；退出只记监督生命周期。"""
        payload = payload or {}
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            data = deepcopy(row.data)
            dispatcher = optional_id(payload.get('dispatcher'))
            current = self._current_dispatcher(data, data['conversation'])
            if dispatcher is not None and dispatcher != current:
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '调度会话不符：该轮已由其他调度者接管，不能登记监督', 409,
                                 extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                        'current_dispatcher': current,
                                        'next_action': '请当前调度者重新登记监督后再领取'})
            expected = payload.get('expected_sequence')
            if type(expected) is int and expected != row.version:
                raise DramaError('VERSION_CONFLICT', '轮次状态已变化，请刷新后重新登记监督',
                                 409, extra={'reason_code': 'VERSION_CONFLICT',
                                             'current_sequence': row.version,
                                             'next_action': '请先查询当前恢复状态再登记监督'})
            state = optional_id(payload.get('state')) or 'watching'
            if state not in ('watching', 'established', 'exited'):
                raise DramaError('INVALID_ARGUMENT', '监督状态只能是 watching、established 或 exited',
                                 field='state')
            supervisor_id = optional_id(payload.get('supervisor_id')) or conversation
            supplied = payload.get('supervisor_generation')
            supplied = int(supplied) if type(supplied) is int else None
            raw_watch = data.get('dispatch_watch') if isinstance(
                data.get('dispatch_watch'), dict) else None
            watch = self._current_watch(data)
            superseded_previous = None
            exit_record = None
            changed = False
            now = int(time.time())
            exit_raw = (payload.get('exit_reason') or payload.get('reason_code')
                        or payload.get('reason'))
            explicit_reason = self._supervisor_exit_reason(exit_raw) if exit_raw else 'unknown'
            last_seq = payload.get('last_confirmed_sequence',
                                   payload.get('last_sequence'))
            last_seq = int(last_seq) if type(last_seq) is int and last_seq >= 0 else None
            if state == 'exited':
                if watch is not None:
                    current_generation = int(watch.get('generation') or 0)
                    if supplied is not None and supplied < current_generation:
                        raise DramaError('VERSION_CONFLICT',
                                         '监督已被新监督取代，旧监督不能再登记退出', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_id': watch.get('supervisor_id'),
                                                'current_supervisor_generation': current_generation,
                                                'next_action': '旧监督迟到退出不覆盖新监督；请保留本地退出记录'})
                    if supplied is not None and supplied > current_generation + 1:
                        raise DramaError('VERSION_CONFLICT',
                                         '监督代次不匹配，不能登记退出', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_generation': current_generation,
                                                'next_action': '请按当前监督代次重新登记'})
                    same_supervisor = watch.get('supervisor_id') == supervisor_id
                    next_generation_exit = (supplied is not None
                                            and supplied == current_generation + 1)
                    if not same_supervisor and conversation != current and not next_generation_exit:
                        raise DramaError('VERSION_CONFLICT',
                                         '旧监督迟到退出不覆盖当前监督；请按当前代次或当前调度者登记', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_id': watch.get('supervisor_id'),
                                                'current_supervisor_generation': current_generation,
                                                'next_action': '请保留旧监督本地记录；当前监督继续有效'})
                    exit_record = self._record_supervisor_exit(
                        data, watch, reason=explicit_reason, at=now, source='reported',
                        reported_by=conversation,
                        last_confirmed_sequence=(last_seq if last_seq is not None
                                                 else watch.get('last_confirmed_sequence')),
                        superseded_by=optional_id(payload.get('superseded_by')))
                    self._record_supervisor_exit_notice(data, row, exit_record, db=db,
                                                        trigger='watch_exit')
                    changed = True
                elif raw_watch is not None and raw_watch.get('state') == 'exited':
                    existing_generation = int(raw_watch.get('generation') or 0)
                    if supplied is not None and supplied < existing_generation:
                        raise DramaError('VERSION_CONFLICT',
                                         '监督已被新监督取代，旧监督不能再登记退出', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_generation': existing_generation,
                                                'next_action': '请保留旧监督本地记录；当前监督继续有效'})
                    if supplied is not None and supplied > existing_generation + 1:
                        raise DramaError('VERSION_CONFLICT',
                                         '监督代次不匹配，不能登记退出', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_generation': existing_generation,
                                                'next_action': '请按当前监督代次重新登记'})
                    superseded_exit = (raw_watch.get('exit_source') in (
                        'takeover', 'handover', 'restore_scheduler')
                        or bool(raw_watch.get('superseded_by')))
                    if superseded_exit and conversation != current:
                        # 接管后旧监督迟到退出：只保留它本地的退出记录，不回写平台当前监督事实。
                        raise DramaError('VERSION_CONFLICT',
                                         '旧监督迟到退出不覆盖当前监督；该监督已被接管淘汰', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_generation': existing_generation,
                                                'current_dispatcher': current,
                                                'next_action': '请保留旧监督本地退出记录；当前调度者继续有效'})
                    existing_reason = raw_watch.get('exit_reason') or 'unknown'
                    if exit_raw and existing_reason == 'unknown' and explicit_reason != 'unknown':
                        exit_record = self._record_supervisor_exit(
                            data, raw_watch, reason=explicit_reason,
                            at=raw_watch.get('exited_at') or now, source='reported',
                            reported_by=conversation,
                            last_confirmed_sequence=(last_seq if last_seq is not None
                                                     else raw_watch.get('last_confirmed_sequence')),
                            superseded_by=optional_id(payload.get('superseded_by')))
                        self._record_supervisor_exit_notice(data, row, exit_record, db=db,
                                                            trigger='watch_exit')
                        changed = True
                    else:
                        exit_record = self._last_supervisor_exit(data)
                else:
                    exit_record = None
            else:
                if watch is not None:
                    current_generation = int(watch.get('generation') or 0)
                    if watch.get('supervisor_id') != supervisor_id:
                        if supplied is not None and supplied < current_generation:
                            raise DramaError('VERSION_CONFLICT',
                                             '监督已被新监督取代，旧监督不能再登记或领取', 409,
                                             extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                    'current_supervisor_id': watch.get('supervisor_id'),
                                                    'current_supervisor_generation': current_generation,
                                                    'next_action': '请按当前监督重新登记，旧监督不再有效'})
                        # 新监督取代旧监督：旧监督记取代退出，迟到请求随后按代次被拒。
                        superseded_previous = watch.get('supervisor_id')
                        old_generation = int(watch.get('generation') or 0)
                        old_exit = self._record_supervisor_exit(
                            data, watch, reason='superseded', at=now,
                            source='watch_supersede', reported_by=conversation,
                            superseded_by=supervisor_id, interrupted=False)
                        watch = self._initial_watch_record(data, row, supervisor_id, state=state,
                                                           by=dispatcher or conversation,
                                                           payload=payload)
                        watch['superseded_previous'] = superseded_previous
                        self._record_supervisor_exit_notice(data, row, old_exit, db=db,
                                                            trigger='watch_supersede')
                        self._dispatch_event(
                            data, None, payload, event='watch', result='superseded',
                            persist=True, channel=delivery_channel(payload),
                            reason_code='SUPERVISOR_SUPERSEDED', resend_reason=None,
                            db=None, row=row,
                            extra={'supervisor_id': superseded_previous,
                                   'supervisor_generation': old_generation,
                                   'superseded_by': supervisor_id,
                                   'supervisor_exit': True,
                                   'recovery_trigger': 'watch_supersede'})
                    else:
                        if supplied is not None and supplied != current_generation:
                            raise DramaError('VERSION_CONFLICT',
                                             '监督代次已过期：监督已退出或被新监督取代，请重新登记', 409,
                                             extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                    'current_supervisor_generation': current_generation,
                                                    'next_action': '请重新登记监督后再领取'})
                        watch['state'] = state
                        watch['at'] = now
                        watch['last_seen_at'] = now
                        watch['active'] = True
                        if state == 'established' and not watch.get('established_at'):
                            watch['established_at'] = now
                        if dispatcher:
                            watch['by'] = dispatcher
                        self._refresh_supervisor_activity(data, payload, now=now)
                    changed = True
                else:
                    clock = int(data.get('supervisor_clock') or 0)
                    if raw_watch is not None and raw_watch.get('state') == 'exited':
                        # 旧监督退出后重新登记必须是下一代；旧代次不能借重新登记复活。
                        if supplied is not None and supplied != clock + 1:
                            raise DramaError('VERSION_CONFLICT',
                                             '监督代次已过期：原监督已退出，需由当前调度者登记下一代监督', 409,
                                             extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                    'current_supervisor_generation': clock,
                                                    'next_action': '请当前调度者重新登记监督后再领取'})
                    elif supplied is not None and supplied not in (0, clock, clock + 1):
                        raise DramaError('VERSION_CONFLICT',
                                         '监督代次已过期：原监督已失效，请重新登记监督', 409,
                                         extra={'reason_code': 'SUPERVISOR_SUPERSEDED',
                                                'current_supervisor_generation': clock,
                                                'next_action': '请当前调度者重新登记监督后再领取'})
                    watch = self._initial_watch_record(data, row, supervisor_id, state=state,
                                                       by=dispatcher or conversation,
                                                       payload=payload)
                    changed = True
            # 派工投递事实随 watch 登记/更新一起保存；监督已退出时的补报也接收，
            # 但只补投递记录，不重复登记退出通知或重启监督。
            delivery_only = False
            reported_delivery = None
            if payload.get('dispatch_delivery') is not None:
                was_changed = changed
                delivery_watch = watch if isinstance(watch, dict) else (
                    data.get('dispatch_watch') if isinstance(data.get('dispatch_watch'), dict)
                    else None)
                reported_delivery = self._apply_dispatch_delivery(
                    data, delivery_watch, payload, db=db, row=row,
                    conversation=conversation, now=now)
                changed = True
                delivery_only = not was_changed
            if state != 'exited' and watch:
                self._record_author_start(db, row, data, watch, payload, reported_delivery)
            if state == 'exited':
                runtime = self._runtime(data)
                runtime['trigger'] = 'watch_exit'
                runtime['at'] = now
                if exit_record is None and changed and not delivery_only:
                    exit_record = self._last_supervisor_exit(data)
                if changed and not delivery_only:
                    self._record_supervisor_exit_notice(data, row, exit_record, db=db,
                                                        trigger='watch_exit')
            if changed:
                self._record_watch_event(
                    data, row, payload, event='watch', result=state,
                    extra={'superseded_previous': superseded_previous,
                           'supervisor_state': state,
                           'exit_reason': (exit_record or {}).get('exit_reason')})
                self.database.change(row, data)
            notices = (data.get('recovery_notices') or [])[-5:]
            response = self._watch_response(data, row, db, notices=notices)
            if isinstance(reported_delivery, dict):
                # 上报回包确认的是本次上报任务的事实；多任务并行时不能拿焦点任务的记录
                # 覆盖插件刚保存的那一条，否则插件后续无法按任务对应作者开始事件。
                reported_task = next((item for item in data.get('tasks') or []
                                      if item.get('id') == reported_delivery.get('task_id')), None)
                response['dispatch_delivery'] = self._dispatch_delivery_view(
                    data, reported_task, db=db, row=row)
            response['watch'] = {**self._watch_view(data),
                                 'superseded_previous': superseded_previous or
                                 self._watch_view(data).get('superseded_previous')}
            if exit_record:
                response['supervisor_exit'] = exit_record
                response['exit_reason'] = exit_record.get('exit_reason')
                response['exit_reason_label'] = exit_record.get('exit_reason_label')
            response['sequence'] = row.version
            response['notes'] = ('监督已登记' if state == 'watching' else
                                 ('监督已建立，可领取下一任务' if state == 'established' else
                                  '监督已退出；轮次状态保持不变，可由新监督接管'))
            exit_next = ('监督已退出，不会自动改变轮次状态；需要时由当前调度者重新登记监督')
            if state == 'exited' and response.get('waiting', {}).get('state') == 'waiting_host':
                exit_next = response['waiting'].get('next_action') or exit_next
            elif state == 'exited' and response.get('waiting', {}).get('state') == 'no_executor':
                exit_next = response['waiting'].get('next_action') or exit_next
            response['next_action'] = ('可按当前绑定领取下一任务，领取结果另行通知' if state == 'established'
                                       else ('请按当前绑定领取任务' if state == 'watching'
                                             else exit_next))
            self._notify_after_commit(db, row.id)
        return response

    def candidates(self, run_id, conversation, payload):
        """查询当前有效候选与确认状态；只读计算，不写候选、不触发恢复。"""
        payload = payload or {}
        with self.lock, self.database.transaction() as db:
            row = self._submission_run(db, run_id, conversation, payload)
            data = row.data
            try:
                task = self._payload_task(db, row, data, payload, run_id)
            except DramaError as error:
                # 候选查询失败也给出可继续的定位信息：本轮任务短码与下一步，不返回空候选。
                if error.code in ('TASK_NOT_FOUND', 'INVALID_ARGUMENT', 'NOT_FOUND',
                                  'TASK_NOT_IN_RUN', 'SCOPE_MISMATCH'):
                    error.extra = {**error.extra,
                                   'run_id': row.id, 'run_code': self._run_code(db, row),
                                   'tasks': [{'task_id': item.get('id'),
                                              'task_code': self._task_code(db, row, item),
                                              'phase': item.get('phase'), 'name': item.get('name'),
                                              'state': item.get('state'), 'author': item.get('agent')}
                                             for item in data.get('tasks') or []],
                                   'next_action': '请按本轮任务短码重新查询候选；候选与排除项按任务分列'}
                raise
            view = self._candidate_view(data, task, row=row, payload=payload)
            old_version_excluded = [item for item in view['excluded']
                                    if item.get('reason_code') == 'CHECK_VERSION_CHANGED']
            next_action = {
                'none': '暂无有效候选；请先交稿或预检，内容通过后会登记为候选',
                'single': '只有一份有效候选，可直接正式提交',
                'multiple': '有多份有效候选，请作者明确确认采用哪一份',
                'selected': '已确认候选；请按该候选正式提交，改选需重新确认',
                'received': '任务已收稿；同稿重送复用原回执。' + received_action(task)}.get(
                    view['state'])
            if old_version_excluded:
                next_action += ('；另有 %d 份旧校验版本下的暂存稿已排除，需按当前规则'
                                '重新预检后才可作为候选' % len(old_version_excluded))
            view.update({
                'run_id': row.id, 'run_code': self._run_code(db, row),
                'task_id': task['id'], 'task_code': self._task_code(db, row, task),
                'dispatch_binding': self._dispatch_binding(data, task, db=db, row=row),
                'run_status': row.status,
                'task_state': task.get('state'),
                'selection_history': (task.get('candidate_selection_history') or [])[-5:],
                'received': bool(task.get('receipt')),
                'receipt_issued': bool(task.get('receipt')),
                'check_version': view.get('check_version'),
                'check_version_source': view.get('check_version_source'),
                'next_action': next_action})
            self._dispatch_event(
                data, task, payload, event='candidates', result='read', persist=False,
                channel=delivery_channel(payload), db=db, row=row,
                extra={'candidate_set_version': view['candidate_set_version'],
                       'candidate_codes': [item['candidate_code']
                                           for item in view['candidates']],
                       'needs_author_confirmation': view['needs_author_confirmation'],
                       'state': view['state']})
            return view

    def confirm_candidate(self, run_id, conversation, payload):
        """作者明确选择采用哪一份候选；选择、历史与集合版本在同一事务内生效。"""
        payload = payload or {}
        with self.lock, self.database.transaction() as db:
            row = self._submission_run(db, run_id, conversation, payload, write=True)
            data = deepcopy(row.data)
            task = self._payload_task(db, row, data, payload, run_id)
            self._check_submission_identity(db, row, data, task, payload, action='确认候选')
            current_identity = self._submission_identity(payload) or conversation
            code = optional_id(payload.get('candidate_code'))
            supplied_version = optional_id(payload.get('candidate_set_version'))
            expected = payload.get('expected_sequence')
            view = self._candidate_view(data, task, row=row, payload=payload)
            candidate = next((item for item in view['candidates']
                              if item['candidate_code'] == code), None)
            previous = task.get('candidate_selection') if isinstance(
                task.get('candidate_selection'), dict) else None
            if current_receipt(task):
                raise DramaError('ALREADY_RECEIVED', '任务已有正式回执。' + received_action(task),
                                 409, extra={**self._candidate_view_extra(view),
                                             'reason_code': 'ALREADY_RECEIVED',
                                             'receipt_id': (task.get('receipt') or {}).get('receipt_id'),
                                             'already_received': True,
                                             'next_action': '同稿重送复用原回执；' + received_action(task)})
            excluded_hit = next((item for item in view.get('excluded') or []
                                 if code and code in (item.get('candidate_code'),
                                                      item.get('short_code'))), None)
            if candidate is None:
                raise DramaError('CANDIDATE_NOT_FOUND', '要确认的候选已不存在或不属于当前候选集',
                                 404 if code else 400, field='candidate_code',
                                 extra={**self._candidate_view_extra(view),
                                        'reason_code': 'CANDIDATE_NOT_FOUND',
                                        'requested_candidate_code': code,
                                        'candidate_excluded': excluded_hit,
                                        'candidate_status': ('excluded' if excluded_hit else 'missing'),
                                        'next_action': (
                                            '该候选已被排除，不进入当前选择：请查看排除原因，'
                                            '确需使用时先按当前规则重新预检，再确认当前有效候选'
                                            if excluded_hit else
                                            '请按最新候选列表与集合版本重新选择并确认')})
            same_selected = bool(
                previous
                and view.get('selected') is not None
                and previous.get('candidate_code') == candidate['candidate_code']
                and (previous.get('normalized_fingerprint')
                     or previous.get('fingerprint')) == (candidate.get('normalized_fingerprint')
                                                         or candidate.get('fingerprint'))
                and view.get('selected', {}).get('candidate_code') == candidate['candidate_code'])
            set_changed = bool(supplied_version and supplied_version != view['candidate_set_version'])
            if same_selected:
                # 同一选择已生效且仍有效：旧版本号与旧序号都不再报错，只回报当前事实。
                self._dispatch_event(
                    data, task, payload, event='confirm_candidate', result='reused',
                    persist=False, channel=delivery_channel(payload), db=db, row=row,
                    extra={'candidate_code': candidate['candidate_code'],
                           'candidate_set_version': view['candidate_set_version'],
                           'set_changed': set_changed, 'reused': True})
                return {**self._candidate_view_extra(view),
                        'confirmed': True, 'reused': True, 'run_id': row.id,
                        'task_id': task['id'], 'task_code': self._task_code(db, row, task),
                        'candidate_code': candidate['candidate_code'],
                        'selected': view['selected'],
                        'selected_candidate_code': candidate['candidate_code'],
                        'candidate_set_version': view['candidate_set_version'],
                        'selection_generation': (previous or {}).get('selected_at'),
                        'set_changed': set_changed,
                        'candidates': view['candidates'], 'excluded': view['excluded'],
                        'state': view['state'],
                        'selection_history': (task.get('candidate_selection_history') or [])[-5:],
                        'receipt_issued': False, 'received': False,
                        'next_action': '已确认的候选仍然有效；请按该候选正式提交，确认只表示选定'}
            if supplied_version and supplied_version != view['candidate_set_version']:
                raise DramaError('CANDIDATE_SET_CHANGED',
                                 '候选集已变化，请按当前版本重新确认', 409,
                                 extra={**self._candidate_view_extra(view),
                                        'reason_code': 'CANDIDATE_SET_CHANGED',
                                        'supplied_candidate_set_version': supplied_version,
                                        'requested_candidate_code': code,
                                        'latest_candidate_set_version':
                                            view['candidate_set_version'],
                                        'next_action': '请按最新候选列表与集合版本重新确认'})
            if type(expected) is int and expected != row.version:
                raise DramaError('VERSION_CONFLICT', '轮次状态已变化，请刷新后重新确认候选',
                                 409, extra={**self._candidate_view_extra(view),
                                             'reason_code': 'VERSION_CONFLICT',
                                             'current_sequence': row.version,
                                             'next_action': '请重新查询候选与轮次状态后再确认'})
            acknowledge = bool(payload.get('acknowledge_unavailable'))
            selection = self._record_selection(
                data, task, candidate, by=current_identity,
                reason=payload.get('reason'), acknowledge_unavailable=acknowledge)
            # 选择生效后的集合版本随选择一起留痕；候选内容或集合变化后，该版本不再相等，旧确认即失效。
            new_view = self._candidate_view(data, task, row=row, payload=payload)
            selection['candidate_set_version'] = new_view['candidate_set_version']
            self._dispatch_event(
                data, task, payload, event='confirm_candidate', result='selected',
                persist=True, channel=delivery_channel(payload), db=db, row=row,
                extra={'candidate_code': candidate['candidate_code'],
                       'candidate_set_version': new_view['candidate_set_version'],
                       'set_changed': selection.get('set_changed'),
                       'acknowledged_unavailable': acknowledge,
                       'reused': False})
            self.database.change(row, data)
            response = {**self._candidate_view_extra(new_view),
                        'confirmed': True, 'reused': False, 'run_id': row.id,
                        'task_id': task['id'], 'task_code': self._task_code(db, row, task),
                        'candidate_code': candidate['candidate_code'],
                        'selected': new_view.get('selected'),
                        'selected_candidate_code': candidate['candidate_code'],
                        'candidate_set_version': new_view['candidate_set_version'],
                        'previous_candidate_set_version': view['candidate_set_version'],
                        'selection': selection,
                        'selection_generation': selection.get('selected_at'),
                        'set_changed': selection.get('set_changed'),
                        'acknowledged_unavailable': acknowledge,
                        'candidates': new_view['candidates'],
                        'excluded': new_view['excluded'],
                        'state': new_view['state'],
                        'selection_history': (task.get('candidate_selection_history') or [])[-5:],
                        'content_policy': new_view['content_policy'],
                        # 确认只登记选择，不签发回执；正文不可读时即便获准登记选择也不收稿。
                        'receipt': None, 'receipt_issued': False, 'received': False,
                        'next_action': ('请按已确认候选正式提交；确认只表示选定，不等于已收稿'
                                        if acknowledge is False else
                                        '已记录选择与“暂不可读取正文”的确认；未签发回执，'
                                        '插件仍须按本地原文或指纹核对后再提交')}
            self._notify_after_commit(db, row.id)
        return response

    def confirm_reassign(self, run_id, conversation, payload):
        """目标真实会话本人确认接手：原子换作者、登记成员、失效旧稿并建立新绑定。"""
        payload = payload or {}
        target = optional_id(conversation) or optional_id(payload.get('conversation'))
        pending_id = optional_id(payload.get('pending_id'))
        if not pending_id or not nonempty_text(target):
            raise DramaError('INVALID_ARGUMENT', '确认接手须提供待确认编号和目标真实会话',
                             field='pending_id')
        notify_id = None
        with self.lock, self.database.transaction() as db:
            row = self._locate_run(db, run_id, payload)
            if row is None:
                raise self._recovery_run_missing()
            data = deepcopy(row.data)
            pending = next((item for item in self._pending_reassigns(data)
                            if item.get('pending_id') == pending_id), None)
            if pending is None:
                raise DramaError('CONFLICT', '待确认改派不存在或已被处理', 404,
                                 extra={'reason_code': 'REASSIGN_PENDING_NOT_FOUND',
                                        'next_action': '请由当前调度者重新发起改派'})
            if pending.get('status') != 'pending_target_confirm':
                raise DramaError('CONFLICT', '待确认改派已处理或已失效', 409,
                                 extra={'reason_code': 'REASSIGN_PENDING_CLOSED',
                                        'status': pending.get('status'),
                                        'next_action': '请由当前调度者重新发起改派'})
            now = int(time.time())
            if int(pending.get('expires_at') or 0) <= now:
                self._clear_pending_reassign(data, pending, status='expired', by='timeout')
                self.database.change(row, data)
                raise DramaError('CONFLICT', '待确认改派已过期，旧稿与旧作者保持有效', 409,
                                 extra={'reason_code': 'REASSIGN_PENDING_EXPIRED',
                                        'next_action': '请由当前调度者重新发起改派'})
            task = self._task(data, pending.get('task_id'), db, run_id=row.id)
            dispatcher = optional_id(payload.get('dispatcher')) or self._current_dispatcher(
                data, data['conversation'])
            if (dispatcher != self._current_dispatcher(data, data['conversation'])
                    or dispatcher != pending.get('requested_by') or dispatcher == target):
                raise DramaError('SCOPE_MISMATCH', '待确认改派须由目标本人确认，不能由调度者代确认或沿用旧调度者邀请', 403,
                                 extra={'reason_code': 'TARGET_NOT_VERIFIED',
                                        'next_action': '请由当前调度者核对邀请，交给目标会话本人确认。'})
            if (row.status not in ('running', 'paused') or user_stop_state(data).get('stopped')
                    or data.get('serial_paused') or data.get('waiting_material')
                    or any(item.get('waiting_material') for item in data.get('tasks') or [])):
                raise DramaError('WORKFLOW_STOPPED', '当前轮次已停止或等待补料，不能确认改派', 409,
                                 extra={'next_action': '请先由用户明确继续或补齐资料后再确认改派。'})
            expected = payload.get('expected_sequence')
            if type(expected) is int and expected != row.version:
                raise DramaError('VERSION_CONFLICT', '轮次状态已变化，请刷新后重新确认接手',
                                 409, extra={'reason_code': 'VERSION_CONFLICT',
                                             'current_sequence': row.version,
                                             'next_action': '请重新查询待确认改派后再确认'})
            if task['state'] not in ACTIVE_TASKS or task.get('receipt'):
                raise DramaError('ALREADY_RECEIVED' if task.get('receipt') else 'CONFLICT',
                                 '任务已收稿或不再活动，改派不能生效；旧稿保持有效', 409,
                                 extra={'reason_code': 'ALREADY_RECEIVED' if task.get('receipt')
                                        else 'TASK_NOT_ACTIVE',
                                        'next_action': received_action(task)})
            # 目标本人确认也要核对确认会话是不是待确认记录指定的目标；错误会话不能借
            # 待确认编号换人并让旧稿失效，记录继续留给真正的目标会话确认。
            expected_target = optional_id(pending.get('target_id'))
            allowed_targets = ({expected_target} if expected_target
                               else set(pending.get('target_candidate_ids') or []))
            if allowed_targets and target not in allowed_targets:
                raise DramaError('TARGET_NOT_VERIFIED',
                                 '确认会话不是本次待确认改派的目标；旧稿、旧作者与旧绑定保持有效', 409,
                                 extra={'reason_code': 'TARGET_NOT_VERIFIED',
                                        'expected_target': expected_target or sorted(allowed_targets),
                                        'next_action': '请由本次改派指定的目标真实会话确认'})
            resolution = (payload.get('target_resolution')
                          if isinstance(payload.get('target_resolution'), dict) else {})
            resolution_agent = optional_id(resolution.get('agent_id'))
            if resolution and (resolution.get('verified') is False
                               or (resolution_agent and resolution_agent != target)):
                raise DramaError('TARGET_NOT_VERIFIED',
                                 '宿主核实的会话与本次确认会话不一致；旧稿、旧作者与旧绑定保持有效', 409,
                                 extra={'reason_code': 'TARGET_NOT_VERIFIED',
                                        'target_resolution': resolution,
                                        'next_action': '请由宿主核实后的目标真实会话确认'})
            if (int(pending.get('writer_generation') or 0) != len(task.get('writer_changes') or [])
                    or int(pending.get('dispatch_generation') or 0)
                    != int((task.get('dispatch_binding') or {}).get('dispatch_generation')
                           or task.get('dispatch_generation') or 0)):
                self._clear_pending_reassign(data, pending, status='stale',
                                             by='generation_changed')
                self.database.change(row, data)
                raise DramaError('CONFLICT', '等待确认期间任务已改派或派工代次已变化，旧稿保持有效',
                                 409, extra={'reason_code': 'REASSIGN_PENDING_STALE',
                                             'next_action': '请重新查询任务作者与绑定后再发起改派'})
            self._assert_active_script_source(db, row, data)
            target_info = {'target': target,
                           'display_name': pending.get('target_label')
                           if pending.get('target_label') != target else None,
                           'verified': True, 'resolution': None,
                           'resolution_source': 'target_confirmation'}
            # 目标身份核验：独立审核人不能接手，已有活动任务的目标不能抢占。
            current_check = self._target_problem(data, task, target, target_info)
            if current_check == 'current':
                self._clear_pending_reassign(data, pending, status='noop', by=target)
                self.database.change(row, data)
                raise DramaError('CONFLICT', '目标已是该任务作者，无需重复改派', 409,
                                 extra={'reason_code': 'ALREADY_CURRENT_AUTHOR',
                                        'next_action': '请直接按现有绑定恢复领取或交稿'})
            previous = optional_id(task.get('agent'))
            pending_old = self._active_pending_reassign(data, pending_id)
            change = self._apply_writer_change(
                data, task, target, target_info=target_info,
                reason=pending.get('reason') or '目标本人确认接手',
                by=pending.get('requested_by') or dispatcher)
            self._clear_pending_reassign(data, pending, status='confirmed', by=target)
            task['state'] = 'running'
            task['claimed_at'] = now
            task['claim_agent'] = target
            task['platform_acceptance'] = {
                'at': now, 'by': target,
                'dispatcher': self._current_dispatcher(data, data['conversation']),
                'generation': int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
                'confirmed_by_target': True}
            binding = self._store_dispatch_binding(data, task, db=db, row=row,
                                                   reason='reassigned',
                                                   by=pending.get('requested_by') or dispatcher)
            runtime = self._runtime(data)
            runtime.update(next_task_claimed=True, next_task_id=task['id'],
                           trigger='reassign_confirmed', at=now)
            self._dispatch_event(
                data, task, payload, event='claim', result='dispatched', persist=True,
                channel=delivery_channel(payload), db=db, row=row,
                extra={'delivery_mode': self._delivery_type(data, task),
                       'reassigned': True, 'confirmed_by_target': True,
                       'target_verified': True,
                       'claim_agent': target, 'claimed_at': now})
            self._record_notice(
                data, row, 'reassign', task=task, trigger='reassign_confirmed',
                source='target', db=db,
                extra={'from': previous, 'to': target, 'member_registered': True,
                       'pending_id': pending_id, 'pending': False})
            self._record_notice(
                data, row, 'task_claimed', task=task, trigger='reassign_confirmed',
                source='target', db=db, extra={'reassigned': True})
            self.database.change(row, data)
            packet = self._packet_with_materials(data, task, full_context=True, db=db)
            packet['task_code'] = self._task_code(db, row, task)
            packet['run_code'] = self._run_code(db, row)
            packet['dispatch_binding'] = binding
            packet['submit_action'] = self._submit_action(data, task)
            packet['binding_check'] = self._binding_check(
                data, task, trigger='reassign', payload=payload, db=db, row=row)
            packet['recovery_state'] = self._recovery_state(data, row, task)
            packet['recovery'] = self._recovery_summary(data, row, task, db=db)
            packet['lifecycle'] = packet['recovery'].get('lifecycle')
            packet['waiting'] = packet['recovery'].get('waiting')
            packet['dispatch_delivery'] = packet['recovery'].get('dispatch_delivery')
            packet['recovery_situation'] = packet['recovery'].get('recovery_situation')
            packet['supervisor'] = packet['recovery'].get('supervisor')
            if not isinstance(packet.get('target'), dict) or 'agent_id' not in packet['target']:
                packet['target'] = packet['recovery'].get('target')
            packet['notifications'] = packet['recovery'].get('notifications')
            packet['recipient'] = packet['recovery'].get('recipient')
            packet['members'] = self._member_list(data)
            packet['notices'] = (data.get('recovery_notices') or [])[-5:]
            changed_binding = binding
            run_code = self._run_code(db, row)
            confirmed_version = self._candidate_view(
                data, task, row=row, payload=payload).get('candidate_set_version')
            notify_id = row.id
        if notify_id is not None:
            with self.lock:
                self._notify(notify_id)
        return {'reassign_confirmed': True, 'pending_id': pending_id,
                'run_id': row.id, 'run_code': run_code,
                'task_id': task['id'], 'task_code': packet['task_code'],
                'task': packet, 'dispatch_binding': changed_binding,
                'member_registration': {
                    'agent': target,
                    'display_name': target_info.get('display_name'),
                    'role': 'writer', 'registered': True, 'added': True,
                    'generation': len(task.get('writer_changes') or []),
                    'at': change.get('at')},
                'writer_change': change, 'replaced': previous,
                'target': {'agent_id': target,
                           'display_name': target_info.get('display_name'),
                           'verified': True,
                           'resolution_source': 'target_confirmation'},
                'candidate_set_version': confirmed_version,
                'recovery_state': packet['recovery_state'],
                'recovery': packet['recovery'],
                'next_action': '目标已确认接手并完成领取；请按最新绑定由接手者交稿，'
                               '旧稿已保留备查但不作为新交稿'}

    def _absorb_pending_candidate(self, run_id, conversation, payload, original_error):
        """候选确认被拒后，把已通过校验的新稿登记为暂存候选并返回带当前版本的新错误。

        确认/多稿冲突不是坏稿，不进入隔离或排除；登记与错误信息在同一事务内生成，
        用户随后查询候选看到的短码与集合版本就是本次错误里给出的那一组。
        """
        notify_id = None
        try:
            with self.lock, self.database.transaction() as db:
                row = self._submission_run(db, run_id, conversation, payload, write=True)
                data = deepcopy(row.data)
                task = self._payload_task(db, row, data, payload, run_id)
                if task.get('state') == 'received':
                    return None
                self._check_submission_identity(db, row, data, task, payload, action='交稿')
                raw = payload.get('result')
                result = self._normalize_result(data, task, raw)
                fingerprint = digest(raw)
                normalized_fingerprint = digest(result)
                entry = self._stage_candidate_entry(
                    data, task, payload, fingerprint, normalized_fingerprint, origin='submit')
                gate = self._candidate_gate(data, task, fingerprint, normalized_fingerprint,
                                            row=row, payload=payload)
                if gate['action'] != 'confirm':
                    return None
                error = self._candidate_gate_error(
                    'confirm', gate['view'],
                    submitted={'fingerprint': fingerprint,
                               'normalized_fingerprint': normalized_fingerprint})
                self._dispatch_event(
                    data, task, payload, event='submit',
                    result='candidate_confirmation_required', persist=True,
                    channel=delivery_channel(payload),
                    raw_fingerprint=fingerprint,
                    normalized_fingerprint=normalized_fingerprint,
                    reason_code='CANDIDATE_CONFIRMATION_REQUIRED',
                    resend_reason=self._resend_reason(payload),
                    db=db, row=row,
                    extra={'needs_author_confirmation': True,
                           'candidate_set_version': gate['view'].get('candidate_set_version'),
                           'candidate_codes': [item['candidate_code'] for item in
                                               gate['view'].get('candidates') or []],
                           'staged_id': entry.get('id'),
                           'recovery_trigger': 'candidate_gate'})
                self.database.change(row, data)
                notify_id = row.id
        except DramaError:
            return None
        if notify_id is not None:
            with self.lock:
                self._notify(notify_id)
        return error

    def submit(self, run_id, conversation, payload):
        """正式收稿：身份与绑定核对、与预检同一校验器、事务内去重；失败稿按原因隔离留痕。"""
        payload = payload or {}
        try:
            return self._submit(run_id, conversation, payload)
        except DramaError as error:
            if error.code == 'CANDIDATE_CONFIRMATION_REQUIRED':
                absorbed = self._absorb_pending_candidate(run_id, conversation, payload, error)
                if absorbed is None:
                    try:
                        return self._submit(run_id, conversation, payload)
                    except DramaError as retry_error:
                        error = retry_error
                else:
                    error = absorbed
            if error.extra.get('reason_code') in ('RECEIVED_STORYBOARD_CONFLICT', 'PREVIOUS_SCRIPT_BATCH_PENDING'):
                raise error
            if error.code in ('CANDIDATE_CONFIRMATION_REQUIRED', 'CANDIDATE_SET_CHANGED',
                              'CANDIDATE_SELECTION_MISMATCH', 'STATUS_NOTE_NOT_BODY'):
                # 候选未确认、候选集变化或选稿不符都不是坏稿：不隔离、不排除、不改原稿。
                error.extra = {**error.extra,
                               'isolated': None,
                               'reason_code': error.extra.get('reason_code') or error.code,
                               'retryable': error.code != 'STATUS_NOTE_NOT_BODY',
                               'needs_author_confirmation':
                                   error.code == 'CANDIDATE_CONFIRMATION_REQUIRED',
                               'next_action': error.extra.get('next_action')}
                raise
            # 身份不符、过期输入、校验失败和已被修订的稿件隔离留痕，不保存正文、不覆盖已有回执。
            isolated = self._isolate_failure(run_id, conversation, payload, error)
            if isolated is None:
                # 定位不到或留痕事务失败时仍给出稳定的只读隔离摘要，不能返回空 isolated。
                isolated = self._error_isolation(error, payload)
            error.extra = {**error.extra, 'isolated': isolated,
                           'reason_code': error.extra.get('reason_code') or isolated.get('reason_code'),
                           'reason_label': isolated.get('reason_label'),
                           'retryable': bool(isolated.get('retryable')),
                           'needs_author_confirmation': isolated.get('reason_code') == 'superseded',
                           'next_action': error.extra.get('next_action')
                           or isolated.get('next_action')}
            raise

    def _submit(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._submission_run(db, run_id, conversation, payload, write=True)
            data = deepcopy(row.data)
            task = self._payload_task(db, row, data, payload, run_id)
            if is_status_note_text(payload.get('result')):
                raise_status_note_error()
            binding = self._check_submission_identity(db, row, data, task, payload, action='交稿')
            result = payload.get('result')
            fingerprint = digest(result)
            if task['state'] == 'received':
                # 先核正式回执：本次正文就是已收那份时返回原回执（只读，不签发新回执）；
                # 不同稿不得借用旧回执，也不得判为本次通过。
                verdict = self.submission_content_verdict(data, task, result)
                if not verdict['same_content']:
                    raise DramaError('ALREADY_RECEIVED', '该任务已有不同交稿，将保留原回执', 409,
                                     extra={'receipt': self._receipt_view(task),
                                            **self._content_verdict_extra(verdict),
                                            'reason_code': 'superseded',
                                            'needs_author_confirmation': True,
                                            'next_action': '不重复投递；本次正文不会被当成已收稿。' + received_action(task)})
                # 同稿重复提交返回原回执本身，不签发新回执；历史回执按快照口径补齐两类指纹。
                channel = delivery_channel(payload)
                self._dispatch_event(
                    data, task, payload, event='submit', result='duplicate', persist=True,
                    channel=channel, raw_fingerprint=fingerprint,
                    normalized_fingerprint=verdict.get('submitted_normalized_fingerprint'),
                    receipt_id=(task.get('receipt') or {}).get('receipt_id'),
                    resend_reason=self._resend_reason(payload, duplicate_receipt=True),
                    duplicate_receipt=True, db=db, row=row,
                    extra={'duplicate_of': 'existing_receipt',
                           'content_match': verdict.get('content_match'),
                           'recovery_trigger': 'duplicate_receipt'})
                # 同稿重送命中已有回执时也补做恢复核对：上次若只留下回执而未续跑，
                # 这里按同一套阻塞判断补续，但不再签发回执、不重复写恢复通知。
                recovery = self._apply_receipt_recovery(
                    db, row, data, task, conversation=conversation,
                    receipt=task.get('receipt'), trigger='duplicate_receipt',
                    source='receipt')
                status = recovery.get('status') or row.status
                probe = SimpleNamespace(id=row.id, parent=row.parent, status=status, data=data)
                self._detect_supervisor_interruption(data, probe, 'author_delivery', db=db)
                self.database.change(row, data, status=status)
                if recovery.get('resumed'):
                    self._review_queue(db)
                    self._maybe_continue_serial(db, row, data, status)
                # 同稿重送返回原回执本身：若原回执收稿时带恢复快照，由 _receipt_view
                # 一并附回；不再追加本次瞬时恢复字段，避免同一回执两次展示不一致。
                return self._receipt_with_supervision(
                    self._receipt_view(task), data, probe, task, db)
            stop = user_stop_state(data)
            if row.status == 'paused' and stop['stopped'] and task['state'] in ACTIVE_TASKS:
                # 用户明确叫停后，迟到的正式交稿只保存为待处理内容：不转正式交付、不推进、不发布、
                # 不触发连写。停止状态在按轮次加锁的事务内重新读取，以停止之后的轮次数据为准。
                entry = self._hold_submission(data, task, payload, stop)
                self._dispatch_event(
                    data, task, payload, event='submit', result='held_user_stop', persist=True,
                    channel=delivery_channel(payload), receipt_id=None,
                    reason_code='USER_STOPPED', db=db, row=row,
                    extra={'manual_interrupt': bool(stop.get('stopped')),
                           'stop_kind': stop.get('kind'),
                           'held_id': entry.get('id')})
                self.database.change(row, data)
                self._notify(row.id)
                return {'run_id': row.id, 'run_code': self._run_code(db, row),
                        'task_id': task['id'], 'task_code': self._task_code(db, row, task),
                        'received': False, 'held': True, 'saved_pending': True, 'reused': False,
                        'state': 'held_user_stop', 'state_label': '已叫停，稿件已保存为待处理内容',
                        'reason_code': 'USER_STOPPED',
                        'reason': '本轮已由用户明确叫停；本次正文只保存为待处理内容，'
                                  '未收稿、未推进、未发布、未触发连写',
                        'retryable': False, 'auto_retry_allowed': False,
                        'needs_author_confirmation': False, 'receipt': None,
                        'pending': self._held_view(entry),
                        'stop': stop, 'held_count': len(task['held_submissions']),
                        'recovery_state': self._recovery_state(data, row, task),
                        'recovery': self._recovery_summary(data, row, task, db=db),
                        'blocked_by': ['USER_STOPPED'],
                        'next_action': '需要用户在主对话明确继续（恢复调度）后，才能把待处理稿件转正式收稿；'
                                       '不要自动重试，继续等待用户决定'}
            if row.status not in ('running', 'paused'):
                raise DramaError('CONFLICT', '本轮已结束，不能继续交稿；如需改稿请走重跑',
                                 409, extra={'reason_code': 'RUN_CLOSED',
                                             'next_action': '轮次已放行或废弃；如需改稿请走重跑'})
            if task['state'] not in ACTIVE_TASKS:
                raise DramaError('NOT_CLAIMED', '任务尚未领取或已结束，不能交稿', 409,
                                 extra={'reason_code': 'NOT_CLAIMED',
                                        'next_action': '请司机恢复调度并派工后再交稿'})
            if not task.get('claimed_at'):
                raise DramaError('NOT_CLAIMED', '任务尚未领取，请先由司机恢复调度并派工', 409,
                                 extra={'reason_code': 'NOT_CLAIMED',
                                        'next_action': '请司机恢复调度并派工，原作者再交稿'})
            # 已登记纠正的审核任务只能按纠正记录补交，迟到的旧请求不能覆盖新结论。
            self._assert_active_script_source(db, row, data)
            pending_correction = task.get('correction_pending')
            if pending_correction and payload.get('correction_id') != pending_correction:
                raise DramaError('CONFLICT', '本轮审核结论已登记纠正，请按纠正记录补交新结论，旧请求不再生效',
                                 409, extra={'correction_id': pending_correction})
            if task['state'] == 'ready':
                # 中断恢复后原任务由原责任人直接交回，不要求重复领取；首次未领取的任务仍拒绝。
                if not task.get('claimed_at'):
                    raise DramaError('NOT_CLAIMED', '任务尚未领取，请先由司机恢复调度并派工', 409,
                                     extra={'reason_code': 'NOT_CLAIMED',
                                            'next_action': '请司机恢复调度并派工，原作者再交稿'})
                task['state'] = 'running'
            submitter = self._submission_identity(payload)
            if submitter and self._register_submitter(data, task, submitter):
                binding = self._dispatch_binding(data, task, db=db, row=row)
            result = self._normalize_result(data, task, result)
            # 归一到本轮完整问题编号后再记内容指纹，短序号与完整编号写法视为同一份内容。
            result_fingerprint = digest(result)
            final = check_result(task, result, data)
            if data.get('production_stage') == 'image_prepare' and task['phase'] in (
                    'production_evidence_release', 'production_revision', 'production_release'):
                replacing = task['phase'] == 'production_evidence_release'
                if replacing:
                    self._refresh_white_evidence(db, row.parent, data)
                prepared = validate_image_preparation(self.mcp, db, data, final)
                previous = data.get('white_evidence')
                if previous is None and prepared:
                    raise DramaError('CONFLICT', '本轮备图按旧交付口径开工，请补齐资料后重新开工', 409)
                ensure_evidence_scope(previous or {}, prepared, replacing=replacing)
                data['white_evidence'] = prepared
                if replacing:
                    data['production_draft'] = final
            if task['phase'] == 'world_release':
                # 预检与正式提交共用同一世界档案校验器；事务内加锁重查，预检后资料变化给出新差异。
                report = self._world_release_check(db, row, data, task, final)
                self._raise_world_report(report)
                diff = report.get('diff') or {}
                token = payload.get('precheck_token')
                current_token = diff.get('input_fingerprint') or self._world_input_fingerprint(data, final)
                if token is not None and token != current_token:
                    raise DramaError('WORLD_VERSION_CHANGED', '预检后轮次资料已变化，请按最新差异重新预检再提交',
                                     409, extra={'reason_code': 'WORLD_VERSION_CHANGED',
                                                 'errors': report.get('errors') or [],
                                                 'diff': diff, 'actions': report.get('actions') or [],
                                                 'precheck_token': current_token,
                                                 'next_action': '请重新预检并核对新差异后再正式提交'})
            # 候选闸门在事务内重算：多份且无明确选择时先登记本次有效新稿为候选再要求确认，
            # 不允许靠直接重送其中一份或绕过确认进入收稿；已确认的候选只接受对应正文。
            preview_task = deepcopy(task)
            pending_entry = self._stage_candidate_entry(
                data, preview_task, payload, fingerprint, result_fingerprint, origin='submit')
            gate = self._candidate_gate(
                data, task, fingerprint, result_fingerprint, row=row, payload=payload,
                extra_entry=pending_entry)
            if gate['action'] == 'confirm':
                raise self._candidate_gate_error(
                    'confirm', gate['view'],
                    submitted={'fingerprint': fingerprint,
                               'normalized_fingerprint': result_fingerprint})
            if gate['action'] in ('mismatch', 'stale'):
                plain = self._candidate_gate(
                    data, task, fingerprint, result_fingerprint, row=row, payload=payload)
                raise self._candidate_gate_error(
                    gate['action'], plain['view'],
                    submitted={'fingerprint': fingerprint,
                               'normalized_fingerprint': result_fingerprint})
            # 同一任务同一有效修订只产生一次正式交稿：已收稿的同稿直接复用，异稿按冲突保留原回执。
            if task['phase'] == 'release':
                result = {**result, 'design': final}
                if data.get('artistic'):
                    analysis = data['analysis']
                    data['final_analysis'] = {**result.get('analysis', analysis),
                                              '编号': analysis['编号'], '修订': analysis['修订']}
            elif task['phase'] == 'artistic_text':
                result = {'plan': final[0], 'text': final[1]}
            elif task['phase'] == 'world_release':
                result = {**result, 'documents': publish_world(getattr(self.mcp, 'drama', None),
                                                               db, row, data, final)}
            elif task['phase'] == 'world_revision':
                data['world_draft'] = final
                data.setdefault('world_resolutions', {}).update(result['resolutions'])
            elif task['phase'] == 'production_release':
                result = {**result, 'documents': publish_production(self.mcp, db, row, data, final)}
            elif task['phase'] == 'production_revision':
                data['production_draft'] = final
                data.setdefault('production_resolutions', {}).update(result['resolutions'])
            elif task['phase'] in REVIEW_PHASES:
                result = {**result, 'clause': task['clause']['number']}
                # 补齐材料或纠正后的补交：清掉等待原因，补交只生效一次。
                data.pop('waiting_material', None)
                task.pop('waiting_material', None)
            if task['phase'] == 'world_release':
                # 只恢复当前节点、放行即停：本步只发布世界文档，不连带启动分镜。
                data['release_stop'] = {'task_id': task['id'], 'at': int(time.time()), 'by': conversation,
                                        'requested_stop': payload.get('stop_after_release') is not False,
                                        'downstream_started': False}
            correction_id = task.get('correction_pending')
            selection_used = task.get('candidate_selection') if isinstance(
                task.get('candidate_selection'), dict) else None
            # 正式回执记录本次交付校验版本，之后回读或候选核对沿用同一版本依据。
            check_version = self._check_version(data, payload, task=task)
            receipt = {'run_id': row.id, 'task_id': task['id'], 'agent': task['agent'],
                       'phase': task['phase'], 'receipt_id': uuid4().hex, 'fingerprint': fingerprint,
                       # 回执同时保存原始与规范化内容指纹：快照回读与预检比对用同一对字段名。
                       'raw_fingerprint': fingerprint, 'normalized_fingerprint': result_fingerprint,
                       # 正式回执按任务、输入修订和交付类型唯一；同一输入版本只认一份有效回执。
                       'input_revision': (data.get('adopted') or {}).get('revision'),
                       'delivery': self._delivery_type(data, task),
                       'delivery_required': self._delivery_type(data, task),
                       # 实际传输渠道随回执保存，供事后区分聊天自动收件、工具补交与 MCP 入口。
                       'delivery_channel': delivery_channel(payload),
                       'dispatch_binding': binding, 'reused': False,
                       'writer_generation': binding.get('writer_generation'),
                       'original_agent': task.get('original_agent') or task.get('agent'),
                       'submitted_by': task.get('agent'),
                       'selected_candidate_code': (selection_used or {}).get('candidate_code'),
                       'selection_generation': (selection_used or {}).get('selected_at'),
                       'check_version': check_version,
                       'prechecked': payload.get('precheck_token') is not None}
            if task.get('writer_changes'):
                receipt.update(original_agent=task['original_agent'], submitted_by=task['agent'],
                               writer_changes=deepcopy(task['writer_changes']))
            # 回执同样登记六位短编号，便于主 Agent 转交和用户核对。
            receipt['run_code'] = self._run_code(db, row)
            receipt['task_code'] = self._task_code(db, row, task)
            receipt['code'] = (self.short_ids.code_for(db, 'receipt', receipt['receipt_id'], scope=row.parent)
                             if self.short_ids is not None else None)
            if correction_id:
                receipt['correction_id'] = correction_id
                for item in task.get('corrections') or []:
                    if item.get('id') == correction_id:
                        item['new_receipt_id'] = receipt['receipt_id']
                        item['resolved_at'] = int(time.time())
                for item in data.get('corrections') or []:
                    if item.get('id') == correction_id:
                        item['new_receipt_id'] = receipt['receipt_id']
                task.pop('correction_pending', None)
            task.update(state='received', result=result, receipt=receipt, fingerprint=fingerprint,
                        result_fingerprint=result_fingerprint, received_at=int(time.time()))
            if check_version:
                task['delivery_check_version'] = check_version
            # 旧作者在目标确认接手前先交了稿：待确认改派自动失效，不能让迟到的确认覆盖已收稿。
            for pending in self._pending_reassigns(data):
                if pending.get('task_id') == task['id'] and pending.get('status') == 'pending_target_confirm':
                    pending.update(status='superseded_by_receipt',
                                   resolved_at=int(time.time()), resolved_by='receipt',
                                   receipt_id=receipt['receipt_id'])
            if isinstance(task.get('candidate_selection'), dict):
                # 选择随正式回执消费并留痕；后续改稿按旧回执纠正，不再沿用本次选择。
                task['candidate_selection_consumed'] = {
                    **task.pop('candidate_selection'), 'consumed_at': int(time.time()),
                    'receipt_id': receipt['receipt_id']}
            # 用户恢复后同一份内容正式收稿时，把叫停期间保存的待处理内容标记为已处理。
            for item in task.get('held_submissions') or []:
                if not item.get('resolved') and item.get('fingerprint') == fingerprint:
                    item.update(resolved=True, resolved_at=int(time.time()),
                                receipt_id=receipt['receipt_id'])
            # 任务结束清理派工绑定；原因、回执号、交法与实际渠道写入绑定历史，
            # 恢复查询按平台记录重建，不依赖内存，也不因为绑定已清理而误判为未领取。
            channel = delivery_channel(payload)
            task['last_delivery_channel'] = channel
            self._clear_dispatch_binding(
                data, task, reason='receipt_accepted', by=conversation,
                detail={'receipt_id': receipt['receipt_id'], 'delivery_channel': channel,
                        'required_delivery': receipt['delivery']})
            self._dispatch_event(
                data, task, payload, event='submit', result='accepted', persist=True,
                channel=channel, raw_fingerprint=fingerprint,
                normalized_fingerprint=result_fingerprint,
                receipt_id=receipt['receipt_id'], db=db, row=row,
                extra={'delivery_mode': receipt['delivery'],
                       'dispatch_generation': (receipt.get('dispatch_binding') or {}).get(
                           'dispatch_generation'),
                       'submitted_by': task.get('agent'),
                       'corrected': bool(correction_id)})
            was_paused = row.status == 'paused'
            if was_paused:
                recovery = self._apply_receipt_recovery(
                    db, row, data, task, conversation=conversation, receipt=receipt,
                    trigger='receipt_accepted', source='receipt')
                status = recovery.get('status') or row.status
            else:
                self._resolve_task_errors(data, task, by='receipt',
                                          receipt_id=receipt['receipt_id'])
                recovery = {'resumed': False, 'blocked_by': [], 'status': row.status}
                status = self._advance(db, row, data, task['phase'])
                # 收稿后如遇放行即停与恢复范围限制，交由同一处续写判定，不因本次收稿绕过。
            # 恢复与授权范围信息只在本次收稿涉及暂停恢复或推进限制时附加；
            # 普通运行中收稿仍保持原回执字段，避免把瞬时恢复状态混进长期回执记录。
            probe = SimpleNamespace(id=row.id, parent=row.parent, status=status, data=data)
            # 作者交付与收件不受监督状态影响：先补记可能的中断，再照常收稿、推进。
            self._detect_supervisor_interruption(data, probe, 'author_delivery', db=db)
            # 收件本身也是可恢复事件：当前调度者可据此确认下一步是否要继续推进。
            self._record_notice(
                data, probe, 'receipt_received', task=task,
                receipt_id=receipt['receipt_id'], trigger='receipt_accepted',
                source=conversation, db=db,
                dedupe_key='%s|%s|%s|receipt_received|%s' % (
                    row.id, task['id'],
                    int((data.get('dispatch_owner') or {}).get('takeovers') or 0),
                    receipt['receipt_id']))
            recovery_summary = self._recovery_summary(data, probe, task, db=db)
            include_recovery = bool(was_paused or recovery_summary.get('blocked_by')
                                    or recovery.get('resumed'))
            if include_recovery:
                recovery_snapshot = {
                    'received': True,
                    'recovery_state': self._recovery_state(data, probe, task),
                    'recovery': recovery_summary,
                    'eligibility': self._eligibility_view(data, probe, task, recovery_summary),
                    'auto_resumed': bool(recovery.get('resumed')),
                    'blocked_by': recovery_summary.get('blocked_by') or []}
                task.setdefault('receipt_views', {})[receipt['receipt_id']] = recovery_snapshot
            # 收件回执与监督快照一起按回执号留存：首次交稿、以后查回执和重送回执
            # 看到同一份收件事实，不因监督后续退出或接管而改写历史回执。
            receipt_view = self._receipt_with_supervision(
                self._receipt_view(task), data, probe, task, db)
            if isinstance(receipt_view.get('supervision'), dict):
                snapshot = task.setdefault('receipt_views', {}).setdefault(
                    receipt['receipt_id'], {})
                snapshot.update({key: receipt_view[key] for key in (
                    'supervision', 'lifecycle', 'waiting', 'supervisor',
                    'target', 'notifications', 'recipient', 'state', 'paused',
                    'blocked_by', 'blockers', 'auto_resume_allowed',
                    'eligibility') if key in receipt_view})
            self.database.change(row, data, status=status)
            self._review_queue(db)
            self._maybe_continue_serial(db, row, data, status)
        with self.lock:
            self._notify(row.id)
        return receipt_view

    def _isolate_failure(self, run_id, conversation, payload, error):
        """正式提交失败时另开事务留痕隔离原因；不保存正文，也不覆盖已生效回执。"""
        extra_code = (getattr(error, 'extra', None) or {}).get('reason_code')
        code = isolation_reason_code(error)
        if code == 'run_not_found':
            return None
        try:
            with self.lock, self.database.transaction() as db:
                row = self._run(db, run_id, conversation)
                data = deepcopy(row.data)
                try:
                    task = self._task(data, payload.get('task_id'), db, run_id=row.id)
                except DramaError:
                    task = {'id': payload.get('task_id'), 'agent': payload.get('agent'),
                            'phase': None, 'state': None}
                record = self._record_isolation(data, task, reason_code=code,
                                                reason=getattr(error, 'message', str(error)),
                                                payload=payload, error=error)
                if task.get('state') == 'received' or code == 'superseded':
                    record['superseded'] = True
                # 正式提交被拒同样落日志：记录渠道、候选类型、指纹、校验版本和拒绝原因，
                # 与已收稿的同内容重送区分开，便于解释同一坏稿为何被隔离。
                self._dispatch_event(
                    data, task, payload, event='submit', result='rejected', persist=True,
                    channel=delivery_channel(payload), reason_code=code, db=db, row=row,
                    resend_reason=self._resend_reason(payload, duplicate=code == 'superseded'),
                    extra={'error_code': getattr(error, 'code', None),
                           'isolated_id': record.get('id'),
                           'needs_author_confirmation': bool(record.get('superseded'))})
                self.database.change(row, data)
                return self._isolation_view(record)
        except Exception:
            # 留痕失败不能掩盖原始交稿错误；原文错误继续上抛。
            return None

    @staticmethod
    def _recovery_run_missing(message='轮次不存在或编号已失效，请核对轮次或任务短码'):
        """无权查看或确实定位不到时统一的轮次不存在错误；不携带其他会话和项目资料。"""
        return DramaError('RUN_NOT_FOUND', message, 404,
                          extra={'reason_code': 'RUN_NOT_FOUND',
                                 'next_action': '请向用户确认轮次短码或任务短码'})

    def recover(self, run_id, conversation, payload=None):
        """任务级恢复查询：按轮次或任务短码定位，按派工记录核对身份、领取和接管代次。

        run_id 可传轮次长/短编号，也可传任务短码；省略任务且只有一个明确匹配时自动关联，
        多项匹配时列出该作者有权查看的任务短码。人工停机时不允许自动派工。

        调用会话只用来判断是否为轮次原调度会话；调用会话不是调度会话时（例如插件重启后
        回退到顶层根会话），按宿主提供的可信作者身份与轮次任务记录、领取记录和接管代次
        交叉核验，通过后只返回该作者本任务的最小绑定，不把根会话默认当轮次归属，也不因
        它不是调度会话就直接拒绝。
        """
        payload = payload or {}
        with self.lock, self.database.transaction() as db:
            row = self._locate_run(db, run_id, payload)
            if row is None:
                raise self._recovery_run_missing()
            data = row.data
            dispatcher = optional_id(payload.get('dispatcher'))
            current = self._current_dispatcher(data, data['conversation'])
            watch = self._current_watch(data)
            supervisor_caller = bool(dispatcher and dispatcher == current
                                     and (conversation == current
                                          or (watch and watch.get('supervisor_id') == conversation)))
            visible = self._run_visible_for(data, conversation) or supervisor_caller
            identity = (optional_id(payload.get('author'))
                        or optional_id(payload.get('author_session_id'))
                        or optional_id(payload.get('agent'))
                        or optional_id(conversation))
            if not visible and (identity is None
                                or identity not in self._registered_identities(data)):
                # 无权查看的会话不泄露其他对话和项目资料，统一按轮次不存在处理。
                raise DramaError('RUN_NOT_FOUND', '轮次不存在或不属于当前 Harness 对话', 404,
                                 extra={'reason_code': 'RUN_NOT_FOUND'})
            project_id = optional_id(payload.get('project_id'))
            if project_id is not None and project_id != row.parent:
                raise DramaError('TASK_NOT_IN_RUN', '该轮次不属于指定项目', 409,
                                 extra={'reason_code': 'TASK_NOT_IN_RUN',
                                        'next_action': '请确认项目与轮次是否对应'})
            if dispatcher is not None and dispatcher != current:
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '调度会话不符：该轮已由其他调度者接管，请用当前调度者恢复调度', 409,
                                 extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                        'current_dispatcher': current,
                                        'next_action': '请司机按当前接管代次恢复调度'})
            generation = payload.get('takeover_generation')
            recorded_generation = int((data.get('dispatch_owner') or {}).get('takeovers') or 0)
            if type(generation) is int and generation < recorded_generation:
                raise DramaError('DISPATCH_SESSION_MISMATCH',
                                 '恢复请求携带的接管代次已过期，请按当前绑定重新定位', 409,
                                 extra={'reason_code': 'AUTHORIZATION_EXPIRED',
                                        'current_generation': recorded_generation,
                                        'next_action': '请司机按当前接管代次恢复调度'})
            if not visible:
                # 插件重启后回退到顶层根会话时只返回本人任务的最小视图，但同样要核对
                # 平台任务、活动派工与本地记录，并记录本次恢复的是哪个任务和哪一场。
                view = self._author_identity_recovery(db, row, data, payload, identity)
                trigger = self._dispatch_check_trigger(payload, 'recover')
                author_task = (self._task(data, view['task_id'], db, run_id=row.id)
                               if view.get('task_id') else None)
                check = self._binding_check(data, author_task, trigger=trigger, payload=payload,
                                            db=db, row=row)
                view['trigger'] = trigger
                view['binding_check'] = check
                self._dispatch_event(
                    data, author_task, payload, event='recover',
                    result='consistent' if check['consistent'] else 'mismatch',
                    channel=delivery_channel(payload), persist=False, db=db, row=row,
                    extra={'trigger': trigger, 'scope': 'author',
                           'claim_state': check['claim_state'],
                           'local_binding_missing': check['local_binding_missing'],
                           'restored_from': check['restored_from']})
                return view
            task = self._recovery_task(db, row, data, payload)
            author = optional_id(payload.get('author')) or optional_id(payload.get('author_session_id'))
            if (task is not None and author is not None
                    and author not in self._registered_identities(data, task)):
                raise DramaError('AUTHOR_MISMATCH',
                                 '填写的身份不在本轮派工记录中，不能恢复该任务', 403,
                                 extra={'reason_code': 'AUTHOR_MISMATCH',
                                        'expected_author': task.get('agent'),
                                        'delivery_mode': self._delivery_type(data, task),
                                        'next_action': '请由原作者、当前调度者或本轮登记的责任人恢复；'
                                                       '与本轮无关的会话不能代交'})
            view = self._recovery_view(db, row, data, task, payload=payload)
            # 恢复/启动/断线重连时核对平台任务、活动派工与调用方本地记录：
            # 只缺本地记录时按有效派工恢复；平台也没有认领时明确提示需要接手。
            trigger = self._dispatch_check_trigger(payload, 'recover')
            check = self._binding_check(data, task, trigger=trigger, payload=payload,
                                        db=db, row=row)
            view['trigger'] = trigger
            view['binding_check'] = check
            if not check['consistent'] and check['local_binding_missing'] is False:
                view['binding_mismatch'] = [item for item in check['issues']
                                            if item.get('code', '').startswith('LOCAL_')]
            if check['claim_required'] and view.get('next_action'):
                view['next_action'] = check['takeover_hint'] or view['next_action']
            self._dispatch_event(
                data, task, payload, event='recover',
                result='consistent' if check['consistent'] else 'mismatch',
                channel=delivery_channel(payload), persist=False, db=db, row=row,
                extra={'trigger': trigger, 'status': view.get('status'),
                       'claim_state': check['claim_state'],
                       'local_binding_missing': check['local_binding_missing'],
                       'restored_from': check['restored_from']})
            if view.get('user_stopped'):
                # 用户明确叫停：自动派工和人工交稿都停；迟到正式交稿只保存为待处理内容。
                view['next_action'] = ('用户已明确叫停本轮：不自动推进；预检可以照常做，'
                                       '迟到的正式交稿只会保存为待处理内容，'
                                       '需要用户明确继续（恢复调度）后才能转正式收稿')
            elif not view['auto_dispatch_allowed']:
                # 可恢复暂停只停自动派工，不封锁人工交稿；老数据里的冻结记录同样只作展示。
                view['next_action'] = ('上次执行被打断或连写暂停期间不自动派工；人工交稿不受影响，'
                                       '可直接预检、暂存或交稿')
            return view

    def _author_identity_recovery(self, db, row, data, payload, identity):
        """调用会话不在轮次归属时，按本轮登记身份核验并只返回该任务的最小绑定。

        核验项：身份在本轮登记过、任务属于本轮、任务已领取或已收稿、接管代次未过期；
        独立审核员只能恢复审核任务。通过后不返回轮次其他任务、项目资料或世界档案，
        只返回该任务的恢复状态、派工绑定、领取、回执和下一步。
        """
        registered = self._registered_identities(data)
        if identity not in registered:
            # 与本轮无关的会话：不泄露轮次、任务和项目资料。
            raise self._recovery_run_missing()
        task_ref = optional_id(payload.get('task_id')) or optional_id(payload.get('task_code'))
        if task_ref:
            task = self._task(data, task_ref, db, run_id=row.id)
        else:
            active = [item for item in data.get('tasks') or [] if item.get('state') in ACTIVE_TASKS]
            if len(active) > 1:
                codes = [self._task_code(db, row, item) for item in active]
                raise DramaError('TASK_NOT_IN_RUN',
                                 '省略任务时匹配到多个待办任务，请按任务短码选择：%s'
                                 % '、'.join(code for code in codes if code), 409,
                                 extra={'reason_code': 'TASK_NOT_IN_RUN', 'candidates': codes,
                                        'next_action': '请带任务短码重试'})
            if active:
                task = active[0]
            else:
                finished = [item for item in data.get('tasks') or []
                            if item.get('state') == 'received']
                if len(finished) != 1:
                    raise self._recovery_run_missing()
                task = finished[0]
        if task.get('phase') not in REVIEW_PHASES and identity in self._reviewer_identities(data):
            # 独立审核员只能提交审核任务，不能恢复创作或返修稿；不泄露该任务内容。
            raise self._recovery_run_missing()
        if not (task.get('claimed_at') or task.get('state') == 'received'):
            raise DramaError('NOT_CLAIMED', '任务尚未领取，不能按登记身份恢复交稿；请让调度会话先恢复本任务领取',
                             409, extra={'reason_code': 'NOT_CLAIMED',
                                         'author': identity,
                                         'delivery_mode': self._delivery_type(data, task),
                                         'next_action': '请司机恢复调度并派工，原作者再交稿'})
        return self._author_recovery_view(db, row, data, task, payload=payload)

    def _author_recovery_view(self, db, row, data, task, payload=None):
        """原作者身份恢复的最小视图：只给本人任务的绑定、领取、回执、候选与下一步。"""
        full = self._recovery_view(db, row, data, task, payload=payload)
        keys = ('recovered', 'sequence', 'run_id', 'run_code', 'run_status', 'status',
                'status_label', 'recovery_state', 'recovery', 'eligibility', 'dispatch_binding',
                'task', 'receipt', 'error', 'error_history', 'received', 'released', 'claimed',
                'takeover_generation', 'only_current_node',
                'needs_author_confirmation', 'candidates', 'candidate_summary',
                'delivery_candidates', 'content_policy', 'isolated', 'staging', 'next_action',
                'trigger', 'binding_check', 'submit_action', 'required_delivery',
                'recent_events', 'binding_history', 'interrupt', 'pause', 'pause_history',
                'watch', 'members', 'dispatch_delivery', 'recovery_situation',
                'lifecycle', 'waiting')
        view = {key: full[key] for key in keys if key in full}
        binding = view.get('dispatch_binding') or {}
        view.update(scope='author', author=binding.get('author'),
                    original_author=binding.get('original_author'),
                    task_id=binding.get('task_id'), task_code=binding.get('task_code'),
                    delivery_mode=binding.get('delivery_mode'),
                    required_delivery=binding.get('required_delivery'),
                    dispatch_generation=binding.get('dispatch_generation'),
                    turn_id=binding.get('turn_id'),
                    writer_generation=binding.get('writer_generation'),
                    input_revision=binding.get('input_revision'),
                    auto_dispatch_allowed=False)
        return view

    def _recovery_task(self, db, row, data, payload):
        """恢复查询定位任务：显式短码优先；省略时按作者过滤唯一待办，多匹配列出任务短码。"""
        task_code = optional_id(payload.get('task_id')) or optional_id(payload.get('task_code'))
        if task_code:
            return self._task(data, task_code, db, run_id=row.id)
        author = optional_id(payload.get('author'))
        candidates = [task for task in data.get('tasks') or [] if task.get('state') in ACTIVE_TASKS]
        if author is not None:
            candidates = [task for task in candidates if task.get('agent') == author]
        if not candidates and author is not None:
            # 已结束的作者先恢复收件：唯一已收稿任务只返回回执，不要求重新提交。
            finished = [task for task in data.get('tasks') or []
                        if task.get('agent') == author and task.get('state') == 'received']
            if len(finished) == 1:
                return finished[0]
        if not candidates:
            raise DramaError('TASK_NOT_IN_RUN',
                             '该作者名下没有待办任务；请核对任务短码，或先由司机恢复调度并派工', 409,
                             extra={'reason_code': 'TASK_NOT_IN_RUN', 'candidates': [],
                                    'next_action': '请司机恢复调度并派工后重试'})
        if len(candidates) > 1:
            codes = [self._task_code(db, row, task) for task in candidates]
            raise DramaError('TASK_NOT_IN_RUN',
                             '省略任务时匹配到多个待办任务，请按任务短码选择：%s'
                             % '、'.join(item for item in codes if item), 409,
                             extra={'reason_code': 'TASK_NOT_IN_RUN', 'candidates': codes,
                                    'next_action': '请带任务短码重试'})
        return candidates[0]

    def stage(self, run_id, conversation, payload):
        """登记暂存交稿并记录暂存结果：每次返回都写交法、渠道、候选指纹与隔离原因。

        暂存成功不等于正式收稿；同一坏稿重送与不同稿候选分别记录，正文只留在轮次记录里。
        """
        payload = payload or {}
        try:
            response = self._stage_impl(run_id, conversation, payload)
        except DramaError as error:
            self._dispatch_event(None, None, payload, event='stage', result='rejected',
                                 channel=delivery_channel(payload),
                                 reason_code=isolation_reason_code(error))
            raise
        receipt = response.get('receipt') or {}
        isolated = response.get('isolated') or {}
        staged = response.get('staged') or {}
        if response.get('received') or response.get('reused'):
            result = 'duplicate'
        elif response.get('staged'):
            result = 'staged'
        else:
            result = 'isolated'
        event_extra = {'run_id': response.get('run_id'), 'task_id': response.get('task_id'),
                       'task_code': response.get('task_code'),
                       'retryable': response.get('retryable'),
                       'needs_author_confirmation': response.get('needs_author_confirmation'),
                       'staged_id': staged.get('id'),
                       'dispatch_generation': (response.get('dispatch_generation')
                                               or staged.get('dispatch_generation'))}
        event_args = dict(
            event='stage', result=result, channel=delivery_channel(payload),
            receipt_id=receipt.get('receipt_id'),
            reason_code=response.get('reason_code') or isolated.get('reason_code'),
            resend_reason=self._resend_reason(payload,
                                              duplicate=response.get('reused') is True),
            raw_fingerprint=staged.get('fingerprint'),
            normalized_fingerprint=staged.get('normalized_fingerprint'),
            extra=event_extra)
        # 暂存与后续正式提交可能落在同一次交付上：暂存事件也写进轮次内的交付归并记录，
        # 这样“预检—暂存—正式提交/拒绝”从同一交付键即可还原，不依赖数日志行。
        recorded = False
        try:
            with self.lock, self.database.transaction() as db:
                row = self._locate_run(db, response.get('run_id'), payload)
                if row is not None:
                    data = deepcopy(row.data)
                    task = next((item for item in data.get('tasks') or []
                                 if item.get('id') == response.get('task_id')), None)
                    self._dispatch_event(data, task, payload, persist=True, db=db, row=row,
                                         **event_args)
                    self.database.change(row, data)
                    recorded = True
        except Exception:
            recorded = False
        if not recorded:
            # 轮次定位不到或留痕失败时仍保留控制日志，不能因诊断记录影响暂存结果返回。
            self._dispatch_event(None, None, payload, **event_args)
        return response

    def _stage_impl(self, run_id, conversation, payload):
        """登记暂存交稿：先核正式回执，再用与预检相同的校验器，按任务和输入修订去重。

        同稿复用、异稿隔离；身份不符、校验失败、过期输入和已被修订的稿件留痕不重传；
        只有网络中断等可重试且身份版本均正确的稿件标记为可自动重传；多份不同有效候选
        返回差异交原作者确认，不要求现场删除暂存文件。
        """
        with self.lock, self.database.transaction() as db:
            row = self._submission_run(db, run_id, conversation, payload, write=True)
            data = deepcopy(row.data)
            task = self._payload_task(db, row, data, payload, run_id)
            if is_status_note_text(payload.get('result')):
                raise_status_note_error()
            try:
                binding = self._check_submission_identity(db, row, data, task, payload, action='暂存交稿')
            except DramaError as error:
                record = self._record_isolation(data, task, reason_code=isolation_code(error),
                                                reason=error.message, payload=payload, error=error)
                self.database.change(row, data)
                self._notify(row.id)
                return {'run_id': row.id, 'task_id': task['id'],
                        'task_code': self._task_code(db, row, task), 'received': False,
                        'reused': False, 'staged': None, 'isolated': self._isolation_view(record),
                        'retryable': record['retryable'], 'needs_author_confirmation': False,
                        'reason_code': record['reason_code'],
                        'note': '本稿身份或绑定不符，已隔离留痕；不保存正文、不转正式交稿'}
            result = payload.get('result')
            fingerprint = digest(result)
            revision = (data.get('adopted') or {}).get('revision')
            # 本次交付校验版本：显式上报优先，否则沿用该任务/本轮已记录版本；下面按它去重和登记。
            check_version = self._check_version(data, payload, task=task)
            entries = task.get('staging') if isinstance(task.get('staging'), list) else []
            # 1) 先核正式回执：已有同稿只读复用；不同稿隔离为已被修订并交原作者确认，不借用旧回执。
            if task['state'] == 'received' and task.get('receipt'):
                receipt = self._receipt_view(task)
                verdict = self.submission_content_verdict(data, task, result)
                if verdict['same_content']:
                    return {'run_id': row.id, 'task_id': task['id'],
                            'task_code': self._task_code(db, row, task), 'received': True,
                            'reused': True, 'same_content': True, 'content_match': 'same',
                            'receipt': receipt, 'staged': None, 'isolated': None,
                            'retryable': False, 'needs_author_confirmation': False,
                            'content_verdict': verdict,
                            'note': '该任务已有同稿正式回执，直接复用，不重复登记暂存'}
                record = self._record_isolation(data, task, reason_code='superseded',
                                                reason='任务已有不同正式回执，本稿只留痕不重传',
                                                payload=payload)
                record['superseded'] = True
                self.database.change(row, data)
                self._notify(row.id)
                # 不同稿不返回可误用的正式回执字段：只带明确标注的已收回执供人工核对。
                return {'run_id': row.id, 'task_id': task['id'],
                        'task_code': self._task_code(db, row, task), 'received': False,
                        'reused': False, 'already_received': True, 'stale_receipt': True,
                        **self._content_verdict_extra(verdict),
                        'received_receipt': receipt, 'staged': None,
                        'isolated': self._isolation_view(record), 'retryable': False,
                        'needs_author_confirmation': True,
                        'reason_code': 'CONTENT_MISMATCH',
                        'note': '该任务已有不同正式回执；本稿与已收稿不同，已隔离留痕，'
                                '不自动重传，旧回执也不能当作本稿的收稿凭证'}
            if not task.get('claimed_at'):
                record = self._record_isolation(data, task, reason_code='not_claimed',
                                                reason='任务尚未领取，暂存稿不能转正式交稿',
                                                payload=payload)
                self.database.change(row, data)
                self._notify(row.id)
                return {'run_id': row.id, 'task_id': task['id'],
                        'task_code': self._task_code(db, row, task), 'received': False,
                        'reused': False, 'staged': None, 'isolated': self._isolation_view(record),
                        'retryable': False, 'needs_author_confirmation': False,
                        'note': '任务尚未领取；请司机恢复调度并派工后再交稿'}
            # 2) 同任务同输入修订、同校验版本、同正文只登记一次；版本不同要重新预检并登记新记录。
            self._assert_active_script_source(db, row, data)
            if data.get('production_stage') == 'script' and task['phase'] == 'production':
                # 暂存仍允许待修正正文，但已收批次或顺序错误不是候选正文问题。
                _check_script_order(data, task)
            duplicate = next((item for item in entries if not item.get('superseded')
                              and item.get('fingerprint') == fingerprint
                              and item.get('input_revision') == revision
                              and optional_id(item.get('check_version')) == check_version), None)
            if duplicate is not None:
                if task['phase'] == 'production' and data.get('production_stage') == 'storyboard':
                    check_result(task, self._normalize_result(data, task, result), data)
                view = self._candidate_view(data, task, row=row, payload=payload)
                return {'run_id': row.id, 'task_id': task['id'],
                        'task_code': self._task_code(db, row, task), 'received': False,
                        'reused': True, 'staged': self._staging_view(duplicate), 'isolated': None,
                        'retryable': bool(duplicate.get('retryable')),
                        'needs_author_confirmation': view['needs_author_confirmation'],
                        'candidates': [self._staging_view(item) for item in task.get('staging') or []
                                       if not item.get('superseded')
                                       and item.get('input_revision') == revision],
                        'delivery_candidates': view['candidates'],
                        'candidate_set_version': view['candidate_set_version'],
                        'state': view['state'],
                        'selected_candidate_code': view['selected_candidate_code'],
                        'excluded': view['excluded'],
                        'note': '同一任务同一修订已登记过同稿暂存，直接复用'}
            # 3) 与正式提交、预检共用同一解析与校验器。
            try:
                normalized = self._normalize_result(data, task, result)
                final = check_result(task, normalized, data)
                if task['phase'] == 'world_release':
                    report = self._world_release_check(db, row, data, task, final)
                    self._raise_world_report(report)
            except DramaError as error:
                if error.extra.get('reason_code') in ('RECEIVED_STORYBOARD_CONFLICT', 'PREVIOUS_SCRIPT_BATCH_PENDING'):
                    raise
                record = self._record_isolation(data, task, reason_code=isolation_code(error),
                                                reason=error.message, payload=payload, error=error)
                self.database.change(row, data)
                self._notify(row.id)
                return {'run_id': row.id, 'task_id': task['id'],
                        'task_code': self._task_code(db, row, task), 'received': False,
                        'reused': False, 'staged': None, 'isolated': self._isolation_view(record),
                        'retryable': record['retryable'], 'needs_author_confirmation': False,
                        'reason_code': record['reason_code'],
                        'note': '本稿未通过校验或身份核对，已隔离留痕；按原因修正后重新交稿即可'}
            transport = optional_id(payload.get('transport_error'))
            retryable = transport in ('network', 'timeout', 'disconnect')
            # 输入版本已过期（任务已按新修订推进）的暂存不进入正式候选。
            if task.get('input_revision') not in (None, revision) or task.get('stale_input'):
                record = self._record_isolation(data, task, reason_code='stale_input',
                                                reason='暂存稿对应的是旧输入版本', payload=payload)
                self.database.change(row, data)
                self._notify(row.id)
                return {'run_id': row.id, 'task_id': task['id'],
                        'task_code': self._task_code(db, row, task), 'received': False,
                        'reused': False, 'staged': None, 'isolated': self._isolation_view(record),
                        'retryable': False, 'needs_author_confirmation': False,
                        'note': '该暂存对应旧输入版本，已隔离；请按当前版本重新生成'}
            entry = {'id': uuid4().hex, 'at': int(time.time()), 'task_id': task['id'],
                     'fingerprint': fingerprint,
                     'normalized_fingerprint': digest(normalized),
                     'input_revision': revision,
                     'author': task.get('agent'), 'submitted_agent': optional_id(payload.get('agent')),
                     'dispatcher': binding['dispatcher'],
                     'takeover_generation': binding['takeover_generation'],
                     'dispatch_generation': binding.get('dispatch_generation'),
                     'delivery_mode': binding['delivery_mode'],
                     'delivery_channel': delivery_channel(payload),
                     'check_version': check_version,
                     'resend_reason': self._resend_reason(payload),
                     'status': 'retryable' if retryable else 'staged',
                     'retryable': retryable, 'superseded': False,
                     'reason_code': 'transport_interrupted' if retryable else None,
                     'note': str(payload.get('note') or '')[:200]}
            entries.append(entry)
            task['staging'] = entries[-STAGING_LIMIT:]
            # 记录该任务最近一次成功暂存采用的校验版本；之后查询/确认不带版本时沿用它，
            # 不再回退到工作流版本而把本任务暂存稿全部误判为旧版本。
            if check_version:
                task['delivery_check_version'] = check_version
            # 同任务同修订的不同有效候选都保留，由原作者确认采用哪一份，不自动按时间选稿；
            # 统一候选计算同时排除旧输入、旧作者、旧校验版本和确定性退稿。
            view = self._candidate_view(data, task, row=row, payload=payload)
            needs_confirmation = view['needs_author_confirmation']
            self.database.change(row, data)
            self._notify(row.id)
            return {'run_id': row.id, 'task_id': task['id'],
                    'task_code': self._task_code(db, row, task), 'received': False,
                    'reused': False, 'staged': self._staging_view(entry), 'isolated': None,
                    'retryable': retryable, 'auto_retry_allowed': retryable,
                    'needs_author_confirmation': needs_confirmation,
                    'candidates': [self._staging_view(item) for item in task['staging']
                                   if not item.get('superseded')
                                   and item.get('input_revision') == revision],
                    'delivery_candidates': view['candidates'],
                    'candidate_set_version': view['candidate_set_version'],
                    'state': view['state'],
                    'selected_candidate_code': view['selected_candidate_code'],
                    'excluded': view['excluded'],
                    'note': ('暂存已登记；内容与身份已核对，可安全重传一次' if retryable
                             else '暂存已登记，等待正式提交')}

    def _interrupt_task(self, db, row, task, conversation, payload, report_id):
        """自动异常只影响该任务；报告去重、记录后可按条件重新派工。"""
        current = self._current_dispatcher(row.data, row.data.get('conversation'))
        if conversation not in (current, row.data.get('conversation')):
            raise DramaError('DISPATCH_SESSION_MISMATCH', '任务异常须由本轮当前调度方上报', 403,
                             extra={'reason_code': 'AUTHORIZATION_EXPIRED'})
        self._assert_scheduler(row.data, current, action='上报任务异常')
        self._check_dispatcher(row.data, conversation, payload, action='上报任务异常')
        if task.get('state') not in ACTIVE_TASKS or current_receipt(task):
            return {'run_id': row.id, 'status': row.status, 'recorded': False, 'obsolete': True}
        for previous in task.get('interruption_history') or []:
            if previous.get('report_id') == report_id:
                return {'run_id': row.id, 'status': row.status, 'recorded': True,
                        'idempotent': True, 'interruption': previous}
        self._check_submission_identity(db, row, row.data, task, payload, action='报告失败')
        binding = self._dispatch_binding(row.data, task, db=db, row=row)
        reported = payload.get('dispatch_binding')
        reported = reported if isinstance(reported, dict) else {}
        if reported.get('claimed') and not binding.get('claimed'):
            return {'run_id': row.id, 'status': row.status, 'recorded': False, 'obsolete': True}
        if (reported.get('dispatch_generation') is not None
                and reported['dispatch_generation'] != binding.get('dispatch_generation')):
            raise DramaError('DISPATCH_SESSION_MISMATCH', '派工已变化，忽略旧执行回合的异常',
                             409, extra={'reason_code': 'AUTHORIZATION_EXPIRED'})
        if user_stop_state(row.data).get('stopped') or row.status not in ('running', 'paused'):
            return {'run_id': row.id, 'status': row.status, 'recorded': False, 'obsolete': True}
        data = deepcopy(row.data)
        task = self._task(data, task['id'])
        kind = payload.get('reason_kind')
        kind = kind if kind in TASK_RETRYABLE_FAILURES | {
            'rejected', 'permission', 'timeout_unknown', 'unknown'} else 'unknown'
        message = str(payload.get('error') or '任务执行未完成')[:500]
        failure = self._remember_failure(data, task, message, payload=payload, db=db, row=row,
                                         source='task_interruption')
        if failure.get('permission_denied'):
            kind = 'permission'
        automatic_tries = int(task.get('interruption_retry_count') or 0)
        safe_retry = (kind in TASK_RETRYABLE_FAILURES and automatic_tries < TASK_AUTOMATIC_RETRY_LIMIT
                      and payload.get('automatic_retry') is not False
                      and not task.get('waiting_material') and not data.get('waiting_material'))
        # 有人工暂停或已有可核对稿件交付时，不自动新开一个回合覆盖原始工作。
        safe_retry = safe_retry and row.status == 'running'
        now = int(time.time())
        retry_at = now + (3 if automatic_tries == 0 else 15) if safe_retry else None
        interruption = {'report_id': report_id, 'at': now, 'kind': kind, 'error': message,
                        'state': 'retry_wait' if safe_retry else 'needs_attention',
                        'retry_at': retry_at, 'attempt': automatic_tries + int(safe_retry),
                        'task_code': self._task_code(db, row, task),
                        'owner': current, 'last_claimed_at': task.get('claimed_at'),
                        'last_author': task.get('agent'),
                        'next_action': ('保留原任务，等待后自动重试' if safe_retry else
                                        '由当前调度者处理后恢复此任务；其他任务可继续')}
        task['interruption_retry_count'] = interruption['attempt']
        history = task.get('interruption_history') or []
        task['interruption_history'] = [*history, interruption][-RECOVERY_ERROR_LIMIT:]
        task['interruption'] = interruption
        self._clear_dispatch_binding(data, task, reason='task_interrupted', by=current)
        self._release_task_claim(task)
        runtime = self._runtime(data)
        if runtime.get('next_task_id') == task['id']:
            runtime.update(next_task_claimed=False, next_task_id=None)
        self._record_notice(data, row, 'task_interrupted', task=task, trigger=kind,
                            source='supervisor', db=db, dedupe_key=report_id,
                            extra={'interruption': interruption, 'next_action': interruption['next_action']})
        self.database.change(row, data)
        if task['phase'] in REVIEW_PHASES:
            self._review_queue(db)
        self._notify_after_commit(db, row.id)
        return {'run_id': row.id, 'status': row.status, 'recorded': True, 'interruption': interruption}

    def fail(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            if row.status == 'abandoned':
                raise DramaError('CONFLICT', '该轮已废弃，只能重跑', 409)
            task = self._task(row.data, payload.get('task_id'), db, run_id=row.id)
            report_id = optional_id(payload.get('failure_report_id'))
            if report_id and payload.get('reason_kind') != 'user_stop':
                return self._interrupt_task(db, row, task, conversation, payload, report_id)
            if row.status == 'running' and task['state'] == 'running':
                if task.get('writer_changes') or task.get('takeover_reset_generation') or report_id:
                    self._check_submission_identity(db, row, row.data, task, payload, action='报告失败')
                data = deepcopy(row.data)
                kind = payload.get('reason_kind')
                if kind not in PAUSE_KINDS:
                    kind = 'unknown'
                manual = kind in USER_STOP_KINDS
                now = int(time.time())
                scope, scope_record = self._recovery_scope_value(data, {})
                failing = self._task(data, task['id'])
                failure = self._remember_failure(
                    data, failing, '', payload=payload,
                    source='permission' if optional_id(payload.get('error_code')) in
                    PERMISSION_FAILURE_CODES else 'supervisor', db=db, row=row)
                first = failure.get('first_error') or {}
                first_message = str(first.get('message') or first.get('reason') or '').strip()
                raw_message = str(payload.get('error') or '').strip()[:500]
                status_note = optional_id(payload.get('status_note'))
                # 工具退稿后聊天里常跟一段“已按定稿原样提交”的状态说明：不能让它覆盖
                # 正文的首个可修错误；状态说明单独进日志和暂停记录，当前错误用首条校验原因。
                if first_message:
                    message = first_message[:500]
                    if raw_message and raw_message != message and not status_note:
                        status_note = raw_message[:500]
                elif is_status_note_text(raw_message):
                    status_note = status_note or raw_message[:500]
                    message = '子 Agent 尚未成功交稿'
                else:
                    message = raw_message or '子 Agent 尚未成功交稿'
                if status_note:
                    failure['status_note'] = status_note[:500]
                data['error'] = message
                failure['error'] = message
                failing['error'] = message
                failing['error_at'] = now
                if first:
                    failure['first_error'] = first
                    failing['error_fixable'] = failure.get('fixable') or []
                error_code = failure.get('error_code')
                runtime = self._runtime(data)
                watch = self._current_watch(data)
                binding = self._dispatch_binding(data, failing, db=db, row=row)
                pause = {'kind': kind, 'message': message, 'task_id': task['id'],
                         'at': now,
                         # 人工中断单独标记：只有用户明确叫停才算，超时、断线仍按可恢复暂停。
                         'manual_interrupt': manual,
                         'interrupt_class': 'manual' if manual else 'automatic',
                         'error_code': error_code,
                         'first_error': failure.get('first_error'),
                         'error_count': len(payload.get('errors') or []),
                         'fixable': failure.get('fixable') or [],
                         'retry_count': failure.get('retry_count') or 1,
                         'permission_denied': bool(error_code in PERMISSION_FAILURE_CODES),
                         'source': failure.get('source'),
                         'operator': (optional_id(payload.get('requested_by')
                                                  or payload.get('dispatcher')
                                                  or payload.get('agent'))
                                      or conversation),
                         'dispatch_generation': binding.get('dispatch_generation'),
                         'takeover_generation': binding.get('takeover_generation'),
                         'writer_generation': binding.get('writer_generation'),
                         'resume_generation': int(runtime.get('resume_generation') or 0),
                         'supervisor_generation': (int(watch.get('generation') or 0)
                                                   if watch else 0),
                         'recovery_scope': scope_record or {'scope': scope}}
                if status_note:
                    pause['status_note'] = status_note[:500]
                data['pause'] = pause
                runtime.update(run_resumed=False, next_task_claimed=False, next_task_id=None,
                               trigger='failure', at=now)
                # 暂停状态在本事务提交后才生效，这里用即将落库的暂停状态核对阻塞项，
                # 便于暂停记录直接解释为什么不能自动续跑（人工叫停、缺料、权限、重试上限等）。
                probe = SimpleNamespace(id=row.id, parent=row.parent, status='paused', data=data)
                summary = self._recovery_summary(data, probe, failing, db=db)
                pause['blocked_by'] = summary.get('blocked_by') or []
                pause['blockers'] = summary.get('blockers') or []
                event_payload = ({**payload, 'status_note': status_note}
                                 if status_note else payload)
                self._dispatch_event(
                    data, failing, event_payload, event='pause',
                    result='paused', persist=True, channel=delivery_channel(payload),
                    reason_code=kind, db=db, row=row,
                    extra={'manual_interrupt': manual, 'interrupt_class':
                           'manual' if manual else 'automatic',
                           'error_code': error_code, 'first_error': failure.get('first_error'),
                           'retry_count': failure.get('retry_count'),
                           'recovery_trigger': 'failure',
                           'permission_denied': pause['permission_denied'],
                           'blocked_by': pause['blocked_by']})
                self._record_notice(data, row, 'run_paused', task=failing,
                                    trigger=kind, source='supervisor', db=db,
                                    extra={'error_code': error_code,
                                           'retry_count': failure.get('retry_count'),
                                           'blocked_by': pause['blocked_by']})
                self.database.change(row, data, status='paused')
                # 暂停时释放本轮实际空出的审核名额，让其他轮次的等待任务补位。
                self._review_queue(db)
        with self.lock:
            self._notify(row.id)
        stored = row.data
        stored_task = next((item for item in stored.get('tasks') or []
                            if item.get('id') == task.get('id')), task)
        return {'run_id': row.id, 'status': row.status,
                'pause': stored.get('pause'),
                'recovery_state': self._recovery_state(stored, row, stored_task),
                'recovery': self._recovery_summary(stored, row, stored_task, db=None),
                'next_action': '需要在原轮次恢复调度并重新派工；'
                               '交稿后可自动续跑，其他阻塞需人工解除'}

    def _resume_scope_record(self, db, row, data, scope, conversation, pause, payload):
        """恢复范围登记：绑定本次恢复和对应任务；只恢复当前节点时放行即停。"""
        task_id = pause.get('task_id')
        if task_id is None and payload.get('task_id'):
            try:
                task_id = self._task(data, payload.get('task_id'), db, run_id=row.id)['id']
            except DramaError:
                task_id = None
        return {'scope': scope, 'run_id': row.id, 'task_id': task_id,
                'at': int(time.time()), 'by': conversation, 'downstream_started': False,
                'note': ('只恢复当前节点，放行即停，不连带启动分镜；需要继续连写时由用户明确恢复全流程'
                         if scope == 'current_node' else '恢复全流程；解除本次恢复的放行即停限制')}

    def resume(self, run_id, conversation, payload=None):
        payload = payload or {}
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            if row.status == 'abandoned':
                raise DramaError('CONFLICT', '该轮已废弃，只能重跑', 409)
            # 接管后旧调度者的迟到请求不得再推进；不传调度者身份时按原对话归属兼容。
            self._check_dispatcher(row.data, conversation, payload, action='续跑')
            # 恢复调度由司机或当前调度者发起；原作者只负责交稿。
            self._assert_scheduler(row.data, conversation, action='恢复调度')
            while next_id := row.data.get('continued_in'):
                row = self._run(db, next_id, conversation, write=True)
            data = deepcopy(row.data)
            # 恢复范围：only_current 与 recover_only/stop_after_release 是同一套限制，
            # 只恢复当前节点即停；缺省或显式 false 表示恢复全流程。
            scope = recover_scope(payload)
            only_current = scope == 'current_node'
            # 续作前重新核对执行设置：授权到期恢复原设置，目标失效时保留原轮次并说明阻塞项。
            settings_verification = self._settings_verification(data, payload.get('available_models'))
            if data.get('serial_paused'):
                return {**self._view(row, db), 'status': 'waiting', 'missing': ['当前连写目标未覆盖本集，请先调整目标']}
            if data.get('waiting_on'):
                return self._resume_after_rerun(db, row, conversation, scope=scope)
            if row.status == 'released' and data.get('production_stage') == 'image_prepare':
                restarted = self._resume_image_preparation(db, row, data, conversation, scope=scope)
                if restarted is not None:
                    return restarted
            migrate = row.status == 'paused' or (row.status == 'running' and 'revision_batch_size' not in data)
            migrated = migrate and self._batch_pending_revision(data)
            pause = data.get('pause') or {}
            selected = payload.get('task_id')
            # 整轮恢复不隐式消费某一条异常，也不重置自动重试次数。
            interrupted = self._task(data, selected, db, run_id=row.id) if selected else None
            if interrupted is not None and interrupted.get('interruption') and interrupted.get('state') in ACTIVE_TASKS:
                interrupted.pop('interruption', None)
                interrupted.pop('interruption_retry_count', None)
                self.database.change(row, data)
                self._notify_after_commit(db, row.id)
            previous_scope = (data.get('resume_scope') or {}).get('scope')
            was_paused = row.status == 'paused'
            wrote = False

            def record_scope():
                # 每次恢复都按本次请求重新登记范围：绑定本次恢复和对应任务，明确恢复全流程时解除放行即停。
                if scope == 'full':
                    data.pop('release_stop', None)
                data['resume_scope'] = self._resume_scope_record(db, row, data, scope, conversation, pause, payload)

            if row.status == 'paused' or migrated:
                was_paused = row.status == 'paused'
                if was_paused and not migrated:
                    self._split_failed_revision(data)
                paused_task = None
                if was_paused:
                    paused_task = next((task for task in data['tasks']
                                        if task['id'] == pause.get('task_id')), None)
                # 恢复只解除暂停并放回队列，旧错误仍保留在当前错误与历史里；
                # 当前错误要等正式收稿后才清除，避免恢复动作把未修问题一并抹掉。
                if was_paused:
                    self._archive_pause(data, by=conversation, trigger='resume',
                                        db=db, row=row)
                if was_paused:
                    if paused_task is not None:
                        # 被暂停的原任务回到原责任人队列；其他仍在执行的任务不动。
                        if paused_task['state'] == 'running':
                            paused_task['state'] = 'ready'
                    else:
                        for task in data['tasks']:
                            if task['phase'] in REVIEW_PHASES and task['state'] == 'running':
                                task['state'] = 'ready'
                record_scope()
                if was_paused:
                    runtime = self._runtime(data)
                    runtime.update(run_resumed=True,
                                   resume_generation=int(runtime.get('resume_generation') or 0) + 1,
                                   next_task_claimed=False, next_task_id=None,
                                   trigger='resume', at=int(time.time()))
                self.database.change(row, data, status='running')
                wrote = True
            if not wrote and (payload.get('available_models') is not None
                              or scope != previous_scope):
                # 已运行轮次明确要求只恢复当前节点或恢复全流程：只登记范围，不改任务状态和已收成果。
                record_scope()
                self.database.change(row, data)
            self._review_queue(db)
            if not was_paused and row.status == 'running':
                # 已自动恢复的轮次再由调度者明确续跑时，单独记一条“轮次已恢复”通知供事件通道补发；
                # 同一轮同一原因只记一次，不因重复调用制造多条通知。
                runtime = self._runtime(data)
                if (int(runtime.get('resume_generation') or 0) > 0
                        and not self._last_notice_is(data, 'run_resumed', trigger='resume')):
                    runtime.update(run_resumed=True, trigger='resume', at=int(time.time()))
                    self._record_notice(data, row, 'run_resumed', trigger='resume',
                                        source='dispatcher', db=db, extra={'scope': scope})
                    self.database.change(row, data)
            view = self._view(row, db)
            if not selected and view.get('task_interruptions'):
                view['next_action'] = '未指定中断任务，不清除重试次数；其他任务继续。待处理项请按任务短码明确恢复。'
            view['settings_verification'] = settings_verification
            if was_paused and not migrated and view.get('status') == 'running':
                self._record_notice(data, row, 'run_resumed', task=paused_task,
                                    trigger='resume', source='dispatcher', db=db,
                                    extra={'scope': scope})
                view['recovery_state'] = self._recovery_state(data, row, paused_task)
                view['recovery'] = self._recovery_summary(data, row, paused_task, db=db)
                view['notices'] = (data.get('recovery_notices') or [])[-5:]
        with self.lock:
            self._notify(view['run_id'])
        return view

    # ------------------------------------------------- 接管、交接与回执纠正
    @staticmethod
    def _dispatcher_id(payload):
        """读取可选调度者身份：插件从宿主取得的实际 Agent 标识；不传返回 None。"""
        value = payload.get('dispatcher')
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > DISPATCHER_LIMIT:
            raise DramaError('INVALID_ARGUMENT', '调度者身份不合法', field='dispatcher')
        return value.strip()

    @staticmethod
    def _current_dispatcher(data, conversation):
        """当前负责推进的调度者；没有接管记录时即原主对话。"""
        return (data.get('dispatch_owner') or {}).get('agent_id') or conversation

    def _check_dispatcher(self, data, conversation, payload, *, action='推进'):
        """接管后旧调度者的迟到请求不得重复派工；不传身份时沿用原对话归属判定。"""
        dispatcher = self._dispatcher_id(payload)
        if dispatcher is None:
            return None
        current = self._current_dispatcher(data, conversation)
        if dispatcher != current:
            raise DramaError('CONFLICT',
                             '该轮次已由其他调度者接管，旧调度者不能继续%s；请重新接管后用新调度者身份推进' % action,
                             409, extra={'current_dispatcher': current})
        return dispatcher

    @staticmethod
    def _continue_entry(row):
        """交接缺少依据时给原负责人的继续入口。"""
        return {'action': 'resume', 'run_id': row.id,
                'conversation': (row.data or {}).get('conversation'),
                'note': '请回原负责人按原轮次继续，不需要重新开工'}

    @staticmethod
    def _dispatcher_record(record, agent_id, by):
        """在轮次内登记当前调度者、接管次数和接管时间，并保留最近交接记录。"""
        record = dict(record or {})
        now = int(time.time())
        history = list(record.get('history') or [])
        history.append({'from': record.get('agent_id') or by, 'to': agent_id, 'by': by, 'at': now})
        return {'agent_id': agent_id, 'at': now, 'by': by,
                'takeovers': int(record.get('takeovers') or 0) + 1, 'history': history[-20:]}

    def _assert_dispatch_acceptor(self, db, row, data, target):
        """调度权不是交稿/审核权：接手后也不能绕过本轮独立审核的角色隔离。"""
        if target in self._reviewer_identities(data):
            raise DramaError('SCOPE_MISMATCH', '本轮独立审核员不能接管调度', 403,
                             extra={'reason_code': 'REVIEWER_CANNOT_DISPATCH'})
        if any(task.get('phase') in REVIEW_PHASES for task in data.get('tasks') or []):
            request = self._review_request_for_run(db, row.id)
            author, _ = self._review_author(db, row, request.data if request else data.get('request'))
            authors = {author, data.get('review_handover_author')}
            authors.update((data.get('agents') or {}).get(role)
                           for role in ('production', 'creative', 'director', 'world'))
            for task in data.get('tasks') or []:
                if task.get('phase') not in REVIEW_PHASES:
                    receipt = task.get('receipt') or {}
                    authors.update((task.get('agent'), task.get('original_agent'),
                                    receipt.get('agent'), receipt.get('submitted_by')))
            if target in authors:
                raise DramaError('SCOPE_MISMATCH', '作者不能接管有独立审核的轮次', 403,
                                 extra={'reason_code': 'REVIEW_AUTHOR_CONFLICT',
                                        'next_action': '请授权有派工资格、未参与本轮创作或审核的会话接管。'})

    @staticmethod
    def _assert_handover_target(payload, target):
        """宿主验证仅用于避免发错邀请；书面转交不授予调度权，仍须目标本人确认。"""
        proof = payload.get('target_resolution')
        if (not isinstance(proof, dict) or proof.get('verified') is not True
                or proof.get('agent_id') != target or proof.get('delegate_capable') is not True):
            raise DramaError('CONFLICT', '接手目标不存在、不可核实或不能派工，原负责人未变', 409,
                             extra={'reason_code': 'HANDOVER_TARGET_NOT_VERIFIED',
                                    'next_action': '用插件选择宿主当前实际存在且有派工资格的精确会话编号；失联轮次由管理员登记恢复授权。'})

    def _prepare_dispatch_handover(self, db, row, data, target, by, mode, payload):
        """只登记一项限时、限目标、限当前所有者代次的接手授权。错误号不会锁死轮次。"""
        owner = data.get('dispatch_owner') or {}
        current = self._current_dispatcher(data, data['conversation'])
        now = int(time.time())
        previous = data.get('pending_dispatch_handover') or {}
        reason = optional_id(payload.get('reason')) or '明确更换本轮负责人'
        review_request = self._review_request_for_run(db, row.id)
        review = review_request.data if review_request is not None else (data.get('request') or {})
        entry = {'from': current, 'to': target, 'by': by, 'mode': mode,
                 'takeover_generation': int(owner.get('takeovers') or 0),
                 'expected_revision': review.get('revision') or (data.get('adopted') or {}).get('revision'),
                 'reason': reason}
        reused = (previous.get('state') == 'pending' and int(previous.get('expires_at') or 0) > now
                  and all(previous.get(key) == value for key, value in entry.items()))
        if reused:
            entry = previous
        else:
            entry.update({'handover_id': 'dh_' + uuid4().hex, 'state': 'pending',
                          'created_at': now, 'expires_at': now + DISPATCH_HANDOVER_TTL})
            data['pending_dispatch_handover'] = entry
            self.database.change(row, data)
        return {'run_id': row.id, 'dispatcher': current, 'status': 'handover_pending',
                'pending_handover': dict(entry), 'reused': reused, 'assigned': False,
                'next_action': '尚未更换负责人。请让指定接手会话本人调用 takeover，填写原 run_id 和本次 handover_id。'}

    def _accept_dispatch_handover(self, run_id, conversation, payload):
        """只对持有本轮限时授权的指定接手者开放；不依赖失联者所在会话可读或在线。"""
        if (not conversation or self._dispatcher_id(payload) != conversation
                or payload.get('delegate_capable') is not True):
            raise DramaError('SCOPE_MISMATCH', '接管必须由有派工资格的目标会话本人确认', 403)
        self._assert_handover_target(payload, conversation)
        with self.lock, self.database.transaction() as db:
            found = self._locate_run(db, run_id, {'run_id': run_id})
            if found is None or (payload.get('project_id') and payload['project_id'] != found.parent):
                raise self._recovery_run_missing()
            row = db.scalar(select(Entity).where(Entity.id == found.id).with_for_update()
                            .execution_options(populate_existing=True))
            if row is None:
                raise self._recovery_run_missing()
            data = deepcopy(row.data)
            grant = data.get('pending_dispatch_handover') or {}
            if grant.get('handover_id') != payload.get('handover_id') or grant.get('to') != conversation:
                raise self._recovery_run_missing()
            owner = data.get('dispatch_owner') or {}
            current = self._current_dispatcher(data, data['conversation'])
            generation = int(owner.get('takeovers') or 0)
            if (grant.get('state') == 'accepted' and current == conversation
                    and generation == grant.get('accepted_generation')):
                return {'run_id': row.id, 'dispatcher': current, 'status': row.status,
                        'takeovers': generation, 'reused': True, 'assigned': True}
            request_row = self._review_request_for_run(db, row.id)
            request = request_row.data if request_row is not None else (data.get('request') or {})
            if (row.status not in ('running', 'paused') or grant.get('state') != 'pending'
                    or int(grant.get('expires_at') or 0) <= int(time.time())
                    or grant.get('from') != current or grant.get('takeover_generation') != generation
                    or grant.get('expected_revision') != (request.get('revision')
                                                           or (data.get('adopted') or {}).get('revision'))):
                raise DramaError('CONFLICT', '接管授权已过期，或负责人、轮次、稿件版本已变化，未换人', 409,
                                 extra={'reason_code': 'DISPATCH_HANDOVER_STALE',
                                        'next_action': '请当前负责人或管理员重新登记授权。'})
            self._assert_dispatch_acceptor(db, row, data, conversation)
            grant.update(state='accepted', accepted_at=int(time.time()), accepted_generation=generation + 1)
            mode, by = grant['mode'], grant['by']
            data['dispatch_owner'] = self._dispatcher_record(owner, conversation, current)
            data['dispatch_owner']['by'] = by
            data['dispatch_owner']['history'][-1].update(by=by, reason=grant['reason'])
            rebuilt = self._reset_taken_over_tasks(data, reason=mode, by=by)
            exited = self._handover_supervision(data, row, new_dispatcher=conversation, by=by,
                                                 source=mode, db=db)
            self._dispatch_event(
                data, None, payload, event=mode, result='dispatched', persist=True,
                channel=delivery_channel(payload), db=db, row=row,
                extra={'from': current, 'to': conversation, 'by': by, 'reason': grant['reason'],
                       'rebuilt_bindings': rebuilt})
            if mode == 'handover':
                review = any(task.get('phase') in REVIEW_PHASES for task in data.get('tasks') or [])
                author, author_source = self._review_author(db, row, request)
                if review and author:
                    data['review_handover_author'] = author
                handovers = data.get('stage_handovers') or []
                handovers.append({'stage': self._console_stage_of(data),
                                  'handover_type': 'isolated_review' if review else 'driver',
                                  'from': current, 'to': conversation, 'by': by, 'at': int(time.time()),
                                  'reason': grant['reason'], 'isolated_review_preserved': review,
                                  'received_tasks_unchanged': [item['id'] for item in data.get('tasks') or []
                                                               if item.get('state') == 'received']})
                data['stage_handovers'] = handovers[-20:]
                if request_row is not None:
                    self.database.change(request_row, {**request, 'assigned_owner': conversation,
                                                       'assigned_at': int(time.time()), 'assigned_by': by})
            else:
                review, author, author_source = False, None, None
            status = self._handover_resume_if_safe(db, row, data, by=by, reason=mode)
            self.database.change(row, data, status=status)
            self._review_queue(db)
            self._notify_after_commit(db, row.id)
            return {'run_id': row.id, 'dispatcher': conversation, 'status': row.status,
                    'takeovers': generation + 1, 'reused': False, 'assigned': True,
                    'by': by, 'rebuilt_bindings': rebuilt, 'supervisor_exit': exited,
                    'handover_type': 'isolated_review' if review else 'driver',
                    'author_session_id': author, 'author_source': author_source,
                    'stage': self.CONSOLE_STAGE_LABELS.get(self._console_stage_of(data)),
                    'pending_tasks': [{'task_id': item['id'], 'phase': item['phase'], 'state': item['state']}
                                      for item in data.get('tasks') or [] if item.get('state') in ACTIVE_TASKS],
                    'watching': self._watch_view(data),
                    'waiting': self._waiting_view(data, row, None, db=db)}

    @staticmethod
    def _read_origin_recovery_record(origin):
        """读取本机插件的单一原开工会话记录；路径不来自恢复请求的参数。"""
        if not isinstance(origin, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,120}', origin) is None:
            return None
        spool = (Path(__file__).resolve().parents[2] / 'temp').resolve()
        info = spool / f'drama-pipeline-recovery-{origin}.json'
        try:
            if info.is_symlink() or info.resolve().parent != spool:
                return None
            with info.open('rb') as file:
                raw = file.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                return None
            return json.loads(raw)
        except (OSError, ValueError, RecursionError):
            return None

    def _original_harness_root(self, row, data):
        """核对实际原轮次和原开工会话，不把后任司机的临时负责关系当作原归属。"""
        origin = data.get('conversation')
        recovery = self._read_origin_recovery_record(origin)
        if not isinstance(recovery, dict) or recovery.get('conversation') != origin:
            return None
        entries = recovery.get('watchers')
        if not isinstance(entries, list):
            return None
        roots = set()
        for entry in entries:
            if (not isinstance(entry, dict) or entry.get('run_id') != row.id
                    or entry.get('conversation') != origin or entry.get('parent_session') != origin):
                continue
            root = optional_id(entry.get('root_session'))
            responsible = entry.get('responsible')
            responsible = responsible if isinstance(responsible, dict) else {}
            # 老记录的 responsible 是可变的、可能只剩错绑的 dispatcher；
            # 已保存的原会话父子归属不因换司机而失效。明确矛盾的根记录则不采用。
            if (root and entry.get('accepted_at')
                    and responsible.get('root_session') in (None, root)
                    and responsible.get('parent_session') in (None, origin)):
                roots.add(root)
        return next(iter(roots)) if len(roots) == 1 else None

    def orphan_takeover(self, run_id, conversation, payload):
        """已核实的原派工树根本人从旧轮主动接管，不需当前错绑会话先批准。"""
        if payload.get('handover_id'):
            raise DramaError('INVALID_ARGUMENT', '主动接管孤儿轮次不能同时确认交接授权')
        preview = payload.get('preview_only') is True
        project_id = optional_id(payload.get('project_id'))
        reason = optional_id(payload.get('reason'))
        if not preview and (not project_id or not reason):
            raise DramaError('INVALID_ARGUMENT', '正式主动接管须指定预览核对过的所属项目、原轮次和原因')
        if (not conversation or self._dispatcher_id(payload) != conversation
                or payload.get('delegate_capable') is not True):
            raise DramaError('SCOPE_MISMATCH', '主动接管必须由有派工资格的新司机本人发起', 403)
        self._assert_handover_target(payload, conversation)
        with self.lock, self.database.transaction() as db:
            if project_id and short_ids.is_valid(project_id):
                project_ref = self._lookup_code(db, project_id)
                if project_ref is not None and project_ref.get('kind') != 'project':
                    raise self._recovery_run_missing()
                if project_ref is not None:
                    project_id = project_ref['target_id']
            run_ref = self._lookup_code(db, run_id)
            if run_ref is not None and run_ref.get('kind') != 'run':
                raise DramaError('INVALID_ARGUMENT', '主动接管请填写原轮次编号，不是任务或资料编号')
            found = self._locate_run(db, run_id, {'run_id': run_id})
            if found is None or (project_id and found.parent != project_id):
                raise self._recovery_run_missing()
            row = db.scalar(select(Entity).where(Entity.id == found.id).with_for_update()
                            .execution_options(populate_existing=True))
            if row is None or not row.parent or (project_id and row.parent != project_id):
                raise self._recovery_run_missing()
            data = deepcopy(row.data)
            if self._original_harness_root(row, data) != conversation:
                if not project_id:
                    raise self._recovery_run_missing('未找到当前主会话有权预览主动接管的轮次')
                raise DramaError('SCOPE_MISMATCH', '未核实此会话是该轮原派工树根，不能主动接管', 403,
                                 extra={'reason_code': 'ORPHAN_RECOVERY_ROOT_UNVERIFIED',
                                        'next_action': '请回原派工主会话主动接管；若主会话已丢失或缺归属记录，由管理员恢复授权。'})
            if row.status not in ('running', 'paused'):
                raise DramaError('CONFLICT', '已结束的轮次不能主动接管', 409)
            self._assert_dispatch_acceptor(db, row, data, conversation)
            owner = data.get('dispatch_owner') or {}
            current = self._current_dispatcher(data, data['conversation'])
            generation = int(owner.get('takeovers') or 0)
            if current == conversation:
                return {'run_id': row.id, 'project_id': row.parent, 'dispatcher': current, 'status': row.status,
                        'takeovers': generation, 'reused': True, 'assigned': True}
            watch = self._current_watch(data)
            last_seen = (watch or {}).get('last_seen_at') or (watch or {}).get('at')
            if watch and (not isinstance(last_seen, (int, float))
                          or int(time.time()) - last_seen < SUPERVISOR_STALE_SECONDS):
                raise DramaError('CONFLICT', '本轮还有有效监督，不能当作孤儿接管', 409,
                                 extra={'reason_code': 'ORPHAN_SUPERVISOR_ACTIVE',
                                        'next_action': '请由当前负责人正常转交，或先核实实际停止状态。'})
            if preview:
                return {'run_id': row.id, 'project_id': row.parent, 'dispatcher': current, 'takeovers': generation,
                        'status': 'orphan_probe', 'preview': True, 'assigned': False}
            evidence = payload.get('owner_probe')
            if (not isinstance(evidence, dict) or evidence.get('agent_id') != current
                    or payload.get('expected_takeover_generation') != generation):
                raise DramaError('CONFLICT', '核对期间负责人或接管代次已变化，未换人', 409,
                                 extra={'reason_code': 'ORPHAN_OWNER_CHANGED',
                                        'next_action': '请在当前主会话重新发起，核对最新负责人。'})
            if (evidence.get('state') != 'not_found'
                    or evidence.get('live_registry') is not True
                    or evidence.get('persistent_tree') is not True
                    or evidence.get('session_query') is not True):
                raise DramaError('CONFLICT', '尚未证实旧负责人不存在，不能自动接管', 409,
                                 extra={'reason_code': 'ORPHAN_LIVENESS_UNVERIFIED',
                                        'next_action': '请先核实宿主会话或由管理员恢复授权；原负责人未变。'})
            data['dispatch_owner'] = self._dispatcher_record(owner, conversation, current)
            data['dispatch_owner']['by'] = conversation
            data['dispatch_owner']['history'][-1].update(
                by=conversation, reason=reason, authority='original_harness_root', owner_probe='not_found')
            rebuilt = self._reset_taken_over_tasks(data, reason='orphan_takeover', by=conversation)
            exited = self._handover_supervision(data, row, new_dispatcher=conversation, by=conversation,
                                                 source='orphan_takeover', db=db)
            self._dispatch_event(data, None, payload, event='takeover', result='dispatched', persist=True,
                                 channel=delivery_channel(payload), db=db, row=row,
                                 extra={'from': current, 'to': conversation, 'by': conversation,
                                        'authority': 'original_harness_root', 'reason': reason,
                                        'owner_probe': 'not_found', 'rebuilt_bindings': rebuilt})
            status = self._handover_resume_if_safe(db, row, data, by=conversation, reason='orphan_takeover')
            self.database.change(row, data, status=status)
            self._review_queue(db)
            self._notify_after_commit(db, row.id)
            return {'run_id': row.id, 'dispatcher': conversation, 'status': row.status,
                    'takeovers': generation + 1, 'assigned': True, 'reused': False,
                    'previous_dispatcher': current, 'authority': 'original_harness_root',
                    'rebuilt_bindings': rebuilt, 'supervisor_exit': exited,
                    'watching': self._watch_view(data),
                    'next_action': '已按原轮次主动接管；保留原回执和人工暂停。'}

    def takeover(self, run_id, conversation, payload):
        """把轮次推进权交给同一主对话下获授权的调度者；重复接管返回现有结果。"""
        if payload.get('preview_only') is True:
            raise DramaError('INVALID_ARGUMENT', '普通接管不接受预览参数，本次未换人',
                             extra={'reason_code': 'TAKEOVER_PREVIEW_WRONG_ACTION',
                                    'next_action': '错绑或失联时请由原派工主会话用专用主动接管预览；正常交接预览请用 transfer。'})
        if payload.get('handover_id'):
            return self._accept_dispatch_handover(run_id, conversation, payload)
        agent_id = self._dispatcher_id(payload)
        if agent_id is None:
            raise DramaError('INVALID_ARGUMENT', '接管须说明新的调度者身份', field='dispatcher')
        requested_by = self._dispatcher_id({'dispatcher': payload.get('requested_by')}) or conversation
        result = None
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            if row.status not in ('running', 'paused'):
                raise DramaError('CONFLICT', '只能接管未完成的轮次', 409)
            data = deepcopy(row.data)
            record = data.get('dispatch_owner') or {}
            if conversation not in (data['conversation'], record.get('agent_id')):
                raise DramaError('SCOPE_MISMATCH', '仅调度会话可转交调度权', 403)
            current = self._current_dispatcher(data, data['conversation'])
            if agent_id == current:
                return {'run_id': row.id, 'dispatcher': current, 'reused': True,
                        'takeovers': int(record.get('takeovers') or 0), 'status': row.status}
            # 授权范围：主对话可分配，当前调度者只能交回主对话；其他同级成员不能自行接管。
            if requested_by != conversation:
                raise DramaError('SCOPE_MISMATCH', '该轮次未分配给当前成员，不能接管', 403)
            if conversation != data['conversation'] and agent_id != data['conversation']:
                raise DramaError('SCOPE_MISMATCH', '仅原开工对话可分配其他调度者；当前调度者可以交回原开工对话', 403)
            self._assert_dispatch_acceptor(db, row, data, agent_id)
            if agent_id != conversation:
                self._assert_handover_target(payload, agent_id)
                return self._prepare_dispatch_handover(db, row, data, agent_id, requested_by, 'takeover', payload)
            data['dispatch_owner'] = self._dispatcher_record(record, agent_id, requested_by)
            # 先清旧任务绑定，再产生接管通知；新司机收到的首帧不可携带旧执行权。
            rebuilt = (self._reset_taken_over_tasks(data, reason='takeover', by=requested_by)
                       if row.status in ('running', 'paused') else [])
            exited = self._handover_supervision(
                data, row, new_dispatcher=agent_id, by=requested_by,
                source='takeover', db=db)
            self._dispatch_event(
                data, None, payload, event='takeover', result='takeovers',
                persist=True, channel=delivery_channel(payload), db=db, row=row,
                extra={'dispatcher': agent_id, 'by': requested_by,
                       'takeovers': data['dispatch_owner']['takeovers'],
                       'rebuilt_bindings': rebuilt})
            status = self._handover_resume_if_safe(db, row, data, by=requested_by, reason='takeover')
            self.database.change(row, data, status=status)
            self._review_queue(db)
            result = {'run_id': row.id, 'dispatcher': agent_id, 'reused': False,
                      'takeovers': data['dispatch_owner']['takeovers'], 'status': row.status,
                      'by': requested_by, 'at': data['dispatch_owner']['at'],
                      'rebuilt_bindings': rebuilt,
                      'supervisor_exit': exited,
                      'watching': self._watch_view(data),
                      'waiting': self._waiting_view(data, row, None, db=db)}
            self._notify_after_commit(db, row.id)
        with self.lock:
            # 用解析后的内部轮次编号唤醒：调用方可能传任务短码或轮次短码。
            self._notify(row.id)
        return result

    def _review_request_for_run(self, db, run_id):
        return db.scalar(select(Entity).where(
            Entity.kind == REVIEW_REQUEST_KIND,
            Entity.data['run_id'].as_string() == run_id))

    @staticmethod
    def _review_author(db, row, request):
        """核对实际作者：优先取交接时登记的原作者，其次取工作流作者，再沿稿件交付轮追查。"""
        request = request or {}
        if nonempty_text(request.get('author_session_id')):
            return request['author_session_id'], 'handoff'
        data = (row.data if row is not None else {}) or {}
        received = [task for task in data.get('tasks') or []
                    if task.get('phase') in ('production', 'design', 'world')
                    and task.get('receipt')]
        if received:
            receipt = received[-1]['receipt']
            author = receipt.get('submitted_by') or receipt.get('agent') or received[-1].get('agent')
            if nonempty_text(author):
                return author, 'receipt'
        saved = optional_id(data.get('review_handover_author'))
        if saved:
            return saved, 'handoff'
        agent = (data.get('agents') or {}).get('production')
        if nonempty_text(agent):
            return agent, 'workflow'
        target = db.get(Entity, request.get('target_id')) if request.get('target_id') else None
        pipeline_id = (target.data or {}).get('pipeline_run_id') if target is not None else None
        pipeline = db.get(Entity, pipeline_id) if pipeline_id else None
        if pipeline is not None:
            agent = (pipeline.data.get('agents') or {}).get('production')
            if nonempty_text(agent):
                return agent, 'pipeline'
        return None, None

    def transfer_review(self, run_id, conversation, payload):
        """独立审核交接或换司机：核对作者、对话、修订与派工资格；缺依据时给原负责人继续入口。

        写剧本、导演设计、转分镜和写提示词走独立审核交接，保留原作者、修订和审核隔离；
        素材规划、生图备图、物理世界整理的轮次也可换调度者，重置未收任务的执行权，
        不更改原有正式回执。两种交接都在轮次里留痕，供后续恢复和核对。
        """
        preview_only = bool(payload.get('preview_only'))
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            data = deepcopy(row.data)
            if row.status not in ('running', 'paused'):
                raise DramaError('CONFLICT', '只能转交未完成的轮次', 409)
            tasks = [task for task in data.get('tasks') or [] if task.get('phase') in REVIEW_PHASES]
            stage = self._console_stage_of(data)
            isolated_review = bool(tasks)
            if not isolated_review and stage not in HANDOVER_EXTRA_STAGES:
                raise DramaError('INVALID_ARGUMENT', '该轮次没有可交接的独立审核任务，也不在可换司机的阶段')
            request_row = self._review_request_for_run(db, row.id)
            request = request_row.data if request_row is not None else (data.get('request') or {})
            author, author_source = self._review_author(db, row, request)
            supplied_author = payload.get('author_session_id')
            supplied_author = supplied_author.strip() if isinstance(supplied_author, str) else None
            missing, kinds = [], []
            author_required = isolated_review or (author is not None) or supplied_author is not None
            if author_required and author is None:
                missing.append('缺少原作者关联：平台无法确认实际创作该稿的子会话')
                kinds.append('author_link')
            elif supplied_author and supplied_author != author:
                missing.append('交接填写的原作者与实际创作该稿的子会话不符')
                kinds.append('author_link')
            revision = request.get('revision') if request else None
            expected = payload.get('expected_revision')
            if expected is not None and expected != revision:
                missing.append('稿件已换版：交接记录的修订 %s 与当前交接的修订 %s 不一致' % (revision, expected))
                kinds.append('revision')
            requested_by = self._dispatcher_id({'dispatcher': payload.get('requested_by')}) or conversation
            current = self._current_dispatcher(data, data['conversation'])
            if conversation not in (data['conversation'], current) or requested_by != conversation:
                missing.append('缺少派工权限：当前成员未获分配该轮次，不能发起交接')
                kinds.append('dispatch_permission')
            target_owner = self._dispatcher_id({'dispatcher': payload.get('dispatcher')})
            if isolated_review and target_owner is not None and author is not None and target_owner == author:
                raise DramaError('SCOPE_MISMATCH', '作者不能给自己做独立审核，也不能接管审核轮次', 403,
                                 extra={'reason_code': 'REVIEW_AUTHOR_CONFLICT',
                                        'next_action': '交接更换整轮负责人，不是更换审核员。未派工请由当前调度方按原轮次恢复监督，派给独立审核员；确需交接请指定有派工资格的非作者。'})
            result = {'run_id': row.id, 'review_request_id': request_row.id if request_row is not None else None,
                      'review_request_code': None,
                      'author_session_id': author, 'author_source': author_source,
                      'revision': revision, 'dispatcher': current, 'reused': False,
                      'handover_type': 'isolated_review' if isolated_review else 'driver',
                      'stage': self.CONSOLE_STAGE_LABELS.get(stage, stage) if stage else None}
            if request_row is not None and self.short_ids is not None:
                result['review_request_code'] = self.short_ids.code_for(
                    db, 'handoff', request_row.id, scope=row.parent)
            if missing:
                return {**result, 'status': 'waiting', 'missing': missing, 'missing_kinds': kinds,
                        'continue': self._continue_entry(row)}
            if target_owner is None:
                raise DramaError('INVALID_ARGUMENT', '交接须说明接手的调度者身份', field='dispatcher')
            if target_owner == current:
                return {**result, 'status': row.status, 'dispatcher': current, 'reused': True,
                        'next_action': '接手人与当前负责人相同，未换人、未派工。需继续时由当前负责人按原轮次恢复监督。'}
            self._assert_dispatch_acceptor(db, row, data, target_owner)
            if target_owner != conversation:
                self._assert_handover_target(payload, target_owner)
            if preview_only:
                return {**result, 'status': 'ready', 'preview': True, 'dispatcher': target_owner,
                        'missing': [], 'missing_kinds': []}
            if target_owner != conversation:
                pending = self._prepare_dispatch_handover(
                    db, row, data, target_owner, requested_by, 'handover', payload)
                return {**result, **pending, 'missing': [], 'missing_kinds': []}
            data['dispatch_owner'] = self._dispatcher_record(data.get('dispatch_owner'), target_owner, requested_by)
            if isolated_review and author:
                data['review_handover_author'] = author
            rebuilt = self._reset_taken_over_tasks(data, reason='handover', by=requested_by)
            exited = self._handover_supervision(
                data, row, new_dispatcher=target_owner, by=requested_by,
                source='handover', db=db)
            self._dispatch_event(
                data, None, payload, event='handover', result='dispatched', persist=True,
                channel=delivery_channel(payload), db=db, row=row,
                extra={'from': current, 'to': target_owner, 'by': requested_by,
                       'handover_type': result['handover_type'], 'rebuilt_bindings': rebuilt})
            # 换司机留痕：记录阶段、前后调度者、未收稿任务和审核隔离情况；不改已收稿任务和回执。
            pending = [{'task_id': task.get('id'), 'phase': task.get('phase'), 'state': task.get('state')}
                       for task in data.get('tasks') or [] if task.get('state') in ACTIVE_TASKS]
            handovers = data.get('stage_handovers') if isinstance(data.get('stage_handovers'), list) else []
            handovers.append({'stage': stage, 'handover_type': result['handover_type'],
                              'from': current, 'to': target_owner, 'by': requested_by,
                              'at': int(time.time()), 'reason': str(payload.get('reason') or '')[:200],
                              'pending_tasks': pending,
                              'isolated_review_preserved': isolated_review,
                              'received_tasks_unchanged': [task.get('id') for task in data.get('tasks') or []
                                                           if task.get('state') == 'received']})
            data['stage_handovers'] = handovers[-20:]
            if request_row is not None:
                handoff = deepcopy(request_row.data)
                handoff.update(author_session_id=author, conversation=handoff.get('conversation') or conversation,
                               assigned_owner=target_owner, assigned_at=int(time.time()), assigned_by=requested_by)
                self.database.change(request_row, handoff)
            status = self._handover_resume_if_safe(db, row, data, by=requested_by, reason='handover')
            self.database.change(row, data, status=status)
            self._review_queue(db)
            result.update({'status': row.status, 'dispatcher': target_owner,
                           'takeovers': data['dispatch_owner']['takeovers'], 'by': requested_by,
                           'at': data['dispatch_owner']['at'], 'missing': [], 'missing_kinds': [],
                           'pending_tasks': pending, 'rebuilt_bindings': rebuilt,
                           'supervisor_exit': exited,
                           'watching': self._watch_view(data),
                           'waiting': self._waiting_view(data, row, None, db=db),
                           'continue': None})
            self._notify_after_commit(db, row.id)
        with self.lock:
            # 用解析后的内部轮次编号唤醒：调用方可能传任务短码或轮次短码。
            self._notify(row.id)
        return result

    def _recheck_scope(self, db, row):
        """纠正上游结论后，按实际采用关系列出需要复查的下游轮次；只报告，不重开已放行轮次。"""
        stage = self._console_stage_of(row.data)
        if stage is None:
            return []
        linked = set(self._console_outputs(row))
        adopted = (row.data or {}).get('adopted') or {}
        if adopted.get('document_id'):
            linked.add((adopted['document_id'], adopted.get('revision')))
        conversation = (row.data or {}).get('conversation')
        episode_id = ((row.data or {}).get('request') or {}).get('episode_id')
        found = []
        for item in self._console_runs(db, row.parent, conversation):
            if item.id == row.id or item.status in ('deleted', 'abandoned'):
                continue
            other = self._console_stage_of(item.data)
            if other is None or self.CONSOLE_STAGE_ORDER.get(other, 99) <= self.CONSOLE_STAGE_ORDER.get(stage, 99):
                continue
            if episode_id and (item.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            inputs = item.data.get('inputs') or {}
            used = [item.data.get('adopted'), item.data.get('adopted_script'),
                    inputs.get('world_adopted'), inputs.get('image_plan_adopted')]
            refs = {(ref.get('document_id'), ref.get('revision')) for ref in used if isinstance(ref, dict)}
            if not refs.intersection(linked):
                continue
            found.append({'run_id': item.id, 'stage': self.CONSOLE_STAGE_LABELS.get(other, other),
                          'status': self.CONSOLE_STATUS_LABELS.get(item.status, item.status),
                          'reason': '依赖本次纠正涉及的采用稿或产物'})
        return found

    def correct_receipt(self, run_id, conversation, payload):
        """标记已生效审核回执的失效范围并回到同轮补交；不改写历史回执、不重开新审核轮次。"""
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            self._check_dispatcher(row.data, conversation, payload, action='纠正回执')
            data = deepcopy(row.data)
            task = self._task(data, payload.get('task_id'), db)
            if task['phase'] not in REVIEW_PHASES:
                raise DramaError('INVALID_ARGUMENT', '只有独立审核结论可以纠正')
            pending = task.get('correction_pending')
            reason = str(payload.get('reason') or '').strip()
            if not reason:
                raise DramaError('INVALID_ARGUMENT', '请说明纠正依据，用于留痕')
            if pending:
                existing = next((item for item in task.get('corrections') or [] if item['id'] == pending), None)
                expected_pending = (str(payload.get('expected_receipt_id') or '').strip()
                                    or (task.get('receipt') or {}).get('receipt_id'))
                if (existing and existing.get('expected_receipt_id') == expected_pending
                        and existing.get('reason') == reason):
                    return {'run_id': row.id, 'task_id': task['id'], 'correction': existing,
                            'reused': True, 'status': task['state'], 'counted_as_verdict': False}
                raise DramaError('CONFLICT', '已登记纠正，等待原审核员在本轮次补交', 409)
            if task['state'] != 'received' or not task.get('receipt'):
                raise DramaError('CONFLICT', '该审核任务还没有已生效的回执，无需纠正', 409)
            invalid_kind = str(payload.get('invalid_kind') or '').strip()
            if invalid_kind not in REVIEW_CORRECTION_KINDS:
                raise DramaError('INVALID_ARGUMENT', '请选择失效原因：占位、试交或缺料',
                                 allowed_values=list(REVIEW_CORRECTION_KINDS))
            old_receipt = task['receipt']
            expected = str(payload.get('expected_receipt_id') or '').strip() or old_receipt.get('receipt_id')
            if expected != old_receipt.get('receipt_id'):
                raise DramaError('CONFLICT', '历史请求已被新结果替代，请按当前回执重新发起纠正', 409,
                                 extra={'current_receipt_id': old_receipt.get('receipt_id')})
            numbers = task['clause'].get('numbers') or [task['clause']['number']]
            scope = payload.get('invalid_scope')
            if isinstance(scope, dict) and isinstance(scope.get('clauses'), list) and scope['clauses']:
                clauses = [str(item) for item in scope['clauses']]
            elif scope in (None, 'whole', 'all'):
                clauses = list(numbers)
            else:
                raise DramaError('INVALID_ARGUMENT', '失效范围须写条款编号清单或整份')
            if not set(clauses).issubset(set(numbers)):
                raise DramaError('INVALID_ARGUMENT', '失效条款不在本审核任务的范围内')
            upstream_changed = payload.get('upstream_changed') is True
            detected_kinds = review_correction_kinds(task.get('result') or {})
            record = {'id': uuid4().hex, 'at': int(time.time()), 'by': conversation,
                      'invalid_kind': invalid_kind,
                      'invalid_kind_label': REVIEW_CORRECTION_LABELS[invalid_kind],
                      'invalid_scope': {'clauses': clauses}, 'reason': reason,
                      'expected_receipt_id': expected, 'old_receipt': deepcopy(old_receipt),
                      'old_result_digest': task.get('fingerprint'),
                      'detected_kinds': detected_kinds,
                      'detected_mismatch': invalid_kind not in detected_kinds,
                      'detected': review_evidence_issues(task.get('result') or {}),
                      'upstream_changed': upstream_changed,
                      'downstream_recheck': self._recheck_scope(db, row) if upstream_changed else [],
                      'new_receipt_id': None}
            task.setdefault('receipt_history', []).append(deepcopy(old_receipt))
            task.setdefault('corrections', []).append(record)
            task['correction_pending'] = record['id']
            task.pop('error', None)
            # 保留原轮次和原审核员：任务回到执行中，由同一审核员补交，不新建审核轮次。
            task['state'] = 'running'
            data.setdefault('corrections', []).append(
                {'id': record['id'], 'task_id': task['id'], 'phase': task['phase'],
                 'invalid_kind': invalid_kind, 'clauses': clauses, 'at': record['at'],
                 'downstream_recheck': record['downstream_recheck']})
            self.database.change(row, data)
        with self.lock:
            # 用解析后的内部轮次编号唤醒：调用方可能传任务短码或轮次短码。
            self._notify(row.id)
        return {'run_id': row.id, 'task_id': task['id'],
                'correction': record, 'reused': False, 'status': 'running',
                'counted_as_verdict': False,
                'note': '旧回执已留痕，原审核员在本轮次补交新结论；下游复查范围只报告，不自动重开已放行轮次'}

    def wait_material(self, run_id, conversation, payload):
        """把缺料登记为审核任务的等待原因，不计入通过、有问题或不适用。"""
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True, payload=payload)
            self._check_dispatcher(row.data, conversation, payload, action='登记缺料')
            data = deepcopy(row.data)
            task = self._task(data, payload.get('task_id'), db)
            if task['phase'] not in REVIEW_PHASES:
                raise DramaError('INVALID_ARGUMENT', '只有独立审核任务可以登记缺料等待')
            if task['state'] not in ACTIVE_TASKS:
                raise DramaError('CONFLICT', '该审核任务已收稿或已结束，不能登记缺料等待', 409)
            missing = payload.get('missing')
            if not isinstance(missing, list) or not missing:
                raise DramaError('INVALID_ARGUMENT', '请列出缺少的稿件或资料')
            missing = [str(item).strip()[:200] for item in missing if str(item).strip()][:20]
            if not missing:
                raise DramaError('INVALID_ARGUMENT', '请列出缺少的稿件或资料')
            numbers = task['clause'].get('numbers') or [task['clause']['number']]
            clauses = payload.get('clauses')
            if clauses is None:
                clauses = list(numbers)
            elif not isinstance(clauses, list) or not clauses:
                raise DramaError('INVALID_ARGUMENT', '受影响条款须写条款编号清单')
            clauses = [str(item) for item in clauses]
            if not set(clauses).issubset(set(numbers)):
                raise DramaError('INVALID_ARGUMENT', '受影响条款不在本审核任务的范围内')
            entry = {'missing': missing, 'clauses': clauses, 'at': int(time.time()),
                     'by': conversation, 'reason': str(payload.get('reason') or '').strip()[:500]}
            task['waiting_material'] = entry
            data['waiting_material'] = {'task_id': task['id'], 'phase': task['phase'], **entry}
            self.database.change(row, data)
        with self.lock:
            # 用解析后的内部轮次编号唤醒：调用方可能传任务短码或轮次短码。
            self._notify(row.id)
        return {'run_id': row.id, 'task_id': task['id'], 'state': task['state'],
                'waiting_material': entry, 'counted_as_verdict': False,
                'note': '缺料只作为任务等待原因；补齐后由原审核员在本轮次补交，不另计轮次'}

    # ------------------------------------------------------------ 研发验收记录
    @staticmethod
    def _acceptance_view(row):
        data = row.data or {}
        return {'acceptance_id': row.id, 'project_id': row.parent, 'status': row.status,
                'line': data.get('line'), 'episodes': data.get('episodes') or [],
                'stages': data.get('stages') or [], 'promoter': data.get('promoter'),
                'acceptor': data.get('acceptor'), 'scope': data.get('scope'),
                'started_at': data.get('started_at'),
                'plugin_version': data.get('plugin_version'),
                'service_version': data.get('service_version'),
                'rounds': data.get('rounds') or [],
                'result': data.get('result'),
                'result_label': ACCEPTANCE_RESULT_LABELS.get(data.get('result')),
                'reasons': data.get('reasons') or [], 'unverified': data.get('unverified') or [],
                'finished_at': data.get('finished_at'), 'conversation': data.get('conversation')}

    @staticmethod
    def _acceptance_text(payload, key, limit, required=True):
        value = payload.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip():
            raise DramaError('INVALID_ARGUMENT', '请填写' + {'promoter': '推进人', 'acceptor': '验收人',
                             'line': '实测线路', 'scope': '验收范围'}.get(key, key))
        value = value.strip()
        if len(value) > limit:
            raise DramaError('INVALID_ARGUMENT', '字段过长', field=key)
        return value

    def acceptance(self, action, payload):
        """研发验收记录：与生产审核回执分开登记，收尾必须显式给出核验结果。"""
        conversation = str(payload.get('conversation') or '').strip()
        if not conversation or len(conversation) > 128:
            raise DramaError('INVALID_ARGUMENT', '请在 Harness 对话中维护研发验收记录')
        if action == 'start':
            return self._acceptance_start(conversation, payload)
        if action == 'finish':
            return self._acceptance_finish(conversation, payload)
        if action in ('list', 'detail'):
            return self._acceptance_list(conversation, payload, detail=action == 'detail')
        raise DramaError('INVALID_ARGUMENT', '研发验收动作只能是 start、finish、list 或 detail')

    def _acceptance_start(self, conversation, payload):
        with self.lock, self.database.transaction() as db:
            project = self.mcp._project(db, payload.get('project_id'))
            promoter = self._acceptance_text(payload, 'promoter', 60)
            acceptor = self._acceptance_text(payload, 'acceptor', 60)
            line = self._acceptance_text(payload, 'line', 120)
            scope = self._acceptance_text(payload, 'scope', 500, required=False) \
                or '按本线路目标阶段核对放行回执、项目稿件与采用修订'
            episodes = payload.get('episodes') or []
            if not isinstance(episodes, list) or any(not isinstance(item, int) or item < 1 for item in episodes):
                raise DramaError('INVALID_ARGUMENT', '验收集数须填写集号清单')
            stages = payload.get('stages') or []
            if not isinstance(stages, list) or any(item not in self.CONSOLE_STAGE_LABELS for item in stages):
                raise DramaError('INVALID_ARGUMENT', '验收阶段须取自工作流已有阶段',
                                 allowed_values=list(self.CONSOLE_STAGE_LABELS))
            data = {'conversation': conversation, 'line': line, 'episodes': sorted(set(episodes)),
                    'stages': list(stages), 'promoter': promoter, 'acceptor': acceptor, 'scope': scope,
                    'started_at': int(time.time()), 'plugin_version': self._acceptance_version(payload, 'plugin_version'),
                    'service_version': self._acceptance_version(payload, 'service_version'),
                    'rounds': [], 'result': None, 'reasons': [], 'unverified': []}
            row = self.database.add(db, ACCEPTANCE_KIND, data, status='running', parent=project.id)
            return self._acceptance_view(row)

    @staticmethod
    def _acceptance_version(payload, key):
        value = payload.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or len(value.strip()) > 120:
            raise DramaError('INVALID_ARGUMENT', '版本号不合法', field=key)
        return value.strip()

    def _acceptance_finish(self, conversation, payload):
        with self.lock, self.database.transaction() as db:
            acceptance_id = payload.get('acceptance_id')
            row = db.get(Entity, acceptance_id) if isinstance(acceptance_id, str) else None
            if row is None or row.kind != ACCEPTANCE_KIND:
                raise DramaError('NOT_FOUND', '研发验收记录不存在', 404)
            if (row.data or {}).get('conversation') != conversation:
                raise DramaError('SCOPE_MISMATCH', '该验收记录属于其他 Harness 对话', 403)
            result = str(payload.get('result') or '').strip()
            if result not in ACCEPTANCE_RESULTS:
                raise DramaError('INVALID_ARGUMENT',
                                 '收尾须明确填写核验结果：通过、未通过或无法验证；任务结束不能自动判通过',
                                 allowed_values=list(ACCEPTANCE_RESULTS))
            reasons = payload.get('reasons')
            if reasons is None:
                reasons = []
            if not isinstance(reasons, list) or any(not isinstance(item, str) for item in reasons):
                raise DramaError('INVALID_ARGUMENT', '核验原因须是文字清单')
            reasons = [item.strip() for item in reasons if item.strip()]
            if result in ('fail', 'unverifiable') and not reasons:
                raise DramaError('INVALID_ARGUMENT', '未通过或无法验证须写明具体原因')
            unverified = payload.get('unverified') or []
            if not isinstance(unverified, list) or any(not isinstance(item, str) for item in unverified):
                raise DramaError('INVALID_ARGUMENT', '未验证项须是文字清单')
            unverified = [item.strip() for item in unverified if item.strip()]
            rounds = payload.get('rounds') or []
            rounds = self._acceptance_rounds(db, row, rounds, result)
            plugin_version = self._acceptance_version(payload, 'plugin_version') \
                or (row.data or {}).get('plugin_version')
            service_version = self._acceptance_version(payload, 'service_version') \
                or (row.data or {}).get('service_version')
            if result == 'pass' and (not plugin_version or not service_version):
                raise DramaError('INVALID_ARGUMENT',
                                 '判定通过须关联实际插件版本与服务版本；未核对版本只能记无法验证')
            fingerprint = digest({'result': result, 'reasons': reasons, 'unverified': unverified,
                                  'rounds': rounds, 'plugin_version': plugin_version,
                                  'service_version': service_version})
            data = deepcopy(row.data)
            if row.status == 'finished':
                if data.get('finish_fingerprint') == fingerprint:
                    return {**self._acceptance_view(row), 'reused': True}
                raise DramaError('CONFLICT', '该验收记录已收尾，不能覆盖已登记结果', 409)
            data.update({'rounds': rounds, 'result': result, 'reasons': reasons,
                         'unverified': unverified, 'plugin_version': plugin_version,
                         'service_version': service_version, 'finished_at': int(time.time()),
                         'finish_fingerprint': fingerprint})
            self.database.change(row, data, 'finished')
            return {**self._acceptance_view(row), 'reused': False}

    def _acceptance_rounds(self, db, row, rounds, result):
        """核对收尾关联的轮次、回执和采用修订确实存在于平台记录。"""
        if not isinstance(rounds, list):
            raise DramaError('INVALID_ARGUMENT', '收尾须列出本次实测的轮次清单')
        if result == 'pass' and not rounds:
            raise DramaError('INVALID_ARGUMENT', '判定通过至少关联一个实际轮次和回执')
        checked = []
        for item in rounds:
            if not isinstance(item, dict) or not isinstance(item.get('run_id'), str):
                raise DramaError('INVALID_ARGUMENT', '轮次清单每项须填写 run_id')
            run = db.get(Entity, item['run_id'])
            if run is None or run.kind != RUN_KIND or run.parent != row.parent:
                raise DramaError('INVALID_ARGUMENT', '轮次不存在或不属于本验收项目', field='rounds')
            receipt_ids = item.get('receipt_ids') or []
            if not isinstance(receipt_ids, list) or any(not isinstance(value, str) for value in receipt_ids):
                raise DramaError('INVALID_ARGUMENT', '回执编号须是文字清单', field='rounds')
            known = {(task.get('receipt') or {}).get('receipt_id')
                     for task in (run.data or {}).get('tasks') or [] if task.get('receipt')}
            unknown = [value for value in receipt_ids if value not in known]
            if unknown:
                raise DramaError('INVALID_ARGUMENT', '回执不在该轮次记录中：' + '、'.join(unknown),
                                 field='rounds')
            adopted = (run.data or {}).get('adopted') or {}
            checked.append({'run_id': run.id, 'episode_id': (run.data.get('request') or {}).get('episode_id'),
                            'stage': (run.data.get('production_stage') or self._console_stage_of(run.data)),
                            'status': run.status, 'receipt_ids': receipt_ids,
                            'adopted_revision': item.get('adopted_revision', adopted.get('revision')),
                            'documents': [value.get('id') for value in ((run.data or {}).get('documents') or {}).values()
                                          if isinstance(value, dict) and value.get('id')]})
        return checked

    def _acceptance_list(self, conversation, payload, *, detail=False):
        project = None
        with self.lock, self.database.transaction() as db:
            project = self.mcp._project(db, payload.get('project_id'))
            rows = [row for row in self.database.list(db, ACCEPTANCE_KIND, project.id)
                    if (row.data or {}).get('conversation') == conversation]
            if detail:
                acceptance_id = payload.get('acceptance_id')
                row = next((item for item in rows if item.id == acceptance_id), None)
                if row is None:
                    raise DramaError('NOT_FOUND', '研发验收记录不存在', 404)
                return {**self._acceptance_view(row), 'runs': self._acceptance_scope_runs(db, row)}
            return [{**self._acceptance_view(row),
                     'result_label': ACCEPTANCE_RESULT_LABELS.get((row.data or {}).get('result'))}
                    for row in sorted(rows, key=lambda item: (item.created, item.id))]

    def _acceptance_scope_runs(self, db, row):
        """列出该验收范围内项目轮次，供收尾时选择实际轮次与回执。"""
        episodes = set((row.data or {}).get('episodes') or [])
        items = []
        for run in self.database.list(db, RUN_KIND, row.parent):
            data = run.data or {}
            no = self._console_episode_no(db, run)
            if episodes and no not in episodes:
                continue
            items.append({'run_id': run.id, 'episode_no': no,
                          'stage': self._console_stage_of(data) or data.get('production_stage'),
                          'status': run.status,
                          'receipt_ids': [(task.get('receipt') or {}).get('receipt_id')
                                          for task in data.get('tasks') or [] if task.get('receipt')]})
        return items

    def _resume_after_rerun(self, db, row, conversation, scope='full'):
        # 等新版的旧任务不再派发。只用已放行的新稿建立接替轮次。
        previous = row.data['waiting_on']
        upstream = self._run(db, previous['run_id'], conversation)
        def waiting(reason):
            return {**self._view(row, db), 'status': 'waiting', 'missing': [reason]}
        if upstream.status != 'released':
            return waiting(self._console_wait_text(db, row))
        docs = upstream.data.get('documents') or {}
        stage = self._console_stage_of(row.data)
        request = dict(row.data['request'])
        request.pop('revision', None)
        run_id = 'drama-pipeline-' + uuid5(NAMESPACE_URL, row.id + ':' + upstream.id).hex
        if stage == 'director' and docs.get('script'):
            request.update(script_document_id=docs['script']['id'], revision=docs['script']['revision'])
            view = self._start_director_run(db, run_id, conversation, request)
        elif stage == 'world' and docs.get('director_design'):
            request.update(director_document_id=docs['director_design']['id'], revision=docs['director_design']['revision'])
            view = self._start_world(db, run_id, conversation, request)
        elif stage == 'storyboard' and docs.get('world'):
            view = self._start_production(db, run_id, conversation, request)
        elif stage == 'image_plan' and docs.get('storyboard'):
            request['storyboard_document_id'] = docs['storyboard']['id']
            view = self._start_production(db, run_id, conversation, request)
        elif stage == 'image_prepare' and docs.get('image_plan'):
            request.update(image_plan_document_id=docs['image_plan']['id'],
                           storyboard_document_id=upstream.data['adopted']['document_id'])
            view = self._start_production(db, run_id, conversation, request)
        else:
            return waiting('新版上游已放行，请从该轮按工作流继续补齐中间采用稿及素材')
        if view.get('status') == 'waiting':
            return view
        replacement = db.get(Entity, run_id)
        replacement_data = {**replacement.data, 'supersedes': {'run_id': row.id,
                              'reason': '等待新版后接续', 'at': int(time.time()), 'by': conversation}}
        if scope == 'current_node':
            # 接替轮次继承本次恢复范围：只恢复当前节点，放行即停，不连带启动下游。
            replacement_data['resume_scope'] = {'scope': 'current_node', 'run_id': run_id,
                                                'task_id': None, 'at': int(time.time()),
                                                'by': conversation, 'downstream_started': False,
                                                'note': '接替轮次沿用只恢复当前节点的范围，放行即停'}
        self.database.change(replacement, replacement_data)
        self.database.change(row, {**row.data, 'continued_in': run_id, 'waiting_on': None,
                                  'superseded_by': {'run_id': run_id}})
        return self._view(replacement, db)

    def _resume_image_preparation(self, db, row, data, conversation, scope='full'):
        request, previous = data['request'], data['inputs']
        waiting = list(data['documents'].get('waiting', []))
        registered = [db.get(Entity, key) for key in data['documents']['image_requests']]
        pending = [item for item in registered if item is not None and item.status == 'pending'
                   and item.data.get('pipeline_route_recheck') and item.data.get('generation_status') not in ACTIVE_IMAGE_JOBS]
        if not waiting and not pending:
            return None
        recheck = {item.data['image_no']: {'id': item.id, 'change': item.data['pipeline_route_recheck']} for item in pending}
        for item in pending:
            old = item.data
            waiting.append({'segment_id': old['segment_ids'][0], 'shot': old.get('shot') or '',
                            'frame': (old.get('frame') or 1) if old.get('shot') else old.get('frame'),
                            'image_no': old['image_no'], 'scope': old['image_no'], 'reason': '参考资料已更新，待回判路线'})
        project = self.mcp._project(db, row.parent)
        episode = self.mcp._episode(db, request['episode_id'])
        plan = self.definition['production'].get('image_prepare')
        if not plan:
            return {**self._view(row, db), 'status': 'waiting', 'missing': ['当前工作流未配置生图备图']}
        try:
            inputs = production_inputs(self.mcp, db, project, episode, 'image_prepare', request, self.definition,
                                       plan, conversation)
        except DramaError as error:
            if error.code != 'PHYSICAL_WORLD_NOT_READY':
                raise
            inputs = {'missing': [error.message]}
        if missing := inputs.get('missing'):
            return {**self._view(row, db), 'status': 'waiting', 'missing': missing}
        if any(inputs[key] != previous[key] for key in ('adopted', 'world_adopted', 'image_plan_adopted')):
            return {**self._view(row, db), 'status': 'waiting', 'missing': ['采用资料已改版，请按当前版本开工']}

        permitted = {segment['id'] for segment in inputs['segments']}
        if all(isinstance(item, dict) and isinstance(item.get('segment_id'), str)
               and item['segment_id'] in permitted for item in waiting):
            pending_segments = {item['segment_id'] for item in waiting}
            inputs['segments'] = [segment for segment in inputs['segments'] if segment['id'] in pending_segments]
            inputs['white_model_captures'] = [capture for capture in inputs['white_model_captures']
                                              if capture['segment_id'] in pending_segments]

        def versions(snapshot):
            assets = {item['id']: (item.get('version'), item.get('media_key'))
                      for item in snapshot.get('available_assets', [])}
            captures = {item['id']: item['image']['media_key'] for item in snapshot.get('white_model_captures', [])}
            return {'assets': assets, 'captures': captures}

        current, old = versions(inputs), versions(previous)
        if (not any(current[kind].items() - old[kind].items() for kind in current)
                and (not recheck or recheck == previous.get('recheck_requests'))):
            return None
        version = digest({'materials': current, 'recheck': recheck})
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{row.id}:materials:{version}").hex}'
        existing = db.get(Entity, run_id)
        if existing:
            self.database.change(row, {**data, 'continued_in': run_id})
            return self._view(existing, db)
        _, registered = prepared_requests(db, row.id, conversation, row.parent, episode.id)
        inputs.update(preparation_ancestors=[*previous.get('preparation_ancestors', []), row.id],
                      prior_image_requests=[item.id for item in registered], pending_preparation=waiting,
                      prior_reused_keyframes=data['documents'].get('reused_keyframes', []), recheck_requests=recheck,
                      registered_images=[{'image_no': item.data['image_no'], 'shot': item.data.get('shot') or '',
                                          'frame': (item.data.get('frame') or 1) if item.data.get('shot') else item.data.get('frame'),
                                          'segment_id': (item.data.get('segment_ids') or [None])[0]}
                                         for item in registered if item.id not in {entry['id'] for entry in recheck.values()}])
        resumed = self._start_production(db, run_id, conversation, request, prepared_inputs=inputs,
                                         author=data['agents']['production'])
        if resumed.get('run_id') == run_id:
            self.database.change(row, {**data, 'continued_in': run_id})
            child = db.get(Entity, run_id)
            if scope == 'current_node' and child is not None:
                # 续接的备图轮次继承本次恢复范围：只恢复当前节点，放行即停，不连带启动下游。
                self.database.change(child, {**child.data, 'resume_scope': {
                    'scope': 'current_node', 'run_id': run_id, 'task_id': None,
                    'at': int(time.time()), 'by': conversation, 'downstream_started': False,
                    'note': '续接的备图轮次沿用只恢复当前节点的范围，放行即停'}})
        return resumed

    def _split_failed_revision(self, data):
        current = next((task for task in data['tasks'] if task['state'] == 'running' and task.get('error')
                        and task['phase'] == 'production_revision'), None)
        if current is None or data.get('production_stage') != 'storyboard':
            return
        start, end = current['scope']['start'], current['scope']['end']
        if end - start <= 2:
            return
        middle = (start + end) // 2
        insertion = data['tasks'].index(current) + 1
        previous_length = len(data['tasks'])
        current['state'] = 'unused'
        self._enqueue(data, 'production_revision', 'production', [{'start': start, 'end': middle},
                                                                  {'start': middle, 'end': end}])
        queued = data['tasks'][previous_length:]
        del data['tasks'][previous_length:]
        data['tasks'][insertion:insertion] = queued

    def _batch_pending_revision(self, data):
        stage = data.get('production_stage')
        if 'world_review' in data['steps'] and self.definition.get('world'):
            author, size = 'world', self.definition['world']['revision_batch_size']
        elif stage in ('script', 'storyboard', 'image_prepare', 'video_prompt'):
            author, size = 'production', self.definition['production'][stage]['revision_batch_size']
        else:
            return False
        if any(task['phase'] == f'{author}_revision' for task in data['tasks']):
            return False
        current = next((task for task in data['tasks'] if task['phase'] == f'{author}_release'
                        and task['state'] in ACTIVE_TASKS), None)
        if current is None or not self._revision_batches(data, author, size):
            return False
        current['state'] = 'unused'
        data['revision_batch_size'] = size
        return True

    def snapshot(self, run_id, conversation):
        with self.lock, self.database.transaction() as db:
            return self._view(self._run(db, run_id, conversation), db)

    def _event_key(self, run_id, conversation):
        """把轮次长号、轮次短码或任务短码统一解析成内部轮次编号；先校验可见性再订阅。"""
        with self.lock, self.database.transaction() as db:
            return self._run(db, run_id, conversation).id

    async def events(self, run_id, conversation):
        """按解析后的内部轮次编号订阅：先做权限与轮次核对，再登记等待；改动提交后统一唤醒。

        调用方传轮次短码或任务短码时，唤醒的是该轮次本身；其他轮次的改动不会唤醒本连接。
        """
        key = await asyncio.to_thread(self._event_key, run_id, conversation)
        wake = asyncio.Event()
        listener = (asyncio.get_running_loop(), wake)
        with self.lock:
            self.subscribers[key].add(listener)
        try:
            while True:
                wake.clear()
                # Read on the initial connection and on committed workflow events only.
                view = await asyncio.to_thread(self.snapshot, key, conversation)
                yield f'data: {json.dumps(view, ensure_ascii=False)}\n\n'
                if view['status'] != 'running':
                    return
                await wake.wait()
        finally:
            with self.lock:
                listeners = self.subscribers.get(key)
                if listeners is not None:
                    listeners.discard(listener)
                    if not listeners:
                        self.subscribers.pop(key, None)

    async def recovery_events(self, conversation, payload):
        """恢复通知通道：先给快照，再按游标补发；只在提交或状态变化时唤醒，不轮询数据库。

        游标失效时重置为当前可见轮次的快照；同一恢复事实由写入方去重，只通知一次。
        """
        payload = payload or {}
        wake = asyncio.Event()
        listener = (asyncio.get_running_loop(), wake)
        with self.lock:
            self.recovery_subscribers.add(listener)
        try:
            first = True
            cursor = payload.get('since')
            while True:
                wake.clear()
                feed = await asyncio.to_thread(self._recovery_feed, conversation, payload,
                                               cursor, with_snapshot=first)
                replay = first or bool(feed.get('reset'))
                if replay:
                    yield 'data: %s\n\n' % json.dumps({
                        'event': 'recovery_snapshot', 'cursor': feed.get('cursor'),
                        'reset': bool(feed.get('reset')), 'runs': feed.get('snapshot') or [],
                        'recipient': feed.get('recipient'), 'target': feed.get('target'),
                        'acked_cursor': feed.get('acked_cursor'),
                        'pending_count': feed.get('pending_count'),
                        'replay_count': len(feed.get('events') or []),
                        'notice_dedupe': 'by_notice_id'},
                        ensure_ascii=False)
                    first = False
                for notice in feed.get('events') or []:
                    if notice.get('notice_id') or notice.get('cursor'):
                        await asyncio.to_thread(
                            self._mark_notices_delivered, conversation, payload,
                            [notice.get('notice_id') or notice.get('cursor')],
                            notice.get('run_id'))
                    frame = {key: notice.get(key) for key in (
                        'event', 'notice_id', 'cursor', 'run_id', 'run_code', 'episode_id',
                        'task_id', 'task_code', 'receipt_id', 'status', 'dispatch_generation',
                        'takeover_generation', 'recovery_state', 'recovery', 'at', 'source',
                        'state', 'paused', 'blocked_by', 'blockers',
                        'auto_resume_allowed', 'eligibility',
                        'next_action', 'trigger', 'supervisor_exit', 'error_code',
                        'retry_count', 'waiting', 'lifecycle', 'supervisor', 'target',
                        'is_target', 'target_task_id', 'recipient', 'audience', 'delivery',
                        'dedupe_key', 'exit_reason', 'exit_reason_label', 'interrupted',
                        'waiting_host', 'reason_code', 'interruption', 'interruption_current') if notice.get(key) is not None}
                    frame['snapshot_replay'] = replay
                    frame['event'] = notice.get('event') or notice.get('kind')
                    yield 'data: %s\n\n' % json.dumps(frame, ensure_ascii=False)
                cursor = feed.get('cursor')
                await wake.wait()
        finally:
            with self.lock:
                self.recovery_subscribers.discard(listener)


def install_director_routes(api, mcp, definition, respond):
    runs = DirectorRuns(mcp, definition)
    if mcp.stage_reviews is not None:
        mcp.stage_reviews.harness_reviews = runs
    if mcp.reviews is not None:
        mcp.reviews.harness_reviews = runs

    @api.post('/director-run/start')
    def start(payload: dict):
        return respond(runs.start, payload)

    @api.post('/director-image-jobs')
    def images(payload: dict):
        return respond(runs.submit_images, payload)

    @api.post('/director-image-events')
    async def image_events(payload: dict):
        if mcp.queue is None or not mcp.queue.config['enabled']:
            return {'ok': True, 'data': {'status': 'waiting', 'missing': ['生图执行队列当前未启用']}}
        valid = await asyncio.to_thread(respond, runs.image_status, payload)
        if not valid.get('ok'):
            return valid
        return StreamingResponse(runs.image_events(payload), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store'})

    @api.post('/director-acceptance/{action}')
    def acceptance(action: str, payload: dict):
        return respond(lambda value: runs.acceptance(action, value), payload)

    @api.post('/director-run/{run_id}/{action}')
    def change(run_id: str, action: str, payload: dict):
        methods = {
            'claim': runs.claim, 'submit': runs.submit, 'fail': runs.fail,
            'evidence': runs.evidence, 'check': runs.check,
            'correct': runs.correct_receipt, 'need_material': runs.wait_material,
            'takeover': runs.takeover, 'transfer': runs.transfer_review,
            'orphan_takeover': runs.orphan_takeover,
            'recover': runs.recover, 'stage': runs.stage,
            # 候选确认、监督登记与目标本人确认接手：身份和原子性由轮次侧统一实现。
            'candidates': runs.candidates,
            'confirm_candidate': runs.confirm_candidate,
            'watch': runs.watch,
            'ack_notices': runs.ack_notices,
            'confirm_reassign': runs.confirm_reassign,
            # 放行前确认沿用当前档案：与只读预检同一份候选，由原授权会话确认后写回轮次。
            'world_confirm': runs.confirm_world_reuse,
            'world_reuse': runs.confirm_world_reuse,
        }

        def apply(value):
            conversation = value.get('conversation')
            if action == 'material':
                return runs.read_material(run_id, conversation, value)
            if action in methods:
                return methods[action](run_id, conversation, value)
            if action == 'snapshot':
                return runs.snapshot(run_id, conversation)
            if action == 'resume':
                return runs.resume(run_id, conversation, value)
            raise DramaError('INVALID_ARGUMENT', '未知的导演工作流动作')
        return respond(apply, payload)

    @api.post('/director-events/{run_id}')
    async def events(run_id: str, request: Request, payload: dict):
        conversation = payload.get('conversation')
        valid = await asyncio.to_thread(respond, lambda _: runs.snapshot(run_id, conversation), None)
        if not valid.get('ok'):
            return valid
        return StreamingResponse(runs.events(run_id, conversation), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store'})

    @api.post('/director-recovery-events')
    async def recovery_events(request: Request, payload: dict):
        conversation = payload.get('conversation') if isinstance(payload, dict) else None
        valid = await asyncio.to_thread(
            respond, lambda value: runs._recovery_check(conversation, value), payload)
        if not valid.get('ok'):
            return valid
        return StreamingResponse(runs.recovery_events(conversation, payload),
                                 media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store'})
