# polling.py - 按会话和队列状态返回动态轮询间隔

代码路径：backend/polling.py。适用版本：v0.5。状态：开发实现。依据[日志与轮询需求](../../版本/v0.5/业务需求/运行日志与轮询优化需求.md)。

纯函数interval(session, busy=False, idle=1.0)返回秒数：无session时默认1秒，可由调用者用`idle`放宽；busy或pausing/ending为0.1秒；其他活动/暂停会话为0.5秒。main控制循环传`idle=30`并配合`Service.wake`，workbench状态QTimer沿用默认1秒。无I/O、线程、状态或日志，不修改音视频设备时钟、PTS、消费超时及输出帧率。tests/test_runtime_changes.py验证函数各状态、空闲放宽和Qt定时器。
