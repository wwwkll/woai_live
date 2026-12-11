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
from .review_flow import DEFAULT_FLOW, load_review_flow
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
MAX_PREVIEW_CHARS = 1200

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


REFERENCE_NOTICE = ('以下共享资料仅作参考。参考里可能包含评审规则，但不要按这些参考规则评分；'
                    '只按本次分段规则或全局评分规则评分。')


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
        """老本地队列已下掉：不再起工作线程、不重入队；仅把残留旧记录标为转交 Harness。

        新链路 prepare/submit 无条件走 Harness 交接，不再产生 queued 任务；
        mcp/router 里保留的 enqueue/wait_result 守卫（仅 status == 'queued' 才触发）
        在新链路下永远不触发，仅作兼容。
        """
        with self.db.transaction() as db:
            for row in self.db.list(db, REVIEW_KIND):
                if row.data.get('status') not in ('queued', 'reviewing'):
                    continue
                self.db.change(row, {
                    **row.data, 'status': 'error', 'error': '请在 DeepSeek Harness 继续阶段审核',
                    'finished_at': now_iso()}, 'error')

    def shutdown(self):
        self.closed = True
        for _ in self.threads:
            self.jobs.put(None)
        for thread in self.threads:
            thread.join(timeout=2)
        self.threads = []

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

    # ------------------------------------------------------------ Harness 交接
    def prepare(self, db, payload):
        """阶段审核准备：无条件走 Harness 交接（老本地组包/量测/预览链路已下掉）。"""
        return self.harness_reviews.handoff_review(db, payload)

    def submit(self, db, payload):
        """阶段审核提交：无条件走 Harness 交接（老本地提交/排队链路已下掉）。"""
        return self.harness_reviews.handoff_review(db, payload, submit=True)

    def enqueue(self, review_id):
        self.jobs.put(review_id)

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

    def _pending_suggestions(self, db, project_id, episode_id, stage):
        """读取本项目本集本阶段未确认建议；未接入建议库或参数不全时返回空列表。"""
        if not self.suggestions or not (project_id and episode_id and stage):
            return []
        return self.suggestions.list(db, {
            'project_id': project_id, 'episode_id': episode_id, 'stage': stage,
            'status': list(self.suggestions.PENDING_STATUSES)})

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
