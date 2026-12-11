# mcp_stdio.py - 把短剧 MCP 工具调用桥接到本机控制服务

代码路径：`backend/drama/mcp_stdio.py`。
适用业务版本：v1.1；v1.6 增加文档归属 schema 与动作。
状态：已实现（stdio 桥）。

## 职责与需求依据

声明场地机位和图片维护动作，以及人物原声与混响音轨的查询和生成参数。字段解释和采用版本见 [短剧 MCP 接口说明](../../../公共/技术规范/MCP接口说明.md)。输入和权限在短剧后端校验。

`query_drama` 的 `get_workflow` 用于取得 v1.6.2 完整工作流，参数只需填写动作。`prepare_workflow` 接受项目及采用资料，支持按采用导演稿检查物理世界整理起点。桥接按现有本机控制凭证转发请求，由后端处理配置和业务校验。

白模登记、截图证据查询、关键帧格位与截图核对记录进入短剧 MCP 工具参数。

场次和生成段的写入参数分别提供本场路线、每镜路线；正式生图需求可用文档编号指定采用分镜。生图工具说明列出多图参考、分多次生成的依赖以及 H3-Image 成对填写的输出尺寸。

资产档案资源提供档案、状态、关联三个写入动作。通用参考声明允许序号、资料编号及带采用状态列表的对象。处理具体参考图的意见时明确提交该图编号。

短剧 MCP 的开工支持指定采用剧本和工作流，关键帧按集查询可仅返回待处理意见。写入工具支持提交查漏结果、发布正式关键帧和登记返修处理中。

标准 MCP stdio 服务，把 `skill`、`query_drama`、`write_drama`、`suggestion` 四个工具调用转发到本机控制服务的 `/api/drama-mcp`。只负责 JSON-RPC、工具描述和传输，不实现业务。

创建素材需求可传所属场次，供平台生图队列按场固定种子。批量创建时可在每条需求中单独指定场次。

开工和技能读取支持物理世界整理、生图两个阶段。技能工具的参数说明引导调用方按当前阶段筛选，适用阶段为空的技能各阶段可用。带创作任务编号时由后端使用实际项目与阶段，详情读取记录实际版本。场次可按集查询、创建和更新，创建分镜段时可指定所属场次。

依据：[v1.1 MCP 接口规划](../../../版本/v1.1/技术方案/MCP接口规划.md)。

v1.3 工具 schema 增加生图形式、负面提示词、基准提示词、批量提交生图、单条重跑和生图工作流档案动作；`query_drama` 增加生图工作流资源。

## v1.4 增量（2026-11-09，问题库动作）

`write_drama` 动作枚举与工具说明加入问题库三动作：`issues_query`（按项目、集、阶段、类型、等级过滤未关闭问题，返回编号、状态、位置和描述）、`issue_submit`（声明已提交修改，只是主张不关闭）、`issue_merge_request`（带目标编号与理由提出合并申请，状态不变，等回归确认裁决）。工具说明明确两个写动作都不能直接关闭问题，关闭只能由回归确认产生。

## v1.5 增量（2026-11-11，阶段 1—5）

新增第四个工具 `suggestion`，schema 只接受 `query`、`respond`、`confirm` 三个动作：`query` 可按项目、集、阶段、状态、等级、目标对象与轮次过滤，或传 `code` 读详情与事件；`respond` 用 `decision=adopt|reject`，不采纳必须写 `note`；`confirm` 用 `result=confirmed|rejected`。`stage` 枚举只含写剧本、导演设计、转分镜，不声明写提示词。工具说明写明 P0 未确认不得放行、建议不进入问题库统计。桥接新增 `POST /api/drama-mcp/suggestion` 分派；schema 与业务处理分支由 `tests/test_drama_suggestions.py` 校验。

`skill` schema 增加 `action=list|detail|upload|versions`、`parent_skill_id`、`name`、`description`、`body`、`files`、`keywords`、`stage_scope`、`line`、`skill_status`、`status`、`stage`、`category`、`knowledge_id` 等字段，工具说明同步父子技能、组合迭代与按状态/阶段/关键词过滤。技能读取流程写明：先按阶段 list 只看名称和描述，选中后 detail 读全文，再把编号、修订和组合迭代写入采用清单。`write_drama` schema 增加 `line`（阶段审核线）、`used_skills`（文档/提示词采用清单）与 `adopted_source`（文档原文出处声明：原文编号、修订、起止行，由服务端校验后存入）。

## 2026-11-10 增量（上传参数返回约定）

`write_drama` 工具说明在 `upload_document` 原有描述后局部补充：参数检查会一次列出本次可独立确定的目标、文件、版本和修订问题，错误列表在 `error.errors`，逐项给出字段、原因和填写要求，补齐后重新上传。schema、其他工具说明和桥接行为不变，日志仍只写控制服务本地 JSONL，不输出到 stdio。

## 2026-11-12 增量（桥内排队时间）

主线程读到 `tools/call` 时登记单调时钟并与消息一起入队，工作线程出队时计算差值即桥内排队毫秒数；该值经内部请求头 `x-mcp-queue-wait-ms` 随后端调用传递，不进业务载荷和工具参数，对第三方调用方协议无变化。后端由 `mcp_api.py` 读头写入调用日志的 `queue_wait_ms` 字段。`handle`、`tool_call`、`call_backend` 增加可选排队参数，未排队时表现不变。依据[MCP调用监控补齐方案](../../../版本/v1.5/需求说明/MCP调用监控补齐/技术方案/MCP调用监控补齐方案.md)。

## 2026-11-12 增量（凭证 90 分钟与作业提示）

`TOKEN_TTL` 由 2400 秒改为 5400 秒，`skill` 签发的 `rules_token` 与规则详情签发的 `rule_token` 有效期统一为 90 分钟，工具说明中的“40 分钟”同步改为“90 分钟”。`skill` 清单不传 `skill_id` 时也签发 `rules_token`，技能清单为空或 H3 已转为必读规则时仍可取得写前凭证。`write_drama` 工具说明补充：凭证尽量在同一窗口内用完；一轮意见先按根因聚类再批量修改、一次重提；同一素材事实在两段以上重复时先改素材或相位；等待审核期间继续推进后续工作；结果未出前不预防性修改。`query_drama` 工具说明补充：批量提交后按 `review_id` 读单条状态，谁失败先修谁，不必等整批。schema、动作枚举和桥接行为不变。

## 入口与输入输出

启动：

```text
python -m backend.drama.mcp_stdio [--config 配置路径]
```

支持 MCP 方法：

- `initialize`
- `tools/list`
- `tools/call`
- `ping`
- `notifications/initialized`、`notifications/cancelled`

工具调用通过 `POST /api/drama-mcp/skill|query|write|suggestion` 完成；控制服务未运行时返回 `BACKEND_UNAVAILABLE`。

## 处理流程与依赖

- 从 `/api/bootstrap` 获取本机控制令牌，遇到 403 时刷新一次。
- 使用 `httpx.Client` 访问本机控制服务，不监听端口。
- 工具结果以文本 JSON 放入 `content`，`isError` 与业务结果一致。
- 主线程持续读取标准输入并即时处理协议请求（初始化、列工具、ping、通知）；所有工具调用统一交给 8 路并发池执行，不在桥内按读/写或阶段串行。需要串行的事项由后端业务队列控制（同一阶段、同一文档、同一目标、同一审核线），MCP 层只负责及时受理并返回。响应整行加锁写出，入队与出队之间的等待时间仍以请求头传给后端单独计量。这样一次长时间审核只占一个池位，不会阻塞后续查询。
- 工具 schema 声明查询和写入动作、资源、版本、提示词槽位与版本、软删除开关、技能凭证和逐条规则凭证。写入 schema 允许动作自带顶层字段通过，并显式声明 `no`、`duration`、`intro`、`storyboard`、`dialogue`、`prompt`、`draft`、`files`、`format` 等常用字段，避免单条 `create_segment`、`create_prompt`、`create_document` 被 schema 校验误挡；字段取值和业务约束仍由服务端校验。`query_drama` 的 `action=grep` 支持 `keywords`/`q`、`mode`、`regex`、`case_sensitive`、`context_lines`、`resources`、`limit`/`offset` 和标题/正文筛选；查询资源包含文档历史版本、提示词历史版本、知识条目历史版本、参考来源、参考总结、单任务和剪辑映射，不再声明没有数据模型的工作流与工作流版本；素材需求查询支持 `status`、`include_deleted`、`slot`、`type`、`owner` 和 `summary` 汇总。`write_drama` 声明生成、导出、参考抓取、参考总结、提示词槽位/版本/删除（含批量 `delete_prompts`）、`delete_prompt_videos`（删除提示词已生成视频并保留提示词，支持批量）、分镜段删除（含批量 `delete_segments`）、`create_segments` / `create_prompts` 批量新建、`submit_prompt_reviews` / `submit_generations` 批量审核与批量生成、知识条目保存/恢复/删除、工作流档案、运行模式、`upload_document`（配合 `file_path` 读取本机 `.md` 或 `.txt`）、`replace_asset_file`（本机图片/音频换文件）、`delete_asset_request`，以及角色 `ref_images`、提示词 `refs`/`slots` 等字段；批量二采仍不写进工具描述。工具描述说明读取普通规则详情会返回 `rule_token`，文档写操作只回成功摘要，整篇上传支持 `.md` 或 `.txt`、限制 1MB / 200000 字并自动识别 UTF-8/GB18030；文档保存或归档时，`id` 可直接代替 `document_id`。分镜排序声明 `reorder_segments`（`ordered_ids`）、`move_segment`（`to_index`）和 `create_segment` 的 `position`；`no` 与 `order` 同步派生，插入后统一重编；查询分镜段默认按 `order`，可用 `sort=order|no`。查询分镜列表支持按 `episode_id` 读一集或按 `project_id` 跨集读取，提示词列表支持按 `segment_id`、`episode_id` 或 `project_id` 过滤，摘要带项目、集和分镜段归属。
- 工具说明包含 `create_segments` / `create_prompts` 的最小调用示例：分段数组每项可传 `duration`、`intro`、`storyboard`、`dialogue`、`refs`、`position`；提示词数组每项可传 `pid`、`intro`、`refs`、`slots`，`prompt` 留空，正文随后整篇上传。`rules_token` 和 `rule_tokens` 都放请求顶层；`create_segments` 不要求 `rules_token`，`create_prompts` 要求；`rule_tokens` 按项目对应任务的创作前必读规则决定是否必填，删除分镜段和提示词不需要规则凭证。删除支持批量：`delete_segments`（`segment_ids`）、`delete_prompts`（`prompt_ids`）、`delete_prompt_videos`（`prompt_ids`，也支持单条 `prompt_id`），最多 100 条，返回 `deleted`、`skipped`、`failed` 和 `count`；批量能力覆盖新建、删除、审核和生成，单条修改仍逐条调用。`delete_segment` 带 `force` 会软删除该段全部提示词并解除素材需求和时间线关联，生成的视频文件不删除；不带 `force` 且仍有提示词或视频时返回 `REFERENCED`。`select_prompt` 用 `segment_id` 加 `prompt_id` 或 `pid` 指定提示词，二者同时传时必须一致。生成接口声明 `wait` 和 `wait_seconds`，单条和批量都默认只入队返回，显式传 `wait=true` 才等待结论。
- 生成工具提供单条 `submit_generation` / `generate_prompt` 和批量 `submit_generations`，单独审核提供 `submit_prompt_review` / `submit_prompt_reviews`。批量按 `prompt_ids`（优先）或 `segment_ids` 取各段选中提示词逐条提交到同一审核队列，由多个审核线程并行处理不同提示词，默认 `wait=false`，返回 `count`、`queued`、`reviewing`、`passed`、`failed`、`skipped`、`error` 和 `items`；单条失败、已有视频或编号不存在只记入对应项，不影响整批。提交先进入“最后检查”：先核对审核状态，未审核过的内容自动先提交一次审核，审核通过才入队；单条默认也只入队并立即返回 `reviewing` 和 `review_id`，显式 `wait=true` 才挂起等结论；等待秒数由 `wait_seconds` 控制，单条默认 900、最大 1800，批量是整批总预算。查询工具说明提示词摘要和详情带 `review`，并提供 `prompt_review` 资源按提示词读取审核历史。审核通过自动入队，不通过返回原因，累计两次后第三次不同内容跳过审核；接口报错记 `error`、不消耗次数，同一内容再提交可重试，或传 `allow_error=true` 直接生成。
- 桥接 HTTP 超时固定覆盖 1800 秒审核等待上限；MCP 客户端自身的调用超时仍需允许同样的等待时间，否则会先于桥接断开。

## 约束、异常与日志

- 不缓存旧结果。
- 不返回控制令牌、绝对路径或堆栈。
- 控制服务不可用时返回可重试错误。
- 未识别的工具或 MCP 方法返回协议错误。

## 验证与限制

与 `tests/test_drama_mcp.py` 共用同一套业务接口；`test_tool_schema_matches_dispatch` 检查 schema 与处理分支一致，`test_drama_api_full.py` 逐个调用全部 MCP 路由。stdio 协议本身尚未做真实 MCP 客户端联调。

当前仍声明但未实现的动作只剩 `replace_timeline_clip` 等外部剪辑动作；调用会返回 `NOT_IMPLEMENTED` 或明确业务错误。

## v1.2 增量（2026-11-04）

`skill`、`query_drama`、`write_drama` schema 增加原文文档、范围读取、改编进度、来源引用、创作任务、审核资料包、阶段审核、声音方案资源与动作；补充 `creation_task_id`、`stage`、`ranges`、`review_stages`、`time_basis`、`clip_ids` 等字段。声音片段补齐 `start_ms`、`end_ms`、`start`、`end`、`duration_ms`、`anchor`、`end_anchor`、`category`、`target_duration_ms` 等字段，并允许把时间字段放进 `clip` 对象由服务端展开；写入动作增加 `generate_sound_prompt`、`submit_sound_generation(s)`、`apply_sound_candidate`、`cancel_sound_generation`。`test_tool_schema_matches_dispatch` 与实际处理分支保持一致；真实 MCP 客户端仍未联调。

规则按题材分类适用后，`skill` schema 增加 `project_id`，分类技能必须携带；`query_drama` 增加 `category` 筛选和 `category_catalog` 资源；`write_drama` 的知识条目写入增加 `scope_mode`、`categories`，旧 `scope` 仍可传但会返回升级提示。工具说明提示分类规则详情需要项目、不适用会拒绝，避免只改参数名而仍按旧项目范围匹配。

流程状态与开工：`query_drama` 增加 `workflow_status` 资源，返回项目五层资料、素材、审核状态和下一步建议；增加 `prepare` 开工动作，一次返回阶段凭证、必读规则全文与阅读口径、技能清单、本集与项目全局文档索引、可参考清单、可补写的集、其他集同阶段文档编号和结构摘要。`prepare` 参数增加 `purpose`（`create` 新增 / `edit` 修改，缺省按修改），工具说明写明新增用途只写剧本、覆盖还没有导演设计稿的集。`write_drama` 增加顶层 `credential` 字段，上传四阶段正文和提交阶段审核时校验；`used_documents` 支持可参考清单序号、资料编号和带 `note` 的借鉴说明。`required_credentials` 资源返回 `ACTION_DISABLED`，技能与规则详情的工具说明不再声明签发凭证。

分镜稿同步：`write_drama` 增加 `sync_storyboard` 动作和可选 `segment_snapshot` 字段，用于结构化分镜段改动后整篇更新分镜稿正文并对齐段号/时长；传入快照与实际分镜段不一致时返回 `STORYBOARD_SYNC_CONFLICT`。`id` 可直接代替 `document_id`。（该项自 2026-11-14 起被“四阶段正文只收整篇上传”取代，见文末同名增量；`sync_storyboard` 已从动作枚举移除，旧调用返回 `ACTION_DISABLED`。）

素材需求：`write_drama` 增加 `link_asset_request` 动作，把未响应的素材需求链接到一条提示词并指定槽位；`create_asset_request` 的说明补充写剧本、导演设计、转分镜可先登记需求且槽位可暂不填，写提示词时可直接带 `prompt_ids` 挂到提示词，或链接已有未响应需求。工具说明同时提示：未响应占位素材没有文件，生成前会提示，不能编造参考图；写提示词前可先按项目和 `status=pending` 查询未响应需求。

声音素材需求的工具说明与现有业务分类一致。新增前先按项目查素材和待响应需求，按角色、用途、文本和镜头覆盖复用。可复用的声线参考选「角色声音」，独立音频文件仍可作为「配音」素材，两类均需指定所属角色。逐句后配时间安排在「本集声音设计」维护，心声用「旁白」，补角色、原句、演法、音色引用和时间锚点。配乐、环境底声和后配音效也在此登记，后配对白与旁白不提交当前音频生成工作流。待响应记录可原位修正分类，已有覆盖的重复需求可用取消动作保留记录。本次只调整工具说明和分类字段提示，服务端校验与处理方式沿用现有实现。

## 2026-11-07 增量

`write_drama` 动作枚举增加 `submit_prompt_review`，工具说明单独描述“单独提交审核，只审不生成”及其与 `submit_generation` 的复用关系：提交生成前会先核对审核状态并自动补审，单独审核通过且内容未变时提交生成直接入队。未改真实 MCP 客户端联调边界。

同日增量：schema 增加 `image_no`（string/null，maxLength 20；每条素材需求必填，含声音类）、`depends_on`（数组，含 `image_no`/`relation`）和 `main_image`（主参考编号，只认一张，不能是本图或声音素材编号）以及 `requests`（批量建素材需求）；工具说明声明素材编号同段唯一、依赖指向不存在/歧义/声音编号会被拒绝、声音素材不设依赖、同批前向依赖放行、编号与参考随素材入库，并声明 `gen_prompt` 的中括号加编号引用写法（如 `[room-n]`）。

同日增量（工具体验）：动作枚举增加 `submit_prompt_reviews` 和 `submit_generations`；`prompt_ids`、`segment_ids` 说明同时覆盖批量审核/生成，`wait` 说明区分单条默认等待和批量默认只排队。工具说明补充 `no` 与 `order` 同步派生、插入/重排/删除后的重编行为，`upload_document` 上限改 1MB / 200000 字，并把素材 `type` 与各类型 `cat1` 的允许值写进说明，错误仍附 `allowed_values`。

## 2026-11-08 增量（行级编辑字段兼容）

行级编辑 schema 增加 `text`（`replace_line` 的替换文本，等价 `content`）和 `line`（等价 `line_no`），并在 `operation`、`line_no` 说明中写明 `replace_text` 可省略行号、按 `old_text` 在全文定位；改几个字优先用 `replace_text`，不再要求整篇 `upload_document`。（该项自 2026-11-14 起被“四阶段正文只收整篇上传”取代，见文末同名增量；`edit_document` 已从动作枚举移除，旧调用返回 `ACTION_DISABLED`，整篇修改须走 `upload_document`。）

## 2026-11-09 增量（等待审核时协议请求不再被堵塞）

此前所有请求在同一循环里逐条处理，`submit_prompt_reviews` 带 `wait=true` 等待审核结论时（常见 600 秒），整个 stdio 服务无法应答客户端的“列工具”请求；MCP 客户端每次调用工具前都要先列工具，60 秒超时后报 `list tools failed`（6003），同一窗口内其他工具调用也一并失败，直到审核等待结束才一次性吐出迟到的响应。现改为主线程负责协议请求、单个工作线程按顺序执行工具调用，列工具和初始化在等待审核期间仍能立即返回；审核等待时长、工具调用顺序和业务结果不变。


## 2026-11-14 增量（全并发与四阶段正文只收上传）

- 原实现只有一个工作线程，所有工具调用按到达顺序串行；一次阶段审核等待约 90 秒时，后续项目查询会排在同一个队列里，表现为“查项目很慢”。中间版本曾按读 4、写 1 分池，仍会让长审核占满写线程。
- 现在所有工具调用统一进入 8 路并发池，桥内不再按读/写或阶段串行；需要串行的事项交给后端业务队列（`work_group_key`、审核线程池与目标锁），MCP 只负责及时受理。stdout 仍整行加锁写出。
- 长动作的默认等待改为“只入队返回”：阶段审核、自动审核、单独提示词审核和提交生成在未显式传 `wait` 时都立即返回编号与 `queued`/`reviewing`；传 `wait=true` 才挂起等结论。
- 四个阶段（剧本、导演设计、分镜稿、提示词）的正文改为只接受整篇上传覆盖：`edit_document`（限这三类文档）、`sync_storyboard`、`restore_document_revision`、`edit_prompt`、`restore_prompt_revision` 从动作枚举移除，旧调用返回 `ACTION_DISABLED`；`create_document` 与 `create_prompt(s)` 只建空壳，带正文返回 `UPLOAD_REQUIRED`；`upload_document` 接受 `.md` 和 `.txt`。知识库行级编辑、保存版本、槽位、素材、角色、参考库等动作不变。
- 原文检索：`query_drama` 的 `action=grep` 在显式指定 `source_document` 资源时把原文正文一并纳入扫描，可用 `source_ids`/`document_ids`/`source_document_ids` 限定文件、`line_start`/`line_end` 限定行号闭区间、`episode` 按集定位、`title_contains` 过滤标题；返回按文件分组的命中，并带 `source_search` 汇总（扫描文件与行数、未登记集范围的跳过数、文件不存在、是否截断和空结果原因）。不指定原文资源时默认不扫原文，保持原有行为。
- 冒烟验证：`initialize`、`tools/list`、`query_drama` 查询蒲公英女孩项目均正常返回；项目查询本身耗时在毫秒级。已在运行的 stdio 桥进程需要重连或重启 MCP 服务后才会加载新代码。

## 2026-11-14 增量（建图片素材需求必须填生图字段）

- `gen_mode` 字段说明由“存量需求可空”改为“创建图片类需求时必须选择，仅历史存量可空”，避免调用方把必填项留到提交生图前才补。
- `main_image` 说明补充“图生图和参考生图必填，文生图可空”。
- `write_drama` 工具说明的素材需求段补充：图片类创建时必须同时填生成提示词、生图形式、主参考和负面提示词（2026-11-21 起三种生图形式都要填，此前只要求参考生图）；提示词正文提到依赖哪张图不算字段已填。
- 只改工具说明和字段说明，不新增校验；业务错误仍由控制服务在创建或提交阶段返回。

## 2026-11-14 增量（写入不再默认提交审核）

- `review` 字段说明改为：所有四阶段写入省略时默认只保存、不提交审核，需要审核时显式传 `review=true`，或不传 `review` 改用 `submit_stage_review` 显式提交；`false` 只保存。
- `write_drama` 工具说明的相应句子同步改为“默认只保存、不提交审核；需要审核时显式传 review=true，或改用 submit_stage_review 提交”，避免与后端默认行为不一致。
- 已运行的 stdio 桥进程需重连或重启 MCP 服务后才会加载新的工具说明。

## 2026-11-15 增量（额度用尽后的收尾提示）

`write_drama` 工具说明在阶段审核段落局部补充：每个阶段的矩阵与回归额度用完后，返回里 `rounds_exhausted=true`、`can_submit_review=false`，`next_action` 写明下一步；此时不再调用审核模型，剩余问题只作记录、不再要求收敛，正文仍可整篇上传，但不要再提交审核，直接进入下一阶段，再次提交只返回同一结束结论。schema 与桥接行为不变。

## 2026-11-15 增量（建议可见性与批量响应）

- `suggestion` schema 的动作枚举增加 `batch_respond`，新增 `responses` 数组（最多 100 条，每项 `code`、`decision`、`note`，可带 `change_note`）；工具说明写明逐条返回 `updated`、`skipped`、`failed`，拒绝仍必须写理由，已进入终态的建议跳过，编号不得重复。
- `write_drama` 动作枚举增加 `issue_batch_submit`，新增 `issue_items` 数组（最多 100 条，每项 `issue_id` 或 `id`、可选 `note`）；工具说明写明逐条返回结果、已关闭或已合并的问题跳过，语义仍是声明已修改，不直接关闭问题。
- `write_drama` 与 `query_drama` 的工具说明补充：阶段审核提交和建议线结果直接带本轮建议、未确认建议清单与统计，读 `stage_review` 单条同样直接返回这些字段，不需要再查建议库。
- schema 与业务处理分支的一致性由 `tests/test_drama_suggestions.py`、`tests/test_drama_issues.py` 和 `test_tool_schema_matches_dispatch` 校验。

## 2026-11-18 重要坑位（最后检查不是知识条目的 type）

`review_stages` 参数说明已明确：最后检查没有独立 type，写入时仍须同时提交 `tasks=['最后检查']`；页面把最后检查显示为类型只是展示层映射，MCP 字段和存储口径不变。详见 `doc/私有配置/数据库连接与表结构说明.md` 的“最后检查规则的存储口径（重要坑位）”。

## v1.6 增量（文档归属参数，2026-11-18）

- `QUERY_SCHEMA` 新增 `scope`（`all`/`episode`/`project`），用于文档列表按归属筛选；工具说明写明与 `episode_id` 同传时先按集收窄再按归属过滤，摘要和详情带 `scope`/`scope_label`。
- `WRITE_SCHEMA` 的动作枚举增加 `set_document_scope`，新增 `scope` 字段（`episode` 集内 / `project` 项目全局），`episode_id` 说明补充“项目全局时不传”。
- `write_drama` 工具说明局部补充：归属用 `set_document_scope`（`document_id`、`scope`、集内再传 `episode_id`、`expected_version`、`expected_revision`）修改，不要求规则凭证，四阶段文档也可用，归属变更不触发新审核。
- schema 与业务处理分支的一致性由 `tests/test_drama_scope.py`、`tests/test_drama_api_full.py` 和 `test_tool_schema_matches_dispatch` 校验。

## v1.6 增量（文档与规则启停用，2026-11-18）

- `WRITE_SCHEMA` 新增 `enabled` 布尔字段：文档与规则编辑可传，说明写清停用后不进列表/流程状态/审核资料包、详情仍可读并标注、阶段文档不可停用、技能条目用 `skill_status`。
- `query_drama` 工具说明局部补充：停用的文档和规则不出现在列表，按编号详情仍可读并带 `enabled`/`enabled_label`。
- `write_drama` 工具说明局部补充：`edit_document` / `edit_knowledge_item` 传 `enabled` 启停用。
- 校验见 `tests/test_drama_enabled.py`。

## v1.6 增量（生图风格与负面提示口径，2026-11-21）

- `negative_prompt` 字段说明由“参考生图的负面提示词；其他形式忽略”改为“文生图、图生图、参考生图三种形式都要填写”，并写明先写项目画面风格的风格负面、再接本图排除项。
- `write_drama` 工具说明的素材需求段同步改为三种生图形式都要填 `negative_prompt`；`requests` 数组字段说明补上 `gen_mode` 和 `negative_prompt`。

## 2026-11-23 增量（中文编码兼容）

- `main()` 入口最早处把输入输出固定成 UTF-8，不跟随窗口代码页；协议仍为 UTF-8 JSON，`ensure_ascii=False` 与原子写出行不变。
- 只改字段与工具说明，不新增校验；三种形式实际都写入画布负面节点，由控制服务和生图注入实现。

## v1.6.2 增量（项目知识中心 P0，2026-12-11）

- `QUERY_SCHEMA`：`resource` 枚举增加 `kb`，`action` 增加 `directory/state/relations`（`detail/search` 已有）；新增 `keyword`、`category_id`、`resource_id`、`point`（`start/end`）、`per_page` 字段（`project_id/episode_id/page/id` 已有，复用）。
- `WRITE_SCHEMA`：动作枚举增加 10 个知识中心动作（`kb_save_category`、`kb_save_field`、`kb_save_resource`、`kb_save_relation`、`kb_publish_state`、`kb_rewrite_preview`、`kb_rewrite_apply`、`kb_delete`、`kb_delete_preview`、`kb_batch`）；新增与服务入参同名的 `category_id`、`field_id`、`resource_id`、`code`、`media`、`doc_link`、`doc_id`、`required`、`allow_unspecified`、`options`、`values`、`operations`、`aliases`、`summary`、`point` 字段（`from_id/to_id/label/description/kind/name/type/order/version/id/episode_id` 已有，复用）。
- 校验见 `tests/test_drama_kb.py`；`tests/test_drama_mcp.py` 35 项无回归。

## v1.6.2 增量（运行主控台）

- `WRITE_SCHEMA`：动作枚举增加 `abandon_run`、`rerun_stage`；新增 `run_id`（被叫停轮次编号）、`episode_no`（按集号指定集）、`adopted_revision`（重跑指定旧版修订）、`downstream`（等新版或继续旧版，二选一）、`preview_only`（只预览影响不执行）字段（`reason`、`stage`、`project_id`、`conversation` 按需复用）。
- `QUERY_SCHEMA`：新增 `conversation` 字段，`workflow_status` 按对话过滤运行一览。
- 校验见 `tests/test_drama_console.py`；`tests/test_drama_mcp.py` 的 schema 与分派一致性用例同步覆盖新动作。
