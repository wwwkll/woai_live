"""将MySQL秒时间戳升级到双精度；历史FLOAT舍入信息不可恢复。"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    # SQLite原生REAL已是双精度，无须重建业务表。
    if op.get_bind().dialect.name == 'mysql':
        for table, column in (('entities', 'created'), ('entities', 'updated'), ('events', 'time')):
            op.alter_column(table, column, existing_type=sa.Float(), type_=sa.Float(precision=53),
                            existing_nullable=False)


def downgrade():
    raise RuntimeError('禁止降级时间精度；请使用停会话备份恢复')
