"""审核问题库：问题表与发现记录表、状态机、合并申请与回归结论落库。

数据复用 entities 表，按 kind 区分：
- drama_issue：一条问题一行，记录当前认定状态；parent 为所属集。
- drama_issue_event：每一次发现、裁决或人工操作一行，只增不改；parent 为所属问题。

编号在首次入库时由平台分配，此后终身不变，不随内容或措辞变化重新生成。
匹配责任交给审核模型：模型引用历史编号即视为同一条，未引用按新问题处理。
"""
import threading
from datetime import datetime

from ..database import dump
from .service import TZ

ISSUE_KIND = 'drama_issue'
EVENT_KIND = 'drama_issue_event'

ISSUE_TYPES = (
    '依据与版本', '参考与绑定', '信息权限与因果', '身份与参考', '空间与机位',
    '动作与道具连续性', '台词与声音', '时长与节奏', '字段与自包含', '体例与边界',
    '元指令混入', '文本与可读性', '交付与自检',
)
SEVERITIES = ('P0', 'P1', 'P2')
# open 未解决；submitted 修复方已声明修改；closed 已关闭；
# reopened 关闭后复发；merged 已并入他条；uncertain 证据不足无法确认。
STATUSES = ('open', 'submitted', 'closed', 'reopened', 'merged', 'uncertain')
OPEN_STATES = ('open', 'submitted', 'reopened', 'uncertain')
RECORD_TYPES = ('finding', 'ruling', 'manual')
SOURCE_TYPES = ('matrix', 'mcp', 'regression', 'merge_ruling')
CONCLUSIONS = ('fixed', 'present', 'not_applicable', 'uncertain')
MAX_BATCH = 100


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def _clean(value, limit=4000):
    return str(value or '').strip()[:limit]


class IssueService:
    """问题库读写；只做数据与状态，不调用模型。"""

    def __init__(self, service):
        self.service = service
        self.db = service.db
        self.lock = threading.Lock()
        # 未关闭状态集合挂在实例上，MCP 侧直接读取，避免重复定义。
        self.OPEN_STATES = OPEN_STATES

    # ---------- 编号与创建 ----------

    def _next_no(self, db):
        numbers = []
        for row in self.db.list(db, ISSUE_KIND):
            try:
                numbers.append(int((row.data or {}).get('no') or 0))
            except (TypeError, ValueError):
                continue
        return max(numbers) + 1 if numbers else 1

    def create(self, db, payload):
        """新建问题并写一条发现记录；返回问题摘要。"""
        problem = _clean(payload.get('problem'))
        if not problem:
            raise ValueError('问题描述不能为空')
        severity = str(payload.get('severity') or '').strip().upper()
        if severity not in SEVERITIES:
            raise ValueError('问题等级必须是 P0、P1、P2')
        issue_type = str(payload.get('type') or '').strip()
        if issue_type not in ISSUE_TYPES:
            raise ValueError('问题类型不在名单内：%s' % (issue_type or '空'))
        with self.lock:
            no = self._next_no(db)
            code = 'ISS-%06d' % no
            round_no = payload.get('round')
            row = self.db.add(db, ISSUE_KIND, {
                'no': no, 'code': code,
                'project_id': _clean(payload.get('project_id'), 64),
                'episode_id': _clean(payload.get('episode_id'), 64),
                'stage': _clean(payload.get('stage'), 40),
                'type': issue_type, 'severity': severity,
                'location': _clean(payload.get('location'), 500),
                'problem': problem,
                'evidence': _clean(payload.get('evidence'), 2000),
                'fix': _clean(payload.get('fix'), 2000),
                'merged_into': '',
                'merge_requests': [],
                'first_round': round_no,
                'last_round': round_no,
                'occurrences': 1,
                'doc_version': _clean(payload.get('doc_version'), 120),
                'rule_version': _clean(payload.get('rule_version'), 120),
                'created_at': now_iso(),
            }, parent=_clean(payload.get('episode_id'), 64), status='open')
            self.append_event(db, row.id, {
                **payload,
                'record_type': 'finding',
                'problem': problem, 'severity': severity, 'type': issue_type,
                'conclusion': '',
            })
            return self.summary(row)

    # ---------- 发现记录 ----------

    def append_event(self, db, issue_id, payload):
        """写一条发现、裁决或人工记录；只增不改。"""
        record_type = str(payload.get('record_type') or 'finding').strip()
        if record_type not in RECORD_TYPES:
            raise ValueError('记录类型无效：%s' % record_type)
        source_type = str(payload.get('source_type') or payload.get('source') or 'matrix').strip()
        if source_type not in SOURCE_TYPES:
            raise ValueError('来源类型无效：%s' % source_type)
        seq = max([int((row.data or {}).get('seq') or 0)
                   for row in self.db.list(db, EVENT_KIND, issue_id)] or [0]) + 1
        row = self.db.add(db, EVENT_KIND, {
            'seq': seq,
            'issue_id': issue_id,
            'round': payload.get('round'),
            'record_type': record_type,
            'source_type': source_type,
            'source_key': _clean(payload.get('source_key'), 200),
            'source_title': _clean(payload.get('source_title'), 200),
            'source_criterion': _clean(payload.get('source_criterion'), 120),
            'problem': _clean(payload.get('problem')),
            'evidence': _clean(payload.get('evidence'), 2000),
            'fix': _clean(payload.get('fix'), 2000),
            'type': _clean(payload.get('type'), 40),
            'severity': _clean(payload.get('severity'), 8),
            'conclusion': _clean(payload.get('conclusion'), 40),
            'note': _clean(payload.get('note'), 1000),
            'doc_version': _clean(payload.get('doc_version'), 120),
            'rule_version': _clean(payload.get('rule_version'), 120),
            'created_at': now_iso(),
        }, parent=issue_id, status='done')
        return dump(row)

    def events(self, db, issue_id):
        rows = [row for row in self.db.list(db, EVENT_KIND, issue_id) if row.status != 'deleted']
        rows.sort(key=lambda row: (row.created, int((row.data or {}).get('seq') or 0)))
        return [dump(row) for row in rows]

    # ---------- 查询 ----------

    def summary(self, row):
        data = dump(row)
        data['status'] = row.status
        return data

    def list(self, db, filters=None):
        """按项目、集、阶段、状态、类型、来源查询问题；不带条件时返回全部。"""
        filters = filters or {}
        rows = [row for row in self.db.list(db, ISSUE_KIND) if row.status != 'deleted']
        for key, field in (('project_id', 'project_id'), ('episode_id', 'episode_id'),
                           ('stage', 'stage'), ('type', 'type'), ('severity', 'severity')):
            value = filters.get(key)
            if value:
                rows = [row for row in rows if row.data.get(field) == value]
        status = filters.get('status')
        if status:
            wanted = [status] if isinstance(status, str) else list(status)
            rows = [row for row in rows if row.status in wanted]
        if filters.get('source_key'):
            key = filters['source_key']
            rows = [row for row in rows
                    if any(e.get('source_key') == key for e in self.events(db, row.id))]
        rows.sort(key=lambda row: -int((row.data or {}).get('no') or 0))
        return [self.summary(row) for row in rows]

    def open_list(self, db, project_id, episode_id, stage):
        """某集某阶段的未关闭清单，供回归确认与矩阵审核注入。

        每条附带首次发现时的来源键（规则标题＋段序），矩阵段据此区分"本段提过的"。
        """
        rows = self.list(db, {'project_id': project_id, 'episode_id': episode_id,
                              'stage': stage, 'status': list(OPEN_STATES)})
        for item in rows:
            finding = next((event for event in self.events(db, item['id'])
                            if event.get('record_type') == 'finding'), None)
            item['source_key'] = (finding or {}).get('source_key') or ''
        return rows

    def detail(self, db, issue_id):
        rows = [row for row in self.db.list(db, ISSUE_KIND)
                if row.id == issue_id or (row.data or {}).get('code') == issue_id]
        if not rows:
            raise ValueError('问题不存在：%s' % issue_id)
        row = rows[0]
        data = self.summary(row)
        data['events'] = self.events(db, row.id)
        return data

    # ---------- 状态流转 ----------

    def mark_submitted(self, db, issue_id, note=''):
        """修复方声明已提交修改；只是主张，不关闭。"""
        row = self._row(db, issue_id)
        if row.status in ('closed', 'merged'):
            return self.summary(row)
        self.db.change(row, data={**row.data, 'submitted_at': now_iso()}, status='submitted')
        self.append_event(db, row.id, {
            'record_type': 'manual', 'source_type': 'mcp',
            'conclusion': 'submitted', 'note': note,
        })
        return self.summary(row)

    def mark_submitted_many(self, db, items):
        """批量声明已修改：逐条执行，已关闭或已合并的跳过，单条失败不影响其他条目。"""
        if not isinstance(items, list) or not items:
            raise ValueError('批量提交需要 items 数组')
        if len(items) > MAX_BATCH:
            raise ValueError('批量提交最多 %d 条' % MAX_BATCH)
        ids = [str((item or {}).get('issue_id') or (item or {}).get('id') or '').strip()
               for item in items if isinstance(item, dict)]
        if len(set(ids)) != len(ids):
            raise ValueError('同一请求内问题编号不得重复')
        results = []
        for item in items:
            if not isinstance(item, dict):
                results.append({'issue_id': '', 'result': 'failed', 'status': '',
                                'reason': '每条提交必须是对象'})
                continue
            issue_id = str(item.get('issue_id') or item.get('id') or '').strip()
            if not issue_id:
                results.append({'issue_id': '', 'result': 'failed', 'status': '',
                                'reason': '缺少问题编号 issue_id'})
                continue
            try:
                row = self._row(db, issue_id)
            except ValueError as exc:
                results.append({'issue_id': issue_id, 'result': 'failed', 'status': '',
                                'reason': str(exc)})
                continue
            if row.status in ('closed', 'merged'):
                results.append({'issue_id': issue_id, 'result': 'skipped',
                                'status': row.status,
                                'reason': '问题已关闭或已合并，不能再声明修改'})
                continue
            updated = self.mark_submitted(db, issue_id, item.get('note') or '')
            results.append({'issue_id': issue_id, 'result': 'updated',
                            'status': updated.get('status'), 'reason': ''})
        return {'count': len(results),
                'updated': len([item for item in results
                                if item['result'] == 'updated']),
                'skipped': len([item for item in results
                                if item['result'] == 'skipped']),
                'failed': len([item for item in results
                               if item['result'] == 'failed']),
                'items': results}

    def ruling(self, db, issue_id, conclusion, evidence='', round_no=None):
        """回归确认的逐条结论；只有这里能把问题关闭。"""
        conclusion = str(conclusion or '').strip()
        if conclusion not in CONCLUSIONS:
            raise ValueError('回归结论必须是 fixed、present、not_applicable、uncertain')
        row = self._row(db, issue_id)
        if row.status == 'merged':
            return self.summary(row)
        if conclusion == 'fixed':
            status = 'closed'
        elif conclusion == 'present':
            status = 'reopened' if row.status == 'closed' else 'open'
        elif conclusion == 'not_applicable':
            status = 'closed'
        else:
            status = 'uncertain'
        data = {**row.data,
                'last_round': round_no if round_no is not None else row.data.get('last_round'),
                'occurrences': int(row.data.get('occurrences') or 1)
                + (1 if conclusion == 'present' else 0),
                'last_conclusion': conclusion}
        self.db.change(row, data=data, status=status)
        self.append_event(db, row.id, {
            'record_type': 'ruling', 'source_type': 'regression', 'round': round_no,
            'conclusion': conclusion, 'evidence': evidence,
        })
        return self.summary(row)

    # ---------- 合并 ----------

    def request_merge(self, db, issue_id, into_id, reason='', applicant='mcp'):
        """提出合并申请；状态不变，等回归确认裁决。"""
        row = self._row(db, issue_id)
        target = self._row(db, into_id)
        if row.id == target.id:
            raise ValueError('不能合并到自身')
        if row.status in ('closed', 'merged') or target.status == 'merged':
            raise ValueError('已关闭或已合并的问题不能提合并')
        requests = list(row.data.get('merge_requests') or [])
        for item in requests:
            if item.get('into') == target.id and item.get('decision') == 'pending':
                return self.summary(row)
        requests.append({
            'into': target.id, 'into_code': target.data.get('code'),
            'reason': _clean(reason, 500), 'applicant': _clean(applicant, 40),
            'decision': 'pending', 'decided_at': '', 'decide_reason': '',
            'requested_at': now_iso(),
        })
        self.db.change(row, data={**row.data, 'merge_requests': requests})
        self.append_event(db, row.id, {
            'record_type': 'manual', 'source_type': 'mcp',
            'conclusion': 'merge_requested',
            'note': '申请并入 %s：%s' % (target.data.get('code'), reason),
        })
        return self.summary(row)

    def decide_merge(self, db, issue_id, into_id, approved, reason='', round_no=None):
        """回归确认裁决合并申请；批准后原问题标记为已合并，记录保留。"""
        row = self._row(db, issue_id)
        target = self._row(db, into_id)
        requests = list(row.data.get('merge_requests') or [])
        hit = None
        for item in requests:
            if item.get('into') == target.id and item.get('decision') == 'pending':
                hit = item
                break
        if hit is None:
            raise ValueError('没有待裁决的合并申请')
        hit['decision'] = 'approved' if approved else 'rejected'
        hit['decided_at'] = now_iso()
        hit['decide_reason'] = _clean(reason, 500)
        data = {**row.data, 'merge_requests': requests}
        if approved:
            data['merged_into'] = target.id
        self.db.change(row, data=data, status='merged' if approved else row.status)
        self.append_event(db, row.id, {
            'record_type': 'ruling', 'source_type': 'merge_ruling', 'round': round_no,
            'conclusion': 'merge_approved' if approved else 'merge_rejected',
            'note': '并入 %s：%s' % (target.data.get('code'), reason),
        })
        return self.summary(row)

    # ---------- 内部 ----------

    def _row(self, db, issue_id):
        for row in self.db.list(db, ISSUE_KIND):
            if row.status == 'deleted':
                continue
            if row.id == issue_id or (row.data or {}).get('code') == issue_id:
                return row
        raise ValueError('问题不存在：%s' % issue_id)


def create_router(service, issues):
    """问题库 REST 入口；只做读写，不触发审核。"""
    from fastapi import APIRouter

    api = APIRouter(prefix='/api/drama')

    @api.get('/issues')
    def list_issues(project_id: str | None = None, episode_id: str | None = None,
                    stage: str | None = None, status: str | None = None,
                    type: str | None = None, severity: str | None = None,
                    source_key: str | None = None, open_only: bool = False):
        with service.db.transaction() as db:
            filters = {'project_id': project_id, 'episode_id': episode_id, 'stage': stage,
                       'type': type, 'severity': severity, 'source_key': source_key}
            if open_only:
                filters['status'] = list(OPEN_STATES)
            elif status:
                filters['status'] = [item for item in status.split(',') if item]
            return {'ok': True, 'data': issues.list(db, filters)}

    @api.get('/issues/{issue_id}')
    def issue_detail(issue_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': issues.detail(db, issue_id)}

    @api.post('/issues/{issue_id}/submit')
    def issue_submit(issue_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': issues.mark_submitted(
                db, issue_id, (payload or {}).get('note') or '')}

    @api.post('/issues/{issue_id}/merge-request')
    def issue_merge_request(issue_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': issues.request_merge(
                db, issue_id, payload.get('into'), payload.get('reason') or '',
                payload.get('applicant') or 'mcp')}

    @api.post('/issues/{issue_id}/merge-decision')
    def issue_merge_decision(issue_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': issues.decide_merge(
                db, issue_id, payload.get('into'), bool(payload.get('approved')),
                payload.get('reason') or '', payload.get('round'))}

    return api
