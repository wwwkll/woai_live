# alembic.ini - 配置Alembic迁移目录，连接由env.py按配置构造

代码路径：`alembic.ini`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Alembic迁移目录和Python导入路径配置。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

script_location=migrations，prepend_sys_path=.；不含数据库DSN或凭据，连接由env.py按项目配置构造。

## 验证与限制

在项目根执行显式迁移已通过；禁止对其他数据库运行迁移。

