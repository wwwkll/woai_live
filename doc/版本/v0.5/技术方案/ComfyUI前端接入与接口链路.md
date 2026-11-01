# ComfyUI前端接入与接口链路

> 2026-10-25正式接入更新：用户已授权落地v3交互，前端已接通项目API；策略生产不再要求人工confirm，后端复用production_script校验。完整实现与限制见[前端重构与素材生产链路](前端重构与素材生产链路.md)。真实ComfyUI/口型/恢复及目标机未验收。

适用版本：v0.5增量F03。修订：1，2026-10-25。供整个前端重构时接入视频生成闭环使用。业务规则以[生成队列需求](../业务需求/ComfyUI视频生成队列需求.md)为准，后台执行和恢复实现见[后端方案](ComfyUI视频生成队列方案.md)。本文件按当前代码核对，前端接入已开发；不表示真实生成链路已验收。

## 1 接入边界与数据关联

前端只请求项目控制后端的`/api`，不直接向8190发请求、不解析或上传ComfyUI工作流、不下载其output目录文件。后端负责首尾图上传、提示词/时长映射、工作流提交、GPU监测、恢复和成品入库。页面按既有素材接口读取回收的视频。

```text
剧本列表：planning_card.id + version + script_revision
    → 明确点击开始生成：POST /api/comfyui/cards/{card_id}/generate
    → 返回 job_id，GET /api/comfyui/queue 持续读任务
    → current.parent / queued[].parent / history[].parent 关联 card_id
    → 后端执行并回收，任务 asset_ids / import_batch 关联素材和视频组
    → 刷新策划 cards 或批次详情，读取 planning_asset → asset
    → 素材预览、实际首尾检查与人工保存
    → POST /api/planning/cards/{card_id}/assets 确认采用
    → 媒体准备就绪后按原入口启用素材
```

| 标识/版本 | 含义与用法 |
| --- | --- |
| card_id | 剧本卡片id；不是批次id或job_id |
| card.version | 卡片实体并发版本，编辑、上传准备和开始生成请求需要它 |
| script_revision / confirmed_revision | 内容修订及历史兼容确认字段；生产不再检查confirmed_revision，但内容/参考图仍须通过校验，二者均不能替代card.version |
| job_id / job.id | 一次本项目生成任务，包含该剧本全部运行次数 |
| job.parent | 对应card_id；现有卡片接口没有专门的generation字段，前端用此字段合并状态 |
| job.prompt_id | 当前一次远端工作流UUID，仅供诊断；不用于调用项目素材接口 |
| queue.version | 整个队列的并发版本，用于PUT queue |
| queued[].version | 对应等待任务的实体版本，改该条次数时必须提交 |
| job.import_batch.batch_id / group_id / reverse_group_id | 后端准备后才出现；是导入批次及固定关联组，可选字段 |
| job.asset_ids | 已成功回收的正向成品ID；反向派生及完整关联请重新读取策划/素材接口 |

队列是全局的，现有GET queue没有人物、场景、批次筛选参数。顶部及弹窗应保留全局上下文；即使局部过滤展示，排序请求仍须使用完整全局等待ID。用job.avatar_id/scene_id解析名称，卡片名称用job.name；内部ID留给关联和诊断。

## 2 启动、鉴权与轮询

1. 应用初始化`GET /api/bootstrap`，从响应读取`token`，所有POST/PUT/DELETE加`x-control-token`。令牌随控制后端重启变化，不写死或存入交接文档。
2. 使用相对URL及项目允许的同源页面。当前Host仅允许本机，Origin仅接受配置端口对应本机来源；独立开发端口需配置同源代理，并保证后端收到允许的Origin。不要直接绕过鉴权或仅假定配置CORS即可。
3. 同步读取`GET /api/comfyui/queue`及当前人物/批次的剧本列表。队列enabled来自基础设施配置，默认false；界面给出“视频生成未启用”及配置提示，不能用“继续队列”代替启用。
4. `GET /api/comfyui/preflight`仅用于显式连接检查，获取版本、节点映射及即时GPU，不放进轮询。此GET不会生成、上传、取消或重启任务。
5. 前端不做定时轮询：只在页面加载、用户操作或重新进入队列时读取queue，并用串行请求避免重叠。后台只在实际状态变化后重建内存快照，读取接口不触发数据库查询；任务推进由后端核对ComfyUI并写入数据库，不依赖页面刷新。队列弹窗的“刷新状态”调用手动刷新接口 `POST /api/comfyui/queue/refresh`，由后端即时核对当前活动任务，不派发新任务。刷新、重新挂载只恢复查询，不调用生成接口。

`bootstrap.simulation`描述项目模式，不是ComfyUI提交的防护开关。ComfyUI真实请求由comfyui.enabled及是否显式入队决定；页面测试务必使用接口替身，不能因simulation=true就假定生成无GPU成本。

## 3 从有效剧本到生成入队

读取已有列表：

```http
GET /api/planning/cards?avatar_id=人物ID&batch_id=策划批次ID&page=1
```

返回`{total,items}`，每页20条；可用q/status/purpose/category/emotion/has_asset筛选。批次详情为`GET /api/planning/batches/{batch_id}`，含batch/cards/messages/assets/job；这里的job是文字策划任务，不是ComfyUI生成任务。

不再要求人工确认或隐式调用confirm。用户明确点击开始生成，直接发送当前卡片实体版本与次数；后端校验并冻结内容修订：

```http
POST /api/comfyui/cards/card-a/generate
x-control-token: <token>
Idempotency-Key: <本次点击生成的唯一键>
Content-Type: application/json

{"version":9,"batch_size":2}
```

成功HTTP200示意：

```json
{"job_id":"job-a","batch_size":2}
```

请求仅允许version和batch_size，次数为1～100整数，默认2，不接受布尔值/小数。卡片须是当前人物/场景的有效版本，参考图有效，提示词完整，当前模板时长为2～30秒整数。重复在队列中、队列非终态任务达100项或活动直播时拒绝入队。

幂等键按一次用户意图生成。请求超时/响应丢失时保留相同键及完全相同请求体，并刷新queue核对；确需重试则使用原键，不能每次网络重试创建新键。修改version或batch_size后是新请求，不能复用旧键。成功后刷新queue和卡片；入队不会自动修改卡片为running，显示状态要从生成队列合并。

入队后后台可能立即启动，不能保证用户来得及打开弹窗修改默认次数。若要先集中设置，用暂停后续队列→逐条入队→编辑→继续；当前没有“先保存生成草稿再统一提交”的专用接口。

## 4 队列响应和状态显示

以下为精简结构示例，数值和ID仅作接口示意，并非实机任务记录；真实响应可附加恢复、输出等字段：

```json
{
  "enabled":true,
  "version":12,
  "paused":false,
  "blocked_reason":null,
  "batch_mode":"serial_workflows",
  "current":{
    "id":"job-a","kind":"comfy_job","parent":"card-a","version":6,
    "status":"running","name":"自然点头","avatar_id":"avatar-a","scene_id":"scene-a",
    "script_revision":3,"batch_size":2,"finished":0,"attempt":1,
    "prompt_id":"远端UUID","asset_ids":[],"results":[],"error":null,"oom":null
  },
  "queued":[{
    "id":"job-b","kind":"comfy_job","parent":"card-b","version":1,
    "status":"queued","name":"轻微微笑","avatar_id":"avatar-a","scene_id":"scene-a",
    "script_revision":1,"batch_size":2,"finished":0,"attempt":0,
    "prompt_id":null,"asset_ids":[],"results":[],"error":null,"oom":null
  }],
  "history":[],
  "health":{"connected":null,"error":null,"gpu":null}
}
```

`current`可为null；`queued`已经按真实执行顺序排列；`history`仅返回最近100条终态记录。不要靠history构建永久素材档案，也不要假定所有可选字段从一开始存在。

| status | 建议显示 | 允许操作与含义 |
| --- | --- | --- |
| queued | 等待生成 | 可以改次数、删除、排序；同卡片不可重复入队 |
| preparing | 准备生成 | 已开始，锁定卡片及任务设置 |
| submitting | 正在提交 | 保持锁定，不重复发生成请求 |
| running | 已提交/生成中 | 远端已接纳，可能仍在远端排队；不承诺当前节点或精确百分比 |
| collecting | 正在回收 | 下载/导入中，仍锁定；媒体后台处理可能继续 |
| unknown | 提交结果待核对 | 保持锁定、自动按远端ID对账；人工核实后可跳过未知结果 |
| download_failed | 回收失败 | 保持锁定，提供“重试回收”，不是“重新生成” |
| recovering | 异常恢复中 | 保持锁定，显示恢复阶段、OOM证据及暂停原因；恢复交给后端 |
| completed | 生成已回收 | 展示成品入口；不等于素材已通过人工验收或媒体缓存全部完成 |
| failed | 生成失败 | 显示原因和已回收部分；仍须确认卡片/版本等条件才可再次入队 |
| oom | 因显存异常跳过 | 显示疑似/确认OOM、已完成次数及已回收视频；本任务剩余次数已跳过 |
| cancelled | 已移出队列 | 目前由删除等待项产生，不能表述为已中止正在运行的GPU任务 |
| partial | 部分完成（兼容） | 已列入终态集合，但当前实现未主动产生；按完成部分展示 |

生成锁集合为preparing/submitting/unknown/running/recovering/collecting/download_failed。按current.parent匹配当前卡片，禁用人工剧本修改、模型单条修改、放弃；服务端仍为最终校验。queued卡片允许修订，但旧任务执行前将失败，界面应提示移出旧项后以保存后的新版入队。卡片业务status与生成任务status分开保存和显示。

`finished/batch_size`是已成功回收的运行次数，例如“已完成1/2次”。`attempt`是已尝试提交次数，不能替代finished；asset_ids数量也不一定等于运行次数。当前没有单次运行的步骤百分比、剩余时间或编码缓存命中字段，不伪造进度/加速比例。队列计数用`queued.length`，活动任务用current是否存在；异常等待人工处理时current仍存在，会阻挡后续任务。

## 5 次数修改、删除、排序

均使用`PUT /api/comfyui/queue`，请求必须带最新queue.version。整次操作原子执行，任一校验失败全部不生效；每次操作成功响应都是新的完整queue快照。

2026-10-27：取消统一保存及队列草稿。面板移除立即发送`{version,delete_ids}`，上下移动立即发送`{version,order}`（完整全局顺序），单条次数在change时发送`{version,updates}`，批量次数点击应用后一次事务提交；updates携带各job.version。各操作仅发送本次字段，成功采用返回快照。请求期间禁用编辑；失败刷新实际状态并提示，不自动重放。控制器用本地写回代次丢弃成功写入前发出的迟到查询。

批量改次数，按快照填入每个等待项自己的version：

```json
{
  "version":12,
  "updates":[
    {"id":"job-b","version":1,"batch_size":3},
    {"id":"job-c","version":2,"batch_size":3}
  ]
}
```

假设全局等待顺序为job-b/job-c/job-d，删除job-c并将job-d移到最前：

```json
{"version":13,"delete_ids":["job-c"],"order":["job-d","job-b"]}
```

order可省略；提供时须完整包含删除后的全部等待项，不能遗漏其他人物的任务或包含current。相同id不能重复修改，或同时修改与删除。单次updates/delete_ids/order各最多100项。删除不要求job.version，但依然要求queue.version正确且目标仍是queued。

等待列表直接使用后台快照，选择项按存续等待ID清理；不保留排序或次数保存草稿。单条次数非法或提交失败时恢复后台已确认值，批量次数保留输入以便用户修改。发生409时刷新显示实际顺序/状态并提示用户重新操作，不使用新版本自动重放删除/排序；已开始任务移出等待列表。

## 6 暂停、异常恢复和GPU展示

```http
PUT /api/comfyui/queue/control
Content-Type: application/json
x-control-token: <token>

{"paused":true}
```

paused=false表示继续；响应为完整queue快照。暂停通常只阻止下一份剧本开始，当前剧本的后续次数仍会继续；recovering状态下暂停也会阻止恢复推进。继续会清除blocked_reason，不代表修复问题，也不等于开启enabled。自动故障暂停要显示原因，用户检查后才点继续。

回收失败：`POST /api/comfyui/jobs/{job_id}/retry-download`，无请求体，返回queue；只允许download_failed任务，复用已有远端结果，不重新推理。

未知回执：`POST /api/comfyui/jobs/{job_id}/skip-unknown`，无请求体，返回queue；仅供用户核实后的显式操作。远端仍在队列或已有历史结果时后端拒绝，不能把断网直接视作从未执行。

OOM记录位于任务oom，可含kind=suspected_oom/confirmed_oom、reason、样本和阈值；恢复阶段位于recovery.stage，当前可出现cancel/wait/restart_pending/restarting。任务超时独立记录，不冒充OOM。异常详情可辅助读取`GET /api/events?task_id={job_id}&kind=comfy.`，事件time为UTC Unix秒，界面按用户时区显示。

health.gpu有效时可显示utilization（百分比）、power_w（W）、memory_used_mb/memory_total_mb（MiB）、gpu_uuid及time。health.gpu_monitor_available是可选字段，null/缺失不是0占用；health.connected可为null且不保证来自最近一次preflight。GPU数据可能是最后一次采样，需按time显示更新时间，不能用GPU高低估算视频完成百分比。

浏览器不负责采样、计算OOM窗口、强停或重启；不要增加“立即杀ComfyUI”按钮来冒充已有接口。当前没有运行中取消、强制重启、直接重试生成、配置修改或精确实时进度API；新的生成仍通过卡片generate接口建立新任务。

## 7 回收后到视频组采用的完整链路

1. finished/asset_ids变化或任务转终态时，重新读取当前策划列表/批次详情，刷新`GET /api/video-groups?avatar_id={id}`；不要只监听原LLM策划job变化。成品关联从卡片assets或详情assets读取，关联记录的status=review/accepted/rejected，与asset.status区分。
2. 读取`GET /api/assets?avatar_id={id}&group_id={group_id}&page=1`，或以batch_id定位本任务导入成员，按现有分页接口加载。没有`GET /api/assets/{id}`详情路由，不凭空使用该地址；从已有列表/批次返回的完整asset打开编辑器。列表随当前人物/场景读取，跨场景结果应先切换所属上下文。
3. 视频对象预览使用asset.object或proxy的checksum：`GET /api/objects/{checksum}`。不把ComfyUI绝对路径或results里的文件名直接作为浏览器播放URL。
4. `POST /api/assets/{asset_id}/check`运行现有检查，读取实际首尾及建议，进入原素材编辑器人工核对；`PUT /api/assets/{asset_id}`按AssetEdit保存完整受管字段及confirmed=true。AssetEdit本身不含version，不能把queue.version/job.version加到该请求中。不能不经编辑确认就把建议自动当作人工结论。
5. 媒体状态仍可能queued/transcoding/caching，继续轮询素材接口。媒体/缓存失败时使用既有`POST /api/assets/{asset_id}/cache`重新准备；该接口与ComfyUI的retry-download是不同阶段。
6. 首尾人工确认后采用：

```http
POST /api/planning/cards/card-a/assets
Content-Type: application/json
x-control-token: <token>

{"asset_id":"asset-a","action":"accept","note":""}
```

支持action=link/accept/reject，note最多1000字符；自动回收已建立关联，不需要前端再link。reject会禁用素材；accept核对剧本版本、归属、实际首尾确认及当前组规则，但不会启用素材。该接口返回卡片，随后刷新卡片和素材。

7. 按现有规则在媒体准备就绪后，由用户明确启用：`POST /api/assets/{asset_id}/enabled`，请求`{"enabled":true}`。这是独立动作；后端按原媒体就绪约束校验，不能把启用接口视作采用检查的替代。前端完整路径应保持“检查确认→采用→就绪后启用”。

生成期间和回收后可反向策略继续沿用[反向视频与策划上传方案](反向视频与策划上传方案.md)，从实际素材关联展示正反视频、独立处理状态和对应组，不凭正向asset_ids推断反向派生已经完成。

## 8 错误、重构验收与已知限制

| 情况 | 前端处理 |
| --- | --- |
| HTTP403 | 检查同源/Host；令牌过期时重新bootstrap，不能无限循环重发生成 |
| HTTP409，detail为字符串 | 展示原因；版本冲突刷新queue/card，同卡片已排队则定位已有项，不新建重复请求 |
| HTTP422，detail通常为字段错误数组 | 转换为字段提示；禁止直接把对象显示成字符串，保留编辑内容 |
| HTTP503 | 显示控制服务runtime_error，保留输入，等待服务恢复，不静默当作入队成功 |
| 网络超时、非JSON或其他服务错误 | 保留幂等键并查询对账；对删除/排序重新核对快照，不能盲目重放 |

前端重构交付应覆盖需求中的10条验收，并额外验证：全局跨人物排序、卡片/任务版本混用、后台重启令牌更新、回收与媒体缓存两阶段失败、已有部分成功结果的OOM、未知回执后刷新、重复组件挂载，以及按钮状态由queued切到current时即时锁定。

历史后端验证：19项队列专项及此前全量434通过/7跳过；真实8190仅只读检查，未提交任务或重启。当前缺少单次推理百分比、稳定错误码、历史分页、配置管理接口及主动失败重生成接口；health是运行时信息，不能当永久审计。前端重构若需要这些能力，应另列后端补项，不把示意响应字段当作已存在接口。

本轮文档核对来源：`backend/comfy_queue.py`、`backend/main.py`、`backend/planning.py`、`backend/schemas.py`、`backend/service.py`；实现字段变更时同步维护此契约。真实生成和重启仍按用户后续明确授权进行，本次文档整理不启动任何任务。

## 9 本轮新增契约

- import-batch兼容无body，正式新页面发送`{"version":当前card.version}`与稳定Idempotency-Key；同键异版本409，实体过期409，重试成功回执仍返回原batch_id/group_id/reverse_group_id。文件上传继续使用原items路由及稳定item_id，不换ID重复添加。
- cards新增exclude_discarded=true用于日常列表，默认false兼容历史客户端。restore动作恢复废弃策略，不要求确认。discard会同事务取消该卡尚未开始的任务，ACTIVE锁仍有效。
- queue current/queued/history额外提供avatar_name/scene_name，名称展示优先使用；内部ID仍用于关联。
- 策划来源素材enabled=true须实际首尾confirmed、planning_asset已accepted且来源修订匹配当前卡片；因此不能绕过采用直接从素材页启用。素材就绪约束仍保留。
- 已有错误码仍为HTTP状态和detail，不增加浏览器杜撰的状态字段。正式界面与新API需部署同一版本；未自动重启当前服务。
