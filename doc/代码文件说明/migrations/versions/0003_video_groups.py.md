# 0003_video_groups.py - 新增视频组表并给素材补组归属与索引的迁移

代码路径：`migrations/versions/0003_video_groups.py`。适用版本：v0.5（MVP），状态：开发实现/隔离回归。

## 视频组历史迁移

revision0003依赖0002；先查询活动会话并拒绝，再创建video_groups、batch模式给entities添加group_id/索引/外键。对所有asset含removed/failed逐条建立稳定单视频组，继承人物和共享字段，不修改原JSON、版本、对象引用和历史asset_version。非asset不建组，缺少人物归属时用最早人物。仅由显式Alembic升级执行，downgrade拒绝删除业务数据；MySQL可能隐式提交DDL，运行前须备份并停服务。SQLite直连及真实Alembic升级/重复升级已测试，MySQL仍待运行环境验证。

依据：同版业务需求与视频组、评分调度技术方案；执行步骤见根目录全局待办.md。
