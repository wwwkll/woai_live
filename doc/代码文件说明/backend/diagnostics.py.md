# diagnostics.py

代码路径：`backend/diagnostics.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

白名单脱敏JSONL、有界异步队列、轮转及受限spool。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

Diagnostics.emit只接受关联编号、耗时等白名单，不写原文和凭据；独立线程写control.jsonl，按配置轮转，cleanup清理过期轮转文件。队列满或磁盘失败设置error，尝试有限备用文件。

## 验证与限制

主服务看到error停止接纳并向工作台暴露，不能静默丢关键事件。spool读写有锁；replay在回填全部成功后才删原文件，主服务按event_id去重。recover探测写入恢复，异常会话保持faulted，须用户显式恢复。轮转、脱敏和失败重试回填测试通过；真实数据库断连/满盘的端到端演练仍待执行。

备用spool同样使用字段白名单，首条写入也按UTF-8字节数检查上限；队列容量为1时，排空后可恢复。测试通过注入stream.write的OSError验证记录进入备用文件、写入恢复和回放；不等于真实磁盘填满/断电演练。

## 逐句提前开播与阶段诊断（2026-10-17）

阶段日志白名单增加stage、chunk_index、status，保留duration_ms与segment_id；后台将数据库阶段事件的这些字段复制到脱敏JSONL。记录句段及阶段，不记录逐帧事件、原文、音频或凭据。

日志字段白名单增加player_state、played_pts、end_pts、ack_age_ms，保留有界的强类型设备状态快照与看门狗证据；不输出逐帧日志或内容凭据。
