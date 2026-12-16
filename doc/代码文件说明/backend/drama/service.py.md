# service.py - 实现短剧实体、版本控制、知识中心、文档归属、分镜排序与素材校验

代码路径：`backend/drama/service.py`。
适用业务版本：v1.1，v1.3 增加生图字段与生图工作流档案，v1.6 增加文档归属，v1.6.2 增加项目知识中心。
状态：已实现（项目、场、文档版本与归属、分镜与连续顺序、提示词槽位与版本、软删除、素材归属与分类校验、角色提升为数字人、知识库、工作流档案、生图工作流与运行模式、知识中心可配置分类字段与完整状态快照）。

## 职责与需求依据

生图工作流列表包含按稳定编号列出的只读内置模板和已有管理档案，不改写数据库中的历史模板。内置模板不能在管理入口修改或删除。

有效场地及人物状态新装入相关参考图、场地挂接的白模变化、按帧登记的白模截图都会通知受影响的待生成镜帧重新判定。人物状态的原声音频可保存语气及场合，文件换版时保留标签。

转分镜开工与正式提交核对物理世界放行和文档修订。生图读取采用分镜 JSON 或历史 Markdown 中同版的制作交接。生成段检查镜内覆盖是否连续。白模按场次保存主模及派生版本和机位取证记录，正式图片关联采用分镜修订、实际参考和格位。确认替换图会更新本段视频提示词引用并保留上一版。

场次可读写本场路线，生成段按覆盖的原镜号保存每镜路线。生图需求可指定采用分镜；正式入队和正式交图都按制作交接的实际编号及影响镜号核对参考。分多次生成的正式图片还保存可追溯的上游参考，用于查询被换图影响的镜头。

复用历史成品时，正式交图保留来源帧的实际文件、参考图和确认记录，并重新对照目标镜帧的制作交接。替换素材文件或修改待生成需求的参考图时，标记受影响的路线并回填规划表。已出图的版本与实际参考记录继续可查。

资产档案按项目保存公用说明、真实场次和按集状态。初始状态不指定集，集末状态以所属集编号合并更新。图片和原声保留文件版本，白模关联保留场次与模型版本。按关联任一端可查对方；概念档案只允许文字和关联。归属到资产状态的上传及生图需求必须有有效状态。图片反馈按素材文件版本保存，同张图在多个镜头中显示同一份意见。

生成段可记录原镜号及镜内覆盖。分段的时长上限取视频工作流档案，旧档案默认十秒。正式关键帧、意见和历史图片版本存在分镜段记录中。物理世界查漏结果存在集记录中，绑定导演稿和整理产物的修订。

Skill 的适用阶段包含物理世界整理和生图。短剧 MCP 与 Harness 共用技能摘要，说明优先取正文头部的 `description`，兼容没有该字段的存量规则。保存采用声明时，复用技能清单的阶段与启用状态校验，并核对实际采用修订。最后检查规则的适用任务覆盖六个工作环节：写剧本、导演设计、物理世界整理、转分镜、生图、写提示词；前四个由四阶段审核执行，后两个由工作流对应审核步骤执行。

短剧领域服务，挂在现有控制服务的数据库上，使用 `entities` 表按 `drama_*` kind 保存数据。当前覆盖：

- 项目、集、场；
- 剧本、分镜稿、项目文档及其草稿/历史版本；
- 分镜段、提示词、提示词选中；
- 素材需求、上传绑定、应用回填；新建需求可声明所属场次，供生图队列按场固定种子，场次必须属于同一项目和集；
- 角色、素材、场景大类、知识条目和项目绑定；
- 工作流档案和全局运行模式。

不修改直播表、直播路由和直播素材；不直接调用 ComfyUI、TTS、口型或外部剪辑。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md)、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)。

## 入口与输入输出

核心类 `DramaService`，由 `backend/drama/api.py` 实例化。主要方法：

- 项目：`list_projects`、`create_project`、`update_project`、`project_detail`；校验名称 1～60 字、简介 2000 字、横屏/竖屏；2026-11-20 起项目增加 `image_style`（`realistic` 写实 / `render3d` 3D 建模），新建默认写实，修改只接受这两档，缺失字段按写实返回；`list_projects` 额外返回 `episode_count` 和 `segment_count`
- 集与场：`list_episodes`、`create_episode`、`update_episode`、`list_scenes`、`create_scene`、`update_scene`
- 文档：`list_documents`、`create_document`、`update_document`、`save_document`、`upload_document`、`document_revisions`、`restore_document`、`archive_document`；`create_document` 支持直接传 `body` 落正文，文档类型包含 `setting` 和 `character`；`create_document`、`save_document`、`upload_document` 可接受 `adopted_source`（原文编号、修订、起止行），校验原文归属本项目、修订一致、行号在原文实际行数内，不合格按字段级错误拒绝；分镜稿保存时可传 `segment_snapshot`，与结构化分镜段不一致时返回 `STORYBOARD_SYNC_CONFLICT`；`upload_document` 整篇替换当前草稿并把替换前草稿追加为历史版本，分镜稿同样检查一致性
- 分镜：`segment_rows`、`list_segments`、`create_segment`、`create_segments`、`reorder_segments`、`move_segment`、`update_segment`、`delete_segment`、`set_segment_refs`；分镜段用连续 `order` 表示顺序，`no` 由 `order` 派生并同步为 1..n。`create_segment` 支持 `position={after|before|index}` 插到指定位置，缺省末尾；插入后后方段的 `order` 和 `no` 一起顺延。`reorder_segments` 用 `ordered_ids` 全量重排并返回 `missing`/`duplicated`/`foreign` 差异，同时返回 `no_changed`；`move_segment` 按 `to_index` 单段移动并同样返回 `no_changed`；删除后自动压缩顺序并返回 `renumbered`。`update_segment` 不再接受单独修改 `no`。`create_segments` 一次提交数组批量新建，任一条失败整批回滚；支持场归属、台词、分镜描述和工作流档案；删除默认拒绝有提示词或视频的段，带 `force` 才级联软删除
- 提示词：`list_prompts`、`create_prompt`、`create_prompts`、`update_prompt`、`upload_prompt`、`set_prompt_slots`、`save_prompt_version`、`prompt_revisions`、`restore_prompt`、`delete_prompt`、`delete_prompt_videos`、`select_prompt`；`create_prompts` 一次提交数组批量新建；槽位只写 `ref_image_N`/`ref_audio_N`，换槽位时把旧状态追加到 `versions`；`upload_prompt` 整篇替换正文，替换前正文、引用和槽位进历史版本；`delete_prompt_videos` 只软删该提示词已生成的视频素材，清空提示词的结果、选中与重跑标记，并在该视频被分镜段采用时解除采用，提示词本身保留；`select_prompt` 可用提示词对象编号 `prompt_id` 或提示词编号 `pid` 选择，两者同时传时必须一致
- 素材需求：`list_asset_requests`、`create_asset_request`、`link_asset_request`、`update_asset_request`、`delete_asset_request`、`bind_asset`、`apply_asset_request`、`replace_asset_request`、`cancel_asset_request`；需求未响应时可改说明、生成提示词、分类、所属、槽位等并同步占位素材，已响应后只允许改说明和优先级；取消是软状态，删除是物理删除需求和未响应的占位素材。写剧本、导演设计、转分镜可先登记项目级或分镜段级需求，槽位允许暂不填；写提示词时可用 `link_asset_request` 把未响应需求链接到一条提示词并指定槽位，占位素材立即写入该槽位，需求响应后替换为正式素材。新建需求时带 `prompt_ids` 且槽位已填会直接挂到目标提示词；未响应占位素材仍提示没有文件，不伪造参考图。图片类需求必须带 `image_no`（不超过 20 字符，同一分镜段内唯一，不同段可重复），声音类选填；`depends_on` 声明依赖图片编号与关系，支持 `requests` 数组一批提交且同批内允许前向依赖（详见 2026-11-07 增量）。
- 角色、素材、场景大类：`list_roles`、`create_role`、`update_role`、`promote_role`、`list_assets`、`create_asset`、`update_asset`、`replace_asset_file`、`delete_asset`、`list_scene_categories`、`create_scene_category`、`update_scene_category`、`delete_scene_category`；角色返回参考图缩略信息和声音素材引用，`edit_role` 可写 `ref_images` 并校验素材归属；素材返回被哪些集/段/提示词引用、`file_url` / `preview_url`，`asset_media_info` 读取图片宽高或音频时长、采样率、声道；`replace_asset_file` 只改素材当前文件、校验记录和 MIME，保留素材编号及引用；`promote_role` 新建数字人并回写角色关联，数字人档案记录来源角色、来源项目和来源角色名
- 知识库：`list_knowledge`、`create_knowledge`、`update_knowledge`、`upload_knowledge`、`restore_knowledge`、`knowledge_revisions`、`delete_knowledge`、`bind_knowledge`、`unbind_knowledge`、`knowledge_bindings`；支持规则类型、适用任务、读取时机、适用题材分类、优先级和项目/分类过滤；规则类型只能是 skill 或其他规则，skill 必须带唯一技能编号；保存版本时快照标题、正文、范围、任务、时机、读取方式和优先级，恢复时整条回退并生成新的修订；`upload_knowledge` 整篇替换规则、参考资料、参考总结或字幕正文，替换前内容写入历史版本，字幕同时同步时间轴；规则写入支持 `scope_mode=general|categories` 与 `categories`，返回适用标签和迁移问题；规则的列表、详情、新建和更新结果同时返回正文分段解析（完整字母段、全局说明段、异常和重新校准提醒）
- 工作流档案：`list_workflow_profiles`、`create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`
- 运行模式：`get_mode`、`set_mode`；`DRAMA` 模式在直播活动时拒绝

输入为普通字典，输出为 `dump()` 后的实体字典，包含 `id`、`kind`、`parent`、`status`、`version`、`created`、`updated` 和业务字段。

## 处理流程与依赖

- 写操作在调用方的事务中执行；服务不自行提交事务。
- 更新带 `version` 校验，文本编辑带 `revision` 校验。
- 删除统一用软删除；分镜段、提示词、知识条目和素材的列表和详情过滤已删除记录。删除分镜段按需级联提示词、素材需求关联和时间线片段；删除素材时若仍被提示词或角色引用则拒绝，需先解除引用。
- 文档保存把当前草稿追加到 `versions`，旧版本只读；恢复历史版本生成新的草稿修订。整篇上传把替换前草稿追加为历史版本，再以新内容作为当前草稿；分镜稿上传同样先检查与结构化分镜段是否一致。`sync_storyboard` 只用于分镜稿：在结构化分镜段已经改动后整篇替换正文，并把文档快照对齐当前段号和时长；传入 `segment_snapshot` 时先与当前段核对，不一致返回 `STORYBOARD_SYNC_CONFLICT`，不会用同步掩盖真实冲突。冲突统一由 `_snapshot_mismatch` 定位第一处不一致并放在错误 `mismatch` 中，不再返回整份快照。
- 分镜段顺序与编号单一来源：读取、新建和删除时把旧数据缺失或带空洞的 `order` 压成连续 1..n，并同步 `no`；`reorder_segments` 全量校验缺少、重复、跨集和已删除编号，`move_segment` 单段移动其余顺延，两者都重编 `no` 并返回 `no_changed`；`create_segment` 的 `no` 由插入位置决定，传入不一致的 `no` 会被拒绝。重排不碰提示词父级、视频、时间线采用关系和生成任务的分镜段编号。
- 提示词正文、介绍、引用或槽位任一变化前，自动把旧正文、引用和槽位追加到 `versions`；保存版本和恢复历史版本都递增修订号；整篇上传按同一规则先快照旧内容。
- 行级编辑由 `apply_line_edit()` 处理，支持替换整行、行内替换、插入、删除、追加和显式整篇替换。
- 素材需求创建时生成一条无文件的占位素材，字段包括项目、类型、一级分类、所属角色、名称、说明和生成提示词；非声音素材必须有生成提示词。需求可挂在分镜段，也可只给项目编号建项目级需求。响应时：上传一个文件可把占位素材转为正式素材；同项目选已有素材只关联、不改原素材并隐藏占位素材；跨项目选已有素材会把源文件复制到占位素材，名称、分类、所属和说明仍用需求字段。响应后自动把素材写入目标提示词槽位，没有目标提示词的只标记完成。占位和已合并素材不进入正式素材列表。目标提示词已有视频时只写入 `rerun_suggested` 等标记，不自动替换视频。
- 素材按类型校验：人物参考和道具必须有本项目角色归属；场景不设所属；人物参考分类固定为角色定妆；道具分类只能是角色道具、剧情道具或场景道具；声音分类只能是角色声音或其他声音，角色声音必须有角色归属。二级分类不再接收和展示，生成镜头也不进入素材库列表。
- 替换素材文件只更新当前文件的对象键、校验值、原始文件名和 MIME，清空旧的 `media_id`；素材编号、名称、说明、分类、归属和引用关系都不变。图片类素材只接受图片文件，声音素材只接受音频文件，已删除或非生效状态的素材拒绝替换。旧对象不清理由统一回收流程处理。
- 提升为数字人时拒绝直播运行中、重名和重复提升；数字人校验失败时不写角色关联。
- 槽位统一存 `ref_image_N` / `ref_audio_N`；写入前把 `Picture N` / `Audio N` 转成机器名。`validate_slot()` 只允许 `Picture 1`～`4` 和 `Audio 1`～`9`，非法名称或超范围返回 `INVALID_ARGUMENT`，信息带 `unknown slot` 和允许范围。图片槽位只接受人物参考、场景、道具、姿态，声音槽位只接受声音素材。
- 分镜段时长只接受 1～10 的整数秒，默认 5；非整数或越界返回 `INVALID_ARGUMENT`，带 `field=duration` 和 1～10 的允许值。
- 分镜段台词不做剧本字面硬校验：新建、批量新建和修改台词都直接保存，不再因“剧本里找不到这句”拒绝；台词与剧本的逐句一致性由转分镜阶段审核核对。
- 换槽位时只从当前 `refs` 移除不再被任何槽位使用的旧素材，旧值保留在历史版本里。
- 知识条目用 `kind=rule|reference` 区分，规则再用 `type=skill|其他规则` 区分。规则的适用范围按项目“风格与题材”分类判断，统一交给 `rules.py`：通用规则匹配全部项目，指定分类规则匹配同分类项目，分类规则不再逐项目绑定；待迁移确认的旧规则只保留原项目临时读取范围。迁移前的通用规则仍绑定全部现有项目，仅作为兼容视图，不能绕过分类判断。项目设置、规则保存/恢复和新建项目时按新口径同步派生绑定。参考资料和项目自己的必读资料仍按项目显式绑定，删除已绑定参考资料返回 `REFERENCED` 并列出项目。
- skill 规则保存 `skill_id` 作为 MCP 调用标识，编号只允许字母、数字、短横线和下划线且全局唯一；切换为其他规则时移除技能编号，skill 不参与项目绑定同步。2026-11-11 起技能增加 `parent_skill_id`（只支持主 Skill 加一层子 Skill）、`skill_group_id`、`group_iteration`、`keywords`、`stage_scope`、`line` 和 `skill_status`（draft/enabled/disabled）；父级只能在新建时指定，避免形成三层结构。
- skill 规则可维护附属文件：名称必须是相对路径、不能重复、不能叫 `SKILL.md`，只支持 `.md` 和 `.txt`，单文件不超过 5 万字和 200KB，每个技能最多 50 个；新建和保存都会校验，正文单独保存时保留现有附件，切换为其他规则时清空附件。
- 主 Skill 或子 Skill 任意一次保存都会让该分组 `group_iteration` 加一，所有成员同步迭代号并写入 `drama_skill_snapshot`（组编号、迭代号、成员技能编号与修订号、创建时间）；新建子技能也计一次迭代。技能编辑强制生成条目历史版本；组合快照与条目版本分开保存，供审核按当时版本解释。
- 知识条目的任务、读取时机和适用范围在写入时归一：英文任务代码转中文任务名，旧时机代码转中文；规则的适用范围按题材分类解析，旧 `scope` 项目名或编号按项目当前分类转换并返回升级提示，参考资料等非规则绑定仍把项目名转项目 ID；任务名支持 `写剧本`、`转分镜`、`写提示词`、`最后检查`、`剪辑`、`字幕拆解`，读取时也做同样转换，保证旧导入数据能按任务筛选。“最后检查”规则由提示词审核队列读取，服务层只负责保存和归一。
- `knowledge_version()` 统一生成历史版本：标题、正文、范围、任务、时机、读取方式、优先级，存在时一并保存类型、来源引用、字幕时间轴、技能附属文件以及适用模式、分类、旧范围和迁移问题；知识条目保存、整篇上传、参考总结和字幕编辑共用这一结构。恢复历史版本时同步恢复类型、来源引用和附属文件，并重新同步字幕时间轴；旧版本没有附件快照时保留当前附件。恢复旧版本只有项目范围时按分类转换并提示升级，不回到旧项目白名单。

## 约束、异常与日志

- 业务错误抛 `DramaError(code, message, status)`，可附带 `field`、`reason`、`allowed_values` 和扩展详情；API 统一转换为 `{ok:false,error}`，便于调用方定位要改的入参。带 `errors` 列表的错误在详情中补 `first_error`（首个可操作错误）、`error_count` 和 `fixable`（仅含可修正字段），顶层说明仍取首个可操作错误；`extra` 里的业务原因、隔离记录、候选与原回执等字段按原样透传，供 MCP 与插件用同一口径判断。
- 版本冲突返回 409，并附带当前值与提交值（`current_version`/`submitted_version` 或 `current_revision`/`submitted_revision`），调用方可直接重新读取；对象不存在返回 404；参数和槽位错误返回 400，未知文档类型附带允许值。
- 创建文档时 `type` 支持 `director` 作为 `director_design` 的别名，返回和保存统一为 `director_design`。
- 整篇替换必须 `confirm_full_replace=true`；`upload_document` 是显式上传入口，不需要该确认，但仍要求版本和修订号一致。
- 行号从 1 开始；期望原文不一致返回 `LINE_MISMATCH`，多处匹配未指定位置返回 `AMBIGUOUS_MATCH`。
- 不记录密钥或媒体内容；上传只接收已解码的文本，不保存文件路径。

## 验证与限制

`tests/test_drama.py` 覆盖文档保存/恢复、修订冲突、提示词行级编辑与选中、素材需求多段共享和应用、角色/素材/知识库绑定，以及分镜段顺序压缩、全量重排、单段移动、按位置新建和缺失/重复/跨集校验；`tests/test_drama_api_full.py` 覆盖提示词正文变化自动写入历史并恢复、提示词槽位改绑、文档/知识条目历史版本保存与恢复、提示词与分镜段软删除、知识条目整条快照和删除保护、素材归属/分类校验、素材更新后的建议重跑标记、素材图片/音频文件替换与类型拒绝，以及角色提升；文档用例另覆盖类型别名、版本冲突附带当前值、分镜段变化后的旧快照拒绝和分镜稿同步对齐。`tests/test_drama_mcp.py` 覆盖同一批动作的 MCP 入口、素材写入校验，以及文档/提示词/知识条目/参考总结/字幕的整篇上传、历史版本和字幕时间轴同步，并覆盖时长、台词写入、结构化错误字段、未上传素材提示和分镜排序动作。`tests/test_drama_kb.py` 覆盖知识中心 P0：目录自动建库与编号规则、资源必填与暂无、文档与素材引用校验、直接关系与跨库拒绝、集末状态发布与开场结束读取、历史改写预览与确认、搜索命中与分页、批量一笔提交与临时编号、逻辑删除隐藏与历史可查，以及目录随资源返回图片和音频素材清单。

尚未实现：新建素材时直接上传文件、批量导入素材、旧视频自动清理和特定第三方剪辑工程写入。

## v1.6.2 增量（项目知识中心）

依据 [项目知识中心技术方案](../../../版本/v1.6.2/需求说明/项目知识中心/技术方案/项目知识中心技术方案.md)。

- **数据**：沿用现有关系型数据库的版本化 JSON 实体，不新增表。新实体按项目知识库归属：分类、字段定义（稳定编号、类型、必填与暂无规则、单选多选选项）、资源（名称、别名、简述、字段值、文档关联）、集末时间状态（完整有效字段、明确提交项、变化项）、直接关系（名称、方向和说明）。每项目自动建一个知识库。
- **写入**：按当前分类与字段定义做类型、必填和引用校验；素材引用核对同项目可用文件，资源引用只认本库，跨库明确拒绝；文档关联核对同项目未删文档。发布后续状态在一次事务中合并上一生效状态并保存完整快照；历史改写先预览受影响的后续状态和字段，确认后向后重算并保留后续节点的明确登记值。批量一笔提交，批内可用临时编号引用同批新记录，有一个不行整批退回。
- **删除**：分类、字段、资源和关系按逻辑删除，隐藏后新写和搜索不再出现，历史快照和已采用记录保留；详情与按集状态仍可读并标出状态，供追查。
- **查询**：目录返回知识库、分类、字段定义和各分类资源数；搜索按编号精确定位或关键词包含匹配名称、别名、简述、文字字段、标签、直接关联对象名、素材名及用途，返回名称命中、关系命中和文本命中及分页；时间范围按值向后沿用判定。
- **项目资源** kb_catalog 返回只读索引，以原编号与网页已有文档、角色去重，kb_profile 读取未导入档案的状态和直接关系。索引另带每个资源当前关联的图片、音频等素材清单（素材编号、名称、类型、字段、用途），供卡片直接展示数量和缩略图，不逐条回读详情。_kb_endpoint 在首次登记关系时辨认 document: 与 role: 指向的本项目原记录，按编号查找或补建引用。端点与关系同时提交，任一端越界整笔回退。
- **迁移** 由 kb_migrate_preview 盘点，kb_migrate 导入未登记的档案、状态、直接关系、项目文档及分集文档。记录原档案及状态编号、已用媒体版本、机位和白模资料。重复导入不覆盖已有资源。

- **维护** kb_configure 设置作品名、语言及示例分类。kb_pair 锁定两端并核对同一作品及不同语言。普通关系保持库内约束。目录按资源一次统计分类数量，返回同作品的可用项目编号。origin 校验同一作品下的来源项目、原文归属、修订及行段。删除预览检查全部制作引用，历史重算预览区分实际采用的状态。kb_read 支持批量分项限字段读取。历史插改按显式值重算，保留后续清空、暂无和同值提交。字段转换检查资源及历史快照，校验预览指纹。kb_operation 原子写入操作记录及可选重试回执。素材被状态引用时拒绝删除。隔离用例见 tests/test_drama_kb.py。
- **规则** register_knowledge_skill 只登记未出现过的全流程技能。后台管理可显式读取停用条目。正文修改保留版本，显式保存以本次内容记版。

## v1.5 增量（Skill 父子与审核线，2026-11-11）

知识条目新增 `line=rule|suggestion|both`：普通规则默认规则线，技能默认两线都可用，建议规则保存为 `suggestion`。规则 `segments[]` 可保存每段 `skill_ids`，供审核按段装入固定参考 Skill，`segments` 与历史版本一起保存和恢复。技能状态、关键词、适用阶段、父子关系与组合迭代如上节；技能清单只把 enabled 纳入默认读取，draft/disabled 仍可通过状态过滤或详情查看。`create_knowledge`/`update_knowledge` 保存技能时强制写历史版本；`restore_knowledge` 同时恢复审核线、关键词、适用阶段、技能状态与父子/分组字段。相关验证见 `tests/test_drama_dual_line.py` 与 `tests/test_drama_api_full.py` 的技能附属文件与类型切换用例。

### 规则库分类与 Skill 读取（2026-11-14）

- 界面类型名称由“其他规则”改为“主要规则”，存储值仍保留 `其他规则`，旧数据与旧客户端不需要迁移；`skill` 名称保持不变。
- Skill 不接受界面修改读取时机和读取方式：新建、保存和恢复时统一为 `按需参考` + `summary`；主要规则继续保留原有四类时机和三种读取方式。
- `skill_description()` 从 Skill 正文解析描述：优先 front matter 的 `description:`，否则取第一个非标题段落，最多 200 字；解析不到返回空，列表仍可用名称。
- `validate_skill_references()` 校验采用清单：Skill 必须存在、启用、适用当前阶段；指定修订号时必须是当前修订或历史版本中存在。编号不存在、停用或阶段不匹配抛 `INVALID_SKILL_REFERENCE`，由保存和阶段审核共用。

## v1.2 增量（2026-11-04）

文档类型增加 `director_design`、`handover`，支持文档级 `required_reading`、`applies_to` 阶段、适用集范围与只改交接设置的局部更新。知识规则新增 `review_stages` 字段和四阶段归一化；旧“最后检查”规则读取时只映射为写提示词。服务层不新增数据库轮询。

规则的适用范围改为按项目“风格与题材”分类，由 `rules.py` 统一解析；项目和规则写入时分类只去首尾空白，规则不再逐项目选择。`list_knowledge` 支持分类筛选并返回适用标签；旧 `scope` 参数转换后返回升级提示，恢复旧历史版本同样转换。旧规则的迁移预览和执行由 `rules.py` 提供，启动时幂等补迁移。

规则正文分段由 `rules.py` 解析：列表、详情、新建、更新、整篇上传和恢复都会返回完整字母段、全局说明段、分段状态、异常和 `segments_stale`/`requires_recalibration` 提醒。解析只读正文，不新增字段落库、不轮询数据库；只改某一行时标记仍在，分段随读取自动重算。

素材需求支持跨阶段使用：写剧本、导演设计、转分镜可先建项目级或分镜段级需求，槽位允许暂不填；写提示词时新建需求带 `prompt_ids` 会直接把占位素材写入目标提示词，`link_asset_request` 可把未响应需求链接到指定提示词槽位。需求响应后沿用既有应用流程把正式素材写回槽位；已响应、取消或删除的需求不再允许链接。分镜稿新增 `sync_storyboard`，在结构化段改动后整篇更新正文并对齐段号/时长。

## 2026-11-07 增量（图片编号与生图依赖）

图片/场景/道具/声音类素材需求全部携带 `image_no`（必填，任意格式不超过 20 字符，同一分镜段内唯一，不同段可重复；页面建素材留空时自动生成 `pic-N`）和 `depends_on`（`[{image_no, relation}]`，声明母版重绘、同机位变体、反向机位、参考音色等依赖关系）。

校验：`_image_pool` 汇总项目内带编号的需求与独立素材（需求自己的占位素材不入池，避免需求与占位互撞）；同段重复返回 `DUPLICATE_IMAGE_NO`；依赖解析同段优先，本段没有时要求全项目唯一，否则 `AMBIGUOUS_IMAGE_NO`；编号不存在返回 `DEPENDENCY_NOT_FOUND`；自依赖、超 20 字符直接拒绝。`create_asset_request` 支持 `requests` 数组一批提交，同批内依赖允许前向引用（`_check_depends` 以批内编号集合豁免未落库的父图），同段同编号整批拒绝。

素材同步：页面手动建素材（`create_asset`）缺省自动生成项目内可用编号（`_next_image_no` 取 `pic-N`，声音类同样）且可改，素材详情可编辑编号与依赖；需求响应转正（`_finish_asset_request`）时占位素材已随需求带编号，合并到已有素材时保留该素材自己的编号。链接需求到分镜段时补一次同段编号查重。旧数据没有编号继续兼容，只在新的写入时校验。依赖链是后续按序生成（生图与声线）的编排数据基础，生成管线本身本期不实现。

同日增量（生成参考，晚间返工口径）：需求与素材只保留 `main_image` 主参考编号（1 张，可空，不能是本图或声音素材编号）；副参考列表 `ref_images` 已取消，需求/素材写入即拒绝。声音类需求/素材不设依赖与参考，写入依赖或参考字段直接拒绝，也不能被依赖或参考（编号解析器拒绝指向声音的目标）。每个编号经 `_resolve_image_no` 按依赖同款规则解析（同段优先、跨段须全项目唯一、缺失 `DEPENDENCY_NOT_FOUND`、歧义 `AMBIGUOUS_IMAGE_NO`、同批豁免）。生成用提示词可写“中括号＋编号”（如 `[room-n]`）引用其他图，平台后续把中括号替换为实际投喂生图工作流的图片输入，当前版本只做约定不替换。

## 2026-11-07 增量（分镜编号单一来源与快照诊断）

分镜段 `order` 是唯一顺序来源，`no` 不再独立维护：`ordered_segment_rows(..., renumber=True)` 同时写入连续 `order` 和 `no`，读取列表、生成快照、插入、重排、移动和删除后都会对齐。`create_segment` 的 `no` 取插入位置，传入不一致值返回 `INVALID_ARGUMENT`；`update_segment` 拒绝单独修改 `no`。`reorder_segments` / `move_segment` 返回 `order_changed` 和 `no_changed`，不再出现只改 order 的静默成功。

## 2026-11-08 增量（生图字段与生图工作流）

素材需求增加 `gen_mode`（`text_to_image` / `image_to_image` / `reference_to_image`，也接受中文标签）、`negative_prompt`（三种生图形式共用，2026-11-21 起不再只给参考生图）和 `source_prompt`（基准提示词快照）。三者随创建、修改、查询和响应同步；声音类强制清空。存量需求允许为空，由写作 agent 通过 MCP 补齐；提交生成时才强制校验。`list_asset_requests` 支持按生图形式和“缺生图形式/缺主参考”过滤，并返回中文标签。

新增 `drama_image_workflow` 实体：按生图形式登记启用的工作流文件（对象存储键或来源路径）、名称、模型覆盖、备注和修订号。模型覆盖按节点类型替换 `unet_name`、`clip_name`、`vae_name` 等，用于同一画布在不同机器上适配已安装模型。`list_image_workflows`、`create_image_workflow`、`update_image_workflow`、`delete_image_workflow` 提供 REST 和 MCP 管理入口；本版不做可视化配置页。

分镜稿快照按 `order` 生成，`_snapshot_mismatch` 返回第一处不一致的 index、期望值与实际值；保存、整篇上传和 `sync_storyboard` 冲突时错误只带 `mismatch`，不再附带整份快照。素材类型和一级分类校验补 `field` 与 `allowed_values`，便于调用方直接修正。

知识条目的 `priority` 在新建和修改时统一规范为整数（兼容 `1`、`P2` 等历史写法）；审核、四阶段资料包和规则列表排序共用 `priority_value`，不再因字符串与整数混排抛异常。

## 2026-11-08 增量（行级编辑参数兼容）

- `replace_text` 的 `line_no` 改为可选：不传时在全文定位 `old_text`，多处匹配要求指定 `occurrence`，返回实际变化的行号；传 `line_no` 时仍用 `expected_line` 防错位。
- `replace_line` 接受 `text` 作为 `content` 的兼容写法；行号同时接受 `line`（仅整数）作为 `line_no` 的兼容写法。文档、提示词和知识条目的行级编辑共用该入口。

## v1.6 增量（文档归属：集内 / 项目全局，2026-11-18）

依据 [文档归属技术方案](../../../版本/v1.6/审核流程可配置/文档归属/技术方案/文档归属技术方案.md)。

- **字段与归一化**：文档 `data` 增加 `scope=episode|project`；`doc_scope(data)` 显式值优先，缺失或非法时一律按项目全局，不按 `episode_id` 反推；`document_scope_view(data)` 对外补 `scope` 与 `scope_label`（集内/项目全局）。旧文档不批量写回。
- **三处一致**：`data.scope`、`data.episode_id`、实体 `parent` 必须一致；集内 `parent=episode_id`，项目全局 `parent=project_id`。新建、修改和专用动作都同步 `parent`。
- **新建**：`create_document` 接受 `scope`；不传 `scope` 时只传 `episode_id` 按集内、都没传按项目全局（兼容旧前端）；集内必须有本项目的集，项目全局不能带 `episode_id`；冲突抛 `SCOPE_MISMATCH`。新增文档类型 `director_analysis`（导演分析稿），写入必须 `scope=episode` 且有集，不能设为项目全局。
- **修改**：`update_document` 接受 `scope` 和 `episode_id`，只改归属也视为有效修改并递增修订号；`_scope_change` 统一解析——显式 `scope=project` 清空集、不需要传 `episode_id`；只传 `episode_id` 时沿用当前归属（项目全局拒绝）；导演分析稿不能改为项目全局。
- **错误一次返回**：文档新建、修改和专用归属动作会收集本次能独立判断的所有问题，通过 `error.errors` 一次返回；单条问题时保持原有错误码、状态码和提示口径。所有带 `errors` 的错误详情同时给出首个可操作错误、错误总数和本次可修正字段，状态说明单独放置、不覆盖正文退稿原因；相关验证见 `tests/test_drama_run_recovery.py` 的收件诊断用例。
- **专用动作**：`set_document_scope(document_id, payload)` 只改归属，参数 `scope`、`episode_id`、`expected_version`、`expected_revision`（也接受 `version`/`revision`）；不要求规则凭证，四阶段文档也可用，不被“正文只允许整篇上传”误挡。归属变化递增修订号；已有的阶段审核摘要保留原样，不自动失效、不自动重置，需要重审时由用户手动重新提交。
- **查询**：`list_documents(project_id, scope=all|project|episode)` 返回项目下全部文档并按归属过滤；`list_documents(episode_id)` 只返回该集集内文档（旧文档按项目全局，不出现在集内视图，可在文档中心改一次归属）；`project_detail.documents` 按 `scope=project` 返回，旧文档即使 `parent` 仍挂在集下也按项目全局返回。列表、详情和创建结果都带 `scope`/`scope_label`。
- **验证**：`tests/test_drama_scope.py` 覆盖新建与列表过滤、归属修改与父级同步、冲突拒绝、旧文档默认项目全局、导演分析稿约束、MCP 专用动作版本校验、项目必读只装项目全局、文档写入一次返回多个错误，以及节点配置装入非必读项目文档和集内文档；`tests/test_drama_api_full.py` 覆盖 `set-scope` 路由。

## v1.6 增量（文档与规则启停用，2026-11-18）

依据 [文档与规则启停用需求](../../../版本/v1.6/文档与规则启停用/业务需求.md)。

- **字段与归一化**：文档与规则条目 `data.enabled`，只有显式 `False` 停用，旧数据缺字段一律视为启用，不批量写回；`doc_enabled`/`rule_enabled` 归一化，`enabled_view` 对外补 `enabled` 与 `enabled_label`（启用/已停用）。技能条目继续用 `skill_status`，不混用两种标记。
- **阶段文档不可停用**：`STAGE_DOC_TYPES = (script, director_design, storyboard)`，创建与修改携带 `enabled=False` 都拒绝；提示词不在文档体系，原文不纳入。
- **新建/修改**：`create_document` 默认 `enabled=True` 并接受显式布尔；`update_document` 接受 `enabled`（非布尔拒绝、阶段文档停用拒绝），`没有要修改的内容` 判定键加入 `enabled`，返回带启用标签。
- **声明引用**：`validate_used_documents` 对已停用文档按 `INVALID_REFERENCE_DOCUMENT` 拒绝（提示先启用）；`upload_document` 携带 `used_documents` 时同样校验并保存，未携带时保留原声明。
- **规则条目**：`create_knowledge`/`update_knowledge` 的非技能规则接受 `enabled`；技能条目带 `enabled` 参数拒绝并提示用 `skill_status`；更新返回带启用标签。
- **查询**：`list_documents`、`project_detail.documents`、`list_knowledge` 都带 `enabled`/`enabled_label`，不过滤停用项（网页要能看到并恢复）。
- **验证**：`tests/test_drama_enabled.py` 覆盖阶段文档停用拒绝、停用后仍可编辑、列表带标签、重新启用恢复必读装入、声明引用拒绝（保存与组包双处）、规则停用退出凭证与组包、技能 `enabled` 参数拒绝、旧数据默认启用。

## 2026-11-22 增量（参考资料声明：跨集放开与借鉴说明）
依据 [读取记录与参考资料声明需求](../../../版本/v1.6/读取记录与参考资料声明/业务需求.md)。

- `validate_used_documents` 取消“集内文档必须同集”的限制：同一项目内可以引用其他集的文档，跨项目仍按 `INVALID_REFERENCE_DOCUMENT` 拒绝；已停用、已删除照旧拒绝。
- 新增 `split_reference_items`：把声明拆成编号清单与借鉴说明，声明项支持编号字符串或 `{"id": 编号, "note": 说明}`；新增 `clean_reference_notes`，只保留本次声明里确实出现的说明，说明截断到 500 字。
- `create_document`、`update_document`、`upload_document` 保存声明时同时写入 `used_document_notes`（编号到说明的映射）；未携带说明时不写该字段，历史稿子按无说明处理。
- 验证：`tests/test_review_flow.py` 覆盖同项目跨集声明成功、跨项目拒绝；`tests/test_stage_credential.py` 覆盖借鉴说明随声明保存。

## 2026-12-11 增量（最后检查覆盖物理世界整理与生图）

`REVIEW_STAGES` 从四阶段扩到六个工作环节（与 `WORK_STAGES` 同序）：写剧本、导演设计、物理世界整理、转分镜、生图、写提示词。`primary_review_stages` 按新口径归一，未知值仍丢弃。四阶段审核流程的环节集合不变，见 `stage_review.STAGES`；物理世界整理和生图的最后检查只进规则库配置与派工资料，由工作流对应审核步骤执行。

知识条目部分更新时“没有要修改的内容”的判断表补入 `review_stages`，只改适用任务也能保存，不必附带其他字段。

## 2026-11-22 增量（分镜段时长报错文案）

`_duration` 的拒绝提示改为“每一段最长 10 秒，按整数秒，超过请拆段”，与开工下发的硬规则同一口径；错误码仍是 `INVALID_ARGUMENT`，字段仍是 `duration`，允许值仍是 1—10。上限取值仍写死在 `_duration`，改可配置见[阶段硬规则可配置](../../../后续规划/阶段硬规则可配置/业务需求.md)。

## 2026-11-18 重要坑位（最后检查不是知识条目的 type）

规则库页面把“最后检查”显示为独立类型，但库里仍写作 `type='其他规则' + tasks=['最后检查'] + review_stages=[...]`；`RULE_TYPES` 只有 skill / 其他规则，不能加入“最后检查”。后端判断、MCP 查询、迁移和测试都按 tasks/review_stages 识别，不能按 type 识别。详见 `doc/私有配置/数据库连接与表结构说明.md` 的“最后检查规则的存储口径（重要坑位）”。

## v1.6.2 增量（取消采用：生效记录与打回留存，2026-12-13）

依据 [图片与素材默认生效需求](../../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/图片与素材默认生效需求.md)：图片、素材上传或生成成功即默认生效，只有用户明确打回才转待返修。

- 生效记录：新增模块级 `effective_record`、`rejection_record` 与实例方法 `_effective_fields`。素材需求上传完成（`respond_asset_request_file`）、链接复用（`respond_asset_request_link`）、绑定素材（`bind_asset`）和应用（`apply_asset_request`）成功时，在需求数据写 `effective`（`status=effective`、`source=uploaded|reused`、`at`、`asset_id`、`media_key`、`version`、`job_id`）及 `effective_history`；`apply` 保留兼容，不再是可用前置。
- 关键帧发布：`publish_keyframe` 生成的关键帧条目写 `effective`（`source=published`）并按图位给对应图片需求补同口径生效记录（`_mark_published_requests`），不再要求人工确认；复用其他关键帧成品时同样按“有可用图片且未被打回”判断，不再要求来源帧已确认。帧状态字段保持原值，是否可用由读取侧按默认生效口径判断。
- 用户打回：`review_keyframe` 收到 `changes_requested` 时，除原有意见外，把 `rejection`（原因、操作人、时间、素材与版本、范围）写入关键帧条目和对应图片需求（`_record_rejection`），需求置 `rework_status=待返修`；参考图打回把操作人和打回记录写进素材 `image_feedback`。原图、原生效记录和历史版本都保留可查。
- 保留校验：已收稿不覆盖、本轮独立审核隔离、冻结版本校验和重复交稿拦截不变。

## v1.6.2 增量（审核关联统一意见，2026-12-15）

依据 [分镜台、生成队列与返修需求](../../../版本/v1.6.2/生图流程/分镜台与生成队列及返修需求.md) 6.1.3：分镜台意见统一保存后，审核入口可以把本次备注、打回或确认关联到同一条意见，旧调用不传意见编号时保持原行为。

- 关键帧审核和参考图审核接受 `opinion_id` 或 `opinion_code`。关联前由 `repair_opinions.resolve_review_opinion` 核对意见项目、目标类型、关键帧、参考素材、文件版本和作用范围；针对需求、规划或镜头的意见不能挂到关键帧/参考图打回上，目标不符按 409 `OPINION_CONFLICT` 或 `VERSION_CONFLICT` 拒绝，跨项目或不存在按 404 处理，不把旧意见改挂当前图。
- 关联写入：关键帧与参考图的备注和打回记录都带 `opinion_id`、`opinion_code` 和 `note_id`；关键帧打回另带需求编号、图号，参考图打回另带素材、文件版本和作用范围。`_record_rejection` 仍把同一打回同步到对应图片需求，需求数据保留原图和原生效记录。
- 审核结果：打回时 `repair_opinions.link_review` 把审核记录写回意见并置“待返修”；关键帧确认时写确认记录并转“已处理”。同一意见对同一目标已处待返修时再次打回返回原结果（`reused=true`），不重复追加备注、打回或意见关联；普通存量备注和打回仍各自保留，不因关联意见被确认而改写。
- 验证：`tests/test_drama_repair_opinions.py` 的审核关联用例覆盖带意见编号打回只写一份备注/打回、同一意见不重复计数、普通存量审核独立保留、确认后未关联记录仍待返修、审核打回不新增生成任务；`tests/test_drama_images_review_ownership.py` 12 项和 `tests/test_drama_image_assets.py` 相关用例回归通过。


普通的多图素材登记在写占位素材前逐项对比提示词图号声明和参考用途。换图、插图或改序时必须在同次修改提交核对后的提示词，旧登记的绑定不能当成新配的审查依据。经正式交稿校验的内部调用继续使用原有图号绑定和后续复核；外部调用不能指定内部免重复校验参数。
