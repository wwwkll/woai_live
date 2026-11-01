# asset_updates.py - 管理素材更新的批次入队、任务派发与状态对账

代码路径：`backend/asset_updates.py`。适用v0.5。依据[素材统一更新队列方案](../../版本/v0.5/技术方案/素材统一更新队列方案.md)，开发实现，真实模型与目标机待验收。

AssetUpdates持有Service引用，不创建线程。submit接收已解析范围的资产列表、force、幂等键和原请求，事务写入批次、逐视频任务及Receipt；重复在途资产记录skipped，相同请求重试返回原回执，不同请求复用键拒绝。记录显示名、人物/场景快照，不保存媒体字节或凭据。

dispatch_next由Service既有媒体线程空闲时调用，依created/id FIFO派发至process_asset；存在cancelling尚未确认或CPU流水线仍有媒体任务时不派发，上一条已把口型缓存移交GPU线程不阻塞下一条CPU段派发（2026-10-27起，同一时刻可有多条running，其中至多一条处于口型GPU阶段）。dispatching标记保护真正派发前的ready旧状态，防止查询提前完成。reconcile根据媒体/颜色/检查待办和media_steps判断阶段，要求检查成功且无本次失败结论才completed；fail隔离处理异常，之后可派发下一条。试听、测试和直播占用暂停派发，snapshot说明原因。

initialize保留queued，把重启前running标为中断failed；不自动重新执行不明确的强制任务。snapshot使用SQL聚合计数、查询全部在途和最近100条结束结果，最近10批次按汇总派生状态，避免每次轮询加载全部历史数据。历史保存在entities/receipts，无新增DDL，也不在此模块自动清理。

测试：tests/test_asset_update_queue.py验证回执、重复/竞态、FIFO、阶段、失败/重启/占用恢复及媒体线程集成。只验证隔离逻辑，不代表真实GPU或数据库断连验收。


## 队列变化唤醒媒体线程（2026-11-01）

`submit` 与 `control` 写入批次、任务或暂停状态后置位 `service.material_wake`，媒体线程不必等 2 秒超时就能执行 `reconcile/dispatch_next`；没有变化时派发只按每分钟兜底检查，空闲期不再定时扫描任务表。

## 队列控制与故障诊断（2026-10-27）

新增去重只写Receipt提示，不新增重复job或空batch；历史skipped过滤。control提供pause/resume/stop及显式all/job_ids，paused持久化。运行停止为cancelling，既有媒体线程确认后cancelled；media_before不对外返回，未发布恢复旧媒体，已发布保留但不假报检查成功。media_current_stage优先，request_key回执核对纯重复提交。重启收尾停止意图，旧待办防自动恢复。依据素材统一更新队列需求/方案修订02；相关专项及最终未测边界见方案。2026-10-27修订03：GPU口型闭包执行前确认停止，晚返回结果丢弃；`finish_idle_cancellations`空闲门禁增加`service.gpu_busy()`，GPU在执行或队列非空时不收尾待停止项。
