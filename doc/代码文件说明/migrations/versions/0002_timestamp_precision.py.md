# 0002_timestamp_precision.py - 把实体与事件时间戳改为双精度浮点以保留秒级差异

代码路径：`migrations/versions/0002_timestamp_precision.py`。适用业务版本v0.5，数据库修订0002，前置0001。

按日志精度要求，将MySQL entities.created、entities.updated和events.time由FLOAT改为Float(precision=53)，避免Unix秒时间戳丢失秒级差异；不删除表、业务数据或JSON字段。SQLite原生REAL已是双精度，仅推进修订号，不重建业务表。

通过显式Alembic upgrade执行；应结束会话、备份后迁移，不在直播中运行DDL。历史已舍入值无法恢复，旧日志不能据此重建阶段耗时。downgrade明确拒绝精度降级，恢复使用备份流程。数据库错误由迁移工具报告，未在真实MySQL库执行验证。

测试覆盖三个MySQL列与SQLite无DDL分支，并检查新旧修订备份恢复兼容；生产库结构变更和停机恢复仍需部署验证。
