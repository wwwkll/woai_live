"""视频组表与历史一视频一组回填；显式迁移，不在应用启动执行。"""
import hashlib
import json

from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    old = sa.table('entities', sa.column('id', sa.String), sa.column('kind', sa.String),
                   sa.column('status', sa.String), sa.column('data', sa.JSON),
                   sa.column('created', sa.Float), sa.column('updated', sa.Float))
    # 在DDL前拒绝活动会话；MySQL DDL可能隐式提交，必须停服务、备份后执行。
    active = connection.execute(sa.select(old.c.id).where(old.c.kind == 'session',
        old.c.status.in_(['running', 'pausing', 'paused', 'ending', 'faulted']))).first()
    if active:
        raise RuntimeError('视频组迁移前必须结束活动会话并停止后台')
    op.create_table('video_groups', sa.Column('id', sa.String(64), primary_key=True),
        sa.Column('avatar_id', sa.String(64), nullable=False, index=True),
        sa.Column('name', sa.String(50), nullable=False),
        sa.Column('version', sa.Integer, nullable=False),
        sa.Column('created', sa.Float(precision=53), nullable=False),
        sa.Column('updated', sa.Float(precision=53), nullable=False),
        sa.Column('data', sa.JSON, nullable=False))
    # batch模式同时兼容SQLite与MySQL的外键列变更。
    with op.batch_alter_table('entities') as batch:
        batch.add_column(sa.Column('group_id', sa.String(64), nullable=True))
        batch.create_index('ix_entities_group_id', ['group_id'])
        batch.create_foreign_key('fk_entities_video_group', 'video_groups', ['group_id'], ['id'])
    groups = sa.table('video_groups', sa.column('id', sa.String), sa.column('avatar_id', sa.String),
        sa.column('name', sa.String), sa.column('version', sa.Integer),
        sa.column('created', sa.Float), sa.column('updated', sa.Float), sa.column('data', sa.JSON))
    entities = sa.table('entities', sa.column('id', sa.String), sa.column('kind', sa.String),
                        sa.column('data', sa.JSON), sa.column('group_id', sa.String),
                        sa.column('created', sa.Float), sa.column('updated', sa.Float))
    default_owner = connection.execute(sa.select(entities.c.id).where(entities.c.kind == 'avatar')
        .order_by(entities.c.created, entities.c.id).limit(1)).scalar() or 'avatar'
    defaults = {'purpose': 'interaction', 'category': '普通说话', 'emotions': ['平静'],
                'start': '', 'end': '', 'allow_speech': True}
    rows = connection.execute(sa.select(entities).where(entities.c.kind == 'asset')).mappings().all()
    for row in rows:
        data = row['data'] if isinstance(row['data'], dict) else json.loads(row['data'])
        group_id = 'vg_' + hashlib.sha256(row['id'].encode('utf-8')).hexdigest()[:60]
        shared = {key: data.get(key, value) for key, value in defaults.items()}
        shared['emotions'] = sorted(shared['emotions'])
        connection.execute(groups.insert().values(id=group_id, avatar_id=data.get('avatar_id') or default_owner,
            name=(data.get('name') or data.get('filename') or row['id'])[:50], version=1,
            created=row['created'], updated=row['updated'], data=shared))
        connection.execute(entities.update().where(entities.c.id == row['id']).values(group_id=group_id))


def downgrade():
    raise RuntimeError('禁止删除视频组及历史归属；请使用停会话备份恢复')
