"""短剧提示词的“最后检查”审核队列。

平台在提示词提交生成前调用审核模型；审核异步执行，MCP 只拿审核编号和状态。
审核模型开启思考，连续 60 秒没有新输出或调用报错时按通过处理，直接进入生成。
输出不是合法 JSON 时先内部重试一次，仍失败才放行；失败原文写入 logs/review.jsonl。
包含 P0/P1 的审核会把问题、模型输出和提示词快照写入 logs/review_issues/，保留 15 天，不入库。
"""
import hashlib
import json
import re
import threading
from pathlib import Path

from ..database import Entity
from .service import DramaError, alive, normalize_tasks, priority_value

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


class PromptReviewService:
    """提示词审核提交经 Harness 交接；本地老执行栈已下掉，只保留现行链路。"""

    def __init__(self, service, queue_service=None, reviewer=None, scheduler=None,
                 target_locks=None):
        # reviewer/scheduler/target_locks 是老执行栈的接线参数，只保留签名兼容调用方。
        self.service = service
        self.generation = queue_service
        self.harness_reviews = None

    def initialize(self, background=True):
        return

    def shutdown(self):
        return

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

    def submit(self, value):
        stage = value.get('stage') or 'pass1'
        review_only = bool(value.get('review_only'))
        if stage == 'pass2':
            if review_only:
                raise DramaError('INVALID_ARGUMENT', '单独审核只支持一采提示词，不支持二采阶段',
                                 field='stage', reason='只审不生成与二采互斥',
                                 allowed_values=['pass1'])
            return self._enqueue(value)
        # 现行链路无条件走 Harness 交接；本地执行栈已下掉。
        return self.submit_harness(value, review_only)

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


