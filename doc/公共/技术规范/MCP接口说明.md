# MCP 接口说明

本文件是短剧 MCP 的唯一现行接口说明。创作 Agent 通过本机 MCP 桥访问平台，工具定义、动作枚举与参数口径以本文件为准；代码位置见 [mcp_stdio.py](../../代码文件说明/backend/drama/mcp_stdio.py.md) 与 [mcp_api.py](../../代码文件说明/backend/drama/mcp_api.py.md)。

接口变更时同步更新本文件、`doc/文档导航.md` 和根目录 `README.md` 的入口。

## 1 接口总览

MCP 桥只暴露四个工具，工具内部用 `action` 区分具体操作。

| 工具 | 用途 | 动作数 | 是否写库 |
| --- | --- | --- | --- |
| `skill` | 读取和维护规则库中的技能条目 | 4 | 含写入 |
| `query_drama` | 查询项目、集、文档、分镜、提示词、素材、规则、审核与工作流状态 | 8 类动作、34 种资源 | 只读 |
| `write_drama` | 写入项目、文档、分镜、提示词、素材、声音、审核与知识库 | 约 90 个动作 | 写入 |
| `suggestion` | 审核建议线的建议库 | 4 | 含写入 |

`write_drama` 中有部分动作已停用，调用会返回 `ACTION_DISABLED`，见 4.2。

## 2 凭证与开工

写剧本、导演设计、转分镜、写提示词四类内容前，先调用开工动作 `prepare`，传入项目、用途（`purpose`）、阶段；用途为修改时还要传集。开工返回一个阶段凭证和本阶段全部开工资料，并附一份标准工作流：按顺序写明每一步用哪个工具、哪个动作、传什么参数。

| 项目 | 口径 |
| --- | --- |
| 用途 | `edit` 修改（缺省）：锁一集一阶段；`create` 新增：只锁项目与写剧本，覆盖还没有导演设计稿的集 |
| 凭证数量 | 同一用途、同一项目、同一集与阶段共用一个 |
| 取得方式 | 调用开工动作时签发 |
| 作用范围 | 上传四阶段正文、提交阶段审核 |
| 有效期 | 12 小时 |
| 存储 | 落库保存，后台重启后仍可用 |

凭证必须与目标一致：项目不一致一律拒绝；修改用途还要求集、阶段一致；新增用途只用于某集的剧本，目标集已有导演设计稿时拒绝并提示改用修改用途。请求顶层携带 `credential`；缺失、过期或规则不匹配分别返回 `STAGE_CREDENTIAL_REQUIRED`、`STAGE_CREDENTIAL_EXPIRED`、`STAGE_CREDENTIAL_MISMATCH`。

读取技能正文、读取本集或项目全局文档、读取其他集文档，都不需要凭证，也不签发任何新凭证；每一次读取都记入该项目的可参考清单。

建空壳文档、建分镜段、建提示词、保存版本、查询和读取不校验凭证。

上传正文前还要通过阅读门槛：本阶段全部创作前必读规则必须全文读完，项目必读文档至少读过一部分，否则返回 `READING_REQUIRED` 并列出缺读清单。

参考资料声明填在 `used_documents`，每项可以是可参考清单序号、资料编号，或带 `note` 的对象（写借鉴了什么）；同项目跨集可以声明，跨项目拒绝。

转分镜和写提示词开工时另发硬规则（`hard_rules`）：分镜段每段最长 10 秒、最短 1 秒，按整数秒；画面分辨率按项目画幅给出（横屏 16:9、1920×1080，竖屏 9:16、1080×1920）。分镜段列表带 `max_seconds`、`min_seconds`，项目摘要带 `aspect`、`resolution`；超过上限建段直接拒绝。提示词与分镜阶段的审核资料包同样带这两项。

旧的逐条规则凭证与技能凭证已下线，`required_credentials` 查询返回 `ACTION_DISABLED`。

## 3 skill 工具

短剧 MCP 开工、技能清单和 DeepSeek Harness 派工共用 Skill 的适用阶段、项目题材和启用状态判断。适用阶段留空的 Skill 可用于各阶段。任务清单带名称、简短说明、适用阶段和编号，正文及附属文件按需读取。

### 3.1 动作

| action | 作用 |
| --- | --- |
| 不传 | 不带 `skill_id` 返回技能清单（默认只含启用）；带 `skill_id` 返回主体、子技能和历史版本 |
| `list` | 按阶段、题材分类、关键词、状态筛选技能清单。带创作任务编号时，按任务的项目与阶段列出已启用技能 |
| `detail` | 读取某个技能全文。指定阶段或带创作任务编号时，核对技能已启用并适用于该阶段 |
| `upload` | 新建或更新技能；子技能用 `parent_skill_id` 指定父级，只支持一层 |
| `versions` | 列出条目修订与组合迭代快照 |

### 3.2 参数

`action`、`skill_id`、`knowledge_id`、`parent_skill_id`、`name`、`description`、`body`、`files`（每项 `name` + `content`）、`keywords`、`stage_scope`、`line`（`rule`／`suggestion`／`both`）、`skill_status`（`draft`／`enabled`／`disabled`）、`status`、`stage`、`category`、`tasks`、`scope_mode`（`general`／`categories`）、`categories`、`creation_task_id`、`project_id`。

主文件按 `SKILL.md` 命名；主或子技能任意编辑都会让组合迭代加一并保存快照。

按项目和阶段查清单时可传 `project_id` 与 `stage`。已有创作任务时可只传 `creation_task_id`，同时填写的项目或阶段须与任务一致。未绑定任务的清单可显式指定状态来维护草稿或停用技能。Harness 子 Agent 在任务清单里看到同一套简短说明，用资料编号读取本次采用的版本。

## 4 query_drama 工具

### 4.1 动作

| action | 作用 |
| --- | --- |
| `scopes` | 列出全部项目摘要 |
| `context` | 按 `project_id` 返回项目摘要、集摘要、文档摘要、角色、绑定的知识条目编号 |
| `prepare` | 开工：按项目、用途、阶段返回阶段凭证、必读规则全文、硬规则、技能清单、文档索引（带序号、类型、标题、当前版本号与修订号，并标注本阶段目标文档）、可参考清单、可补写的集、其他集同阶段文档编号、结构摘要和标准工作流步骤 |
| `get_workflow` | 读取 v1.6.2 完整编排定义，包括开工方式、依赖、各步资料和交付要求、审核配置及版本。适用于 DeepSeek Harness 和其他 MCP 主 Agent。 |
| `prepare_workflow` | 按项目与所选资料校验 v1.6.2 开工条件，返回实际起点、采用资料和修订号，或需要补的资料。 |
| `tree` | 返回项目下的集、分镜段层级 |
| `list` | 按 `resource` 列出一类对象摘要，支持项目、集、分镜段过滤和分页 |
| `detail` | 按编号读单个对象详情，可带 `include_body` 读正文 |
| `revision` | 读文档、提示词或知识条目的历史版本 |
| `search` | 按关键词搜索 |
| `grep` | 按关键词和条件按行搜索正文，返回命中行号和原文 |
| `directory` | 知识中心目录：知识库、分类、字段定义和各分类资源数（仅 `kb` 资源） |
| `state` | 知识中心按集开场或结束读完整状态（仅 `kb` 资源，`point=start/end`） |
| `relations` | 知识中心一层直接关系与对方跳转入口（仅 `kb` 资源） |

`get_workflow` 只需 `{"action":"get_workflow"}`。响应中的 `schema_version` 表示接口格式，`version` 表示工作流版本，`fingerprint` 识别实际生效的同一份配置。`entries` 给出开工条件及起始工序，`steps` 给出按依赖排列的工序，`chain` 给出连续制作顺序，`review` 给出审核方式。规则正文、项目资料和素材仍按现有工具权限读取，主 Agent 可按规则名称与输入定位所需资料。

导演配置中的艺术创作包含初版规划、平台抽取启发模块、新版规划及艺术正文。采用剧本开工时核对艺术创作、正式导演和审核的规则。平台抽取在初版规划受理后执行，原艺术创作者接收实际抽中的模块并续作。正式导演和独立审核按工序输入取得最终规划、艺术正文及采用文档。

`prepare_workflow` 传 `project_id`。从采用剧本开工时，传 `episode_id` 和 `script_document_id`。从采用导演稿进入物理世界整理时，传 `episode_id` 和 `director_document_id`。已有采用剧本出处时使用关联的剧本修订，存量导演稿缺出处时传 `script_document_id` 指定本集采用剧本。从原文开工时传原文 `document_id` 和起始行 `start`，可传结束行 `end`，缺省至原文末行。`revision` 用于核对所选起点采用的文档修订，缺省使用当前修订。

响应含 `start_at`、实际起点名称、所用资料和工作流摘要。物理世界整理同时返回采用导演稿、对应剧本和两份适用规则的引用。所需规则按配置名称核对项目适用范围，`rules` 返回匹配的知识条目和修订号。资料、规则缺失或规则有多条匹配时在 `missing` 返回缺项，资料版本变化时另返回当前修订号。这个动作只检查开工条件。

### 4.2 资源

`project`、`episode`、`document`、`document_revision`、`segment`、`prompt`、`prompt_revision`、`asset_request`、`role`、`asset`、`knowledge_item`、`knowledge_revision`、`reference_source`、`reference_episode`、`reference_doc`、`queue_job`、`edit_clip`、`generation_queue`、`reference_task`、`workflow_profile`、`image_workflow`、`audio_workflow`、`prompt_review`、`source_document`、`source_range`、`source_ref`、`adaptation_progress`、`creation_task`、`review_package`、`stage_review`、`sound_plan`、`sound_plan_versions`、`category_catalog`、`kb`、`workflow_status`、`required_credentials`。

### 4.3 参数

| 用途 | 字段 |
| --- | --- |
| 定位 | `action`、`resource`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`document_id`、`request_id`、`role_id`、`asset_id`、`knowledge_id`、`job_id`、`id`、`review_id`、`ids`、`creation_task_id`、`bvid`、`category_id`、`field_id`、`resource_id` |
| 筛选 | `scope`、`status`、`type`、`slot`、`owner`、`stage`、`category`、`line`、`filters`、`include_deleted`、`summary`、`title_contains` |
| 搜索 | `q`、`keywords`、`keyword`、`mode`、`regex`、`case_sensitive`、`context_lines`、`resources` |
| 分页与版本 | `limit`、`offset`、`page`、`page_size`、`per_page`、`sort`、`revision`、`v` |
| 原文 | `start`、`end`、`source_ids`、`document_ids`、`source_document_ids`、`line_start`、`line_end`、`episode`、`episode_no` |
| 其他 | `include_body`、`purpose`、`detail_options`、`point`（`start` 开场 / `end` 结束） |

`stage_review` 读单条时直接返回本轮问题、建议、未确认建议清单与统计，不需要再查建议库。

## 5 write_drama 工具

### 5.1 动作分组

| 分组 | 动作 |
| --- | --- |
| 项目与集 | `create_project`、`update_project`、`create_episode`、`update_episode` |
| 文档 | `create_document`、`save_document`、`upload_document`、`archive_document`、`set_document_scope` |
| 场与分镜段 | `create_scene`、`update_scene`、`create_segment`、`create_segments`、`reorder_segments`、`move_segment`、`update_segment`、`delete_segment`、`delete_segments`、`set_segment_refs`、`set_segment_review_state` |
| 提示词 | `create_prompt`、`create_prompts`、`set_prompt_slots`、`save_prompt_version`、`delete_prompt`、`delete_prompts`、`delete_prompt_videos`、`select_prompt` |
| 角色与素材 | `create_role`、`edit_role`、`create_asset`、`edit_asset`、`replace_asset_file` |
| 素材需求 | `create_asset_request`、`link_asset_request`、`update_asset_request`、`cancel_asset_request`、`delete_asset_request`、`bind_asset_to_request`、`apply_asset_request`、`replace_asset_request` |
| 审核 | `prepare_stage_review`、`submit_stage_review` |
| 运行主控台 | `abandon_run`、`rerun_stage` |
| 问题库 | `issues_query`、`issue_submit`、`issue_batch_submit`、`issue_merge_request` |
| 用户反馈 | `feedback_query`、`feedback_create`、`feedback_update` |
| 生成 | `submit_generation`、`generate_prompt`、`submit_prompt_review`、`submit_prompt_reviews`、`submit_generations`、`submit_image_generations`、`regenerate_image`、`cancel_generation`、`pause_generation`、`submit_refine`、`submit_workflow`、`compile_workflow`、`validate_workflow`、`export_episode`、`fetch_reference` |
| 声音 | `save_sound_plan`、`create_sound_clip`、`update_sound_clip`、`delete_sound_clip`、`commit_sound_plan`、`preview_sound_generation`、`generate_sound_prompt`、`submit_sound_generation`、`submit_sound_generations`、`apply_sound_candidate`、`cancel_sound_generation` |
| 原文 | `create_source_document`、`update_source_document`、`apply_source_document`、`delete_source_document`、`save_source_ref`、`delete_source_ref` |
| 创作任务 | `begin_creation_task`、`resume_creation_task`、`close_creation_task`、`attach_task_material` |
| 多集连写 | `set_serial_plan` |
| 知识库 | `create_knowledge_item`、`edit_knowledge_item`、`restore_knowledge_revision`、`delete_knowledge_item`、`bind_knowledge_item`、`unbind_knowledge_item` |
| 知识中心 | `kb_save_category`、`kb_save_field`、`kb_save_resource`、`kb_save_relation`、`kb_publish_state`、`kb_rewrite_preview`、`kb_rewrite_apply`、`kb_delete`、`kb_delete_preview`、`kb_batch` |
| 工作流 | `create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`、`create_image_workflow`、`update_image_workflow`、`delete_image_workflow`、`create_audio_workflow`、`update_audio_workflow`、`delete_audio_workflow`、`set_run_mode` |
| 参考与时间线 | `create_reference_summary`、`edit_reference_summary`、`edit_reference_episode`、`replace_timeline_clip` |

### 5.2 已停用动作

`edit_document`、`sync_storyboard`、`restore_document_revision`、`edit_prompt`、`restore_prompt_revision` 调用返回 `ACTION_DISABLED`。

剧本、导演设计、分镜稿、提示词四阶段正文只能整篇上传：新建文档或提示词只登记空壳，带正文会被拒绝；修改正文用 `upload_document` 整篇覆盖，旧内容自动存为历史版本。`edit_knowledge_item` 仍支持行级编辑，`edit_document` 仅保留启停用用途。

`upload_document` 只接受本机 `.md` 或 `.txt` 文件路径，文件不超过 1MB、正文不超过 200000 字，自动识别 UTF-8 和 GB18030。

### 5.3 参数

`write_drama` 的参数按动作取用，顶层通用字段如下。

| 用途 | 字段 |
| --- | --- |
| 定位 | `action`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`pid`、`document_id`、`id`、`request_id`、`role_id`、`asset_id`、`knowledge_id`、`job_id`、`profile_id`、`workflow_id`、`audio_workflow_id`、`clip_id`、`track_id`、`creation_task_id` |
| 凭证 | `credential`（上传正文和提交审核时放顶层） |
| 版本保护 | `version`、`expected_version`、`revision`、`expected_revision` |
| 文档 | `scope`、`enabled`、`draft`、`file_path`、`segment_snapshot`、`used_skills`、`used_documents`、`adopted_source`、`ranges`、`purpose`、`allow_legacy_upstream` |
| 分镜段 | `segments`、`no`、`duration`、`intro`、`storyboard`、`dialogue`、`refs`、`position`、`ordered_ids`、`to_index` |
| 提示词 | `prompts`、`slots`、`prompt` |
| 审核与生成 | `line`、`stage`、`review`、`wait`、`wait_seconds`、`prompt_ids`、`segment_ids`、`force` |
| 素材需求 | `slot`、`type`、`cat1`、`need`、`desc`、`name`、`owner`、`gen_prompt`、`image_no`、`depends_on`、`gen_mode`、`main_image`、`negative_prompt` |
| 素材与角色 | `kind`、`appearance`、`costume`、`voice_id`、`linked_avatar_id`、`tags`、`ref_images` |
| 多集连写 | `script_target`、`downstream_target`、`stop` |
| 运行主控台 | `run_id`、`episode_no`、`adopted_revision`、`downstream`、`reason`、`preview_only`、`conversation` |
| 知识中心 | `category_id`、`field_id`、`resource_id`、`code`、`name`、`media`、`doc_link`、`doc_id`、`required`、`allow_unspecified`、`options`、`values`、`aliases`、`summary`、`from_id`、`to_id`、`label`、`description`、`operations`、`temp_id`、`point` |
| 原文 | `body`、`mode`、`at_line`、`start`、`end`、`source_ids` |
| 声音 | `clip`、`category`、`source`、`story_function`、`start_ms`、`end_ms`、`duration_ms`、`anchor`、`end_anchor`、`target_duration_ms`、`loop`、`trim`、`fade_in_ms`、`fade_out_ms`、`volume`、`speaker`、`performance`、`voice_ref`、`video_asset_id`、`tracks`、`clip_ids`、`time_basis` |
| 规则与工作流 | `body`、`files`、`tasks`、`scope_mode`、`categories`、`review_stages`、`workflow`、`model_overrides` |
| 行级编辑 | `operation`、`line_no`、`line`、`expected_line`、`old_text`、`new_text`、`lines`、`anchor_line`、`expected_anchor`、`changed_lines` |
| 用户反馈 | `feedback_id`、`user_report`、`agent_findings`、`snapshots`、`affected_segments`、`next_actions`、`progress`、`unresolved`、`resolved`、`solution`、`resolution` |

`used_documents` 每项可传序号、资料编号，或 `{"id": 序号或编号, "note": "借鉴了什么"}`；说明随稿子保存，提交审核时连同资料正文交给审核员。

`adopted_source` 写明本稿用了哪份原文、哪一版、哪几行（原文编号、修订、起止行）；平台核对原文归属本项目、修订一致、行号在原文实际行数内，存入稿件，供多集连写自动续集。写错按字段级错误拒绝。

用户反馈库与审核问题库分开：`feedback_query` 传 `feedback_id`（也接受 `issue_id`、`code`、`id`）读一条，不传则按 `project_id`、`episode_id`、`status`、`category`、`severity` 列列表；`feedback_create` 必填 `title` 和 `user_report`；`feedback_update` 按编号改状态与处理内容，编号不变。

### 5.4 写入与审核的关系

四阶段内容写入默认只保存、不提交审核。需要审核时显式传 `review=true`，或改用 `submit_stage_review`。

启用 v1.6.2 工作流时，`submit_stage_review` 返回当前 Harness 审核工作流，或返回 `review_request_id`。已有放行记录的同一稿件版本沿用原记录。存量稿交接在原 Harness 主对话由插件以 `stage=adopted_review`、`review_request_id`、`author_session_id` 接续。`author_session_id` 填该对话实际作者的子会话编号。独立审核一轮，返修后原作者自检放行。历史矩阵与回归审核仍可查询。

运行主控台：`workflow_status` 传对话返回本对话的轮次总览（集号、阶段、状态、当前任务、采用稿与修订、是否过时、等谁、留链与废弃记录）。`abandon_run` 叫停整轮，`preview_only` 先看影响（牵连的下游轮次、连写计划是否跳过），确认后执行并留痕；`rerun_stage` 按集号与阶段重跑，下游二选一必填（等新版暂停下游，继续旧版钉死旧修订），缺料不建轮只报缺。轮次任务路由要求对话一致，跨对话调用明确拒绝。

## 6 suggestion 工具

| action | 作用 |
| --- | --- |
| `query` | 按项目、集、阶段、状态、等级、目标对象与轮次查询建议，按阶段和状态分组返回 |
| `respond` | 修改方响应：`adopt` 进入已采纳待修改；`reject` 必须写 `note`，进入已响应不采纳 |
| `batch_respond` | 一次最多响应 100 条，每项传 `code`、`decision`、`note`，可带 `change_note` |
| `confirm` | 回归审核确认：`confirmed` 进入已确认，不采纳的确认进入保留原案；`rejected` 退回修改 |

参数：`action`、`code`、`responses`、`project_id`、`episode_id`、`stage`、`status`、`severity`、`target_type`、`target_id`、`round`、`decision`、`note`、`change_note`、`result`、`operator`。

建议线只覆盖写剧本、导演设计、转分镜三个阶段，写提示词不建建议。P0 建议未确认前不得放行。

## 7 典型阶段流程

物理世界整理与生图使用已有的按集开工入口，分别传阶段「物理世界整理」和「生图」。前者读取本集采用的导演设计稿，后者读取本集采用的分镜稿。本集有多份可用稿件时，开工传采用稿的 `document_id`。生图可按集列出场次，再按采用稿新增或更新场次和分镜段。

场次的 `image_route` 保存本场路线，生成段的 `shot_routes` 保存本段逐镜路线。正式生图需求可通过 `document_id` 指定同一份采用分镜。提交时对照制作交接中有实际编号且影响本镜的图片或生图需求，跨多次生成时按实际引用的中间图追溯输入。批量提交返回未尝试的 `deferred`，跳过项返回原因与可修正的编号。

Harness 的备图工作流放行后返回对应批次的执行脚本、运行说明和需求清单。可先读清单；脚本提交时仍经过平台批次和采用版本检查。批次补料后使用更新后的交付。视频提示词按实际生成段给出必需镜帧或格位的等待原因，条件齐备的段独立推进。

用 `save_asset_profile`、`save_asset_state`、`save_asset_relation` 写资产档案、状态及关联。读 `asset_profile` 详情会登记本次返回的资产和状态，随后可在 `used_documents` 用档案编号或清单序号声明；多个采用状态填同一对象的 `state_ids`。审核带上资产介绍、关联和声明的状态。用关键帧资源读取待处理图片意见时，返回帧本身及其实际引用图片的意见；处理参考图意见给 `process_keyframe_feedback` 一并传参考素材编号。

机位由 `save_camera`、`invalidate_camera` 和 `save_camera_image`、`invalidate_camera_image` 维护。传 `project_id`、`profile_id` 和 `camera_id`。新机位传 `state_id`、`camera_position`、`view`、`direction`、`angle_group`。图片传 `asset_id`、`image_kind`，可附 `image_source` 和 `description`，作废传 `invalid_reason`。

`voice_audio` 按 `project_id`、人物档案的 `profile_id` 返回原声和混响清单，传 `asset_id` 时返回对应音轨及下载入口。`render_voice_reverb` 传同样的项目、档案和原声 `asset_id`，可选 `state_id`。附 `preset` 选择 `light`、`medium` 或 `strong`，也可单独传大于 0 且不超过 0.8 的 `strength`。省略两者使用中等预设。新素材记录采用原声版本和参数。

写一个阶段时依次完成：

1. `query_drama` 取 `scopes` 找项目，再取 `context` 或 `tree` 看集和文档进度；
2. `query_drama` 取 `prepare`，传项目、用途、阶段（修改用途还要传集），一次拿到凭证、必读规则全文、技能清单、文档索引、可参考清单和其他集同阶段文档编号；
3. 用 `skill` 的 `detail` 按需读技能正文，不需要凭证；
4. 按编号读完必读规则，按需读其他文档正文，都不需要凭证；读过的资料进入可参考清单；
5. 用 `create_document` 或 `create_prompts` 登记空壳；建稿时如果已经知道用了哪份原文、哪几行，可一并声明原文出处，平台会核对原文归属、修订和行号；
6. 本地写完，用 `upload_document` 整篇上传，带凭证；上传时也可以声明或修改原文出处；参考资料从可参考清单选序号，可附一句借鉴说明；
7. 用 `submit_stage_review` 提交审核，带同一凭证；
8. 用 `query_drama` 的 `stage_review`、`issues_query`、`suggestion` 取回问题与建议；
9. 修改后回到第 6 步，仍用同一凭证，直到阶段放行。

一次写多集时，先按新增用途开工一次，再逐集建稿、上传、提审，中途不必重新开工。

## 8 调用开销的已知来源

依据 2026-11-19 至 11-20 的控制日志（2055 次调用）：

| 现象 | 数据 |
| --- | --- |
| 单次调用执行 | 中位 47 毫秒，90% 在 234 毫秒内 |
| 桥内排队 | 中位 0，仅 32 次有排队，最长 110 秒 |
| 完全相同参数的重复调用 | 读技能 134 次、查提示词 63 次、查规则 58 次、取凭证要求 40 次、查分镜段 49 次 |
| 一轮写到落笔的调用数 | 67 至 57 次查询之后才出现第一个写入动作 |
| 整篇上传 | 311 次；局部编辑 0 次（已停用） |
| 上传参数错误 | 24 次 |
| 上传版本冲突 | 44 次 |

时间主要消耗在两次调用之间的模型思考，不在平台处理。开工把规则、技能清单和文档索引合并为一次调用，减少的正是这类往返。

## 9 维护约定

1. 新增或删除动作、修改参数口径时，同步修改本文件对应表格。
2. 修改凭证、审批、上传或批量语义时，说明是否影响已有调用方。
3. 本文件只描述当前生效口径，不记录修订历史；变更原因写在对应版本的方案文档。
