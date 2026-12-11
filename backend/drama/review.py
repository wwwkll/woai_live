"""短剧提示词的“最后检查”审核队列。

平台在提示词提交生成前调用审核模型；审核异步执行，MCP 只拿审核编号和状态。
审核模型开启思考，连续 60 秒没有新输出或调用报错时按通过处理，直接进入生成。
输出不是合法 JSON 时先内部重试一次，仍失败才放行；失败原文写入 logs/review.jsonl。
包含 P0/P1 的审核会把问题、模型输出和提示词快照写入 logs/review_issues/，保留 15 天，不入库。
"""
import hashlib
import json
import queue
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from ..config import project_path
from ..database import Entity, dump
from .review_scheduler import ReviewTargetLocks, retry_settings, retryable_status
from .service import DramaError, alive, normalize_tasks, now_iso, priority_value

# 重要坑位：REVIEW_TASK 是知识条目的任务名，不是 type。规则库页面把“最后检查”
# 显示成类型，但数据仍按 tasks=['最后检查'] + review_stages 存储；这里及所有查询
# 都不能改成按 type='最后检查' 过滤。详细说明见 doc/私有配置/数据库连接与表结构说明.md。
REVIEW_TASK = '最后检查'
REVIEW_STAGE = '写提示词'
REVIEW_LIMIT = 2
# 技术故障（没有可用审核结论）：记 error、不消耗审核次数；可由调用方显式放行。
TECHNICAL_ERRORS = ('model_error', 'timeout', 'invalid_output', 'partial_api_failure',
                    'review_api_error')
IDLE_SECONDS = 60
SEVERITIES = ('P0', 'P1', 'P2')
REVIEW_LOG_LIMIT = 20000
REVIEW_LOG_BYTES = 20 * 1024 ** 2
REVIEW_ISSUE_RETENTION_DAYS = 15
REVIEW_WAIT_SECONDS = 300
REVIEW_WAIT_MAX = 1800
# 只记录可能用于判断上游分配/缓存的路由响应头，不记录凭据或 Cookie。
ROUTE_HEADERS = ('server', 'via', 'x-request-id', 'x-provider', 'x-upstream',
                 'x-route', 'x-region', 'x-cache', 'x-cache-status',
                 'x-session-id', 'cf-ray')
# 与阶段审核一致：首个调用先落缓存，其余调用等前缀传播后再并发。
CACHE_WARMUP_MIN_SECONDS = 10
CACHE_WARMUP_MAX_SECONDS = 60
CACHE_TOKENS_PER_SECOND = 6000
# 批量审核的并发条数；只并行不同提示词，同一提示词内部的分段仍按缓存预热后并发。
REVIEW_CONCURRENCY_DEFAULT = 10
REVIEW_CONCURRENCY_MAX = 10


class ReviewLog:
    """审核解析失败日志：只追加 JSONL，不阻塞审核；写失败不影响放行。"""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()

    def write(self, value):
        try:
            with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size > REVIEW_LOG_BYTES:
                    self.path.replace(self.path.with_name(self.path.name + '.1'))
                with self.path.open('a', encoding='utf-8') as target:
                    target.write(json.dumps(value, ensure_ascii=False) + '\n')
        except OSError:
            pass


class ReviewIssueLog:
    """P0/P1 问题快照：本地按天追加，超过 15 天自动清理，不入库。"""

    def __init__(self, root, retention_days=REVIEW_ISSUE_RETENTION_DAYS):
        self.root = Path(root)
        self.retention_days = retention_days
        self.lock = threading.Lock()
        self.cleanup()

    def cleanup(self):
        cutoff = datetime.now().date() - timedelta(days=self.retention_days)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            for path in self.root.glob('*.jsonl'):
                try:
                    day = datetime.strptime(path.stem, '%Y-%m-%d').date()
                except ValueError:
                    continue
                if day < cutoff:
                    path.unlink(missing_ok=True)
        except OSError:
            pass

    def write(self, value):
        try:
            self.cleanup()
            with self.lock:
                self.root.mkdir(parents=True, exist_ok=True)
                path = self.root / (datetime.now().strftime('%Y-%m-%d') + '.jsonl')
                with path.open('a', encoding='utf-8') as target:
                    target.write(json.dumps(value, ensure_ascii=False) + '\n')
        except OSError:
            pass


def review_stages(row):
    """规则适用的检查阶段；旧“最后检查”规则只用于写提示词。"""
    values = row.data.get('review_stages')
    if values:
        return list(values)
    if REVIEW_TASK in normalize_tasks(row.data.get('tasks')):
        return [REVIEW_STAGE]
    return []


def review_line(row):
    """知识条目的审核线；旧规则默认规则线，旧技能两线都可用。"""
    value = str((row.data or {}).get('line') or '').strip()
    if value in ('rule', 'suggestion', 'both'):
        return value
    return 'both' if row.data.get('type') == 'skill' else 'rule'


def review_rules(db, database, project_id):
    """读取项目当前题材分类适用的“最后检查”规则正文。"""
    from . import rules as rule_scope
    project = db.get(Entity, project_id)
    by_id, by_name = rule_scope.project_maps(database, db)
    rows = []
    for row in alive(database.list(db, 'drama_knowledge_item')):
        if row.data.get('kind') != 'rule' or row.data.get('type') == 'skill':
            continue
        # 写提示词最后检查只使用规则线；建议线规则不进入本阶段。
        if review_line(row) == 'suggestion':
            continue
        tasks = normalize_tasks(row.data.get('tasks'))
        timing = row.data.get('timing')
        # 检查标准按分类取：交付前检查的适用阶段，或旧“最后检查”任务且检查阶段匹配。
        if not (timing == '交付前检查' or REVIEW_TASK in tasks):
            continue
        if REVIEW_STAGE not in review_stages(row):
            continue
        if not rule_scope.applies(row, project, by_id, by_name):
            continue
        if not str(row.data.get('body') or '').strip():
            continue
        rows.append(row)
    rows.sort(key=lambda row: (priority_value(row.data.get('priority')),
                               row.created, row.id))
    return rows


def review_skills(db, database, project_id):
    """读取项目当前题材分类适用的技能全文，供最后检查对照。"""
    from . import rules as rule_scope
    project = db.get(Entity, project_id)
    by_id, by_name = rule_scope.project_maps(database, db)
    rows = []
    for row in alive(database.list(db, 'drama_knowledge_item')):
        if row.data.get('kind') != 'rule' or row.data.get('type') != 'skill':
            continue
        # 写提示词最后检查只使用规则线；建议线技能不作为检查标准。
        if review_line(row) == 'suggestion':
            continue
        tasks = normalize_tasks(row.data.get('tasks'))
        if tasks and REVIEW_STAGE not in tasks and not (
                REVIEW_STAGE == '写提示词' and '转分镜' in tasks):
            continue
        if not rule_scope.applies(row, project, by_id, by_name):
            continue
        rows.append(row)
    rows.sort(key=lambda row: (priority_value(row.data.get('priority')),
                               row.created, row.id))
    return rows


def review_references(db, database, project_id):
    """写提示词阶段适用的创作规范；随最后检查作为共享参考，不参与分段评分。"""
    from . import rules as rule_scope
    project = db.get(Entity, project_id)
    by_id, by_name = rule_scope.project_maps(database, db)
    rows = []
    for row in alive(database.list(db, 'drama_knowledge_item')):
        if row.data.get('kind') != 'rule' or row.data.get('type') == 'skill':
            continue
        # 建议线规则只用于建议审核，不随最后检查作为共享参考。
        if review_line(row) == 'suggestion':
            continue
        if row.data.get('timing') not in ('创作前必读', '执行前必读'):
            continue
        if REVIEW_STAGE not in normalize_tasks(row.data.get('tasks')):
            continue
        if not rule_scope.applies(row, project, by_id, by_name):
            continue
        if not str(row.data.get('body') or '').strip():
            continue
        rows.append(row)
    rows.sort(key=lambda row: (priority_value(row.data.get('priority')),
                               row.created, row.id))
    return rows


def skill_entries(row):
    """技能主文件和全部子文件；主文件固定为 SKILL.md。"""
    entries = [{'name': 'SKILL.md', 'content': str(row.data.get('body') or '')}]
    for item in row.data.get('files') or []:
        name = str(item.get('name') or '').strip()
        if not name or name == 'SKILL.md':
            continue
        entries.append({'name': name, 'content': str(item.get('content') or '')})
    return entries


def review_snapshot(db, database, prompt, segment, episode, project, rules, skills=None,
                    references=None):
    """冻结本次审核输入，避免审核过程中内容变化后误用结果。"""
    refs = list(prompt.data.get('refs') or [])
    slots = dict(prompt.data.get('slots') or {})
    asset_ids = list(dict.fromkeys([*refs, *slots.values()]))
    assets = []
    for asset_id in asset_ids:
        row = db.get(Entity, asset_id) if asset_id else None
        if row is None or row.kind != 'drama_asset' or row.status == 'deleted':
            continue
        assets.append({'id': row.id, 'name': row.data.get('name'),
                       'type': row.data.get('type'), 'cat1': row.data.get('cat1'),
                       'desc': row.data.get('desc'), 'gen_prompt': row.data.get('gen_prompt')})
    from . import rules as rule_scope
    rule_items = []
    for row in rules:
        parsed = rule_scope.segment_public(row.data.get('body'))
        rule_items.append({
            'id': row.id, 'title': row.data.get('title'),
            'revision': row.data.get('revision') or 1,
            'body': row.data.get('body'),
            'role': row.data.get('role') or '',
            'matrix_segments': parsed['matrix_segments'],
            'segment_status': parsed['segment_status'],
            'global_reference': parsed['global_reference'],
        })
    upstream_documents = []
    # 生成前审核只看分镜设计；剧本、导演设计和原文不再附带，避免审核越到上游重复报问题。
    for row in database.list(db, 'drama_document', episode.id):
        if row.status in ('deleted', 'archived') or row.data.get('archived'):
            continue
        if row.data.get('type') != 'storyboard':
            continue
        upstream_documents.append({'type': 'storyboard', 'title': row.data.get('title'),
                                   'revision': row.data.get('revision') or 0,
                                   'content': row.data.get('draft') or ''})
    return {
        'project': {'id': project.id, 'name': project.data.get('name')},
        'episode': {'id': episode.id, 'no': episode.data.get('no'),
                    'title': episode.data.get('title')},
        'segment': {'id': segment.id, 'order': segment.data.get('order'),
                    'no': segment.data.get('no'), 'duration': segment.data.get('duration'),
                    'intro': segment.data.get('intro'),
                    'storyboard': segment.data.get('storyboard'),
                    'dialogue': segment.data.get('dialogue')},
        'prompt': {'id': prompt.id, 'pid': prompt.data.get('pid'),
                   'intro': prompt.data.get('intro'), 'prompt': prompt.data.get('prompt'),
                   'refs': refs, 'slots': slots},
        'assets': assets,
        'upstream_documents': upstream_documents,
        'skills': [{'skill_id': row.data.get('skill_id') or row.id,
                    'name': row.data.get('title') or row.id,
                    'files': skill_entries(row)} for row in (skills or [])],
        'rules': rule_items,
        'references': [{'id': row.id, 'title': row.data.get('title'),
                        'body': row.data.get('body')}
                       for row in (references or [])],
    }


def issue_snapshot(snapshot):
    """保存有问题的提示词快照；规则和技能只留标题、字数，避免重复存全文。"""
    data = snapshot or {}
    prompt = data.get('prompt') or {}
    segment = data.get('segment') or {}
    assets = [{'id': item.get('id'), 'name': item.get('name'), 'type': item.get('type'),
               'cat1': item.get('cat1'), 'desc': item.get('desc'),
               'gen_prompt': item.get('gen_prompt')}
              for item in (data.get('assets') or [])]
    rules = [{'id': item.get('id'), 'title': item.get('title'),
              'chars': len(str(item.get('body') or ''))}
             for item in (data.get('rules') or [])]
    skills = [{'skill_id': item.get('skill_id'), 'name': item.get('name'),
               'files': [{'name': entry.get('name'),
                          'chars': len(str(entry.get('content') or ''))}
                         for entry in (item.get('files') or [])]}
              for item in (data.get('skills') or [])]
    return {'project': data.get('project'), 'episode': data.get('episode'),
            'segment': segment, 'prompt': prompt, 'assets': assets,
            'rules': rules, 'skills': skills}


def snapshot_hash(snapshot):
    # 上一轮锚点只影响本轮提示词，不参与内容指纹，避免同一内容重复审核。
    value = {key: item for key, item in (snapshot or {}).items()
             if key != 'review_context'}
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def short_digest(value):
    """诊断用短哈希；只写入日志核对前缀是否一致，不进入提示词。"""
    return hashlib.sha256(str(value or '').encode('utf-8')).hexdigest()[:16]


def prompt_review(data):
    """提示词摘要里返回的审核状态。"""
    return {
        'status': data.get('review_status') or 'none',
        'count': int(data.get('review_count') or 0),
        'reason': data.get('review_reason') or '',
        'issues': list(data.get('review_issues') or []),
        'bypassed': data.get('review_bypassed') or '',
        'error_code': data.get('review_error_code') or '',
        'error': data.get('review_error') or '',
        'generation_allowed': bool(data.get('review_generation_allowed')),
        'updated_at': data.get('review_updated_at') or '',
        'review_id': data.get('review_job_id') or '',
        'generation_job_id': data.get('review_generation_job_id') or '',
        'generation_error': data.get('review_generation_error') or '',
        'partial': bool(data.get('review_partial')),
        'failed_calls': list(data.get('review_failed_calls') or []),
        'covered_calls': list(data.get('review_covered_calls') or []),
        'queue_position': data.get('queue_position'),
    }


def review_summary(row):
    data = row.data
    return {
        'id': row.id, 'prompt_id': data.get('prompt_id'),
        'segment_id': data.get('segment_id'), 'episode_id': data.get('episode_id'),
        'project_id': data.get('project_id'), 'status': data.get('status') or row.status,
        'attempt': data.get('attempt'), 'reason': data.get('reason') or '',
        'issues': list(data.get('issues') or []), 'bypass': data.get('bypass') or '',
        'error': data.get('error') or '',
        'error_code': data.get('error_code') or '',
        'generation_job_id': data.get('generation_job_id') or '',
        'rule_revisions': [{'id': item.get('id'), 'title': item.get('title'),
                            'revision': item.get('revision')}
                           for item in (data.get('snapshot') or {}).get('rules') or []],
        'started_at': data.get('started_at') or '', 'finished_at': data.get('finished_at') or '',
        'created_at': data.get('created_at') or '',
        'partial': bool(data.get('partial')),
        'failed_calls': list(data.get('failed_calls') or []),
        'covered_calls': list(data.get('covered_calls') or []),
        'total_calls': int(data.get('total_calls') or 0),
        'queue_position': data.get('queue_position'),
    }


class ReviewBypass(Exception):
    """审核模型无输出、调用失败或输出不可解析；按通过处理。"""

    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def matrix_rules(snapshot):
    """按分段派发的规则；没有完整分段或声明为共享参考的规则不参与矩阵。"""
    result = []
    for item in snapshot.get('rules') or []:
        if item.get('role') == 'global_reference':
            continue
        if item.get('segment_status') == 'ok' and item.get('matrix_segments'):
            result.append(item)
    return result


def build_review_messages(snapshot, segment_index=None):
    rules = snapshot.get('rules') or []
    matrix = matrix_rules(snapshot)
    if matrix:
        selected = {item.get('id') for item in matrix}
        shared = [item for item in rules if item.get('id') not in selected]
    else:
        shared = rules
    system = (
        '你是短剧提示词的“最后检查”审核员。严格按下面给出的审核规则逐条检查，'
        '不补充规则之外的要求。只输出 JSON，不要输出思考过程、不要加代码块围栏、不要输出前后说明。'
        '不要判断通过与否，PASS/FAIL 由程序按问题等级判定。\n'
        '输出格式：{"issues": []}。有问题时每个独立问题列一项：'
        '{"issues": [{"segment": "第3段", "location": "detailed_description / Shot 2", '
        '"severity": "P1", "problem": "具体矛盾或所违反的规则，必要时用「」引用少量原文", '
        '"fix": "最小必要修改"}]}。\n'
        '没有问题时返回 {"issues": []}；有问题时只列问题项，不列通过项、不打分、不输出检查过程。\n'
        'segment 写片段编号或片段名，全局问题写“本次提交”。'
        'location 写字段名、Shot 或具体句子，用于段内定位。\n'
        'severity 只能是 P0、P1、P2：'
        'P0 是单条即可阻断，明确违反硬性要求并会直接影响成片正确性、可用性，或导致无法生成；'
        'P1 是部分不符合要求，明确影响片段质量或需要返工，但可局部修改；'
        'P2 是轻微不符合、表述不严谨或一致性问题，不影响生成正确性和验收结论；同一轮达到 3 条 P2 时整体不通过。'
        '定级看影响不看出现次数；不确定 P1/P2 时按 P2，不确定 P0/P1 时只有能说明具体成片后果才定 P0。\n'
        '同一根因只列一项；跨多个片段且修法相同时，segment 写“本次提交”，在 problem 中列出涉及段落。'
        'problem 引用冲突原文时用「」原样摘录，能对应规则编号的写上编号；fix 只写最小修改点，不重写整段。\n'
        '同一提示词已有上一轮审核结论时，先核对上一轮问题是否已修；与上一轮已确认结论相反的判断必须写明规则依据，不能无依据改口。'
        '规则修订号已变化时，以本次规则为准，并在 problem 中标明“规范更新”和对应规则。\n\n'
        '审核规则：\n'
    )
    system += '\n\n'.join('### %s\n%s' % (item.get('title') or '', item.get('body') or '')
                          for item in shared)
    references = snapshot.get('references') or []
    if references:
        system += ('\n\n写提示词创作规范（只作为写法、字段和结构的核对依据，'
                   '不是本次分段评分规则；审核要求仍以本次分段规则为准）：')
        system += '\n\n' + '\n\n'.join(
            '### %s\n%s' % (item.get('title') or '', item.get('body') or '')
            for item in references)
    skills = snapshot.get('skills') or []
    if skills:
        system += ('\n\n技能资料（项目适用技能的主文件与全部子文件，'
                   '只作为写法、字段和结构的核对依据，不是额外审核规则；'
                   '审核要求仍以上面的审核规则为准）：')
        for skill in skills:
            system += '\n\n## %s\n' % (skill.get('name') or skill.get('skill_id') or '')
            for entry in skill.get('files') or []:
                system += '\n### %s\n%s\n' % (entry.get('name') or '',
                                              entry.get('content') or '')
    user = json.dumps({key: value for key, value in snapshot.items()
                       if key not in ('rules', 'skills', 'review_context')},
                      ensure_ascii=False)
    context = snapshot.get('review_context')
    if context:
        changes = context.get('rule_changes') or []
        labels = '；'.join('%s（修订 %s→%s）' % (item.get('title') or item.get('id'),
                                                 item.get('from'), item.get('to'))
                          for item in changes) or '无'
        user = ('上一轮审核锚点（只用于对齐口径，不替代本次规则）：\n'
                '上一轮结论：%s；上一轮问题数：%s；规则修订变化：%s\n%s\n\n'
                % (context.get('status') or '', context.get('issue_count') or 0, labels,
                   json.dumps(context, ensure_ascii=False)) + user)
    if matrix and segment_index:
        blocks = []
        for item in matrix:
            segments = item.get('matrix_segments') or []
            index = int(segment_index)
            if len(segments) < index:
                continue
            segment = segments[index - 1]
            body = str(item.get('body') or '').split('\n')
            start = int(segment.get('start_line') or 1) - 1
            end = int(segment.get('end_line') or len(body))
            blocks.append('### %s（%s）\n%s' % (
                item.get('title') or '', segment.get('title') or '',
                '\n'.join(body[start:end])))
        user += '\n\n本次分段审核规则（只按本段评分）：\n' + '\n\n'.join(blocks)
    return system, user


def review_issue_text(issue):
    """把一条问题压成界面和摘要可读的一句话。"""
    if not isinstance(issue, dict):
        return str(issue or '').strip()
    prefix = ' '.join(str(issue.get(key) or '').strip()
                      for key in ('segment', 'location')).strip()
    problem = str(issue.get('problem') or '').strip()
    if prefix and problem:
        return prefix + '：' + problem
    return problem or prefix


def issue_id(prompt_id, issue):
    """跨轮稳定的问题编号：同一提示词下同一问题内容复用同编号，便于核对已修/仍在。"""
    payload = json.dumps({
        'prompt_id': prompt_id or '',
        'segment': str(issue.get('segment') or '').strip(),
        'location': str(issue.get('location') or '').strip(),
        'problem': str(issue.get('problem') or '').strip(),
    }, ensure_ascii=False, sort_keys=True)
    return 'iss-' + hashlib.sha1(payload.encode('utf-8')).hexdigest()[:10]


def stamp_issue_ids(prompt_id, issues):
    """给本轮每条问题补稳定编号；模型未返回编号时由内容指纹生成。"""
    result = []
    for item in issues or []:
        if not isinstance(item, dict):
            result.append(item)
            continue
        value = dict(item)
        if not value.get('issue_id'):
            value['issue_id'] = issue_id(prompt_id, value)
        result.append(value)
    return result


def review_passed(issues):
    """任一条 P0 或 P1 都不通过；P2 达到 3 条也不通过；少于 3 条 P2 或没有问题时通过。"""
    severities = [issue.get('severity') if isinstance(issue, dict) else None
                  for issue in issues]
    return ('P0' not in severities and 'P1' not in severities
            and severities.count('P2') < 3)


def parse_review_output(text):
    value = (text or '').strip()
    if value.startswith('```'):
        value = value.strip('`')
        if value.startswith('json'):
            value = value[4:]
    start, end = value.find('{'), value.rfind('}')
    if start < 0 or end <= start:
        raise ReviewBypass('invalid_output', '审核输出无法解析，按通过处理')
    try:
        result = json.loads(value[start:end + 1])
    except ValueError:
        raise ReviewBypass('invalid_output', '审核输出无法解析，按通过处理') from None
    if not isinstance(result, dict) or not isinstance(result.get('issues'), list):
        raise ReviewBypass('invalid_output', '审核输出缺少问题项，按通过处理')
    issues = []
    for item in result['issues']:
        if not isinstance(item, dict):
            raise ReviewBypass('invalid_output', '审核问题项格式错误，按通过处理')
        severity = str(item.get('severity') or '').strip().upper()
        if severity not in SEVERITIES:
            raise ReviewBypass('invalid_output', '审核问题项缺少有效等级，按通过处理')
        problem = str(item.get('problem') or '').strip()
        if not problem:
            raise ReviewBypass('invalid_output', '审核问题项缺少问题说明，按通过处理')
        issues.append({
            'segment': str(item.get('segment') or '').strip(),
            'location': str(item.get('location') or '').strip(),
            'severity': severity,
            'type': str(item.get('type') or '').strip(),
            'problem': problem,
            'fix': str(item.get('fix') or '').strip(),
        })
    return {'issues': issues, 'reasons': [review_issue_text(item) for item in issues]}


def _strip_fence(text):
    value = (text or '').strip().lstrip('\ufeff').strip()
    if value.startswith('```'):
        value = re.sub(r'^```(?:json)?\s*', '', value)
        value = re.sub(r'\s*```$', '', value)
    return value.strip()


def _split_objects(text):
    """按花括号配平切顶层对象，跳过字符串内的括号，容忍尾部截断。"""
    chunks, depth, start, in_string, escaped = [], 0, None, False, False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == '{':
            if depth == 0:
                start = index
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0 and start is not None:
                chunks.append(text[start:index + 1])
                start = None
    return chunks


def _normalize_issues(items):
    """逐条校验；不合格的跳过并计数，不因一条坏掉整批。"""
    good, skipped = [], 0
    for item in items or []:
        if not isinstance(item, dict):
            skipped += 1
            continue
        severity = str(item.get('severity') or '').strip().upper()
        problem = str(item.get('problem') or '').strip()
        if severity not in SEVERITIES or not problem:
            skipped += 1
            continue
        good.append({
            'segment': str(item.get('segment') or '').strip(),
            'location': str(item.get('location') or '').strip(),
            'severity': severity,
            'type': str(item.get('type') or '').strip(),
            'problem': problem,
            'fix': str(item.get('fix') or '').strip(),
        })
    return good, skipped


def parse_review_output_tolerant(text):
    """容错解析审核输出：分级尝试，能救多少救多少。

    level 表示成功层级：1 整体解析（合法空问题列表也算 1）；2 截取首尾括号；
    3 按对象逐个切分；4 按字段名提取；0 表示没有任何可用结构，调用方据此决定
    是否视为"本轮未产出结论"，不得当作通过。
    """
    raw = text or ''
    value = _strip_fence(raw)
    level, items = 0, []
    if value:
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict) and isinstance(parsed.get('issues'), list):
                level, items = 1, parsed['issues']
        except ValueError:
            pass
    if not items and level == 0:
        start, end = value.find('{'), value.rfind('}')
        if 0 <= start < end:
            try:
                parsed = json.loads(value[start:end + 1])
                if isinstance(parsed, dict) and isinstance(parsed.get('issues'), list):
                    level, items = 2, parsed['issues']
            except ValueError:
                pass
    if not items and level == 0:
        index = value.find('"issues"')
        body = value[index:] if index >= 0 else value
        for chunk in _split_objects(body):
            try:
                parsed = json.loads(chunk)
            except ValueError:
                continue
            if isinstance(parsed, dict) and (parsed.get('problem') or parsed.get('severity')):
                items.append(parsed)
        if items:
            level = 3
    if not items and level == 0:
        for match in re.finditer(r'\{[^{}]*\}', value):
            found = {}
            for key in ('segment', 'location', 'severity', 'problem', 'fix'):
                hit = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % key, match.group(0))
                if hit:
                    try:
                        found[key] = json.loads('"%s"' % hit.group(1))
                    except ValueError:
                        found[key] = hit.group(1)
            if found.get('problem'):
                items.append(found)
        if items:
            level = 4
    issues, skipped = _normalize_issues(items)
    return {'issues': issues, 'level': level, 'parsed': len(items),
            'skipped': skipped, 'raw_chars': len(raw),
            'error': '' if level else ('审核输出为空' if not value else '审核输出无法解析')}


class PlatformReviewer:
    """调用平台大模型做审核；思考只在审核请求里开启。"""

    def __init__(self, service):
        self.service = service
        self.last_raw = None
        self.session_id = None
        self.last_meta = {}

    def _model_info(self):
        """优先使用“审核”场景绑定；未绑定时沿用旧单一语言服务配置。"""
        from ..llm_services import LLMServices
        with self.service.db.transaction() as db:
            resolved = LLMServices(self.service).resolve(db, 'review')
            if resolved:
                return {'provider': resolved['provider'], 'endpoint': resolved['endpoint'],
                        'model': resolved['model'], 'key': resolved['key'],
                        'params': resolved['params'], 'binding_id': resolved['binding_id']}
            row = db.get(Entity, 'llm')
            return dump(row) if row is not None else {}

    def review(self, snapshot, thinking=True, segment_index=None):
        self.last_raw = None
        self.last_meta = {}
        if self.service.simulation:
            return {'passed': True, 'reasons': [], 'issues': [], 'bypass': 'simulation'}
        info = self._model_info()
        endpoint = info.get('endpoint') or ''
        model = info.get('model') or ''
        provider = info.get('provider') or 'deepseek'
        key = info.get('key') or ''
        if not key:
            key_ref = info.get('key_ref') or ''
            key = self.service.vault.get(key_ref) if key_ref else ''
        if not endpoint or not model or not key:
            raise ReviewBypass('unconfigured', '审核模型未配置，按通过处理')
        system, user = build_review_messages(snapshot, segment_index)
        params = info.get('params') or {}
        max_tokens = int(params.get('max_output_tokens')
                         or (self.service.config.get('models', {}).get('llm', {})
                             .get('review_max_tokens', 100000)))
        rules = snapshot.get('rules') or []
        skills = snapshot.get('skills') or []
        # 诊断字段只用于事后核对缓存为什么没命中，不改变提示词内容和顺序。
        self.last_meta = {
            'model': model, 'provider': provider,
            'binding_id': info.get('binding_id') or '',
            'protocol': 'openai_chat', 'max_tokens': max_tokens,
            'thinking_requested': bool(thinking),
            'thinking_sent': provider == 'deepseek',
            'system_chars': len(system), 'user_chars': len(user),
            'prefix_hash': short_digest(system),
            'request_hash': short_digest(system + '\n\n' + user),
            'rules_hash': short_digest(json.dumps(
                [(item.get('id'), item.get('title'), item.get('body')) for item in rules],
                ensure_ascii=False)),
            'skills_hash': short_digest(json.dumps(skills, ensure_ascii=False)),
            'rule_count': len(rules), 'skill_count': len(skills),
        }
        payload = {
            'model': model, 'stream': True,
            'max_tokens': max_tokens, 'temperature': 0.2,
            'messages': [{'role': 'system', 'content': system},
                         {'role': 'user', 'content': user}],
        }
        if provider == 'deepseek':
            # 思考模式在供应商侧默认开启，重试必须显式 disabled，不能省略。
            payload['thinking'] = {'type': 'enabled' if thinking else 'disabled'}
            # 流式响应默认不带用量；显式要求末尾返回 usage，才能记录缓存命中。
            payload['stream_options'] = {'include_usage': True}
        from ..llm_services import new_session_id, usage_dict
        if not self.session_id:
            self.session_id = new_session_id()
        self.last_meta['session_id'] = self.session_id
        headers = {'Authorization': 'Bearer ' + key, 'Accept': 'text/event-stream'}
        if provider == 'opencode_go':
            headers.update({'User-Agent': 'woai-live/1.2',
                            'x-opencode-session': self.session_id})
        request_timeout = int(params.get('timeout_seconds') or IDLE_SECONDS)
        from ..llm_services import paths
        _, _, call_url = paths(provider, endpoint)
        chunks = []
        reasoning = []
        finish_reason = ''
        usage = {}
        started = time.time()
        self.last_meta['request_headers'] = sorted(headers.keys())
        window, interval, max_attempts = retry_settings(self.service)
        deadline = time.monotonic() + window
        attempt = 0
        while True:
            attempt += 1
            self.last_meta['attempt'] = attempt
            chunks = []
            reasoning = []
            finish_reason = ''
            usage = {}
            try:
                timeout = httpx.Timeout(min(IDLE_SECONDS, request_timeout),
                                        connect=5, write=10, pool=5)
                with httpx.Client(timeout=timeout) as client:
                    with client.stream('POST', call_url, json=payload,
                                       headers=headers) as response:
                        self.last_meta.update({
                            'status': response.status_code,
                            'headers_ms': int((time.time() - started) * 1000),
                            'route_headers': {
                                name: response.headers.get(name)
                                for name in ROUTE_HEADERS if response.headers.get(name)},
                            'header_names': sorted(response.headers.keys()),
                        })
                        if response.status_code != 200:
                            raise ReviewBypass(
                                'model_error',
                                '审核模型返回 %d，按通过处理' % response.status_code)
                        for line in response.iter_lines():
                            if not line or not line.startswith('data:'):
                                continue
                            data = line[5:].strip()
                            if data == '[DONE]':
                                break
                            try:
                                event = json.loads(data)
                            except ValueError:
                                continue
                            if isinstance(event.get('usage'), dict):
                                usage = event['usage']
                            choices = event.get('choices') or [{}]
                            choice = choices[0] or {}
                            delta = choice.get('delta') or {}
                            # 思考内容不进入最终审核文本，但保留尾部用于排查空内容或截断。
                            if delta.get('reasoning_content'):
                                reasoning.append(delta['reasoning_content'])
                            piece = delta.get('content') or ''
                            if piece:
                                chunks.append(piece)
                            if choice.get('finish_reason'):
                                finish_reason = choice['finish_reason']
                break
            except ReviewBypass as exc:
                status = (self.last_meta or {}).get('status')
                retryable = exc.code == 'timeout' or retryable_status(status)
                if (not retryable or attempt >= max_attempts
                        or time.monotonic() + interval > deadline):
                    raise
                self.last_meta['retry_count'] = attempt
                time.sleep(interval)
            except httpx.TimeoutException:
                if (attempt >= max_attempts
                        or time.monotonic() + interval > deadline):
                    raise ReviewBypass('timeout',
                                       '审核模型连续 60 秒没有新输出，按通过处理') from None
                self.last_meta['retry_count'] = attempt
                time.sleep(interval)
            except httpx.HTTPError:
                if (attempt >= max_attempts
                        or time.monotonic() + interval > deadline):
                    raise ReviewBypass('model_error',
                                       '审核模型请求失败，按通过处理') from None
                self.last_meta['retry_count'] = attempt
                time.sleep(interval)
        self.last_meta['total_ms'] = int((time.time() - started) * 1000)
        text = ''.join(chunks)
        reasoning_text = ''.join(reasoning)
        self.last_raw = {'content': text, 'reasoning': reasoning_text,
                         'finish_reason': finish_reason, 'thinking': thinking}
        result = parse_review_output(text)
        result['raw'] = text
        result['finish_reason'] = finish_reason
        result['usage'] = usage_dict(usage)
        result['thinking'] = thinking
        result['reasoning_chars'] = len(reasoning_text)
        result['reasoning_tail'] = reasoning_text[-2000:]
        result['invocation'] = dict(self.last_meta)
        return result

    def retry(self, snapshot, segment_index=None):
        """输出被思考耗尽时改用非思考模式重试，确保至少能产出 JSON。"""
        return self.review(snapshot, thinking=False, segment_index=segment_index)


class PromptReviewService:
    """审核任务队列；只在入队时唤醒线程，不轮询数据库。"""

    def __init__(self, service, queue_service=None, reviewer=None, scheduler=None,
                 target_locks=None):
        self.service = service
        self.generation = queue_service
        self.reviewer = reviewer or PlatformReviewer(service)
        self.scheduler = scheduler
        self.target_locks = target_locks or ReviewTargetLocks()
        root = service.config.get('logging', {}).get('root') or './logs'
        self.log = ReviewLog(project_path(root) / 'review.jsonl')
        self.issue_log = ReviewIssueLog(project_path(root) / 'review_issues')
        self.jobs = queue.Queue()
        self.waiters = {}
        self.waiters_lock = threading.Lock()
        self.closed = False
        self.threads = []

    def _target_lock(self, target):
        return self.target_locks.lock('prompt:' + str(target))

    def initialize(self, background=True):
        queued = []
        harness = getattr(self, 'harness_reviews', None)
        with self.service.db.transaction() as db:
            for row in self.service.db.list(db, 'drama_prompt_review'):
                if row.status == 'queued' and not harness:
                    queued.append(row.id)
                    continue
                if row.status not in ('queued', 'reviewing'):
                    continue
                self.service.db.change(row, {
                    **row.data, 'status': 'error', 'error': '服务重启，审核中断',
                    'finished_at': now_iso()}, 'error')
                prompt = db.get(Entity, row.data.get('prompt_id'))
                if prompt is not None and prompt.data.get('review_job_id') == row.id:
                    self.service.db.change(prompt, {
                        **prompt.data, 'review_status': 'none', 'review_job_id': '',
                        'review_reason': '服务重启，审核中断，请重新提交',
                        'review_updated_at': now_iso()})
        if background and not harness:
            for index in range(self._concurrency()):
                thread = threading.Thread(target=self._loop, daemon=True,
                                          name='drama-prompt-review-%d' % (index + 1))
                self.threads.append(thread)
                thread.start()
        for review_id in queued:
            self.jobs.put(review_id)

    def shutdown(self):
        self.closed = True
        for _ in self.threads:
            self.jobs.put(None)
        with self.waiters_lock:
            waiters = list(self.waiters.values())
            self.waiters.clear()
        for event in waiters:
            event.set()
        for thread in self.threads:
            thread.join(timeout=5)
        self.threads = []

    def _wait_event(self, review_id):
        """为一次等待登记内存事件；不查询数据库。"""
        with self.waiters_lock:
            event = self.waiters.get(review_id)
            if event is None:
                event = threading.Event()
                self.waiters[review_id] = event
            return event

    def _signal_review(self, review_id):
        """审核结束后唤醒等待方；同一个审核重复结束也只唤醒一次。"""
        with self.waiters_lock:
            event = self.waiters.pop(review_id, None)
        if event is not None:
            event.set()

    def _concurrency(self):
        """批量审核并发条数；自定义审核器保持单条，避免共享其内部状态。"""
        if not isinstance(self.reviewer, PlatformReviewer):
            return 1
        configured = (self.service.config.get('models', {}).get('llm', {})
                      .get('prompt_review_workers',
                           self.service.config.get('models', {}).get('llm', {})
                           .get('review_concurrency', REVIEW_CONCURRENCY_DEFAULT)))
        try:
            count = int(configured)
        except (TypeError, ValueError):
            count = REVIEW_CONCURRENCY_DEFAULT
        return max(1, min(REVIEW_CONCURRENCY_MAX, count))

    def _new_platform_reviewer(self):
        """创建单个审核线程使用的平台审核器；测试可替换该工厂注入替身。"""
        return PlatformReviewer(self.service)

    def _worker_reviewer(self):
        """每个审核线程使用独立审核器，避免并发时互相覆盖会话和原始输出。"""
        if isinstance(self.reviewer, PlatformReviewer):
            return self._new_platform_reviewer()
        return self.reviewer

    def _loop(self):
        reviewer = self._worker_reviewer()
        while not self.closed:
            try:
                self.process_one(wait=True, reviewer=reviewer)
            except Exception:
                continue

    def process_one(self, wait=False, reviewer=None):
        try:
            review_id = self.jobs.get(timeout=None if wait else 0)
        except queue.Empty:
            return False
        if review_id is None:
            self.jobs.task_done()
            return False
        try:
            self._run(review_id, reviewer)
        finally:
            self.jobs.task_done()
        return True

    def _context(self, db, value):
        segment_id = value.get('segment_id')
        segment = db.get(Entity, segment_id) if segment_id else None
        if segment is None or segment.kind != 'drama_segment' or segment.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段不存在', 404)
        prompt_id = value.get('prompt_id') or segment.data.get('selected_prompt_id')
        prompt = db.get(Entity, prompt_id) if prompt_id else None
        if prompt is None or prompt.kind != 'drama_prompt' or prompt.parent != segment.id \
                or prompt.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段没有可生成的提示词', 404)
        episode = db.get(Entity, segment.parent)
        if episode is None or episode.kind != 'drama_episode':
            raise DramaError('NOT_FOUND', '分镜段所属集不存在', 404)
        project = db.get(Entity, episode.parent)
        if project is None or project.kind != 'drama_project':
            raise DramaError('NOT_FOUND', '集所属项目不存在', 404)
        return segment, prompt, episode, project

    def _previous_context(self, db, prompt_id, rules):
        """同一提示词上一轮结论与规则修订变化，作为本轮审核锚点。"""
        rows = [row for row in self.service.db.list(db, 'drama_prompt_review', prompt_id)
                if row.status != 'reviewing']
        if not rows:
            return None
        last = rows[-1]
        previous = last.data.get('snapshot') or {}
        previous_rules = {item.get('id'): item for item in previous.get('rules') or []}
        changes = []
        for row in rules:
            old = (previous_rules.get(row.id) or {}).get('revision')
            new = row.data.get('revision') or 1
            if old is not None and int(old) != int(new):
                changes.append({'id': row.id, 'title': row.data.get('title'),
                                'from': int(old), 'to': int(new)})
        issues = [{'issue_id': item.get('issue_id'), 'segment': item.get('segment'),
                   'location': item.get('location'), 'severity': item.get('severity'),
                   'problem': item.get('problem'), 'fix': item.get('fix')}
                  for item in (last.data.get('issues') or []) if isinstance(item, dict)]
        return {
            'review_id': last.id, 'status': last.status,
            'attempt': last.data.get('attempt'),
            'finished_at': last.data.get('finished_at') or '',
            'issues': issues[:20], 'issue_count': len(issues),
            'rule_changes': changes,
        }

    def _wait_seconds(self, value):
        configured = (self.service.config.get('models', {}).get('llm', {})
                      .get('review_wait_seconds', REVIEW_WAIT_SECONDS))
        try:
            seconds = int(value.get('wait_seconds') or configured)
        except (TypeError, ValueError):
            seconds = REVIEW_WAIT_SECONDS
        return max(1, min(REVIEW_WAIT_MAX, seconds))

    @staticmethod
    def _review_result(row, base, wait_seconds, timed_out):
        if row is None:
            return {**base, 'wait_timed_out': timed_out,
                    'reason': '审核记录不存在'}
        status = row.status if row.status in ('passed', 'failed', 'error', 'stale') \
            else 'reviewing'
        return {**base, 'status': status, 'review_status': row.status,
                'review_id': row.id,
                'reason': row.data.get('reason') or '',
                'issues': list(row.data.get('issues') or []),
                'bypass': row.data.get('bypass') or '',
                'partial': bool(row.data.get('partial')),
                'failed_calls': list(row.data.get('failed_calls') or []),
                'covered_calls': list(row.data.get('covered_calls') or []),
                'generation_job_id': row.data.get('generation_job_id') or '',
                'wait_timed_out': timed_out, 'wait_seconds': wait_seconds}

    def _wait_result(self, review_id, base, event, wait_seconds):
        """等待内存事件；超时后再读一次状态，避免刚好完成时误报超时。"""
        with self.service.db.transaction() as db:
            row = db.get(Entity, review_id)
            if row is not None and row.status not in ('queued', 'reviewing'):
                self._signal_review(review_id)
                return self._review_result(row, base, wait_seconds, False)
        if event.wait(wait_seconds):
            with self.service.db.transaction() as db:
                row = db.get(Entity, review_id)
            return self._review_result(row, base, wait_seconds, False)
        self._signal_review(review_id)
        with self.service.db.transaction() as db:
            row = db.get(Entity, review_id)
        if row is not None and row.status not in ('queued', 'reviewing'):
            return self._review_result(row, base, wait_seconds, False)
        return {**base, 'wait_timed_out': True,
                'reason': '审核仍在进行，请用 review_id 查询结果'}

    def wait_review(self, review_id, wait_seconds=None):
        """批量提交后的统一等待入口；先登记事件再读状态，避免完成与等待之间漏唤醒。"""
        seconds = max(1, min(REVIEW_WAIT_MAX, int(wait_seconds or REVIEW_WAIT_SECONDS)))
        event = self._wait_event(review_id)
        with self.service.db.transaction() as db:
            row = db.get(Entity, review_id)
        if row is None:
            self._signal_review(review_id)
            return {'review_id': review_id, 'status': 'error', 'reason': '审核记录不存在'}
        base = {'review_id': review_id, 'prompt_id': row.data.get('prompt_id'),
                'segment_id': row.data.get('segment_id')}
        if row.status not in ('queued', 'reviewing'):
            self._signal_review(review_id)
            return self._review_result(row, base, seconds, False)
        return self._wait_result(review_id, base, event, seconds)

    def submit(self, value):
        stage = value.get('stage') or 'pass1'
        review_only = bool(value.get('review_only'))
        if stage == 'pass2':
            if review_only:
                raise DramaError('INVALID_ARGUMENT', '单独审核只支持一采提示词，不支持二采阶段',
                                 field='stage', reason='只审不生成与二采互斥',
                                 allowed_values=['pass1'])
            return self._enqueue(value)
        if getattr(self, 'harness_reviews', None):
            return self.submit_harness(value, review_only)
        wait = value.get('wait')
        if wait is None:
            wait = True
        wait = bool(wait)
        wait_seconds = self._wait_seconds(value)
        # 记录调用方实际传入的等待参数，便于核对“提交后是否真的在等”。
        self.log.write({'time': now_iso(), 'event': 'review.submit',
                        'stage': stage, 'review_only': review_only,
                        'prompt_id': value.get('prompt_id') or value.get('segment_id'),
                        'wait': wait, 'wait_param': value.get('wait'),
                        'wait_seconds': wait_seconds,
                        'wait_seconds_param': value.get('wait_seconds')})
        decision = None
        with self.service.db.transaction() as db:
            segment, prompt, episode, project = self._context(db, value)
            if (prompt.data.get('videos') or prompt.data.get('video_asset_id')) \
                    and not value.get('rerun'):
                raise DramaError('ALREADY_GENERATED',
                                 '该提示词已有视频；需要更多选择请新增提示词', 409)
            rules = review_rules(db, self.service.db, project.id)
            skills = review_skills(db, self.service.db, project.id)
            # 只装入该提示词采用清单里声明的技能；未声明的同阶段技能不默认进入审核。
            used_ids = {str(item.get('skill_id')) for item in
                        (prompt.data.get('used_skills') or [])
                        if isinstance(item, dict) and item.get('skill_id')}
            skills = [row for row in skills
                      if (row.data.get('skill_id') or row.id) in used_ids]
            references = review_references(db, self.service.db, project.id)
            check_ids = {row.id for row in rules}
            references = [row for row in references if row.id not in check_ids]
            snapshot = review_snapshot(db, self.service.db, prompt, segment, episode,
                                       project, rules, skills, references)
            from .precheck import check_prompt
            blocking = check_prompt(snapshot)
            if blocking:
                raise DramaError(
                    'PRECHECK_FAILED',
                    '提交前机械核对未通过：' + '；'.join(
                        str(item.get('problem') or '') for item in blocking), 409,
                    extra={'issues': blocking,
                           'how': '按 issues 的定位和修法修改后重新提交；预检不消耗审核次数'})
            digest = snapshot_hash(snapshot)
            data = prompt.data
            status = data.get('review_status') or 'none'
            count = int(data.get('review_count') or 0)
            if status == 'passed' and data.get('review_approved_hash') == digest:
                decision = {'kind': 'queued', 'review_status': 'passed',
                            'review_count': count, 'reason': '已审核通过'}
            elif status == 'reviewing' and data.get('review_snapshot_hash') == digest:
                decision = {'kind': 'reviewing', 'review_id': data.get('review_job_id'),
                            'attempt': count + 1, 'review_count': count,
                            'remaining': max(0, REVIEW_LIMIT - count), 'enqueue': False}
            elif (status == 'error' and data.get('review_snapshot_hash') == digest
                  and value.get('allow_error') and not review_only):
                # 调用方明确选择：上次接口报错，不再重试，直接生成。
                self.service.db.change(prompt, {
                    **prompt.data, 'review_bypassed': 'error',
                    'review_generation_allowed': True,
                    'review_reason': '上次审核接口报错，调用方 allow_error=true 继续生成',
                    'review_error_code': data.get('review_error_code') or 'model_error',
                    'review_error': data.get('review_error') or '',
                    'review_updated_at': now_iso()})
                decision = {'kind': 'queued', 'review_status': 'error',
                            'review_count': count, 'bypassed': 'error',
                            'reason': '上次审核接口报错，按调用方要求继续生成'}
            elif status == 'failed' and data.get('review_snapshot_hash') == digest:
                decision = {'kind': 'failed', 'review_id': data.get('review_job_id'),
                            'review_count': count, 'reason': data.get('review_reason') or '',
                            'issues': list(data.get('review_issues') or []),
                            'remaining': max(0, REVIEW_LIMIT - count)}
            elif count >= REVIEW_LIMIT:
                history, max_total = set(), 0
                for row in self.service.db.list(db, 'drama_prompt_review'):
                    if row.data.get('prompt_id') != prompt.id:
                        continue
                    history.update(row.data.get('covered_calls') or [])
                    max_total = max(max_total, int(row.data.get('matrix_total')
                                                   or row.data.get('total_calls') or 0))
                if max_total > 1 and len(history) < max_total:
                    reason = '达到审核上限，但仍有分段从未成功审核，不能放行'
                    self.service.db.change(prompt, {
                        **data, 'review_status': 'failed', 'review_approved_hash': '',
                        'review_bypassed': '', 'review_reason': reason,
                        'review_updated_at': now_iso()})
                    decision = {'kind': 'failed', 'review_status': 'failed',
                                'review_count': count, 'reason': reason,
                                'issues': []}
                else:
                    self.service.db.change(prompt, {
                        **data, 'review_status': 'skipped', 'review_approved_hash': digest,
                        'review_bypassed': 'limit', 'review_reason': '达到审核上限，直接生成',
                        'review_updated_at': now_iso(), 'review_issues': []})
                    decision = {'kind': 'queued', 'review_status': 'skipped',
                                'review_count': count, 'reason': '达到审核上限，直接生成'}
            elif not rules:
                self.service.db.change(prompt, {
                    **data, 'review_status': 'passed', 'review_approved_hash': digest,
                    'review_bypassed': 'unconfigured', 'review_reason': '未配置审核规则，直接生成',
                    'review_updated_at': now_iso(), 'review_issues': []})
                decision = {'kind': 'queued', 'review_status': 'passed',
                            'review_count': count, 'reason': '未配置审核规则，直接生成',
                            'bypassed': 'unconfigured'}
            else:
                previous = self._previous_context(db, prompt.id, rules)
                snapshot_with_context = {**snapshot, 'review_context': previous} \
                    if previous else snapshot
                queued_ahead = len([row for row in
                                    self.service.db.list(db, 'drama_prompt_review')
                                    if row.status == 'queued'])
                review = self.service.db.add(db, 'drama_prompt_review', {
                    'prompt_id': prompt.id, 'segment_id': segment.id,
                    'episode_id': episode.id, 'project_id': project.id,
                    'status': 'queued', 'attempt': count + 1,
                    'queue_position': queued_ahead + 1,
                    'snapshot_hash': digest, 'snapshot': snapshot_with_context,
                    'stage': stage, 'rerun': bool(value.get('rerun')),
                    'review_only': review_only,
                    'created_at': now_iso(), 'started_at': None, 'finished_at': None,
                    'reason': '', 'issues': [], 'bypass': '', 'error': '',
                    'generation_job_id': '',
                }, 'queued', parent=prompt.id)
                self.service.db.change(prompt, {
                    **data, 'review_status': 'reviewing', 'review_job_id': review.id,
                    'review_snapshot_hash': digest, 'review_count': count,
                    'review_reason': '', 'review_issues': [], 'review_bypassed': '',
                    'review_error_code': '', 'review_error': '',
                    'review_generation_allowed': False,
                    'review_updated_at': now_iso()})
                decision = {'kind': 'reviewing', 'review_id': review.id,
                            'attempt': count + 1, 'review_count': count,
                            'remaining': max(0, REVIEW_LIMIT - count), 'enqueue': True}
        if decision['kind'] == 'reviewing':
            review_id = decision.get('review_id')
            event = self._wait_event(review_id) if wait and review_id else None
            if decision.get('enqueue'):
                self.jobs.put(review_id)
            base = {**decision, 'prompt_id': prompt.id, 'prompt_version': prompt.version,
                    'status': 'reviewing' if wait else 'queued',
                    'queued': not wait}
            if not wait or event is None:
                return base
            return self._wait_result(review_id, base, event, wait_seconds)
        if decision['kind'] == 'failed':
            return {**decision, 'prompt_id': prompt.id, 'prompt_version': prompt.version,
                    'status': 'failed'}
        if decision['kind'] == 'error':
            return {**decision, 'prompt_id': prompt.id, 'prompt_version': prompt.version,
                    'status': 'error'}
        if review_only:
            return {**decision, 'prompt_id': prompt.id, 'prompt_version': prompt.version,
                    'status': decision.get('review_status') or 'passed',
                    'generation_enqueue': False}
        job = self._enqueue({**value, 'prompt_id': prompt.id})
        return {**job, 'status': 'queued', 'prompt_version': prompt.version,
                'review': decision,
                'review_skipped': decision.get('review_status') in ('skipped', 'passed')}

    def submit_harness(self, value, review_only):
        with self.service.db.transaction() as db:
            segment, prompt, episode, project = self._context(db, value)
            result = self.harness_reviews.handoff_review(db, {'project_id': project.id, 'episode_id': episode.id,
                'stage': '写提示词', 'prompt_id': prompt.id}, submit=True)
            result.update(prompt_id=prompt.id, prompt_version=prompt.version, segment_id=segment.id)
            if result['status'] != 'released':
                return result
            from .pipeline_production import confirm_media, confirmed_inputs
            adopted = prompt.data.get('adopted_storyboard') or {}
            frames = (confirmed_inputs(self.harness_reviews.mcp.drama, db, episode.id, project.id, segment.id, adopted)
                      if adopted else [])
            if not frames or not confirm_media(prompt.data.get('confirmed_keyframes') or [], frames):
                raise DramaError('CONFLICT', '已确认关键帧发生变化，请回原 Harness 对话核对', 409)
            from .precheck import check_prompt
            snapshot = review_snapshot(db, self.service.db, prompt, segment, episode, project, [], [], [])
            if issues := check_prompt(snapshot):
                raise DramaError('PRECHECK_FAILED', '提交前机械核对未通过', 409, extra={'issues': issues})
        if review_only:
            return {**result, 'status': 'passed', 'generation_enqueue': False}
        job = self._enqueue({**value, 'prompt_id': result['prompt_id']})
        return {**job, 'status': 'queued', 'review': result, 'review_skipped': True, 'prompt_version': result['prompt_version']}

    def _enqueue(self, value):
        if self.generation is None:
            raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
        return self.generation.enqueue(value.get('segment_id'), {
            'prompt_id': value.get('prompt_id'),
            'stage': value.get('stage') or 'pass1',
            'rerun': bool(value.get('rerun')),
        })

    def _log_bypass(self, review, attempt, error, raw, reviewer=None):
        """记录解析失败或放行原因；原文只保留头部和尾部，避免日志无限增长。"""
        raw = raw or {}
        content = str(raw.get('content') or '')
        reasoning = str(raw.get('reasoning') or '')
        self.log.write({
            'time': now_iso(),
            'event': 'review.parse_failed' if error.code == 'invalid_output' else 'review.bypass',
            'review_id': review.id,
            'prompt_id': review.data.get('prompt_id'),
            'attempt': attempt,
            'code': error.code,
            'reason': error.reason,
            'content_chars': len(content),
            'reasoning_chars': len(reasoning),
            'finish_reason': raw.get('finish_reason') or '',
            'thinking': raw.get('thinking'),
            'content': content[:REVIEW_LOG_LIMIT],
            'content_tail': content[-2000:],
            'reasoning_tail': reasoning[-2000:],
            'invocation': getattr(reviewer or self.reviewer, 'last_meta', None) or {},
        })

    def _run(self, review_id, reviewer=None):
        try:
            self._run_inner(review_id, reviewer)
        except Exception as exc:
            # 队列循环会吞掉异常；这里必须留档，否则审核会永久停在“审核中”。
            self.log.write({'time': now_iso(), 'event': 'review.error',
                            'review_id': review_id, 'error': repr(exc),
                            'traceback': traceback.format_exc()[-4000:]})
        finally:
            self._signal_review(review_id)

    def _run_inner(self, review_id, reviewer=None):
        with self.service.db.transaction() as db:
            review = db.get(Entity, review_id)
            target = review.data.get('prompt_id') if review is not None else ''
        with self._target_lock(target or review_id):
            return self._run_inner_locked(review_id, reviewer)

    def _run_inner_locked(self, review_id, reviewer=None):
        reviewer = reviewer or self.reviewer
        with self.service.db.transaction() as db:
            review = db.get(Entity, review_id)
            if review is None or review.kind != 'drama_prompt_review' \
                    or review.status not in ('queued', 'reviewing'):
                return
            if review.status == 'queued':
                self.service.db.change(review, {
                    **review.data, 'status': 'reviewing', 'queue_position': 0,
                    'started_at': now_iso()}, 'reviewing')
            prompt = db.get(Entity, review.data.get('prompt_id'))
            if prompt is None or prompt.data.get('review_snapshot_hash') != \
                    review.data.get('snapshot_hash'):
                self.service.db.change(review, {
                    **review.data, 'status': 'stale', 'error': '审核期间内容已变化，本次结果作废',
                    'finished_at': now_iso()}, 'stale')
                if prompt is not None:
                    self.service.db.change(prompt, {
                        **prompt.data, 'review_status': 'none', 'review_job_id': '',
                        'review_reason': '审核期间内容已变化，请重新提交',
                        'review_updated_at': now_iso()})
                return
            snapshot = review.data.get('snapshot') or {}
            self.service.db.change(review, {
                **review.data, 'started_at': now_iso()})
        attempt = 0
        if hasattr(reviewer, 'session_id'):
            from ..llm_services import new_session_id
            project_id = (snapshot.get('project') or {}).get('id') or ''
            # 同一项目复用同一个会话标识，供需要路由/缓存亲和的供应商使用。
            reviewer.session_id = (('woai-drama-%s' % project_id)
                                   if project_id else new_session_id())
        matrix = matrix_rules(snapshot)
        if matrix and not (isinstance(reviewer, PlatformReviewer)
                           and self.service.simulation):
            result, attempt = self._run_matrix(review, snapshot, matrix, reviewer)
        else:
            while True:
                attempt += 1
                try:
                    if attempt > 1 and hasattr(reviewer, 'retry'):
                        result = self._single_call(
                            lambda: reviewer.retry(snapshot),
                            group=review.data.get('project_id') or '')
                    else:
                        result = self._single_call(
                            lambda: reviewer.review(snapshot),
                            group=review.data.get('project_id') or '')
                    if attempt > 1:
                        self.log.write({'time': now_iso(), 'event': 'review.retry_passed',
                                        'review_id': review.id, 'attempt': attempt,
                                        'thinking': False})
                    break
                except ReviewBypass as exc:
                    self._log_bypass(review, attempt, exc,
                                     getattr(reviewer, 'last_raw', None), reviewer)
                    # 只有输出格式问题在内部重试一次；超时和调用错误仍按原策略放行。
                    if exc.code == 'invalid_output' and attempt == 1:
                        continue
                    result = {'passed': True, 'reasons': [exc.reason], 'issues': [],
                              'bypass': exc.code}
                    break
                except Exception:
                    self.log.write({'time': now_iso(), 'event': 'review.error',
                                    'review_id': review.id, 'attempt': attempt})
                    result = {'passed': True, 'reasons': ['审核模型调用失败，按通过处理'],
                              'issues': [], 'bypass': 'model_error'}
                    break
        result['call_attempt'] = attempt
        self._complete(review.id, result)

    def _matrix_reviewer(self, base=None):
        """矩阵并发调用各自使用独立审核器，但复用同一项目会话标识。"""
        base = base or self.reviewer
        if isinstance(base, PlatformReviewer):
            reviewer = PlatformReviewer(self.service)
            reviewer.session_id = base.session_id
            return reviewer
        return base

    @staticmethod
    def _merge_usage(entries):
        keys = ('prompt_tokens', 'completion_tokens', 'total_tokens',
                'cache_hit_tokens', 'cache_miss_tokens')
        total = {key: sum(int((item.get('usage') or {}).get(key) or 0)
                          for item in entries) for key in keys}
        total['cache_hit_rate'] = (round(total['cache_hit_tokens'] /
                                         total['prompt_tokens'], 4)
                                   if total['prompt_tokens'] else 0.0)
        return total

    def _call_matrix(self, snapshot, index, retry=False, reviewer=None):
        base = reviewer or self.reviewer
        reviewer = base if index == 1 else self._matrix_reviewer(base)
        try:
            if retry:
                return reviewer.retry(snapshot, segment_index=index), None
            return reviewer.review(snapshot, segment_index=index), None
        except ReviewBypass as exc:
            return None, exc
        except Exception:
            return None, ReviewBypass('model_error', '审核模型调用失败，按通过处理')

    def _log_call(self, review, index, value, attempt=1, timing=None):
        """分段调用完成即写一行用量，避免整批结束前看不到进度。"""
        usage = value.get('usage') or {}
        invocation = value.get('invocation') or {}
        self.log.write({
            'time': now_iso(), 'event': 'review.usage',
            'review_id': review.id, 'prompt_id': review.data.get('prompt_id'),
            'project_id': review.data.get('project_id'),
            'episode_id': review.data.get('episode_id'),
            'segment_id': review.data.get('segment_id'),
            'attempt': review.data.get('attempt'), 'call_attempt': attempt,
            'call_id': 'call-%d' % index, 'segment_index': index,
            'queue_ms': (timing or {}).get('queue_ms'),
            'call_ms': (timing or {}).get('call_ms'),
            'model': invocation.get('model'), 'provider': invocation.get('provider'),
            **invocation, **usage,
        })

    def _segment_indices(self, review, total):
        """上一轮有接口失败且内容未变时，只补未成功审过的分段。"""
        digest = review.data.get('snapshot_hash')
        covered, partial = set(), False
        with self.service.db.transaction() as db:
            for row in self.service.db.list(db, 'drama_prompt_review'):
                if row.id == review.id or row.data.get('prompt_id') != \
                        review.data.get('prompt_id'):
                    continue
                if row.data.get('snapshot_hash') != digest:
                    continue
                if row.data.get('partial'):
                    partial = True
                covered.update(index for index in (row.data.get('covered_calls') or [])
                               if isinstance(index, int))
        if partial and covered and len(covered) < total:
            return [index for index in range(1, total + 1) if index not in covered]
        return list(range(1, total + 1))

    def _run_matrix(self, review, snapshot, matrix, reviewer=None):
        """按段派发：第一段先完成并预热缓存，其余段等待传播窗口后并发。"""
        reviewer = reviewer or self.reviewer
        total = max(len(item.get('matrix_segments') or []) for item in matrix)
        indices = self._segment_indices(review, total)
        group = review.data.get('project_id') or ''
        first_index = indices[0]
        outcomes = {}
        first, error = self._matrix_call(
            lambda: self._call_matrix(snapshot, first_index, reviewer=reviewer), group=group)
        if error is not None:
            if error.code == 'invalid_output':
                self._log_bypass(review, first_index, error,
                                 getattr(reviewer, 'last_raw', None), reviewer)
                first, error = self._matrix_call(
                    lambda: self._call_matrix(snapshot, first_index, retry=True,
                                              reviewer=reviewer), group=group)
            if error is not None:
                self._log_bypass(review, first_index, error,
                                 getattr(reviewer, 'last_raw', None), reviewer)
                return ({'issues': [], 'reasons': [error.reason], 'bypass': error.code,
                         'usage_list': [], 'matrix_total': total,
                         'total_calls': len(indices)}, 1)
        outcomes[first_index] = (first, None)
        self._log_call(review, first_index, first)
        if len(indices) > 1:
            usage = first.get('usage') or {}
            wait_seconds = min(max(
                CACHE_WARMUP_MIN_SECONDS,
                round(int(usage.get('prompt_tokens') or 0) / CACHE_TOKENS_PER_SECOND)),
                CACHE_WARMUP_MAX_SECONDS)
            self.log.write({
                'time': now_iso(), 'event': 'review.matrix',
                'review_id': review.id, 'calls': len(indices), 'wait_seconds': wait_seconds,
                'prefix_hash': (first.get('invocation') or {}).get('prefix_hash')})
            time.sleep(wait_seconds)
            rest = indices[1:]
            calls = [lambda index=index: self._call_matrix(
                snapshot, index, False, reviewer) for index in rest]
            if self.scheduler is not None:
                results = self.scheduler.run(calls, group=group)
                for index, (wrapped, failed, ticket) in zip(rest, results):
                    if failed is not None:
                        outcomes[index] = (
                            None, ReviewBypass('model_error', '审核模型调用失败'))
                        continue
                    outcomes[index] = wrapped
                    if wrapped and wrapped[0] is not None:
                        self._log_call(review, index, wrapped[0],
                                       timing={'queue_ms': ticket.queue_ms,
                                               'call_ms': ticket.call_ms})
            else:
                with ThreadPoolExecutor(max_workers=max(1, len(rest))) as pool:
                    futures = {index: pool.submit(self._call_matrix, snapshot, index,
                                                  False, reviewer)
                               for index in rest}
                    for index, future in futures.items():
                        outcomes[index] = future.result()
                        value, error = outcomes[index]
                        if value is not None:
                            self._log_call(review, index, value)
        entries, issues, reasons, failed = [], [], [], []
        for index in indices:
            value, error = outcomes.get(index, (None, None))
            if error is not None or value is None:
                failed.append(index)
                self.log.write({'time': now_iso(), 'event': 'review.call_failed',
                                'review_id': review.id, 'call_id': 'call-%d' % index,
                                'segment_index': index, 'error': repr(error)})
                continue
            entry = {'call_id': 'call-%d' % index, 'segment_index': index,
                     'usage': value.get('usage') or {},
                     'invocation': value.get('invocation') or {}}
            entries.append(entry)
            for issue in value.get('issues') or []:
                item = dict(issue)
                item['call_id'] = entry['call_id']
                item['segment_index'] = index
                issues.append(item)
            reasons.extend(value.get('reasons') or [])
        if not entries:
            return ({'issues': [], 'reasons': ['审核模型调用失败，按通过处理'],
                     'bypass': 'model_error', 'usage_list': [],
                     'matrix_total': total, 'total_calls': len(indices)}, 1)
        if failed and len(failed) / max(1, len(indices)) > 0.3:
            return ({'issues': [], 'reasons': [
                '审核模型部分调用失败超过 30%，本轮未产出完整结论，不计审核次数'],
                'bypass': 'partial_api_failure', 'usage_list': entries,
                'failed_calls': failed, 'total_calls': len(indices),
                'matrix_total': total}, 1)
        result = {'issues': issues, 'reasons': reasons, 'bypass': '',
                  'usage': self._merge_usage(entries), 'usage_list': entries,
                  'total_calls': len(indices), 'matrix_total': total}
        if failed:
            result.update({'failed_calls': failed, 'partial': True})
        return result, 1

    def _matrix_call(self, fn, group=None):
        """单次矩阵调用经全局调度器；没有调度器时直接执行，兼容旧测试。"""
        if self.scheduler is None:
            return fn()
        value, error, _ = self.scheduler.run([fn], group=group)[0]
        if error is not None:
            return None, ReviewBypass('model_error', '审核模型调用失败')
        return value

    def _single_call(self, fn, group=None):
        if self.scheduler is None:
            return fn()
        return self.scheduler.run_one(fn, group=group)


    def _complete(self, review_id, result):
        enqueue = False
        issue_entry = None
        with self.service.db.transaction() as db:
            review = db.get(Entity, review_id)
            if review is None or review.status != 'reviewing':
                return
            prompt = db.get(Entity, review.data.get('prompt_id'))
            if prompt is None or prompt.data.get('review_snapshot_hash') != \
                    review.data.get('snapshot_hash'):
                self.service.db.change(review, {
                    **review.data, 'status': 'stale', 'error': '审核期间内容已变化，本次结果作废',
                    'finished_at': now_iso()}, 'stale')
                if prompt is not None:
                    self.service.db.change(prompt, {
                        **prompt.data, 'review_status': 'none', 'review_job_id': '',
                        'review_reason': '审核期间内容已变化，请重新提交',
                        'review_updated_at': now_iso()})
                return
            bypass = result.get('bypass') or ''
            technical_error = bypass in TECHNICAL_ERRORS
            issues = stamp_issue_ids(review.data.get('prompt_id'),
                                     result.get('issues') or result.get('items') or [])
            reasons = list(result.get('reasons') or [])
            if not reasons:
                reasons = [review_issue_text(item) for item in issues]
            # 审核模型只给问题项；PASS/FAIL 由程序按等级和数量判定。
            if technical_error:
                passed = False
            else:
                passed = bool(result.get('passed')) if bypass else review_passed(issues)
            count = int(prompt.data.get('review_count') or 0)
            partial = bool(result.get('partial'))
            failed_calls = list(result.get('failed_calls') or [])
            total_calls = int(result.get('total_calls') or 1)
            matrix_total = int(result.get('matrix_total') or total_calls)
            covered = [index for index in range(1, matrix_total + 1)
                       if index not in failed_calls and index in (
                           result.get('covered_calls')
                           or [item.get('segment_index') for item in (result.get('usage_list') or [])])]
            if partial:
                history = set()
                for row in self.service.db.list(db, 'drama_prompt_review'):
                    if row.id == review.id or row.data.get('prompt_id') != prompt.id:
                        continue
                    history.update(row.data.get('covered_calls') or [])
                all_covered = history | set(covered)
                covered = sorted(all_covered)
                # 提示词允许两次有效审核；第二次是最后一轮，未被覆盖的分段不能靠部分通过放行。
                if count + 1 >= REVIEW_LIMIT and matrix_total > 1 \
                        and len(all_covered) < matrix_total:
                    passed = False
                    reasons.append('最后一轮仍有分段未成功审核，不能按部分通过放行')
            if technical_error:
                reason_text = ('本次审核接口报错，未产出结论，未消耗审核次数；'
                               '可重新提交，或带 allow_error=true 继续生成：'
                               + ('；'.join(reasons) or bypass))
            elif passed and not bypass:
                reason_text = '审核通过'
            elif reasons:
                reason_text = '；'.join(reasons)
            else:
                reason_text = '审核通过' if passed else '审核不通过'
            if not bypass:
                count = min(REVIEW_LIMIT, count + 1)
            usage = result.get('usage') or {}
            review_data = {
                **review.data,
                'status': 'error' if technical_error else ('passed' if passed else 'failed'),
                'reason': reason_text, 'issues': issues, 'bypass': bypass,
                'error': reason_text if technical_error else '',
                'error_code': bypass if technical_error else '',
                'usage': usage, 'finished_at': now_iso(),
                'partial': partial, 'failed_calls': failed_calls,
                'total_calls': total_calls, 'matrix_total': matrix_total,
                'covered_calls': covered,
            }
            self.service.db.change(review, review_data, review_data['status'])
            usage_list = result.get('usage_list') or []
            model = review.data.get('model') or {}
            # 矩阵调用在完成时已逐段写过 usage；这里只补写非矩阵的单次调用。
            if not usage_list and usage:
                invocation = result.get('invocation') or {}
                self.log.write({
                    'time': now_iso(), 'event': 'review.usage',
                    'review_id': review.id, 'prompt_id': review.data.get('prompt_id'),
                    'project_id': review.data.get('project_id'),
                    'episode_id': review.data.get('episode_id'),
                    'segment_id': review.data.get('segment_id'),
                    'attempt': review.data.get('attempt'),
                    'call_attempt': result.get('call_attempt'),
                    'model': invocation.get('model') or model.get('model'),
                    'provider': invocation.get('provider') or model.get('provider'),
                    **invocation,
                    **usage,
                })
            prompt_data = {
                **prompt.data,
                'review_status': ('error' if technical_error
                                  else ('passed' if passed else 'failed')),
                'review_count': count, 'review_reason': reason_text,
                'review_issues': issues, 'review_bypassed': bypass,
                'review_error_code': bypass if technical_error else '',
                'review_error': reason_text if technical_error else '',
                'review_generation_allowed': False,
                'review_partial': partial,
                'review_failed_calls': failed_calls,
                'review_covered_calls': covered,
                'review_updated_at': now_iso(),
                'review_approved_hash': (review.data.get('snapshot_hash')
                                         if passed and not technical_error else ''),
                'review_generation_error': '',
            }
            self.service.db.change(prompt, prompt_data)
            # 单独提交审核只审不生成；提交生成的审核通过后自动入队。
            enqueue = (passed and not technical_error
                       and not review.data.get('review_only'))
            # P0/P1 单独留档：问题项、模型输出和有问题的提示词快照，只写本地文件。
            blocking = [item for item in issues
                        if isinstance(item, dict) and item.get('severity') in ('P0', 'P1')]
            if blocking and not bypass:
                raw = str(result.get('raw') or '')
                issue_entry = {
                    'time': now_iso(),
                    'review_id': review.id,
                    'prompt_id': review.data.get('prompt_id'),
                    'segment_id': review.data.get('segment_id'),
                    'episode_id': review.data.get('episode_id'),
                    'project_id': review.data.get('project_id'),
                    'attempt': review.data.get('attempt'),
                    'issues': blocking, 'usage': usage,
                    'prompt_snapshot': issue_snapshot(review.data.get('snapshot') or {}),
                    'model_output': {
                        'raw': raw[:REVIEW_LOG_LIMIT],
                        'raw_chars': len(raw),
                        'finish_reason': result.get('finish_reason') or '',
                        'thinking': result.get('thinking'),
                        'reasoning_chars': result.get('reasoning_chars') or 0,
                        'reasoning_tail': result.get('reasoning_tail') or '',
                    },
                }
        if issue_entry:
            self.issue_log.write(issue_entry)
        if enqueue:
            try:
                job = self.generation.enqueue(review.data.get('segment_id'), {
                    'prompt_id': review.data.get('prompt_id'),
                    'stage': review.data.get('stage') or 'pass1',
                    'rerun': bool(review.data.get('rerun')),
                })
            except Exception as exc:
                with self.service.db.transaction() as db:
                    row = db.get(Entity, review_id)
                    if row is not None:
                        self.service.db.change(row, {**row.data, 'generation_error': str(exc)})
                    prompt = db.get(Entity, review.data.get('prompt_id'))
                    if prompt is not None:
                        self.service.db.change(prompt, {
                            **prompt.data, 'review_generation_error': str(exc)})
            else:
                with self.service.db.transaction() as db:
                    row = db.get(Entity, review_id)
                    if row is not None:
                        self.service.db.change(row, {
                            **row.data, 'generation_job_id': job.get('id') or ''})
                    prompt = db.get(Entity, review.data.get('prompt_id'))
                    if prompt is not None:
                        self.service.db.change(prompt, {
                            **prompt.data, 'review_generation_job_id': job.get('id') or ''})
