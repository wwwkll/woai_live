# VideoQueueDialog.vue - 分镜台右下角的视频生成队列弹窗

代码路径：`frontend-admin/src/VideoQueueDialog.vue`。
适用业务版本：v1.6.2《分镜台、生成队列与返修需求》§5.2、§6.1.1。
状态：已实现（数据按后端契约“字段存在才用”，缺失字段显示不可用或未记录）。

## 职责

在分镜台右下角“视频生成队列”入口打开独立只读管理弹窗，展示短剧视频队列的总览、短剧队列、直播队列和历史，提供撤销排队、调整顺序和重试操作。打开、关闭、切换页签都只影响弹窗，不启动、不停止任何任务。

## 输入输出与依赖

- 由 [DramaWorkspace.vue](DramaWorkspace.vue.md) 传入 `api` 客户端和当前队列快照 `snapshot`；关闭发出 `close`，操作回读成功后发出 `refreshed` 让父页面同步。
- 打开后读取一次 `GET /api/drama/queue`，操作调用 `POST /api/drama/queue/{job_id}/cancel`、`/retry`、`/order`（顺序操作带 `direction: up|down`）。不在组件内设置定时器或固定间隔查询。
- 读取字段：`current`、`queued`、`history`、`paused`、`pause_reason`、`engines`、`switch_wait`；任务字段 `id`、`kind`、`engine`、`engine_label`、`status`、`workflow_version`、`ref_order`、`planned_seconds`、`planned_frames`、`source`、`queued_at`、`started_at`、`finished_at`、`queue_seconds`、`run_seconds`、`waiting_reason`、`progress`、`attempt`、`late`。

## 关键处理流程

1. 顶部四个页签：总览、短剧队列、直播队列、历史。总览和短剧队列读取同一份任务数据；历史按后端返回的结束时间顺序展示。
2. 顶部状态区分正在运行、下一项、等待数、暂停状态，另显示当前引擎、本队列引擎、暂停原因和“等待资源”（引擎切换或显存释放的等待说明）。
3. 任务卡按 `kind` 显示生图、视频生成、二采、声音分组，展示引擎、工作流版本、提交来源、排队时间、运行时间、提交/开始/结束时间、计划时长与帧数、素材顺序和尝试次数。
4. `progress` 为数字才显示百分比；为 `null` 时明确写“引擎未提供可稳定归属的进度事件”，不用批次序号或历史平均耗时换算。
5. 等待中的任务提供上移、下移、撤销排队；历史中失败或取消的任务提供重试；运行中的任务只提示“正在执行，不受关闭弹窗影响”。
6. 任何操作失败在弹窗内显示后台原因并保留现有快照，不静默重试。

## 约束与异常

- 直播队列不在 `/api/drama/queue` 快照内，直播页签如实说明去直播模块查看，不伪造数据。
- 关闭弹窗不影响任务；页面不做轮询，只在打开、刷新和操作回读时读取。
- 字段缺失时显示“未记录”而不是猜测值。

## 相关验证

`tests/DramaWorkspace.test.ts` 覆盖从分镜台打开队列、运行/下一项/等待/暂停原因/等待资源显示、进度口径说明、撤销排队与历史重试的请求路径。未验证真实队列的并发变化与真实引擎事件。
