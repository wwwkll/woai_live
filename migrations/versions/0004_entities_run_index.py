"""给按状态批量读取运行轮次的恢复查询补联合索引，避免对整行大字段排序。

B3 的三处恢复查询先只取编号和创建时间排序，再按主键分批取内容；
本迁移提供 entities(kind, status, created, id) 联合索引支撑候选集的扫描与排序。
"""
from alembic import op
import sqlalchemy as sa

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

INDEX_NAME = 'ix_entities_kind_status_created_id'


def _index_names(bind):
    return {item['name'] for item in sa.inspect(bind).get_indexes('entities')}


def upgrade():
    # 索引只影响查询计划，不改变数据；已存在时跳过，保持迁移可重复执行。
    bind = op.get_bind()
    if INDEX_NAME in _index_names(bind):
        return
    op.create_index(INDEX_NAME, 'entities', ['kind', 'status', 'created', 'id'])


def downgrade():
    # 可回退：只删除本迁移新增的索引，不动实体数据。
    bind = op.get_bind()
    if INDEX_NAME in _index_names(bind):
        op.drop_index(INDEX_NAME, table_name='entities')
