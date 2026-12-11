# mcp_api.py - 实现短剧 MCP 的技能、查询、写入与建议工具

代码路径：`backend/drama/mcp_api.py`。
适用业务版本：v1.1；v1.6 增加文档归属查询与修改归属动作；v1.6.2 增加项目知识中心 P0 查询与写入。
状态：已实现（核心资源、提示词槽位与版本、软删除、生成队列、参考库、导出、文档归属、知识中心目录与读写）。

## 职责与需求依据

短剧 MCP 提供场地机位与机位图片登记、修改及作废，保留历史和失效原因。人物档案原声可通过 `voice_audio` 查看文件、语气和场合；`render_voice_reverb` 处理已采用原声并保存独立音轨。原阶段审核提交交接给 DeepSeek Harness，采用版本已有回执时返回其状态。

短剧 MCP 注册时加载 [v1.6.2 工作流配置](../../config/drama-pipeline.json.md)。`query_drama` 的 `get_workflow` 返回开工方式、工序、依赖、输入、交付和审核配置，供 DeepSeek Harness 与其他主 Agent 读取。取定义只读取内存结果，无需打开数据库事务。`prepare_workflow` 校验采用资料的归属、修订和范围，核对起始工序的适用规则并返回其修订号。缺资料、缺规则或规则匹配不唯一时列出具体缺项。接口在调用时读数据，不写业务记录。验证见 `tests/test_drama_pipeline.py`。

采用剧本进入新版导演流程时，开工查询同时核对艺术创作、正式导演和独立审核所用的规则，返回对应条目与修订号。

同一路由按启动时的工作流配置注册 [导演派工和回执](pipeline_runs.py.md)。Harness 对话开工后订阅事件并领取任务；角色、版本、审核和放行由工作流服务核对。通用 MCP 的工作流和资料查询保持独立入口。

白模工具可登记模型及机位截图核对记录、按场读取来源链。转分镜开工和阶段凭证提交核放行，生图开工核采用分镜中的完整交接表。

进入物理世界整理后，转分镜开工要求查漏报告通过且采用文档版本相符。生图开工核对同份分镜中的制作交接，并按所选视频工作流返回生成段时长限制。MCP 提供提交查漏结果、登记关键帧和按集读取待处理图片意见。

按集开工支持物理世界整理和生图。开工分别核对采用的导演设计稿和分镜稿，返回配置适用的规则、技能和读写步骤。统一工作流的 `prepare_workflow` 支持采用导演稿，以同一配置核对所用的剧本修订及物理世界整理和审核规则。场次的查询、新建、更新复用已有短剧服务，分镜段摘要返回场次归属。

短剧 MCP 的业务实现，向本机 MCP 桥提供四个工具：

- `skill`：从规则库读取当前项目题材分类适用的 `type=skill` 知识条目，返回技能主体和子文件；读取不签发凭证；分类技能必须携带 `project_id`；
- `query_drama`：查询项目、集、文档、分镜、提示词、素材需求、角色、素材、知识条目、工作流档案和知识中心；
- `write_drama`：新建、保存、选中提示词、素材需求回填、知识绑定、工作流档案、运行模式、知识中心目录与读写和整篇 `.md`/`.txt` 上传；
- `suggestion`：审核建议线的查询、响应与确认，与缺陷问题库分开。

除 `upload_document` 只读本机 `.md` 或 `.txt` 外，不接收文件、不写文件、不执行脚本，不修改直播 MCP 的工具面。

依据：[v1.1 MCP 接口规划](../../../版本/v1.1/技术方案/MCP接口规划.md)。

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
- 日志经 `backend/diagnostics.py` 的白名单与轮转写入，不记录正文、完整请求响应、凭据、密钥、绝对路径或堆栈，不写 MySQL，不新增定时查询，也不输出到 MCP stdio 标准输出。日志写入失败只提示本地日志异常，不改写业务结果。
- 验证：`tests/test_drama_mcp.py` 覆盖多项参数一次返回、重复目标、无写入副作用、补齐后上传成功、调用开始/完成关联、错误码与响应大小、等待字段只在实际等待时出现、日志不含正文和路径。

## v1.4 问题库增量（2026-11-09）

接入 [issues.py](issues.py.md) 的问题库，写入工具新增三个独立事务动作（问题库实例由 [main.py](../main.py.md) 注入，未启用时返回 `NOT_IMPLEMENTED`）：

- `issues_query`：按项目、集、阶段、类型、等级查询问题，默认只返回未关闭状态（open、submitted、reopened、uncertain），供修复方提交修改前知道要改什么；不返回合并请求明细。
- `issue_submit`：修复方声明已提交修改，只改状态为“已主张修改”，不关闭问题——关闭只能由回归确认裁决。
- `issue_merge_request`：修复方对疑似同一事实的问题提出合并申请（带上目标问题编号与理由），状态不变，等回归确认裁决；缺目标编号返回 `INVALID_ARGUMENT`。

MCP 不能关闭问题、不能裁决合并；裁决入口只在后台 REST `/api/drama/issues*`（由 issues.py 注册）。

## v1.5 增量（2026-11-11，阶段 1—5）

接入 [suggestions.py](suggestions.py.md) 的建议库，新增独立工具 `suggestion`（不由 `query_drama`/`write_drama` 承载，与“提交方式分开”一致）：`query` 按项目、集、阶段、状态、等级、目标对象与轮次过滤，返回按阶段和状态分组的建议、总数与放行统计；`respond` 由修改方采纳（adopt）或不采纳（reject，必须写理由）；`confirm` 由回归审核确认（confirmed）或退回修改（rejected）。建议库实例由 [main.py](../main.py.md) 注入，未启用时返回 `NOT_IMPLEMENTED`。建议与问题分开统计，`issues_query` 不会返回建议；P0 未确认时统计标记放行受阻。建议线提示词、建议回归与两轮矩阵已接入阶段审核；confirm 的调用方身份仍未做凭据校验，只记录 operator。

`skill` 工具支持 `list`、`detail`、`upload`、`versions` 四个动作（不传 action 时保持旧行为）。开工和清单与 Harness 派工共用阶段、题材及启用状态判断，清单返回 `description` 和适用阶段。带创作任务编号时使用该任务的实际项目和阶段，列出适用的已启用技能，读取正文时同样核对。未绑定任务的清单支持关键词和状态筛选，默认只返回已启用条目，并提供父子摘要。详情返回正文、附属文件和版本信息。上传支持父级、关键词、适用阶段、审核线和状态，主或子技能编辑触发组合迭代。版本查询返回条目修订和组合快照。技能编号保持稳定，读取方式为按需参考和摘要。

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

`query` 支持 `scopes`、`context`、`prepare`、`list`、`detail`、`search`、`grep`、`tree`；当前实现的资源：`project`、`episode`、`document`、`document_revision`、`segment`、`prompt`、`prompt_revision`、`prompt_review`、`asset_request`、`role`、`asset`、`knowledge_item`、`knowledge_revision`、`workflow_profile`、`generation_queue`、`reference_task`、`reference_episode`、`reference_source`、`reference_doc`、`queue_job`、`edit_clip`、`workflow_status`、`required_credentials`。`workflow_status` 按项目返回原文、剧本、导演设计、分镜、提示词、素材与审核状态及下一步建议；`prepare` 开工，一次返回阶段凭证、必读规则全文、技能清单、文档索引、其他集同阶段文档编号和结构摘要；`required_credentials` 已停用，返回 `ACTION_DISABLED` 并指向开工。带 `project_id` 查询参考文档时只返回已绑定该项目的文档，详情访问未绑定文档返回 `NOT_BOUND`；分镜段和提示词的列表与详情过滤已删除记录。分镜列表按 `episode_id` 读一集，或只给 `project_id` 跨该项目全部集读取；提示词列表按 `segment_id`、`episode_id` 或 `project_id` 过滤。分镜摘要返回项目、集和顺序，提示词摘要返回项目、集、分镜段和顺序，避免跨项目结果无法判断归属。`context` 和 `tree` 必须带 `project_id`，缺失返回指向该字段的 `INVALID_ARGUMENT`。

素材列表默认过滤生成视频和没有一级分类的素材，可按 `filters.type`、`filters.cat1`、`filters.owner` 分类读取；素材详情额外返回 `file_url`、`preview_url` 和 `media`（大小、图片宽高或音频时长/采样率/声道），角色详情返回 `ref_assets`。知识条目的适用范围按题材分类返回分类名和适用标签（通用/分类/待迁移确认），不再把项目名称当作规则范围；带 `project_id` 查询规则时只返回该项目分类可用的规则，分类规则详情缺少项目返回 `PROJECT_REQUIRED`，不适用返回 `RULE_NOT_APPLICABLE`。知识条目详情按条目的读取方式返回正文：强制全文返回整篇；摘要只返回前 300 字并标记 `body_truncated`/`body_length`；按章节读取先返回章节目录，调用方再用 `chapter` 读取指定章节。`knowledge_revision` 可列出版本摘要或读取指定历史版本，同样校验项目分类。

读取普通规则详情只返回正文、作用域和启停状态，不签发凭证；本阶段必读规则由开工一次返回全文。`restore_knowledge_revision` 恢复知识条目正文不校验阶段凭证。

`grep` 按行搜索正文，返回命中行号和原文；支持 `keywords`/`q`、`mode=all|any`、`regex`、`case_sensitive`、`context_lines`、`limit`/`offset`，并可用 `resources`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`status`、`type`、`kind`、`archived`、`owner`、`cat1`、`cat2`、`tasks`、`title_contains` 混用筛选。默认资源包括项目、集、文档、分镜、提示词、角色、素材和知识条目；可显式加入 `document_revision` 和 `reference_episode`，后者返回字幕时间轴命中行。未显式指定 `status=deleted` 时跳过已删除的分镜段、提示词和知识条目。

`write` 当前实现：项目、集、文档、分镜、提示词、角色、素材、知识条目、素材需求、参考总结、工作流档案和运行模式，包含 `set_prompt_slots`、`save_prompt_version`、`restore_prompt_revision`、`delete_prompt`、`delete_prompt_videos`（只删除提示词已生成的视频并保留提示词）、`delete_segment`、`delete_knowledge_item`、`edit_knowledge_item`、`restore_knowledge_revision`、`edit_role`、`edit_asset`、`create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`、`unbind_knowledge_item`、`set_run_mode`、`upload_document`、`sync_storyboard`、`link_asset_request`。需要在独立事务执行的动作走 `managed`：`submit_generation`、`generate_prompt`、`submit_prompt_review`、`submit_prompt_reviews`、`submit_generations`、`second_pass`、`cancel_generation`、`pause_generation`、`export_episode`、`fetch_reference`、`compile_workflow`、`validate_workflow`、`submit_stage_review`。单条和批量生成都先交给审核服务；批量二采仍不写进工具描述。

编辑、保存、归档或恢复文档时，`id` 可直接代替 `document_id`，方便调用方直接使用查询结果里的编号；两者都没有时返回 `INVALID_ARGUMENT`，错误字段指向 `document_id`，不再报对象不存在。`sync_storyboard` 同样支持 `id`，只接受分镜稿，要求 `content`、`version` 和 `revision`，整篇替换正文并把文档快照对齐当前分镜段；传入 `segment_snapshot` 时先核对，不一致返回 `STORYBOARD_SYNC_CONFLICT`，返回摘要附带对齐段数和快照是否变化。

分镜顺序动作：`reorder_segments` 按 `ordered_ids` 全量重排，缺少、重复、跨集或已删除编号返回 `VALIDATION_FAILED`，并带 `missing`、`duplicated`、`foreign`；`move_segment` 按 `to_index` 单段移动；`create_segment` 支持 `position={after|before|index}`，缺省末尾。`order` 是唯一顺序来源，`no` 由它派生并同步为 1..n：插入、重排、移动和删除后统一重编，重排和移动返回 `order_changed` 与 `no_changed`；单独传 `no` 定位或修改会返回 `INVALID_ARGUMENT`。查询分镜列表返回 `order`，默认按 `order`，可用 `sort=no` 校对旧段号；删除分镜段会把剩余顺序压缩成连续值并返回 `renumbered`。分镜稿快照按 `order` 生成，冲突时返回第一处不一致的 `mismatch`（index、期望值、实际值），不再塞整份双快照。

批量新建只建结构，不校验阶段凭证；`create_segments` 的每项可带 `duration`、`intro`、`storyboard`、`dialogue`、`refs`、`position`；`create_prompts` 的每项可带 `pid`、`intro`、`prompt`、`refs`、`slots`，槽位素材自动补进引用。`delete_segment` 带 `force` 时软删除该段全部提示词、解除素材需求和时间线关联，再软删除分镜段；生成的视频素材和对象存储文件不删。不带 `force` 且仍有提示词或视频时返回 `REFERENCED`。

`submit_generation` / `generate_prompt` 和 `submit_prompt_review` 接受单条提示词；批量用 `submit_generations` / `submit_prompt_reviews`，顶层 `prompt_ids` 优先，未传时用 `segment_ids` 取各段当前选中提示词，一次最多 100 条。批量逐条调用同一 `PromptReviewService` 审核队列，由多个审核线程并行处理不同提示词（并发条数由 `models.llm.review_concurrency` 控制，默认 10），默认 `wait=false` 立即返回 `count`、`queued`、`reviewing`、`passed`、`failed`、`skipped`、`error` 和 `items`；`wait=true` 时整批共用 `wait_seconds` 预算依次等待。单条失败、编号不存在、分镜段没有选中提示词或已有视频只记入对应项，不影响整批。调用先交给审核服务做“最后检查”；需要审核时立即返回审核中编号，审核通过后自动入队，不通过返回原因；同一内容复用结果，同一提示词累计审核两次，第三次不同内容跳过审核。`query_drama` 的 `prompt_review` 资源按 `prompt_id` 列出审核历史，或按 `review_id` 读取单条；提示词摘要和详情带 `review` 状态、次数和原因。

`upload_document` 按 `file_path` 只读本机 `.md`，整篇替换 `document_id`、`prompt_id` 或 `knowledge_id` 指向的正文，替换前内容写入历史版本。文件限制 1MB、解码后正文 200000 字；只接受 `.md`，拒绝空文件和二进制控制字符；按 BOM、UTF-8、GB18030 顺序自动解码，换行统一为 LF。必须带 `expected_version` 和 `expected_revision`；`dry_run` 只校验文件、版本和分镜稿一致性。知识条目按是否规则、是否带 `segments` 区分规则、参考总结和原始字幕；字幕正文变化时同步时间轴。返回只给摘要（编号、资源类型、修订号、版本、历史版本号、字数、行数、内容哈希、编码、字节数），不回传正文或历史正文。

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

## 约束、异常与日志

- 阶段凭证存为 `drama_stage_credential` 实体，后台重启后仍可查询；有效期 12 小时。凭证缺少 `purpose` 的旧数据按修改用途解释。技能读取和规则详情不再签发凭证。
- 不缓存查询结果。
- 除 `upload_document` 只读本机 `.md` 或 `.txt` 外，不接收文件上传；图片、音频和视频仍由页面或本机导入。上传不写文件、不复制、不遍历目录，路径只支持单个 `.md` 或 `.txt`。
- 审计和幂等键尚未接入，留待后续阶段。

## 验证与限制

`tests/test_drama_mcp.py` 覆盖规则库技能清单与详情、MCP 新建和编辑 skill 条目、重复技能编号拒绝、交付前检查首次全文/同内容提示/三次上限、写操作只回成功摘要、项目/集/文档创建、无凭证拒绝、建壳后整篇上传正文、保存历史版本、提示词槽位与版本、提示词和分镜段删除、删除免规则凭证、批量删除分镜段/提示词/生成视频及部分失败与跳过、知识条目版本与删除、知识读取方式分流、素材目录过滤、参考来源/总结/队列/剪辑查询、工具描述与处理分支一致性、素材需求绑定与应用、列表查询和搜索，以及整篇 `.md`/`.txt` 上传：文档/提示词/规则/参考总结/字幕替换与历史版本、CRLF 归一、GB18030 自动转码、其他后缀、空文件、超限和版本冲突拒绝、`dry_run` 不落库、停用动作返回 `ACTION_DISABLED`；`tests/test_drama_runtime.py` 覆盖队列查询、提交生成和取消；`tests/test_drama_api_full.py` 覆盖全部 MCP 路由、工作流档案写读、运行模式、批量生成动作和参考文档项目隔离；`tests/test_mcp_grep.py` 覆盖短剧文档和提示词按行搜索、类型/项目/资源筛选和 all/any 多关键词；`tests/test_stage_credential.py` 覆盖开工返回七块内容、阶段凭证签发与项目/集/阶段不匹配、参考文档序号还原与越界、空声明提示、读取不签发凭证。

尚未实现：真实二采、片段替换和外部剪辑工程写入；幂等与审计尚未接入。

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
- 列表过滤：`document` 列表、`knowledge_item` 列表排除停用条目；`workflow_status.project_documents` 排除停用。按编号详情仍可读并标注已停用（编辑与恢复入口）。
- 开工：`_rules_for`（创作前必读）跳过停用规则，开工返回的必读清单与审核组包口径一致。
- 写入：`edit_document`、`edit_knowledge_item` 经服务层接受 `enabled`；阶段文档停用与技能条目 `enabled` 参数在服务层拒绝。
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

## v1.6.2 增量（项目知识中心 P0，MCP 查询与写入）

依据 [项目知识中心技术方案](../../../版本/v1.6.2/需求说明/项目知识中心/技术方案/项目知识中心技术方案.md)第 3 章。

- `query_drama` 新增资源 `kb`（只读，走 `self._project` 项目校验）：`directory`（知识库、分类、字段定义和各分类资源数）、`search`（关键词包含匹配与命中依据、分页，透传 `keyword/category_id/episode_id/point/page/per_page`）、`detail`（资源详情与缺失必填）、`state`（按集开场或结束读完整状态）、`relations`（一层直接关系与对方跳转入口）。未知动作报 `INVALID_ARGUMENT`。
- `write_drama` 新增 10 个动作，逐个透传给服务同名方法，`project_id` 取法与 `save_asset_*` 一致：`kb_save_category`、`kb_save_field`、`kb_save_resource`、`kb_save_relation`、`kb_publish_state`、`kb_rewrite_preview`、`kb_rewrite_apply`、`kb_delete`、`kb_delete_preview`、`kb_batch`。凭证口径与资产档案三个动作一致（不要求阶段凭证）；跨库抛 `CROSS_LIBRARY_DISABLED`，原样透出。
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
