# polling.py

代码路径：backend/polling.py。适用版本：v0.5。状态：开发实现。依据[日志与轮询需求](../../版本/v0.5/业务需求/运行日志与轮询优化需求.md)。

纯函数interval(session, busy=False)返回秒数：无session为1秒；busy或pausing/ending为0.1秒；其他活动/暂停会话为0.5秒。由main控制循环和workbench状态QTimer共用，调用者用当前/下一任务或准备队列确定busy。无I/O、线程、状态或日志，不修改音视频设备时钟、PTS、消费超时及输出帧率。tests/test_runtime_changes.py验证函数各状态与Qt定时器，真实空闲消息响应感受待验收。
