# database.py

代码路径：`backend/database.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

SQLAlchemy 2事务、版本化实体、事件序列和幂等收据。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

Entity按kind保存人物、服务、姿态、素材、任务等JSON数据；Event自增seq用于补同步；Receipt对(scope,key)唯一约束。Database.transaction提交状态与事件，add/change维护版本和UTC时间戳。

## 验证与限制

物理schema采用三个通用表，业务引用与状态规则在Service中校验；并未实现方案中逐实体外键表。只有显式迁移建表。SQLite测试和迁移通过；MySQL迁移待独立库验证。

## 逐句提前开播与阶段诊断（2026-10-17）

时间列使用 Float(precision=53)，MySQL对应双精度，现有库须显式升级0002。Database.event同时在JSON写入精确 recorded_at；API读取新事件优先使用此值。旧FLOAT已舍入时间无法恢复。SQLite开发库使用NullPool，事务结束关闭物理连接；MySQL保留连接池。
