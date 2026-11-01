# mcp_api.py - 实现短剧 MCP 的技能、查询和写入工具

代码路径：`backend/drama/mcp_api.py`。
适用业务版本：v1.1。
状态：已实现（核心资源、提示词槽位与版本、软删除、生成队列、参考库和导出）。

## 职责与需求依据

短剧 MCP 的业务实现，向本机 MCP 桥提供三个工具：

- `skill`：从规则库读取 `type=skill` 的知识条目，返回技能主体和子文件，签发 20 分钟 `rules_token`；
- `query_drama`：查询项目、集、文档、分镜、提示词、素材需求、角色、素材、知识条目和工作流档案；
- `write_drama`：新建、修改、行级编辑、选中提示词、素材需求回填、知识绑定、工作流档案、运行模式和整篇 `.md` 上传。

除 `upload_document` 只读本机 `.md` 外，不接收文件、不写文件、不执行脚本，不修改直播 MCP 的工具面。

依据：[v1.1 MCP 接口规划](../../../版本/v1.1/技术方案/MCP接口规划.md)。

## 入口与输入输出

入口 `create_router(service, queue=None, reference=None)`，返回前缀为 `/api/drama-mcp` 的 `APIRouter`：

- `POST /api/drama-mcp/skill`
- `POST /api/drama-mcp/query`
- `POST /api/drama-mcp/write`

成功返回 `{ok:true,data:...}`；业务错误返回 `{isError:true,error:{code,message}}`，HTTP 仍为 200，便于 stdio 桥统一处理。

`query` 支持 `scopes`、`context`、`list`、`detail`、`search`、`grep`、`tree`；当前实现的资源：`project`、`episode`、`document`、`document_revision`、`segment`、`prompt`、`prompt_revision`、`asset_request`、`role`、`asset`、`knowledge_item`、`knowledge_revision`、`workflow_profile`、`generation_queue`、`reference_task`、`reference_episode`、`reference_source`、`reference_doc`、`queue_job`、`edit_clip`。带 `project_id` 查询参考文档时只返回已绑定该项目的文档，详情访问未绑定文档返回 `NOT_BOUND`；分镜段和提示词的列表与详情过滤已删除记录。

素材列表默认过滤生成视频和没有一级分类的素材，可按 `filters.type`、`filters.cat1`、`filters.owner` 分类读取。知识条目的 `scope` 对外返回项目名称，另带 `scope_ids` 保留原始项目编号；空范围显示为“通用”。知识条目详情按条目的读取方式返回正文：强制全文返回整篇；摘要只返回前 300 字并标记 `body_truncated`/`body_length`；按章节读取先返回章节目录，调用方再用 `chapter` 读取指定章节。`knowledge_revision` 可列出版本摘要或读取指定历史版本；写入动作 `restore_knowledge_revision` 需要规则凭证。

读取普通规则详情时额外返回 `rule_token`，只对当前条目和当前修订号有效，有效期 20 分钟；读取技能、参考资料或只做行级搜索不发写前凭证。

`grep` 按行搜索正文，返回命中行号和原文；支持 `keywords`/`q`、`mode=all|any`、`regex`、`case_sensitive`、`context_lines`、`limit`/`offset`，并可用 `resources`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`status`、`type`、`kind`、`archived`、`owner`、`cat1`、`cat2`、`tasks`、`title_contains` 混用筛选。默认资源包括项目、集、文档、分镜、提示词、角色、素材和知识条目；可显式加入 `document_revision` 和 `reference_episode`，后者返回字幕时间轴命中行。未显式指定 `status=deleted` 时跳过已删除的分镜段、提示词和知识条目。

`write` 当前实现：项目、集、文档、分镜、提示词、角色、素材、知识条目、素材需求、参考总结、工作流档案和运行模式，包含 `set_prompt_slots`、`save_prompt_version`、`restore_prompt_revision`、`delete_prompt`、`delete_segment`、`delete_knowledge_item`、`edit_knowledge_item`、`restore_knowledge_revision`、`edit_role`、`edit_asset`、`create_workflow_profile`、`update_workflow_profile`、`delete_workflow_profile`、`unbind_knowledge_item`、`set_run_mode`、`upload_document`。需要在独立事务执行的动作走 `managed`：`submit_generation`、`generate_prompt`、`batch_generation`、`second_pass`、`cancel_generation`、`pause_generation`、`export_episode`、`fetch_reference`、`compile_workflow`、`validate_workflow`。批量生成和批量二采虽然服务端可执行，但按确认不写进 MCP 工具描述。

`upload_document` 按 `file_path` 只读本机 `.md`，整篇替换 `document_id`、`prompt_id` 或 `knowledge_id` 指向的正文，替换前内容写入历史版本。文件限制 200KB、解码后正文 50000 字；只接受 `.md`，拒绝空文件和二进制控制字符；按 BOM、UTF-8、GB18030 顺序自动解码，换行统一为 LF。必须带 `expected_version` 和 `expected_revision`；`dry_run` 只校验文件、版本和分镜稿一致性。知识条目按是否规则、是否带 `segments` 区分规则、参考总结和原始字幕；字幕正文变化时同步时间轴。返回只给摘要（编号、资源类型、修订号、版本、历史版本号、字数、行数、内容哈希、编码、字节数），不回传正文或历史正文。

写剧本、转分镜、写提示词三类动作在原有技能凭证之外，还要求提交该任务全部“创作前必读”规则的 `rule_tokens`。任务规则按项目绑定或适用范围、`tasks` 和 `timing` 匹配；技能类型、“按需参考”和其他任务规则不参与。缺规则凭证返回 `RULES_NOT_READ` 并列出缺少的规则标题；规则修订号变化后旧凭证失效。

文档写操作只返回成功摘要：编号、类型、标题、修订号、版本、内容哈希、字数、行数、变更行号，不回传整篇正文。保存版本后按“文档编号 + 正文哈希”计算内容密钥，命中“交付前检查”规则时附带检查文档：新内容第一次返回检查全文，同一内容再次保存只提示按之前文档检查，同一文档 30 分钟内提醒满 3 次后不再提醒。

## 处理流程与依赖

- `DramaMcp` 包装 `DramaService`；普通读写走 `service.db.transaction()`，生成、导出、参考抓取和工作流编译走 `managed` 独立事务。
- `skill` 从规则库筛选 `type=skill` 的未删除知识条目，按 `skill_id` 返回主体和子文件；主体取条目正文，子文件取条目里的 `files`，拼接内容摘要写入规则凭证。技能读取不再依赖后端文件目录。
- 写文档、分镜稿、提示词、提示词槽位和版本、知识正文前必须携带有效 `rules_token`；缺失返回 `RULES_NOT_READ`，过期返回 `RULES_TOKEN_EXPIRED`。删除提示词同样需要规则凭证。
- 读取普通规则详情时签发该规则当前修订号的 `rule_token`；写剧本、转分镜或写提示词时，先按动作解析所属项目和任务，再校验该任务全部“创作前必读”规则的凭证，缺一条即拒绝并返回标题。规则修订号变化后旧凭证自动失效。
- 保存文档版本后读取“交付前检查”规则，用 `drama_delivery_check` 实体按文档记录内容密钥、提醒次数和 30 分钟窗口；新内容首次返回检查全文，同内容只提示，满 3 次后抑制。
- 查询列表只返回摘要；详情返回正文、历史版本和引用。已删除的分镜段和提示词不返回。
- `upload_document` 先读文件和校验版本，再替换正文并生成历史版本；文件、格式或版本校验失败时不写库。历史版本保存正文快照，不保存文件路径，原文件后续改动或删除不影响已保存内容。
- `edit_reference_summary` 和 `edit_reference_episode` 复用参考库的编辑函数，统一追加历史版本并同步字幕时间轴。
- 参考来源按参考文档的来源字段聚合；总结文档按是否有来源引用或总结类型区分；剪辑映射返回平台时间线的采用状态，不包含外部软件状态。
- 写入失败统一转成 `DramaError` 错误码，不返回堆栈或路径。

## 约束、异常与日志

- 技能凭证和规则凭证只存在进程内，重启后失效；有效期均为 20 分钟。规则凭证按条目和修订号校验，规则更新后必须重新读取。
- 不缓存查询结果。
- 除 `upload_document` 只读本机 `.md` 外，不接收文件上传；图片、音频和视频仍由页面或本机导入。上传不写文件、不复制、不遍历目录，路径只支持单个 `.md`。
- 审计和幂等键尚未接入，留待后续阶段。

## 验证与限制

`tests/test_drama_mcp.py` 覆盖规则库技能清单与详情、MCP 新建和编辑 skill 条目、重复技能编号拒绝、规则凭证、任务必读规则逐条凭证与缺项拒绝、规则修订后旧凭证失效、交付前检查首次全文/同内容提示/三次上限、写操作只回成功摘要、项目/集/文档创建、无凭证拒绝、行级编辑、保存历史版本、提示词槽位与版本、提示词和分镜段删除、知识条目版本与删除、知识读取方式分流、素材目录过滤、参考来源/总结/队列/剪辑查询、工具描述与处理分支一致性、素材需求绑定与应用、列表查询和搜索，以及整篇 `.md` 上传：文档/提示词/规则/参考总结/字幕替换与历史版本、CRLF 归一、GB18030 自动转码、非 `.md`、空文件、超限和版本冲突拒绝、`dry_run` 不落库；`tests/test_drama_runtime.py` 覆盖队列查询、提交生成和取消；`tests/test_drama_api_full.py` 覆盖全部 MCP 路由、工作流档案写读、运行模式、批量生成动作和参考文档项目隔离；`tests/test_mcp_grep.py` 覆盖短剧文档和提示词按行搜索、类型/项目/资源筛选和 all/any 多关键词。

尚未实现：真实二采、片段替换和外部剪辑工程写入；幂等与审计尚未接入。
