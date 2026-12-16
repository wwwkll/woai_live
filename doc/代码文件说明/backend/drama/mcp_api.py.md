# mcp_api.py - 实现短剧查询写入、技能、建议和管理员工具

代码路径：`backend/drama/mcp_api.py`。
适用业务版本：v1.1；v1.6 增加文档归属查询与修改归属动作；v1.6.2 增加项目知识中心 查询与写入、六位短编号入口解析、开工只读预览与交稿前只检查、交付保护（回执与正式稿、分镜段落清单）、交稿退回可读性与研发验收入口、模型清单与任务执行设置查询、图片需求与返修入口、图片批量提交、视频引擎与参数保存。
状态：已实现（核心资源、提示词槽位与版本、软删除、生成队列、参考库、导出、文档归属、知识中心目录与读写、生图需求与返修入口、视频提交引擎参数）。

## 职责与需求依据

短剧 MCP 提供场地机位与机位图片登记、修改及作废，保留历史和失效原因。人物档案原声可通过 `voice_audio` 查看文件、语气和场合；`render_voice_reverb` 处理已采用原声并保存独立音轨。原阶段审核提交交接给 DeepSeek Harness，采用版本已有回执时返回其状态。

短剧 MCP 注册时加载 [v1.6.2 工作流配置](../../config/drama-pipeline.json.md)。`query_drama` 的 `get_workflow` 返回开工方式、工序、依赖、输入、交付和审核配置，供 DeepSeek Harness 与其他主 Agent 读取。取定义只读取内存结果，无需打开数据库事务。`prepare_workflow` 校验采用资料的归属、修订和范围，核对起始工序的适用规则并返回其修订号。缺资料、缺规则或规则匹配不唯一时列出具体缺项。接口在调用时读数据，不写业务记录。验证见 `tests/test_drama_pipeline.py`。

入口统一处理六位短编号：项目、集、文档、素材、轮次、任务和审核交接编号支持六位写法，收到后先解析成内部编号再走原有业务，历史长编号继续有效。解析只查已登记编号，不新建登记，也不回传对象详情。依据 [插件并行派工与续作需求](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/插件并行派工与续作需求.md) 1.2 与 [技术方向](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/技术方案/插件并行派工与续作技术方向.md) 2。

`prepare_workflow` 在核对开工资料后返回只读预览：实际起点、集号与集数、采用稿与修订、分镜按场或整集写、审核按段或全量、自动接续到哪一步及缺项；预览不创建轮次、不修改状态。阶段审核提交与采用评审开工支持只检查，正式提交的登记、回执和推进行为不变。依据同需求 1.1、4.1。

采用剧本进入新版导演流程时，开工查询同时核对艺术创作、正式导演和独立审核所用的规则，返回对应条目与修订号。

同一路由按启动时的工作流配置注册 [导演派工和回执](pipeline_runs.py.md)。Harness 对话开工后订阅事件并领取任务；角色、版本、审核和放行由工作流服务核对。通用 MCP 的工作流和资料查询保持独立入口。

白模工具可登记模型及机位截图核对记录、按场读取来源链。转分镜开工和阶段凭证提交核放行，生图开工核采用分镜中的完整交接表。

进入物理世界整理后，转分镜开工要求查漏报告通过且采用文档版本相符。生图开工核对同份分镜中的制作交接，并按所选视频工作流返回生成段时长限制。MCP 提供提交查漏结果、登记关键帧、按集读取图片需求与引用依赖、查询返修意见和影响、批量提交图片、替换或恢复旧图、调整图位，以及提交视频时保存引擎与参数。

按集开工支持物理世界整理和生图。开工分别核对采用的导演设计稿和分镜稿，返回配置适用的规则、技能和读写步骤。统一工作流的 `prepare_workflow` 支持采用导演稿，以同一配置核对所用的剧本修订及物理世界整理和审核规则。场次的查询、新建、更新复用已有短剧服务，分镜段摘要返回场次归属。

短剧 MCP 的业务实现，向本机 MCP 桥提供五个工具：

- `skill`：从规则库读取当前项目题材分类适用的 `type=skill` 知识条目，返回技能主体和子文件；读取不签发凭证；分类技能必须携带 `project_id`；
- `query_drama`：查询项目、集、文档、分镜、提示词、素材需求、角色、素材、知识条目、工作流档案和知识中心；
- `write_drama`：新建、保存、选中提示词、素材需求回填、工作流档案、运行模式、知识中心目录与读写和整篇 `.md`/`.txt` 上传；
- `admin` 只用于口令校验后的规则和技能维护，提供含停用的查询、增删改、版本恢复和绑定。
- `suggestion`：审核建议线的查询、响应与确认，与缺陷问题库分开。

除 `upload_document` 只读本机 `.md` 或 `.txt` 外，不接收文件、不写文件、不执行脚本，不修改直播 MCP 的工具面。

依据：[v1.1 MCP 接口规划](../../../版本/v1.1/技术方案/MCP接口规划.md)。

## 2026-12-13 增量（模型清单、图片需求与返修入口、视频引擎参数）

对应 [v1.6.2 分镜台与生成队列及返修需求](../../../版本/v1.6.2/生图流程/分镜台与生成队列及返修需求.md) 1.2、1.3、3、4、5.1 与验收 09/12/13/14，以及 [MCP 接口需求](../../../版本/v1.6.2/生图流程/MCP接口需求.md)。只扩展入口与参数，不复制服务实现：图片与返修复用 `pipeline_images.py` 的服务方法，模型预览复用 `pipeline_materials.py`，任务设置复用 `pipeline_runs.py`，视频入队仍走生成队列。

查询入口新增：

- `action=models`：读取平台保存的宿主模型清单，按服务商分开同名模型，返回名称、思考等级、是否可用、是否支持关闭或自动、能力是否已知和可用性依据；清单可以来自运行轮次存档，也可以由调用方随 `available_models` 自报并标明来源。只查到一个模型时提示不能据此确认完整性。平台不直接查询 Harness 宿主环境、不发推理请求；清单缺失时如实说明范围，不猜模型和等级。
- `action=run_settings`：按 `run_id` 返回任务发起设置、按用户授权计算的实际设置、授权来源与范围（是否生效、范围、到期处理）和可读文本；无法核实的项标未核实。设置字段兼容旧轮次缺字段，不改成报错。
- `action=image_requests`：按集查看图片需求，可按需求编号、图号、镜头、帧序、分镜段、处理状态、依赖层级和是否可提交过滤；每条带状态文案、实际引用与版本、缺项、复用来源、可选原因、历史入口和目标修订。路径不可达的依赖图会标循环引用和受阻图位。
- `action=image_dependencies`：返回图位依赖的节点、边、层级、循环路径与受阻原因。
- `action=repair_opinions`：按项目、集、段、镜头、图片和处理状态汇总用户意见与审核意见，区分用户看到版本和实际采用版本，并带最近一次图片审核或备图轮次登记的执行人；没有登记时明确“无法核实”，不报错。统一意见保存上线后，该动作改由 `repair_opinions.query_opinions` 合并查询已存意见与存量备注/打回，旧字段保留，具体见文末“统一返修意见存储与查询”。
- `action=repair_impact`：按要改的图片返回确定重做、需人工判断、可沿用三类结果及理由、依赖影响和交接用作者信息。
- `action=repair_handoff`：有可寻址的原作者会话时返回对话、作者子会话、轮次和可直接发出的返修说明；没有时返回人工交接口径，不静默换人。
- `action=model_preview`：按素材编号返回模型预览清单与受权文件地址，不传二进制，错误码沿用模型素材的既有口径。

写入入口新增：

- `submit_image_requests`：批量提交图片需求，每项带需求编号和目标修订，可带去重请求号；返回新建任务、复用、跳过和延后及逐项原因，图片固定 ComfyUI。提交前按批次去重，同一需求重复选择只建一个任务。
- `replace_image_request`、`restore_image_request`、`change_image_positions`：替换图位、恢复旧图（简单直接切回，复杂先返回拟恢复版本、受影响任务和原因，等用户确认）、调整图位；均复用图片服务，旧图和历史保留。
- `submit_videos`：提交视频时保存引擎与参数。默认 Tela，可切 ComfyUI；`engine_params` 只允许 `seed` 整数；Tela 不支持二采，二采只能用 ComfyUI；提交来源固定记 `mcp`。引擎、参数、阶段随任务记录，之后改默认配置不影响已排队任务。既有的 `submit_generation` 和批量 `submit_generations` 走同一套引擎口径：单条与批量生成都在提交时带引擎、参数和来源，审核用途（只审核）不带。
- 六位短编号扩展：批量提交的每项需求编号和其他嵌套需求编号也在入口统一解析，历史长编号继续有效。
- 兼容回退：新增领域方法按 `pipeline_images`、`pipeline_materials`、`pipeline_runs` 的现有服务调用，缺少可选字段时按空值处理，不因字段缺失报错；领域模块导入失败的旧环境由既有入口保持原有行为。

约束：不在本文件内直接调用 ComfyUI、Tela 或任何生成进程；测试全部使用隔离测试库和桩入队，验证不产生真实生成任务和外部调用。尚未验证：真实宿主模型清单的获取能力取决于外部平台上报，平台侧不探测；真实引擎出片链路不在本次入口验证范围。

验证：`tests/test_drama_mcp_entries.py` 新增模型清单与范围说明、执行设置与授权、图片需求与依赖层级、循环引用、批量提交去重与修订冲突、返修意见与影响清单、恢复方式与作者交接、视频引擎参数保存与非法参数拒绝等用例；`tests/test_drama_mcp.py` 保持原有用例通过。

## 2026-11-12 增量（监控补齐：参数指纹、排队时间与关联标识）

对应[MCP调用监控补齐需求](../../../版本/v1.5/需求说明/MCP调用监控补齐/业务需求/MCP调用监控补齐需求.md)及[技术方案](../../../版本/v1.5/需求说明/MCP调用监控补齐/技术方案/MCP调用监控补齐方案.md)。只加观测，不改业务行为与工具 schema。

- 参数指纹：`_params_hash` 对请求参数按键排序后取 SHA-256 前 16 位，剔除 `rules_token`、`rule_tokens`、`token`、`idempotency_key` 及任意 `*_token` 键，使重试与重新读技能不会伪装成不同操作；序列化失败返回空。开始与完成事件都写 `params_hash`。
- 关联标识：`_scope_fields` 从顶层与嵌套载荷读取 `project_id`、`episode_id`、`segment_id`、`prompt_id`、`document_id`、`knowledge_id`，有哪个记哪个，不做数据库反查。
- 阶段归属：`_stage_of` 按动作映射表记“转分镜/写提示词/声音设计”；文档类动作按参数类型经 `DOC_TYPE_ALIASES` 与 `STAGE_BY_DOCUMENT` 转“写剧本/导演设计/转分镜”；技能与建议动作直接用参数里的 `stage`；无法判断留空。
- 桥内排队时间：四个路由改为读取内部请求头 `x-mcp-queue-wait-ms`（由 stdio 桥传入），`_call` 接受可选 `queue_wait_ms`，完成事件写 `queue_wait_ms`（含 0）；头缺失或非法时不写该字段。

验证：`tests/test_drama_mcp.py` 新增指纹稳定性（凭证不同指纹不变、参数不同指纹不同）、排队头读取与非法头留空、开始/完成均带关联标识与阶段、凭证不入日志的用例。

## 2026-11-11 增量（审核排队状态）

提示词审核提交后先返回 `status=queued` 和 `queue_position`，不再把尚未开始的审核显示成“审核中”；批量审核的未开始项计入 `queued`，批量等待同时覆盖排队中和审核中的项。阶段审核摘要同样带 `queued` 和 `queue_position`。矩阵部分通过时，审核结果额外返回 `partial`、`failed_calls`、`covered_calls` 和 `total_calls`，调用方可区分完全通过与部分通过。

## 2026-11-10 增量（上传参数一次报全与调用耗时日志）

对应[短剧MCP调用纠错与交付诊断需求](../../../版本/v1.5/需求说明/MCP调用优化/业务需求/短剧MCP调用纠错与交付诊断需求.md)及[技术方案](../../../版本/v1.5/需求说明/MCP调用优化/技术方案/短剧MCP调用纠错与交付诊断方案.md)。

- 上传预检：`upload_argument_issues` 在读取文件和写库前，对目标选择（`document_id`/`prompt_id`/`knowledge_id` 必须且只能一个）、文件路径（非空、无控制字符、`.md` 后缀、存在且为普通文件）、`expected_version`/`version` 与 `expected_revision`/`revision` 做无副作用检查，一次汇总全部问题。错误外层仍为 `INVALID_ARGUMENT`，`error.errors` 逐项给出 `field`、`reason` 和 `allowed_values`，顶层保留第一项的 `field`/`reason`；单项错误文案与原行为一致。依赖有效目标、文件内容或数据库现状的校验（版本冲突、分镜稿一致性、文件内容上限等）仍按原顺序在后续步骤执行，不提前下结论。
- 预检失败发生在正文保存、历史版本和审核之前，不产生写入或审核副作用。补齐参数后重新执行完整校验。
- 调用日志：`create_router` 新增可选 `diagnostics` 参数（可传对象或零参取值函数），`skill`、`query_drama`、`write_drama` 三个路由都经 `_call` 包装，写 `drama_mcp.call_started` 与 `drama_mcp.call_finished` 两类本地 JSONL 事件。字段仅含关联编号、工具、动作类别、开始/完成时间、总耗时、业务成功或错误码、响应字节数；写入动作另记保存结果、审核结果和审核编号，送审失败不会掩盖已保存。
- 审核等待：批量等待、单条审核提交、阶段审核等待在实际阻塞调用前后计时，经 `note_review_wait` 关联回原请求，仅在真实进入等待时写 `wait_ms`；未等待的调用不写该字段。等待计时覆盖提交到出结论的阻塞段，不推断模型思考时间。
- 日志经 `backend/diagnostics.py` 的白名单与轮转写入，调用事件不记录正文、完整请求响应、凭据、密钥、绝对路径或堆栈，不写 MySQL，不新增定时查询，也不输出到 MCP stdio 标准输出。内部错误的完整堆栈另按内部错误留痕口径写入控制日志，只用于本机定位。日志写入失败只提示本地日志异常，不改写业务结果。
- 验证：`tests/test_drama_mcp.py` 覆盖多项参数一次返回、重复目标、无写入副作用、补齐后上传成功、调用开始/完成关联、错误码与响应大小、等待字段只在实际等待时出现、日志不含正文和路径。

## v1.4 问题库增量（2026-11-09）

接入 [issues.py](issues.py.md) 的问题库，写入工具新增三个独立事务动作（问题库实例由 [main.py](../main.py.md) 注入，未启用时返回 `NOT_IMPLEMENTED`）：

- `issues_query`：按项目、集、阶段、类型、等级查询问题，默认只返回未关闭状态（open、submitted、reopened、uncertain），供修复方提交修改前知道要改什么；不返回合并请求明细。
- `issue_submit`：修复方声明已提交修改，只改状态为“已主张修改”，不关闭问题——关闭只能由回归确认裁决。
- `issue_merge_request`：修复方对疑似同一事实的问题提出合并申请（带上目标问题编号与理由），状态不变，等回归确认裁决；缺目标编号返回 `INVALID_ARGUMENT`。

MCP 不能关闭问题、不能裁决合并；裁决入口只在后台 REST `/api/drama/issues*`（由 issues.py 注册）。

## v1.5 增量（2026-11-11，阶段 1—5）

接入 [suggestions.py](suggestions.py.md) 的建议库，新增独立工具 `suggestion`（不由 `query_drama`/`write_drama` 承载，与“提交方式分开”一致）：`query` 按项目、集、阶段、状态、等级、目标对象与轮次过滤，返回按阶段和状态分组的建议、总数与放行统计；`respond` 由修改方采纳（adopt）或不采纳（reject，必须写理由）；`confirm` 由回归审核确认（confirmed）或退回修改（rejected）。建议库实例由 [main.py](../main.py.md) 注入，未启用时返回 `NOT_IMPLEMENTED`。建议与问题分开统计，`issues_query` 不会返回建议；P0 未确认时统计标记放行受阻。建议线提示词、建议回归与两轮矩阵已接入阶段审核；confirm 的调用方身份仍未做凭据校验，只记录 operator。

`skill` 提供 list、detail、versions。清单与 Harness 共用阶段、题材和启用状态筛选。详情、版本、子技能及组合快照过滤不可读条目。技能维护通过 admin 的 skill_upload 执行。

`write_drama` 的文档/提示词保存动作新增 `used_skills`：每项 `skill_id`、`group_iteration`、`revision`、`range`、`purpose`，保存后写入文档或提示词，供审核装配按采用清单取版本；旧客户端不传按未使用处理。2026-11-14 起保存时即校验 Skill 编号、启用状态、适用阶段和修订号，不合法返回 `INVALID_SKILL_REFERENCE`，不再静默丢弃或继续写入。`submit_stage_review` 支持 `line=rule|suggestion`，建议线不含写提示词，审核摘要返回 `suggestion_summary`、`matrix_ran`、`regression_only`、`released` 与两轮矩阵计数。矩阵最多两次，回归不通过不进入第二次矩阵，达上限后只跑回归。

## v1.3 生图增量（2026-11-08）

素材需求查询返回生图形式、负面提示词、基准提示词、候选图片预览和中文标签，支持按生图形式、缺生图形式、缺主参考过滤。新增写入动作 `submit_image_generations`（批量提交生图，逐条返回已提交和跳过原因）、`regenerate_image`（单条重跑）以及生图工作流档案的增删改查。确认入库复用 `apply_asset_request`，取消复用 `cancel_generation`。生图提示词不进入审核，MCP 不调用审核动作。

## 入口与输入输出

入口 `create_router(service, queue=None, reference=None)`，返回前缀为 `/api/drama-mcp` 的 `APIRouter`：

- `POST /api/drama-mcp/skill`
- `POST /api/drama-mcp/query`
- `POST /api/drama-mcp/write`
- `POST /api/drama-mcp/suggestion`

成功返回 `{ok:true,data:...}`；业务错误返回 `{isError:true,error:{code,message,retryable,...}}`，HTTP 仍为 200，便于 stdio 桥统一处理。错误按情况附带 `field`、`reason` 和 `allowed_values`，让调用方直接知道要改哪个入参和允许值。

入口参数由 `resolve_params` 统一解析短编号：`project_id`、`episode_id`、`document_id`、`script_document_id`、`director_document_id`、`storyboard_document_id`、`image_plan_document_id`、`source_document_id` 按对象类型解析，`asset_id`、`run_id`、`task_id`、`review_request_id`（审核交接）分别按素材、轮次、任务、交接解析，`document_ids`、`source_ids`、`source_document_ids` 数组逐项解析；查询资源和文档类写入动作的 `id` 按资源或动作推断对象类型。只替换编号值，原业务分支不变。

`prepare_workflow` 返回开工资料、核对过的规则与 `preview` 预览：`readonly`、`status`（ready/waiting）、实际起点与名称、集号、项目集数、采用稿（编号、修订、标题、类型）、写/审口径与 `dispatch_text`、自动接续链 `chain` 与 `auto_until`、`missing` 缺项；同一阶段判断结果另带请求阶段与实际阶段、意图、采用稿修订、已有放行版本、已有轮次摘要、阻塞原因、下一步和 `start_decision`。`write_granularity`、`review_granularity` 显式传入时覆盖配置默认。

`submit_stage_review` 传 `dry_run` 或 `check_only` 时只检查，返回 `dry_run`、`valid`、`received`、`check`（阶段、项目、集、目标编号、修订、状态、是否已交、缺项与原因）、`state`、`state_label`、`checked_now`、`stale_receipt`、`handoff`、可选的 `receipt` 和 `next_action`。已有回执也会按本次输入重新核对，不直接按旧回执返回通过：`state` 区分检查通过、已收稿、已放行、已写入项目；稿件修订已变化时不返回通过，并说明旧回执对应修订与当前修订。采用评审开工在导演工作流入口同样支持只检查，见“处理流程与依赖”。

`query` 支持 `scopes`、`context`、`prepare`、`list`、`detail`、`search`、`grep`、`tree`；当前实现的资源：`project`、`episode`、`document`、`document_revision`、`segment`、`prompt`、`prompt_revision`、`prompt_review`、`asset_request`、`role`、`asset`、`knowledge_item`、`knowledge_revision`、`workflow_profile`、`generation_queue`、`reference_task`、`reference_episode`、`reference_source`、`reference_doc`、`queue_job`、`edit_clip`、`workflow_status`、`required_credentials`。`workflow_status` 按项目返回原文、剧本、导演设计、分镜、提示词、素材与审核状态及下一步建议；`prepare` 开工，一次返回阶段凭证、必读规则全文、技能清单、文档索引、其他集同阶段文档编号和结构摘要；`required_credentials` 已停用，返回 `ACTION_DISABLED` 并指向开工。带 `project_id` 查询参考文档时只返回已绑定该项目的文档，详情访问未绑定文档返回 `NOT_BOUND`；分镜段和提示词的列表与详情过滤已删除记录。分镜列表按 `episode_id` 读一集，或只给 `project_id` 跨该项目全部集读取；提示词列表按 `segment_id`、`episode_id` 或 `project_id` 过滤。分镜摘要返回项目、集和顺序，提示词摘要返回项目、集、分镜段和顺序，避免跨项目结果无法判断归属。`context` 和 `tree` 必须带 `project_id`，缺失返回指向该字段的 `INVALID_ARGUMENT`。

素材列表默认过滤生成视频和没有一级分类的素材，可按 `filters.type`、`filters.cat1`、`filters.owner` 分类读取；素材详情额外返回 `file_url`、`preview_url` 和 `media`（大小、图片宽高或音频时长/采样率/声道），角色详情返回 `ref_assets`。知识条目的适用范围按题材分类返回分类名和适用标签（通用/分类/待迁移确认），不再把项目名称当作规则范围；带 `project_id` 查询规则时只返回该项目分类可用的规则，分类规则详情缺少项目返回 `PROJECT_REQUIRED`，不适用返回 `RULE_NOT_APPLICABLE`。知识条目详情按条目的读取方式返回正文：强制全文返回整篇；摘要只返回前 300 字并标记 `body_truncated`/`body_length`；按章节读取先返回章节目录，调用方再用 `chapter` 读取指定章节。`knowledge_revision` 可列出版本摘要或读取指定历史版本，同样校验项目分类。

读取普通规则详情只返回正文、作用域和启停状态，不签发凭证；本阶段必读规则由开工一次返回全文。`restore_knowledge_revision` 恢复知识条目正文不校验阶段凭证。

`grep` 按行搜索正文，返回命中行号和原文；支持 `keywords`/`q`、`mode=all|any`、`regex`、`case_sensitive`、`context_lines`、`limit`/`offset`，并可用 `resources`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`status`、`type`、`kind`、`archived`、`owner`、`cat1`、`cat2`、`tasks`、`title_contains` 混用筛选。默认资源包括项目、集、文档、分镜、提示词、角色、素材和知识条目；可显式加入 `document_revision` 和 `reference_episode`，后者返回字幕时间轴命中行。未显式指定 `status=deleted` 时跳过已删除的分镜段、提示词和知识条目。

`write` 当前实现：项目、集、文档、分镜、提示词、角色、素材、知识条目、素材需求、参考总结、工作流档案和运行模式，包含 `set_prompt_slots`、`save_prompt_version`、`restore_prompt_revision`、`delete_prompt`、`delete_prompt_videos`（只删除提示词已生成的视频并保留提示词）、`delete_segment`、`delete_knowledge_item`、`edit_knowledge_item`、`restore_knowledge_revision`、`edit_role`、`edit_asset`、`create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`、`unbind_knowledge_item`、`set_run_mode`、`upload_document`、`sync_storyboard`、`link_asset_request`。需要在独立事务执行的动作走 `managed`：`submit_generation`、`generate_prompt`、`submit_prompt_review`、`submit_prompt_reviews`、`submit_generations`、`second_pass`、`cancel_generation`、`pause_generation`、`export_episode`、`fetch_reference`、`compile_workflow`、`validate_workflow`、`submit_stage_review`。单条和批量生成都先交给审核服务；批量二采仍不写进工具描述。

编辑、保存、归档或恢复文档时，`id` 可直接代替 `document_id`，方便调用方直接使用查询结果里的编号；两者都没有时返回 `INVALID_ARGUMENT`，错误字段指向 `document_id`，不再报对象不存在。`sync_storyboard` 同样支持 `id`，只接受分镜稿，要求 `content`、`version` 和 `revision`，整篇替换正文并把文档快照对齐当前分镜段；传入 `segment_snapshot` 时先核对，不一致返回 `STORYBOARD_SYNC_CONFLICT`，返回摘要附带对齐段数和快照是否变化。

分镜顺序动作：`reorder_segments` 按 `ordered_ids` 全量重排，缺少、重复、跨集或已删除编号返回 `VALIDATION_FAILED`，并带 `missing`、`duplicated`、`foreign`；`move_segment` 按 `to_index` 单段移动；`create_segment` 支持 `position={after|before|index}`，缺省末尾。`order` 是唯一顺序来源，`no` 由它派生并同步为 1..n：插入、重排、移动和删除后统一重编，重排和移动返回 `order_changed` 与 `no_changed`；单独传 `no` 定位或修改会返回 `INVALID_ARGUMENT`。查询分镜列表返回 `order`，默认按 `order`，可用 `sort=no` 校对旧段号；删除分镜段会把剩余顺序压缩成连续值并返回 `renumbered`。分镜稿快照按 `order` 生成，冲突时返回第一处不一致的位置和字段；`upload_document` 上传分镜稿时改为返回 `STORYBOARD_SYNC_CONFLICT`，带 `current_revision`、`original_segment_count`、`current_segment_count`、`submitted_segment_count`、`first_mismatch`（kind、index、position、segment_no、fields、expected、actual，长度不一致时另带两边的段数）、`current_segments` 和 `full_list` 完整清单入口；错误可重试，不强制覆盖。

批量新建只建结构，不校验阶段凭证；`create_segments` 的每项可带 `duration`、`intro`、`storyboard`、`dialogue`、`refs`、`position`；`create_prompts` 的每项可带 `pid`、`intro`、`prompt`、`refs`、`slots`，槽位素材自动补进引用。`delete_segment` 带 `force` 时软删除该段全部提示词、解除素材需求和时间线关联，再软删除分镜段；生成的视频素材和对象存储文件不删。不带 `force` 且仍有提示词或视频时返回 `REFERENCED`。

`submit_generation` / `generate_prompt` 和 `submit_prompt_review` 接受单条提示词；批量用 `submit_generations` / `submit_prompt_reviews`，顶层 `prompt_ids` 优先，未传时用 `segment_ids` 取各段当前选中提示词，一次最多 100 条。批量逐条调用同一 `PromptReviewService` 审核队列，由多个审核线程并行处理不同提示词（并发条数由 `models.llm.review_concurrency` 控制，默认 10），默认 `wait=false` 立即返回 `count`、`queued`、`reviewing`、`passed`、`failed`、`skipped`、`error` 和 `items`；`wait=true` 时整批共用 `wait_seconds` 预算依次等待。单条失败、编号不存在、分镜段没有选中提示词或已有视频只记入对应项，不影响整批。调用先交给审核服务做“最后检查”；需要审核时立即返回审核中编号，审核通过后自动入队，不通过返回原因；同一内容复用结果，同一提示词累计审核两次，第三次不同内容跳过审核。`query_drama` 的 `prompt_review` 资源按 `prompt_id` 列出审核历史，或按 `review_id` 读取单条；提示词摘要和详情带 `review` 状态、次数和原因。

`upload_document` 按 `file_path` 只读本机 `.md` 或 `.txt`，整篇替换 `document_id`、`prompt_id` 或 `knowledge_id` 指向的正文，替换前内容写入历史版本。文件限制 1MB、解码后正文 200000 字；只接受 `.md` 或 `.txt`，拒绝空文件和二进制控制字符；按 BOM、UTF-8、GB18030 顺序自动解码，换行统一为 LF。必须带 `expected_version` 和 `expected_revision`；`dry_run` 只校验文件、版本、分镜稿段落清单和正式稿结构。上传分镜稿时随正文提交 `storyboard_segments`（每项 `no`、`order`、`duration` 整数），与当前分镜段不一致返回上述冲突详情；一致时在同一保存事务内重读段落清单，仍一致才同时保存正文和清单，并返回 `storyboard_segments`（提交段数、保存段数、当前段清单）。建段、改段、删除和重排成功后返回 `storyboard_check`，列出受影响分镜稿、原段数、当前段数、首处差异和完整清单入口，标记分镜稿需要重新核对。正式稿（工作流产出的文档，或显式声明 `final`、`confirm_replace`、`change_reason`）整篇替换时先做完整性检查：缺必交章节或场段/单元编号返回 `DELIVERY_INCOMPLETE`；删除原稿场段/单元或大幅缩短又没说明修改范围时返回可重试的 `DELIVERY_DIFF_CONFIRM` 和差异清单，说明 `change_reason` 或确认后才写入。写入成功时返回 `delivery_integrity`（必交章节、单元数、关联资料、修改方式、差异与说明）和 `delivery_record` 留痕编号，并记录原文校验值、前后修订、原因和操作者；正文与原稿完全相同时返回 `unchanged=true` 和 `confirmed_revision`，不生成重复修订。知识条目按是否规则、是否带 `segments` 区分规则、参考总结和原始字幕；字幕正文变化时同步时间轴。返回只给摘要（编号、资源类型、修订号、版本、历史版本号、字数、行数、内容哈希、编码、字节数），不回传正文或历史正文。

`create_asset_request` 可传 `segment_id` 挂到分镜段，也可只传 `project_id` 建项目级需求；必填 `slot`、`type`、`cat1`、`need`、`desc`，`name` 不传时用 `need`，`owner` 按素材类型填角色名；非声音素材必须填 `gen_prompt`，声音可选。写剧本、导演设计、转分镜可先登记需求，`slot` 可暂不填；写提示词时可传 `segment_id`、`prompt_ids` 和 `slot` 新建需求并直接挂到目标提示词，也可用 `link_asset_request` 把未响应需求链接到 `prompt_id` 并指定 `slot`。创建时会同时生成一条无文件的占位素材，响应后转为正式素材或合并到已有素材。`slot` 用 `Picture 1`～`4` / `Audio 1`～`9` 或 `ref_image_N` / `ref_audio_N`，非法值返回 `INVALID_ARGUMENT` 并提示允许范围；`update_asset_request` 可改说明、生成提示词、分类、所属和槽位并同步占位素材。`query_drama` 的 `asset_request` 支持按项目、分镜段、`status`、`slot`、`type`、`owner` 过滤，`summary=true` 返回汇总；`delete_asset_request` 硬删除需求和未响应的占位素材，已响应素材保留。`edit_role` 支持 `ref_images` 等角色字段，`edit_prompt` 支持 `refs` 和 `slots` 槽位回写。`create_segments` / `create_prompts` 支持 `segments` / `prompts` 数组批量新建，`replace_asset_file` 按本机文件路径替换素材文件且保留素材编号和引用。链接未响应需求会把占位素材写入槽位并返回 `ASSET_WITHOUT_FILE` 提示；已响应、已取消或已删除的需求不能再次链接。

新建或修改提示词、设置槽位后，会检查引用和槽位里的素材是否已有文件；素材仍是占位状态或没有文件时，结果附带 `warnings`（`ASSET_WITHOUT_FILE`，含 `asset_id`、`field`、`reason`），写入不中断。分镜段时长校验由服务层完成，失败时错误带 `field=duration`；台词不再做剧本字面硬校验，由转分镜阶段审核核对。

写剧本、转分镜、写提示词三类新增和修改动作在原有技能凭证之外，还要求提交该任务全部“创作前必读”规则的 `rule_tokens`。任务规则按项目题材分类、`tasks` 和 `timing` 匹配；技能类型、“按需参考”和其他任务规则不参与。缺规则凭证返回 `RULES_NOT_READ` 并列出缺少的规则标题；规则修订号或适用分类变化后旧凭证失效。删除分镜段和提示词不需要规则凭证。技能凭证绑定读取时的项目，写入其他项目时返回 `RULES_SCOPE_MISMATCH`，不能靠猜测技能编号或旧绑定绕过分类。

文档写操作只返回成功摘要：编号、类型、标题、修订号、版本、内容哈希、字数、行数、变更行号，不回传整篇正文。保存版本后按“文档编号 + 正文哈希”计算内容密钥，命中“交付前检查”规则时附带检查文档：新内容第一次返回检查全文，同一内容再次保存只提示按之前文档检查，同一文档 30 分钟内提醒满 3 次后不再提醒。

## 处理流程与依赖

- `DramaMcp` 包装 `DramaService`；普通读写走 `service.db.transaction()`，生成、导出、参考抓取和工作流编译走 `managed` 独立事务。
- `skill` 从规则库筛选 `type=skill` 的未删除知识条目，按项目题材分类过滤后按 `skill_id` 返回主体和子文件；主体取条目正文，子文件取条目里的 `files`。读取技能只返回内容，不签发凭证。分类技能不带项目返回 `PROJECT_REQUIRED`，不适用返回 `RULE_NOT_APPLICABLE`。新建和修改技能条目时可通过 `files` 一并维护附属文件，保存前由服务层校验；技能读取不依赖后端文件目录。
- 开工动作 `prepare` 按项目、用途、阶段一次性返回阶段凭证、本阶段必读规则全文与阅读口径、适用技能清单、本集与项目全局文档索引（带序号、版本号、修订号和本阶段目标标记）、可参考清单、新增用途可补写的集、其他集同阶段文档编号、结构摘要和标准工作流步骤（每一步的工具、动作、参数）。文档索引按集内在前、项目全局在后排列，同类按剧本、导演设计、分镜稿顺序。凭证绑定项目、用途、阶段；修改用途另绑集，有效期 12 小时，落库保存，后台重启后仍可用；同一用途、同一项目、同一集与阶段重复开工复用同一凭证，文档清单变化时更新凭证里保存的文档编号。
- 上传四阶段正文和提交阶段审核时，请求顶层必须携带 `credential`；缺失、过期分别返回 `STAGE_CREDENTIAL_REQUIRED`、`STAGE_CREDENTIAL_EXPIRED`，项目或（修改用途的）集与阶段不匹配返回 `STAGE_CREDENTIAL_MISMATCH`。新增用途只认“写剧本 + 某一集的集内文档”，且该集还没有导演设计稿时放行，否则返回 `STAGE_CREDENTIAL_MISMATCH` 并提示改用修改用途。建空壳、建分镜段、建提示词、保存版本、查询和读取不校验凭证。
- 上传前执行阅读门槛：本阶段全部「创作前必读」规则必须覆盖全文，项目里勾了必读且适用当前阶段的文档至少读过一行，否则返回 `READING_REQUIRED`，逐项列出资料编号、标题、已读行数、总行数和读法；开工返回的 `required_reading` 写明这条口径与每份规则的行数。
- 读取记录：带 `creation_task_id` 按创作任务记账，不带任务但带 `project_id` 时按项目记账；开工前后读的技能与文档都会进入本项目可参考清单，按摘要或按章节读取只记实际返回的行。
- 上传正文时 `used_documents` 支持可参考清单序号、资料编号，或带 `note` 的对象（借鉴说明）；序号先按可参考清单解释，再按凭证保存的文档清单兜底，两者都去掉目标稿本身；字段缺省且存在可参考文档时返回 `REFERENCE_DECLARATION_REQUIRED` 并带可选项，显式空数组表示没有借鉴。
- 删除分镜段、提示词和生成视频支持批量：`delete_segments` 读 `segment_ids`，`delete_prompts` 读 `prompt_ids`，`delete_prompt_videos` 同时支持单条 `prompt_id` 和数组 `prompt_ids`。一次最多 100 个编号，重复编号去重，`force` 整批生效；逐条执行，单条失败不影响其他项，返回成功、跳过（如提示词没有生成视频）和失败清单。批量删除不校验凭证；本轮批量能力只新增在删除上，已有批量新建保留，单条修改仍逐条处理。
- 提交生成和校验工作流时，传 `prompt_id` 即可由提示词归属反推 `segment_id`；两者同时传但不属于同一分镜段时返回 `INVALID_ARGUMENT`，只传分镜段时使用该段当前选中提示词。
- 保存文档版本后读取“交付前检查”规则，用 `drama_delivery_check` 实体按文档记录内容密钥、提醒次数和 30 分钟窗口；新内容首次返回检查全文，同内容只提示，满 3 次后抑制。
- 查询列表只返回摘要；详情返回当前正文、版本数量和引用。知识条目的历史版本正文不随普通详情返回，统一走 `knowledge_revision` 资源读取，避免长规则的历史内容撑大上下文。已删除的分镜段和提示词不返回。
- `upload_document` 先读文件和校验版本，再替换正文并生成历史版本；文件、格式或版本校验失败时不写库。历史版本保存正文快照，不保存文件路径，原文件后续改动或删除不影响已保存内容。
- 四个阶段（剧本、导演设计、分镜稿、提示词）的正文只接受整篇上传覆盖。`create_document` 与 `create_prompt`/`create_prompts` 只登记空壳，带正文分别返回 `UPLOAD_REQUIRED`；`edit_document`（限这三类文档）、`sync_storyboard`、`restore_document_revision`、`edit_prompt`、`restore_prompt_revision` 返回 `ACTION_DISABLED` 并提示改用上传。非四阶段文档（如设定、交接）仍可局部编辑；知识条目行级编辑不受影响。
- `edit_reference_summary` 和 `edit_reference_episode` 复用参考库的编辑函数，统一追加历史版本并同步字幕时间轴。
- 参考来源按参考文档的来源字段聚合；总结文档按是否有来源引用或总结类型区分；剪辑映射返回平台时间线的采用状态，不包含外部软件状态。
- 写入失败统一转成 `DramaError` 错误码，不返回堆栈或路径；错误对象按情况带上字段、原因和允许值。
- 内部错误对外仍只返回脱敏的 `INTERNAL_ERROR`。完整异常与堆栈除写服务日志（logger `woai_live.drama_mcp`）外，还经本机控制日志追加一条 `drama_mcp.internal_error` 事件，堆栈末尾两段供按调用时间定位；该事件只落本机控制日志，不写数据库、不回给调用方、不写 MCP stdio 标准输出。`create_router` 收到诊断服务时登记这个写入出口，没有诊断服务时只保留服务日志。
- 六位短编号在入口先解析：查询和普通写入在已有事务里直接调用 `resolve_params`；需要独立事务的写入动作、建议工具和导演工作流入口先用 `_has_short_code` 判断参数里是否真有短编号，只有存在时才开只读事务调用 `resolve_params`，避免每次调用多开一次只读事务。导演工作流入口的解析对只检查请求同样生效；`review_request_id` 解析为审核交接的内部编号。
- 开工预览与插件派工共用配置口径：`get_workflow` 直接返回内存中的工作流定义；`prepare_workflow` 解析参数后定位开工方式与起点，按同一配置核对规则、计算写作和审核口径与自动接续链，再拼只读预览。预览按导演工作流轮次侧的统一阶段判断改写起点：本集物理世界已放行而调用方只传导演稿时，起点、采用稿和链条改为转分镜口径并标记需要指定阶段；本集未放行时保持世界整理起点。预览不创建轮次、不登记审核交接、不修改项目或文档状态；缺资料时 `status=waiting` 并列出缺项、阻塞原因和下一步。
- 阶段审核只检查与正式提交共用校验：`submit_stage_review` 在 `managed` 中先解析参数，`dry_run`/`check_only` 为真时进入 `check_stage_review`，用阶段审核服务的只读交接检查核对目标、采用版本和范围，再按同一阶段的审核交接判断状态：有回执时返回 `state=received`、`checked_now=true` 和回执；回执对应修订与当前修订不同时返回 `valid=false`、`stale_receipt=true` 并说明两版修订，不按旧回执放行；对应轮次已放行或已写入项目时分别返回 `released`、`written`，`checked_now=false` 并说明不能继续检查。返回里 `checked_now` 明确本次是否真的重新检查过。只检查不登记交接、不签发回执、不占审核次数、不推进。正式提交前复核已有回执：内容与当前修订不同返回可重试的 `CONFLICT`，带已有回执编号、原修订和当前修订，原回执不变。
- 采用评审只检查：`check_adopted_review` 校验审核交接已登记、原作者子会话与主对话分开、采用稿修订与交接一致、审核规则可用；交接已开工时返回原轮次与状态并提示继续原轮次，不建轮次、不写项目。
- 导演工作流交稿前的只检查保持端点 `/api/drama-mcp/director-run/{run_id}/check` 和请求形状不变，改由本入口做判定：即使任务已收稿，也先按同一检查器复核本次正文，再与已收内容指纹比较；一致时返回 `state=received` 并沿用原回执，不一致时返回 `valid=false`、`stale_receipt=true` 和 `ALREADY_RECEIVED` 冲突说明，不覆盖已受理版本。轮次已放行或已写入项目时返回 `released`/`written` 且不再检查；轮次暂停或废弃时说明恢复原轮次后再检查。实现上只读取导演工作流路由处理函数绑定的动作名和轮次编号，不修改工作流服务文件；独立路由测试未挂导演工作流服务时回退到原检查路径，业务主链路始终走新判定。

## 约束、异常与日志

- 阶段凭证存为 `drama_stage_credential` 实体，后台重启后仍可查询；有效期 12 小时。凭证缺少 `purpose` 的旧数据按修改用途解释。技能读取和规则详情不再签发凭证。
- 不缓存查询结果。
- 短编号错误分三类：符合六位形状但含易混字符（`0`、`O`、`1`、`I`）返回 `INVALID_ARGUMENT`，带字段、原因和允许格式；格式合法但未登记或已失效返回 `NOT_FOUND`；编号对象类型或所属范围与入参不符返回 `SCOPE_MISMATCH`。错误只说明编号与指定对象不匹配，不返回对象详情，不泄露无权内容；错误字段指向实际入参。
- 只检查不落盘：`dry_run`/`check_only` 的检查不登记审核交接、不签发回执、不占审核次数、不写项目、不改轮次；检查通过后正式提交仍会重新核对身份、采用版本和范围。
- 解析只做“收到即解析”：入口只为已登记编号做查找，不为存量对象分配新编号。顶层参数和明确对象类型的批量列表先解析；`used_documents` 每项（含 `{id, note}` 写法）按文档解析、生图请求编号 `request_id`/`request_ids` 按素材需求解析、知识中心批量读取项内的资料编号按文档解析。绑定对象类型不明确时不猜测，也不把六位写法当长编号继续写入，直接报编号与指定对象不匹配。
- 除 `upload_document` 只读本机 `.md` 或 `.txt` 外，不接收文件上传；图片、音频和视频仍由页面或本机导入。上传不写文件、不复制、不遍历目录，路径只支持单个 `.md` 或 `.txt`。
- 审计和幂等键尚未接入，留待后续阶段。

## 创作任务改派与代交

dispatch_binding 查询带回当前 sequence，claim_director_task 将改派参数转给同一轮次服务。预检和正式收稿核对最新派工绑定。admin 的 restore_scheduler 单独校验管理员口令，以项目、轮次、目标调度会话和原因恢复调度权，保留原任务和状态。隔离测试覆盖拒绝错误口令和重复恢复。 真实 DSH 会话删除后的接手尚未联调。

## 验证与限制

`tests/test_drama_mcp.py` 覆盖规则库技能清单与详情、MCP 新建和编辑 skill 条目、重复技能编号拒绝、交付前检查首次全文/同内容提示/三次上限、写操作只回成功摘要、项目/集/文档创建、无凭证拒绝、建壳后整篇上传正文、保存历史版本、提示词槽位与版本、提示词和分镜段删除、删除免规则凭证、批量删除分镜段/提示词/生成视频及部分失败与跳过、知识条目版本与删除、知识读取方式分流、素材目录过滤、参考来源/总结/队列/剪辑查询、工具描述与处理分支一致性、素材需求绑定与应用、列表查询和搜索，以及整篇 `.md`/`.txt` 上传：文档/提示词/规则/参考总结/字幕替换与历史版本、CRLF 归一、GB18030 自动转码、其他后缀、空文件、超限和版本冲突拒绝、`dry_run` 不落库、停用动作返回 `ACTION_DISABLED`；`tests/test_drama_runtime.py` 覆盖队列查询、提交生成和取消；`tests/test_drama_api_full.py` 覆盖全部 MCP 路由、工作流档案写读、运行模式、批量生成动作和参考文档项目隔离；`tests/test_mcp_grep.py` 覆盖短剧文档和提示词按行搜索、类型/项目/资源筛选和 all/any 多关键词；`tests/test_stage_credential.py` 覆盖开工返回七块内容、阶段凭证签发与项目/集/阶段不匹配、参考文档序号还原与越界、空声明提示、读取不签发凭证；`tests/test_drama_mcp_entries.py` 覆盖六位短编号在查询、原文读取、流程状态、开工准备和写入入口的解析与三类错误、开工只读预览不改业务状态且不建轮次、阶段审核与采用评审只检查不落盘以及正式提交行为不变、内部错误对外脱敏且完整堆栈写入控制日志；`tests/test_drama_delivery_guard.py` 覆盖已有回执仍重新只检查与旧回执失效、放行和写入项目状态、分镜段落清单不一致的冲突详情与一致保存、并发改段重新提示、正式稿缺结构退回与删改差异确认、原文与修订留痕、嵌套六位编号解析与未登记编号拒绝。

尚未实现：真实二采、片段替换和外部剪辑工程写入；幂等与审计尚未接入。短编号已接入顶层参数、批量列表和明确对象类型的嵌套引用；真实数据库与真实 Harness 联调尚未验证，只读动作不为存量对象补号。

## v1.2 增量（2026-11-04）

查询新增原文列表/详情/版本、按版本范围读取、改编进度、来源引用、创作任务与读取记录、审核资料包预览、阶段审核、声音方案与版本；读取成功时若携带 `creation_task_id`，自动记录实际返回区间与版本，grep 只记录命中行。写入新增原文导入/追加、来源登记、任务开始/恢复/结束、附加材料、审核准备/提交和声音方案片段操作；`submit_stage_review` 走独立事务并在提交后入队。`skill` 详情也支持携带创作任务记录读取。相关说明见 `source.py`、`stage_review.py`、`sound.py`，专项测试覆盖读取记账和声音写入。

规则按题材分类适用后，`skill`、`query_drama` 的规则列表/详情/历史/grep 和 `write_drama` 的凭证校验统一改用 `rules.py` 的适用范围判断，不再依赖 `drama_binding` 绕过。`skill` 增加 `project_id`；`query_drama` 增加 `category` 筛选条件和 `category_catalog` 资源；`write_drama` 的知识条目写入支持 `scope_mode` 和 `categories`。分类规则缺少项目返回 `PROJECT_REQUIRED`，不适用返回 `RULE_NOT_APPLICABLE`，技能凭证跨项目使用返回 `RULES_SCOPE_MISMATCH`。

规则详情同时返回正文分段解析：完整字母段、全局说明段、分段状态、异常、标记哈希和重新校准提醒。分段只按正文标记计算，调用方不需要另查接口；整篇上传或行级编辑后标记缺失、重复、嵌套或不平衡时，返回结果带 `segments_stale` 和 `requires_recalibration`。

## 2026-11-08 增量（声音生成）

`write_drama` 新增 `generate_sound_prompt`、`submit_sound_generation`、`submit_sound_generations`、`apply_sound_candidate`、`cancel_sound_generation`：可只让平台把简短需求转成音频提示词，也可直接提交单条或批量声音任务；取消可按任务编号或片段编号定位。查询 `sound_plan` 返回片段的生成状态、候选音频、已采用音频和平台生成的提示词；`audio_workflow` 资源返回工作流及系统提示词。声音片段的 `start_ms`、`end_ms`、`duration_ms`、`anchor`、`end_anchor` 与 `clip` 对象展开由 `sound.py` 和 `mcp_stdio.py` 共同保证。

## 2026-11-07 增量（单独提交审核）

`write_drama` 新增 `submit_prompt_review` 动作：独立事务由审核服务处理，只审核不生成。走与 `submit_generation` 相同的提示词定位（`prompt_id` 可反推分镜段，`segment_id` 补全）和 `wait`/`wait_seconds` 等待参数；通过、不通过、审核中复用已有结果时不入队生成。动作加入独立事务清单，`write()` 内同名动作仍按未实现拒绝占位。提示词审核状态展示（未审核/审核中/第几轮/通过与否）沿用提示词摘要与详情的 `review` 摘要，代理提示词列表标签补齐。

## 2026-11-07 增量（素材图片编号与依赖）

`create_asset_request` 增加图片编号与依赖字段及 requests 批量；`update_asset_request` 同步接受。素材 `asset` 列表摘要补 `image_no`/`depends_on`，详情经 dump 自动带出；`asset_request` 列表与详情由服务层 dump 带出。校验语义与素材同步详见 `service.py.md` 的同日增量。

2026-11-07 补充：`submit_stage_review` 动作与 `submit_generation`/`submit_prompt_review` 一致，`wait` 默认 true、`wait_seconds`（默认 900、上限 1800）：入队后阻塞到审核出最终结果（passed/failed/bypass/error）或超时再返回；不传 `wait` 也阻塞，只有显式传 `wait: false` 才立即返回排队状态。等待由审核服务的事件唤醒实现，不轮询数据库。网页 REST `/stage-reviews/submit` 保持显式 opt-in（不传不阻塞），避免后台页面提交被长时间挂住。审核接口报错记 error、不消耗次数；同一内容再提交可重试，`submit_generation` 传 `allow_error=true` 可按调用方决定直接生成。

2026-11-07 补充（等待窗口对齐）：`submit_prompt_review` 与 `submit_generation`/`generate_prompt` 的 MCP 提交路径在调用方未传 `wait_seconds` 时按 900 秒默认等待（等待上限由 `review.py` 的 600 秒放宽到 1800 秒），`wait` 默认仍为 true；超时才返回审核中并带 `wait_timed_out`。旧 `write()` 分发里的 `submit_stage_review` 分支已删除（该动作固定走 `managed()` 独立事务路径，原分支不可达且缺少入队）。

## 2026-11-07 增量（工具体验与批量提交）

- 分镜段 `order` 作为唯一顺序，`no` 由顺序派生并在插入、重排、移动、删除后统一重编；`reorder_segments` / `move_segment` 返回 `no_changed`，单独修改 `no` 被拒绝并提示改用顺序动作。
- 分镜稿快照按 `order` 生成；`save_document`、`upload_document`、`sync_storyboard` 的 `STORYBOARD_SYNC_CONFLICT` 只返回第一处 `mismatch`（index、期望值、实际值），不再附带整份双快照。
- `upload_document` 上限提升到 1MB / 200000 字，超限仍返回 `PAYLOAD_TOO_LARGE`。
- 新增 `submit_prompt_reviews`（只审不生成）和 `submit_generations`（生成）批量动作，按 `prompt_ids` 或 `segment_ids` 逐条提交，默认不等待，返回逐项结果和状态汇总；单条失败不阻断整批。
- 素材 `type`、`cat1` 的错误响应补 `allowed_values`，工具说明同步列出允许值。

## 2026-11-08 增量（内部错误留痕与规则列表过滤）

- `/query`、`/write` 和独立事务动作的内部异常不再静默：服务端把异常与完整堆栈写入本地日志（logger `woai_live.drama_mcp`），返回给调用方仍是脱敏的 `INTERNAL_ERROR`，不返回堆栈或路径。此前只返回通用内部错误，无法定位审核提交故障。
- 知识条目列表补齐过滤：`kind`、`type`、`status`、`title_contains` 以及 `keywords`/`q`（可配 `mode`、`regex`、`case_sensitive`，匹配标题与正文）均生效，不再恒返回全量；`filters` 对象内的同名字段同样可用。
- 四阶段内容的写入不再默认触发阶段审核：新建带正文、保存版本、同步分镜稿、整篇上传文档或提示词省略 `review` 时只保存，返回 `stage_review.skipped` 说明；传 `review=true` 才提交对应阶段（写剧本、导演设计、转分镜、写提示词），也可改用 `submit_stage_review` 显式提交。提交后按 `wait`/`wait_seconds` 决定是否挂起等待结论，完成后把 `stage_review`（编号、状态、问题项、原因、是否复用、是否等待超时）附加在写入结果里。审核未配置、缺少上游或已有审核进行中时只在 `stage_review.error` 中说明，不回滚已保存的正文。


## 2026-11-16 增量（审核线按最后检查规则决定是否提交）

- 自动审核固定尝试规则线和建议线，不再按阶段写死；每条线由阶段审核服务判断本阶段本线是否存在最后检查规则。没有时该线返回 `status=skipped`，不调用模型、不创建审核记录，并照常在写入结果中返回该线摘要。
- 写提示词不再固定只提交规则线；当前只有规则线最后检查，因此实际仍只跑规则线，未来补充建议线最后检查后按同一条件触发。

## 2026-11-14 增量（自动审核同时唤起两线）

- 新建带正文、保存版本、同步分镜稿、整篇上传文档或提示词时默认只保存；显式传 `review=true` 提交时，写剧本、导演设计、转分镜同时提交规则线与建议线，写提示词只提交规则线。
- 两条线先入队再等待结论，保持并发；写入结果分别返回 `stage_review`（规则线）和 `stage_review_suggestion`（建议线），单线失败只在对应字段报错，不回滚已保存正文。
- 页面阶段审核弹窗增加审核线预览，提交时对三个阶段同时提交两线，对写提示词只提交规则线。

## 2026-11-14 增量（默认及时返回与四阶段正文只收上传）

- 阶段审核、自动审核、单独提示词审核和提交生成在调用方未传 `wait` 时改为只入队并立即返回 `queued`/`reviewing` 与审核编号；显式传 `wait=true` 才挂起等待结论。批量接口原本默认 `wait=false`，保持一致。
- 四个阶段正文入口收敛为 `upload_document`：支持 `.md` 和 `.txt`，仍要求版本号和修订号防覆盖；新建只建空壳，带正文返回 `UPLOAD_REQUIRED`。`edit_document`（限三类阶段文档）、`sync_storyboard`、`restore_document_revision`、`edit_prompt`、`restore_prompt_revision` 停用，返回 `ACTION_DISABLED`。阶段凭证门控落在整篇上传正文和提交阶段审核上。
- `tests/test_drama_mcp.py` 已同步改为“建壳 + 上传正文”的写法，并断言停用动作返回 `ACTION_DISABLED`、`.txt` 可上传。

## 2026-11-14 增量（全文查找支持原文）

- `grep` 的资源清单新增 `source_document`，默认不扫描，只有调用方显式指定时才查原文，避免现有检索变慢。
- 新增参数：`source_ids`（也可用 `document_ids`/`source_document_ids`，支持单个编号或数组）、`line_start`/`line_end`（1 基闭区间，必须成对）、`episode`（也接受 `episode_no`）、`title_contains`。关键词、任一/全部模式、上限与分页沿用原有规则。
- 原文命中并入统一 `hits`，带文件编号、标题、版本、覆盖集范围与章节；顶层新增 `source_search` 汇总：命中总数、未登记集范围的文件数、指定但未找到的文件、是否截断、空结果原因。
- 空结果原因区分“项目无原文、文件不存在、未登记集范围、扫描后无命中”，不再返回无法解释的空列表。跨项目隔离由项目编号强制保证。
- `tests/test_mcp_grep.py` 新增 `test_drama_grep_source_documents_lines_episodes_and_empty_reasons` 覆盖上述路径。

## 2026-11-15 增量（建议可见性与批量响应）

对应[审核建议可见性与批量响应需求](../../../后续规划/审核建议可见性与批量响应/审核建议可见性与批量响应需求.md)：

- 自动阶段审核返回的规则线与建议线摘要都带 `suggestions`、`open_suggestions`、`suggestion_summary`。建议线在排队返回时即可看到未确认建议清单，完成后还能看到本轮新建议的完整正文与位置；脚本不需要再调一次建议查询才知道要响应什么。规则线对应字段为空列表或空对象。
- `suggestion` 工具新增 `batch_respond` 动作：`responses` 数组每项传 `code`、`decision`、`note`（可带 `change_note`），一次最多 100 条，编号不得重复；逐条返回 `updated`、`skipped`、`failed` 和原因，拒绝仍必须写理由，已进入终态的建议跳过，单条失败不影响其他条目。单条 `respond` 行为不变。
- `write_drama` 新增 `issue_batch_submit` 动作：`issue_items` 数组每项传 `issue_id`（或 `id`）和可选 `note`，一次最多 100 条，编号不得重复；逐条返回结果，已关闭或已合并的问题跳过，单条失败不影响其他条目。语义仍是声明已修改，关闭由回归确认裁决。单条 `issue_submit` 行为不变。
- 验证：`tests/test_drama_dual_line.py` 覆盖排队与完成结果的建议条目；`tests/test_drama_suggestions.py` 覆盖批量响应；`tests/test_drama_issues.py` 覆盖批量声明修改。

## v1.6 增量（文档归属读写，2026-11-18）

依据 [文档归属技术方案](../../../版本/v1.6/审核流程可配置/文档归属/技术方案/文档归属技术方案.md)。

- `document_summary` 增加 `scope` 与 `scope_label`（归一化后：显式 `scope` 优先，缺失按项目全局）。
- `query_drama` 的 `document` 列表支持 `scope=all|episode|project` 过滤；与 `episode_id` 同传时先按集收窄再按归属过滤；不传保持原有范围。`document` 详情返回归一化 `scope`；`context` 的文档摘要随 `document_summary` 带归属；`workflow_status` 新增 `project_documents` 区，列出项目全局、未归档文档；2026-11-20 起 `workflow_status.project` 和项目清单额外返回 `image_style`（缺失按 `realistic`），供写提示词时选择写实或 3D 建模档。
- `create_document` 接受 `scope` 和 `episode_id`，服务端按归属规则校验；写摘要 `_compact_document` 返回 `scope`/`scope_label`。
- 新增 `set_document_scope` 动作：参数 `document_id`、`scope`、`episode_id`（集内必填）、`expected_version`、`expected_revision`；不归入 `DOCUMENT_ACTIONS`，不要求阶段凭证，四阶段文档也可改归属；版本/修订校验不通过返回 `VERSION_CONFLICT`。归属变更不触发自动审核。
- `edit_document` 对非四阶段文档可带 `scope` 修改归属；四阶段文档仍只允许整篇上传，改归属走 `set_document_scope`。
- `tests/test_drama_scope.py` 覆盖 MCP 查询过滤、详情返回、专用动作不要求阶段凭证、版本冲突与归属修改；`tests/test_drama_api_full.py` 覆盖新增 REST 路由。

## v1.6 增量（文档与规则启停用，2026-11-18）

依据 [文档与规则启停用需求](../../../版本/v1.6/文档与规则启停用/业务需求.md)。

- `document_summary`、文档详情、`_knowledge_public`、知识条目详情都带 `enabled`/`enabled_label`（归一化：缺字段视为启用）。
- 停用文档的详情保留状态提示。停用规则和技能在运行时列表、按编号读取、版本和全文检索中均不可读，参考资料入口也核对类型。
- 开工：`_rules_for`（创作前必读）跳过停用规则，开工返回的必读清单与审核组包口径一致。
- 文档与规则的维护入口分离。运行时写入和整篇文档上传均拒绝修改规则。
- 写摘要：`_compact_document` 与文档 `_upload_summary` 带 `enabled`/`enabled_label`，Agent 操作后能直接确认状态。
- 仅启停用的 `edit_document`（只带 `enabled`/`version`/`revision`，无正文或属性编辑键）不受四阶段整篇上传限制、也不要求阶段凭证，直接进服务层；因此停用阶段文档会得到“阶段文档不可停用”的精确提示，而不是笼统的“局部编辑已停用”或“规则未读”。正文/属性编辑仍按原逻辑拦截。
- `tests/test_drama_enabled.py` 覆盖列表过滤、详情标注、凭证排除、恢复、写摘要状态与阶段文档精确拒绝。

## v1.6 增量（创作开工与阶段凭证，2026-11-21）

依据 [MCP 接口改造需求](../../../版本/v1.6/MCP接口改造/业务需求.md)。

- 新增 `prepare` 开工动作：按项目、集、阶段返回阶段凭证、必读规则全文、技能清单、本集与项目全局文档索引、其他集同阶段文档编号、结构摘要和标准工作流步骤。文档索引按集内在前、项目全局在后，同类按剧本、导演设计、分镜稿排序，带版本号、修订号和本阶段目标标记。
- 新增 `drama_stage_credential` 实体保存阶段凭证，绑定项目、集、阶段，有效期 12 小时；凭证落库，后台重启后仍可校验。同一项目、集、阶段未过期时重复开工复用原凭证，只更新文档编号。
- `upload_document` 上传四阶段文档和 `submit_stage_review` 提交审核时校验请求顶层 `credential`，错误码为 `STAGE_CREDENTIAL_REQUIRED`、`STAGE_CREDENTIAL_EXPIRED`、`STAGE_CREDENTIAL_MISMATCH`。其余动作不校验。
- `used_documents` 支持开工序号，按凭证保存的文档顺序还原；字段缺省且存在可参考文档时返回 `REFERENCE_DECLARATION_REQUIRED` 并带可选项，空数组表示没有借鉴。`upload_document` 一并保存参考文档声明。
- 旧凭证下线：技能读取和规则详情不再签发凭证，`required_credentials` 返回 `ACTION_DISABLED`，`rules_token`、`rule_tokens` 保留为入参但不再校验。
- `tests/test_stage_credential.py` 覆盖开工返回、凭证签发与复用、不匹配、序号还原与越界、空声明提示、读取不签发凭证。

## v1.6 增量（开工用途、阅读门槛与参考资料声明，2026-11-22）

依据 [MCP 接口改造需求](../../../版本/v1.6/MCP接口改造/业务需求.md) 与[读取记录与参考资料声明需求](../../../版本/v1.6/读取记录与参考资料声明/业务需求.md)。

- 开工新增 `purpose`：`create` 只用于写剧本，凭证覆盖本项目还没有导演设计稿的集，返回 `writable_episodes`；`edit`（缺省）保持一集一阶段。开工返回新增 `purpose`、`purpose_label`、`required_reading`、`reference_options`、`writable_episodes`。
- 凭证校验按用途区分：项目不一致一律拒绝；新增用途额外要求目标为某集的集内剧本稿且该集未进入导演设计。
- 上传前新增阅读门槛（`READING_REQUIRED`）：必读规则必须读完整个正文，项目必读文档至少读一部分。
- 读取记录扩展到按项目记账：不带创作任务时按 `project_id` 落 `drama_read_record`（固定编号 `readproj-…`），同一资料重复读只合并区间；带开工凭证查询可省略 `project_id`。
- 参考资料声明支持带借鉴说明的对象写法，序号按可参考清单解释，开工文档清单兜底。
- `tests/test_stage_credential.py` 覆盖新增用途建多集与提审、已有导演设计稿的集被拒、修改用途仍锁一集、必读规则与必读文档门槛、可参考清单只列读过的资料、借鉴说明保存。

## v1.6 增量（阶段硬规则下发，2026-11-22）

依据 [阶段硬规则下发需求](../../../版本/v1.6/阶段硬规则下发/业务需求.md)。

- 开工返回新增 `hard_rules`：转分镜与写提示词给“分镜段时长”与“画面分辨率”，其余阶段为空并注明“本阶段没有额外的硬性参数限制”。同一段文字追加到 `next_action` 与工作流第 4 步说明（写提示词阶段同样适用）。
- 取值常量：`SEGMENT_MAX_SECONDS=10`、`SEGMENT_MIN_SECONDS=1`、`DEFAULT_ASPECT`（横屏 16:9、竖屏 9:16）、`ASPECT_PIXELS`（1920×1080 与 1080×1920），`STAGE_HARD_RULES` 决定阶段与项。取值写死，改可配置见[阶段硬规则可配置](../../../后续规划/阶段硬规则可配置/业务需求.md)。
- 工作流第 4 步的可参考清单序号范围取 `reference_options` 的实际条数，清单为空时写“清单为空，暂无可填”，不再借用开工文档清单条数而出现“1—0”。
- `project_summary` 与 `create_project`、`update_project` 结果补 `aspect`、`resolution`（`_with_format`）。
- `segment_summary` 增加 `max_seconds`、`min_seconds`，列表与详情都带。
- v1.6.1 的场次列表读出本场路线，分镜段列表和详情带逐镜路线，场次与分镜段更新复用现有写入入口。
- 按项目读写资产档案、按集状态及关联。读详情登记返回的状态，开工的可参考清单与文档共用序号；上传时解析并保留带状态编号的参考声明。
- 验证：`tests/test_drama_hard_rules.py` 覆盖项目比例像素、两阶段硬规则与文本落点、其余阶段为空、分镜段上下限字段、11 秒被拒 10 秒通过；`tests/test_stage_credential.py` 覆盖上传说明按可参考清单条数给范围。

## v1.6.2 增量（项目知识中心，MCP 查询与写入）

依据 [项目知识中心技术方案](../../../版本/v1.6.2/需求说明/项目知识中心/技术方案/项目知识中心技术方案.md)第 3 章。

- `query_drama` 新增资源 `kb`（只读，走 `self._project` 项目校验）：`directory`（知识库、分类、字段定义和各分类资源数）、`search`（关键词包含匹配与命中依据、分页，透传 `keyword/category_id/episode_id/point/page/per_page`）、`detail`（资源详情与缺失必填）、`state`（按集开场或结束读完整状态）、`relations`（一层直接关系与对方跳转入口）。未知动作报 `INVALID_ARGUMENT`。
- 知识中心写入按 kb_ 动作分发，支持 configure、pair、migrate、分类字段、资源关系、状态回溯及批量。查询在通用检索前分发，read 和 batch_read 支持指定字段及集初、集末状态。变更提交后唤醒对应运行轮次。
- 验证：`tests/test_drama_kb.py` 覆盖目录、读写、状态、改写、搜索、批量与删除；`tests/test_drama_mcp.py` 35 项无回归。

## v1.6.2 增量（多集连写）

依据 [多集连写技术方案](../../../版本/v1.6.2/需求说明/多集连写/技术方案/多集连写技术方案.md)。

- `write_drama` 新增 `set_serial_plan`：登记或调整连写目标（剧本到第几集、下游到第几集，`stop` 停掉），不要求阶段凭证。
- `workflow_status` 返回 `serial`（目标、当前集、状态与暂停原因），供 Agent 判断下一步。
- 验证：`tests/test_drama_serial.py` 覆盖目标登记、校验、停用、自动开下一集（同一写手、起点衔接）与自动进导演。

## v1.6.2 增量（运行主控台）

依据 [运行主控台技术方案](../../../版本/v1.6.2/需求说明/运行主控台/技术方案/运行主控台技术方案.md)。

- `write_drama` 新增 `abandon_run`（轮次编号、原因、`preview_only` 预演）与 `rerun_stage`（集号、阶段、下游二选一、原因、预演、指定旧版），均要求对话绑定，跨对话明确拒绝。
- `workflow_status` 增加 `runs`（传对话按对话过滤）：每轮的集号、阶段、状态、当前任务、采用稿与修订、过时标注、等谁、留链与废弃记录。
- 验证：`tests/test_drama_console.py` 覆盖总览字段与过时标注、叫停预览与跳过重建、等新版暂停与等谁文案、钉旧版标注、缺料不建轮、集号倒退暂停计划、已放行拒绝与跨对话拒绝。

## v1.6.2 增量（交付保护，2026-12-12）

依据 [插件并行派工与续作需求](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/插件并行派工与续作需求.md) 6.3 的 B8、B9、B10、B11 与 [技术方向](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/技术方案/插件并行派工与续作技术方向.md) 6.5、6.6。

- 交稿前只检查重新核对本次输入：阶段审核和导演工作流两条入口都在已有回执时重新检查本次正文，不直接返回旧回执通过；返回 `state`、`state_label`、`checked_now`、`stale_receipt`，区分检查通过、已收稿、已放行、已写入项目。稿件修订与回执不一致时不返回通过并说明两版修订；已放行或已写入项目时不再检查本次内容。查询审核交接改用 `review_request` 资源，只回历史状态、回执和轮次状态，`history_only=true`，不对新正文作判定。正式提交前复核已有回执，内容不同返回可重试 `CONFLICT`，带原回执编号、原修订和当前修订。
- 分镜段落清单快照：`upload_document` 接受 `storyboard_segments`（旧参数名 `segment_snapshot` 继续可用），每项段号、顺序和时长均为整数。上传先与当前分镜段逐项核对，不一致返回 `STORYBOARD_SYNC_CONFLICT`，带当前修订、原段数、当前段数、提交段数、首处差异和完整清单入口；保存时在事务内锁稿件并重读版本与段清单，一致才同时写正文与清单。建段、改段、删除和重排成功后返回 `storyboard_check` 提示分镜稿需要重新核对，不阻断段本身保存；并发改段后用旧清单上传会再次提示差异，不强制覆盖。
- 正式稿原稿保护：整篇上传替换走完整必交结构与删改差异判断；工作流派工拼出的正文和采用评审自检回执复用同一份检查中的删改差异保护，不强制 markdown 必交章节（结构由上游校验和采用稿自身保证）。必交章节、场段/单元编号缺失时上传直接退回；删除单元或大幅缩短且未说明修改范围时先返回差异确认；说明修改范围后可写入，保留原文校验值、前后修订、原因和操作者。字数变化只作辅助，不作为唯一依据；无修改时确认原修订，不生成重复修订。
- 嵌套六位编号：`used_documents` 每项、知识中心批量读取项和生图请求编号按明确对象类型解析，历史长编号原样保留；编号未登记或对象类型不符时报错，不把六位写法当长编号继续写入。
- 验证：`tests/test_drama_delivery_guard.py` 覆盖上述四条；`tests/test_drama_mcp.py`、`tests/test_drama_mcp_entries.py`、`tests/test_drama_short_ids.py`、`tests/test_drama_director_run.py`、`tests/test_drama_review_stages.py`、`tests/test_drama_parallel_dispatch.py`、`tests/test_drama_console.py`、`tests/test_drama_serial.py`、`tests/test_drama_production_pipeline.py` 无回归。真实数据库与真实 Harness 联调尚未验证。

## v1.6.2 增量（交稿退回可读性与研发验收入口，2026-12-13）

依据 [插件并行派工与续作需求](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/插件并行派工与续作需求.md) 6.3 的 B8 与 6.4 的 B12、[技术方向](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/技术方案/插件并行派工与续作技术方向.md) 6.5、6.7。

- 交稿退回可读性：导演工作流交稿前检查与正式交稿按本次正文退回时，错误详情在原错误码、字段和原因之外补 `path`、`received_type`、`expected`、`example`。`path` 指向本次要改的字段路径（如 `result.resolutions`）；`received_type` 是实际收到的 JSON 类型（对象、数组、字符串、布尔值、空值等）；`expected` 说明预期结构；`example` 给可照着改的局部正确示例。例如收到 `{"resolutions": []}` 时提示最外层 `resolutions` 应改为对象，示例为 `{"resolutions": {}}`。已有业务字段优先，不覆盖；只在 `INVALID_ARGUMENT` 时补充，身份、版本和冲突类错误保持原样。
- 研发验收入口：管理工具新增 `acceptance_start`、`acceptance_finish`、`acceptance_list`、`acceptance_detail` 四个动作，分别转调导演工作流服务的验收记录 start、finish、list、detail。这四个动作走本机控制入口：MCP 桥接会随调用自动带 `x-control-token`，对话里不必另填管理员口令，管理员口令仍可作为备用凭据；缺少本机控制令牌的请求由控制服务中间件直接拒绝（403），管理逻辑本身也会再核对一次。缺少 `conversation`、验收记录属于其他对话由验收服务返回 `INVALID_ARGUMENT` 或 `SCOPE_MISMATCH`。研发验收单独落 `drama_acceptance_record`，不新增生产审核轮次、不改写生产审核回执或轮次回执；收尾必须显式给核验结果，判定通过须关联实际插件与服务版本以及真实轮次回执，任务结束不会自动判通过。
- 验证：`tests/test_drama_delivery_guard.py` 覆盖退回字段的路径、实际类型、预期结构和局部示例，以及检查与正式交稿两个入口；`tests/test_drama_mcp_entries.py` 覆盖四个验收入口的登记、列表、详情、收尾、对话隔离、口令与控制令牌校验，并断言不写生产审核交接和轮次回执。

## v1.6.2 增量（派工身份恢复、世界放行预检与正式提交，2026-12-13）

依据 [世界放行续交与跨集档案冲突修复方案](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/技术方案/世界放行续交与跨集档案冲突修复方案.md) 2、4.5 与 5 的修复 1、5、6。

- 派工身份与任务恢复：`query_drama` 新增 `dispatch_binding`，轮次编号可传轮次长/短编号或任务短码；只传任务短码时先解析任务再反查所属轮次；省略任务时按作者过滤唯一待办自动关联，多项匹配返回候选任务短码而不擅自选择。核对项目、任务所属轮次、原作者、领取记录、调度会话和接管代次，任一不符按稳定原因码拒绝；无权查看的会话统一按轮次不存在处理，不泄露其他对话、轮次与资料。恢复结果平铺 `conversation`、`run_id`/`run_code`、`task_id`/`task_code`、`author`、`dispatcher`、`takeover_generation`、`claimed`、`delivery_mode`、`state` 等绑定字段，并带 `recovery_category`、`next_action`、`candidates`、`isolated` 和 `needs_author_confirmation`。
- 预检与正式提交一致：`write_drama` 新增 `claim_director_task`、`check_director_task`、`submit_director_task`。定位、身份、领取、接管代次、预检令牌和世界放行校验优先直接调用轮次侧既有方法（恢复查询、检查、正式提交），入口只做参数解析、错误码归一和结果展示，不复制发布判定；旧平台缺少对应方法时保留只读兼容回退。`check_director_task` 返回 `precheck`、`received=false`、`precheck_token`、`delivery_mode`、`world`/`world_check`、`errors`、`diff`、`actions` 和“仅预检，未收稿”说明，明确不写业务记录、不占回执；世界档案不通过时按 `WORLD_SNAPSHOT_MISSING`、`WORLD_VERSION_CHANGED`、`WORLD_LEGACY_FIELD_RESIDUE`、`WORLD_ASSET_CONFLICT`、`WORLD_REFERENCE_CONFLICT`、`WORLD_INPUT_CHANGED`、`SCOPE_MISMATCH` 返回全部错项、差异、允许的处理方式和下一步。`submit_director_task` 正式提交时在事务内由同一校验器复核，预检后资料变化返回新差异并拒绝收稿，不写入任何内容；重复提交同一正文沿用原回执。
- 错误码与旧入口兼容：新入口使用稳定原因码 `RUN_NOT_FOUND`、`TASK_NOT_IN_RUN`（带候选任务短码）、`DISPATCH_SESSION_MISMATCH`、`AUTHOR_MISMATCH`、`NOT_CLAIMED`、`WORKFLOW_STOPPED`，中文原因和 `next_action` 同时返回。旧导演工作流路由保持原端点、错误码和请求形状，在错误详情补 `reason_code`、`next_action` 和 `retryable`，便于旧调用方按稳定原因处理。
- 验证：`tests/test_drama_mcp_entries.py` 覆盖短码定位、长短编号一致、省略任务自动关联、多项匹配列候选、跨会话不泄露、跨轮次任务拒绝、作者与领取校验，以及真实平台恢复入口；`tests/test_drama_delivery_guard.py` 覆盖预检不写库不占回执、“仅预检，未收稿”文案、预检令牌过期返回新差异、真实平台世界校验器拒收、旧入口保留错误码并标原因；`tests/test_drama_mcp.py`、`tests/test_drama_parallel_dispatch.py`、`tests/test_drama_run_recovery.py`、`tests/test_drama_world.py` 无回归。真实数据库、真实 Harness 会话与真实世界档案发布尚未联调。

## v1.6.2 增量（交稿权限与接手自动登记，2026-12-13）

依据 [交稿权限与接手自动登记需求](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/交稿权限与接手自动登记需求.md) 2 至 6 与 [技术方案](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/技术方案/交稿权限与接手自动登记方案.md) 4；权限与收稿判定由轮次服务实现，入口只做定位、身份解析和结果展示。

- 交稿参数：`check_director_task` 和 `submit_director_task` 只要求任务短编号（`task_id`）与本次正文（`result`）；所属轮次、调度会话、原作者、当前版本和领取记录由平台按任务归属解析。`run_id`、`conversation` 可省略，不再要求调用方手抄轮次或对话编号；只传任务短码时先用短编号反查任务与所属轮次，再由轮次服务校验。
- 提交人与授权范围：实际提交人取宿主会话标识（`agent`、`author_session_id`），缺省时用调用对话；身份和授权直接调用轮次服务的同一校验器，不另写一套强绑定。原作者、主 Agent、当前调度者、本轮登记的其他责任人都可提交和修改创作稿，不要求先改派；与本轮无关的会话按轮次不存在拒绝，不泄露其他对话、轮次与项目资料；本轮独立审核员不能提交创作或返修稿，返回 `REVIEWER_CANNOT_CREATE` 并指向审核入口。旧平台缺少提交授权方法时按本轮登记身份做只读回退，原因码为 `SUBMITTER_NOT_AUTHORIZED` 和 `REVIEWER_CANNOT_CREATE`。
- 自动接手登记与回执：正式收稿由轮次服务自动登记实际提交人、保留原作者并写入手接关系，不要求预先改派。回执与预检结果平铺 `submitted_by`（实际提交人）、`original_author`（原作者）、`takeover`（原责任人、实际提交人、原因、时间、代次）和 `auto_takeover`；`dispatch_binding` 恢复视图同样补 `original_author`、`submitted_by` 和 `takeover`。原作者会话不存在时，其他授权 Agent 可直接续交，回执仍显示原责任人为原作者。
- 错误码：改派和领取类操作继续使用 `AUTHOR_MISMATCH`；交稿授权使用 `SUBMITTER_NOT_AUTHORIZED`，审核隔离使用 `REVIEWER_CANNOT_CREATE`，均带中文原因和 `next_action`。旧导演工作流路由保留原错误码，只在详情补 `reason_code`。
- 验证：`tests/test_drama_mcp_entries.py` 覆盖只给任务短码和提交人身份即可预检与交稿、非作者但属授权范围的调度者直接收稿并留痕、独立审核员提交创作稿被拒、无关会话被拒且不泄露、原作者会话不存在时续交、同一任务重复提交不同正文不覆盖原回执；`tests/test_drama_delivery_guard.py` 覆盖旧平台只读回退的授权判定、审核员越权和无关会话拒绝；三个目标测试文件共 84 项通过。`tests/test_drama_parallel_dispatch.py` 中“改派后原作者再交稿必须拒绝”的旧断言与新口径冲突，需由该测试归属方按新规则更新。真实 DSH 会话删除后的接手、真实数据库与真实世界档案发布尚未联调。

## v1.6.2 增量（生图备图交稿、规划占位与按集回读，2026-12-13）

依据 [生图需求登记、分镜台占位与提交校验方案](../../../版本/v1.6.2/生图流程/生图需求登记、分镜台占位与提交校验方案.md) 1、2.2、4.1、4.2 与 [MCP 接口需求](../../../版本/v1.6.2/生图流程/MCP接口需求.md) 2.14；具体校验、模板与回执内容见 [image_handoff.py](image_handoff.py.md)。

- 图片需求查询：`query_drama` 的 `image_requests` 在原有 `items`、`filters`、`history_access` 之外同时返回按集汇总 `summary`，并平铺 `plan_items`、`waiting_items`、`unmatched`、`counts`；规划项状态是英文内部码加中文 `status_label`，`counts` 含 `reuse_relations` 与 `reused` 两项，正式需求与规划占位按各自实体统计，不能相加。新增 `verify`：把本次过滤命中的正式需求交给按集回读，返回 `verified`（是否通过、核对条数、差异清单）和 `read_back`（命中数、未命中编号与原因）；回读只核对当前修订，不写库、不修复差异。
- 只读预检：`write_drama` 新增 `precheck_image_requests`。`episode_id` 必填；可带 `project_id`、`requests`、`waiting`、`reused`，也可带 `run_id`/`task_id` 绑定本集进行中的备图轮次作为冻结上下文（核对任务归属、轮次阶段、对话可见性以及轮次所属集与项目）。没有 `requests` 时返回空白模板、逐项检查清单和本集图位，`valid=null`、`received=false`、`receipt=null`；有 `requests` 时按交稿结构一次返回 `valid`、`errors`、`preview`、模板、缺项、等待与复用结论，`received=false`、`receipt=null`。预检不写需求、不签发回执、不发起推理。
- 正式登记：`create_asset_request` 在顶层 `submission=image_prepare`、任一请求带「图号绑定表」「路线记录」「生成前检查表」，或请求带镜帧且该集已有采用素材规划时走备图交稿登记。入口与进行中的插件备图任务重叠时返回 `ENTRY_CONFLICT`，带重叠任务、可用动作和下一步；不重叠时由同一业务校验复检后建需求、写交接附件和段级拼图/机位，返回 `requests` 与 `receipt`（已登记项、续作项、复用、等待、新增生成任务数为 0、提交请求号、时间和「已登记，未提交推理」说明）。`submit_request_no` 用于重试去重：同内容重复提交返回续作；同图位已有同内容需求也按原需求返回续作，内容不同返回 `REQUEST_EXISTS` 并指向按原需求修订，正文变化不会被静默复用（请求号冲突分支的现状见下方已知限制）。普通素材需求登记同样先做入口冲突拦截，未命中时保持原返回结构。
- 提交校验：`submit_image_requests` 提交前逐条解析 `items[].request_id`（支持六位短编号）；缺号或无法解析时整单拒绝，按 `IMAGE_REQUEST_REQUIRED`、`IMAGE_REQUEST_NOT_FOUND` 聚合返回定位下标、当前值、期望值和登记/回读下一步，不创建任何推理任务；已知但状态不可提交的仍按原有跳过原因逐项返回。
- 开工入口：`prepare` 在能确定具体集时附带 `image_entry`（当前生图环节、执行入口、交付方式、责任人、缺项、允许动作、下一步和完成判据），无法确定集时为空并给原因，不阻塞开工。
- 已知限制：同一提交请求号再次提交时，正文变化会先按图号或镜帧命中已有需求，以 `REQUEST_EXISTS` 或 `IMAGE_NO_TAKEN` 退回；`SUBMIT_NO_CONFLICT` 分支目前不可达。平台不会把不同正文当作已登记内容静默复用，但请求号冲突的专用错误码实际不会返回。
- 入口拦截粒度：正式登记按生成段、镜号、帧序判断与进行中插件任务的图位重叠，同一生成段内不同镜位放行，同一镜帧才返回 `ENTRY_CONFLICT`；以上由新增用例覆盖。
- 验证：预检、登记回执、断点续作、入口拦截、提交校验与按集回读的隔离用例见 `tests/test_drama_image_handoff.py` 29 项，另 `tests/test_drama_mcp.py` 增加 3 项、`tests/test_drama_api_full.py` 增加 1 项、`tests/test_drama_production_pipeline.py` 增加 1 项；后端指定 8 个测试文件回归 188 项通过、0 失败、0 跳过（94.19 秒），路由覆盖用例通过。真实 ComfyUI/Tela 生成、真实浏览器分镜台与插件端到端未验证。

## v1.6.2 增量（取消采用：登记不设规划前置与返修视图字段，2026-12-13）

依据 [图片与素材默认生效需求](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/图片与素材默认生效需求.md)：登记图片需求不以素材规划或采用记录为前置，只有用户明确打回才转待返修。

- 预检不再拦规划：`precheck_image_requests` 按交稿结构返回 `valid`、`errors`、`hints`、`preview`；规划缺失只进 `hints`（以及模板 `missing`）作生成阶段补料提示，`IMAGE_PLAN_REQUIRED` 不再作为阻断错误，`valid` 只由其余阻断问题决定。命中规划缺失提示时仍不写需求、不签发回执、不发起推理。
- 登记返回可回读定位：`create_asset_request`（`submission=image_prepare`）登记成功后，结果在 `requests`、`receipt` 之外补 `read_back`（`query_drama` 的 `image_requests` + `verify`）与 `next_action`（不需要再执行确认或采用动作），回执内每个登记项带需求编号、图号和段镜帧位置。
- 返修视图补打回信息：`repair_opinions` 的每一项平铺 `rejection`（最近一条打回：原因、操作人、时间、素材与版本）、`rejections`（历史打回）、`rejected_at`、`rejected_by`、`rejection_reason`、`rework_status`（待返修）、`rolled_back`（被打回内容是否已被新版本替换）和 `effective`（当前生效记录）；状态筛选接受 `待返修`，需求已不存在时回退读关键帧自身的打回记录。
- 写提示词开工：`prepare` 下发的 `confirmed_keyframes` 字段名保持不变以兼容插件，口径改为“可用关键帧”——当前帧、有实际图片且不在 `changes_requested`/`in_progress`，不再要求人工确认状态。
- 验证：`tests/test_drama_mcp_entries.py` 新增无规划登记与回读定位、返修视图打回留存与已登记不覆盖用例；`tests/test_drama_mcp.py` 更新预检用例为“规划缺失只提示、不阻断且不写库”。

## v1.6.2 增量（放行前确认沿用、快照状态分开与归属反馈区分，2026-12-14）

依据 [分镜台与世界放行技术方案](../../../后续规划/待执行问题清单/分镜台与世界放行技术方案.md) 1.1、1.2 与 [分镜台与世界放行实测评估](../../../后续规划/待执行问题清单/分镜台与世界放行实测评估.md) 2.2、2.3、2.4。

- 预检与确认分开：`check_director_task` 预检世界放行时另返回 `reuse_preview`（逐项候选、当前与快照版本、是否已确认、允许操作、原因）、`preview_version` 和 `blockers`；未确认的差异逐项给候选编号与当前版本，不只报一句“已有档案”。`write_drama` 新增 `confirm_world_reuse`（兼容动作名 `world_reuse_confirm`），接受任务短编号与 `adoptions`（档案编号、当前版本，同名可带名称，可带本集末状态）、`preview_version`、`reason`，内部转调轮次侧同一确认动作；成功后返回 `confirmed`、`state`（沿用已确认或档案冲突待确认）、`state_label`、`confirmation_id`、`reuse_confirmed`、剩余 `blockers` 和 `next_action`，重复确认返回 `already_confirmed` 且不重复写入，预览令牌过期按 `WORLD_VERSION_CHANGED` 退回新的候选、版本与令牌。确认只记采用，不改原稿、开工快照与已签发回执，正式提交仍由同一校验器复核。
- 开工与当前状态分开：预检与恢复结果的世界视图分别给出快照状态（字段缺失、类型或条目不可用、清单为空、正常）、原始值、逐条问题与开工时刻证据，空清单不再当作缺快照。阶段优先取运行登记，缺失时按已完成步骤与任务推断，两者冲突时阶段为空并带冲突说明（步骤、任务与原因），不把冲突当成身份或档案错误。
- 归属与权限反馈区分：六位编号格式无效返回 `INVALID_CODE`（400，只按格式判定，长编号不受影响）；调度会话或接管代次失效返回 `AUTHORIZATION_EXPIRED`（403，旧错误码保留在 `code`）；未授权提交统一说明为无法确认本次提交人有权提交该任务，不再提示“轮次和任务本身仍然有效”，无权者不泄露轮次是否存在。
- 验证：`tests/test_drama_world.py` 16 项覆盖快照四种状态、已确认沿用条目从剩余差异剔除、预览令牌带回，以及按只读复核现场复现的开工清单为空、6 份开工后档案与候选 6 项分类；`tests/test_drama_run_recovery.py` 44 项覆盖恢复视图状态分开、阶段冲突、确认写回与幂等、预览令牌过期、未授权与审核员代交退回、确认后档案再变时正式提交整体回滚、未领取退回；`tests/test_drama_mcp_entries.py` 30 项覆盖从 MCP 用同一确认动作完成任务短码预检、确认、重复确认、过期、越权和编号无效，不需要模型补对话号；`tests/test_drama_mcp.py` 无回归。真实平台与真实插件派发链路尚未联调。

## v1.6.2 增量（转分镜开工阶段判断与预览标注，2026-12-14）

依据 [转分镜开工与文档收稿评估](../../../后续规划/待执行问题清单/转分镜开工与文档收稿评估.md) 与 [转分镜开工与文档收稿技术方案](../../../后续规划/待执行问题清单/转分镜开工与文档收稿技术方案.md) 第 1 节。

- 开工预览与正式开工共用阶段判断：`query` 的 `prepare_workflow` 拼接预览后调用导演工作流轮次侧的统一判断，显式阶段优先于附带的导演稿编号与修订；本集世界整理已放行时，只带导演稿的旧请求把起点、采用稿、规则、派工口径、后续链条和预检令牌改为转分镜口径，并带 `start_decision`（请求阶段、实际阶段、意图、采用修订、已有放行、已有轮次、阻塞原因、下一步、是否需要指定阶段）。
- 缺项与阻塞：世界未放行、检查未通过、放行后导演稿或世界整理文档变化时，预览 `status=waiting`，`missing` 列出缺项，`preview.blockers` 逐项给出原因码、处理阶段和下一步；世界未放行前只传导演稿时仍显示世界整理起点，不改道。
- 只读：预览不建轮次、不派任务、不写回执或审核交接，轮次、任务和事件数量不变；预览中引用的集和采用稿只在没有短编号时补登记对应关系。
- 验证：`tests/test_drama_mcp_entries.py` 新增 17 项覆盖 A–D 组显式转分镜采用修订核对、无世界、检查失败、导演稿与世界整理文档修订变化、文档失效、预览后版本漂移、重复与废弃轮次、已有分镜在途轮次优先复用、主对话与司机并发、自动接续和预览零写入；两个 MCP 测试文件 86 项、全部短剧测试 532 项通过。真实平台与真实插件派发链路尚未联调。

## v1.6.2 增量（跨入口隐患：叫停后交稿、回执同稿核对与开工输入变化，2026-12-14）

依据 [管线跨入口隐患评估](../../../后续规划/待执行问题清单/管线跨入口隐患评估.md) 与 [管线跨入口复现与技术方案](../../../后续规划/待执行问题清单/管线跨入口复现与技术方案.md)。

- 叫停后交稿：`submit_director_task` 遇到用户明确叫停的轮次不再回“已收稿”，而是原样返回待处理结果——`submitted=false`、`received=false`、`held=true`、`saved_pending=true`、`state=held_user_stop`、`state_label` 说明已保存为待处理内容、`receipt=null`、`pending` 给待处理摘要、`stop` 给叫停原因、`reason_code=USER_STOPPED`、`retryable=false`、`auto_retry_allowed=false`，下一步要求用户明确继续，不引导自动重试；`check_director_task` 同场景返回 `state=manual_stop`、`user_stopped=true`、`stop`、`reason_code=USER_STOPPED`、`receipt=null`、`checked_now=false`，明确“已叫停、不是通过”。待补料、超时、断线等可恢复暂停不适用这套口径：预检照常判定，正式交稿照常收稿并签发回执。
- 回执同稿核对：`check_director_task` 对已收稿任务重新核对本次正文是否就是已收那份（原始内容与归一到完整问题编号后的内容分别比对），同稿回 `valid=true`、`received=true`、`same_content=true`、`content_match=same`、`content_verdict`（含 `matched_by` 与双方指纹）和原回执；异稿回 `valid=false`、`received=false`、`same_content=false`、`content_match=different`、`already_received=true`、`stale_receipt=true`、`receipt=null`，旧回执改为只读的 `received_receipt`，冲突码 `ALREADY_RECEIVED`、原因码 `CONTENT_MISMATCH`，不把旧回执当本次回执带出。两类内容指纹以 `raw_fingerprint`（原始内容）和 `normalized_fingerprint`（规范化内容）同时出现在回执、同稿预检结果和 `content_verdict` 中，与轮次快照回执同名同值，插件可直接比对。`submit_director_task` 提交异稿仍按 409 冲突退回，详情带 `content_match`、`same_content` 和原回执，已收正文不被覆盖；格式不合法的正文按异稿处理，不让已收稿与旧回执一起被判死。
- 开工输入变化：开工/重跑入口透传轮次侧的输入差异结果：同一开工依据在开工后变化时返回 `status=waiting`、`reason_code=INPUT_VERSION_CHANGED`、`input_changed=true`、`existing_round`（原轮次入口）、`blockers`（逐项给出资料、原修订、当前修订和一句话说明）和 `continue`（仅在用户明确继续旧进度时使用），不再静默沿用旧进度；历史轮次没有开工签名时仍按原行为复用。视频提示词开工不直接复用旧结果，先按当前关键帧重新核对。恢复范围参数（`only_current`、`recover_only`、`stop_after_release`）只在恢复动作生效；正式开工和开工预览会忽略这些字段，带上它们不按非法参数拒绝、不改变开工依据，同一开工编号仍按幂等复用原轮次。
- 验证：`tests/test_drama_run_recovery.py` 50 项覆盖叫停期间迟到交稿只保存待处理、可恢复暂停照常收稿、同稿/异稿核对、事件订阅按内部编号唤醒、三种只恢复当前节点写法、单节点放行不连写、明确恢复全流程解除放行即停和开工输入签名差异；`tests/test_drama_mcp_entries.py` 52 项覆盖 MCP 叫停后交稿返回待处理、可恢复暂停照常交稿、已收稿同稿/异稿检查与提交结果、导演稿改版后重开报输入变化；全部短剧测试 556 项通过。真实平台与真实插件派发链路尚未联调。

## v1.6.2 增量（派工归属、交法与段清单版本转传，2026-12-14）

依据 [分镜回执串稿与备图段号技术方案](../../../后续规划/待执行问题清单/分镜回执串稿与备图段号技术方案.md) 第 4 节、配套评估，以及生图段号任务的固定接口。

- 入口渠道标记：MCP 调用导演工作流任一动作时，把实际传输渠道标为 MCP 提交，领取动作标为 MCP 领取，并标记消息来源为 MCP；平台侧据此区分“任务要求怎么交”和“这次实际从哪里到”，渠道不同只记录不判错。MCP 入口保留原有定位、可见性、派工绑定和正式校验，不因渠道标记改变校验结果。
- 派工绑定视图：恢复查询、绑定查询和回执的绑定字段补充派工代次、要求交法、最近渠道和本回合，便于跨入口对齐同一任务的归属与交法；恢复查询另带触发来源（启动、断线重连、领取、恢复、接管、改派、提交、状态变化等）和派工核对结果，本地记录缺失时按有效派工恢复。
- 备图预检回传段清单：`precheck_image_requests` 不再过滤报告里的段清单字段，`segments`（逐段短编号、镜号与覆盖范围）、`segment_list`（开工版本、当前核对版本、是否变化与变化项）和 `segment_list_version` 原样返回；空白模板路径同样返回模板里的段清单、版本与覆盖范围。段号错误详情之外的“这次核对的是哪一版、覆盖哪些段”因此可见。
- 正式登记复核清单版本：`create_asset_request` 走生图备图正式登记时，把调用方声明的 `segment_list_version` 放进登记载荷，并解析调用方给出的轮次一并传给同平台的生图交接实现。带轮次时按开工冻结段清单复核，开工后清单变化或预检后版本漂移按 `SEGMENT_LIST_CHANGED`（409）退回，详情带原因码、变化项、段清单和下一步；不带轮次且版本不一致时同码退回。MCP 入口不改段匹配逻辑，只负责转传。
- 验证：`tests/test_drama_mcp_entries.py` 56 项覆盖 MCP 恢复带交法动作与派工核对、MCP 检查动作标记渠道且仍走平台校验、预检原样返回段清单版本与覆盖范围、正式登记转传轮次与声明版本；`tests/test_drama_run_recovery.py` 56 项、`tests/test_drama_parallel_dispatch.py` 9 项，共 121 项通过；全部短剧用例 585 项通过、0 失败。以上均为隔离 SQLite 环境和真实 HTTP 路由调用，未发起真实模型、生图、视频调用，也未与真实插件派发链路联调。

## v1.6.2 增量（暂停恢复、候选确认与改派确认，2026-12-15）

依据 [轮次暂停与改派续交技术方案](../../../后续规划/待执行问题清单/轮次暂停与改派续交技术方案.md)，入口只做参数解析、身份可见性核对和错误归一，恢复判定、候选计算、改派与监督登记全部由轮次服务在同一事务内执行。

- 候选查询与确认：`query_drama` 新增 `delivery_candidates`，透传轮次、任务、作者与派工绑定，返回候选集版本、零份/一份/多份/已选/已收状态、有效候选（短码、来源、指纹、输入版本、提交时间、作者、校验版本、长度、可读位置、是否可选与已选）以及已排除的确定性退稿和排除依据；平台不保存正文，候选正文由持有原文的插件按指纹取回。`write_drama` 新增 `confirm_delivery_candidate`，按当前候选集版本原子登记作者选择并保留历史，支持对不可读正文的知情确认；同一选择重复确认幂等，候选集变化后旧确认按冲突退回。
- 预检与正式提交共用候选判断：多份有效候选且没有明确选择时，预检明确返回需先确认，不代替作者选稿；正式提交在事务内重新核对选择与候选集版本，未确认、选择与正文不符或选择已过期分别退回且不隔离正常稿件；仅确定性内容退稿进入隔离。已收稿仍先按原回执核对，同稿复用、异稿退回并指向旧回执纠正。
- 改派与待确认：`reassign_director_task` 与带目标身份/显示名的 `claim_director_task` 透传目标解析结果、显示名、原写作代次和派工版本。真实且已核验的目标直接生效；只给显示名或目标身份未核验时登记待确认改派，返回待确认编号、目标候选和有效期限，原绑定与旧稿不变。`confirm_director_reassign`/`confirm_reassign` 由目标真实会话确认，核对真实身份、代次、有效期和独立审核隔离后原子切换作者、登记轮次成员并重建绑定；错误目标确认不清除待确认记录，待确认期间旧稿仍有效。
- 监督登记、消费确认与恢复通知：`write_drama` 新增 `watch_director_run` 与 `ack_notices`，并把 `ack_notices` 登记进 `MANAGED_ACTIONS` 与派工动作映射；监督按轮次、监督代次与宿主发送者登记（观察中、已建立、已退出），可带退出原因、最近确认序号和作者启动事实，新监督取代旧监督，旧监督的领取、更新与退出按 409 `VERSION_CONFLICT`（`SUPERVISOR_SUPERSEDED`）退回；退出只记录，不改轮次状态也不自动领取。`ack_notices` 从载荷或身份取对话，定位轮次后调用轮次侧确认，按通知编号或游标幂等确认消费，返回已确认数量与编号、已确认游标、待领数量、接收者、目标和下一步；不能确认其他轮次、其他集或旧调度者的通知。恢复通知事件通道 `POST /api/drama-mcp/director-recovery-events` 由轮次服务提供，MCP 入口不复制事件判定。恢复查询的回执和 `eligibility` 分别给出交稿资格与推进资格，新增 `recovery_state`、`recovery`、`error_history`、`blockers`、`notices` 与 `cursor`；恢复查询、快照与恢复事件统一带 `state`/`paused`、`blocked_by`、`blockers`、`auto_resume_allowed` 与 `eligibility`（含 `advance.allowed`），运行中 `auto_resume_allowed=false` 只表示“暂停后不能自动续跑”，无限制时 `blocked_by=[]` 且推进允许；收件回执另带 `supervision`（收件事实、watch、生命周期、等待、监督、目标、`state`、`blocked_by`、`eligibility` 与下一步），收件与监督分开呈现。
- 诊断字段：MCP 错误响应透传轮次侧 `first_error`、`error_count`、`fixable`、`errors`；状态说明与正文退稿原因分开，工具交稿后的聊天摘要不进入正文解析，按一次交付归并事件而不是按日志行数统计稿件。
- 验证：`tests/test_drama_mcp_entries.py` 覆盖新查询与写入动作的参数转传、真实目标确认、候选确认与过期版本、监督登记、消费确认与退出；`tests/test_drama_run_recovery.py` 71 项覆盖事务内阻塞重算、授权范围、候选排除与历史证据、改派待确认、成员登记、诊断和运行中推进口径；`tests/test_drama_supervision.py` 8 项覆盖监督状态分层、退出原因、失联识别、通知消费确认与接管后投递目标；`tests/test_drama_api_full.py` 覆盖恢复事件路由在建立长连接前拒绝无对话或不可见请求。全部短剧用例 615 项通过、0 失败。以上均为隔离 SQLite 与真实 HTTP 路由调用，未在真实 Harness 派发链路上联调。

## v1.6.2 增量（统一返修意见存储与查询，2026-12-15）

依据 [分镜台、生成队列与返修需求](../../../版本/v1.6.2/生图流程/分镜台与生成队列及返修需求.md) 3.1、4（读取意见）、6.1.3、6.2 与 6.3：分镜台提交的意见统一保存后，MCP 与插件必须读到同一份意见，并能合并历史备注和打回。

- `query_drama` 的 `repair_opinions` 改由 `repair_opinions.query_opinions` 承接，只读；支持按项目、集、意见编号/意见编号别名、目标类型、状态、图片需求、图号、分镜段、镜头、帧序、关键帧、参考素材、规划条目和本次提交请求编号筛选，支持 `limit`/`offset` 分页，项目级查询可跨本项目各集。未指定状态时返回全部状态（含刚提交的待处理意见）；按意见编号回读只返回该条；按 `client_request_id` 未找到时返回空结果和说明，不报错误。
- 合并范围：已存意见、关键帧与参考图上的历史备注/打回、未并入关键帧的图片需求打回；同一意见按编号只计一次，共享参考图按素材与文件版本聚合且保留全部引用位置；历史项标 `legacy=true` 并以 `repair_id` 回读。不按文本相似合并；对象已移除或历史关联缺失时保留记录并写 `missing_links`。返回 `items`、`total`、`count`、`limit`、`offset`、`has_more`、`sources`、`scope` 与说明；每项保留旧字段，另带目标位置、`state`/`status`、提交时版本与当前版本、实际采用版本、`target_changed`/`target_missing`、打回、`rework_status`、关联审核和历史执行人线索。
- 插件查询路由：新增 `POST /api/drama-mcp/repair-opinions/query`，筛选条件直接放请求体，忽略 `action`；项目/集/需求等六位短编号先统一解析，成功返回 `{ok:true,data:...}`，与 `query_drama` 的 `repair_opinions` 调用同一服务、同一返回结构，不写库。
- 错误语义：参数错误、范围不符、跨项目读取和内部异常都走统一错误结构；插件入口返回 HTTP 200 的 `{isError:true,error:{code,message,...}}`，未预期异常为 `INTERNAL_ERROR` 且不返回堆栈或路径，不伪装为空列表；`query_drama` 保持 `isError` 与 `error` 结构。按意见编号跨项目或跨集读取按 404 处理，项目与集不匹配按 409 `SCOPE_MISMATCH` 退回，不泄露其他项目意见。
- 验证：`tests/test_drama_repair_opinions.py` 10 项覆盖 REST 与插件/MCP 同源查询、无状态查询包含新意见、合并去重、存量回读、六位短编号、提交/打回不新增生成任务、错误语义和回读结果、无关键帧需求存量打回与规划条目映射；`tests/test_drama_api_full.py` 将意见路由与插件查询路由登记为由该文件覆盖，35 项通过；`tests/test_drama_mcp_entries.py -k "repair or opinion"` 4 项通过；`tests/test_drama_mcp.py` 55 项（含生产流程）、`tests/test_drama_image_assets.py` 与 `tests/test_drama_effective_adoption.py` 35 项、`tests/test_drama_images_review_ownership.py` 12 项、`tests/test_drama_director_run.py` 4 项回归通过；以上合计 155 项通过、0 失败。真实 MySQL、真实分镜台和真实插件联调尚未验证。


项目摘要的画幅和分辨率字段保留以兼容调用方。转分镜、写提示词、生图的开工硬规则以选定工作流为生成规格来源，不再以项目摘要的像素限制生图或视频。

## v1.6.2 交稿与审核边界（2026-12-15）

MCP 新旧入口按轮次服务统一核对实际提交人。创作稿可由本轮授权人接手；独立审核结论须由本任务的审核员交，不能让作者或调度者代审。已收任务只比较原回执和内容，不把已签稿加入新批次再次累计。已收异稿按阶段提示：审核结论才适用旧回执纠正；创作稿应先看重跑影响。预检与正式交稿复用平台规则，保留具体拒绝原因和下一步。

隔离验证见 `tests/test_drama_mcp_entries.py` 和 `tests/test_drama_pipeline_flow.py`。未在真实会话执行交接或重跑。
改派动作即使缺目标也进入改派校验，不降级为普通领取。仅提供显示名时必须明确要求目标本人确认。
