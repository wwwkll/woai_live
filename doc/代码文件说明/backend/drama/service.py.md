# service.py - 实现短剧实体、版本控制、分镜排序、素材校验与软删除

代码路径：`backend/drama/service.py`。
适用业务版本：v1.1。
状态：已实现（项目、场、文档版本、分镜与连续顺序、提示词槽位与版本、软删除、素材归属与分类校验、角色提升为数字人、知识库、工作流档案与运行模式）。

## 职责与需求依据

短剧领域服务，挂在现有控制服务的数据库上，使用 `entities` 表按 `drama_*` kind 保存数据。当前覆盖：

- 项目、集、场；
- 剧本、分镜稿、项目文档及其草稿/历史版本；
- 分镜段、提示词、提示词选中；
- 素材需求、上传绑定、应用回填；
- 角色、素材、场景大类、知识条目和项目绑定；
- 工作流档案和全局运行模式。

不修改直播表、直播路由和直播素材；不直接调用 ComfyUI、TTS、口型或外部剪辑。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md)、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)。

## 入口与输入输出

核心类 `DramaService`，由 `backend/drama/api.py` 实例化。主要方法：

- 项目：`list_projects`、`create_project`、`update_project`、`project_detail`；校验名称 1～60 字、简介 2000 字、横屏/竖屏；`list_projects` 额外返回 `episode_count` 和 `segment_count`
- 集与场：`list_episodes`、`create_episode`、`update_episode`、`list_scenes`、`create_scene`、`update_scene`
- 文档：`list_documents`、`create_document`、`update_document`、`save_document`、`upload_document`、`document_revisions`、`restore_document`、`archive_document`；`create_document` 支持直接传 `body` 落正文，文档类型包含 `setting` 和 `character`；分镜稿保存时可传 `segment_snapshot`，与结构化分镜段不一致时返回 `STORYBOARD_SYNC_CONFLICT`；`upload_document` 整篇替换当前草稿并把替换前草稿追加为历史版本，分镜稿同样检查一致性
- 分镜：`segment_rows`、`list_segments`、`create_segment`、`create_segments`、`reorder_segments`、`move_segment`、`update_segment`、`delete_segment`、`set_segment_refs`；分镜段用连续 `order` 表示顺序，`no` 只作可选展示名。`create_segment` 支持 `position={after|before|index}` 插到指定位置，缺省末尾；`reorder_segments` 用 `ordered_ids` 全量重排并返回 `missing`/`duplicated`/`foreign` 差异；`move_segment` 按 `to_index` 单段移动；删除后自动压缩顺序并返回 `renumbered`。`create_segments` 一次提交数组批量新建，任一条失败整批回滚；支持场归属、台词、分镜描述和工作流档案；删除默认拒绝有提示词或视频的段，带 `force` 才级联软删除
- 提示词：`list_prompts`、`create_prompt`、`create_prompts`、`update_prompt`、`upload_prompt`、`set_prompt_slots`、`save_prompt_version`、`prompt_revisions`、`restore_prompt`、`delete_prompt`、`delete_prompt_videos`、`select_prompt`；`create_prompts` 一次提交数组批量新建；槽位只写 `ref_image_N`/`ref_audio_N`，换槽位时把旧状态追加到 `versions`；`upload_prompt` 整篇替换正文，替换前正文、引用和槽位进历史版本；`delete_prompt_videos` 只软删该提示词已生成的视频素材，清空提示词的结果、选中与重跑标记，并在该视频被分镜段采用时解除采用，提示词本身保留；`select_prompt` 可用提示词对象编号 `prompt_id` 或提示词编号 `pid` 选择，两者同时传时必须一致
- 素材需求：`list_asset_requests`、`create_asset_request`、`link_asset_request`、`update_asset_request`、`delete_asset_request`、`bind_asset`、`apply_asset_request`、`replace_asset_request`、`cancel_asset_request`；需求未响应时可改说明、生成提示词、分类、所属、槽位等并同步占位素材，已响应后只允许改说明和优先级；取消是软状态，删除是物理删除需求和未响应的占位素材。写剧本、导演设计、转分镜可先登记项目级或分镜段级需求，槽位允许暂不填；写提示词时可用 `link_asset_request` 把未响应需求链接到一条提示词并指定槽位，占位素材立即写入该槽位，需求响应后替换为正式素材。新建需求时带 `prompt_ids` 且槽位已填会直接挂到目标提示词；未响应占位素材仍提示没有文件，不伪造参考图。
- 角色、素材、场景大类：`list_roles`、`create_role`、`update_role`、`promote_role`、`list_assets`、`create_asset`、`update_asset`、`replace_asset_file`、`delete_asset`、`list_scene_categories`、`create_scene_category`、`update_scene_category`、`delete_scene_category`；角色返回参考图缩略信息和声音素材引用，`edit_role` 可写 `ref_images` 并校验素材归属；素材返回被哪些集/段/提示词引用、`file_url` / `preview_url`，`asset_media_info` 读取图片宽高或音频时长、采样率、声道；`replace_asset_file` 只改素材当前文件、校验记录和 MIME，保留素材编号及引用；`promote_role` 新建数字人并回写角色关联，数字人档案记录来源角色、来源项目和来源角色名
- 知识库：`list_knowledge`、`create_knowledge`、`update_knowledge`、`upload_knowledge`、`restore_knowledge`、`knowledge_revisions`、`delete_knowledge`、`bind_knowledge`、`unbind_knowledge`、`knowledge_bindings`；支持规则类型、适用任务、读取时机、适用题材分类、优先级和项目/分类过滤；规则类型只能是 skill 或其他规则，skill 必须带唯一技能编号；保存版本时快照标题、正文、范围、任务、时机、读取方式和优先级，恢复时整条回退并生成新的修订；`upload_knowledge` 整篇替换规则、参考资料、参考总结或字幕正文，替换前内容写入历史版本，字幕同时同步时间轴；规则写入支持 `scope_mode=general|categories` 与 `categories`，返回适用标签和迁移问题
- 工作流档案：`list_workflow_profiles`、`create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`
- 运行模式：`get_mode`、`set_mode`；`DRAMA` 模式在直播活动时拒绝

输入为普通字典，输出为 `dump()` 后的实体字典，包含 `id`、`kind`、`parent`、`status`、`version`、`created`、`updated` 和业务字段。

## 处理流程与依赖

- 写操作在调用方的事务中执行；服务不自行提交事务。
- 更新带 `version` 校验，文本编辑带 `revision` 校验。
- 删除统一用软删除；分镜段、提示词、知识条目和素材的列表和详情过滤已删除记录。删除分镜段按需级联提示词、素材需求关联和时间线片段；删除素材时若仍被提示词或角色引用则拒绝，需先解除引用。
- 文档保存把当前草稿追加到 `versions`，旧版本只读；恢复历史版本生成新的草稿修订。整篇上传把替换前草稿追加为历史版本，再以新内容作为当前草稿；分镜稿上传同样先检查与结构化分镜段是否一致。`sync_storyboard` 只用于分镜稿：在结构化分镜段已经改动后整篇替换正文，并把文档快照对齐当前段号和时长；传入 `segment_snapshot` 时先与当前段核对，不一致返回 `STORYBOARD_SYNC_CONFLICT`，不会用同步掩盖真实冲突。
- 分镜段顺序独立于段号：读取、新建和删除时把旧数据缺失或带空洞的 `order` 压成连续 1..n；`reorder_segments` 全量校验缺少、重复、跨集和已删除编号，`move_segment` 单段移动其余顺延；重排只改 `order`，不碰 `no`、提示词父级、视频、时间线采用关系和生成任务的分镜段编号。
- 提示词正文、介绍、引用或槽位任一变化前，自动把旧正文、引用和槽位追加到 `versions`；保存版本和恢复历史版本都递增修订号；整篇上传按同一规则先快照旧内容。
- 行级编辑由 `apply_line_edit()` 处理，支持替换整行、行内替换、插入、删除、追加和显式整篇替换。
- 素材需求创建时生成一条无文件的占位素材，字段包括项目、类型、一级分类、所属角色、名称、说明和生成提示词；非声音素材必须有生成提示词。需求可挂在分镜段，也可只给项目编号建项目级需求。响应时：上传一个文件可把占位素材转为正式素材；同项目选已有素材只关联、不改原素材并隐藏占位素材；跨项目选已有素材会把源文件复制到占位素材，名称、分类、所属和说明仍用需求字段。响应后自动把素材写入目标提示词槽位，没有目标提示词的只标记完成。占位和已合并素材不进入正式素材列表。目标提示词已有视频时只写入 `rerun_suggested` 等标记，不自动替换视频。
- 素材按类型校验：人物参考和道具必须有本项目角色归属；场景不设所属；人物参考分类固定为角色定妆；道具分类只能是角色道具、剧情道具或场景道具；声音分类只能是角色声音或其他声音，角色声音必须有角色归属。二级分类不再接收和展示，生成镜头也不进入素材库列表。
- 替换素材文件只更新当前文件的对象键、校验值、原始文件名和 MIME，清空旧的 `media_id`；素材编号、名称、说明、分类、归属和引用关系都不变。图片类素材只接受图片文件，声音素材只接受音频文件，已删除或非生效状态的素材拒绝替换。旧对象不清理由统一回收流程处理。
- 提升为数字人时拒绝直播运行中、重名和重复提升；数字人校验失败时不写角色关联。
- 槽位统一存 `ref_image_N` / `ref_audio_N`；写入前把 `Picture N` / `Audio N` 转成机器名。`validate_slot()` 只允许 `Picture 1`～`4` 和 `Audio 1`～`9`，非法名称或超范围返回 `INVALID_ARGUMENT`，信息带 `unknown slot` 和允许范围。图片槽位只接受人物参考、场景、道具、姿态，声音槽位只接受声音素材。
- 分镜段时长只接受 1～10 的整数秒，默认 5；非整数或越界返回 `INVALID_ARGUMENT`，带 `field=duration` 和 1～10 的允许值。
- 分镜段台词逐句校验：每句话都必须出现在本集最新剧本的当前正文中；本集没有剧本或正文为空时跳过，不一致返回 `VALIDATION_FAILED` 并带 `field=dialogue`。
- 换槽位时只从当前 `refs` 移除不再被任何槽位使用的旧素材，旧值保留在历史版本里。
- 知识条目用 `kind=rule|reference` 区分，规则再用 `type=skill|其他规则` 区分。规则的适用范围按项目“风格与题材”分类判断，统一交给 `rules.py`：通用规则匹配全部项目，指定分类规则匹配同分类项目，分类规则不再逐项目绑定；待迁移确认的旧规则只保留原项目临时读取范围。迁移前的通用规则仍绑定全部现有项目，仅作为兼容视图，不能绕过分类判断。项目设置、规则保存/恢复和新建项目时按新口径同步派生绑定。参考资料和项目自己的必读资料仍按项目显式绑定，删除已绑定参考资料返回 `REFERENCED` 并列出项目。
- skill 规则保存 `skill_id` 作为 MCP 调用标识，编号只允许字母、数字、短横线和下划线且全局唯一；切换为其他规则时移除技能编号，skill 不参与项目绑定同步。
- skill 规则可维护附属文件：名称必须是相对路径、不能重复、不能叫 `SKILL.md`，只支持 `.md` 和 `.txt`，单文件不超过 5 万字和 200KB，每个技能最多 50 个；新建和保存都会校验，正文单独保存时保留现有附件，切换为其他规则时清空附件。
- 知识条目的任务、读取时机和适用范围在写入时归一：英文任务代码转中文任务名，旧时机代码转中文；规则的适用范围按题材分类解析，旧 `scope` 项目名或编号按项目当前分类转换并返回升级提示，参考资料等非规则绑定仍把项目名转项目 ID；任务名支持 `写剧本`、`转分镜`、`写提示词`、`最后检查`、`剪辑`、`字幕拆解`，读取时也做同样转换，保证旧导入数据能按任务筛选。“最后检查”规则由提示词审核队列读取，服务层只负责保存和归一。
- `knowledge_version()` 统一生成历史版本：标题、正文、范围、任务、时机、读取方式、优先级，存在时一并保存类型、来源引用、字幕时间轴、技能附属文件以及适用模式、分类、旧范围和迁移问题；知识条目保存、整篇上传、参考总结和字幕编辑共用这一结构。恢复历史版本时同步恢复类型、来源引用和附属文件，并重新同步字幕时间轴；旧版本没有附件快照时保留当前附件。恢复旧版本只有项目范围时按分类转换并提示升级，不回到旧项目白名单。

## 约束、异常与日志

- 业务错误抛 `DramaError(code, message, status)`，可附带 `field`、`reason` 和 `allowed_values`；API 统一转换为 `{ok:false,error}`，便于调用方定位要改的入参。
- 版本冲突返回 409，并附带当前值与提交值（`current_version`/`submitted_version` 或 `current_revision`/`submitted_revision`），调用方可直接重新读取；对象不存在返回 404；参数和槽位错误返回 400，未知文档类型附带允许值。
- 创建文档时 `type` 支持 `director` 作为 `director_design` 的别名，返回和保存统一为 `director_design`。
- 整篇替换必须 `confirm_full_replace=true`；`upload_document` 是显式上传入口，不需要该确认，但仍要求版本和修订号一致。
- 行号从 1 开始；期望原文不一致返回 `LINE_MISMATCH`，多处匹配未指定位置返回 `AMBIGUOUS_MATCH`。
- 不记录密钥或媒体内容；上传只接收已解码的文本，不保存文件路径。

## 验证与限制

`tests/test_drama.py` 覆盖文档保存/恢复、修订冲突、提示词行级编辑与选中、素材需求多段共享和应用、角色/素材/知识库绑定，以及分镜段顺序压缩、全量重排、单段移动、按位置新建和缺失/重复/跨集校验；`tests/test_drama_api_full.py` 覆盖提示词正文变化自动写入历史并恢复、提示词槽位改绑、文档/知识条目历史版本保存与恢复、提示词与分镜段软删除、知识条目整条快照和删除保护、素材归属/分类校验、素材更新后的建议重跑标记、素材图片/音频文件替换与类型拒绝，以及角色提升；文档用例另覆盖类型别名、版本冲突附带当前值、分镜段变化后的旧快照拒绝和分镜稿同步对齐。`tests/test_drama_mcp.py` 覆盖同一批动作的 MCP 入口、素材写入校验，以及文档/提示词/知识条目/参考总结/字幕的整篇上传、历史版本和字幕时间轴同步，并覆盖时长、台词一致性、结构化错误字段、未上传素材提示和分镜排序动作。

尚未实现：新建素材时直接上传文件、批量导入素材、旧视频自动清理和特定第三方剪辑工程写入。

## v1.2 增量（2026-11-04）

文档类型增加 `director_design`、`handover`，支持文档级 `required_reading`、`applies_to` 阶段、适用集范围与只改交接设置的局部更新。知识规则新增 `review_stages` 字段和四阶段归一化；旧“最后检查”规则读取时只映射为写提示词。服务层不新增数据库轮询。

规则的适用范围改为按项目“风格与题材”分类，由 `rules.py` 统一解析；项目和规则写入时分类只去首尾空白，规则不再逐项目选择。`list_knowledge` 支持分类筛选并返回适用标签；旧 `scope` 参数转换后返回升级提示，恢复旧历史版本同样转换。旧规则的迁移预览和执行由 `rules.py` 提供，启动时幂等补迁移。

素材需求支持跨阶段使用：写剧本、导演设计、转分镜可先建项目级或分镜段级需求，槽位允许暂不填；写提示词时新建需求带 `prompt_ids` 会直接把占位素材写入目标提示词，`link_asset_request` 可把未响应需求链接到指定提示词槽位。需求响应后沿用既有应用流程把正式素材写回槽位；已响应、取消或删除的需求不再允许链接。分镜稿新增 `sync_storyboard`，在结构化段改动后整篇更新正文并对齐段号/时长。
