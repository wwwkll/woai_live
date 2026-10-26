# test_asset_update_queue.py

代码路径：`tests/test_asset_update_queue.py`。适用v0.5，依据[统一队列方案](../../版本/v0.5/技术方案/素材统一更新队列方案.md)。

复用test_core隔离client/seed与test_asset_processing.stop_worker，控制媒体线程并通过实际API提交/读取队列。验证幂等回执、不同请求同键拒绝、重复在途skipped、普通与强制FIFO、接收不冒充完成、单项失败后继续、派发竞态、白平衡失败不被旧成功覆盖、重启中断/保留等待项、空范围/缺键以及试听占用提示。

媒体线程集成用例仅替换实际媒体产出，保留真实队列派发、check_asset及状态落库，确认一次提交不重复执行。无真实模型调用，临时库与测试素材不用于生产。对应真实GPU、平台与目标机持续运行未验证。
