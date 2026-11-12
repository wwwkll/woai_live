# mcp_stdio.py - 把短剧 MCP 工具调用桥接到本机控制服务

代码路径：`backend/drama/mcp_stdio.py`。
适用业务版本：v1.1。
状态：已实现（stdio 桥）。

## 职责与需求依据

标准 MCP stdio 服务，把 `skill`、`query_drama`、`write_drama`、`suggestion` 四个工具调用转发到本机控制服务的 `/api/drama-mcp`。只负责 JSON-RPC、工具描述和传输，不实现业务。

依据：[v1.1 MCP 接口规划](../../../版本/v1.1/技术方案/MCP接口规划.md)。

v1.3 工具 schema 增加生图形式、负面提示词、基准提示词、批量提交生图、单条重跑和生图工作流档案动作；`query_drama` 增加生图工作流资源。

## v1.4 增量（2026-11-09，问题库动作）

`write_drama` 动作枚举与工具说明加入问题库三动作：`issues_query`（按项目、集、阶段、类型、等级过滤未关闭问题，返回编号、状态、位置和描述）、`issue_submit`（声明已提交修改，只是主张不关闭）、`issue_merge_request`（带目标编号与理由提出合并申请，状态不变，等回归确认裁决）。工具说明明确两个写动作都不能直接关闭问题，关闭只能由回归确认产生。

## v1.5 增量（2026-11-11，阶段 1—5）

新增第四个工具 `suggestion`，schema 只接受 `query`、`respond`、`confirm` 三个动作：`query` 可按项目、集、阶段、状态、等级、目标对象与轮次过滤，或传 `code` 读详情与事件；`respond` 用 `decision=adopt|reject`，不采纳必须写 `note`；`confirm` 用 `result=confirmed|rejected`。`stage` 枚举只含写剧本、导演设计、转分镜，不声明写提示词。工具说明写明 P0 未确认不得放行、建议不进入问题库统计。桥接新增 `POST /api/drama-mcp/suggestion` 分派；schema 与业务处理分支由 `tests/test_drama_suggestions.py` 校验。

`skill` schema 增加 `action=list|detail|upload|versions`、`parent_skill_id`、`name`、`description`、`body`、`files`、`keywords`、`stage_scope`、`line`、`skill_status`、`status`、`stage`、`category`、`knowledge_id` 等字段，工具说明同步父子技能、组合迭代与按状态/阶段/关键词过滤。`write_drama` schema 增加 `line`（阶段审核线）与 `used_skills`（文档/提示词采用清单）。

## 2026-11-10 增量（上传参数返回约定）

`write_drama` 工具说明在 `upload_document` 原有描述后局部补充：参数检查会一次列出本次可独立确定的目标、文件、版本和修订问题，错误列表在 `error.errors`，逐项给出字段、原因和填写要求，补齐后重新上传。schema、其他工具说明和桥接行为不变，日志仍只写控制服务本地 JSONL，不输出到 stdio。

## 2026-11-12 增量（桥内排队时间）

主线程读到 `tools/call` 时登记单调时钟并与消息一起入队，工作线程出队时计算差值即桥内排队毫秒数；该值经内部请求头 `x-mcp-queue-wait-ms` 随后端调用传递，不进业务载荷和工具参数，对第三方调用方协议无变化。后端由 `mcp_api.py` 读头写入调用日志的 `queue_wait_ms` 字段。`handle`、`tool_call`、`call_backend` 增加可选排队参数，未排队时表现不变。依据[MCP调用监控补齐方案](../../../版本/v1.5/需求说明/MCP调用监控补齐/技术方案/MCP调用监控补齐方案.md)。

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
- 主线程持续读取标准输入并即时处理协议请求（初始化、列工具、ping、通知）；工具调用交给单一工作线程按到达顺序串行执行，响应整行加锁写出。这样等待审核等长调用不会堵塞列工具请求，工具调用之间仍保持原有顺序；入队与出队之间的等待时间会以请求头传给后端单独计量。
- 工具 schema 声明查询和写入动作、资源、版本、行级编辑字段、提示词槽位与版本、软删除开关、技能凭证和逐条规则凭证。写入 schema 允许动作自带顶层字段通过，并显式声明 `no`、`duration`、`intro`、`storyboard`、`dialogue`、`prompt`、`draft`、`files`、`format` 等常用字段，避免单条 `create_segment`、`create_prompt`、`create_document` 被 schema 校验误挡；字段取值和业务约束仍由服务端校验。`query_drama` 的 `action=grep` 支持 `keywords`/`q`、`mode`、`regex`、`case_sensitive`、`context_lines`、`resources`、`limit`/`offset` 和标题/正文筛选；查询资源包含文档历史版本、提示词历史版本、知识条目历史版本、参考来源、参考总结、单任务和剪辑映射，不再声明没有数据模型的工作流与工作流版本；素材需求查询支持 `status`、`include_deleted`、`slot`、`type`、`owner` 和 `summary` 汇总。`write_drama` 声明生成、导出、参考抓取、参考总结、提示词槽位/版本/删除（含批量 `delete_prompts`）、`delete_prompt_videos`（删除提示词已生成视频并保留提示词，支持批量）、分镜段删除（含批量 `delete_segments`）、`create_segments` / `create_prompts` 批量新建、`submit_prompt_reviews` / `submit_generations` 批量审核与批量生成、知识条目保存/恢复/删除、工作流档案、运行模式、`upload_document`（配合 `file_path` 读取本机 `.md`）、`replace_asset_file`（本机图片/音频换文件）、`delete_asset_request`，以及角色 `ref_images`、提示词 `refs`/`slots` 等字段；批量二采仍不写进工具描述。工具描述说明读取普通规则详情会返回 `rule_token`，文档写操作只回成功摘要，整篇上传只支持 `.md`、限制 1MB / 200000 字并自动识别 UTF-8/GB18030；编辑、保存、归档或恢复文档时，`id` 可直接代替 `document_id`。分镜排序声明 `reorder_segments`（`ordered_ids`）、`move_segment`（`to_index`）和 `create_segment` 的 `position`；`no` 与 `order` 同步派生，插入后统一重编；查询分镜段默认按 `order`，可用 `sort=order|no`。查询分镜列表支持按 `episode_id` 读一集或按 `project_id` 跨集读取，提示词列表支持按 `segment_id`、`episode_id` 或 `project_id` 过滤，摘要带项目、集和分镜段归属。
- 工具说明包含 `create_segments` / `create_prompts` 的最小调用示例：分段数组每项可传 `duration`、`intro`、`storyboard`、`dialogue`、`refs`、`position`；提示词数组每项可传 `pid`、`intro`、`prompt`、`refs`、`slots`。`rules_token` 和 `rule_tokens` 都放请求顶层；`create_segments` 不要求 `rules_token`，`create_prompts` 要求；`rule_tokens` 按项目对应任务的创作前必读规则决定是否必填，删除分镜段和提示词不需要规则凭证。删除支持批量：`delete_segments`（`segment_ids`）、`delete_prompts`（`prompt_ids`）、`delete_prompt_videos`（`prompt_ids`，也支持单条 `prompt_id`），最多 100 条，返回 `deleted`、`skipped`、`failed` 和 `count`；批量能力覆盖新建、删除、审核和生成，单条修改仍逐条调用。`delete_segment` 带 `force` 会软删除该段全部提示词并解除素材需求和时间线关联，生成的视频文件不删除；不带 `force` 且仍有提示词或视频时返回 `REFERENCED`。`select_prompt` 用 `segment_id` 加 `prompt_id` 或 `pid` 指定提示词，二者同时传时必须一致。生成接口声明 `wait` 和 `wait_seconds`，单条默认等待审核结论，批量默认只排队返回。
- 生成工具提供单条 `submit_generation` / `generate_prompt` 和批量 `submit_generations`，单独审核提供 `submit_prompt_review` / `submit_prompt_reviews`。批量按 `prompt_ids`（优先）或 `segment_ids` 取各段选中提示词逐条提交到同一审核队列，由多个审核线程并行处理不同提示词，默认 `wait=false`，返回 `count`、`queued`、`reviewing`、`passed`、`failed`、`skipped`、`error` 和 `items`；单条失败、已有视频或编号不存在只记入对应项，不影响整批。提交先进入“最后检查”：先核对审核状态，未审核过的内容自动先提交一次审核，审核通过才入队；默认等待审核结论：审核不通过直接返回问题项，超时或传 `wait=false` 时返回 `reviewing` 和 `review_id`；等待秒数由 `wait_seconds` 控制，单条默认 900、最大 1800，批量是整批总预算。查询工具说明提示词摘要和详情带 `review`，并提供 `prompt_review` 资源按提示词读取审核历史。审核通过自动入队，不通过返回原因，累计两次后第三次不同内容跳过审核。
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

流程状态与凭证自描述：`query_drama` 增加 `workflow_status` 和 `required_credentials` 资源。`workflow_status` 返回项目五层资料、素材、审核状态和下一步建议；`required_credentials` 按项目和阶段列出需要读取的规则、获取方式与 `rules_token`/`rule_tokens` 的顶层放置要求。写操作缺少凭证时，错误附带缺失规则清单和放置提示；schema 与工具说明同步声明这些资源。

分镜稿同步：`write_drama` 增加 `sync_storyboard` 动作和可选 `segment_snapshot` 字段，用于结构化分镜段改动后整篇更新分镜稿正文并对齐段号/时长；传入快照与实际分镜段不一致时返回 `STORYBOARD_SYNC_CONFLICT`。`id` 可直接代替 `document_id`。

素材需求：`write_drama` 增加 `link_asset_request` 动作，把未响应的素材需求链接到一条提示词并指定槽位；`create_asset_request` 的说明补充写剧本、导演设计、转分镜可先登记需求且槽位可暂不填，写提示词时可直接带 `prompt_ids` 挂到提示词，或链接已有未响应需求。工具说明同时提示：未响应占位素材没有文件，生成前会提示，不能编造参考图；写提示词前可先按项目和 `status=pending` 查询未响应需求。

## 2026-11-07 增量

`write_drama` 动作枚举增加 `submit_prompt_review`，工具说明单独描述“单独提交审核，只审不生成”及其与 `submit_generation` 的复用关系：提交生成前会先核对审核状态并自动补审，单独审核通过且内容未变时提交生成直接入队。未改真实 MCP 客户端联调边界。

同日增量：schema 增加 `image_no`（string/null，maxLength 20；每条素材需求必填，含声音类）、`depends_on`（数组，含 `image_no`/`relation`）和 `main_image`（主参考编号，只认一张，不能是本图或声音素材编号）以及 `requests`（批量建素材需求）；工具说明声明素材编号同段唯一、依赖指向不存在/歧义/声音编号会被拒绝、声音素材不设依赖、同批前向依赖放行、编号与参考随素材入库，并声明 `gen_prompt` 的中括号加编号引用写法（如 `[room-n]`）。

同日增量（工具体验）：动作枚举增加 `submit_prompt_reviews` 和 `submit_generations`；`prompt_ids`、`segment_ids` 说明同时覆盖批量审核/生成，`wait` 说明区分单条默认等待和批量默认只排队。工具说明补充 `no` 与 `order` 同步派生、插入/重排/删除后的重编行为，`upload_document` 上限改 1MB / 200000 字，并把素材 `type` 与各类型 `cat1` 的允许值写进说明，错误仍附 `allowed_values`。

## 2026-11-08 增量（行级编辑字段兼容）

行级编辑 schema 增加 `text`（`replace_line` 的替换文本，等价 `content`）和 `line`（等价 `line_no`），并在 `operation`、`line_no` 说明中写明 `replace_text` 可省略行号、按 `old_text` 在全文定位；改几个字优先用 `replace_text`，不再要求整篇 `upload_document`。

## 2026-11-09 增量（等待审核时协议请求不再被堵塞）

此前所有请求在同一循环里逐条处理，`submit_prompt_reviews` 带 `wait=true` 等待审核结论时（常见 600 秒），整个 stdio 服务无法应答客户端的“列工具”请求；MCP 客户端每次调用工具前都要先列工具，60 秒超时后报 `list tools failed`（6003），同一窗口内其他工具调用也一并失败，直到审核等待结束才一次性吐出迟到的响应。现改为主线程负责协议请求、单个工作线程按顺序执行工具调用，列工具和初始化在等待审核期间仍能立即返回；审核等待时长、工具调用顺序和业务结果不变。
