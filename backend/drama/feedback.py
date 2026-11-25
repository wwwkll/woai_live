"""用户反馈问题库：记录用户反馈、核查结论与当时的版本快照。

使用独立表 drama_feedback_issue，不复用 entities。
编号 FB-%06d 在首次入库时分配，此后不变。
快照只记录实际取到的版本；取不到的写 null，不按印象补。
"""
import time
import uuid
from datetime import datetime

from sqlalchemy import or_, select

from ..database import FeedbackIssue
from .service import TZ

STATUSES = ('open', 'investigating', 'fixed', 'verified', 'ignored')
SEVERITIES = ('P0', 'P1', 'P2', 'P3')
CATEGORIES = ('物理空间', '对白与台词', '时长与语速', '剧情连续', '画面与素材', '流程与工具', '其他')
SNAPSHOT_TYPES = ('document', 'prompt', 'skill', 'rule', 'project', 'episode')


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def _clean(value, limit=8000):
    return str(value or '').strip()[:limit]


def _list(value):
    if not isinstance(value, list):
        return []
    return [item for item in value if item]


def _summary(row):
    data = {column.name: getattr(row, column.name) for column in FeedbackIssue.__table__.columns}
    data['parent'] = row.project_id
    data['db_status'] = row.status
    data['created_at'] = datetime.fromtimestamp(row.created, TZ).isoformat(timespec='seconds')
    data['updated_at'] = datetime.fromtimestamp(row.updated, TZ).isoformat(timespec='seconds')
    return data


class FeedbackService:
    """反馈问题读写；只做数据与状态，不调用模型。"""

    def __init__(self, service):
        self.service = service
        self.db = service.db

    def _next_no(self, db):
        numbers = []
        for code in db.scalars(select(FeedbackIssue.code)):
            raw = str(code or '')
            if raw.startswith('FB-'):
                try:
                    numbers.append(int(raw[3:]))
                except ValueError:
                    continue
        return max(numbers) + 1 if numbers else 1

    def create(self, db, payload):
        title = _clean(payload.get('title'), 200)
        user_report = _clean(payload.get('user_report'))
        if not title:
            raise ValueError('问题标题不能为空')
        if not user_report:
            raise ValueError('用户描述不能为空')
        status = str(payload.get('status') or 'open')
        if status not in STATUSES:
            raise ValueError('问题状态不合法：' + status)
        severity = str(payload.get('severity') or 'P2').upper()
        if severity not in SEVERITIES:
            raise ValueError('严重度不合法：' + severity)
        category = str(payload.get('category') or '其他')
        if category not in CATEGORIES:
            category = '其他'
        row = FeedbackIssue(
            id=uuid.uuid4().hex,
            code='FB-%06d' % self._next_no(db),
            project_id=_clean(payload.get('project_id'), 64) or None,
            episode_id=_clean(payload.get('episode_id'), 64) or None,
            title=title,
            stage=_clean(payload.get('stage'), 40) or None,
            category=category,
            severity=severity,
            status=status,
            user_report=user_report,
            agent_findings=_list(payload.get('agent_findings')),
            evidence=_list(payload.get('evidence')),
            affected_segments=_list(payload.get('affected_segments')),
            snapshots=_list(payload.get('snapshots')),
            next_actions=_list(payload.get('next_actions')),
            progress=_clean(payload.get('progress'), 200) or '未开始',
            unresolved=_list(payload.get('unresolved')),
            resolved=_list(payload.get('resolved')),
            solution=_clean(payload.get('solution')) or None,
            reporter=_clean(payload.get('reporter'), 60) or 'user',
            resolution=_clean(payload.get('resolution')) or None,
            version=1,
            created=time.time(),
            updated=time.time(),
        )
        db.add(row)
        db.flush()
        return _summary(row)

    def list(self, db, project_id=None, episode_id=None, status=None, category=None):
        query = select(FeedbackIssue)
        if project_id:
            query = query.where(FeedbackIssue.project_id == project_id)
        if episode_id:
            query = query.where(FeedbackIssue.episode_id == episode_id)
        if status:
            query = query.where(FeedbackIssue.status == status)
        if category:
            query = query.where(FeedbackIssue.category == category)
        query = query.order_by(FeedbackIssue.created.desc())
        return [_summary(row) for row in db.scalars(query)]

    def detail(self, db, issue_id):
        row = db.scalar(select(FeedbackIssue).where(or_(
            FeedbackIssue.id == issue_id, FeedbackIssue.code == issue_id)))
        if not row:
            raise ValueError('问题不存在：' + str(issue_id))
        return _summary(row)

    def update(self, db, issue_id, payload):
        row = db.scalar(select(FeedbackIssue).where(or_(
            FeedbackIssue.id == issue_id, FeedbackIssue.code == issue_id)))
        if not row:
            raise ValueError('问题不存在：' + str(issue_id))
        status = payload.get('status')
        if status:
            if status not in STATUSES:
                raise ValueError('问题状态不合法：' + status)
            row.status = status
        for field, limit in (('title', 200), ('category', 20), ('severity', 4),
                             ('progress', 200), ('resolution', 4000), ('solution', 8000)):
            if field in payload:
                defaults = {'title': '未命名', 'category': '其他', 'severity': 'P2', 'progress': '未开始'}
                value = _clean(payload.get(field), limit)
                setattr(row, field, value or defaults.get(field))
        for field in ('agent_findings', 'next_actions', 'snapshots', 'unresolved', 'resolved'):
            if field in payload:
                setattr(row, field, _list(payload.get(field)))
        row.version = (row.version or 1) + 1
        row.updated = time.time()
        db.flush()
        return _summary(row)
