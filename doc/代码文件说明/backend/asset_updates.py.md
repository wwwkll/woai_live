# asset_updates.py

代码路径：`backend/asset_updates.py`。适用v0.5。依据[素材统一更新队列方案](../../版本/v0.5/技术方案/素材统一更新队列方案.md)，开发实现，真实模型与目标机待验收。

AssetUpdates持有Service引用，不创建线程。submit接收已解析范围的资产列表、force、幂等键和原请求，事务写入批次、逐视频任务及Receipt；重复在途资产记录skipped，相同请求重试返回原回执，不同请求复用键拒绝。记录显示名、人物/场景快照，不保存媒体字节或凭据。

dispatch_next由Service既有媒体线程空闲时调用，依created/id FIFO且全局一个running，派发至process_asset。dispatching标记保护真正派发前的ready旧状态，防止查询提前完成。reconcile根据媒体/颜色/检查待办和media_steps判断阶段，要求检查成功且无本次失败结论才completed；fail隔离处理异常，之后可派发下一条。试听、测试和直播占用暂停派发，snapshot说明原因。

initialize保留queued，把重启前running标为中断failed；不自动重新执行不明确的强制任务。snapshot使用SQL聚合计数、查询全部在途和最近100条结束结果，最近10批次按汇总派生状态，避免每次轮询加载全部历史数据。历史保存在entities/receipts，无新增DDL，也不在此模块自动清理。

测试：tests/test_asset_update_queue.py验证回执、重复/竞态、FIFO、阶段、失败/重启/占用恢复及媒体线程集成。只验证隔离逻辑，不代表真实GPU或数据库断连验收。
