# 0001_initial.py - 创建实体、事件与回执表的初始数据库迁移

代码路径：`migrations/versions/0001_initial.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

初始版本schema：entities、events与receipts。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

upgrade显式创建版本实体、事件序列及幂等唯一约束；revision=0001。downgrade拒绝自动删除业务表，回退使用停会话备份恢复。

## 验证与限制

开发SQLite显式迁移通过；MySQL8实际执行待验证。通用JSON实体并非技术方案列举的逐业务关系表，限制见实施状态。

