# test_runtime_changes.py

代码路径：tests/test_runtime_changes.py。适用版本：v0.5。状态：开发专项。依据[日志方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。

使用pytest隔离业务库/日志目录、sqlite3、Qt离屏和httpx.MockTransport，不接触运行库、真实账号或模型。验证高频事件不写业务Event、必要审计保留、提交/回滚、并发游标屏障、重启和历史查询、容量淘汰、spool去重及finish写入故障恢复。验证播放指标幂等而不改任务JSON，任务详情继续暴露指标；函数/Qt三档状态轮询不改变媒体定时器。

模型侧验证原生assistant.tool_calls与role=tool配对、原system逐字保留后局部追加、跨批次读取不写入、未知/异人物/场景/版本变化拒绝、读取字节和输入预算、轮数/次数、关闭及最终坏JSON反馈；集成用同一策划API和两个HTTP替身响应完成读取后答复。调用次数/指标均按断言，不将替身成功当作真实供应商、提示词质量、MySQL写入量或目标机长期验收。复用test_core与test_planning助手，结束时fixture关闭服务及临时连接。
