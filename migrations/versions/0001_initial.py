"""v0.5 版本化实体、事件及幂等记录；显式执行。"""
from alembic import op
import sqlalchemy as sa

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('entities', sa.Column('id', sa.String(64), primary_key=True),
                    sa.Column('kind', sa.String(40), nullable=False, index=True),
                    sa.Column('parent', sa.String(64), index=True),
                    sa.Column('status', sa.String(32), nullable=False, index=True),
                    sa.Column('version', sa.Integer, nullable=False),
                    sa.Column('created', sa.Float, nullable=False), sa.Column('updated', sa.Float, nullable=False),
                    sa.Column('data', sa.JSON, nullable=False))
    op.create_table('events', sa.Column('seq', sa.Integer, primary_key=True, autoincrement=True),
                    sa.Column('event_id', sa.String(64), nullable=False, unique=True),
                    sa.Column('time', sa.Float, nullable=False), sa.Column('kind', sa.String(80), nullable=False, index=True),
                    sa.Column('session_id', sa.String(64), index=True), sa.Column('task_id', sa.String(64), index=True),
                    sa.Column('data', sa.JSON, nullable=False))
    op.create_table('receipts', sa.Column('id', sa.Integer, primary_key=True),
                    sa.Column('scope', sa.String(80), nullable=False), sa.Column('key', sa.String(128), nullable=False),
                    sa.Column('result', sa.JSON, nullable=False), sa.UniqueConstraint('scope', 'key'))


def downgrade():
    raise RuntimeError('禁止自动删除业务数据；请使用停会话备份恢复')
