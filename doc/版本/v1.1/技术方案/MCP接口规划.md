# v1.1 短剧 MCP 接口规划

适用版本：v1.1。状态：核心资源、提示词槽位与历史版本、软删除、知识条目版本/删除、生成队列、参考库、工作流档案、运行模式、通用导出包、集时间线与剪映草稿已实现；批量生成和批量二采按确认不写进工具描述；时间线换片/采用和工程导出的 MCP 动作、Premiere 工程尚未实现。新增 `upload_document`：按本机 `.md` 文件路径整篇替换文档、提示词、知识条目或参考库正文，替换前内容自动存成历史版本。依据：[v1.1 业务需求](../业务需求/业务需求.md)、直播素材策划 MCP 的现有实现。

当前实现范围（2026-11-01）：

- 查询：核心资源、提示词历史版本、参考来源、参考总结、单任务详情、平台剪辑映射、工作流档案；
- 写入：提示词槽位直接改、提示词版本保存/恢复、提示词和分镜段软删除、知识条目保存/删除、工作流档案增删改、解绑知识、运行模式；
- 整篇上传：`upload_document` 读取本机 `.md`，替换文档、提示词、知识条目/规则、参考库总结或字幕正文，并把替换前内容写入历史版本；参考库总结和字幕的普通编辑也补上了同样的历史快照。
- 工具描述已删掉没有数据模型的 `workflow`、`workflow_revision`，不再出现“声明了但没实现”的查询资源；
- 本文其余章节保留完整规划，未实现项按实际代码和上方状态为准。

## 1 目标与边界

短剧 MCP 是独立于直播素材 MCP 的本机 stdio 服务，只服务短剧创作。

- 工具数量保持少：只提供 `skill`、`query_drama`、`write_drama` 三个工具。
- 查询和写入能力做深：查询覆盖项目、剧本、分镜、提示词、角色、素材、规则、参考库、队列和剪辑映射；写入覆盖新建、删除、插入和行级修改。
- 不重写现有直播 MCP。直播的 `query_materials` / `write_materials` 保持原样，短剧另开服务。
- 修改已有长文本默认走行级操作，不默认整篇覆盖；只有新建对象或显式确认时才整体写入。`upload_document` 是单独的显式整篇上传入口，不再要求 `confirm_full_replace`。
- 本机 stdio、不监听端口、不鉴权，与直播 MCP 的接入边界一致。文件访问只开一个例外：`upload_document` 按调用方给的路径只读本机 `.md`，不写文件、不复制、不访问目录。

## 2 工具面

| 工具 | 作用 |
| --- | --- |
| `skill` | 读取规则库中 `type=skill` 的条目。不传技能返回清单；传技能返回主体与全部子文件，并签发 20 分钟规则凭证。 |
| `query_drama` | 只读查询。覆盖项目、剧本、分镜、提示词、角色、素材、规则、参考库、队列和剪辑映射。 |
| `write_drama` | 写入。覆盖项目、剧本、分镜、提示词、角色、素材、规则、参考库、生成、二采和外部剪辑动作。 |

不新增第四个“剪辑 MCP”。外部剪辑的导出和替换动作放在 `write_drama` 里，通过动作区分。

## 3 query_drama

### 3.1 参数

| 参数 | 说明 |
| --- | --- |
| `action` | `scopes`、`context`、`list`、`detail`、`search`、`grep`、`tree` |
| `resource` | `project`、`episode`、`script`、`segment`、`prompt`、`role`、`asset`、`rule`、`reference_source`、`reference_episode`、`reference_doc`、`queue_job`、`edit_clip` |
| `project_id` | 除 `scopes` 和 `grep` 外必填；参考库全局资源可只传 `project_id` 做绑定过滤 |
| `episode_id` / `segment_id` / `prompt_id` | 按资源选填 |
| `ids` | 批量读取，单次最多 50 个 |
| `filters` | 按资源定义，见下表 |
| `detail_options` | 控制是否返回完整正文、字幕时间轴、来源引用等 |
| `page` / `page_size` | 默认 1 / 20，最大 50 |
| `keywords` / `q` | `grep` 的关键词；可以是单个字符串或字符串数组，最多 20 个 |
| `mode` | `grep` 多关键词模式：`all`（默认，全部命中）或 `any`（任一命中） |
| `regex` / `case_sensitive` | `grep` 是否按正则、是否区分大小写；默认字面量、不区分 |
| `context_lines` | `grep` 附带的前后文行数，0～3 |
| `limit` / `offset` | `grep` 返回条数和偏移，默认 100，最大 500 |
| `resources` | `grep` 搜索的资源类型数组；不传时搜索该 MCP 的默认正文资源 |
| `sort` | `updated_desc`、`updated_asc`、`created_desc`、`created_asc`、`name_asc` |

### 3.2 资源与筛选

| 资源 | 列表返回 | 详情返回 | 常用筛选 |
| --- | --- | --- | --- |
| `project` | 名称、画幅、集数、分镜段数、已选数、状态 | 项目设置、分集摘要、角色和规则绑定 | 状态、关键词 |
| `episode` | 集号、标题、时长、分镜段数、已选数、状态 | 分集概览、分镜段摘要、时间线状态 | 状态、关键词 |
| `document` | 文档类型、标题、当前草稿、已保存版本数 | 当前草稿正文、版本列表、关联集 | 类型、状态、关键词 |
| `document_revision` | 版本号、保存时间、摘要 | 只读正文、差异摘要 | 文档、版本 |
| `segment` | 段号、时长、提示词数、选中提示词、状态 | 完整分镜描述、引用素材、提示词列表 | 集、状态、关键词 |
| `prompt` | 提示词编号、状态、视频状态、是否选中 | 完整原始提示词、Picture/Audio 引用、视频结果 | 段、状态、关键词 |
| `prompt_revision` | 版本号、保存时间、提示词编号 | 只读正文、引用和槽位 | 提示词、版本 |
| `asset_request` | 需求说明、目标槽位、用途段/提示词、优先级、状态 | 素材描述、上传结果、应用的提示词版本、共享段 | 项目、段、提示词、状态 |
| `role` | 角色名、类型、关联数字人、参考图数、声音 | 人设、外观、参考图清单、引用素材 | 类型、关键词 |
| `pose` | 姿态名、所属角色、参考图数、使用段数 | 姿态说明、参考图、关联段 | 角色、关键词 |
| `asset` | 名称、类型、一级分类、所属、引用次数 | 说明、归属、分类、引用关系、关联角色 | 类型、一级分类、所属、关键词 |
| `knowledge_item` | 类型（规则/参考资料）、标题、适用范围、绑定项目 | 正文、来源引用、适用任务、历史版本 | 类型、项目、任务、关键词 |
| `knowledge_revision` | 版本号、保存时间、标题 | 只读正文、范围、任务、读取方式和优先级 | 知识条目、版本 |
| `reference_source` | 平台、UP 主/合集/单集、作品数 | 来源详情、作品列表 | 类型、关键词 |
| `reference_episode` | 标题、UP 主、时长、字幕段数、拆解状态 | 字幕时间轴、全文、总结文档列表 | 来源、是否有字幕、是否已拆解 |
| `generation_queue` | 运行模式、当前任务、等待数、暂停原因 | 任务参数、降级记录、失败原因 | 无 |
| `edit_clip` | 集、段、当前提示词、视频状态、外部剪辑状态 | 剪辑映射、替换记录、第三方片段编号（待定） | 集、段、状态 |
| `workflow_profile` | 档案名、阶段数、适用模型、版本 | 阶段、节点契约、参数映射、输出规则 | 模型、关键词 |
| `workflow` | 段/提示词、档案、版本、校验状态 | 节点、参数、引用槽位、输出、原始 JSON（可选） | 段、提示词、档案、校验状态 |
| `workflow_revision` | 版本号、保存时间、校验状态 | 只读节点/参数快照 | 工作流、版本 |

`document` 的类型包括：`script`（剧本）、`storyboard`（分镜稿）、`setting`（人设）、`world`（世界观/背景）、`character_visual`（角色视觉设定）、`plot_plan`（剧情规划）、`operations`（运营）、`decision`（决策记录）、`research`（调研）。草稿和历史版本由文档状态与版本表达，不单独建类型。

### 3.3 action 行为

- `scopes`：返回项目清单和每个项目的集数、段数、状态。
- `context`：返回项目或分集的上下文，供外部 Agent 开始工作前读取；不返回全量正文。
- `list`：分页列表，只返回摘要，不返回长正文。
- `detail`：按编号返回完整对象；`detail_options` 控制是否带正文、字幕时间轴、来源引用、历史版本。
- `search`：在当前项目内跨资源搜索标题和正文摘要，返回类型、编号、标题和片段；用于文档很多时先定位。
- `grep`：按行搜索正文，返回命中的行号、原文和命中关键词；不返回未命中行。支持 `resources`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`status`、`type`、`kind`、`archived`、`owner`、`cat1`、`cat2`、`tasks`、`title_contains` 混用。默认搜索项目、集、文档、分镜、提示词、角色、素材和知识条目；显式加入 `document_revision`、`reference_episode` 可搜索历史版本和字幕时间轴。行号与 `replace_line` 等行级编辑一致。
- `tree`：返回场景大类、素材一级分类、规则任务清单等目录树，供模型按分类读取，避免一次读全库。

### 3.4 统一约定

- 列表只返回摘要；正文、字幕全文、来源引用和历史版本只在详情返回。
- 单次结果最多 128KiB；超限返回 `RESULT_TOO_LARGE`，提示缩小范围或改用 `ids`。
- 单次请求体最多 256KiB。
- `upload_document` 的 `.md` 文件最多 200KB，解码后正文最多 50000 字；超限返回 `PAYLOAD_TOO_LARGE`。该动作只回摘要，不回传正文或历史正文。
- 参考库字幕详情默认最多返回 200 条时间轴；超过时按 `start/end` 范围分段读取。
- 查询使用同一数据库快照，不跨快照混合。

## 4 write_drama

### 4.1 参数

| 参数 | 说明 |
| --- | --- |
| `action` | 见 4.2 |
| `project_id` / `episode_id` / `segment_id` / `prompt_id` / `document_id` / `rule_id` / `role_id` / `asset_id` / `reference_doc_id` | 按动作选填 |
| `expected_version` | 对象版本；更新和删除必填 |
| `expected_revision` | 文本修订号；编辑正文和提示词必填 |
| `rules_token` | 写剧本、提示词或规则正文时必须携带，来自 `skill` 详情 |
| `rule_tokens` | 写剧本、转分镜、写提示词时提交该任务全部创作前必读规则的逐条凭证，来自规则详情 |
| `idempotency_key` | 写动作幂等键 |
| `dry_run` | 只校验并返回差异，不落库 |
| `operation` | `replace_line`、`replace_text`、`insert_lines`、`delete_lines`、`append_lines`、`replace_all` |
| `line_no` / `line_count` | 目标行号和行数 |
| `expected_line` / `expected_lines` / `expected_anchor` | 期望行内容，用于冲突检测 |
| `anchor_line` / `position` | 插入锚点和 before/after |
| `lines` | 插入内容，1～20 行 |
| `old_text` / `new_text` / `occurrence` | 行内替换 |
| `content` | 新建对象正文，或显式整篇替换时的正文 |
| `file_path` | `upload_document` 读取的本机 `.md` 路径；只读，支持绝对路径，不写文件 |
| `confirm_full_replace` | 整篇替换必须显式为 true |
| `payload` | 新建或更新对象的字段 |
| `ids` / `filters` | 批量提交生成、二采或替换时使用 |

### 4.2 动作清单

**项目与分集**

- `create_project`、`update_project`
- `create_episode`、`update_episode`

**剧本、分镜稿与项目文档**

- `create_document`、`edit_document`、`save_document`、`delete_document`
- `upload_document`：读取本机 `.md` 整篇替换文档、提示词或知识条目正文，替换前内容存成历史版本
- `archive_document`：把当前文档移入历史稿，不删除版本
- `restore_document_revision`：把指定历史版本恢复为当前草稿，生成新的修订
- `edit_document` 只改当前草稿；`save_document` 把草稿保存成新的历史版本

**分镜与提示词**

- `create_segment`、`update_segment`、`delete_segment`
- `set_segment_refs`：设置某段的引用素材列表，不改写提示词槽位
- `set_segment_review_state`：标记待看、已看、已接受、需重做
- `create_prompt`、`delete_prompt`、`select_prompt`
- `edit_prompt`
- `set_prompt_slots`：直接设置提示词的 `ref_image_N` / `ref_audio_N` 槽位，旧状态进历史版本
- `save_prompt_version`、`restore_prompt_revision`：保存和恢复提示词历史版本

**角色、姿态与素材**

- `create_role`、`update_role`、`delete_role`
- `create_pose`、`update_pose`、`delete_pose`、`bind_pose_refs`
- `create_asset`、`update_asset`、`delete_asset`
- `set_asset_owner`、`set_asset_category`

**知识库**

- `create_knowledge_item`、`edit_knowledge_item`、`save_knowledge_item`、`restore_knowledge_revision`、`delete_knowledge_item`、`bind_knowledge_item`
- 知识条目用 `kind=rule|reference` 区分规则和参考资料；项目只绑定知识条目，参考库不保存项目内容。
- `create_reference_source`、`request_fetch`
- `edit_subtitle`

**工作流**

- `create_workflow`：从工作流档案为某段/某提示词创建工作流
- `update_workflow`：修改工作流元数据、档案或启用状态
- `edit_workflow`：按节点和参数修改，不整份重写
- `set_workflow_prompt`：修改工作流里的提示词字段
- `set_workflow_refs`：绑定 Picture/Audio 槽位
- `compile_workflow`：从模板、提示词和引用重新编译
- `validate_workflow`：静态检查节点、参数、引用和输出
- `save_workflow_version`：把当前工作流保存成新的历史版本
- `delete_workflow`
- `submit_workflow`：提交已校验工作流到共用生成队列

**素材需求**

- `create_asset_request`：大模型提需求，指定项目、集、分镜段、提示词、槽位、需求说明、素材描述和优先级
- `update_asset_request`：修改需求说明、素材描述、槽位或优先级
- `cancel_asset_request`：取消需求
- `bind_asset_to_request`：把已经上传的素材绑定到需求
- `apply_asset_request`：把素材写回提示词和工作流槽位，生成新版本
- `replace_asset_request`：为同一需求换素材并重新应用

**生成与剪辑**

- `submit_generation`：提交一条提示词；v4 画布一次产出节点 12 和 207
- `export_episode`：导出当前集通用剪辑包
- `replace_timeline_clip`：把外部剪辑里的片段替换为提示词 B/C 或 P02 素材

### 4.3 行级编辑与整篇上传

`edit_document`、`edit_prompt`、`edit_subtitle`、`edit_reference_doc` 和 `update_rule` 共用同一套行级操作：

| 操作 | 必填 | 行为 |
| --- | --- | --- |
| `replace_line` | `line_no`、`expected_line`、`content` | 替换整行 |
| `replace_text` | `line_no`、`expected_line`、`old_text`、`new_text`、可选 `occurrence` | 只替换行内指定文字 |
| `insert_lines` | `anchor_line`、`position`、`lines`、`expected_anchor` | 在锚点前或后插入 1～20 行 |
| `delete_lines` | `line_no`、`line_count`、`expected_lines` | 删除连续多行 |
| `append_lines` | `lines` | 在末尾追加 |
| `replace_all` | `content`、`confirm_full_replace=true` | 整篇替换；未确认时拒绝 |

规则：

- 修改已有长文本默认只允许行级操作；整篇替换必须显式确认，并在结果里返回变化行号。整篇上传走下面的 `upload_document`，不需要 `confirm_full_replace`。
- 行号从 1 开始；`expected_line` 与当前文本不一致返回 `LINE_MISMATCH`，不猜测用户意图。
- 行内文本多处匹配且未指定 `occurrence` 返回 `AMBIGUOUS_MATCH`。
- `dry_run` 返回 `changed_line_numbers`、变化前后摘要和校验问题，不落库。
- 每次修改生成新版本，保留历史；版本号在结果中返回。

整篇上传 `upload_document`：

- 必须且只能指定 `document_id`、`prompt_id`、`knowledge_id` 之一；知识条目自动区分规则、参考总结和原始字幕。
- 必须带 `expected_version` 和 `expected_revision`，版本不一致返回 `VERSION_CONFLICT`，不自动合并。
- `file_path` 只接受本机 `.md` 文件；按 BOM、UTF-8、GB18030 顺序自动解码，换行统一为 LF。非 `.md`、空文件、二进制控制字符返回 `INVALID_ARGUMENT`；文件超过 200KB 或正文超过 50000 字返回 `PAYLOAD_TOO_LARGE`。
- 替换前正文写入历史版本：文档追加到 `versions` 并更新 `version_no`，提示词追加正文/引用/槽位快照，知识条目、参考总结和字幕追加标题/正文/范围等快照；字幕正文同时同步时间轴。
- 分镜稿上传沿用 `STORYBOARD_SYNC_CONFLICT` 检查，与结构化分镜段不一致时拒绝，带 `force` 才跳过。
- 返回摘要：对象编号、资源类型、修订号、版本、本次历史版本号、字数、行数、内容哈希、原文件编码和字节数；不回传正文。
- `dry_run=true` 只校验文件、版本和分镜稿一致性，返回将要生成的版本号，不落库。

### 4.4 新建、删除和插入

- `create_*` 接受完整 `payload`，用于新建项目、集、文档、分镜段、提示词、角色、素材、规则、参考文档。
- `delete_*` 需要 `expected_version`，删除前检查引用；被引用对象返回 `REFERENCED` 和引用清单，不静默删除。
- `create_prompt` 是给一个分镜段新增一段提示词；不执行重抽。
- `select_prompt` 用于切换当前选中提示词；切换后旧视频保留，状态标记为未选中。
- `bind_rule` 和 `bind_reference_doc` 只改绑定关系，不改正文。

### 4.5 生成与二采

- `submit_generation`：`segment_id`，可选 `prompt_id` 和 `stage`；只提交一条提示词，不接受重抽。实现为单个提示词入队。
- `batch_generation`：`episode_id` + `prompt_ids`，只提交用户勾选且还没有视频的提示词。
- `second_pass`：`episode_id` + 可选 `segment_ids`，只提交当前选中且已完成一采的镜头。
- `submit_refine`：当前 v4 画布一次提交同时产出节点 12 和 207；二采批次会记录 `stage=pass2`，但真实“只加载 latent 的二采”执行仍待目标机接入，OOM 时由平台内部降级重试。
- 提交返回任务编号和状态；实际执行由短剧串行队列完成。
- 直播运行期间提交返回 `LIVE_ACTIVE`，提示直播结束后重试。
- `cancel_generation`、`pause_generation` 和 `query_drama` 的 `generation_queue` 资源用于查询和控制。

### 4.6 外部剪辑动作

- `export_episode`：导出当前集片段、SRT、分镜/提示词映射和缺失段清单，返回 zip 路径和下载地址；不返回特定剪辑软件工程编号。REST 已支持 `target=jianying` 附带剪映草稿，MCP 尚未暴露导出目标和剪映草稿信息。
- `replace_timeline_clip`：MCP 动作尚未实现；REST 已提供集时间线换片和采用接口，MCP 写入动作待后续补齐。

### 4.7 工作流查询与写入

工作流属于分镜的一部分，外部 Agent 可以查，也可以写。

查询：

- `query_drama` 的 `segment` / `prompt` 详情可带 `workflow_id`、工作流版本和校验状态。
- `resource=workflow_profile` 查档案：阶段、节点契约、参数映射、输出规则。
- `resource=workflow` 查某段/某提示词的实际工作流：节点、参数、引用槽位、输出和校验结果。
- 原始 JSON 只在 `detail_options.include_raw=true` 时返回，并受 128KiB 限制；默认返回结构化视图，避免模型直接改整份 JSON。

写入：

- 默认按节点和参数改：`node_id` + `param` + `value`，例如时长、megapixels、输出前缀、启停节点。
- 引用单独写：`set_workflow_refs` 设置 Picture/Audio 槽位和标签。
- 提示词单独写：`set_workflow_prompt`，或继续用 `edit_prompt` 改分镜提示词后重新编译。
- `compile_workflow` 从模板、提示词和引用重建工作流，生成新版本。
- `validate_workflow` 做静态检查：节点是否存在、参数是否可写、引用槽位是否匹配、输出是否完整；`dry_run` 返回问题和变更参数。
- `replace_workflow` 允许整份 JSON 替换，但必须带 `confirm_full_replace=true`，并通过档案节点契约校验；不合法整次拒绝。
- `submit_workflow` 只接受已通过校验的工作流，提交到共用生成队列。

边界：

- 不接受任意文件路径、任意脚本或任意节点；只允许档案声明的节点和可写参数。
- 工作流版本独立于提示词修订；更新必须带 `expected_workflow_version`。
- 工作流修改生成新版本，旧版本保留，便于回退。

### 4.8 素材需求与回填

大模型在写分镜或提示词时，可以主动提出缺素材。

- `create_asset_request` 记录：需求说明、素材描述、目标槽位、用途段/提示词、优先级。
- 同一素材被多个分镜段引用时，只建一条需求，`segment_ids` 填多个；上传一次后所有引用段共享。
- `bind_asset_to_request` 只接收平台内已有素材编号，不接收文件或路径；上传仍由页面或本机完成。
- 绑定后状态为“已上传待确认”；`apply_asset_request` 才写回提示词和工作流槽位，并生成新版本。
- 应用后需求说明在页面隐藏，素材描述保留。
- 槽位类型不匹配返回 `SLOT_TYPE_MISMATCH`；未上传就应用返回 `REQUEST_STATE_INVALID`。
- 已有素材的槽位必须显式 `replace=true`，不静默覆盖。
- 已经生成过视频的段落只标记“建议重跑”，不自动删除或替换视频。

### 4.9 文档版本、历史与知识库

文档位置：

- 项目详情下，每集有两个主文档：剧本、分镜稿。
- 项目下另有项目文档：人设、世界观/背景、运营、决策、调研。
- 参考库和规则库属于共享知识库，不保存项目内容；项目只绑定知识条目。

版本流程：

- 文档有当前草稿和已保存版本。
- 草稿随时改；`save_document` 保存一次，生成新的历史版本，旧版本只读。
- `upload_document` 把当前草稿整篇换成上传内容，同时把替换前草稿追加为历史版本，新内容作为当前草稿。
- `query_drama` 的 `document_revision` 可以读历史正文；`write_drama` 不能修改历史版本。
- 分镜稿和结构化分镜段同时存在：分镜稿是人读的稿，分镜段是生产视图；保存时检查同步，冲突要提示。
- 剧本和分镜稿由外部 Agent 在项目内生成和修改，保存和提交生成由平台动作完成。
- 工作流同样有历史版本；`save_workflow_version` 保存，`workflow_revision` 只读。

知识库：

- 规则和参考资料统一为 `knowledge_item`，用 `kind=rule|reference` 区分。
- 规则的适用剧目就是可读取范围，服务端按它自动维护项目绑定；通用表示全部项目可读，不再单独设置“可读取项目”。参考资料仍按项目显式授权。
- 抓取只保留“跳过已抓过”；不提供强制重抓，不跳过就是重抓。
- 参考总结和原始字幕的编辑、整篇上传都会把替换前内容追加到 `versions`；原始字幕正文变化时同步时间轴。

### 4.10 必读规则与交付检查

- 读取普通规则详情时返回只对该规则和当前修订号有效的 `rule_token`，有效期 20 分钟。
- 写剧本、转分镜、写提示词时，服务端按项目和适用任务列出全部“创作前必读”规则；请求必须提交这些规则的 `rule_tokens`，缺一条返回 `RULES_NOT_READ` 并列出标题。规则改版后旧凭证失效。
- “按需参考”不参与写入门禁，但保留在规则列表和详情中供读取。
- `save_document` 后按“文档编号 + 正文哈希”生成内容密钥，并读取该任务的“交付前检查”规则：新内容首次返回检查全文；同一内容再次保存只提示按之前文档检查；同一文档 30 分钟内提醒满 3 次后不再提醒。
- 文档写操作只返回成功摘要（编号、修订号、版本、内容哈希、字数、行数、变更行号），不回传全文。

## 5 版本、幂等与错误

### 5.1 版本

- 每次写入返回对象最新 `version` 和文本 `revision`。
- 更新和删除必须带 `expected_version`；正文编辑必须带 `expected_revision`。
- 版本不一致返回 `VERSION_CONFLICT`，要求重新读取，不自动合并。

### 5.2 幂等

- 写动作支持 `idempotency_key`；同键同参返回首次结果，同键异参拒绝。
- `dry_run` 不消耗幂等键。

### 5.3 错误码

沿用直播 MCP 的分类，并补充短剧专用：

| 代码 | 含义 |
| --- | --- |
| `INVALID_ARGUMENT` | 参数缺失、类型错误、未知参数 |
| `NOT_FOUND` | 编号不存在 |
| `SCOPE_MISMATCH` | 对象不属于指定项目/集 |
| `VERSION_CONFLICT` | 版本或修订不一致 |
| `VALIDATION_FAILED` | 字段、姿态、时长、素材、分类等校验失败 |
| `LINE_MISMATCH` | 期望行与当前文本不一致 |
| `AMBIGUOUS_MATCH` | 行内替换多处匹配 |
| `REFERENCED` | 删除对象仍被引用 |
| `SLOT_TYPE_MISMATCH` | 素材类型与目标槽位不匹配 |
| `REQUEST_STATE_INVALID` | 需求状态不允许当前操作 |
| `RULES_NOT_READ` / `RULES_TOKEN_EXPIRED` | 缺少任务必读规则的逐条凭证，或凭证已过期/规则已改版 |
| `LIVE_LOCKED` | 直播运行中，禁止短剧写入或生成 |
| `PROJECT_BUSY` | 项目正在生成/导出，暂不可改 |
| `RESULT_TOO_LARGE` | 查询结果超限 |
| `PAYLOAD_TOO_LARGE` | 请求体或正文超限 |

## 6 与直播 MCP 的复用

- 保留直播 MCP 的 `skill` / `query_materials` / `write_materials` 不变。
- 新增 `backend/drama_mcp_api.py` 和 `backend/drama_mcp_stdio.py`，复用：
  - 规则凭证的签发和校验思路；
  - 统一返回外壳、错误码、分页、`dry_run`、`idempotency_key`、审计。
- 通用错误、凭证、外壳逻辑可抽到 `backend/mcp_common.py`，但不改变直播 MCP 的工具面和行为。
- 短剧技能作为规则库里 `type=skill` 的知识条目保存，读取走数据库，不再扫描 `backend/skills/` 文件目录；与直播 MCP 的 `planning_rules` 分开。

## 7 实施顺序

1. 定义 schema、错误码和统一外壳，写契约测试。
2. 新增短剧技能目录和 `skill` 工具。
3. 实现 `query_drama` 的 `scopes`、`context`、`list`、`detail`、`search`、`tree`。
4. 实现 `write_drama` 的项目/集/文档/分镜/提示词 CRUD 与行级编辑。
5. 实现角色、素材、规则和参考库写入。
6. 实现生成、二采和外部剪辑动作。
7. 回归测试：版本冲突、行号不匹配、整篇替换未确认、删除被引用、直播锁定、幂等、结果上限。
8. 真实 MCP 客户端和目标机验收。

## 8 验收要点

- 三个工具能完成“查项目 → 查分镜 → 改某一行提示词 → 查工作流 → 校验 → 提交生成 → 查询队列 → 导出剪辑包”的闭环。
- 文档类型覆盖剧本、分镜稿、人设、世界观、角色视觉、剧情规划、运营、决策、调研；旧稿可归档，历史版本可恢复。
- 姿态可新建、改名、绑定参考图；分段可绑定人物、场景、道具、声音和姿态；镜头可标记待看、已看、已接受、需重做。
- 素材需求可以提出、绑定、应用、换图和取消；同一素材被多段引用时只上传一次；上传后需求说明隐藏、素材描述保留。
- 工作流可以按节点/参数修改、绑定引用、编译和校验；整份 JSON 替换未确认会被拒绝。
- 修改长文本时，未带行号和期望行会被拒绝；整篇替换未确认会被拒绝。
- 整篇上传只接受本机 `.md`，替换前内容进入历史版本；版本冲突、非 `.md`、空文件、超限文件都有拒绝用例。
- 新建、删除、插入、行内替换四类操作都有成功和冲突用例。
- 直播运行中，短剧写入和生成被拒绝。
- 查询结果不返回文件、密钥、绝对路径或跨项目数据。

## 9 与短剧目录现有操作的对照

以用户提供的短剧目录为准，逐类对照“目录里现在能做的事”和“当前 MCP 规划能不能做”。

| 目录里的操作 | 当前 MCP 规划 | 结论 |
| --- | --- | --- |
| 读创作规范、分镜规范、H3 提示词技能 | `skill` 两级读取 | 可 |
| 写/改主角人设、世界观、配角人设、角色视觉设定 | `document` 的 `setting` / `world` / `character_visual` 类型 + 行级编辑 | 可 |
| 写/改剧情总览、后续规划、分集规划 | `document` 的 `plot_plan` 类型 + 行级编辑 | 可 |
| 写/改正文定稿 | `script` 文档 + 行级编辑 | 可 |
| 写/改试稿、修改稿、分镜稿 Markdown | `document` 的 `storyboard` 类型 + 行级编辑 | 可 |
| 把旧稿移入历史稿、恢复旧版本 | `archive_document` / `restore_document_revision` | 可 |
| 写/改分镜段、提示词 | `segment` / `prompt` + 行级编辑 | 可 |
| 每段绑定 Picture 1/2/3/4、Audio 1/2 | `set_prompt_slots` 写 `ref_image_N` / `ref_audio_N`；`set_segment_refs` 只维护段级引用列表 | 可 |
| 写分镜/提示词时缺素材，提需求并等用户上传后回填 | `asset_request` + 创建、绑定、应用、换图、取消动作 | 可 |
| 维护姿态状态和姿态参考图 | 姿态作为素材类型 `姿态` 管理和绑定；暂无独立 `pose` 资源 | 可（按素材类型） |
| 生成一采、选中、二采 | `submit_generation` / `submit_refine`；批量生成和批量二采不写进工具描述 | 可（平台执行） |
| 生成/修改 30 段工作流 JSON、参数修改清单、全局参考清单 | `workflow_profile` 档案可增删改；每段实际工作流通过 `compile_workflow` / `validate_workflow` 校验 | 部分实现 |
| 静态检查最终 JSON、验证结果 | `validate_workflow` 返回问题和变更参数；ZIP 由平台内部完成 | 可（打包不做命令级） |
| 上传角色图、场景图、音频、视频 | 媒体文件仍不接收，只写元数据；文本 `.md` 可走 `upload_document` | 媒体只能页面/CLI，文本可上传 |
| 生成角色三视图、场景空景等图片 | 本版未纳入；如需要再加 `image_prompt` / `submit_image_generation` | 1.1 可选，不默认做 |
| 人工看片、听音、判断表演和连续性 | `set_segment_review_state` 改状态；不能读媒体内容 | 仍需人工或外部工具 |
| 维护 README 索引、目录清单 | 不需要，数据库查询替代 | 可 |
| `work/` 下的 Python 脚本 | 不暴露任意脚本和文件操作 | 平台内部化，不做命令级对等 |

### 9.1 结论

- **业务级基本等价，文件级做不到“一模一样”。** 当前规划能覆盖：读规则、写正文/草稿、写分镜段和提示词、行级编辑、文档类型与归档恢复、角色/姿态/素材、分段素材绑定、参考库、工作流查询与写入、提交一采/二采、查询队列和外部剪辑。
- **工作流已纳入规划。** 可以查工作流档案、查某段实际工作流、按节点参数修改、绑定 Picture/Audio、编译、校验、整份替换（需确认）和提交。这样 MCP 能完整复现“做出一段可跑的生成输入”，而不只是写策划。
- **文档类型、归档和姿态已补齐。** 人设、世界观、角色视觉、剧情规划、分镜稿、运营、决策、调研都有明确类型；旧稿可归档、历史版本可恢复；姿态有独立资源，可绑参考图并被分段引用。
- **媒体文件上传和图片生成不在 MCP。** MCP 只接受本机 `.md` 文本整篇上传，不接收图片、音频或视频，不做媒体流，也不写文件。媒体由页面或本机导入完成，MCP 只写元数据和引用关系。
- **图片生成是 1.1 可选。** 如果短剧要自己生成角色三视图、场景空景，再增加图片提示词和图片生成动作；如果只手工上传，就维持页面/CLI 导入。

### 9.2 已纳入与剩余边界

已纳入本规划：

1. workflow 资源与动作：`workflow_profile` / `workflow`，`create_workflow`、`edit_workflow`、`set_workflow_refs`、`compile_workflow`、`validate_workflow`、`replace_workflow`、`submit_workflow`。
2. `pose` 资源：查询、新建、改名、绑定参考图、删除；被引用时拒绝删除。
3. `set_prompt_slots`：显式设置某条提示词的 `ref_image_N` / `ref_audio_N` 槽位；`set_segment_refs` 只维护段级引用列表。
4. 文档类型：`script`、`storyboard`、`setting`、`world`、`character_visual`、`plot_plan`、`operations`、`decision`、`research`，以及 `archive_document`、`restore_document_revision`。
5. `set_segment_review_state`：标记镜头待看、已看、已接受、需重做。
6. `upload_document`：只读本机 `.md` 整篇替换文档、提示词、知识条目、参考总结和字幕，旧内容自动存成历史版本。

仍然不做：

1. 任意文件写、文件复制、目录遍历、ZIP 打包和脚本执行；只额外允许 `upload_document` 只读本机单个 `.md`。
2. 图片/音频/视频上传。
3. 读取画面或声音内容做质量判断。
4. 图片生成（1.1 可选，未确认前不实现）。

补充这些之后，MCP 可以做到“业务操作等价”，但不会暴露目录里的文件系统操作。绝大多数创作任务可以在 MCP 内完成，剩下的文件导入、人工看片和图片生成由页面或外部工具承担。
