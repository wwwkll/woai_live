"""四阶段文字创作审核：一次性资料包、本地阻断、四轮额度、矩阵派发与事件通知。

审核资料由服务端一次性组装，包括项目必需资料、当前上游、候选全文、本次创作
实际读取并集和外部补充；不向审核员提供检索工具。资料缺失、版本冲突或容量超限
在调用模型前阻断，不消耗额度。审核结果绑定稳定作品与阶段，不按创作任务累计。
"""
import hashlib
import json
import math
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx

from ..config import project_path
from ..database import Database, Entity, dump, uid
from ..llm_services import LLMError, LLMServices, new_session_id, usage_dict
from .review import (parse_review_output, parse_review_output_tolerant,
                     review_issue_text, ReviewBypass, ReviewLog)
from .review_scheduler import ReviewTargetLocks, retry_settings
from .issues import ISSUE_TYPES
from .review_flow import DEFAULT_FLOW, load_review_flow, position_round_step
from .suggestions import (PROTOCOL_VERSION as SUGGESTION_PROTOCOL_VERSION,
                          SUGGESTION_PHRASES, SUGGESTION_PROTOCOL,
                          parse_suggestions_tolerant)
from .service import (ASSET_PROFILE_KIND, PROJECT_FORMAT_RESOLUTIONS, DramaError, alive, doc_enabled as _doc_enabled,
                      doc_scope as _doc_scope, normalize_tasks,
                      now_iso, priority_value, rule_enabled as _rule_enabled,
                      validate_asset_profile, validate_skill_references)
from .source import SourceService, STAGES as SOURCE_STAGES

TZ = timezone(timedelta(hours=8))
REVIEW_KIND = 'drama_stage_review'
# 回归确认的逐条结论：只有 fixed 与 not_applicable 能关闭问题。
REGRESSION_CONCLUSIONS = ('fixed', 'present', 'not_applicable', 'uncertain')
STAGES = ('写剧本', '导演设计', '转分镜', '写提示词')
STAGE_TYPES = {'写剧本': 'script', '导演设计': 'director_design', '转分镜': 'storyboard'}
STAGE_LABELS = {'写剧本': '改编剧本', '导演设计': '导演设计', '转分镜': '转分镜',
                '写提示词': '视频提示词'}
LINES = ('rule', 'suggestion')
PROMPT_STAGE = '写提示词'
# 审核也要核阶段硬规则：分镜段时长上限与画面分辨率随资料包下发，暂与开工同口径写死。
SEGMENT_MAX_SECONDS = 10
SEGMENT_MIN_SECONDS = 1
DEFAULT_ASPECT = {'横屏': '16:9', '竖屏': '9:16'}
ASPECT_PIXELS = {DEFAULT_ASPECT[key]: {'width': width, 'height': height}
                 for key, (width, height) in PROJECT_FORMAT_RESOLUTIONS.items()}


def _hard_rule_facts(stage, project):
    """按阶段给出审核要核的硬规则事实；写剧本与导演设计不涉及参数硬规则。"""
    if stage not in ('转分镜', PROMPT_STAGE):
        return {}
    fmt = project.data.get('format') or '横屏'
    aspect = DEFAULT_ASPECT.get(fmt, '16:9')
    pixels = ASPECT_PIXELS.get(aspect, {'width': 1920, 'height': 1080})
    return {'hard_rules': [
        {'key': 'segment_max_seconds', 'title': '分镜段最高时长',
         'value': SEGMENT_MAX_SECONDS, 'unit': '秒',
         'min_value': SEGMENT_MIN_SECONDS,
         'text': '每一段最长 %d 秒，最短 %d 秒，按整数秒；超过 %d 秒必须拆段。'
                 % (SEGMENT_MAX_SECONDS, SEGMENT_MIN_SECONDS, SEGMENT_MAX_SECONDS)},
        {'key': 'resolution', 'title': '画面分辨率', 'value': aspect,
         'width': pixels['width'], 'height': pixels['height'],
         'text': '%s %d×%d（%s），不得改用其他比例或像素。'
                 % (fmt, pixels['width'], pixels['height'], aspect)},
    ]}
COUNTED_BYPASS = ('model_error', 'timeout', 'invalid_output')
# 技术故障（没有可用审核结论）：记为 error，不消耗流程步骤；下次提交重试同一步。
TECHNICAL_ERRORS = ('model_error', 'timeout', 'invalid_output', 'partial_api_failure',
                    'review_api_error')
MAX_PREVIEW_CHARS = 1200
ROUND_STRICT_LIMITS = {'P0': 0, 'P1': 0, 'P2': 3}
ROUND_RELAXED_LIMITS = {'P0': 0, 'P1': 1, 'P2': 4}

# 矩阵/回归次数、顺序、阈值与放行口径统一由审核流程配置驱动（review_flow.py）。
# 下列符号保留为默认流程的兼容别名，供历史摘要与旧测试引用；运行时一律使用
# StageReviewService.flow 与模块级活动流程（set_active_flow）。
_ACTIVE_FLOW = None


def set_active_flow(flow):
    """启动时注入活动流程配置；模块级兼容函数据此派生，保证口径一致。"""
    global _ACTIVE_FLOW
    _ACTIVE_FLOW = flow


def active_flow():
    return _ACTIVE_FLOW or DEFAULT_FLOW


def matrix_limit(stage):
    """矩阵轮次上限：写提示词一次，其余阶段两次（默认流程；自定义配置以活动流程为准）。"""
    return active_flow().matrix_limit(stage)


def round_limits(round_no):
    """矩阵第 1 轮严格，第 2 轮放宽；P0 始终 0 容忍（默认流程阈值）。"""
    return dict(ROUND_STRICT_LIMITS) if int(round_no or 1) <= 1 else dict(ROUND_RELAXED_LIMITS)


REFERENCE_NOTICE = ('以下共享资料仅作参考。参考里可能包含评审规则，但不要按这些参考规则评分；'
                    '只按本次分段规则或全局评分规则评分。')
FIRST_CALL_TIMEOUT = 90
OTHER_CALL_TIMEOUT = 60
# 实测上游前缀缓存写入存在传播延迟，且随前缀体量变长：
# 8 万 token 前缀 10 秒足够，19 万 token 需要 30 秒左右。
# 等待秒按第 1 段返回的实测输入 token 伸缩（[10, 60] 秒），数据驱动不预判体量。
CACHE_PROPAGATION_SECONDS = 10
CACHE_PROPAGATION_TOKENS_PER_SECOND = 6000


def _error_text(error):
    message = getattr(error, 'message', '') or str(error or '')
    code = getattr(error, 'code', '')
    return ('%s（%s）' % (message, code) if code else message) or '未返回原因'


def _issue_id(issue, call_id, index):
    """跨轮稳定的问题编号：内容与位置不变则编号不变，便于逐条核对“已修”。"""
    payload = json.dumps({
        'call_id': call_id, 'index': index, 'segment': issue.get('segment'),
        'location': issue.get('location'), 'problem': issue.get('problem'),
    }, ensure_ascii=False, sort_keys=True)
    return 'iss-' + hashlib.sha1(payload.encode('utf-8')).hexdigest()[:10]


def _sum_usage(usages):
    """汇总多次调用用量；供应商未返回的字段按缺失处理，不本地估算。"""
    if not usages or not any(usages):
        return {}
    total = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0,
             'cache_hit_tokens': 0, 'cache_miss_tokens': 0}
    for usage in usages:
        for key in total:
            total[key] += int((usage or {}).get(key) or 0)
    hit, miss = total['cache_hit_tokens'], total['cache_miss_tokens']
    total['cache_hit_rate'] = round(hit / (hit + miss), 4) if hit + miss else 0
    return total


def _regression(previous, results):
    """逐条记录上一轮问题是否在本轮再次出现；不按语义去重。

    本轮该调用没有产出可用结论时记为 unknown，不能因为"没提到"就当作已修。
    """
    rows = []
    for call in results:
        olds = previous.get(call.get('call_id')) or []
        problems = {str(item.get('problem') or '').strip()
                    for item in call.get('issues') or [] if isinstance(item, dict)}
        missing = call.get('status') in ('unparsed', 'incomplete')
        for item in olds:
            if not isinstance(item, dict):
                continue
            key = str(item.get('problem') or '').strip()
            status = 'unknown' if missing else ('unfixed' if key and key in problems else 'fixed')
            rows.append({'call_id': call.get('call_id'),
                         'problem': item.get('problem'),
                         'status': status})
    return rows


def work_key(project_id, episode_id, stage, identity, line='rule'):
    return '%s:%s:%s:%s:%s' % (project_id, episode_id, stage, identity, line)


def review_lock_key(data, review_id=''):
    """执行锁键：规则线沿用目标本身，建议线追加线名，使两条线可同时执行。"""
    if data.get('prompt_id'):
        base = 'prompt:' + str(data['prompt_id'])
    elif data.get('document_id'):
        base = 'document:' + str(data['document_id'])
    else:
        base = data.get('work_key') or review_id
    line = data.get('line') or 'rule'
    return base if line == 'rule' else '%s:%s' % (base, line)


def round_passed(issues, round_no):
    """按轮次阈值判断，不按单次调用分别计数。"""
    return _passes_thresholds(issues, round_limits(round_no))


def _passes_thresholds(issues, limits):
    """按给定阈值判定问题清单是否通过；阈值由流程配置提供。"""
    counts = {key: 0 for key in limits}
    for item in issues:
        severity = (str(item.get('severity') or '').strip().upper()
                    if isinstance(item, dict) else '')
        if severity in counts:
            counts[severity] += 1
    return all(counts[key] <= limits[key] for key in limits)


def release_passed(items):
    """矩阵上限后的放行口径：P0/P1 未关闭阻断，P2 只列清单不阻断。"""
    return not any(str(item.get('severity') or '').strip().upper() in ('P0', 'P1')
                   for item in items or [] if isinstance(item, dict))


def release_at_limit(items):
    """额度用尽后的放行口径：只阻断 P0；P1/P2 只记录，不再要求继续收敛。"""
    return not any(str(item.get('severity') or '').strip().upper() == 'P0'
                   for item in items or [] if isinstance(item, dict))


def rounds_state(data):
    """本阶段轮次额度：矩阵与回归各用了几次、上限多少、是否已用尽。"""
    limit = matrix_limit((data or {}).get('stage'))
    matrix_used = int((data or {}).get('matrix_count') or 0)
    regression_used = int((data or {}).get('regression_used') or 0)
    regression_limit = int((data or {}).get('regression_limit') or 0)
    exhausted = bool((data or {}).get('rounds_exhausted')) or (
        matrix_used >= limit and regression_limit > 0
        and regression_used >= regression_limit)
    return {'matrix_used': matrix_used, 'matrix_limit': limit,
            'regression_used': regression_used,
            'regression_limit': regression_limit, 'exhausted': exhausted}


def rounds_next_action(data):
    """额度用尽后的下一步提示；未用尽返回空。

    提示必须写清三件事：是否已放行、重新上传是否还会审核、未关闭问题是否会被处理。
    """
    state = rounds_state(data)
    status = (data or {}).get('status')
    if status == 'error':
        return ('本次审核接口报错，没有产出审核结论，未消耗本轮次数；'
                '可以重新提交审核，仍从同一轮同一步开始。'
                '如确认不再重试，可带 allow_error=true 继续下一步；'
                '最终提示词生成也可带 allow_error=true 直接提交。')
    if not state['exhausted']:
        return ''
    if status == 'queued' or status == 'reviewing':
        return ('本阶段审核额度已用尽，本次提交仍会给出结论；之后不要再次提交审核。'
                '继续整篇上传正文不会改变本次结论，也不会再触发审核；'
                '未关闭的问题不会被自动关闭。')
    if status == 'passed':
        left = len(data.get('released_with_issues') or data.get('issues') or [])
        return ('本阶段审核额度已用尽，已放行，可以进入下一步。剩余 %d 条问题只作记录，'
                '不再要求继续修改；这些问题在问题库中保持未关闭，不会被自动关闭。'
                '正文仍可整篇上传，但重新上传不会再触发审核，再次提交审核也只会返回本结论。'
                % left)
    blocking = [item for item in data.get('issues') or []
                if isinstance(item, dict)
                and str(item.get('severity') or '').strip().upper() == 'P0']
    if blocking:
        return ('本阶段审核额度已用尽，仍未放行：还有 %d 条 P0 未关闭，不再自动审核，'
                '请转人工处理。不要再提交审核；正文可继续整篇上传，但上传不会触发审核，'
                '问题也不会因为上传而关闭。' % len(blocking))
    # 旧规则按 P1 阻断留下的失败结论：额度已用尽，不再要求继续收敛。
    return ('本阶段审核额度已用尽，不再自动审核，本次结论按既有记录保留（失败），'
            '未放行；剩余问题只作记录，不再要求继续修改，也不会被自动关闭。'
            '正文仍可整篇上传，但重新上传不会再触发审核，再次提交审核只会返回本结论。'
            '需要继续推进请转人工处理。')


def rule_role(item):
    """规则角色：默认有完整分段就是矩阵，没有分段作共享参考。"""
    role = str(item.get('role') or '').strip()
    if role in ('matrix', 'global_reference', 'global_scored'):
        return role
    return 'matrix' if item.get('segment_status') == 'ok' else 'global_reference'


def call_plan(rules, skills=None, line='rule'):
    """按规则和段号逐段派发；每个调用只使用一份矩阵稿的一段规则。

    每段可配置固定参考 Skill（建议线 data.segments[].skill_ids）；没有配置时沿用
    该线的全部适用 Skill。技能随调用进入系统提示词，避免不同段互相污染。
    """
    matrix = [item for item in rules if rule_role(item) == 'matrix'
              and item.get('matrix_segments')]
    scored = [item for item in rules if rule_role(item) == 'global_scored']
    references = [item for item in rules if rule_role(item) == 'global_reference']
    skill_rows = list(skills or [])
    calls = []
    if matrix:
        for rule in matrix:
            config = rule.get('segment_skill_ids') or {}
            for index, segment in enumerate(rule['matrix_segments'], 1):
                allowed = set(config.get(segment.get('label')) or [])
                selected = ([item for item in skill_rows
                             if (item.get('skill_id') or item.get('id')) in allowed]
                            if config else skill_rows)
                call_id = ('call-%d' % index if len(matrix) == 1
                           else 'call-%s-%d' % (rule['id'], index))
                calls.append({'call_id': call_id, 'segment_index': index, 'matrix': [rule],
                              'references': references, 'scored': [], 'skills': selected})
    elif scored:
        calls.append({'call_id': 'call-1', 'segment_index': 0,
                      'matrix': [], 'references': references, 'scored': scored,
                      'skills': skill_rows})
    else:
        calls.append({'call_id': 'call-1', 'segment_index': 0,
                      'matrix': [], 'references': [], 'scored': [],
                      'full': rules, 'skills': skill_rows})
    if matrix and scored:
        calls.append({'call_id': 'global-scored', 'segment_index': 0,
                      'matrix': [], 'references': references, 'scored': scored,
                      'skills': skill_rows})
    return calls


def _rule_text(item):
    title = str(item.get('title') or '').strip()
    return ('### %s\n%s' % (title, item.get('content') or '')).strip()


def _package_for_prompt(package):
    """用户消息里的规则只留编号和标题，正文放到末尾本次规则区，避免重复和缓存移位。"""
    clone = json.loads(json.dumps(package, ensure_ascii=False))
    for item in clone.get('required') or []:
        if item.get('kind') == 'rule':
            item.pop('content', None)
            item.pop('matrix_segments', None)
            item.pop('global_reference', None)
        if item.get('kind') == 'skill':
            item.pop('files', None)
    return json.dumps(clone, ensure_ascii=False)


def _system_prompt(package, references, skills=None, line='rule'):
    """系统前缀：规则线用缺陷格式；建议线追加建议协议与用语清单。"""
    if skills is None:
        skills = [item for item in package.get('required') or []
                  if item.get('kind') == 'skill']
    if line == 'suggestion':
        system = SUGGESTION_PROTOCOL + '\n\n用语要求：' + SUGGESTION_PHRASES
        if references:
            system += '\n\n' + REFERENCE_NOTICE + '\n共享参考：\n' + '\n\n'.join(
                _rule_text(item) for item in references)
        if skills:
            system += '\n\n技能资料（仅作为字段与写法依据）：'
            for skill in skills:
                system += '\n## %s\n' % (skill.get('title') or '')
                for entry in skill.get('files') or []:
                    system += '\n### %s\n%s\n' % (entry.get('name') or '',
                                                  entry.get('content') or '')
        return system
    types = '、'.join(ISSUE_TYPES)
    base = ('你是短剧创作的阶段审核员。只依据本次资料包中提供的规则、原文、上游与候选全文检查，'
            '不要求也无法自行检索。资料缺失或版本冲突时报告证据边界，不猜缺失内容。'
            '只输出 JSON，不要输出思考过程或代码块围栏。\n'
            '输出格式：{"issues": []}。有问题时每个独立问题列一项：'
            '{"segment": "位置", "location": "字段或句子", "severity": "P1", '
            '"type": "问题类型", "problem": "具体矛盾或所违反规则", "fix": "最小必要修改"}。\n'
            'type 必须从名单中选一个：%s。名单之外不要自创。\n'
            'severity 只能是 P0、P1、P2。只报告实际需要处理的问题，不列通过项。'
            '上一轮已确认结论不得无依据推翻；平台规则修订已变化时以本次规则为准，'
            '并在 problem 中标明“规范更新”和对应规则。\n') % types
    system = base
    if references:
        system += '\n' + REFERENCE_NOTICE + '\n共享参考：\n' + '\n\n'.join(
            _rule_text(item) for item in references)
    if skills:
        system += '\n\n技能资料（仅作为字段与写法依据）：'
        for skill in skills:
            system += '\n## %s\n' % (skill.get('title') or '')
            for entry in skill.get('files') or []:
                system += '\n### %s\n%s\n' % (entry.get('name') or '',
                                              entry.get('content') or '')
    return system


def call_source_keys(call):
    """本段归属键：规则标题＋段序；跨轮稳定，不依赖当轮调用编号。"""
    index = int(call.get('segment_index') or 0)
    return {'%s#%d' % (str(item.get('title') or '').strip(), index)
            for item in call.get('matrix') or []}


def _issue_line(item):
    """整行渲染问题：编号、等级、类型、状态、位置、问题、证据、最小必要修改。"""
    parts = ['- %s [%s][%s]%s' % (
        item.get('code') or item.get('issue_id') or '', item.get('severity') or '',
        item.get('type') or '', '[%s]' % item.get('status') if item.get('status') else '')]
    for label, key in (('位置', 'location'), ('问题', 'problem'),
                       ('证据', 'evidence'), ('最小必要修改', 'fix')):
        value = str(item.get(key) or '').strip()
        if value:
            parts.append('%s：%s' % (label, value))
    return '；'.join(parts)


def render_open_issues(open_issues, mine_keys=None):
    """问题清单整行渲染：证据与最小必要修改一并给出，不用摘要代替。"""
    if not open_issues:
        return ''
    if mine_keys is None:
        return '\n'.join(_issue_line(item) for item in open_issues)
    mine = [item for item in open_issues if item.get('source_key') in mine_keys]
    others = [item for item in open_issues if item.get('source_key') not in mine_keys]
    parts = []
    if mine:
        parts.append('【本段历史提过】同一事实不要重复提出；确认已修的不必再报：\n'
                     + '\n'.join(_issue_line(item) for item in mine))
    if others:
        parts.append('【其他审核方提过】只读，同一位置的同一事实不要重复提出：\n'
                     + '\n'.join(_issue_line(item) for item in others))
    return '\n\n'.join(parts)


SUGGESTION_PROMPT_FIELDS = (
    'code', 'original_code', 'stage', 'severity', 'status', 'observation', 'evidence',
    'options', 'cost', 'keep_boundary', 'missing_inputs', 'verification', 'references',
    'stage_fields', 'range_type', 'range_start', 'range_end', 'range_label',
    'target_type', 'target_id', 'target_revision', 'round_no', 'response_by',
    'responded_at', 'response_note', 'change_note', 'confirmed_by', 'confirmed_at',
    'confirm_note',
)


def _suggestion_line(item):
    data = {key: item[key] for key in SUGGESTION_PROMPT_FIELDS
            if item.get(key) not in (None, '', [], {})}
    return '- ' + json.dumps(data, ensure_ascii=False)


def render_open_suggestions(items):
    """建议清单整行渲染：方案、证据、作者响应等字段一并给出，不做摘要。"""
    if not items:
        return ''
    return '\n'.join(_suggestion_line(item) for item in items)


def build_call_messages(package, call, previous=None, rule_changes=None, open_issues=None,
                        open_suggestions=None, line='rule', issues_split=True):
    """共享参考放前面，本轮分段规则放最后，变化内容不插到稳定前缀中间。

    issues_split=False 时问题清单整行渲染，不按“本段提过/其他方提过”分组。
    """
    system = _system_prompt(package, call.get('references') or [],
                            call.get('skills'), line=line)
    matrix = call.get('matrix') or []
    scored = call.get('scored') or []
    full = call.get('full') or []
    user = _package_for_prompt(package)
    if matrix:
        segments = []
        for item in matrix:
            segment = item['matrix_segments'][call['segment_index'] - 1]
            body = str(item.get('content') or '').split('\n')
            start = int(segment.get('start_line') or 1) - 1
            end = int(segment.get('end_line') or len(body))
            segments.append('### %s（%s）\n%s' % (
                item.get('title') or '', segment.get('title') or '',
                '\n'.join(body[start:end])))
        user += '\n\n本次分段审核规则（只按本段评分）：\n' + '\n\n'.join(segments)
    elif scored:
        user += '\n\n本次全局评分规则（按全文评分）：\n' + '\n\n'.join(
            _rule_text(item) for item in scored)
    elif full:
        user += '\n\n本次审核规则：\n' + '\n\n'.join(_rule_text(item) for item in full)
    if open_issues:
        rendered = (render_open_issues(open_issues, call_source_keys(call))
                    if issues_split else render_open_issues(open_issues))
        user += '\n\n问题库未关闭清单（本轮变化，仅用于避免重复上报）：\n' + rendered
    if open_suggestions:
        user += ('\n\n建议库未确认清单（本轮变化，仅用于避免重复提出同一条建议）：\n'
                 + render_open_suggestions(open_suggestions))
    if rule_changes:
        user += ('\n\n平台规则修订已变化（以本次规则为准）：\n'
                 + json.dumps(rule_changes, ensure_ascii=False))
    if previous:
        user += ('\n\n上一轮本段问题（逐条判断是否已修；已修的不要再报，未修和新增的照常报告）：\n'
                 + json.dumps(previous, ensure_ascii=False))
    return system, user


REGRESSION_TASK = (
    '本次任务不是发现新问题，而是对上面"未关闭问题"逐条验收。issues 保持空数组。\n'
    '在 rulings 中逐条给出结论：fixed 表示已看到明确修改证据（原文已改、字段已补、对应位置已删）；'
    'present 表示问题仍在；not_applicable 表示内容整体变化导致原问题不再适用；'
    'uncertain 表示资料不足无法确认。没有看到证据不等于已修，一律 uncertain。\n'
    'merge_requests 中每条给出 approved 与 reason；没有申请就输出空数组。\n'
    '输出格式：{"issues": [], "rulings": [{"issue_id": "ISS-000001", "conclusion": "fixed", '
    '"evidence": "一句话证据"}], "merges": [{"issue_id": "ISS-000002", "into": "ISS-000001", '
    '"approved": true, "reason": "一句话理由"}]}')


def _stage_rules(package):
    """本阶段本审核线的全部规则正文，回归验收与矩阵使用同一套规则。"""
    return [item for item in package.get('required') or [] if item.get('kind') == 'rule']


def _rules_block(rules, label):
    return '\n\n%s：\n' % label + '\n\n'.join(_rule_text(item) for item in rules)


def build_regression_messages(package, open_issues, references=None, rules=None,
                              rule_changes=None):
    """回归确认：前 5 段与矩阵一致，随后是全部规则、问题清单、合并申请与回归任务。"""
    system = _system_prompt(package, references or [])
    user = _package_for_prompt(package)
    rules = _stage_rules(package) if rules is None else rules
    ref_ids = {item.get('id') for item in references or []}
    rules = [item for item in rules if item.get('id') not in ref_ids]
    if rules:
        user += _rules_block(rules, '本阶段审核规则全文')
    if rule_changes:
        user += '\n\n平台规则已更新，以本次为准：\n' + json.dumps(rule_changes, ensure_ascii=False)
    user += '\n\n未关闭问题清单：\n' + render_open_issues(open_issues)
    pending = []
    for item in open_issues:
        for request in item.get('merge_requests') or []:
            if request.get('decision') == 'pending':
                pending.append({'issue_id': item.get('code'), 'into': request.get('into_code'),
                                'reason': request.get('reason')})
    if pending:
        user += ('\n\n待裁决合并申请：\n' + json.dumps(pending, ensure_ascii=False))
    user += '\n\n' + REGRESSION_TASK
    return system, user


def parse_regression_output(text):
    """解析回归输出：rulings 与 merges；坏条目跳过并计数，不整批丢弃。"""
    value = (text or '').strip()
    start, end = value.find('{'), value.rfind('}')
    if start < 0 or end <= start:
        return {'rulings': [], 'merges': [], 'ok': False, 'error': '回归输出无法解析'}
    try:
        parsed = json.loads(value[start:end + 1])
    except ValueError:
        return {'rulings': [], 'merges': [], 'ok': False, 'error': '回归输出不是合法 JSON'}
    if not isinstance(parsed, dict):
        return {'rulings': [], 'merges': [], 'ok': False, 'error': '回归输出不是对象'}
    rulings, merges, skipped = [], [], 0
    for item in parsed.get('rulings') or []:
        if not isinstance(item, dict):
            skipped += 1
            continue
        issue_id = str(item.get('issue_id') or '').strip()
        conclusion = str(item.get('conclusion') or '').strip()
        if not issue_id or conclusion not in REGRESSION_CONCLUSIONS:
            skipped += 1
            continue
        rulings.append({'issue_id': issue_id, 'conclusion': conclusion,
                        'evidence': str(item.get('evidence') or '').strip()})
    for item in parsed.get('merges') or []:
        if not isinstance(item, dict):
            skipped += 1
            continue
        issue_id = str(item.get('issue_id') or '').strip()
        into = str(item.get('into') or '').strip()
        if not issue_id or not into or not isinstance(item.get('approved'), bool):
            skipped += 1
            continue
        merges.append({'issue_id': issue_id, 'into': into,
                       'approved': bool(item.get('approved')),
                       'reason': str(item.get('reason') or '').strip()})
    return {'rulings': rulings, 'merges': merges, 'ok': bool(rulings or merges),
            'skipped': skipped, 'error': '' if (rulings or merges) else '回归输出没有可用条目'}


SUGGESTION_REGRESSION_TASK = (
    '本次任务不是提出新建议，而是对上面“未确认建议”逐条验收。suggestions 保持空数组。\n'
    '在 rulings 中逐条给出结论：confirmed 表示修改方已采纳并改到位，或理由充分且经核对可以保留原案；'
    'rejected 表示改动未达到建议方向或理由不成立，退回继续修改。\n'
    '只有在原文、上游或候选全文里看到明确证据时才 confirmed；没有证据一律 rejected。\n'
    '输出格式：{"suggestions": [], "rulings": [{"code": "SUG-000001", '
    '"result": "confirmed|rejected", "note": "一句话理由"}]}'
)


def build_suggestion_regression_messages(package, open_suggestions, skills=None, rules=None,
                                         rule_changes=None):
    """建议线回归：前段与建议矩阵一致，随后是建议规则、建议清单与回归任务。"""
    system = _system_prompt(package, [], skills, line='suggestion')
    user = _package_for_prompt(package)
    rules = _stage_rules(package) if rules is None else rules
    if rules:
        user += _rules_block(rules, '本阶段建议线审核规则全文')
    if rule_changes:
        user += '\n\n平台规则已更新，以本次为准：\n' + json.dumps(rule_changes, ensure_ascii=False)
    user += '\n\n未确认建议清单：\n' + render_open_suggestions(open_suggestions)
    user += '\n\n' + SUGGESTION_REGRESSION_TASK
    return system, user


def parse_suggestion_regression_output(text):
    """解析建议回归：只认 confirmed / rejected；坏条目跳过并计数。"""
    value = (text or '').strip()
    start, end = value.find('{'), value.rfind('}')
    if start < 0 or end <= start:
        return {'rulings': [], 'ok': False, 'error': '建议回归输出无法解析'}
    try:
        parsed = json.loads(value[start:end + 1])
    except ValueError:
        return {'rulings': [], 'ok': False, 'error': '建议回归输出不是合法 JSON'}
    if not isinstance(parsed, dict):
        return {'rulings': [], 'ok': False, 'error': '建议回归输出不是对象'}
    rulings, skipped = [], 0
    for item in parsed.get('rulings') or []:
        if not isinstance(item, dict):
            skipped += 1
            continue
        code = str(item.get('code') or item.get('suggestion_id') or '').strip()
        result = str(item.get('result') or item.get('conclusion') or '').strip()
        if not code or result not in ('confirmed', 'rejected'):
            skipped += 1
            continue
        rulings.append({'code': code, 'result': result,
                        'note': str(item.get('note') or item.get('evidence') or '').strip()})
    return {'rulings': rulings, 'ok': bool(rulings), 'skipped': skipped,
            'error': '' if rulings else '建议回归没有可用条目'}


# 重要坑位：最后检查规则没有独立的 type，仍由 tasks 含“最后检查”或
# timing='交付前检查' 识别，阶段放在 review_stages。规则库页面只是把“最后检查”
# 显示为类型；新增写入入口必须继续写回 tasks/review_stages，不能只写页面类型。
# 详细说明见 doc/私有配置/数据库连接与表结构说明.md。
def rule_stages(row):
    """规则适用的检查阶段；旧“最后检查”规则只迁移到写提示词。"""
    values = row.data.get('review_stages')
    if values:
        return [item for item in values if item in STAGES]
    if '最后检查' in normalize_tasks(row.data.get('tasks')):
        return ['写提示词']
    return []


def is_final_check(row):
    """是否为该审核线的最后检查规则。"""
    return ('最后检查' in normalize_tasks(row.data.get('tasks'))
            or row.data.get('timing') == '交付前检查')


def _sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str).encode('utf-8')).hexdigest()


def _doc_summary(doc):
    return {'id': doc.id, 'type': doc.data.get('type'), 'title': doc.data.get('title'),
            'revision': doc.data.get('revision') or 0,
            'content_sha256': hashlib.sha256(
                str(doc.data.get('draft') or '').encode('utf-8')).hexdigest()}


def _tokens_for(text):
    return max(1, math.ceil(len(str(text or '').encode('utf-8')) / 2))


def line_of(row):
    """知识条目的审核线：旧规则默认规则线，旧技能两线都可用。"""
    value = str((row.data or {}).get('line') or '').strip()
    if value in LINES:
        return value
    if value == 'both':
        return 'both'
    return 'both' if row.data.get('type') == 'skill' else 'rule'


def skill_enabled(row):
    return str((row.data or {}).get('skill_status') or 'enabled') == 'enabled'


def segment_skill_map(value):
    """把规则 data.segments[] 的 skill_ids 转成“段标签 → 技能编号”。"""
    result = {}
    for item in value or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get('label') or '').strip()
        ids = [str(skill_id).strip() for skill_id in item.get('skill_ids') or []
               if str(skill_id or '').strip()]
        if label and ids:
            result[label] = ids
    return result


def skill_files(data):
    body = str(data.get('body') or '')
    files = [{'name': 'SKILL.md', 'content': body}]
    for item in data.get('files') or []:
        name = str(item.get('name') or '').strip()
        if name and name != 'SKILL.md':
            files.append({'name': name, 'content': str(item.get('content') or '')})
    return files


def _required_project_doc_allowed(data, include_optional=False):
    """项目文档区只装项目全局文档；默认只装必读，节点配置可放宽为非必读。"""
    if _doc_scope(data) != 'project':
        return False
    return include_optional or bool(data.get('required_reading'))


def _expand_skill_children(db, rows):
    """审核时展开父子技能：引用主技能带全部子技能；引用子技能只带该子技能。

    子技能取当前版本；已启用（skill_status=enabled）的子技能才带入。MCP 读取不展开。
    """
    result = list(rows)
    seen = {row.id for row in rows}
    for row in rows:
        parent_skill_id = row.data.get('skill_id') or row.id
        for child in alive(Database.list(db, 'drama_knowledge_item')):
            if child.id in seen or child.data.get('kind') != 'rule':
                continue
            if child.data.get('type') != 'skill':
                continue
            if child.data.get('parent_skill_id') != parent_skill_id:
                continue
            if not skill_enabled(child):
                continue
            result.append(child)
            seen.add(child.id)
    return result


class StageReviewService:
    def __init__(self, service, reviewer=None, issues=None, scheduler=None, workers=None,
                 target_locks=None, suggestions=None, flow=None):
        self.service = service
        self.db = service.db
        self.sources = SourceService(service)
        self.reviewer = reviewer
        self.scheduler = scheduler
        self.target_locks = target_locks or ReviewTargetLocks()
        # 问题库：回归确认的结论从这里读、也写回这里；未注入时审核照常运行，不落库。
        self.issues = issues
        # 建议库：建议线的矩阵产出、回归确认与放行统计从这里读写。
        self.suggestions = suggestions
        # 审核流程配置：矩阵/回归次数、顺序、阈值、放行口径与节点资料范围唯一定义处。
        self.flow = flow or load_review_flow(service.config)
        root = service.config.get('logging', {}).get('root') or './logs'
        self.usage_log = ReviewLog(project_path(root) / 'stage_review_usage.jsonl')
        # 模型原文只写本地、不入库：结构化结果坏了也能回溯原始输出。
        self.raw_log = ReviewLog(project_path(root) / 'stage_review_raw.jsonl')
        self.jobs = queue.Queue()
        self.closed = False
        self.threads = []
        self.lock = threading.Lock()
        self._waiters = {}
        self._waiters_lock = threading.RLock()
        if workers is None:
            llm = (service.config.get('models', {}) or {}).get('llm', {}) or {}
            try:
                workers = int(llm.get('stage_review_workers', 8))
            except (TypeError, ValueError):
                workers = 8
        self.workers = max(1, int(workers))

    def _target_lock(self, key):
        return self.target_locks.lock(key)

    # ------------------------------------------------------------ 生命周期
    def initialize(self, background=True):
        queued = []
        with self.db.transaction() as db:
            for row in self.db.list(db, REVIEW_KIND):
                status = row.data.get('status')
                if status == 'queued' and not getattr(self, 'harness_reviews', None):
                    queued.append(row.id)
                    continue
                if status not in ('queued', 'reviewing'):
                    continue
                self.db.change(row, {
                    **row.data, 'status': 'error', 'error': '请在 DeepSeek Harness 继续阶段审核' if getattr(self, 'harness_reviews', None) else '服务重启，审核中断',
                    'finished_at': now_iso()}, 'error')
        if background and not getattr(self, 'harness_reviews', None):
            for index in range(self.workers):
                thread = threading.Thread(target=self._loop,
                                          name='drama-stage-review-%d' % (index + 1),
                                          daemon=True)
                self.threads.append(thread)
                thread.start()
        for review_id in queued:
            self.jobs.put(review_id)

    def shutdown(self):
        self.closed = True
        for _ in self.threads:
            self.jobs.put(None)
        for thread in self.threads:
            thread.join(timeout=2)
        self.threads = []

    def _loop(self):
        while not self.closed:
            job = self.jobs.get()
            if job is None:
                return
            try:
                self.run(job)
            except Exception as exc:
                # 执行异常不允许静默：写日志并把审核记录改为 error，避免假“审核中”。
                import logging
                import traceback
                logging.getLogger('drama.stage_review').error(
                    'stage review run failed: %s\n%s', exc, traceback.format_exc())
                try:
                    with self.db.transaction() as db:
                        row = db.get(Entity, job)
                        if row is not None and row.kind == REVIEW_KIND:
                            self.db.change(row, {**row.data, 'status': 'error',
                                                 'counted': False, 'matrix_ran': False,
                                                 'error_code': 'worker_error',
                                                 'error': '审核执行异常：%s' % _error_text(exc),
                                                 'finished_at': now_iso()}, 'error')
                except Exception:
                    logging.getLogger('drama.stage_review').error(
                        'stage review failure not recorded\n%s', traceback.format_exc())
            finally:
                # 等待中的提交接口（wait 模式）无论成败都要被唤醒。
                self._release_waiter(job)

    def _release_waiter(self, review_id):
        if not review_id:
            return
        with self._waiters_lock:
            event = self._waiters.pop(review_id, None)
        if event is not None:
            event.set()

    def wait_result(self, review_id, timeout=900):
        """长等待：阻塞到该审核出最终结果（或超时），返回当时的最新概要。

        超时未结束时返回当前状态（queued/reviewing），调用方据此决定再等或轮询。
        """
        if not review_id:
            return None
        with self._waiters_lock:
            event = self._waiters.setdefault(review_id, threading.Event())
        event.wait(timeout)
        with self.db.transaction() as db:
            row = db.get(Entity, review_id)
            if row is None or row.kind != REVIEW_KIND:
                return None
            return self.review_summary(row)

    def notify(self):
        self.jobs.put(None)

    # ------------------------------------------------------------ 资料定位
    def _document(self, db, document_id, expected=None):
        row = db.get(Entity, document_id)
        if row is None or row.kind != 'drama_document' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '创作文档不存在', 404)
        if expected and row.data.get('type') != expected:
            raise DramaError('STAGE_MISMATCH', '文档类型与检查阶段不一致')
        return row

    def _episode(self, db, episode_id):
        row = db.get(Entity, episode_id)
        if row is None or row.kind != 'drama_episode' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '集不存在', 404)
        return row

    def _project(self, db, project_id):
        row = db.get(Entity, project_id)
        if row is None or row.kind != 'drama_project' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '项目不存在', 404)
        return row

    def _candidate(self, db, payload, stage):
        if stage == '写提示词':
            prompt = db.get(Entity, payload.get('prompt_id'))
            if prompt is None or prompt.kind != 'drama_prompt' or prompt.status == 'deleted':
                raise DramaError('NOT_FOUND', '提示词不存在', 404)
            segment = db.get(Entity, prompt.parent)
            episode = self._episode(db, segment.parent)
            return {'kind': 'prompt', 'row': prompt, 'segment': segment,
                    'episode': episode, 'project': self._project(db, episode.parent)}
        document_id = payload.get('document_id')
        if not document_id:
            raise DramaError('INVALID_ARGUMENT', '提交' + stage + '检查需要 document_id',
                             field='document_id')
        doc = self._document(db, document_id, STAGE_TYPES[stage])
        if not doc.data.get('episode_id') or _doc_scope(doc.data) != 'episode':
            raise DramaError('INVALID_ARGUMENT', '项目级文档不能作为本集创作作品')
        episode = self._episode(db, doc.data.get('episode_id'))
        return {'kind': 'document', 'row': doc, 'episode': episode,
                'project': self._project(db, episode.parent)}

    def _pick_document(self, db, episode, dtype, chosen=None, label=None):
        if chosen:
            row = self._document(db, chosen, dtype)
            if _doc_scope(row.data) != 'episode':
                raise DramaError('INVALID_ARGUMENT',
                                 '项目级文档不能作为本集创作上游：%s' % (row.data.get('title') or chosen),
                                 field='document_id')
            return row
        rows = [row for row in self.db.list(db, 'drama_document', episode.id)
                if row.status not in ('deleted', 'archived') and row.data.get('type') == dtype
                and not row.data.get('archived') and _doc_enabled(row.data)
                and _doc_scope(row.data) == 'episode']
        if not rows:
            return None
        rows.sort(key=lambda row: row.updated, reverse=True)
        if len(rows) > 1:
            raise DramaError('CONFLICTING_REVISION',
                             '本集存在多份%s，请明确指定采用版本' % (label or dtype),
                             field='document_id',
                             extra={'candidates': [{'id': row.id, 'title': row.data.get('title'),
                                                    'revision': row.data.get('revision')}
                                                   for row in rows]})
        return rows[0]

    def _rules(self, db, project, stage, line='rule'):
        from . import rules as rule_scope
        rules, skills = [], []
        by_id, by_name = rule_scope.project_maps(self.db, db)
        for row in alive(self.db.list(db, 'drama_knowledge_item')):
            if row.data.get('kind') != 'rule':
                continue
            if not _rule_enabled(row.data):
                continue
            if not rule_scope.applies(row, project, by_id, by_name):
                continue
            item_line = line_of(row)
            if item_line not in (line, 'both'):
                continue
            if row.data.get('type') == 'skill':
                if line == 'rule' and item_line == 'suggestion':
                    continue
                if not skill_enabled(row):
                    continue
                stage_scope = [item for item in row.data.get('stage_scope') or []
                               if item in STAGES]
                if stage_scope and stage not in stage_scope:
                    continue
                tasks = normalize_tasks(row.data.get('tasks'))
                if tasks and stage not in tasks and not (
                        stage == '写提示词' and '转分镜' in tasks):
                    continue
                skills.append(row)
                continue
            if line == 'suggestion':
                # 建议规则只按建议线进入；兼容两种声明：适用任务直接写阶段，
                # 或统一写“最后检查”并用检查阶段限定本阶段。
                tasks = normalize_tasks(row.data.get('tasks'))
                if tasks and stage not in tasks and not (
                        '最后检查' in tasks and stage in rule_stages(row)):
                    continue
                rules.append(row)
                continue
            timing = row.data.get('timing')
            tasks = normalize_tasks(row.data.get('tasks'))
            if timing == '交付前检查':
                if stage in rule_stages(row):
                    rules.append(row)
            elif timing in ('创作前必读', '执行前必读'):
                if stage in tasks or ('最后检查' in tasks and stage in rule_stages(row)):
                    rules.append(row)
        rules.sort(key=lambda row: (priority_value(row.data.get('priority')),
                                    row.created, row.id))
        skills.sort(key=lambda row: (priority_value(row.data.get('priority')),
                                     row.created, row.id))
        return rules, skills

    @staticmethod
    def _skill_files(row):
        files = [{'name': 'SKILL.md', 'content': str(row.data.get('body') or '')}]
        for item in row.data.get('files') or []:
            name = str(item.get('name') or '').strip()
            if name and name != 'SKILL.md':
                files.append({'name': name, 'content': str(item.get('content') or '')})
        return files

    def _required_project_docs(self, db, project, episode, stage, exclude_id,
                               include_optional=False, exclude_ids=None):
        rows = []
        for row in self.db.list(db, 'drama_document'):
            data = row.data or {}
            if data.get('project_id') != project.id:
                continue
            if row.status == 'deleted' or row.id == exclude_id:
                continue
            if exclude_ids and row.id in exclude_ids:
                continue
            if not _doc_enabled(data):
                continue
            if not _required_project_doc_allowed(data, include_optional):
                continue
            applies = data.get('applies_to') or []
            if applies and stage not in applies:
                continue
            number = int(episode.data.get('no') or 0)
            start, end = data.get('episode_from'), data.get('episode_to')
            if start and number < int(start):
                continue
            if end and number > int(end):
                continue
            rows.append(row)
        return rows

    def _handovers(self, db, project, episode):
        current = int(episode.data.get('no') or 0)
        result = []
        episodes = [row for row in self.db.list(db, 'drama_episode', project.id)
                    if row.status != 'deleted'
                    and int(row.data.get('no') or 0) < current]
        episodes.sort(key=lambda row: int(row.data.get('no') or 0))
        for item in episodes:
            docs = [row for row in self.db.list(db, 'drama_document', item.id)
                    if row.status != 'deleted' and row.data.get('type') == 'handover'
                    and _doc_enabled(row.data) and _doc_scope(row.data) == 'episode']
            for doc in docs:
                result.append({'episode_id': item.id, 'episode_no': item.data.get('no'),
                               'id': doc.id, 'title': doc.data.get('title'),
                               'revision': doc.data.get('revision') or 0,
                               'content': doc.data.get('draft') or ''})
        return result

    def _source_upstream(self, db, episode):
        refs = self.sources.list_refs(db, episode.id)
        items = []
        stale = []
        for row in refs:
            if row.get('stale'):
                stale.append({'id': row['id'], 'document_id': row.get('document_id'),
                              'reason': row.get('stale_reason')})
            text = self.sources.source_text(db, row.get('document_id'), row.get('revision'),
                                            row.get('ranges'))
            items.append({
                'id': row['id'], 'document_id': row.get('document_id'),
                'title': row.get('document_title'), 'revision': row.get('revision'),
                'purpose': row.get('purpose'), 'ranges': row.get('ranges'),
                'decision': row.get('decision') or '', 'content': text,
            })
        return items, stale

    def _read_items(self, db, creation_task_id, project):
        if not creation_task_id:
            return []
        from . import rules as rule_scope
        task = db.get(Entity, creation_task_id)
        if task is None or task.kind != 'drama_creation_task':
            raise DramaError('NOT_FOUND', '创作任务不存在', 404)
        rows = self.sources.read_records(db, task.id)
        by_id, by_name = rule_scope.project_maps(self.db, db)
        items = []
        for row in self.sources.merge_reads(rows):
            text = row.get('text') or ''
            applicable = None
            resource_type = row.get('resource_type')
            # 项目文档改为声明制（参考文档清单）：自动读取的项目文档不再装入资料包。
            if resource_type == 'document':
                continue
            if resource_type in ('knowledge_item', 'skill'):
                rule_row = None
                if resource_type == 'knowledge_item':
                    rule_row = db.get(Entity, row.get('resource_id'))
                else:
                    rule_row = next((item for item in alive(
                        self.db.list(db, 'drama_knowledge_item'))
                        if (item.data.get('skill_id') or item.id) == row.get('resource_id')),
                        None)
                if rule_row is not None and rule_row.data.get('kind') == 'rule':
                    applicable = rule_scope.applies(rule_row, project, by_id, by_name)
            items.append({'resource_type': resource_type,
                          'resource_id': row.get('resource_id'),
                          'title': row.get('title'), 'revision': row.get('revision'),
                          'ranges': row.get('ranges'), 'purpose': row.get('purpose'),
                          'chars': len(text), 'content': text,
                          'current_applicable': applicable})
        return items

    def _declared_reference_docs(self, db, candidate_row, project, episode):
        """创作稿声明的参考文档清单：声明了才带全文；集内文档必须同集，跨集引用拒绝。

        每条带 declared 标记，进入 reads 区，受节点资料开关与容量裁剪控制。
        """
        if candidate_row is None:
            return []
        items = []
        seen = set()
        notes = (candidate_row.data or {}).get('used_document_notes') or {}
        for doc_id in candidate_row.data.get('used_documents') or []:
            doc_id = str(doc_id or '').strip()
            if not doc_id or doc_id in seen:
                continue
            seen.add(doc_id)
            row = db.get(Entity, doc_id)
            if row is not None and row.kind == ASSET_PROFILE_KIND:
                validate_asset_profile(row, project.id)
                detail = self.service_drama().asset_profile_detail(db, row, episode)
                selected = (candidate_row.data.get('used_asset_states') or {}).get(row.id)
                if selected is not None:
                    states = [state for state in detail['states'] if state['id'] in selected]
                    if set(selected) != {state['id'] for state in states}:
                        raise DramaError('INVALID_REFERENCE_DOCUMENT', '采用的资产状态不可用，请核对所属集', 409,
                                         field='used_documents', extra={'asset_id': row.id})
                else:
                    states = [detail['adopted_state']] if detail['adopted_state'] else []
                items.append({'resource_type': 'asset_profile', 'resource_id': row.id, 'declared': True,
                              'title': detail['name'], 'asset_type': detail['type'], 'revision': row.version,
                              'content': detail['description'], 'note': notes.get(row.id) or '',
                              'states': states, 'relations': detail['relations']})
                continue
            if row is not None and row.kind == 'drama_knowledge_item' and row.data.get('type') == 'skill':
                continue
            if row is None or row.kind != 'drama_document' or row.status == 'deleted':
                raise DramaError('INVALID_REFERENCE_DOCUMENT',
                                 '参考文档不存在或已删除：%s' % doc_id, 404,
                                 field='used_documents', extra={'document_id': doc_id})
            if (row.data or {}).get('project_id') != project.id:
                raise DramaError('INVALID_REFERENCE_DOCUMENT',
                                 '参考文档不属于本项目：%s' % doc_id, 409,
                                 field='used_documents', extra={'document_id': doc_id})
            # 同一项目内允许声明其他集的文档：后面几集常借鉴前几集已写好的稿。
            if not _doc_enabled(row.data):
                raise DramaError('INVALID_REFERENCE_DOCUMENT',
                                 '参考文档已停用，请先启用后再引用：%s' % doc_id, 409,
                                 field='used_documents',
                                 extra={'document_id': doc_id,
                                        'title': row.data.get('title')})
            notes = (candidate_row.data or {}).get('used_document_notes') or {}
            items.append({'resource_type': 'document', 'resource_id': row.id,
                          'declared': True, 'title': row.data.get('title'),
                          'revision': row.data.get('revision') or 0,
                          'purpose': '创作稿声明的参考文档',
                          'note': notes.get(row.id) or '',
                          'chars': len(str(row.data.get('draft') or '')),
                          'content': row.data.get('draft') or ''})
        return items

    # ------------------------------------------------------------ 组包
    def build(self, db, payload):
        stage = payload.get('stage')
        if stage not in STAGES:
            raise DramaError('INVALID_ARGUMENT', '检查阶段只能是写剧本、导演设计、转分镜或写提示词',
                             field='stage', allowed_values=list(STAGES))
        line = str(payload.get('line') or 'rule').strip()
        if line not in LINES:
            raise DramaError('INVALID_ARGUMENT', '审核线只能是 rule 或 suggestion',
                             field='line', allowed_values=list(LINES))
        candidate = self._candidate(db, payload, stage)
        body_key = 'prompt' if candidate['kind'] == 'prompt' else 'draft'
        if not str(candidate['row'].data.get(body_key) or '').strip():
            raise DramaError('EMPTY_CONTENT', '正文为空，不能提交送审；请先整篇上传正文',
                             field='prompt_id' if body_key == 'prompt' else 'document_id')
        project, episode = candidate['project'], candidate['episode']
        creation_task_id = payload.get('creation_task_id')
        if creation_task_id:
            task = db.get(Entity, creation_task_id)
            if task is None or task.kind != 'drama_creation_task':
                raise DramaError('NOT_FOUND', '创作任务不存在', 404)
            if (task.data.get('project_id') != project.id
                    or task.data.get('episode_id') != episode.id
                    or task.data.get('stage') != stage):
                raise DramaError('SCOPE_MISMATCH', '创作任务与提交的项目、集或阶段不一致')

        rules, skills = self._rules(db, project, stage, line)
        from . import rules as rule_scope
        by_id, by_name = rule_scope.project_maps(self.db, db)
        used_skills, used_items = self._used_skills(db, candidate['row'], stage)
        # 只装入作者实际通过 MCP 读过的技能、采用清单里的技能和规则分段固定参考；
        # 不再把阶段内全部 skill 默认塞进审核上下文。
        referenced = self._referenced_skill_ids(db, creation_task_id, used_skills, rules)
        read_skill_ids = {str(row['resource_id'])
                          for row in (self.sources.read_records(db, creation_task_id)
                                      if creation_task_id else [])
                          if row.get('resource_type') == 'skill' and row.get('resource_id')}
        segment_skill_ids = set()
        for row in rules:
            for values in segment_skill_map(row.data.get('segments')).values():
                segment_skill_ids.update(values)
        stage_skill_ids = {(row.data.get('skill_id') or row.id) for row in skills}
        used_skill_ids = {item.get('skill_id') for item in used_items
                          if item.get('skill_id') and not item.get('converted_to_rule')}
        skills = [row for row in skills
                  if (row.data.get('skill_id') or row.id) in referenced]
        skills = self._read_skill_rows(db, project, skills, referenced,
                                       by_id, by_name, line)
        # 审核时按引用展开父子技能：引用主技能带全部子技能，引用子技能只带该子技能；
        # 子技能取当前版本，不按采用时的组合版本还原。MCP 读取不展开（仅审核展开）。
        skills = _expand_skill_children(db, skills)
        skills.sort(key=lambda row: (priority_value(row.data.get('priority')),
                                     row.created, row.id))
        required = []
        for row in rules:
            required.append({'role': 'required', 'kind': 'rule', 'id': row.id,
                             'title': row.data.get('title'), 'line': line_of(row),
                             'revision': row.data.get('revision') or 1,
                             'timing': row.data.get('timing'),
                             **rule_scope.scope_public(row, by_id, by_name),
                             **rule_scope.segment_public(row.data.get('body')),
                             'segment_skill_ids': segment_skill_map(row.data.get('segments')),
                             'content': row.data.get('body') or ''})
        for row in skills:
            skill_id = row.data.get('skill_id') or row.id
            sources = []
            if skill_id in stage_skill_ids:
                sources.append('stage')
            if skill_id in used_skill_ids:
                sources.append('used')
            if skill_id in read_skill_ids:
                sources.append('read')
            if skill_id in segment_skill_ids:
                sources.append('segment')
            if row.data.get('parent_skill_id') and not sources:
                sources.append('child')
            required.append({'role': 'required', 'kind': 'skill',
                             'id': row.id, 'title': row.data.get('title'),
                             'skill_id': skill_id,
                             'revision': row.data.get('revision') or 1,
                             'line': line_of(row),
                             'usage': 'reference',
                             'sources': sources or ['stage'],
                             'group_iteration': row.data.get('group_iteration') or 1,
                             'keywords': list(row.data.get('keywords') or []),
                             'stage_scope': list(row.data.get('stage_scope') or []),
                             **rule_scope.scope_public(row, by_id, by_name),
                             'files': self._skill_files(row)})
        if used_items:
            known_rules = {item.get('id') for item in required
                           if item.get('kind') == 'rule'}
            known = {item.get('skill_id'): item for item in required
                     if item.get('kind') == 'skill'}
            for item in used_items:
                if item.get('converted_to_rule'):
                    # 已从技能转为必读规则的采用项不再重复装一份；规则本身按必读进入。
                    if item.get('id') not in known_rules:
                        required.append({'role': 'required', 'kind': 'rule',
                                         'id': item.get('id'), 'title': item.get('title'),
                                         'revision': item.get('revision') or 1,
                                         'timing': '创作前必读',
                                         'content': item.get('content') or '',
                                         'usage': 'used',
                                         'sources': ['converted_to_rule']})
                    continue
                current = known.get(item.get('skill_id'))
                if current is not None:
                    current.update({'usage': 'used', 'range': item.get('range') or '',
                                    'purpose': item.get('purpose') or '',
                                    'group_iteration': item.get('group_iteration')
                                    or current.get('group_iteration')})
                else:
                    required.append({'role': 'required', 'kind': 'skill',
                                     **item,
                                     'usage': 'used',
                                     'sources': ['used'],
                                     'files': item.get('files') or []})

        upstream = []
        stale = []
        source_refs = []
        # 节点可配置各自装入哪些上游；组包按本线两个节点允许的上游取并集，
        # 不再固定塞入该阶段的全部上游文档。
        node_upstream = set()
        for kind in ('matrix', 'regression'):
            node_upstream.update(
                (self.flow.node(stage, line, kind) or {}).get('upstream') or [])
        # 原文只在写剧本审核中作为事实依据；导演、分镜、提示词以上游剧本或设计为准。
        if stage == '写剧本':
            source_refs, stale = self._source_upstream(db, episode)
            upstream.extend({'role': 'upstream', 'kind': 'source',
                             **item} for item in source_refs)
        if stage == '导演设计':
            script = self._pick_document(db, episode, 'script',
                                         payload.get('script_document_id'), '剧本')
            if script is None:
                raise DramaError('MISSING_REQUIRED_MATERIAL', '缺少当前采用的剧本，无法审核导演设计',
                                 extra={'missing': ['script']})
            upstream.append({'role': 'upstream', 'kind': 'document', 'id': script.id,
                             'title': script.data.get('title'),
                             'revision': script.data.get('revision') or 0,
                             'content': script.data.get('draft') or ''})
        elif stage == '转分镜':
            script = (self._pick_document(db, episode, 'script',
                                          payload.get('script_document_id'), '剧本')
                      if 'script' in node_upstream else None)
            director = (self._pick_document(db, episode, 'director_design',
                                            payload.get('director_document_id'), '导演设计')
                        if 'director_design' in node_upstream else None)
            if 'script' in node_upstream and script is None:
                raise DramaError('MISSING_REQUIRED_MATERIAL', '缺少当前采用的剧本',
                                 extra={'missing': ['script']})
            if 'director_design' in node_upstream and director is None \
                    and not payload.get('allow_legacy_upstream'):
                raise DramaError('MISSING_REQUIRED_MATERIAL',
                                 '缺少导演设计；旧项目可显式标记沿用既有制作稿',
                                 extra={'missing': ['director_design']})
            if script is not None:
                upstream.append({'role': 'upstream', 'kind': 'document', 'id': script.id,
                                 'title': script.data.get('title'),
                                 'revision': script.data.get('revision') or 0,
                                 'content': script.data.get('draft') or ''})
            if director is not None:
                upstream.append({'role': 'upstream', 'kind': 'document', 'id': director.id,
                                 'title': director.data.get('title'),
                                 'revision': director.data.get('revision') or 0,
                                 'content': director.data.get('draft') or ''})
            elif 'director_design' in node_upstream:
                upstream.append({'role': 'upstream', 'kind': 'exception',
                                 'title': '沿用既有制作稿，未补导演设计',
                                 'content': '用户明确标记旧项目沿用既有制作稿，本包未提供导演设计。'})
        elif stage == '写提示词':
            storyboard = self._pick_document(db, episode, 'storyboard',
                                             payload.get('storyboard_document_id'), '分镜稿')
            if storyboard is not None:
                upstream.append({'role': 'upstream', 'kind': 'document', 'id': storyboard.id,
                                 'title': storyboard.data.get('title'),
                                 'revision': storyboard.data.get('revision') or 0,
                                 'content': storyboard.data.get('draft') or ''})

        doc_nodes = [((self.flow.node(stage, line, kind) or {}).get('project_docs') or {})
                     for kind in ('matrix', 'regression')]
        include_optional = any(cfg.get('required_reading') is False for cfg in doc_nodes)
        include_episode = any('episode' in (cfg.get('scopes') or ['project'])
                              for cfg in doc_nodes)
        exclude_ids = {item.get('id') for item in upstream
                       if item.get('id') and item.get('kind') in ('document', 'handover')}
        if candidate['kind'] == 'document':
            exclude_ids.add(candidate['row'].id)
        required_docs = self._required_project_docs(
            db, project, episode, stage,
            candidate['row'].id if candidate['kind'] == 'document' else '',
            include_optional=include_optional, exclude_ids=exclude_ids)
        for row in required_docs:
            required.append({'role': 'required', 'kind': 'document', 'id': row.id,
                             'title': row.data.get('title'), 'doc_type': row.data.get('type'),
                             'revision': row.data.get('revision') or 0,
                             'content': row.data.get('draft') or '',
                             'applies_to': row.data.get('applies_to') or [],
                             'scope': _doc_scope(row.data),
                             'required_reading': bool(row.data.get('required_reading'))})
        if include_episode:
            # 节点配置允许集内文档进入资料区时才收集；默认不装，避免与候选/上游重复。
            for row in self.db.list(db, 'drama_document'):
                data = row.data or {}
                if row.status == 'deleted' or row.id in exclude_ids:
                    continue
                if _doc_scope(data) != 'episode':
                    continue
                if data.get('episode_id') != episode.id and row.parent != episode.id:
                    continue
                if not _doc_enabled(data):
                    continue
                applies = data.get('applies_to') or []
                if applies and stage not in applies:
                    continue
                required.append({'role': 'required', 'kind': 'document', 'id': row.id,
                                 'title': data.get('title'), 'doc_type': data.get('type'),
                                 'revision': data.get('revision') or 0,
                                 'content': data.get('draft') or '',
                                 'applies_to': applies, 'scope': 'episode',
                                 'required_reading': bool(data.get('required_reading'))})

        handovers = self._handovers(db, project, episode)
        for item in handovers:
            upstream.append({'role': 'upstream', 'kind': 'handover',
                             'episode_id': item['episode_id'],
                             'episode_no': item['episode_no'],
                             'id': item['id'], 'title': item['title'],
                             'revision': item['revision'], 'content': item['content']})

        reads = self._read_items(db, creation_task_id, project)
        # 参考文档清单（声明制）：Agent 保存创作稿时声明参考了哪些项目文档；
        # 声明了才带全文，未声明的项目文档不再按自动读取自动带入。
        reads.extend(self._declared_reference_docs(db, candidate['row'], project, episode))
        attachments = []
        if creation_task_id:
            task = db.get(Entity, creation_task_id)
            attachments = [{'role': 'attachment', 'kind': 'material', **item}
                           for item in (task.data.get('materials') or [])]
        # 项目素材需求一览：审核据此判断“素材缺口是否已按规范登记”，不再凭空报缺。
        asset_requests = []
        for row in self.db.list(db, 'drama_asset_request'):
            if row.status == 'deleted':
                continue
            data = row.data or {}
            if data.get('project_id') != project.id:
                continue
            if data.get('episode_id') and data.get('episode_id') != episode.id:
                continue
            asset_requests.append({
                'role': 'asset_request', 'kind': 'asset_request', 'id': row.id,
                'status': row.status, 'type': data.get('type'),
                'name': data.get('name'), 'need': data.get('need'),
                'owner': data.get('owner'), 'slot': data.get('slot'),
                'priority': data.get('priority'), 'cat1': data.get('cat1'),
                'image_no': data.get('image_no') or '',
                'depends_on': data.get('depends_on') or [],
                'main_image': data.get('main_image') or '',
                'desc': (data.get('desc') or '')[:300],
                # 生图提示词不进入审核；审核只看需求描述、编号、依赖和参考关系。
            })

        if candidate['kind'] == 'document':
            doc = candidate['row']
            candidate_item = {
                'role': 'candidate', 'kind': 'document', 'id': doc.id,
                'type': doc.data.get('type'), 'title': doc.data.get('title'),
                'revision': doc.data.get('revision') or 0,
                'scope': _doc_scope(doc.data),
                'content': doc.data.get('draft') or '',
            }
            if doc.data.get('type') == 'storyboard':
                snapshot = [{'no': row.data.get('no'), 'duration': row.data.get('duration')}
                            for row in self.service_drama().segment_rows(db, episode.id)]
                stored = doc.data.get('segment_snapshot')
                if stored is not None and not self.service_drama()._same_snapshot(stored, snapshot):
                    raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                     '分镜稿与结构化分镜段不一致，不能提交审核', 409,
                                     extra={'document_snapshot': stored,
                                            'segment_snapshot': snapshot})
                candidate_item['segment_snapshot'] = snapshot
        else:
            prompt = candidate['row']
            segment = candidate['segment']
            candidate_item = {
                'role': 'candidate', 'kind': 'prompt', 'id': prompt.id,
                'pid': prompt.data.get('pid'), 'intro': prompt.data.get('intro'),
                'revision': prompt.data.get('revision') or 0,
                'content': prompt.data.get('prompt') or '',
                'segment': {'id': segment.id, 'order': segment.data.get('order'),
                            'no': segment.data.get('no'),
                            'duration': segment.data.get('duration'),
                            'storyboard': segment.data.get('storyboard'),
                            'dialogue': segment.data.get('dialogue')},
                'refs': prompt.data.get('refs') or [],
                'slots': prompt.data.get('slots') or {},
            }
            assets = []
            for asset_id in dict.fromkeys([*(prompt.data.get('refs') or []),
                                           *(prompt.data.get('slots') or {}).values()]):
                asset = db.get(Entity, asset_id) if asset_id else None
                if asset is not None and asset.kind == 'drama_asset' and asset.status != 'deleted':
                    assets.append({'id': asset.id, 'name': asset.data.get('name'),
                                   'type': asset.data.get('type'),
                                   'desc': asset.data.get('desc'),
                                   'status': asset.status,
                                   'has_file': bool(asset.data.get('media_key')
                                                    or asset.data.get('media_id'))})
            candidate_item['assets'] = assets

        package = {
            'stage': stage, 'stage_label': STAGE_LABELS[stage], 'line': line,
            'project': {'id': project.id, 'name': project.data.get('name'),
                        'intro': project.data.get('intro') or project.data.get('desc'),
                        'format': project.data.get('format'),
                        'category': rule_scope.project_category(project),
                        **_hard_rule_facts(stage, project)},
            'episode': {'id': episode.id, 'no': episode.data.get('no'),
                        'title': episode.data.get('title')},
            # 固定资料在前、候选在后：候选每轮会变，放在前面会让后面的上游和
            # 必读资料一起失去缓存；顺序按“稳定在前、变化在后”固定，不做配置。
            'upstream': upstream,
            'required': required,
            'used_skills': used_skills,
            'reads': reads,
            'attachments': attachments,
            'asset_requests': asset_requests,
            'source_decisions': [{'document_id': item.get('document_id'),
                                  'title': item.get('title'), 'purpose': item.get('purpose'),
                                  'ranges': item.get('ranges'), 'decision': item.get('decision')}
                                 for item in source_refs],
            'candidate': candidate_item,
            'stale_sources': stale,
            'missing_note': ('未登记原文来源，按用户原创输入处理'
                             if stage == '写剧本' and not source_refs else None),
        }
        trimmed = self._trim_reference_skills(package)
        if trimmed:
            package['trimmed_skills'] = trimmed
        return {'package': package, 'candidate': candidate, 'line': line,
                'rules': rules, 'skills': skills,
                'has_final_check': any(is_final_check(row) for row in rules),
                'project': project, 'episode': episode}

    def _used_skills(self, db, candidate_row, stage=''):
        """解析并校验采用清单；Skill 编号不存在、未启用、不适用当前阶段或修订不存在时阻断组包。"""
        values = candidate_row.data.get('used_skills') or []
        public, items = [], []
        for value in values:
            if not isinstance(value, dict):
                raise DramaError('INVALID_SKILL_REFERENCE',
                                 '采用清单每项必须是对象', field='used_skills')
            skill_id = str(value.get('skill_id') or '').strip()
            if not skill_id:
                raise DramaError('INVALID_SKILL_REFERENCE',
                                 '采用清单缺少 skill_id', field='used_skills')
            row = next((item for item in alive(self.db.list(db, 'drama_knowledge_item'))
                        if item.data.get('kind') == 'rule'
                        and (item.data.get('skill_id') or item.id) == skill_id), None)
            if row is None:
                raise DramaError('INVALID_SKILL_REFERENCE',
                                 '参考的 Skill 不存在：%s' % skill_id,
                                 field='used_skills', extra={'skill_id': skill_id})
            meta = {'skill_id': skill_id, 'group_iteration': value.get('group_iteration'),
                    'revision': value.get('revision'), 'range': value.get('range') or '',
                    'purpose': value.get('purpose') or ''}
            if row.data.get('type') != 'skill':
                # 技能已转为必读规则：保留采用声明，但不再作为技能重复装包。
                public.append({**meta, 'converted_to_rule': True})
                items.append({**meta, 'id': row.id,
                              'title': row.data.get('title') or skill_id,
                              'revision': row.data.get('revision') or 1,
                              'converted_to_rule': True,
                              'content': row.data.get('body') or '',
                              'files': []})
                continue
            normalized = validate_skill_references(self.service.db, db, [value], stage)[0]
            public.append(normalized)
            revision = int(normalized.get('revision') or 0)
            title = row.data.get('title') or skill_id
            body = row.data.get('body') or ''
            file_values = row.data.get('files') or []
            if revision and revision != int(row.data.get('revision') or 1):
                history = next((item for item in row.data.get('versions') or []
                                if int(item.get('revision') or 0) == revision), None)
                if history is not None:
                    title = history.get('title') or title
                    body = history.get('body') or ''
                    file_values = history.get('files') or []
            items.append({'id': row.id, 'title': title, 'skill_id': skill_id,
                          'revision': revision or row.data.get('revision') or 1,
                          'line': line_of(row),
                          'group_iteration': (normalized.get('group_iteration')
                                              or row.data.get('group_iteration') or 1),
                          'range': normalized.get('range') or '',
                          'purpose': normalized.get('purpose') or '',
                          'status': 'used',
                          'files': skill_files({'body': body, 'files': file_values})})
        return public, items

    def _referenced_skill_ids(self, db, creation_task_id, used_skills, rules):
        """本次审核真正需要的技能编号：采用清单、创作任务读取记录、分段固定参考。"""
        ids = {str(item.get('skill_id')) for item in used_skills or []
               if item.get('skill_id')}
        if creation_task_id:
            for row in self.sources.read_records(db, creation_task_id):
                if row.get('resource_type') == 'skill' and row.get('resource_id'):
                    ids.add(str(row['resource_id']))
        for row in rules or []:
            for values in segment_skill_map(row.data.get('segments')).values():
                ids.update(values)
        return ids

    def _read_skill_rows(self, db, project, skills, referenced, by_id, by_name, line):
        """补入作者通过 MCP 读过、但不在当前阶段过滤结果里的启用技能。"""
        from . import rules as rule_scope
        known = {(row.data.get('skill_id') or row.id) for row in skills}
        missing = referenced - known
        if not missing:
            return skills
        result = list(skills)
        for row in alive(self.db.list(db, 'drama_knowledge_item')):
            if row.data.get('kind') != 'rule' or row.data.get('type') != 'skill':
                continue
            skill_id = row.data.get('skill_id') or row.id
            if skill_id not in missing or not skill_enabled(row):
                continue
            if line_of(row) not in (line, 'both'):
                continue
            if not rule_scope.applies(row, project, by_id, by_name):
                continue
            result.append(row)
        return result

    def _package_bytes(self, package):
        return len(json.dumps(package, ensure_ascii=False).encode('utf-8'))

    def _trim_flexible(self, package, over_limit):
        """容量不足时的裁剪顺序（已确认口径）：

        先删创作时读取的项目资料/可自由规划的项目文档；再裁非采用的参考 Skill；
        规则、原文、剧本、导演设计、分镜稿、候选、采用技能、问题/建议清单不删；
        裁完仍超限由调用方阻断，不静默截断正文。
        """
        trimmed = []
        while over_limit():
            reads = [item for item in package.get('reads') or []
                     if item.get('resource_type') == 'document']
            if reads:
                item = reads[-1]
                package['reads'] = [value for value in package.get('reads') or []
                                    if value is not item]
                trimmed.append({'kind': 'read', 'resource_type': 'document',
                                'title': item.get('title')})
                continue
            candidates = [item for item in package.get('required') or []
                          if item.get('kind') == 'skill' and item.get('usage') != 'used']
            if not candidates:
                break
            item = candidates[-1]
            package['required'] = [value for value in package.get('required') or []
                                   if value is not item]
            trimmed.append({'kind': 'skill', 'skill_id': item.get('skill_id'),
                            'title': item.get('title')})
        return trimmed

    def _trim_reference_skills(self, package):
        """超出字节上限时按已确认顺序裁剪：先创作读取的项目资料，再裁参考 Skill。"""
        limit = int((self.service.config.get('drama') or {}).get(
            'review_package_bytes', 1200000))
        return self._trim_flexible(
            package, lambda: self._package_bytes(package) > limit)

    def service_drama(self):
        from .service import DramaService
        return DramaService(self.service)

    # ------------------------------------------------------------ 节点资料过滤
    @staticmethod
    def _upstream_allowed(item, allowed):
        kind = item.get('kind')
        if kind == 'source':
            return 'source' in allowed
        if kind == 'handover':
            return 'handover' in allowed
        if kind == 'exception':
            return 'director_design' in allowed
        if kind == 'document':
            doc_type = item.get('type')
            return ((doc_type == 'script' and 'script' in allowed)
                    or (doc_type == 'director_design' and 'director_design' in allowed)
                    or (doc_type == 'storyboard' and 'storyboard' in allowed))
        return True

    def _filter_package(self, package, node):
        """按节点策略生成步骤资料包：移除禁用的上游、文档、读取记录与清单来源。

        完整资料包保持不变（仍存入审核记录）；只有消息拼装使用过滤后的副本。
        """
        stage = package.get('stage')
        clone = dict(package)
        allowed = set(node.get('upstream') or [])
        clone['upstream'] = [item for item in package.get('upstream') or []
                             if self._upstream_allowed(item, allowed)]
        if 'source' not in allowed:
            clone.pop('source_decisions', None)
            clone.pop('stale_sources', None)
            clone['missing_note'] = None
        rules_mode = node.get('rules') or 'full'
        skill_cfg = node.get('skills') or {}
        skill_sources = set(skill_cfg.get('sources') or [
            'stage', 'used', 'read', 'segment', 'converted_to_rule'])
        docs_cfg = node.get('project_docs') or {}
        required = []
        for item in package.get('required') or []:
            kind = item.get('kind')
            if kind == 'rule':
                if rules_mode == 'none':
                    continue
                flags = set(item.get('sources') or [])
                if flags and not (flags & skill_sources):
                    continue
                required.append(item)
            elif kind == 'skill':
                if skill_cfg.get('mode') == 'none':
                    continue
                flags = set(item.get('sources') or [])
                if 'child' in flags:
                    # 纯子技能随父技能展开装入，只受 include_children 控制；
                    # 子技能若同时被采用/读取/分段引用，则按其自身来源判断。
                    non_child = flags - {'child'}
                    if not non_child:
                        if not skill_cfg.get('include_children', True):
                            continue
                        required.append(item)
                        continue
                    flags = non_child
                if flags and not (flags & skill_sources):
                    continue
                required.append(item)
            elif kind == 'document':
                if not docs_cfg.get('enabled', True):
                    continue
                if docs_cfg.get('required_reading', True) and not item.get('required_reading'):
                    continue
                scopes = docs_cfg.get('scopes') or ['project']
                if item.get('scope') and item.get('scope') not in scopes:
                    continue
                types = docs_cfg.get('types') or []
                if types and item.get('doc_type') not in types:
                    continue
                if docs_cfg.get('applies_to_stage', True):
                    applies = item.get('applies_to') or []
                    if applies and stage not in applies:
                        continue
                required.append(item)
            else:
                required.append(item)
        clone['required'] = required
        if not node.get('creation_reads', True):
            declared_assets = [item for item in clone.pop('reads', [])
                               if item.get('resource_type') == 'asset_profile' and item.get('declared')]
            if declared_assets:
                clone['reads'] = declared_assets
        if not node.get('attachments', True):
            clone.pop('attachments', None)
        if not node.get('asset_requests', True):
            clone.pop('asset_requests', None)
        return clone

    def _node_manifest(self, stage, line, step, node, package):
        """单个步骤实际装入的资料区说明，写入审核记录便于回溯核对。"""
        required = package.get('required') or []
        return {
            'type': step['type'], 'round': step['round'],
            'matrix_round': step['matrix_round'],
            'rules': node.get('rules'), 'skill_mode': (node.get('skills') or {}).get('mode'),
            'upstream': [item.get('kind') for item in package.get('upstream') or []],
            'rule_count': sum(1 for item in required if item.get('kind') == 'rule'),
            'skill_count': sum(1 for item in required if item.get('kind') == 'skill'),
            'doc_count': sum(1 for item in required if item.get('kind') == 'document'),
            'read_count': len(package.get('reads') or []),
            'attachment_count': len(package.get('attachments') or []),
            'asset_request_count': len(package.get('asset_requests') or []),
            'issues': node.get('issues'), 'suggestions': node.get('suggestions'),
            'previous_round_issues': node.get('previous_round_issues'),
            'rule_changes': node.get('rule_changes'),
            'merge_requests': node.get('merge_requests'),
        }

    # ------------------------------------------------------------ 容量
    def _line_trim_mode(self, stage, line):
        """该阶段该线所有节点都要求不裁剪时返回 none，否则按既有顺序裁剪。"""
        modes = [((self.flow.node(stage, line, kind) or {}).get('skills') or {}).get('trim')
                 for kind in ('matrix', 'regression')]
        modes = [mode for mode in modes if mode]
        return 'none' if modes and all(mode == 'none' for mode in modes) else 'flexible_first'

    def measure(self, db, package, resolved, trim_mode='flexible_first'):
        text = json.dumps(package, ensure_ascii=False)
        size = len(text.encode('utf-8'))
        limit = int((self.service.config.get('drama') or {}).get(
            'review_package_bytes', 1200000))
        estimated = _tokens_for(text)
        params = (resolved or {}).get('params') or {}
        context = int(params.get('context_tokens') or 0)
        output = int(params.get('max_output_tokens') or 0)
        # 超出模型上下文时按已确认顺序裁剪：先创作读取的项目资料，再裁参考 Skill；
        # 保留必读规则与采用清单；裁完仍超才阻断，不截断正文。
        package.setdefault('trimmed_skills', [])
        package.setdefault('trimmed_reads', [])
        if trim_mode == 'none':
            # 节点配置为不裁剪：保留完整资料包，超限直接阻断。
            trimmed = []
        else:
            trimmed = self._trim_flexible(
                package, lambda: context and _tokens_for(json.dumps(package, ensure_ascii=False))
                + output >= context)
        for item in trimmed:
            key = 'trimmed_reads' if item.get('kind') == 'read' else 'trimmed_skills'
            entry = ({'title': item.get('title')} if item.get('kind') == 'read'
                     else {'skill_id': item.get('skill_id'), 'title': item.get('title')})
            if entry not in package[key]:
                package[key].append(entry)
        text = json.dumps(package, ensure_ascii=False)
        size = len(text.encode('utf-8'))
        estimated = _tokens_for(text)
        breakdown = []
        for key in ('candidate', 'upstream', 'required', 'reads', 'attachments',
                    'asset_requests'):
            value = package.get(key)
            chars = len(json.dumps(value, ensure_ascii=False).encode('utf-8'))
            breakdown.append({'section': key, 'bytes': chars,
                              'tokens': _tokens_for(json.dumps(value, ensure_ascii=False))})
        result = {'bytes': size, 'estimated_tokens': estimated,
                  'context_tokens': context or None,
                  'output_tokens': output or None,
                  'package_limit_bytes': limit, 'breakdown': breakdown}
        if size > limit:
            raise DramaError('CONTEXT_OVER_BUDGET',
                             '审核资料超过单包上限，未调用模型、未扣除次数',
                             409, extra={'measure': result})
        if not context:
            raise DramaError('REVIEW_MODEL_CAPACITY_MISSING',
                             '审核模型未声明上下文容量，无法计量资料包；未调用模型',
                             409, extra={'measure': result})
        if estimated + output >= context:
            raise DramaError('CONTEXT_OVER_BUDGET',
                             '审核资料约 %d tokens，加输出预留 %d 超过模型容量 %d；'
                             '未截断、未调用模型、未扣除次数' % (estimated, output, context),
                             409, extra={'measure': result})
        return result

    @staticmethod
    def preview_item(item):
        clone = dict(item)
        for key in ('content',):
            if key in clone and isinstance(clone[key], str):
                clone['chars'] = len(clone[key])
                clone[key] = clone[key][:MAX_PREVIEW_CHARS]
                clone['content_truncated'] = clone['chars'] > MAX_PREVIEW_CHARS
        if 'files' in clone:
            clone['files'] = [{'name': entry.get('name'),
                               'chars': len(str(entry.get('content') or ''))}
                              for entry in clone['files']]
        return clone

    def preview(self, db, package, measure, status=None, review=None):
        rules = [item for item in package.get('required') or []
                 if item.get('kind') == 'rule']
        skills = [item for item in package.get('required') or []
                  if item.get('kind') == 'skill']
        line = package.get('line') or 'rule'
        plan = call_plan(rules, skills, line)
        matrix = [item for item in rules if rule_role(item) == 'matrix'
                  and item.get('matrix_segments')]
        return {
            'stage': package.get('stage'), 'line': line,
            'project': package.get('project'), 'episode': package.get('episode'),
            'candidate': self.preview_item(package.get('candidate') or {}),
            'upstream': [self.preview_item(item) for item in package.get('upstream') or []],
            'required': [self.preview_item(item) for item in package.get('required') or []],
            'reads': [self.preview_item(item) for item in package.get('reads') or []],
            'attachments': [self.preview_item(item)
                            for item in package.get('attachments') or []],
            'used_skills': package.get('used_skills') or [],
            'trimmed_skills': package.get('trimmed_skills') or [],
            'source_decisions': package.get('source_decisions') or [],
            'stale_sources': package.get('stale_sources') or [],
            'matrix': {
                'calls': len(plan),
                'segment_count': sum(len(item['matrix_segments']) for item in matrix),
                'rules': [{'id': item.get('id'), 'title': item.get('title'),
                           'role': rule_role(item),
                           'segment_status': item.get('segment_status'),
                           'segments': [segment.get('title')
                                        for segment in item.get('matrix_segments') or []]}
                          for item in rules],
            },
            'missing_note': package.get('missing_note'),
            'measure': measure,
            'status': status or 'ready',
            'review': review,
            'note': '一次性资料包由服务端组装；审核员不再检索。资料缺失、版本冲突或超限会在调用前阻断。',
        }

    # ------------------------------------------------------------ 额度与提交
    def _reviews(self, db, key):
        rows = [row for row in self.db.list(db, REVIEW_KIND)
                if row.status != 'deleted' and row.data.get('work_key') == key]
        rows.sort(key=lambda row: (row.data.get('attempt') or 0, row.created))
        return rows

    @staticmethod
    def _regression_count(rows):
        """历史已执行的回归步骤次数；失败与不可解析的尝试同样计为已用。

        旧记录的回归结果是单个对象记 1 次；新记录按步骤保存为数组，按长度计。
        """
        total = 0
        for row in rows:
            data = row.data
            value = data.get('regression')
            if isinstance(value, list):
                # 技术故障/不可解析的回归没有形成结论，不消耗回归步骤。
                total += len([item for item in value if isinstance(item, dict)
                              and item.get('status') not in ('error', 'unparsed')])
            elif value:
                total += 1
            elif data.get('regression_legacy'):
                total += 1
        return total

    @staticmethod
    def _skipped_regressions(rows):
        """历史中已跳过（没有未关闭事项）的回归步骤数。

        跳过的回归不调用模型，但该步骤已经消费；不计数会让下一次提交
        回到同一回归前，重复执行后面的矩阵。
        """
        total = 0
        for row in rows:
            for step in row.data.get('flow_steps') or []:
                if (isinstance(step, dict) and step.get('type') == 'regression'
                        and step.get('status') == 'skipped'):
                    total += 1
        return total

    @staticmethod
    def _flow_counts(rows):
        """历史里已消费的矩阵数与回归步骤数（含跳过）。"""
        return (len([row for row in rows
                     if row.data.get('counted') and row.data.get('matrix_ran', True)]),
                StageReviewService._regression_count(rows)
                + StageReviewService._skipped_regressions(rows))

    @staticmethod
    def _flow_position(steps, matrix_count, regression_count):
        """按配置步骤表和历史计数推导本次提交从哪一步开始。

        依次消耗步骤表中的矩阵/回归额度，遇到额度不足的步骤类型即停；
        停下的位置就是本次提交的第一个待执行步骤。
        """
        position = 0
        matrices, regressions = int(matrix_count or 0), int(regression_count or 0)
        for step in steps:
            if step['type'] == 'matrix' and matrices > 0:
                matrices -= 1
            elif step['type'] == 'regression' and regressions > 0:
                regressions -= 1
            else:
                break
            position += 1
        return position

    def _reuse(self, db, key, fingerprint):
        for row in reversed(self._reviews(db, key)):
            if (row.data.get('fingerprint') == fingerprint
                    and row.data.get('status') in ('passed', 'failed')):
                return row
        return None

    @staticmethod
    def _latest_exhausted(history_rows):
        """额度用尽后已给出的结束结论；存在时再次提交直接返回它。"""
        for row in reversed(history_rows):
            data = row.data
            if data.get('status') not in ('passed', 'failed'):
                continue
            if data.get('rounds_exhausted') or rounds_state(data)['exhausted']:
                return row
        return None

    def _line_has_final_check(self, db, payload):
        """只按项目与阶段判断该审核线是否有最后检查规则，不组包、不校验上游内容。"""
        stage = payload.get('stage')
        line = str(payload.get('line') or 'rule').strip()
        if stage not in STAGES or line not in LINES:
            return None
        candidate = self._candidate(db, payload, stage)
        rules, _ = self._rules(db, candidate['project'], stage, line)
        return any(is_final_check(row) for row in rules)

    @staticmethod
    def _skipped_submit(stage, line):
        return {
            'stage': stage, 'line': line, 'status': 'skipped', 'triggered': False,
            'review_id': None,
            'reason': '本阶段没有该审核线的最后检查规则，未触发审核',
            'issues': [], 'suggestions': [], 'open_suggestions': [],
            'suggestion_summary': {}, 'rounds_exhausted': False,
            'can_submit_review': False, 'next_action': '',
        }

    def prepare(self, db, payload):
        if getattr(self, 'harness_reviews', None):
            return self.harness_reviews.handoff_review(db, payload)
        stage = payload.get('stage')
        line = str(payload.get('line') or 'rule').strip()
        # 写提示词建议线是产品层禁用：即使存在建议规则也不触发，不组包不调模型。
        if stage == PROMPT_STAGE and line == 'suggestion':
            return self._skipped_preview(db, payload, stage, line)
        if self._line_has_final_check(db, payload) is False:
            return self._skipped_preview(db, payload, stage, line)
        built = self.build(db, payload)
        if not built['has_final_check']:
            return self._skipped_preview(db, payload, stage, line)
        resolved = LLMServices(self.service).resolve(db, 'review')
        if resolved is None:
            raise DramaError('REVIEW_MODEL_UNCONFIGURED',
                             '审核模型未配置或不可用，不能组包提交；请先在系统设置的语言模型页绑定审核模型',
                             409)
        measure = self.measure(db, built['package'], resolved,
                               trim_mode=self._line_trim_mode(
                                   payload.get('stage'), str(payload.get('line') or 'rule')))
        preview = self.preview(db, built['package'], measure)
        preview['triggered'] = True
        # 流程预览：按历史进度给出本次提交将执行的剩余步骤与节点资料说明。
        stage_, line_ = built['package']['stage'], built['line']
        identity = built['candidate']['row'].id
        key = work_key(built['project'].id, built['episode'].id, stage_, identity, line_)
        history = self._reviews(db, key)
        steps = self.flow.steps(stage_, line_)
        matrix_count, regression_count = self._flow_counts(history)
        position = self._flow_position(steps, matrix_count, regression_count)
        remaining = [{'type': step['type'], 'round': step['round'],
                      'matrix_round': step['matrix_round']}
                     for step in steps[position:]]
        current_round = steps[position]['round'] if position < len(steps) else None
        current_steps = [{'type': step['type'], 'round': step['round'],
                          'matrix_round': step['matrix_round']}
                         for step in steps[position:] if step['round'] == current_round]
        later_steps = [{'type': step['type'], 'round': step['round'],
                        'matrix_round': step['matrix_round']}
                       for step in steps[position:] if step['round'] != current_round]
        preview['flow'] = {
            'version': self.flow.version, 'policy_hash': self.flow.policy_hash,
            'position': position, 'rounds_total': len(self.flow.line(stage_, line_).rounds),
            'current_round': current_round,
            'current_round_steps': current_steps,
            'later_round_steps': later_steps,
            # 兼容旧调用：remaining_steps 是当前位置之后的全部步骤，不表示一次提交全部执行。
            'remaining_steps': remaining,
            'node_manifest': self.flow.manifest(stage_, line_),
        }
        return preview

    def _skipped_preview(self, db, payload, stage, line):
        """该审核线没有最后检查规则：不组装规则、不调模型，也不生成审核记录。"""
        from . import rules as rule_scope
        candidate = self._candidate(db, payload, stage)
        row = candidate['row']
        if candidate['kind'] == 'prompt':
            item = {'role': 'candidate', 'kind': 'prompt', 'id': row.id,
                    'pid': row.data.get('pid'), 'intro': row.data.get('intro'),
                    'revision': row.data.get('revision') or 0,
                    'content': row.data.get('prompt') or ''}
        else:
            item = {'role': 'candidate', 'kind': 'document', 'id': row.id,
                    'type': row.data.get('type'), 'title': row.data.get('title'),
                    'revision': row.data.get('revision') or 0,
                    'content': row.data.get('draft') or ''}
        project, episode = candidate['project'], candidate['episode']
        return {
            'stage': stage, 'line': line,
            'project': {'id': project.id, 'name': project.data.get('name'),
                        'intro': project.data.get('intro') or project.data.get('desc'),
                        'format': project.data.get('format'),
                        'category': rule_scope.project_category(project)},
            'episode': {'id': episode.id, 'no': episode.data.get('no'),
                        'title': episode.data.get('title')},
            'candidate': self.preview_item(item),
            'upstream': [], 'required': [], 'reads': [], 'attachments': [],
            'used_skills': [], 'trimmed_skills': [], 'source_decisions': [],
            'stale_sources': [],
            'matrix': {'calls': 0, 'segment_count': 0, 'rules': []},
            'measure': None, 'status': 'skipped', 'triggered': False,
            'reason': '本阶段没有该审核线的最后检查规则，未触发审核',
            'note': '未触发审核：知识库中该阶段没有该审核线的最后检查规则。',
        }

    def submit(self, db, payload):
        if getattr(self, 'harness_reviews', None):
            return self.harness_reviews.handoff_review(db, payload, submit=True)
        stage = payload.get('stage')
        line = str(payload.get('line') or 'rule').strip()
        # 写提示词建议线是产品层禁用：即使存在建议规则也不触发，不组包不调模型。
        if stage == PROMPT_STAGE and line == 'suggestion':
            return self._skipped_submit(stage, line)
        if self._line_has_final_check(db, payload) is False:
            return self._skipped_submit(stage, line)
        built = self.build(db, payload)
        package = built['package']
        stage = package['stage']
        line = built['line']
        if not built['has_final_check']:
            return self._skipped_submit(stage, line)
        candidate = built['candidate']
        episode, project = built['episode'], built['project']
        identity = candidate['row'].id
        key = work_key(project.id, episode.id, stage, identity, line)

        if package.get('stale_sources'):
            raise DramaError('SOURCE_REF_STALE',
                             '来源引用区间内容已变化，请先核对版本与行号', 409,
                             extra={'refs': package['stale_sources']})

        resolved = LLMServices(self.service).resolve(db, 'review')
        if resolved is None:
            raise DramaError('REVIEW_MODEL_UNCONFIGURED',
                             '审核模型未配置或不可用；未提交、未扣除次数', 409)
        measure = self.measure(db, package, resolved,
                               trim_mode=self._line_trim_mode(package.get('stage'), line))
        fingerprint = _sha({
            'package': package,
            'rules': [{'id': row.id, 'revision': row.data.get('revision') or 1}
                      for row in built['rules']],
            'model': {'binding': resolved['binding_id'],
                      'revision': resolved['binding_revision'],
                      'service': resolved['service_id'], 'model': resolved['model_id']},
        })
        reused = self._reuse(db, key, fingerprint)
        if reused is not None:
            review = self.review_summary(reused)
            review['reused'] = True
            if line == 'suggestion' and 'open_suggestions' not in reused.data:
                review['open_suggestions'] = self._pending_suggestions(
                    db, project.id, episode.id, stage)
            if rounds_state(reused.data)['exhausted']:
                # 额度已用尽时同一正文再次提交：明确告知这是结束结论，不用再提交。
                review['already_finished'] = True
            return review

        history_rows = self._reviews(db, key)
        attempts = len([row for row in history_rows
                        if row.data.get('counted') or row.data.get('regression_only')])
        matrix_count, regression_count = self._flow_counts(history_rows)
        limit = self.flow.matrix_limit(stage)
        steps = self.flow.steps(stage, line)
        position = self._flow_position(steps, matrix_count, regression_count)
        flow_done = position >= len(steps)
        flow_round, flow_step_index = position_round_step(steps, position)
        queued_ahead = len([row for row in self.db.list(db, REVIEW_KIND)
                            if row.data.get('status') == 'queued'])
        common = {
            'work_key': key, 'stage': stage, 'line': line,
            'project_id': project.id, 'episode_id': episode.id, 'identity': identity,
            'queue_position': queued_ahead + 1,
            'candidate_kind': candidate['kind'],
            'document_id': identity if candidate['kind'] == 'document' else '',
            'prompt_id': identity if candidate['kind'] == 'prompt' else '',
            'candidate_revision': package['candidate'].get('revision'),
            'fingerprint': fingerprint, 'measure': measure,
            'created_at': now_iso(), 'attempt': attempts + 1,
            'matrix_count': matrix_count,
            'skip_regression': False,
            'regression_used': regression_count,
            'regression_limit': self.flow.regression_limit(stage, line),
            'flow_version': self.flow.version,
            'flow_policy_hash': self.flow.policy_hash,
            'flow_round': flow_round, 'flow_step_index': flow_step_index,
            'node_manifest': self.flow.manifest(stage, line),
        }
        coverage_ok = self._coverage_ok(db, key, '')
        if matrix_count >= limit and (flow_done or not coverage_ok):
            finished = self._latest_exhausted(history_rows)
            if finished is not None:
                # 流程已用尽的再次提交：原样返回结束结论，不再新增审核、不再调模型。
                result = self.review_summary(finished)
                result['reused'] = True
                result['already_finished'] = True
                return result
            return self._finish_matrix_limit(db, common, package, line, coverage_ok)
        # 建议线在排队时就把未确认清单和统计带回，脚本不用再查建议库才知道要响应什么。
        suggestion_state = {}
        if line == 'suggestion':
            suggestion_state = {
                'open_suggestions': self._pending_suggestions(
                    db, project.id, episode.id, stage),
                'suggestion_summary': self.suggestion_summary(package, db)}
        row = self.db.add(db, REVIEW_KIND, {
            **common, 'status': 'queued', 'counted': True,
            'model': {'service_id': resolved['service_id'],
                      'service_name': resolved['service_name'],
                      'endpoint': resolved['endpoint'],
                      'key_ref': resolved.get('key_ref'),
                      'model_id': resolved['model_id'], 'model': resolved['model'],
                      'provider': resolved['provider'],
                      'binding_id': resolved['binding_id'],
                      'binding_revision': resolved['binding_revision'],
                      'params': resolved['params']},
            'package': package, 'issues': [], 'bypass': '', 'reason': '',
            'session_id': new_session_id(), 'suggestions': [],
            **suggestion_state,
        }, 'queued', parent=identity)
        self._publish_stage(db, candidate, stage, row)
        if self.reviewer is None and self.service.simulation:
            return self._finish_bypass(db, {**common, 'id': row.id}, 'simulation',
                                       '模拟模式未调用审核模型，仅完成本地组包与额度演练',
                                       counted=False, package=package, existing=row)
        # 入队由调用方在事务提交后触发，避免工作线程读到未提交记录。
        return self.review_summary(row)

    def enqueue(self, review_id):
        self.jobs.put(review_id)

    def _finish_matrix_limit(self, db, common, package, line, coverage_ok):
        """流程用尽：不再调用模型。按放行口径判定，阻断项未关闭则失败。"""
        stage = common.get('stage') or package.get('stage') or ''
        blocking = self.flow.release_blocking(stage, line)
        blocked = lambda items: any(str(item.get('severity') or '').strip().upper() in blocking
                                    for item in items if isinstance(item, dict))
        if line == 'suggestion':
            summary = self.suggestion_summary(package)
            opened = self._open_suggestions(package)
            passed = coverage_ok and not blocked(opened)
            reason = '' if passed else (
                '审核额度已用尽，仍有从未成功审核的分段' if not coverage_ok
                else '审核额度已用尽，仍有 %s 建议未确认，请转人工处理'
                     % '/'.join(sorted(blocking)))
            data = {**common, 'status': 'passed' if passed else 'failed',
                    'counted': False, 'matrix_ran': False, 'regression_only': True,
                    'regression_passed': passed, 'released': passed,
                    'bypass': '', 'issues': [], 'suggestion_summary': summary,
                    'suggestions': [], 'open_suggestions': list(opened),
                    'rounds_exhausted': True,
                    'released_with_issues': (list(opened) if passed else []),
                    'reason': reason, 'finished_at': now_iso()}
        else:
            opened = self._open_issues(package)
            passed = coverage_ok and not blocked(opened)
            issues = [{key: row.get(key) for key in
                       ('severity', 'type', 'location', 'problem', 'fix')}
                      for row in opened]
            if passed:
                reason = ('审核额度已用尽，本阶段已放行，可进入下一步；剩余 %d 条问题只作记录，'
                          '不再要求继续修改，问题库中保持未关闭、不会被自动关闭。'
                          '正文仍可整篇上传，但重新上传不会再触发审核，'
                          '再次提交审核只会返回本结论' % len(issues))
            elif not coverage_ok:
                reason = '审核额度已用尽，仍有从未成功审核的分段，请转人工处理'
            else:
                reason = ('审核额度已用尽，仍有 %s 未关闭，请转人工处理；'
                          '不要再提交审核' % '/'.join(sorted(blocking)))
            data = {**common, 'status': 'passed' if passed else 'failed',
                    'counted': False, 'matrix_ran': False, 'regression_only': True,
                    'regression_passed': passed, 'released': passed,
                    'bypass': '', 'issues': issues,
                    'suggestions': [], 'open_suggestions': [],
                    'rounds_exhausted': True,
                    'released_with_issues': (issues if passed else []),
                    'suggestion_summary': self.suggestion_summary(package),
                    'reason': reason, 'finished_at': now_iso()}
        row = self.db.add(db, REVIEW_KIND, data, data['status'],
                          parent=common.get('identity'))
        if common.get('document_id'):
            doc = db.get(Entity, common['document_id'])
            if doc is not None:
                self._publish_text(db, doc, data['status'], row.id, data.get('stage'),
                                   data.get('reason') or '')
        elif common.get('prompt_id'):
            prompt = db.get(Entity, common['prompt_id'])
            if prompt is not None:
                self._publish_prompt(db, prompt, data['status'], row.id,
                                     data.get('stage'), data.get('reason') or '')
        return self.review_summary(row)

    def _finish_bypass(self, db, common, code, reason, counted, package, existing=None):
        row = existing
        data = {**common, 'status': 'bypass', 'counted': bool(counted),
                'bypass': code, 'reason': reason, 'issues': [], 'package': package,
                'finished_at': now_iso()}
        if (common.get('line') or 'rule') == 'suggestion':
            data['suggestions'] = []
            data['open_suggestions'] = self._pending_suggestions(
                db, common.get('project_id'), common.get('episode_id'),
                common.get('stage'))
            data['suggestion_summary'] = self.suggestion_summary(package, db)
        if row is not None:
            self.db.change(row, {**row.data, **data}, 'bypass')
        else:
            row = self.db.add(db, REVIEW_KIND, data, 'bypass',
                              parent=common.get('identity'))
        if common.get('document_id'):
            doc = db.get(Entity, common['document_id'])
            if doc is not None:
                self._publish_text(db, doc, 'bypass', row.id, common['stage'], reason)
        elif common.get('prompt_id'):
            prompt = db.get(Entity, common['prompt_id'])
            if prompt is not None:
                self._publish_prompt(db, prompt, 'bypass', row.id, common['stage'], reason)
        return {**self.review_summary(row), 'bypass': code, 'reason': reason}

    def _finish_error(self, db, common, code, reason, package, existing=None):
        """技术故障：记录 error、不消耗流程步骤，下次提交仍从同一步开始。

        与 bypass 的区别：bypass 是政策放行（模拟、额度到顶、未配置），
        error 是本次没有拿到可用审核结论，不能当作已审过。
        """
        row = existing
        data = {**common, 'status': 'error', 'counted': False,
                'matrix_ran': False, 'regression_only': False,
                'bypass': '', 'error_code': code, 'error': reason,
                'reason': reason, 'issues': [], 'package': package,
                'finished_at': now_iso()}
        if (common.get('line') or 'rule') == 'suggestion':
            data['suggestions'] = []
            data['open_suggestions'] = self._pending_suggestions(
                db, common.get('project_id'), common.get('episode_id'),
                common.get('stage'))
            data['suggestion_summary'] = self.suggestion_summary(package, db)
        if row is not None:
            self.db.change(row, {**row.data, **data}, 'error')
        else:
            row = self.db.add(db, REVIEW_KIND, data, 'error',
                              parent=common.get('identity'))
        if common.get('document_id'):
            doc = db.get(Entity, common['document_id'])
            if doc is not None:
                self._publish_text(db, doc, 'error', row.id, common['stage'], reason)
        elif common.get('prompt_id'):
            prompt = db.get(Entity, common['prompt_id'])
            if prompt is not None:
                self._publish_prompt(db, prompt, 'error', row.id, common['stage'], reason)
        return {**self.review_summary(row), 'error_code': code, 'reason': reason}

    def _publish_stage(self, db, candidate, stage, row):
        data = {**candidate['row'].data, 'stage_review': {
            'review_id': row.id, 'stage': stage, 'status': 'reviewing',
            'fingerprint': row.data.get('fingerprint'),
            'attempt': row.data.get('attempt'), 'updated_at': now_iso()}}
        self.db.change(candidate['row'], data, candidate['row'].status)
        if candidate['kind'] == 'prompt':
            self._publish_prompt(db, candidate['row'], 'reviewing', row.id, stage, '')

    @staticmethod
    def _publish_text(db, doc, status, review_id, stage, reason=''):
        data = {**doc.data, 'stage_review': {
            'review_id': review_id, 'stage': stage, 'status': status,
            'reason': reason, 'updated_at': now_iso()}}
        if status in ('passed', 'bypass'):
            data['submitted_stage'] = stage
            data['submitted_at'] = now_iso()
        Database.change(doc, data, doc.status)

    @staticmethod
    def _publish_prompt(db, prompt, status, review_id, stage, reason=''):
        data = {**prompt.data, 'stage_review': {
            'review_id': review_id, 'stage': stage, 'status': status,
            'reason': reason, 'updated_at': now_iso()}}
        Database.change(prompt, data, prompt.status)

    def review_summary(self, row):
        data = row.data
        state = rounds_state(data)
        return {'id': row.id, 'work_key': data.get('work_key'),
                'stage': data.get('stage'), 'stage_label': STAGE_LABELS.get(data.get('stage')),
                'line': data.get('line') or 'rule',
                'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
                'document_id': data.get('document_id'),
                'prompt_id': data.get('prompt_id'),
                'status': data.get('status') or row.status,
                'queued': (data.get('status') or row.status) == 'queued',
                'queue_position': data.get('queue_position'),
                'attempt': data.get('attempt'), 'counted': bool(data.get('counted')),
                'matrix_count': int(data.get('matrix_count') or 0),
                'matrix_round': data.get('matrix_round'),
                'matrix_ran': bool(data.get('matrix_ran')),
                'regression_only': bool(data.get('regression_only')),
                'regression_used': int(data.get('regression_used') or 0),
                'regression_limit': int(data.get('regression_limit') or 0),
                'rounds': state,
                'rounds_exhausted': state['exhausted'],
                'can_submit_review': not state['exhausted'],
                # S13：本轮通过（本次矩阵判定）与最终放行（released）分开显示。
                'round_passed': (bool(data['round_passed'])
                                 if 'round_passed' in data else None),
                'flow': {'version': data.get('flow_version'),
                         'policy_hash': data.get('flow_policy_hash'),
                         'round': data.get('flow_round'),
                         'step_index': data.get('flow_step_index'),
                         'steps': list(data.get('flow_steps') or []),
                         'node_manifests': list(data.get('node_manifests') or [])},
                'next_action': rounds_next_action({
                    **(data or {}),
                    'status': data.get('status') or row.status}),
                'skip_regression': bool(data.get('skip_regression')),
                'released_with_issues': list(data.get('released_with_issues') or []),
                'released': bool(data.get('released')),
                'suggestions': list(data.get('suggestions') or []),
                'open_suggestions': list(data.get('open_suggestions') or []),
                'suggestion_summary': data.get('suggestion_summary') or {},
                'partial': bool(data.get('partial')),
                'failed_calls': list(data.get('failed_calls') or []),
                'covered_calls': list(data.get('covered_calls') or []),
                'total_calls': int(data.get('total_calls') or 0),
                'matrix_total': int(data.get('matrix_total') or 0),
                'issues': list(data.get('issues') or []),
                'bypass': data.get('bypass') or '', 'reason': data.get('reason') or '',
                'error': data.get('error') or '',
                'error_code': data.get('error_code') or '',
                'measure': data.get('measure'), 'usage': data.get('usage'),
                'usage_total': data.get('usage_total') or {},
                'round': data.get('round') or data.get('attempt'),
                'calls': list(data.get('calls') or []),
                'regression': data.get('regression') or [],
                'model': data.get('model'),
                'fingerprint': data.get('fingerprint'),
                'created_at': data.get('created_at') or '',
                'finished_at': data.get('finished_at') or '',
                'stale': data.get('status') == 'stale'}

    def list_reviews(self, db, payload):
        rows = [row for row in self.db.list(db, REVIEW_KIND) if row.status != 'deleted']
        for key in ('project_id', 'episode_id', 'stage', 'document_id', 'prompt_id'):
            if payload.get(key):
                rows = [row for row in rows if row.data.get(key) == payload[key]]
        rows.sort(key=lambda row: row.created, reverse=True)
        return [self.review_summary(row) for row in rows]

    def detail(self, db, review_id):
        row = db.get(Entity, review_id)
        if row is None or row.kind != REVIEW_KIND:
            raise DramaError('NOT_FOUND', '审核记录不存在', 404)
        result = self.review_summary(row)
        if ((row.data.get('line') or 'rule') == 'suggestion'
                and 'open_suggestions' not in row.data):
            # 旧记录没有存过清单，读详情时补一次实时数据，避免再去建议库二次查询。
            result['open_suggestions'] = self._pending_suggestions(
                db, row.data.get('project_id'), row.data.get('episode_id'),
                row.data.get('stage'))
        package = row.data.get('package') or {}
        result['package_preview'] = {
            'candidate': self.preview_item(package.get('candidate') or {}),
            'upstream': [self.preview_item(item) for item in package.get('upstream') or []],
            'required': [self.preview_item(item) for item in package.get('required') or []],
            'reads': [self.preview_item(item) for item in package.get('reads') or []],
            'attachments': [self.preview_item(item)
                            for item in package.get('attachments') or []],
            'asset_requests': [self.preview_item(item)
                               for item in package.get('asset_requests') or []],
        }
        return result

    # ------------------------------------------------------------ 审核执行
    def run(self, review_id):
        with self.db.transaction() as db:
            row = db.get(Entity, review_id)
            data = row.data if row is not None else {}
        key = review_lock_key(data, review_id)
        with self._target_lock(key):
            return self._run_locked(review_id)

    def _run_locked(self, review_id):
        with self.db.transaction() as db:
            row = db.get(Entity, review_id)
            if row is None or row.data.get('status') != 'queued':
                return None
            self.db.change(row, {**row.data, 'status': 'reviewing',
                                 'queue_position': 0,
                                 'started_at': now_iso()}, 'reviewing')
            data = dict(row.data)
            previous_calls = self._previous_calls(db, data)
            rule_changes = self._rule_changes(db, data)
        package = data.get('package') or {}
        rules = [item for item in package.get('required') or []
                 if item.get('kind') == 'rule']
        frozen = data.get('model') or {}
        # 提交时已冻结服务、模型、地址和参数；配置变化不改写进行中的审核。
        with self.db.transaction() as db:
            row = db.get(Entity, review_id)
            key_ref = frozen.get('key_ref')
            try:
                key = self.service.vault.get(key_ref) if key_ref else ''
            except Exception:
                key = ''
            if not (frozen.get('provider') and frozen.get('endpoint')
                    and frozen.get('model') and key):
                return self._finish_error(db, dict(row.data), 'model_error',
                                          '审核模型配置在提交后不可用，本次未产出结论',
                                          package=package, existing=row)
            resolved = {
                'provider': frozen.get('provider'),
                'endpoint': frozen.get('endpoint'),
                'model': frozen.get('model'),
                'key': key,
            }
            params = dict(frozen.get('params') or {})
        if self.reviewer is not None:
            matrix_count = int(data.get('matrix_count') or 0)
            coverage_ok = self._coverage_ok(db, data.get('work_key') or '', review_id)
            if matrix_count >= 1 and not coverage_ok:
                result = self._reviewer_regression_only(data, package, False)
            elif matrix_count >= self.flow.matrix_limit(data.get('stage') or ''):
                result = self._reviewer_regression_only(data, package, True)
            else:
                try:
                    result = self.reviewer.review(package)
                except Exception as exc:
                    result = {'bypass': 'model_error',
                              'reasons': [str(exc) or '审核调用失败']}
                result['matrix_ran'] = not bool(result.get('bypass'))
                result['counted'] = not bool(result.get('bypass'))
        else:
            covered_history, matrix_total = set(), 0
            with self.db.transaction() as db:
                coverage_ok = self._coverage_ok(db, data.get('work_key') or '', review_id)
                for old in self._reviews(db, data.get('work_key') or ''):
                    if old.id == review_id:
                        continue
                    if old.data.get('fingerprint') != data.get('fingerprint'):
                        continue
                    if old.data.get('partial'):
                        covered_history.update(old.data.get('covered_calls') or [])
                    matrix_total = max(matrix_total, int(
                        old.data.get('matrix_total') or old.data.get('total_calls') or 0))
                # 历史已执行的回归步骤按步骤表顺序消耗；从历史记录现算，兼容旧记录字段。
                regression_count = self._regression_count(
                    [row for row in self._reviews(db, data.get('work_key') or '')
                     if row.id != review_id])
            result = self._run_calls(
                package, rules, previous_calls, resolved, params,
                session_id='woai-drama-%s' % (data.get('project_id') or ''),
                rule_changes=rule_changes, review_id=review_id,
                round_no=int(data.get('attempt') or 1),
                covered_history=covered_history if covered_history else None,
                matrix_total=matrix_total,
                line=data.get('line') or 'rule',
                matrix_count=int(data.get('matrix_count') or 0),
                coverage_ok=coverage_ok,
                skip_regression=bool(data.get('skip_regression')),
                regression_count=regression_count)
        with self.db.transaction() as db:
            row = db.get(Entity, review_id)
            if row is None or row.data.get('status') != 'reviewing':
                return None
            data = {**row.data}
            usage = result.get('usage') or {}
            calls = result.get('calls') or []
            if calls:
                data['calls'] = calls
            usage_total = result.get('usage_total') or {}
            if usage_total:
                data['usage_total'] = usage_total
                data['usage'] = usage_total
            if result.get('regression'):
                data['regression'] = result['regression']
            if result.get('regression_legacy'):
                data['regression_legacy'] = result['regression_legacy']
            if result.get('released_with_issues'):
                data['released_with_issues'] = list(result['released_with_issues'])
            if result.get('rounds_exhausted'):
                data['rounds_exhausted'] = True
            if result.get('flow_steps'):
                data['flow_steps'] = list(result['flow_steps'])
            if result.get('node_manifests'):
                data['node_manifests'] = list(result['node_manifests'])
            round_no = int(data.get('attempt') or 1)
            data['round'] = round_no
            if 'counted' in result:
                data['counted'] = bool(result.get('counted'))
            covered = list(result.get('covered_calls') or [])
            total_calls = int(result.get('total_calls') or len(calls) or 0)
            matrix_total = int(result.get('matrix_total') or total_calls)
            if total_calls:
                data['total_calls'] = total_calls
                data['matrix_total'] = matrix_total
                data['covered_calls'] = covered
                data['failed_calls'] = list(result.get('failed_calls') or [])
            if result.get('partial'):
                data['partial'] = True
            technical_error = (result.get('bypass') in TECHNICAL_ERRORS
                               or result.get('regression_error'))
            if technical_error:
                code = result.get('bypass') or 'model_error'
                reason = ('；'.join(result.get('reasons') or [])
                          or '审核接口报错，本次未产出结论')
                data.update({'status': 'error', 'bypass': '', 'error_code': code,
                             'error': reason, 'reason': reason,
                             'counted': False, 'matrix_ran': False,
                             'regression_only': False, 'issues': [],
                             'finished_at': now_iso()})
                status = 'error'
            elif result.get('bypass'):
                data.update({'status': 'bypass', 'bypass': result['bypass'],
                             'reason': '；'.join(result.get('reasons') or []) or '审核异常，按既有政策放行',
                             'issues': [], 'finished_at': now_iso()})
                status = 'bypass'
            else:
                line = data.get('line') or 'rule'
                issues = result.get('issues') or []
                suggestions = result.get('suggestions') or []
                regression_only = bool(result.get('regression_only'))
                matrix_ran = bool(result.get('matrix_ran'))
                data['matrix_ran'] = matrix_ran
                data['regression_only'] = regression_only
                data['suggestion_summary'] = (result.get('suggestion_summary')
                                              or self.suggestion_summary(package))
                if regression_only:
                    passed = bool(result.get('regression_passed'))
                    data['released'] = passed
                    if passed and result.get('rounds_exhausted'):
                        reason = ('审核额度已用尽，本阶段已放行，可进入下一步；剩余问题只作记录，'
                                  '不再要求继续修改，问题库中保持未关闭、不会被自动关闭。'
                                  '正文仍可整篇上传，但重新上传不会再触发审核，'
                                  '再次提交审核只会返回本结论')
                    elif passed:
                        reason = ''
                    else:
                        reason = '；'.join(
                            result.get('reasons') or ['回归未通过，仍有未关闭事项'])
                    data.update({'status': 'passed' if passed else 'failed',
                                 'issues': (list(result.get('issues') or [])
                                            if line == 'rule' else []), 'bypass': '',
                                 'reason': reason,
                                 'finished_at': now_iso()})
                    status = data['status']
                else:
                    matrix_round = int(result.get('matrix_round_no')
                                       or (data.get('matrix_count') or 0) + 1)
                    data['matrix_round'] = matrix_round
                    if 'round_passed' in result:
                        passed = bool(result['round_passed'])
                    else:
                        passed = (round_passed(issues, matrix_round)
                                  if line == 'rule' else not data['suggestion_summary'].get(
                                      'release_blocked'))
                    data['round_passed'] = passed
                    data['released'] = False
                    data.update({'status': 'passed' if passed else 'failed',
                                 'issues': issues if line == 'rule' else [],
                                 'bypass': '',
                                 'reason': '' if passed else '；'.join(
                                     [review_issue_text(item) for item in issues]
                                     if line == 'rule' else
                                     ['P0 建议未确认，不能放行']),
                                 'finished_at': now_iso()})
                    status = data['status']
                    if line == 'suggestion' and suggestions:
                        recorded = self._record_suggestions(db, data, suggestions,
                                                            matrix_round, row.id)
                        data['suggestions'] = recorded
                        data['suggestion_summary'] = self.suggestion_summary(package, db)
                        if data['suggestion_summary'].get('release_blocked'):
                            data['status'] = 'failed'
                            data['reason'] = 'P0 建议未确认，不能放行'
                            status = 'failed'
                if (data.get('line') or 'rule') == 'suggestion' and not data.get('bypass'):
                    # 本轮结束时的未确认清单随审核记录保存，后续读详情无需再查建议库。
                    data['open_suggestions'] = self._pending_suggestions(
                        db, data.get('project_id'), data.get('episode_id'),
                        data.get('stage'))
            stale = self._stale_reason(db, data)
            if stale and status in ('passed', 'failed'):
                data.update({'status': 'stale', 'reason': stale})
                status = 'stale'
            if data.get('document_id'):
                doc = db.get(Entity, data['document_id'])
                if doc is not None:
                    self._publish_text(db, doc, status, row.id, data.get('stage'),
                                       data.get('reason') or '')
            if data.get('prompt_id'):
                prompt = db.get(Entity, data['prompt_id'])
                if prompt is not None:
                    self._publish_prompt(db, prompt, status, row.id, data.get('stage'),
                                         data.get('reason') or '')
            self.db.change(row, data, status)
            if (data.get('line') or 'rule') == 'rule' and data.get('matrix_ran'):
                self._record_issues(db, row.id, data, calls,
                                    int(data.get('attempt') or 1), status)
            model = data.get('model') or {}
            entries = [item for item in calls if item.get('usage')]
            if not entries and usage:
                entries = [{'call_id': 'call-1', 'usage': usage}]
            for entry in entries:
                self.usage_log.write({
                    'time': now_iso(), 'event': 'stage_review.usage',
                    'review_id': row.id, 'stage': data.get('stage'),
                    'project_id': data.get('project_id'),
                    'episode_id': data.get('episode_id'),
                    'document_id': data.get('document_id'),
                    'call_id': entry.get('call_id'),
                    'segment_index': entry.get('segment_index'),
                    'prefix_hash': entry.get('prefix_hash'),
                    'model': model.get('model'), 'provider': model.get('provider'),
                    **(entry.get('usage') or {}),
                })
            return self.review_summary(row)

    def _record_suggestions(self, db, data, suggestions, matrix_round, review_id=''):
        """建议线矩阵产出逐条入库；单条不完整仍入库，坏条目只记日志。"""
        if not self.suggestions:
            return []
        package = data.get('package') or {}
        candidate = package.get('candidate') or {}
        model = data.get('model') or {}
        rule_version = '|'.join(
            '%s@%s' % (item.get('id'), item.get('revision'))
            for item in package.get('required') or [] if item.get('kind') == 'rule')
        recorded = []
        for item in suggestions:
            try:
                row = self.suggestions.create(db, {
                    **item,
                    'project_id': data.get('project_id'),
                    'episode_id': data.get('episode_id'),
                    'stage': data.get('stage'),
                    'target_type': 'prompt' if candidate.get('kind') == 'prompt'
                    else 'document',
                    'target_id': candidate.get('id') or '',
                    'target_revision': candidate.get('revision') or 0,
                    'round_no': matrix_round,
                    'source': 'suggestion_matrix',
                    'rule_version': rule_version,
                    'protocol_version': SUGGESTION_PROTOCOL_VERSION,
                    'model': model.get('model') or '',
                    'params': model.get('params') or {},
                })
                recorded.append(row)
            except ValueError as exc:
                self.usage_log.write({
                    'time': now_iso(), 'event': 'suggestion.record_rejected',
                    'review_id': review_id, 'error': str(exc)[:300]})
        return recorded

    def _record_issues(self, db, review_id, data, calls, round_no, status):
        """矩阵新发现入库；只在审核有结论时记录，技术失败不污染问题库。"""
        if not self.issues or status not in ('passed', 'failed', 'bypass'):
            return
        if status == 'bypass' and data.get('bypass') != 'attempts_limit':
            return
        payload_common = {
            'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
            'stage': data.get('stage'), 'round': round_no,
            'doc_version': data.get('doc_revision') or data.get('document_revision') or '',
            'rule_version': data.get('rule_version') or '',
        }
        # 来源键按调用推断；替身或聚合结果没有调用映射时来源留空，仍可入库。
        source_by_call = {}
        for call in calls:
            ids = call.get('matrix_ids') or []
            items = [dump(row) for row in
                     (db.get(Entity, entity_id) for entity_id in ids)
                     if row is not None]
            keys = call_source_keys({'matrix': items,
                                     'segment_index': call.get('segment_index')})
            if keys:
                source_by_call[call.get('call_id')] = next(iter(keys), '')
        for issue in data.get('issues') or []:
            try:
                self.issues.create(db, {**payload_common,
                                        **{key: issue.get(key) for key in
                                           ('type', 'severity', 'location', 'problem',
                                            'fix', 'evidence')},
                                        'source_type': 'matrix',
                                        'source_key': source_by_call.get(issue.get('call_id'), '')})
            except ValueError as exc:
                self.usage_log.write({
                    'time': now_iso(), 'event': 'issue.record_rejected',
                    'review_id': review_id, 'error': str(exc)})

    def _previous_calls(self, db, data):
        """回归只取同一作品同一阶段上一轮的分段问题。"""
        rows = self._reviews(db, data.get('work_key') or '')
        current = int(data.get('attempt') or 1)
        for row in reversed(rows):
            attempt = int(row.data.get('attempt') or 0)
            if attempt < current and row.data.get('status') in ('passed', 'failed', 'bypass'):
                calls = row.data.get('calls') or []
                if calls:
                    return calls
                issues = row.data.get('issues') or []
                return [{'call_id': 'call-1', 'issues': issues}] if issues else []
        return []

    def _rule_changes(self, db, data):
        """比较上一轮与本轮规则修订，口径变化时在提示词里明确标注。"""
        rows = self._reviews(db, data.get('work_key') or '')
        current = int(data.get('attempt') or 1)
        previous = None
        for row in reversed(rows):
            attempt = int(row.data.get('attempt') or 0)
            if attempt < current and row.data.get('status') in ('passed', 'failed', 'bypass'):
                previous = row
                break
        if previous is None:
            return []
        old_rules = {item.get('id'): item.get('revision')
                     for item in (previous.data.get('package') or {}).get('required') or []
                     if item.get('kind') == 'rule'}
        changes = []
        for item in (data.get('package') or {}).get('required') or []:
            if item.get('kind') != 'rule':
                continue
            before = old_rules.get(item.get('id'))
            after = item.get('revision')
            if before is not None and after is not None and int(before) != int(after):
                changes.append({'id': item.get('id'), 'title': item.get('title'),
                                'from': int(before), 'to': int(after)})
        return changes

    def _call_once(self, resolved, params, system, user, timeout, progress=None,
                   http_client=None, session_id=None):
        """单次模型调用；流式发出，超时是空闲检测而非整体时限。

        审核全程流式读取：持续收到内容就一直等待到底，不算超时；
        只有连接空闲（首调用 90 秒/其余 60 秒没有新内容）或请求出错
        才按失败处理，与本机完整输出审核的大模型节奏匹配。
        progress 供上层记录轻量进度（每 20 秒一行字符计数，不记正文）。
        http_client 由上层提供可复用的连接，用于网关缓存亲和验证。
        """
        client = LLMServices(self.service).client_for(
            {**resolved, 'params': params}, session_id=session_id or new_session_id())
        client.timeout = timeout
        window, interval, max_attempts = retry_settings(self.service)
        deadline = time.monotonic() + window
        attempt = 0
        while True:
            attempt += 1
            try:
                answer = client.chat(system, user, temperature=0.2, stream=True,
                                     progress=progress, http_client=http_client)
                answer['call_attempt'] = attempt
                return answer
            except LLMError as exc:
                retryable = exc.code in ('LLM_RATE_LIMIT', 'LLM_TIMEOUT',
                                         'LLM_NETWORK_ERROR', 'LLM_SERVER_ERROR')
                if (not retryable or attempt >= max_attempts
                        or time.monotonic() + interval > deadline):
                    raise
                time.sleep(interval)

    def _log_raw(self, review_id, call, answer, params):
        """原文先落本地日志，再做结构化解析；解析坏了也能回溯。"""
        content = str((answer or {}).get('content') or '')
        self.raw_log.write({
            'time': now_iso(), 'event': 'stage_review.raw', 'review_id': review_id,
            'call_id': call.get('call_id'), 'segment_index': call.get('segment_index'),
            'thinking': (params or {}).get('thinking'),
            'content_chars': len(content), 'finish_reason': (answer or {}).get('finish_reason'),
            'content': content[:200000],
        })

    def _coverage_ok(self, db, key, review_id):
        """矩阵分段是否都被成功审过；旧数据没有 matrix_ran 时按已消耗矩阵处理。"""
        history, max_total = set(), 0
        for old in self._reviews(db, key):
            if old.id == review_id:
                continue
            history.update(old.data.get('covered_calls') or [])
            max_total = max(max_total, int(old.data.get('matrix_total')
                                           or old.data.get('total_calls') or 0))
        return not (max_total > 1 and len(history) < max_total)

    def _reviewer_regression_only(self, data, package, coverage_ok):
        """替身审核在流程用尽后的放行判断，不调用模型、不新增问题。"""
        line = data.get('line') or 'rule'
        blocking = self.flow.release_blocking(package.get('stage') or '', line)
        if line == 'suggestion':
            opened = self._open_suggestions(package)
            listed = []
        else:
            opened = self._open_issues(package)
            listed = [{key: row.get(key) for key in
                       ('severity', 'type', 'location', 'problem', 'fix')}
                      for row in opened]
        passed = (not any(str(item.get('severity') or '').strip().upper() in blocking
                          for item in opened if isinstance(item, dict))
                  and coverage_ok)
        if passed:
            reasons = []
        elif not coverage_ok:
            reasons = ['审核额度已用尽，仍有从未成功审核的分段']
        elif listed:
            reasons = ['；'.join(review_issue_text(item) for item in listed)]
        else:
            reasons = ['审核额度已用尽，仍有 %s 未关闭'
                       % '/'.join(sorted(blocking))]
        return {'issues': [] if passed else listed, 'suggestions': [], 'calls': [],
                'matrix_ran': False, 'regression_only': True,
                'regression_passed': passed, 'released': passed,
                'counted': False, 'rounds_exhausted': bool(coverage_ok),
                'open_suggestions': (list(opened) if line == 'suggestion' else []),
                'released_with_issues': (list(opened) if passed and line == 'suggestion'
                                         else listed if passed else []),
                'suggestion_summary': self.suggestion_summary(package),
                'reasons': reasons}

    def _open_issues(self, package):
        """读取本项目本集本阶段的未关闭问题；未接入问题库或库为空时返回空列表。"""
        if not self.issues:
            return []
        project_id = (package.get('project') or {}).get('id') or ''
        episode_id = (package.get('episode') or {}).get('id') or ''
        stage = package.get('stage') or ''
        if not (project_id and episode_id and stage):
            return []
        with self.db.transaction() as db:
            return self.issues.open_list(db, project_id, episode_id, stage)

    def _pending_suggestions(self, db, project_id, episode_id, stage):
        """读取本项目本集本阶段未确认建议；未接入建议库或参数不全时返回空列表。"""
        if not self.suggestions or not (project_id and episode_id and stage):
            return []
        return self.suggestions.list(db, {
            'project_id': project_id, 'episode_id': episode_id, 'stage': stage,
            'status': list(self.suggestions.PENDING_STATUSES)})

    def _open_suggestions(self, package):
        """读取本项目本集本阶段未确认的建议；未接入建议库时返回空列表。"""
        if not self.suggestions:
            return []
        with self.db.transaction() as db:
            return self._pending_suggestions(
                db, (package.get('project') or {}).get('id') or '',
                (package.get('episode') or {}).get('id') or '',
                package.get('stage') or '')

    def suggestion_summary(self, package, db=None):
        """按项目、集、阶段统计建议；P0 未确认时标记放行受阻。"""
        if not self.suggestions:
            return {'total': 0, 'p0_pending': 0, 'release_blocked': False,
                    'by_severity': {}, 'pending_by_severity': {}}
        project_id = (package.get('project') or {}).get('id') or ''
        episode_id = (package.get('episode') or {}).get('id') or ''
        stage = package.get('stage') or ''
        filters = {'project_id': project_id, 'episode_id': episode_id, 'stage': stage}
        if db is not None:
            rows = self.suggestions.list(db, filters)
            return self.suggestions.summary_counts(rows)
        with self.db.transaction() as session:
            rows = self.suggestions.list(session, filters)
            return self.suggestions.summary_counts(rows)

    def _run_suggestion_regression(self, package, opened, resolved, params, session_id,
                                   review_id, round_no, rule_changes=None):
        """建议线回归：逐条确认或退回，结论写回建议库；失败时不改状态。"""
        skills = [item for item in package.get('required') or []
                  if item.get('kind') == 'skill']
        system, user = build_suggestion_regression_messages(
            package, opened, skills, rule_changes=rule_changes)
        try:
            answer = self._call_once(resolved, params, system, user, FIRST_CALL_TIMEOUT,
                                     session_id=session_id)
        except (LLMError, ReviewBypass, ValueError) as exc:
            self.usage_log.write({
                'time': now_iso(), 'event': 'stage_review.suggestion_regression_failed',
                'review_id': review_id, 'error': str(exc)[:300]})
            return {'status': 'error', 'error': _error_text(exc), 'rulings': []}
        self._log_raw(review_id, {'call_id': 'suggestion-regression', 'segment_index': 0},
                      answer, params)
        parsed = parse_suggestion_regression_output((answer or {}).get('content'))
        if not parsed.get('ok'):
            self.usage_log.write({
                'time': now_iso(), 'event': 'stage_review.suggestion_regression_unparsed',
                'review_id': review_id, 'error': parsed.get('error')})
            return {'status': 'unparsed', 'error': parsed.get('error'), 'rulings': [],
                    'usage': (answer or {}).get('usage')}
        applied, rejected = [], []
        with self.db.transaction() as db:
            for item in parsed['rulings']:
                try:
                    row = self.suggestions.confirm(db, item['code'], item['result'],
                                                   item['note'], 'regression')
                    applied.append({'code': item['code'], 'result': item['result'],
                                    'status': row['status']})
                except ValueError as exc:
                    rejected.append({'code': item['code'], 'error': str(exc)})
        self.usage_log.write({
            'time': now_iso(), 'event': 'stage_review.suggestion_regression_done',
            'review_id': review_id, 'rulings': len(applied),
            'skipped': parsed.get('skipped') or 0})
        return {'status': 'done', 'rulings': applied, 'rejected': rejected,
                'usage': (answer or {}).get('usage')}

    def _run_regression(self, package, opened, resolved, params, session_id,
                        review_id, round_no, rule_changes=None, references=None,
                        merge_requests=True):
        """回归确认：先验历史欠账，结论写回问题库；失败时不改任何状态。"""
        if not merge_requests:
            # 节点配置关闭合并申请时，不把待裁决申请送入回归。
            opened = [{key: value for key, value in item.items()
                       if key != 'merge_requests'} for item in opened]
        system, user = build_regression_messages(
            package, opened, references or [], rule_changes=rule_changes)
        try:
            answer = self._call_once(resolved, params, system, user, FIRST_CALL_TIMEOUT,
                                     session_id=session_id)
        except (LLMError, ReviewBypass, ValueError) as exc:
            self.usage_log.write({
                'time': now_iso(), 'event': 'stage_review.regression_failed',
                'review_id': review_id, 'error': str(exc)[:300]})
            return {'status': 'error', 'error': _error_text(exc),
                    'rulings': [], 'merges': []}
        self._log_raw(review_id, {'call_id': 'regression', 'segment_index': 0}, answer, params)
        parsed = parse_regression_output((answer or {}).get('content'))
        if not parsed.get('ok'):
            self.usage_log.write({
                'time': now_iso(), 'event': 'stage_review.regression_unparsed',
                'review_id': review_id, 'error': parsed.get('error')})
            return {'status': 'unparsed', 'error': parsed.get('error'),
                    'rulings': [], 'merges': [], 'usage': (answer or {}).get('usage')}
        applied, rejected = [], []
        with self.db.transaction() as db:
            for item in parsed['rulings']:
                try:
                    row = self.issues.ruling(db, item['issue_id'], item['conclusion'],
                                             item['evidence'], round_no)
                    applied.append({'issue_id': item['issue_id'],
                                    'conclusion': item['conclusion'], 'status': row['status']})
                except ValueError as exc:
                    rejected.append({'issue_id': item['issue_id'], 'error': str(exc)})
            for item in parsed['merges']:
                try:
                    self.issues.decide_merge(db, item['issue_id'], item['into'],
                                             item['approved'], item['reason'], round_no)
                except ValueError as exc:
                    rejected.append({'issue_id': item['issue_id'], 'error': str(exc)})
        self.usage_log.write({
            'time': now_iso(), 'event': 'stage_review.regression_done',
            'review_id': review_id, 'rulings': len(applied), 'merges': len(parsed['merges']),
            'skipped': parsed.get('skipped') or 0})
        return {'status': 'done', 'rulings': applied, 'merges': parsed['merges'],
                'rejected': rejected, 'usage': (answer or {}).get('usage')}

    def _run_calls(self, package, rules, previous_calls, resolved, params, session_id=None,
                   rule_changes=None, review_id=None, round_no=None,
                   covered_history=None, matrix_total=0, line='rule', matrix_count=0,
                   coverage_ok=True, skip_regression=False, regression_count=None):
        """按流程配置的步骤表执行本次提交：从当前步骤位开始，执行到本轮结束或被阻断。

        步骤表由审核流程配置驱动（矩阵/回归次数、顺序、阈值、放行口径）。
        回归不通过时按该步骤的 on_fail 决定是否阻断本次后续步骤；本轮步骤执行完：
        非末轮返回本轮结论，下一次提交从下一轮继续；末轮按放行口径给出最终结论。
        回归通过只表示闸门放行，矩阵通过只表示本轮无阻断，都不等于最终放行。
        """
        stage = package.get('stage')
        steps = self.flow.steps(stage, line)
        if regression_count is None:
            regression_count = 0
        position = self._flow_position(steps, matrix_count, regression_count)
        node_matrix = self.flow.node(stage, line, 'matrix')
        node_regression = self.flow.node(stage, line, 'regression')
        matrix_package = self._filter_package(package, node_matrix)
        regression_package = self._filter_package(package, node_regression)
        previous = {call.get('call_id'): call.get('issues') or []
                    for call in previous_calls if call.get('issues')}
        group = (package.get('project') or {}).get('id') or ''
        # 清单只读一次；回归写回后显式刷新，闸门与后续步骤看到最新状态。
        opened = (self._open_issues(package) if line == 'rule'
                  else self._open_suggestions(package))
        usages = []
        regression_results = []
        flow_steps = []
        node_manifests = []
        matrix_runs = 0
        matrix_payload = None
        if position >= len(steps):
            # 步骤表已用尽；正常由 submit 直接走最终判定，这里兜底。
            return self._final_release_payload(
                package, line, coverage_ok, [], usages, regression_results,
                flow_steps, node_manifests)
        current_round = steps[position]['round']
        index = position
        while index < len(steps):
            step = steps[index]
            if step['round'] != current_round:
                break  # 本轮步骤已执行完；后续轮次留给下一次提交
            if step['type'] == 'regression':
                if line == 'suggestion':
                    pending = [item for item in opened
                               if item.get('status') != '待响应']
                else:
                    pending = opened
                if skip_regression or (step['when'] == 'open_items' and not pending):
                    flow_steps.append({'type': 'regression', 'round': step['round'],
                                       'status': 'skipped',
                                       'reason': ('外部指定跳过回归' if skip_regression
                                                  else '没有未关闭事项')})
                    index += 1
                    continue
                if line == 'suggestion':
                    output = self._run_suggestion_regression(
                        regression_package, pending, resolved, params, session_id,
                        review_id, round_no, rule_changes=rule_changes)
                else:
                    output = self._run_regression(
                        regression_package, pending, resolved, params, session_id,
                        review_id, round_no, rule_changes=rule_changes,
                        references=[item for item in rules
                                    if rule_role(item) == 'global_reference'],
                        merge_requests=node_regression.get('merge_requests', True))
                regression_results.append(output)
                if output.get('status') in ('error', 'unparsed'):
                    # 回归没有形成结论：记 error，不消耗回归步骤，下次重试同一步。
                    return {'issues': [], 'suggestions': [], 'calls': [],
                            'regression': regression_results,
                            'counted': False, 'matrix_ran': False,
                            'regression_only': False, 'regression_error': True,
                            'reasons': [output.get('error') or '回归调用失败'],
                            'flow_steps': flow_steps,
                            'node_manifests': node_manifests,
                            'open_suggestions': (list(opened)
                                                 if line == 'suggestion' else []),
                            'suggestion_summary': self.suggestion_summary(package)}
                usages.append(output.get('usage') or {})
                opened = (self._open_issues(package) if line == 'rule'
                          else self._open_suggestions(package))
                passed = self._regression_gate_passed(line, opened)
                flow_steps.append({'type': 'regression', 'round': step['round'],
                                   'status': output.get('status') or 'error',
                                   'passed': passed})
                later = steps[index + 1:]
                if (not passed and step['on_fail'] == 'block' and later
                        and matrix_count + matrix_runs >= 1):
                    reasons = (['回归未通过，不能进入下一次矩阵']
                               if any(item['type'] == 'matrix' for item in later)
                               else ['回归未通过，本轮不放行'])
                    remaining = opened if line == 'rule' else []
                    return {'issues': [{key: row.get(key) for key in
                                        ('severity', 'type', 'location', 'problem', 'fix')}
                                       for row in remaining],
                            'suggestions': [], 'calls': [],
                            'regression': regression_results, 'counted': False,
                            'matrix_ran': False, 'regression_only': True,
                            'regression_passed': False, 'released': False,
                            'open_suggestions': (list(opened)
                                                 if line == 'suggestion' else []),
                            'suggestion_summary': self.suggestion_summary(package),
                            'flow_steps': flow_steps, 'node_manifests': node_manifests,
                            'reasons': reasons}
                index += 1
                continue
            # ---- 矩阵步骤 ----
            payload = self._run_matrix(
                package, matrix_package, rules, node_matrix, previous,
                rule_changes, opened, line, step['matrix_round'], resolved, params,
                session_id, review_id, round_no, covered_history, group)
            matrix_runs += 1
            matrix_payload = payload
            node_manifests.append(self._node_manifest(
                stage, line, step, node_matrix, matrix_package))
            flow_steps.append({'type': 'matrix', 'round': step['round'],
                               'matrix_round': step['matrix_round'],
                               'status': 'bypass' if payload.get('bypass') else 'done'})
            if payload.get('bypass'):
                return {**payload, 'regression': regression_results,
                        'flow_steps': flow_steps, 'node_manifests': node_manifests}
            issues = payload.get('issues') or []
            if line == 'rule':
                limits = self.flow.thresholds_for(stage, line, step['matrix_round'])
                passed = (_passes_thresholds(issues, limits) if limits
                          else round_passed(issues, step['matrix_round']))
            else:
                # 建议线本轮判定：只看本次新提出建议中的 P0；权威状态仍由
                # 建议入库后的汇总在 _run_locked 中确定。
                passed = not any(str(item.get('severity') or '').upper() == 'P0'
                                 for item in payload.get('suggestions') or [])
            payload['round_passed'] = passed
            payload['matrix_round_no'] = step['matrix_round']
            if not passed:
                return {**payload, 'regression': regression_results,
                        'flow_steps': flow_steps, 'node_manifests': node_manifests}
            index += 1
        # 本轮步骤执行完。
        last_round = len(self.flow.line(stage, line).rounds) - 1
        if current_round < last_round:
            if matrix_runs:
                return {**matrix_payload, 'regression': regression_results,
                        'flow_steps': flow_steps, 'node_manifests': node_manifests}
            return {'issues': [], 'suggestions': [], 'calls': [],
                    'regression': regression_results, 'counted': False,
                    'matrix_ran': False, 'regression_only': True,
                    'regression_passed': self._regression_gate_passed(line, opened),
                    'released': False,
                    'open_suggestions': (list(opened) if line == 'suggestion' else []),
                    'suggestion_summary': self.suggestion_summary(package),
                    'flow_steps': flow_steps, 'node_manifests': node_manifests,
                    'reasons': []}
        # 末轮执行完：按放行口径给出最终结论。
        return self._final_release_payload(
            package, line, coverage_ok,
            (matrix_payload or {}).get('calls') or [], usages, regression_results,
            flow_steps, node_manifests, matrix_ran=matrix_runs > 0,
            matrix_payload=matrix_payload)

    def _regression_gate_passed(self, line, opened):
        """回归闸门：规则线要求未关闭问题清零；建议线只要求 P0 待确认清零。"""
        if line == 'rule':
            return not opened
        return not any(item.get('status') in
                       ('待响应', '已采纳待修改', '已修改待比较', '已响应不采纳')
                       and item.get('severity') == 'P0' for item in opened)

    def _final_release_payload(self, package, line, coverage_ok, calls, usages,
                               regression_results, flow_steps, node_manifests,
                               matrix_ran=False, matrix_payload=None):
        """末轮结束后的最终判定：按放行口径阻断，未关闭的非阻断项写入放行清单。"""
        stage = package.get('stage') or ''
        blocking = self.flow.release_blocking(stage, line)
        if line == 'suggestion':
            opened_now = self._open_suggestions(package)
            passed = coverage_ok and not any(
                str(item.get('severity') or '').strip().upper() in blocking
                for item in opened_now if isinstance(item, dict))
            released_with_issues = list(opened_now) if passed else []
            issues = []
            reasons = [] if passed else (
                ['审核额度已用尽，仍有从未成功审核的分段'] if not coverage_ok
                else ['审核额度已用尽，仍有 %s 建议未确认，请转人工处理'
                      % '/'.join(sorted(blocking))])
        else:
            opened_now = self._open_issues(package)
            passed = coverage_ok and not any(
                str(item.get('severity') or '').strip().upper() in blocking
                for item in opened_now if isinstance(item, dict))
            released_with_issues = (
                [{key: row.get(key) for key in
                  ('severity', 'type', 'location', 'problem', 'fix')}
                 for row in opened_now] if passed else [])
            issues = [] if passed else [
                {key: row.get(key) for key in
                 ('severity', 'type', 'location', 'problem', 'fix')}
                for row in opened_now]
            reasons = [] if passed else (
                ['审核额度已用尽，仍有从未成功审核的分段'] if not coverage_ok
                else ['审核额度已用尽，仍有 %s 未关闭，请转人工处理'
                      % '/'.join(sorted(blocking))])
        payload = {'issues': issues, 'suggestions': [], 'calls': calls,
                   'regression': regression_results,
                   'usage_total': _sum_usage(usages) if usages else None,
                   'counted': True if matrix_ran else False,
                   'matrix_ran': matrix_ran, 'regression_only': not matrix_ran,
                   'regression_passed': passed, 'released': passed,
                   'rounds_exhausted': True,
                   'open_suggestions': (opened_now if line == 'suggestion' else []),
                   'released_with_issues': released_with_issues,
                   'suggestion_summary': self.suggestion_summary(package),
                   'flow_steps': flow_steps, 'node_manifests': node_manifests,
                   'reasons': reasons}
        if matrix_payload:
            for key in ('usage_total', 'covered_calls', 'failed_calls',
                        'total_calls', 'matrix_total', 'partial',
                        'regression_legacy', 'matrix_round_no', 'round_passed'):
                if matrix_payload.get(key):
                    payload[key] = matrix_payload[key]
        return {key: value for key, value in payload.items() if value is not None}

    def _run_matrix(self, package, matrix_package, rules, node, previous, rule_changes,
                    opened, line, matrix_round, resolved, params, session_id,
                    review_id, round_no, covered_history, group):
        """执行一次矩阵：按段派发调用，解析产出；判定由调用方按流程阈值完成。"""
        skills = [item for item in matrix_package.get('required') or []
                  if item.get('kind') == 'skill']
        plan = call_plan(rules, skills, line)
        full_total = len(plan)
        active = [index for index, call in enumerate(plan)
                  if not covered_history or call.get('call_id') not in covered_history]
        if not active:
            active = list(range(full_total))
        results, usages, last_error = [], [], None
        messages = {index: build_call_messages(
            matrix_package, call,
            previous.get(call['call_id']) if node.get('previous_round_issues') else None,
            rule_changes if node.get('rule_changes') else None,
            open_issues=(opened if line == 'rule'
                         and node.get('issues', 'all_split') != 'none' else None),
            open_suggestions=(opened if line == 'suggestion'
                              and node.get('suggestions', 'all') == 'all' else None),
            line=line, issues_split=node.get('issues', 'all_split') == 'all_split')
            for index, call in enumerate(plan)}

        def _run_attempt(index, timeout=OTHER_CALL_TIMEOUT, http_client=None, deadline=None):
            system, user = messages[index]
            if deadline is not None:
                # 并发段统一等到传播截止点才实际发起，保证第 1 段的缓存已全局可见。
                remaining = deadline - time.time()
                if remaining > 0:
                    time.sleep(remaining)

            def progress(info, call=plan[index], attempt=1):
                self.usage_log.write({
                    'time': now_iso(), 'event': 'stage_review.progress',
                    'model': resolved.get('model'), 'provider': resolved.get('provider'),
                    'call_id': call.get('call_id'),
                    'segment_index': call.get('segment_index'), 'attempt': attempt,
                    **(info or {})})

            try:
                answer = self._call_once(resolved, params, system, user, timeout,
                                         progress=progress, http_client=http_client,
                                         session_id=session_id)
                self._log_raw(review_id, plan[index], answer, params)
                return {'error': None, 'answer': answer}
            except (LLMError, ReviewBypass, ValueError) as exc:
                # 网关偶尔把累计思考内容反复回传，原始流会异常膨胀；改用非思考模式
                # 在同一轮内重试一次，避免把可恢复的传输问题计成一次审核失败。
                if isinstance(exc, ValueError) and 'stream too large' in str(exc):
                    self.usage_log.write({
                        'time': now_iso(), 'event': 'stage_review.retry_no_thinking',
                        'model': resolved.get('model'), 'provider': resolved.get('provider'),
                        'call_id': plan[index].get('call_id'),
                        'segment_index': plan[index].get('segment_index'),
                        'error': str(exc)[:300]})
                    try:
                        answer = self._call_once(
                            resolved, {**params, 'thinking': False}, system, user, timeout,
                            progress=progress, http_client=http_client, session_id=session_id)
                        self._log_raw(review_id, plan[index], answer, {**params, 'thinking': False})
                        return {'error': None, 'answer': answer}
                    except (LLMError, ReviewBypass, ValueError) as retry_exc:
                        return {'error': retry_exc, 'answer': None}
                return {'error': exc, 'answer': None}

        outcomes = {}
        first_index = active[0]
        rest_indices = active[1:]
        first_client = httpx.Client(timeout=httpx.Timeout(FIRST_CALL_TIMEOUT, connect=5))
        rest_client = httpx.Client(timeout=httpx.Timeout(OTHER_CALL_TIMEOUT, connect=5))
        try:
            if self.scheduler is not None:
                tickets = self.scheduler.submit(
                    [lambda: _run_attempt(first_index, FIRST_CALL_TIMEOUT,
                                          http_client=first_client)], group=group)
                outcomes[first_index] = tickets[0].result()
                outcomes[first_index]['queue_ms'] = tickets[0].queue_ms
                outcomes[first_index]['call_ms'] = tickets[0].call_ms
            else:
                outcomes[first_index] = _run_attempt(
                    first_index, FIRST_CALL_TIMEOUT, http_client=first_client)
            # 等待截止点：并发段的请求实际发起不早于该时刻（上游缓存传播窗口）。
            # 等待秒按第 1 段返回的真实输入 token 伸缩：8 万 token 约 13 秒、
            # 19 万 token 约 32 秒（实测门槛），上限 60 秒、下限 10 秒。
            prompt_tokens = (((outcomes[first_index].get('answer') or {}).get('usage') or {})
                             .get('prompt_tokens')) or 0
            wait_seconds = min(max(CACHE_PROPAGATION_SECONDS,
                                   round(int(prompt_tokens)
                                         / CACHE_PROPAGATION_TOKENS_PER_SECOND)), 60)
            if outcomes[first_index].get('error') is not None:
                # 第一段失败仍继续其余段，按失败比例判定本轮是否可用。
                wait_seconds = CACHE_PROPAGATION_SECONDS
            deadline = time.time() + wait_seconds
            calls = [lambda index=index: _run_attempt(
                index, OTHER_CALL_TIMEOUT, http_client=rest_client, deadline=deadline)
                for index in rest_indices]
            if self.scheduler is not None and calls:
                for index, (value, error, ticket) in zip(
                        rest_indices, self.scheduler.run(calls, group=group)):
                    if error is None and isinstance(value, dict):
                        value['queue_ms'] = ticket.queue_ms
                        value['call_ms'] = ticket.call_ms
                    outcomes[index] = value if error is None else {
                        'error': error, 'answer': None}
            else:
                with ThreadPoolExecutor(max_workers=max(1, len(rest_indices))) as pool:
                    futures = {index: pool.submit(_run_attempt, index, OTHER_CALL_TIMEOUT,
                                                  http_client=rest_client,
                                                  deadline=deadline)
                               for index in rest_indices}
                    for index, future in futures.items():
                        outcomes[index] = future.result()
        finally:
            first_client.close()
            rest_client.close()
        for index in active:
            call = plan[index]
            outcome = outcomes[index]
            error = outcome.get('error')
            answer = outcome.get('answer')
            if answer is None:
                last_error = error or last_error
                results.append({'call_id': call['call_id'],
                                'segment_index': call.get('segment_index'),
                                'status': 'incomplete',
                                'matrix_ids': [item.get('id')
                                               for item in call.get('matrix') or []],
                                'prefix_hash': _sha(messages[index][0])[:16],
                                'queue_ms': outcome.get('queue_ms'),
                                'call_ms': outcome.get('call_ms'),
                                'error': _error_text(error), 'issues': [],
                                'suggestions': []})
                continue
            parsed = (parse_suggestions_tolerant(answer['content'])
                      if line == 'suggestion'
                      else parse_review_output_tolerant(answer['content']))
            found = (parsed.get('suggestions') if line == 'suggestion'
                     else parsed.get('issues')) or []
            usage = answer.get('usage') or {}
            usages.append(usage)
            parse_meta = {key: parsed.get(key) for key in
                          ('level', 'parsed', 'skipped', 'raw_chars')}
            if parsed.get('level') == 0:
                # 没有任何可用结构：该调用视为未产出结论。合法的空问题列表是“本轮无问题”，
                # 不能当成解析失败，否则正常通过的审核永远无法放行。
                results.append({'call_id': call['call_id'],
                                'segment_index': call.get('segment_index'),
                                'status': 'unparsed',
                                'matrix_ids': [item.get('id')
                                               for item in call.get('matrix') or []],
                                'prefix_hash': _sha(messages[index][0])[:16],
                                'queue_ms': outcome.get('queue_ms'),
                                'call_ms': outcome.get('call_ms'),
                                'error': parsed.get('error'), 'parse': parse_meta,
                                'issues': [], 'suggestions': [], 'usage': usage})
                continue
            for item in found:
                item['call_id'] = call['call_id']
                item['segment_index'] = call.get('segment_index')
            results.append({'call_id': call['call_id'],
                            'segment_index': call.get('segment_index'),
                            'status': 'done',
                            'matrix_ids': [item.get('id')
                                           for item in call.get('matrix') or []],
                            'prefix_hash': _sha(messages[index][0])[:16],
                            'queue_ms': outcome.get('queue_ms'),
                            'call_ms': outcome.get('call_ms'),
                            'issues': found if line == 'rule' else [],
                            'suggestions': found if line == 'suggestion' else [],
                            'parse': parse_meta, 'usage': usage})
        if not any(item.get('status') == 'done' for item in results):
            unparsed = any(item.get('status') == 'unparsed' for item in results)
            payload = {'calls': results, 'counted': False,
                       'matrix_ran': True, 'matrix_total': full_total,
                       'total_calls': len(active),
                       'suggestion_summary': self.suggestion_summary(package)}
            if unparsed:
                return {**payload, 'bypass': 'invalid_output',
                        'reasons': ['审核输出无法解析，本轮未产出结论']}
            return {**payload, 'bypass': 'review_api_error',
                    'reasons': ['审核大模型 API 访问出现问题，所有调用均未完成：%s'
                                % _error_text(last_error)]}
        failed_calls = [item for item in results if item.get('status') != 'done']
        total_calls = len(results)
        if failed_calls and len(failed_calls) / max(1, total_calls) > 0.3:
            return {'bypass': 'partial_api_failure', 'calls': results,
                    'counted': False, 'matrix_ran': True,
                    'failed_calls': [item.get('call_id') for item in failed_calls],
                    'total_calls': total_calls, 'matrix_total': full_total,
                    'suggestion_summary': self.suggestion_summary(package),
                    'reasons': ['审核模型部分调用失败超过 30%，本轮未产出完整结论，不计审核次数']}
        # 稳定问题编号：同轮跨段、跨轮“已修”对照都可用 issue_id（内容没变则编号不变）。
        for item in results:
            for idx, issue in enumerate(item.get('issues') or []):
                issue['issue_id'] = _issue_id(issue, item.get('call_id'), idx)
        issues = [issue for item in results for issue in item.get('issues') or []]
        suggestions = [value for item in results
                       for value in item.get('suggestions') or []]
        covered = [item.get('call_id') for item in results if item.get('status') == 'done']
        payload = {'issues': issues, 'suggestions': suggestions, 'calls': results,
                   'usage_total': _sum_usage(usages),
                   'regression_legacy': _regression(previous, results),
                   'failed_calls': [item.get('call_id') for item in failed_calls],
                   'covered_calls': covered, 'total_calls': total_calls,
                   'matrix_ran': True, 'released': False,
                   'matrix_total': full_total,
                   'suggestion_summary': self.suggestion_summary(package)}
        if failed_calls:
            payload['partial'] = True
        return payload

    def _stale_reason(self, db, data):
        package = data.get('package') or {}
        candidate = package.get('candidate') or {}
        if data.get('document_id'):
            doc = db.get(Entity, data['document_id'])
            if doc is None or doc.status == 'deleted':
                return '待审文档已删除，审核结果作废'
            if int(doc.data.get('revision') or 0) != int(candidate.get('revision') or 0):
                return '审核期间候选正文已变化，本次结果作废，请重新提交'
        if data.get('prompt_id'):
            prompt = db.get(Entity, data['prompt_id'])
            if prompt is None or prompt.status == 'deleted':
                return '待审提示词已删除，审核结果作废'
            if int(prompt.data.get('revision') or 0) != int(candidate.get('revision') or 0):
                return '审核期间提示词已变化，本次结果作废，请重新提交'
        for item in package.get('required') or []:
            if item.get('kind') not in ('rule', 'skill'):
                continue
            row = db.get(Entity, item.get('id'))
            if row is None or row.status == 'deleted':
                return '审核期间适用规则发生变化，本次结果作废'
            if int(row.data.get('revision') or 1) != int(item.get('revision') or 1):
                return '审核期间适用规则版本变化，本次结果作废'
        for item in package.get('upstream') or []:
            if item.get('kind') != 'document' or not item.get('id'):
                continue
            row = db.get(Entity, item['id'])
            if row is None or row.status == 'deleted':
                return '审核期间上游文档已删除，本次结果作废'
            if int(row.data.get('revision') or 0) != int(item.get('revision') or 0):
                return '审核期间上游文档已变化，本次结果作废'
        return ''

    def _messages(self, package, rules):
        return self.build_messages(package, rules)

    @staticmethod
    def build_messages(package, rules):
        system = (
            '你是短剧创作的阶段审核员。只依据本次资料包中提供的规则、原文、上游与候选全文检查，'
            '不要求也无法自行检索。资料缺失或版本冲突时报告证据边界，不猜缺失内容。'
            '只输出 JSON，不要输出思考过程或代码块围栏。\n'
            '输出格式：{"issues": []}。有问题时每个独立问题列一项：'
            '{"segment": "位置", "location": "字段或句子", "severity": "P1", '
            '"problem": "具体矛盾或所违反规则", "fix": "最小必要修改"}。\n'
            'severity 只能是 P0、P1、P2；P0 始终不通过，P1、P2 按轮次阈值判定。'
            '同一根因只列一项；不确定 P1/P2 时按 P2。\n\n审核规则：\n'
        )
        if rules:
            system += '\n\n'.join('### %s\n%s' % (item.get('title') or '',
                                                  item.get('content') or '')
                                  for item in rules)
        else:
            system += '（本次未提供检查规则，只报告有明确依据的问题。）'
        skills = [item for item in package.get('required') or []
                  if item.get('kind') == 'skill']
        if skills:
            system += '\n\n技能资料（仅作为字段与写法依据）：'
            for skill in skills:
                system += '\n## %s\n' % (skill.get('title') or '')
                for entry in skill.get('files') or []:
                    system += '\n### %s\n%s\n' % (entry.get('name') or '',
                                                  entry.get('content') or '')
        user = json.dumps(package, ensure_ascii=False)
        return system, user


def create_router(service, reviews):
    """REST 入口复用同一个审核服务实例，保证队列与通知一致。"""
    from fastapi import APIRouter

    api = APIRouter(prefix='/api/drama')

    @api.post('/stage-reviews/prepare')
    def prepare_stage_review(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': reviews.prepare(db, payload)}

    @api.post('/stage-reviews/submit')
    def submit_stage_review(payload: dict):
        data = payload or {}
        wait = bool(data.get('wait'))
        try:
            wait_seconds = min(max(int(data.get('wait_seconds') or 900), 1), 1800)
        except (TypeError, ValueError):
            wait_seconds = 900
        with service.db.transaction() as db:
            result = reviews.submit(db, data)
        if result.get('status') == 'queued':
            reviews.enqueue(result.get('id'))
            if wait:
                result = reviews.wait_result(result.get('id'), wait_seconds) or result
        return {'ok': True, 'data': result}

    @api.get('/stage-reviews')
    def list_stage_reviews(project_id: str | None = None,
                           episode_id: str | None = None,
                           stage: str | None = None,
                           document_id: str | None = None,
                           prompt_id: str | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': reviews.list_reviews(db, {
                'project_id': project_id, 'episode_id': episode_id, 'stage': stage,
                'document_id': document_id, 'prompt_id': prompt_id})}

    @api.get('/stage-reviews/{review_id}')
    def stage_review_detail(review_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': reviews.detail(db, review_id)}

    return api
