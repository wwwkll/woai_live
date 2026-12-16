"""Read-only derivation of effective image-plan, request and image versions.

v1.6.2 取消“采用”动作后的统一读取口径：图片、素材需求与素材规划表都以
“已经上传/生成/放行”为生效条件，不再要求人工点击确认。本模块只读推导，
不写库、不迁移历史数据、不新增实体；历史里缺失的采用记录在这里按“最近放行版本”
实时补齐，写入口仍走各自既有流程。

调用关系：pipeline_images / image_handoff / pipeline_production 读取本模块推导结果；
写入侧（service.py、queue.py、mcp_api.py）只记录事件与用户打回，不参与生效判断。
"""

from sqlalchemy import select

from ..database import Entity

PLAN_STAGE = 'image_plan'
PLAN_DOC_TYPE = 'handover'
RUN_KIND = 'drama_pipeline_run'
# 用户明确打回后正在返修的关键帧状态；这些帧不算可用成品，其余状态（含待确认）都按已生效处理。
REWORK_STATES = ('changes_requested', 'in_progress')


def document_revision(row):
    """文档/规划表的对外版本标识：文档编号 + 修订号，缺省修订按 1。"""
    if row is None:
        return None
    return {'document_id': row.id, 'revision': row.data.get('revision') or 1}


def revisions(row):
    """该版本是否被用户明确打回；返回空表示未被拒绝。"""
    return [item for item in (row.data.get('pipeline_rejections') or [])
            if isinstance(item, dict)]


def rejected(row):
    """该规划版本是否已被用户打回；打回后不再作为生效版本，原内容仍可读。"""
    record = document_revision(row)
    for item in revisions(row):
        target = item.get('document_id')
        if target and target != record['document_id']:
            continue
        revision = item.get('revision')
        if revision is None or revision == record['revision']:
            return item
    return None


def plan_scope(doc):
    """规划文档是否属于本集素材规划表：类型、阶段、正文都成立。"""
    data = doc.data if hasattr(doc, 'data') else (doc or {})
    return (data.get('type') == PLAN_DOC_TYPE and data.get('pipeline_stage') == PLAN_STAGE
            and bool(str(data.get('draft') or '').strip()) and not data.get('archived'))


def released_plan_ids(db, project_id, episode_id):
    """已放行的素材规划表编号：本集 image_plan 轮次放行后记入轮次 documents 的规划。"""
    ids = set()
    rows = db.scalars(select(Entity).where(
        Entity.kind == RUN_KIND, Entity.parent == project_id, Entity.status == 'released',
        Entity.data['production_stage'].as_string() == PLAN_STAGE,
        Entity.data['request']['episode_id'].as_string() == episode_id))
    for row in rows:
        documents = (row.data or {}).get('documents') or {}
        plan = documents.get('image_plan')
        if not isinstance(plan, dict):
            continue
        document_id = plan.get('id') or plan.get('document_id')
        if isinstance(document_id, str) and document_id:
            ids.add(document_id)
    return ids


def released_plan_rows(db, project_id, episode_id):
    """本集已放行且未被用户打回的全部规划版本，按放行先后从新到旧返回。只读。"""
    ids = released_plan_ids(db, project_id, episode_id)
    if not ids:
        return []
    rows = [row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_document'))
            if row.id in ids and row.status != 'deleted' and plan_scope(row)]
    rows.sort(key=lambda row: (row.created, row.id), reverse=True)
    return [row for row in rows if rejected(row) is None]


def latest_released_plan(db, project_id, episode_id):
    """本集当前生效的素材规划表：已放行的最新一版；没有放行版本时返回 None。

    只在读取时推导，不回写采用记录；历史数据里的显式采用关系仍由调用方优先判断。
    """
    rows = released_plan_rows(db, project_id, episode_id)
    return rows[0] if rows else None


def request_image(data):
    """素材需求当前可用的成品标识：生成结果、复用来源或上传绑定，按这个顺序取。

    需求一创建就有一条无文件的占位素材，占位素材不算成品，不能仅凭素材编号判定已生效。
    """
    data = data or {}
    for key in ('resolved_asset_id', 'candidate_asset_id'):
        asset_id = data.get(key)
        if isinstance(asset_id, str) and asset_id:
            return {'asset_id': asset_id, 'media_key': data.get('candidate_media_key') or '',
                    'version': data.get('effective_version') or data.get('candidate_version')}
    return None


def request_rejection(data):
    """用户对该素材需求最近一次明确打回：记录原因、操作人、时间与保留的原内容。"""
    data = data or {}
    entries = [item for item in (data.get('rejection') or []) if isinstance(item, dict)]
    effective = data.get('effective') or {}
    current_asset = (effective.get('asset_id') or data.get('resolved_asset_id')
                     or data.get('candidate_asset_id'))
    matched = [item for item in entries
               if not item.get('asset_id') or not current_asset or item['asset_id'] == current_asset]
    if not matched:
        return None
    return max(matched, key=lambda item: str(item.get('at') or ''))


def request_effective(data, status=''):
    """素材需求是否已生效：有可用成品即生效，不需要人工 apply/确认。

    apply 状态只作为兼容字段保留，不再参与可用判断；用户明确打回且命中的成品除外。
    """
    data = data or {}
    if request_rejection(data) is not None:
        return False
    effective = data.get('effective')
    if isinstance(effective, dict) and effective.get('status') == 'rework_requested':
        return False
    if isinstance(effective, dict) and effective.get('status') == 'effective':
        return True
    if data.get('pipeline_reused'):
        return True
    if status in ('applied', 'resolved', 'uploaded'):
        return True
    image = request_image(data)
    return bool(image and image.get('media_key'))


def keyframe_status(frame):
    """关键帧是否因用户打回处于返修；其余状态（含待确认）都按可用处理。"""
    return (frame or {}).get('status') in REWORK_STATES


def keyframe_usable(frame):
    """关键帧是否可直接用于下游：当前帧、有实际图片且未被用户打回。"""
    frame = frame or {}
    if not frame.get('current'):
        return False
    if keyframe_status(frame):
        return False
    image = frame.get('image') or {}
    return bool(image.get('asset_id') and image.get('media_key'))
