# comfy_queue.py - 调度ComfyUI视频生成，负责入队、冻结、回收与故障恢复

## 与短剧合并调度（2026-11-07，2026-11-08 改为整边清空再换边）

`live_active()` 不再包含短剧活动任务，两边的占用与派发顺序统一交给 `generation_arbiter` 裁决：`dispatch_state(db)` 报告是否启用、暂停、占用及队首等待任务的提交时间；`_tick` 在选中队首后与真正认领前各裁决一次，认领仍在同一 `service.lock` 事务内完成，避免与短剧队列同时提交。2026-11-08 起改为“整边清空再换边”：第一次按两边队首提交时间选边，之后继续跑该边直到队列清空或不可运行，再换另一边。让位时清空活动标记并等待对方队列变化，不设定时兜底，空闲不查库。

`snapshot` 新增 `deferred_reason` 说明让位对象和 `arbiter_active` 说明当前优先清空哪一边；`download_failed` 不视为占用 GPU，因此不阻挡短剧队列。`change`、编辑、暂停和入队后调用 `wake_peers()` 唤醒同执行资源的另一来源。据此修复此前短剧暂停后永久挡住直播、以及两边可能同时派发的问题。

## 内存快照与活动任务对账（2026-11-01）

`snapshot()` 改为只读内存缓存：启动、`tick()`、`change()`、入队、编辑、暂停/继续、重试回收等写入点把 `cache_dirty` 置位，下一次查询才重建；同一版本被反复查询时不再访问数据库。新增 `active_job` 保存当前任务的内存副本，新增 `session_dirty` 与 `notify_change()`：控制服务会话变化时要求下一轮完整调度；其余时间若任务处于 `submitting/unknown/running`，`loop` 每 `poll_seconds` 只经 `check_remote→watch` 核对 ComfyUI `/queue`、`/history`，状态不变不读写数据库。队列空闲时仍无限等待 `wake`。`monitor_loop` 用内存 `live`（直播会话占用，2026-11-07 起不含短剧）判断是否采样，GPU 采样只在 `running_target` 存在时进行，不再每轮查库。`health` 增加 `ws_connected/ws_error`，推送断线只记录并每秒重连，不改业务状态。新增 `POST /api/comfyui/queue/refresh` 供页面手动刷新：只核对当前活动任务并返回最新快照，不派发新任务。

## 空闲队列与GPU监控（2026-10-31）

队列线程新增 `wake` 事件：入队、编辑、暂停/继续和会话变化主动唤醒；队列空闲时只等待事件，不设置超时，因此空闲不访问数据库也不访问远端。新增 `ws_listen` 订阅 ComfyUI `/ws` 推送，只有 `execution_success`、`execution_error`、`execution_interrupted` 才唤醒队列；短剧队列通过 `push_hooks` 同时被唤醒。WebSocket 连接必须使用提交时相同的 `client_id`（`woai-offline-generation`），否则 ComfyUI 的完成事件只发给提交客户端，队列收不到。推送仍可能断线或发给其他客户端，因此存在活动任务时 `wake.wait` 使用 `poll_seconds` 作为超时，定时对账远端 `/queue` 与 `/history`，避免一直停在生成中；任务结束后清空活动标记，恢复纯事件等待。GPU 监控线程在 `running_target` 为空时也不访问数据库，只等待 `monitor_wake`。`snapshot()` 的头像和场景名改为一次批量读取，避免每个历史任务重复查同一条记录。

## 与短剧生成互斥（2026-10-31）

`live_active()` 除直播会话外，也检查 `drama_job` 是否有活动任务；短剧任务排队、提交、运行或回收时，直播队列暂停派发并停止 GPU 采样，避免同一台机器同时跑两个重任务。`snapshot()` 新增 `deferred_for_drama`，`deferred_for_live` 仍只表示直播。短剧队列通过 `drama_active()` 复用同一判定，直播原有任务模型和恢复流程不变。

2026-11-07 起该互斥改由 `generation_arbiter` 按提交时间统一裁决（见上节）；`deferred_for_drama` 仍表示短剧有活动任务，只用于展示，不再作为派发判据。

## 当前多提示词行为（2026-10-27）

Enqueue 新增 prompt_version_id 与 target_count；去重粒度为策划＋提示词，任务冻结选中内容与 prompt_revision，执行前核对公共及提示词修订。补足按当前提示词存续正向有原片文件计数，排除removed/failed/倒放，达标写幂等跳过回执。导入时携带实际提示词id，原远端prompt_id仍为ComfyUI任务编号。串行、锁、OOM及直播让行不变。

依据：[多提示词与一致性检查需求](../../版本/v0.5/业务需求/多提示词与一致性检查需求.md)。验证使用隔离库、内存模型/队列替身及前端构建；真实模型、生成效果与目标机另验收。以下旧单提示词约定以本节为准。

## 前端接入与无人工确认（2026-10-25）

validate_card改用Planning.production_script，不再要求confirmed_revision；保留card.version、内容、参考图、当前场景、工作流时长、队列去重与生成锁。任务仍冻结script_revision和完整输入，旧等待任务遇到新内容不会自动替换。

snapshot为当前/等待/历史附加avatar_name与scene_name，解析失败显示历史待整理等占位；仍剔除模板、完整输入快照和已上传标识。全局版本及各任务版本含义不变。前端已接入查询/入队/事务编辑/恢复API；真实生成、缓存命中与进程恢复仍未验收，不因页面完成而声称真实验证。


代码路径：`backend/comfy_queue.py`。适用v0.5；[业务需求](../../版本/v0.5/业务需求/ComfyUI视频生成队列需求.md)、[技术方案和API](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)。前端现已接入，真实视频生成未验收。

`ComfyQueue`由main持有，APIRouter提供预检、查询、入队、整批编辑、暂停/继续、重试回收和人工跳过未知任务。严格请求结构Enqueue/JobEdit/QueueEdit/QueueControl拒绝布尔次数、未知字段和过期版本；同一卡片不能重复排队，默认运行两次。`assert_card_editable`供Planning人工和模型操作统一执行活动生成锁。

entities的comfy_queue保存全局顺序和暂停原因，comfy_job保存冻结图、剧本、图像、远端编号、次数/成品/OOM和恢复阶段；Receipt保证入队幂等。service.lock和tick_lock保护调度、原子编辑与单执行者，队列GET不返回完整原文/图。工作流及HTTP依赖另由comfy_workflow/comfy_runtime承担。

initialize恢复状态，后台串行线程只在enabled且background时启动；GPU独立线程不等待HTTP。shutdown设置stop，等待两线程退出，main随后关闭数据库。未知回执按预存UUID对账，不自动重发；已开始任务不重新开放次数编辑。当前用户Web远端队列非空时等待。离线任务不拦开播；live_active在tick、prepare/submit_next、collect导入、取消/重启、监控与HTTP故障恢复处检查活动会话，期间暂缓本地推进并重置GPU窗口。已提交任务不强制停止，下载中开播保留collecting，结束后继续回收且不自动启用。snapshot.deferred_for_live为动态字段，不改写用户暂停状态。

单剧本上传一次双图，建立冻结参考图的Planning导入批次，每次回收后推进计数，每次提交生成独立随机种子，其他编码输入保持以尝试复用缓存；提交前持久化noise_seeds并与prompt_id关联，回收结果保存实际种子映射。旧历史seed_offset仍可读取，不用于新任务。207二采成品以稳定ID进入Service.import_item，文件名和子目录完全取ComfyUI history返回值，子目录中的Windows反斜杠先统一为URL分隔符；监控阶段未留存输出时按prompt_id再取一次，回收失败只重试下载，原批次/版本与auto_enable=false保持。已采用/启用仍走既有人工检查。

OOM按异常类型或独立GPU窗口区分确认/疑似，保存样本并写comfy事件。按ID取消、等待、校验独占队列及进程身份、隐藏重启、等待服务就绪，成功后跳过当前剧本剩余次数。恢复失败暂停，不无限重启；历史丢失可人工skip-unknown，运行或存在历史时不允许跳过。日志与具体限制见方案。

tests/test_comfyui.py覆盖任务、次数/缓存、编辑/排序/删除、事务/版本、HTTP未知回执、回收幂等、显卡独立采样、OOM跳过与恢复保护。实际生成、真实缓存命中、取消及重启效果待验证。


## 换图后使用最新参考图

入队校验会同步当前首尾图；queued开始前再次更新snapshot.references，文字script_revision不一致仍拒绝执行。进入preparing后整组生产沿用该快照，不在同一批次数中途换图，completed/running等历史及活动快照不改写。

## 协议异常隔离

tick单独捕获ComfyResponseError，health显示响应格式异常，保留当前任务和远端编号继续只读对账并reset_gpu清除异常窗口。非法响应不证明任务未执行，不直接重复提交、判成功或触发进程重启。协议修复后沿既有状态继续；持续损坏时保留活动任务等待服务修复。验证见tests/test_model_boundaries.py及tests/test_comfyui.py。
