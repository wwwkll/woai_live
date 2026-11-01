# service.py - 实现短剧实体、版本控制、素材校验与软删除

代码路径：`backend/drama/service.py`。
适用业务版本：v1.1。
状态：已实现（项目、场、文档版本、分镜、提示词槽位与版本、软删除、素材归属与分类校验、角色提升为数字人、知识库、工作流档案与运行模式）。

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
- 文档：`list_documents`、`create_document`、`update_document`、`save_document`、`upload_document`、`document_revisions`、`restore_document`、`archive_document`；分镜稿保存时可传 `segment_snapshot`，与结构化分镜段不一致时返回 `STORYBOARD_SYNC_CONFLICT`；`upload_document` 整篇替换当前草稿并把替换前草稿追加为历史版本，分镜稿同样检查一致性
- 分镜：`list_segments`、`create_segment`、`update_segment`、`delete_segment`、`set_segment_refs`；支持场归属、台词、分镜描述和工作流档案；删除默认拒绝有提示词或视频的段，带 `force` 才级联软删除
- 提示词：`list_prompts`、`create_prompt`、`update_prompt`、`upload_prompt`、`set_prompt_slots`、`save_prompt_version`、`prompt_revisions`、`restore_prompt`、`delete_prompt`、`select_prompt`；槽位只写 `ref_image_N`/`ref_audio_N`，换槽位时把旧状态追加到 `versions`；`upload_prompt` 整篇替换正文，替换前正文、引用和槽位进历史版本
- 素材需求：`list_asset_requests`、`create_asset_request`、`update_asset_request`、`bind_asset`、`apply_asset_request`、`replace_asset_request`、`cancel_asset_request`
- 角色、素材、场景大类：`list_roles`、`create_role`、`update_role`、`promote_role`、`list_assets`、`create_asset`、`update_asset`、`delete_asset`、`list_scene_categories`、`create_scene_category`、`update_scene_category`、`delete_scene_category`；角色返回参考图缩略信息和声音素材引用，素材返回被哪些集/段/提示词引用；`promote_role` 新建数字人并回写角色关联，数字人档案记录来源角色、来源项目和来源角色名
- 知识库：`list_knowledge`、`create_knowledge`、`update_knowledge`、`upload_knowledge`、`restore_knowledge`、`knowledge_revisions`、`delete_knowledge`、`bind_knowledge`、`unbind_knowledge`、`knowledge_bindings`；支持规则类型、适用任务、读取时机、适用范围、优先级和项目过滤；规则类型只能是 skill 或其他规则，skill 必须带唯一技能编号；保存版本时快照标题、正文、范围、任务、时机、读取方式和优先级，恢复时整条回退并生成新的修订；`upload_knowledge` 整篇替换规则、参考资料、参考总结或字幕正文，替换前内容写入历史版本，字幕同时同步时间轴
- 工作流档案：`list_workflow_profiles`、`create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`
- 运行模式：`get_mode`、`set_mode`；`DRAMA` 模式在直播活动时拒绝

输入为普通字典，输出为 `dump()` 后的实体字典，包含 `id`、`kind`、`parent`、`status`、`version`、`created`、`updated` 和业务字段。

## 处理流程与依赖

- 写操作在调用方的事务中执行；服务不自行提交事务。
- 更新带 `version` 校验，文本编辑带 `revision` 校验。
- 删除统一用软删除；分镜段、提示词、知识条目和素材的列表和详情过滤已删除记录。删除分镜段按需级联提示词、素材需求关联和时间线片段；删除素材时若仍被提示词或角色引用则拒绝，需先解除引用。
- 文档保存把当前草稿追加到 `versions`，旧版本只读；恢复历史版本生成新的草稿修订。整篇上传把替换前草稿追加为历史版本，再以新内容作为当前草稿；分镜稿上传同样先检查与结构化分镜段是否一致。
- 提示词正文、介绍、引用或槽位任一变化前，自动把旧正文、引用和槽位追加到 `versions`；保存版本和恢复历史版本都递增修订号；整篇上传按同一规则先快照旧内容。
- 行级编辑由 `apply_line_edit()` 处理，支持替换整行、行内替换、插入、删除、追加和显式整篇替换。
- 素材需求可关联多个分镜段；应用时把素材写入目标提示词的 `refs` 和 `slots`，并递增提示词修订号。目标提示词已有视频时只写入 `rerun_suggested` 等标记，不自动替换视频。
- 素材按类型校验：人物参考和道具必须有本项目角色归属；场景不设所属；人物参考分类固定为角色定妆；道具分类只能是角色道具、剧情道具或场景道具；声音分类只能是角色声音或其他声音，角色声音必须有角色归属。二级分类不再接收和展示，生成镜头也不进入素材库列表。
- 提升为数字人时拒绝直播运行中、重名和重复提升；数字人校验失败时不写角色关联。
- 槽位统一存 `ref_image_N` / `ref_audio_N`；写入前把 `Picture N` / `Audio N` 转成机器名。图片槽位只接受人物参考、场景、道具、姿态，声音槽位只接受声音素材。
- 换槽位时只从当前 `refs` 移除不再被任何槽位使用的旧素材，旧值保留在历史版本里。
- 知识条目用 `kind=rule|reference` 区分，规则再用 `type=skill|其他规则` 区分；项目通过 `drama_binding` 绑定。规则的绑定由适用剧目自动维护：通用绑定全部现有项目，指定项目只绑定对应项目，保存、恢复和新建项目时都会同步；删除规则时自动取消这些派生绑定。参考资料仍按项目显式绑定，删除已绑定参考资料返回 `REFERENCED` 并列出项目。
- skill 规则保存 `skill_id` 作为 MCP 调用标识，编号只允许字母、数字、短横线和下划线且全局唯一；切换为其他规则时移除技能编号，skill 不参与项目绑定同步。
- 知识条目的任务、读取时机和适用范围在写入时归一：英文任务代码转中文任务名，旧时机代码转中文，适用范围里的项目名转项目 ID；读取时也做同样转换，保证旧导入数据能按任务筛选。
- `knowledge_version()` 统一生成历史版本：标题、正文、范围、任务、时机、读取方式、优先级，存在时一并保存类型、来源引用和字幕时间轴；知识条目保存、整篇上传、参考总结和字幕编辑共用这一结构。恢复历史版本时同步恢复类型和来源引用，并重新同步字幕时间轴。

## 约束、异常与日志

- 业务错误抛 `DramaError(code, message, status)`；API 统一转换为 `{ok:false,error}`。
- 版本冲突返回 409；对象不存在返回 404；参数和槽位错误返回 400。
- 整篇替换必须 `confirm_full_replace=true`；`upload_document` 是显式上传入口，不需要该确认，但仍要求版本和修订号一致。
- 行号从 1 开始；期望原文不一致返回 `LINE_MISMATCH`，多处匹配未指定位置返回 `AMBIGUOUS_MATCH`。
- 不记录密钥或媒体内容；上传只接收已解码的文本，不保存文件路径。

## 验证与限制

`tests/test_drama.py` 覆盖文档保存/恢复、修订冲突、提示词行级编辑与选中、素材需求多段共享和应用、角色/素材/知识库绑定；`tests/test_drama_api_full.py` 覆盖提示词正文变化自动写入历史并恢复、提示词槽位改绑、文档/知识条目历史版本保存与恢复、提示词与分镜段软删除、知识条目整条快照和删除保护、素材归属/分类校验、素材更新后的建议重跑标记和角色提升；`tests/test_drama_mcp.py` 覆盖同一批动作的 MCP 入口、素材写入校验，以及文档/提示词/知识条目/参考总结/字幕的整篇上传、历史版本和字幕时间轴同步。

尚未实现：素材上传界面、旧视频自动清理和特定第三方剪辑工程写入。
