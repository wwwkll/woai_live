# ComfyUI视频生成队列方案

> 2026-10-25待实施交互更新见[改造边界](素材策划交互精简改造边界.md)：validate_card需取消策略人工确认门槛，保留内容校验、快照、次数、幂等及生成锁；不通过前端隐式confirm绕过。当前后端尚未适配。

适用版本：v0.5增量F03；修订1，2026-10-25。依据[业务需求](../业务需求/ComfyUI视频生成队列需求.md)。本轮后端实现，前端待接入，真实生成与重启未执行。

前端重构直接使用[前端接入与接口链路](ComfyUI前端接入与接口链路.md)：鉴权、请求/响应示例、状态映射、队列全局顺序、轮询及回收到人工采用/启用的闭环。本文件继续负责后端执行实现和恢复原理，不作为唯一前端接入说明。

## 模块与持久化

`comfy_workflow.py`读取用户原画布并按`/object_info`转换API图；解析Get/Set、滑块和旁路，保留实际输出依赖，拒绝缺失节点或武打节点映射变化。固定185集成输入与207二采成品，输出图另保留12一采保存，回收只看207。267/268/269/270整组模型补丁旁路，275去油保留。清空GH历史DOM状态及旧媒体，避免`gh_state_json`覆盖新提示词和首尾图；保留`ref_image_size`等非媒体参数。动态`mode.scale`保留实际1.5连线值。

`comfy_queue.py`保存顺序并串行执行；`comfy_runtime.py`负责本机HTTP、有界下载、nvidia-smi和进程恢复。启动/停止由`main.create_app`生命周期管理，离线队列独立于LLM策划及直播生成线程。

沿用entities和receipts，无新增表或DDL；原0003视频组迁移仍需满足。`comfy_queue`固定ID保存paused/order/blocked_reason，实体version控制整批队列编辑；`comfy_job`以card为parent，冻结人物/场景/剧本修订、剧本及参考图快照、API图、源文件checksum、运行次数、远端UUID、已完成次数、输出、素材ID、OOM证据与恢复阶段。该业务记录无凭据。

默认不启用真实提交：配置`comfyui.enabled=false`。启用后只有明确调用入队API才会产生任务；本轮不修改用户私有配置、不重启正在运行的项目服务。后台线程仅在`background=True`且enabled时启动。

## API与前端契约

全部沿用控制服务Host/Origin及写请求令牌检查。路径均以`/api/comfyui`为前缀。

| 方法和路径 | 契约 |
| --- | --- |
| GET `/preflight` | 只读服务版本、工作流转换、节点及队列/GPU检查；不上传或提交 |
| GET `/queue` | 返回enabled/version/paused/blocked_reason/current/queued/history/health/batch_mode；history最多100条；不返回完整图、原文快照和上传文件标识 |
| POST `/cards/{id}/generate` | `{version,batch_size:2}`，必需Idempotency-Key；同键异参拒绝；返回job_id和次数 |
| PUT `/queue` | `{version,updates:[{id,version,batch_size}],delete_ids:[],order:[全部剩余等待ID]}`；可仅传需要的操作，整次事务校验/回滚 |
| PUT `/queue/control` | `{paused:true/false}`；只控制后续剧本启动，当前剧本继续；恢复故障前需检查blocked_reason |
| POST `/jobs/{id}/retry-download` | 仅回收失败任务重新下载/导入，不重新生成 |
| POST `/jobs/{id}/skip-unknown` | 人工确认后跳过未知结果；远端仍排队/执行或存在历史时拒绝 |

状态：`queued → preparing → submitting → running → collecting`；每次回收后继续下一次，全部完成进入`completed`。其他状态有`unknown/download_failed/recovering/failed/oom/cancelled`，下载失败/未知/恢复保留生成锁。当前未使用partial终态，异常时通过finished/asset_ids保留已完成部分。

只在queued允许改次数、删除或排序；运行项不在order中。调度前后重新核对队列版本/首位，避免请求远端空闲期间用户排序后仍启动旧首位。卡片人工修改、状态操作、模型修订及模型删除都检查生成锁。等待时修订的旧队列项执行前失败，不自动移到新版。

2026-10-27队列即时操作修正：前端移除立即提交version/delete_ids，上移下移立即提交version/完整order，单条次数在change时提交version/updates，批量次数点击应用后立即提交；取消统一保存。后台既有edit事务继续校验队列及任务版本，删除在服务锁内将任务置cancelled并从order移出；调度器等待远端空闲后重新检查状态，已取消项不得上传或提交。历史保留，接口和数据库结构不变。

本次即时操作验证：前端队列17项通过，vue-tsc和Vite生产构建通过；此前后端ComfyUI替身31项通过，本轮后端未改动。未提交真实生成任务，未中断或重启运行服务。刷新页面加载新前端后使用，真实现场仍待复验。

## 提交与缓存

等待转preparing时在锁和事务内同步最新首尾图至snapshot.references，随后读取冻结参考图并上传一次，保存返回标识；同剧本每次运行使用同样API节点ID、提示词、首尾图与编码参数，每次提交前仅RandomNoise使用secrets.randbits(64)重新随机；种子映射与prompt_id在提交前持久化，成功回收时写入results.noise_seeds。旧历史seed_offset保留只读，不推算新随机种子。运行次数模拟ComfyUI Web的batchCount语义，每次一条`POST /prompt`，完成并回收后才提交下一次。前端参数变化后的缓存失效行为和显存卸载影响仍须真实测量。

远端UUID在POST之前落库，使用本机0.41.2支持的客户端prompt_id；请求超时或回执异常进入unknown，后续GET queue/history按同编号对账，绝不自动重发。HTTP400表示校验拒绝。初始化把遗留submitting转unknown；preparing继续准备，running继续跟踪，recovering暂停等待检查。关闭服务设置stop并等待工作线程和GPU线程退出后再关闭数据库，避免迟到结果写库。

上传准备复用`Planning.import_batch`，在独立导入批次保存`comfy_job_id`及`generation_reference_snapshots`。`Service.import_item`对此批次使用冻结首尾图，复用现有媒体检查、白平衡、缓存、反向派生及`record_upload`，auto_enable仍为false。素材ID由job_id/prompt_id/文件标识派生，重试不产生重复成员；原批次及剧本修订关联不变。只接受207输出中可识别视频扩展名，拒绝越界文件标识，不读取输出中的机器绝对路径或远程云链接。

## GPU和恢复

GPU线程与HTTP工作线程独立，采样不因history超时停止。只有GET queue确认当前prompt正在运行后建立监控目标；只监控配置gpu_index。每2秒调用有4秒进程超时的nvidia-smi，读取UUID、利用率、功率、显存用量。30秒预热后，连续60秒利用率>90且功率<120W触发；正常/缺失采样或间隔>2.5倍采样周期清空窗口。窗口均值仅记录证据，不混入空闲区间。驱动不提供有效功率时标记monitor不可用，不猜值也不据此判OOM。

异常事件记录`comfy.suspected_oom`或`comfy.confirmed_oom`，并保存阈值、样本、当前prompt/次数/完成数。远端错误类型包含OutOfMemory时确认为OOM；总任务超时另记timeout，不冒充OOM。恢复状态转换同时写事件。

恢复先POST `/api/jobs/{prompt_id}/cancel`，按本机源码确认其定向取消语义。20秒后仍执行且无其他远端任务时按端口查唯一监听PID，验证ExecutablePath为配置根目录下python/python.exe、命令含同目录main.py及对应--port，再Stop-Process；不使用全局taskkill、不关闭其他Python服务。接口完全无响应时使用本任务最后一次已确认独占的队列证据，缺少证据或已知有外部任务则暂停。

重启通过隐藏子进程直接执行python及参数，不执行原cmd中的pause，cwd保持ComfyUI目录，TRITON_CACHE_DIR与原脚本一致；stdout/stderr追加受管日志目录`comfyui-recovery.log`。默认参数逐项来自用户提供启动脚本。重启意图先落库，失败后暂停而不无限重启；等待queue与system_stats恢复，180秒超时暂停。成功后当前剧本以oom结束并跳过剩余运行，继续下一剧本；不会自动重跑致OOM剧本。

这些阈值只能提示疑似停滞，不能证明GPU错误。2026-10-26按用户要求取消Service.start对ACTIVE comfy_job的开播拦截。ComfyQueue.live_active在tick、准备/提交、下载导入、恢复/取消/重启及独立监控处复核活动会话；直播期间重置GPU观察目标，暂缓推进本地离线队列，不清空paused/order/远端UUID及已完成结果。已发送远端任务可自然完成，结束会话后继续按原UUID对账回收；不自动取消、不重发。回收下载期间发生开播时，在导入锁内再次检查并保留collecting，避免将直播锁误报download_failed。GET queue增加deferred_for_live供面板显示，表示会话临时让行而非用户暂停。已完成回收仍auto_enable=false，不热加入本次直播。共用GPU性能仍需实机验证。

## 验证记录

只读实机预检：2026-10-25，`127.0.0.1:8190`，ComfyUI 0.41.2；源工作流SHA256为`5f90b8ab90c02d97cc0dbee554c865784139d3cf2846be8efba1c6e99cb6a25c`。转换后22个节点，武打四节点已旁路，去油强度0.45、megapixels=0.4、adaptive、ref_image_size=match、native音频和1.5倍二采放大保留。检查时远端运行/等待均为空。实际请求仅GET，另读取nvidia-smi，无POST、图片上传、生成、取消或重启。

`tests/test_comfyui.py`使用隔离数据库及HTTP/GPU/进程替身，覆盖次数与缓存输入一致性、原参数、虚拟图转换、幂等/版本、队列事务、编辑锁、回执丢失、下载重试、OOM跳过、定向取消/重启保护、接口挂起独立监控、生成不拦开播及直播期间暂缓推进。正式测试结果见实施与验证状态；替身不证明真实模型效果、缓存命中率和重启成功。前端尚未实现。


换图不改变script_revision；文字修订仍按原规则拒绝旧等待项。入队及开始前调用current_refs刷新卡片引用，历史引用先存planning_revision。preparing及以后的生产快照不追随换图，防止多次生成混用图片。

## 直播与短剧按提交时间合并调度（2026-11-07）

直播生成队列（`comfy_job`）与短剧生成队列（`drama_job`）仍各自保存顺序、暂停和管控，只把“下一个派发谁”交给 `backend/generation_arbiter.py` 裁决：同一执行资源（当前为本地 ComfyUI）下比较两边队首任务的提交时间，先提交先执行；一方正在占用时另一方等待；对方暂停、被运行模式阻塞或没有等待任务时不让位，避免互相等待。

`ComfyQueue.live_active()` 不再把短剧活动任务当作直播占用，改由裁决器统一判断，修复此前两边可能同时派发以及短剧暂停后永久挡住直播的问题。两边都在真正占用前、在同一 `service.lock` 事务内再次裁决，避免准备阶段较慢导致同时认领。让位时清空活动标记并等待对方队列变化唤醒，不设定时兜底，空闲不查库。`GET /api/comfyui/queue` 与 `GET /api/drama/queue` 增加 `deferred_reason` 说明让位对象；`download_failed` 不占用 GPU，不阻挡另一来源。

裁决器以“来源＋执行资源”登记，以后新增第二台 ComfyUI 或线上入口时登记不同执行资源即可分开排序，本次未实现多实例分配与线上执行器。

