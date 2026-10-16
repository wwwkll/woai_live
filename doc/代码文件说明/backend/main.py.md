# main.py

代码路径：`backend/main.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

FastAPI路由、同源本机安全校验、事件补同步与管理静态资源入口。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

create_app可注入测试配置。lifespan只校验schema并初始化业务，不建表；生成本地令牌、驱动调度/诊断。提供avatar/model-services/import-batches/assets/pose-states/sessions/messages/choreography-tests/records/events/playback/ack等API，dist存在时挂载管理页面。

## 验证与限制

本机Host与Origin校验，写接口验证x-control-token；开始/消息要求Idempotency-Key。对象接口只服务数据库引用checksum，不接受绝对路径。WebSocket握手令牌与seq补同步。批次默认覆盖、试听互斥、消息直接详情和事件时间/任务/会话筛选已接入。诊断导出保留计划选择证据；完整原文必须显式指定单任务及full_content=true。API测试通过；所有变更接口的通用幂等及完整查询UI尚未完成。

WebSocket握手必须为对象、token为字符串、after为非负整数；畸形输入以1008关闭，不抛未处理类型异常。Origin与HTTP一致接受同端口127.0.0.1/localhost。已有非法握手和两次连接按seq只补新事件的测试。

