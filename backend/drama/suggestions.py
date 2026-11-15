"""审核建议线：建议表与响应/确认记录、状态机、编号与放行统计。

数据复用 entities 表，按 kind 区分：
- drama_suggestion：一条建议一行，记录当前认定状态；parent 为所属集。
- drama_suggestion_event：每一次发现、响应或确认一行，只增不改；parent 为所属建议。

编号在首次入库时由平台分配（SUG-%06d），此后终身不变，不随内容或措辞变化重新生成。
建议与缺陷分开存放，不进入问题统计；P0 未确认不得放行。
"""
import json
import threading
from datetime import datetime

from ..database import dump
from .service import TZ

SUGGESTION_KIND = 'drama_suggestion'
EVENT_KIND = 'drama_suggestion_event'

# 提示词阶段不建建议线。
STAGES = ('写剧本', '导演设计', '转分镜')
TARGET_TYPES = ('document', 'prompt')
RANGE_TYPES = ('scene', 'beat', 'shot', 'prompt_range')
SEVERITIES = ('P0', 'P1', 'P2')
# 待响应 → 已采纳待修改 / 已响应不采纳；回应后由回归确认进入终态。
STATUSES = ('待响应', '已采纳待修改', '已修改待比较', '已确认', '保留原案',
            '已响应不采纳', '目标已变更')
# 尚未得到回归确认结论的状态；P0 处于这些状态时阻断放行。
PENDING_STATUSES = ('待响应', '已采纳待修改', '已修改待比较', '已响应不采纳')
FINAL_STATUSES = ('已确认', '保留原案', '目标已变更')
DECISIONS = ('adopt', 'reject')
CONFIRM_RESULTS = ('confirmed', 'rejected')
RECORD_TYPES = ('finding', 'response', 'confirmation', 'manual')
MAX_BATCH = 100

# 建议线协议与用语清单：随每条建议记录版本，系统追加到提示词尾部（实施契约 5.2、6）。
PROTOCOL_VERSION = 'suggestion-v1'
SUGGESTION_PROTOCOL = (
    '你是短剧创作的建议线审核员，只谈表演、调度、镜头与节奏上的创作选择，'
    '不发现、不转交硬事实缺陷；硬事实问题由规则线处理。'
    '只依据本次资料包提供的规则、原文、上游与候选全文判断，不要求也无法自行检索。'
    '建议用较宽泛的语言指出可尝试的方向，不把创作选择写成必须返工的缺陷。'
    '只输出 JSON，不要输出思考过程或代码块围栏。\n'
    '输出格式：{"suggestions": []}。每条建议列一项：'
    '{"observation": "当前表现", "range_type": "scene|beat|shot", '
    '"range_start": "起点", "range_end": "落点", "range_label": "可读位置", '
    '"evidence": [{"quote": "原文片段", "range": "位置"}], '
    '"options": [{"name": "方案一", "start": "起点", "trigger": "触发", '
    '"change": "变化", "landing": "落点", "effect": "预期效果"}], '
    '"cost": "代价", "keep_boundary": "必须保留", "missing_inputs": "需补资料", '
    '"verification": "文本与成片两类验证", '
    '"references": [{"skill_id": "技能编号", "revision": 1}], '
    '"severity": "P0|P1|P2", "stage_fields": {}}。\n'
    'severity 表示不采纳对成片的影响：P0 会破坏理解或交付，P1 明显削弱效果，'
    'P2 值得尝试但不阻断。没有把握时按 P2。每条建议必须给出方案与验证方式；'
    '确实缺少资料时写进 missing_inputs，不要编造。\n'
    'stage_fields 按阶段填写：写剧本填 scene_no、beat_start、beat_end、character_ids、'
    'touches_dialogue；导演设计填 scene_no、beat_start、beat_end、design_unit、'
    'dramatic_intent；转分镜填 shot_ids、storyboard_segment_id、group_range、cut_point。'
)
SUGGESTION_PHRASES = (
    '可用“可以试试”“或许会让”“如果不影响边界”“留一点空间”等留有余地的说法；'
    '避免“必须”“错误”“不符合规则”“返工”等缺陷判断用语。'
)


STAGE_FIELDS = {
    '写剧本': ('scene_no', 'beat_start', 'beat_end', 'character_ids', 'touches_dialogue'),
    '导演设计': ('scene_no', 'beat_start', 'beat_end', 'design_unit', 'dramatic_intent'),
    '转分镜': ('shot_ids', 'storyboard_segment_id', 'group_range', 'cut_point'),
}

# 建议必须能追溯的核心字段；缺项不拒绝入库，只标记不完整（见实施契约 5.2）。
# params 允许为空对象（没有额外参数），不作为缺项。
TRACE_FIELDS = ('target_id', 'target_revision', 'round_no', 'range_type', 'range_start',
                'range_end', 'range_label', 'observation', 'evidence', 'options',
                'keep_boundary', 'verification', 'severity', 'stage_fields', 'source',
                'rule_version', 'protocol_version', 'model')


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def _clean(value, limit=4000):
    return str(value or '').strip()[:limit]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _json(value, default):
    """结构化字段只接受对象或数组；字符串不猜测格式，避免把正文当结构写入。"""
    if isinstance(value, (dict, list)):
        return value
    return default


def _empty(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple)):
        return len(value) == 0
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value <= 0
    return False


def _strip_fence(text):
    value = (text or '').strip().lstrip('\ufeff').strip()
    if value.startswith('```'):
        value = value[3:]
        if value.startswith('json'):
            value = value[4:]
        if value.endswith('```'):
            value = value[:-3]
    return value.strip()


def _split_objects(text):
    """按花括号配平切顶层对象，跳过字符串内的括号。"""
    chunks, depth, start, in_string, escaped = [], 0, None, False, False
    for index, char in enumerate(text or ''):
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


def _normalize_suggestion(item):
    """把模型输出整理成建议字段；缺项保留为空，由入库时标记不完整。"""
    if not isinstance(item, dict):
        return None
    observation = str(item.get('observation') or item.get('problem') or '').strip()
    options = item.get('options')
    if not isinstance(options, list):
        options = []
    if not options and str(item.get('fix') or '').strip():
        options = [{'name': '可选修改', 'change': str(item.get('fix') or '').strip()}]
    severity = str(item.get('severity') or '').strip().upper()
    range_type = str(item.get('range_type') or '').strip()
    references = item.get('references')
    return {
        'observation': observation,
        'evidence': item.get('evidence') if isinstance(item.get('evidence'), list) else [],
        'options': options,
        'cost': str(item.get('cost') or '').strip(),
        'keep_boundary': str(item.get('keep_boundary') or '').strip(),
        'missing_inputs': str(item.get('missing_inputs') or '').strip(),
        'verification': str(item.get('verification') or '').strip(),
        'references': references if isinstance(references, list) else [],
        'severity': severity if severity in SEVERITIES else '',
        'range_type': range_type if range_type in RANGE_TYPES else '',
        'range_start': str(item.get('range_start') or '').strip(),
        'range_end': str(item.get('range_end') or '').strip(),
        'range_label': str(item.get('range_label') or item.get('location')
                           or item.get('segment') or '').strip(),
        'stage_fields': item.get('stage_fields') if isinstance(
            item.get('stage_fields'), dict) else {},
    }


def parse_suggestions_tolerant(text):
    """容错解析建议输出：整体、截取括号、逐对象切分三级尝试。"""
    value = _strip_fence(text)
    items, level = [], 0
    if value:
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict) and isinstance(parsed.get('suggestions'), list):
                items, level = parsed['suggestions'], 1
            elif isinstance(parsed, list):
                items, level = parsed, 1
        except ValueError:
            pass
    if not items:
        start, end = value.find('{'), value.rfind('}')
        if 0 <= start < end:
            try:
                parsed = json.loads(value[start:end + 1])
                if isinstance(parsed, dict) and isinstance(parsed.get('suggestions'), list):
                    items, level = parsed['suggestions'], 2
            except ValueError:
                pass
    if not items:
        items, level = [], 3
        for chunk in _split_objects(value):
            try:
                parsed = json.loads(chunk)
            except ValueError:
                continue
            if isinstance(parsed, dict) and parsed.get('observation'):
                items.append(parsed)
    normalized, skipped = [], 0
    for item in items:
        value_item = _normalize_suggestion(item)
        if value_item is None:
            skipped += 1
            continue
        normalized.append(value_item)
    return {'suggestions': normalized, 'level': level, 'skipped': skipped,
            'ok': bool(normalized), 'raw_chars': len(text or ''),
            'error': '' if normalized else '建议输出没有可用条目'}


class SuggestionService:
    """建议库读写；只做数据与状态，不调用模型。"""

    def __init__(self, service):
        self.service = service
        self.db = service.db
        self.lock = threading.Lock()
        # 状态集合挂在实例上，MCP 与后续审核侧直接读取，避免重复定义。
        self.STATUSES = STATUSES
        self.PENDING_STATUSES = PENDING_STATUSES

    # ---------- 编号与创建 ----------

    def _next_no(self, db):
        numbers = []
        for row in self.db.list(db, SUGGESTION_KIND):
            try:
                numbers.append(int((row.data or {}).get('no') or 0))
            except (TypeError, ValueError):
                continue
        return max(numbers) + 1 if numbers else 1

    def create(self, db, payload):
        """新建建议并写一条发现记录；缺项只标记不完整，不拒绝入库。"""
        project_id = _clean(payload.get('project_id'), 64)
        episode_id = _clean(payload.get('episode_id'), 64)
        if not project_id or not episode_id:
            raise ValueError('建议必须带项目编号和集编号')
        stage = str(payload.get('stage') or '').strip()
        if stage not in STAGES:
            raise ValueError('建议线只支持写剧本、导演设计、转分镜')
        severity = str(payload.get('severity') or '').strip().upper()
        if severity and severity not in SEVERITIES:
            raise ValueError('建议等级必须是 P0、P1、P2')
        target_type = str(payload.get('target_type') or 'document').strip()
        if target_type not in TARGET_TYPES:
            raise ValueError('目标类型必须是 document 或 prompt')
        range_type = str(payload.get('range_type') or '').strip()
        if range_type and range_type not in RANGE_TYPES:
            raise ValueError('范围类型必须是 scene、beat、shot 或 prompt_range')
        if not range_type:
            range_type = 'shot' if stage == '转分镜' else 'beat'
        with self.lock:
            no = self._next_no(db)
            code = 'SUG-%06d' % no
            data = {
                'no': no, 'code': code,
                'project_id': project_id, 'episode_id': episode_id,
                'stage': stage,
                'target_type': target_type,
                'target_id': _clean(payload.get('target_id'), 120),
                'target_revision': _int(payload.get('target_revision')),
                'round_no': _int(payload.get('round_no', payload.get('round'))),
                'range_type': range_type,
                'range_start': _clean(payload.get('range_start'), 200),
                'range_end': _clean(payload.get('range_end'), 200),
                'range_label': _clean(payload.get('range_label'), 300),
                'observation': _clean(payload.get('observation')),
                'evidence': _json(payload.get('evidence'), []),
                'options': _json(payload.get('options'), []),
                'cost': _clean(payload.get('cost'), 2000),
                'keep_boundary': _clean(payload.get('keep_boundary'), 2000),
                'missing_inputs': _clean(payload.get('missing_inputs'), 2000),
                'verification': _clean(payload.get('verification'), 2000),
                'references': _json(payload.get('references'), []),
                'original_code': _clean(payload.get('original_code'), 40),
                'severity': severity,
                'response_by': '', 'response_note': '', 'responded_at': '',
                'change_note': '',
                'confirmed_by': '', 'confirm_note': '', 'confirmed_at': '',
                'stage_fields': _json(payload.get('stage_fields'), {}),
                'source': _clean(payload.get('source'), 40),
                'rule_version': _clean(payload.get('rule_version'), 120),
                'protocol_version': _clean(payload.get('protocol_version'), 120),
                'model': _clean(payload.get('model'), 120),
                'params': _json(payload.get('params'), {}),
                'created_at': now_iso(), 'updated_at': now_iso(),
            }
            data['missing_fields'] = self._missing(data)
            data['incomplete'] = bool(data['missing_fields'])
            row = self.db.add(db, SUGGESTION_KIND, data, parent=episode_id,
                              status='待响应')
            self.append_event(db, row.id, {
                'code': code, 'record_type': 'finding', 'from_status': '',
                'to_status': '待响应', 'round_no': data['round_no'],
                'rule_version': data['rule_version'],
                'protocol_version': data['protocol_version'],
                'note': data['observation'],
            })
            return self.summary(row)

    def _missing(self, data):
        missing = [key for key in TRACE_FIELDS if _empty(data.get(key))]
        stage_fields = data.get('stage_fields') or {}
        for key in STAGE_FIELDS.get(data.get('stage'), ()):
            if key not in stage_fields or _empty(stage_fields.get(key)):
                missing.append('stage_fields.' + key)
        return missing

    # ---------- 事件 ----------

    def append_event(self, db, suggestion_id, payload):
        """写一条发现、响应或确认记录；只增不改。"""
        record_type = str(payload.get('record_type') or 'finding').strip()
        if record_type not in RECORD_TYPES:
            raise ValueError('记录类型无效：%s' % record_type)
        seq = max([int((row.data or {}).get('seq') or 0)
                   for row in self.db.list(db, EVENT_KIND, suggestion_id)] or [0]) + 1
        row = self.db.add(db, EVENT_KIND, {
            'seq': seq,
            'suggestion_id': suggestion_id,
            'suggestion_code': _clean(payload.get('code'), 40),
            'round_no': payload.get('round_no'),
            'record_type': record_type,
            'from_status': _clean(payload.get('from_status'), 20),
            'to_status': _clean(payload.get('to_status'), 20),
            'note': _clean(payload.get('note'), 2000),
            'operator': _clean(payload.get('operator'), 40),
            'rule_version': _clean(payload.get('rule_version'), 120),
            'protocol_version': _clean(payload.get('protocol_version'), 120),
            'created_at': now_iso(),
        }, parent=suggestion_id, status='done')
        return dump(row)

    def events(self, db, suggestion_id):
        rows = [row for row in self.db.list(db, EVENT_KIND, suggestion_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: (row.created, int((row.data or {}).get('seq') or 0)))
        return [dump(row) for row in rows]

    # ---------- 查询 ----------

    def summary(self, row):
        data = dump(row)
        data['status'] = row.status
        return data

    def list(self, db, filters=None):
        """按项目、集、阶段、状态、等级、目标与轮次查询建议。"""
        filters = filters or {}
        rows = [row for row in self.db.list(db, SUGGESTION_KIND) if row.status != 'deleted']
        for key, field in (('project_id', 'project_id'), ('episode_id', 'episode_id'),
                           ('stage', 'stage'), ('severity', 'severity'),
                           ('target_type', 'target_type'), ('target_id', 'target_id')):
            value = filters.get(key)
            if value:
                rows = [row for row in rows if row.data.get(field) == value]
        status = filters.get('status')
        if status:
            wanted = [status] if isinstance(status, str) else list(status)
            rows = [row for row in rows if row.status in wanted]
        round_no = filters.get('round_no', filters.get('round'))
        if round_no is not None:
            rows = [row for row in rows
                    if _int(row.data.get('round_no')) == _int(round_no)]
        rows.sort(key=lambda row: -int((row.data or {}).get('no') or 0))
        return [self.summary(row) for row in rows]

    def detail(self, db, code):
        row = self._row(db, code)
        data = self.summary(row)
        data['events'] = self.events(db, row.id)
        return data

    def summary_counts(self, rows):
        """按状态和等级汇总；P0 未确认时标记放行受阻。

        P1 的阈值属于规则线同轮口径，由阶段审核装配后判断，这里只给未确认数量。
        """
        by_status = {status: 0 for status in STATUSES}
        by_severity = {severity: {'total': 0, 'pending': 0, 'final': 0}
                       for severity in SEVERITIES}
        incomplete = 0
        for row in rows:
            status = row.get('status')
            by_status[status] = by_status.get(status, 0) + 1
            severity = row.get('severity')
            bucket = by_severity.setdefault(severity, {'total': 0, 'pending': 0, 'final': 0})
            bucket['total'] += 1
            if status in PENDING_STATUSES:
                bucket['pending'] += 1
            elif status in FINAL_STATUSES:
                bucket['final'] += 1
            if row.get('incomplete'):
                incomplete += 1
        p0_pending = by_severity.get('P0', {}).get('pending', 0)
        return {
            'total': len(rows),
            'by_status': by_status,
            'by_severity': by_severity,
            'pending_by_severity': {severity: by_severity[severity]['pending']
                                    for severity in SEVERITIES},
            'p0_pending': p0_pending,
            'p1_pending': by_severity.get('P1', {}).get('pending', 0),
            'p2_pending': by_severity.get('P2', {}).get('pending', 0),
            'incomplete': incomplete,
            'release_blocked': p0_pending > 0,
        }

    # ---------- 状态流转 ----------

    def respond(self, db, code, decision, note='', change_note='', operator='creator'):
        """修改方响应：采纳进入待修改，不采纳必须写理由；不直接放行。"""
        decision = str(decision or '').strip()
        if decision not in DECISIONS:
            raise ValueError('响应决定必须是 adopt 或 reject')
        row = self._row(db, code)
        if row.status in FINAL_STATUSES:
            raise ValueError('建议已结束，不能再响应：%s' % row.status)
        note = _clean(note, 2000)
        if decision == 'reject' and not note:
            raise ValueError('不采纳必须填写理由')
        old_status = row.status
        status = '已采纳待修改' if decision == 'adopt' else '已响应不采纳'
        data = {**row.data,
                'response_by': _clean(operator, 40) or 'creator',
                'response_note': note,
                'responded_at': now_iso(),
                'change_note': _clean(change_note, 2000) or row.data.get('change_note') or '',
                'updated_at': now_iso()}
        self.db.change(row, data=data, status=status)
        self.append_event(db, row.id, {
            'code': row.data.get('code'), 'record_type': 'response',
            'from_status': old_status, 'to_status': status,
            'round_no': row.data.get('round_no'),
            'rule_version': row.data.get('rule_version'),
            'protocol_version': row.data.get('protocol_version'),
            'operator': data['response_by'],
            'note': note or data['change_note'],
        })
        return self.summary(row)

    def respond_many(self, db, responses, operator='creator'):
        """批量响应：逐条执行，已结束的跳过，单条失败不影响其他条目。"""
        if not isinstance(responses, list) or not responses:
            raise ValueError('批量响应需要 responses 数组')
        if len(responses) > MAX_BATCH:
            raise ValueError('批量响应最多 %d 条' % MAX_BATCH)
        codes = [str((item or {}).get('code') or '').strip()
                 for item in responses if isinstance(item, dict)]
        if len(set(codes)) != len(codes):
            raise ValueError('同一请求内建议编号不得重复')
        items = []
        for item in responses:
            if not isinstance(item, dict):
                items.append({'code': '', 'result': 'failed', 'status': '',
                              'reason': '每条响应必须是对象'})
                continue
            code = str(item.get('code') or '').strip()
            if not code:
                items.append({'code': '', 'result': 'failed', 'status': '',
                              'reason': '缺少建议编号 code'})
                continue
            try:
                row = self._row(db, code)
            except ValueError as exc:
                items.append({'code': code, 'result': 'failed', 'status': '',
                              'reason': str(exc)})
                continue
            if row.status in FINAL_STATUSES:
                items.append({'code': code, 'result': 'skipped',
                              'status': row.status,
                              'reason': '建议已结束，不能再响应：%s' % row.status})
                continue
            try:
                updated = self.respond(db, code, item.get('decision'),
                                       item.get('note') or '',
                                       item.get('change_note') or '', operator)
                items.append({'code': code, 'result': 'updated',
                              'status': updated.get('status'), 'reason': ''})
            except ValueError as exc:
                items.append({'code': code, 'result': 'failed',
                              'status': row.status, 'reason': str(exc)})
        return {'count': len(items),
                'updated': len([item for item in items if item['result'] == 'updated']),
                'skipped': len([item for item in items if item['result'] == 'skipped']),
                'failed': len([item for item in items if item['result'] == 'failed']),
                'items': items}

    def confirm(self, db, code, result, note='', operator='regression'):
        """回归审核确认：确认进入已确认；不采纳的确认保留原案；退回继续修改。"""
        result = str(result or '').strip()
        if result not in CONFIRM_RESULTS:
            raise ValueError('确认结果必须是 confirmed 或 rejected')
        row = self._row(db, code)
        if row.status in FINAL_STATUSES:
            raise ValueError('建议已结束，不能再确认：%s' % row.status)
        if row.status == '待响应':
            raise ValueError('建议尚未响应，不能确认')
        old_status = row.status
        if result == 'confirmed':
            status = '保留原案' if old_status == '已响应不采纳' else '已确认'
        else:
            status = '已采纳待修改'
        data = {**row.data,
                'confirmed_by': _clean(operator, 40) or 'regression',
                'confirm_note': _clean(note, 2000),
                'confirmed_at': now_iso(),
                'updated_at': now_iso()}
        self.db.change(row, data=data, status=status)
        self.append_event(db, row.id, {
            'code': row.data.get('code'), 'record_type': 'confirmation',
            'from_status': old_status, 'to_status': status,
            'round_no': row.data.get('round_no'),
            'rule_version': row.data.get('rule_version'),
            'protocol_version': row.data.get('protocol_version'),
            'operator': data['confirmed_by'],
            'note': note,
        })
        return self.summary(row)

    # ---------- 内部 ----------

    def _row(self, db, code):
        for row in self.db.list(db, SUGGESTION_KIND):
            if row.status == 'deleted':
                continue
            if row.id == code or (row.data or {}).get('code') == code:
                return row
        raise ValueError('建议不存在：%s' % code)


def create_router(service, suggestions):
    """建议库 REST 入口；只做读写，不调用模型。"""
    from fastapi import APIRouter

    api = APIRouter(prefix='/api/drama')

    @api.get('/suggestions')
    def list_suggestions(project_id: str | None = None, episode_id: str | None = None,
                         stage: str | None = None, status: str | None = None,
                         severity: str | None = None, target_type: str | None = None,
                         target_id: str | None = None, round: int | None = None):
        with service.db.transaction() as db:
            filters = {'project_id': project_id, 'episode_id': episode_id, 'stage': stage,
                       'severity': severity, 'target_type': target_type,
                       'target_id': target_id, 'round_no': round}
            if status:
                filters['status'] = [item for item in status.split(',') if item]
            rows = suggestions.list(db, filters)
            return {'ok': True, 'data': rows, 'summary': suggestions.summary_counts(rows)}

    @api.get('/suggestions/{code}')
    def suggestion_detail(code: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': suggestions.detail(db, code)}

    @api.post('/suggestions/{code}/respond')
    def suggestion_respond(code: str, payload: dict | None = None):
        payload = payload or {}
        with service.db.transaction() as db:
            return {'ok': True, 'data': suggestions.respond(
                db, code, payload.get('decision'), payload.get('note') or '',
                payload.get('change_note') or '', payload.get('operator') or 'creator')}

    @api.post('/suggestions/{code}/confirm')
    def suggestion_confirm(code: str, payload: dict | None = None):
        payload = payload or {}
        with service.db.transaction() as db:
            return {'ok': True, 'data': suggestions.confirm(
                db, code, payload.get('result'), payload.get('note') or '',
                payload.get('operator') or 'regression')}

    return api
