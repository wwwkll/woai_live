# env.py - Alembic迁移环境，用本项目数据库连接执行事务迁移

代码路径：`migrations/env.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Alembic显式迁移环境。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

读取WOAI_CONFIG及WOAI_SIMULATION，创建仅本项目数据库连接，以Base.metadata为迁移元数据；迁移在事务中运行。

## 验证与限制

不创建MySQL数据库、不探测其他项目凭据。开发SQLite迁移通过，MySQL连接与迁移待独立库验证。

