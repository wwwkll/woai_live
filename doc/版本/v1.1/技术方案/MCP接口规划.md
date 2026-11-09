# v1.1 短剧 MCP 接口规划

适用版本：v1.1。状态：核心资源、提示词槽位与历史版本、软删除、知识条目版本/删除、生成队列、最后检查、参考库、工作流档案、运行模式、通用导出包、集时间线与剪映草稿已实现；MCP 生成提供单条和批量提交（批量默认只排队并返回汇总），批量二采仍不写进工具描述；时间线换片/采用和工程导出的 MCP 动作、Premiere 工程尚未实现。新增 `upload_document`：按本机 `.md` 文件路径整篇替换文档、提示词、知识条目或参考库正文，替换前内容自动存成历史版本。依据：[v1.1 业务需求](../业务需求/业务需求.md)、直播素材策划 MCP 的现有实现。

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
| `skill` | 读取规则库中 `type=skill` 的条目。不传技能返回清单；传技能返回主体与全部子文件，并签发 40 分钟规则凭证，有效期内可重复使用。 |
| `query_drama` | 只读查询。覆盖项目、剧本、分镜、提示词、角色、素材、规则、参考库、队列和剪辑映射。 |
| `write_drama` | 写入。覆盖项目、剧本、分镜、提示词、角色、素材、规则、参考库、生成、二采和外部剪辑动作。 |

不新增第四个“剪辑 MCP”。外部剪辑的导出和替换动作放在 `write_drama` 里，通过动作区分。

## 3 query_drama

### 3.1 参数

| 参数 | 说明 |
| --- | --- |
| `action` | `scopes`、`context`、`list`、`detail`、`search`、`grep`、`tree` |
| `resource` | `project`、`episode`、`script`、`segment`、`prompt`、`prompt_review`、`role`、`asset`、`rule`、`reference_source`、`reference_episode`、`reference_doc`、`queue_job`、`edit_clip` |
| `project_id` | 按资源用于定位或过滤；分镜列表可用 `episode_id` 或 `project_id`，提示词列表可用 `segment_id`、`episode_id` 或 `project_id` |
| `episode_id` / `segment_id` / `prompt_id` / `review_id` | 按资源选填；`review_id` 用于读取单条最后检查记录 |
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
| `segment` | 顺序、段号、时长、提示词数、选中提示词、状态 | 完整分镜描述、引用素材、提示词列表 | 集、状态、关键词；支持 `sort=order\|no` |
| `prompt` | 提示词编号、状态、视频状态、是否选中、最后检查状态 | 完整原始提示词、Picture/Audio 引用、视频结果 | 段、状态、关键词 |
| `prompt_review` | 最后检查状态、第几次、问题摘要、超时放行原因 | 单条审核记录详情和 P0/P1/P2 问题项 | 提示词、审核编号 |
| `prompt_revision` | 版本号、保存时间、提示词编号 | 只读正文、引用和槽位 | 提示词、版本 |
| `asset_request` | 需求说明、目标槽位、用途段/提示词、优先级、状态、图片编号、依赖 | 素材描述、上传结果、应用的提示词版本、共享段、图片编号与依赖 | 项目、段、提示词、状态 |
| `role` | 角色名、类型、关联数字人、参考图数、声音 | 人设、外观、参考图清单、引用素材 | 类型、关键词 |
| `pose` | 姿态名、所属角色、参考图数、使用段数 | 姿态说明、参考图、关联段 | 角色、关键词 |
| `asset` | 名称、类型、一级分类、所属、引用次数、是否有文件、`preview_url` | 说明、归属、分类、引用关系、关联角色、`file_url` / `preview_url` 和 `media`（大小、图片宽高或音频时长/采样率/声道） | 类型、一级分类、所属、关键词 |
| `knowledge_item` | 类型（规则/参考资料）、标题、适用范围、绑定项目 | 当前正文、来源引用、适用任务、版本数量 | 类型、项目、任务、关键词 |
| `knowledge_revision` | 版本号、保存时间、标题 | 只读正文、范围、任务、读取方式和优先级 | 知识条目、版本 |
| `reference_source` | 平台、UP 主/合集/单集、作品数 | 来源详情、作品列表 | 类型、关键词 |
| `reference_episode` | 标题、UP 主、时长、字幕段数、拆解状态 | 字幕时间轴、全文、总结文档列表 | 来源、是否有字幕、是否已拆解 |
| `generation_queue` | 运行模式、当前任务、等待数、暂停原因 | 任务参数、降级记录、失败原因 | 无 |
| `edit_clip` | 集、段、当前提示词、视频状态、外部剪辑状态 | 剪辑映射、替换记录、第三方片段编号（待定） | 集、段、状态 |
| `workflow_profile` | 档案名、阶段数、适用模型、版本 | 阶段、节点契约、参数映射、输出规则 | 模型、关键词 |
| `workflow` | 段/提示词、档案、版本、校验状态 | 节点、参数、引用槽位、输出、原始 JSON（可选） | 段、提示词、档案、校验状态 |
| `workflow_revision` | 版本号、保存时间、校验状态 | 只读节点/参数快照 | 工作流、版本 |

`document` 的类型包括：`script`（剧本）、`storyboard`（分镜稿）、`setting`（人设）、`character`（角色人设）、`world`（世界观/背景）、`character_visual`（角色视觉设定）、`plot_plan`（剧情规划）、`operations`（运营）、`decision`（决策记录）、`research`（调研）。`create_document` 可直接传 `body` 落正文，不需要再调一次编辑。草稿和历史版本由文档状态与版本表达，不单独建类型。

### 3.3 action 行为

- `scopes`：返回项目清单和每个项目的集数、段数、状态。
- `context`：返回项目或分集的上下文，供外部 Agent 开始工作前读取；不返回全量正文。必须带 `project_id`，缺失返回 `INVALID_ARGUMENT` 并指向该字段。
- `tree`：必须带 `project_id`，缺失返回 `INVALID_ARGUMENT`。
- 分镜列表：带 `episode_id` 读一集；只带 `project_id` 时跨该项目的全部集读取，每条返回 `episode_id`、`episode_no`、`project_id` 和 `order`；两者都不带返回 `INVALID_ARGUMENT`，不再含糊地报 `NOT_FOUND`。
- 提示词列表：带 `segment_id` 读一段；带 `episode_id` 读一集；带 `project_id` 读项目下全部集的提示词；每条返回 `project_id`、`episode_id`、`segment_id`、`segment_order` 和 `segment_no`，避免跨项目混在一起时无法判断归属。
- 项目详情和项目列表的集数、分镜数按实际数据库统计；没有集的项目返回空数组和 0。
- `list`：分页列表，只返回摘要，不返回长正文。
- `detail`：按编号返回完整对象；`detail_options` 控制是否带正文、字幕时间轴、来源引用、历史版本。
- `search`：在当前项目内跨资源搜索标题和正文摘要，返回类型、编号、标题和片段；用于文档很多时先定位。
- `grep`：按行搜索正文，返回命中的行号、原文和命中关键词；不返回未命中行。支持 `resources`、`project_id`、`episode_id`、`segment_id`、`prompt_id`、`status`、`type`、`kind`、`archived`、`owner`、`cat1`、`cat2`、`tasks`、`title_contains` 混用。默认搜索项目、集、文档、分镜、提示词、角色、素材和知识条目；显式加入 `document_revision`、`reference_episode` 可搜索历史版本和字幕时间轴。行号与 `replace_line` 等行级编辑一致。
- `tree`：返回场景大类、素材一级分类、规则任务清单等目录树，供模型按分类读取，避免一次读全库。

### 3.4 统一约定

- 列表只返回摘要；正文、字幕全文和来源引用在详情返回；知识条目的历史版本正文只通过 `knowledge_revision` 详情读取，普通详情只返回当前正文和版本数量。
- 单次结果最多 128KiB；超限返回 `RESULT_TOO_LARGE`，提示缩小范围或改用 `ids`。
- 单次请求体最多 256KiB。
- `upload_document` 的 `.md` 文件最多 1MB，解码后正文最多 200000 字；超限返回 `PAYLOAD_TOO_LARGE`。该动作只回摘要，不回传正文或历史正文。
- 参考库字幕详情默认最多返回 200 条时间轴；超过时按 `start/end` 范围分段读取。
- 查询使用同一数据库快照，不跨快照混合。

## 4 write_drama

### 4.1 参数

| 参数 | 说明 |
| --- | --- |
| `action` | 见 4.2 |
| `project_id` / `episode_id` / `segment_id` / `prompt_id` / `document_id` / `rule_id` / `role_id` / `asset_id` / `reference_doc_id` | 按动作选填；编辑、保存、归档或恢复文档时，查询结果里的 `id` 可直接代替 `document_id` |
| `expected_version` | 对象版本；更新和删除必填 |
| `expected_revision` | 文本修订号；编辑正文和提示词必填 |
| `rules_token` | 写剧本、提示词或规则正文时必须携带，来自 `skill` 详情 |
| `rule_tokens` | 写剧本、转分镜、写提示词等新增和修改动作提交该任务全部创作前必读规则的逐条凭证，来自规则详情；删除分镜段、提示词不需要 |
| `segment_ids` | 批量删除分镜段用，最多 100 个；也可用于按段提交生成 |
| `prompt_ids` | 批量删除提示词或其生成视频用，最多 100 个 |
| `idempotency_key` | 写动作幂等键 |
| `dry_run` | 只校验并返回差异，不落库 |
| `operation` | `replace_line`、`replace_text`、`insert_lines`、`delete_lines`、`append_lines`、`replace_all` |
| `line_no` / `line_count` | 目标行号和行数 |
| `expected_line` / `expected_lines` / `expected_anchor` | 期望行内容，用于冲突检测 |
| `anchor_line` | 文档行级插入的锚点行号 |
| `position` | 文档行插入时为 `before` / `after`；`create_segment` 时为 `{after|before|index}` 插入位置 |
| `lines` | 插入内容，1～20 行 |
| `ordered_ids` | `reorder_segments` 用：本集全部分镜段的新顺序 |
| `to_index` | `move_segment` 目标位置，从 1 开始 |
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
- `edit_document` 只改当前草稿；`save_document` 把草稿保存成新的历史版本。编辑、保存、归档或恢复文档时，`id` 和 `document_id` 等价；两者都没给返回 `INVALID_ARGUMENT`，并指出 `document_id` 不能为空，不再含糊地报对象不存在。

**分镜与提示词**

- `create_segment`、`create_segments`（一次提交 `segments` 数组批量新建）、`update_segment`、`delete_segment`；分镜段可带可选 `workflow_profile_id`，不传时绑定唯一的启用工作流档案，生成时未单独登记 v4 画布则使用档案模板
- `reorder_segments`：`episode_id` + `ordered_ids` 全量重排；必须包含本集全部未删除分镜段且不重复，缺少、重复、其他集或已删除编号返回 `VALIDATION_FAILED`，错误带 `missing`、`duplicated`、`foreign`。成功返回 `{order_changed:[{id,old_order,new_order}],no_changed:[{id,old_no,new_no}],version}`。
- `move_segment`：`segment_id` + `to_index`（从 1 开始）单段移动，其余段顺延；越界返回 `INVALID_ARGUMENT`，错误字段 `to_index`；成功同样返回 `order_changed` 和 `no_changed`。
- `create_segment` 的 `position` 三选一：`after` / `before` / `index`；缺省追加到末尾。定位段不存在返回 `NOT_FOUND`，不属于本集返回 `SCOPE_MISMATCH`。
- 分镜段用 `order` 表示连续顺序（1..n），`no` 由 `order` 派生并同步；列表、时间线和生成候选都按 `order` 排列。插入、重排、移动和删除后统一重编 `order` 与 `no`；删除返回 `renumbered`。`create_segment` 不要用 `no` 定位，传入与插入位置不一致的 `no` 返回 `INVALID_ARGUMENT`；`update_segment` 不接受单独修改 `no`。
- `query_drama` 的 `resource=segment` 返回 `order`，支持 `sort=order|no`；默认按 `order`。
- `set_segment_refs`：设置某段的引用素材列表，不改写提示词槽位
- `set_segment_review_state`：标记待看、已看、已接受、需重做
- `create_prompt`、`create_prompts`（一次提交 `prompts` 数组批量新建）、`delete_prompt`、`delete_prompt_videos`、`select_prompt`
- `delete_prompt_videos`：只删除该提示词已生成的视频，提示词保留并回到未生成状态；软删视频素材、解除提示词和分镜段的采用关系，不清理对象存储文件
- `edit_prompt`
- `set_prompt_slots`：直接设置提示词的 `ref_image_N` / `ref_audio_N` 槽位，旧状态进历史版本
- `save_prompt_version`、`restore_prompt_revision`：保存和恢复提示词历史版本

**角色、姿态与素材**

- `create_role`、`update_role`、`delete_role`
- `create_pose`、`update_pose`、`delete_pose`、`bind_pose_refs`
- `create_asset`、`update_asset`、`delete_asset`、`replace_asset_file`（按本机文件路径换图，素材编号和引用不变）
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
- 特别注意：`replace_line` 的 `content` 是**该行的替换文本**，不是整篇正文；改为整篇请走整篇替换或 `upload_document`。改行内几个字用 `replace_text` 的 `old_text/new_text`，不要重传全文。
- 行内文本多处匹配且未指定 `occurrence` 返回 `AMBIGUOUS_MATCH`。
- `dry_run` 返回 `changed_line_numbers`、变化前后摘要和校验问题，不落库。
- 每次修改生成新版本，保留历史；版本号在结果中返回。
- 槽位只接受 `Picture 1`～`Picture 4` 和 `Audio 1`～`Audio 9`，也接受 `ref_image_N` / `ref_audio_N`；非法名称或超出范围返回 `INVALID_ARGUMENT`，信息为 `unknown slot "x"，允许 Picture 1–4 / Audio 1–9`。
- `edit_prompt` 可直接写 `refs` 和 `slots`：`refs` 是素材编号数组，`slots` 是 `{槽位名: 素材编号}`；旧引用和槽位进入提示词历史版本。
- `edit_role` 可直接写 `ref_images`（素材编号数组）、`appearance`、`costume`、`tags`、`voice_id` 等角色字段；参考图必须是本项目素材。
- 分镜段 `duration` 只接受 1～10 的整数秒；非整数或越界返回 `INVALID_ARGUMENT`，带 `field=duration` 和允许值 1～10。
- 分镜段 `dialogue` 不做剧本字面硬校验，写入时不因“剧本里找不到这句”拒绝；台词与剧本的逐句一致性由转分镜阶段审核核对。
- 新建或修改提示词时，引用的素材还没有文件会返回 `warnings`（`ASSET_WITHOUT_FILE`），写入仍然成功，便于调用方随后提素材需求。

整篇上传 `upload_document`：

- 必须且只能指定 `document_id`、`prompt_id`、`knowledge_id` 之一；知识条目自动区分规则、参考总结和原始字幕。
- 必须带 `expected_version` 和 `expected_revision`，版本不一致返回 `VERSION_CONFLICT`，不自动合并。
- `file_path` 只接受本机 `.md` 文件；按 BOM、UTF-8、GB18030 顺序自动解码，换行统一为 LF。非 `.md`、空文件、二进制控制字符返回 `INVALID_ARGUMENT`；文件超过 1MB 或正文超过 200000 字返回 `PAYLOAD_TOO_LARGE`。
- 替换前正文写入历史版本：文档追加到 `versions` 并更新 `version_no`，提示词追加正文/引用/槽位快照，知识条目、参考总结和字幕追加标题/正文/范围等快照；字幕正文同时同步时间轴。
- 分镜稿上传沿用 `STORYBOARD_SYNC_CONFLICT` 检查，与结构化分镜段不一致时拒绝，带 `force` 才跳过。
- 返回摘要：对象编号、资源类型、修订号、版本、本次历史版本号、字数、行数、内容哈希、原文件编码和字节数；不回传正文。
- `dry_run=true` 只校验文件、版本和分镜稿一致性，返回将要生成的版本号，不落库。

### 4.4 新建、删除和插入

- `create_*` 接受完整 `payload`，用于新建项目、集、文档、分镜段、提示词、角色、素材、规则、参考文档。单条新建分镜段、提示词时，`duration`、`intro`、`storyboard`、`dialogue`、`no`、`prompt` 等字段直接放顶层，不需要改用批量入口；工具 schema 允许动作自带字段通过，业务校验仍由服务端执行。
- `delete_*` 需要 `expected_version`，删除前检查引用；被引用对象返回 `REFERENCED` 和引用清单，不静默删除。
- `create_prompt` 是给一个分镜段新增一段提示词；不执行重抽。
- `select_prompt` 用于切换当前选中提示词；可用提示词对象编号 `prompt_id` 或提示词编号 `pid` 指定，二者同时传时必须一致；切换后旧视频保留，状态标记为未选中。
- `bind_rule` 和 `bind_reference_doc` 只改绑定关系，不改正文。

#### 4.4.1 批量新建最小调用

`create_segments` 的最小可用形态（`duration` 为 1～10 整数秒；`no` 可省略；`refs` 是段级素材编号；参考槽位属于提示词，不在分镜段上）：

```json
{
  "action": "create_segments",
  "episode_id": "<episode_id>",
  "rule_tokens": ["<转分镜「创作前必读」规则详情返回的 rule_token>"],
  "segments": [
    {"no": 1, "duration": 5, "intro": "S01 空镜", "storyboard": "树冠叶隙，光斑落向地面", "dialogue": "", "refs": []},
    {"no": 2, "duration": 5, "intro": "S02 靠树看书", "storyboard": "夏海靠树干看书，不抬头", "position": {"after": "<上一段 segment_id>"}}
  ]
}
```

- `rule_tokens` 放在顶层数组；项目没有转分镜「创作前必读」规则时可以省略。`create_segments` 不要求 `rules_token`。
- 每个数组项可省略字段：`duration` 默认 5，`no` 自动取当前最大值加一，`intro`、`storyboard`、`dialogue` 默认为空。
- 有剧本时，`dialogue` 仍按提交内容保存，不做字面一致性拦截；是否忠实于剧本由转分镜阶段审核判断。
- 数组任一条失败，整批回滚。

`create_prompts` 的最小可用形态（`rules_token` 和 `rule_tokens` 都放顶层；后者按项目“写提示词”任务的实际规则决定是否必填）：

```json
{
  "action": "create_prompts",
  "rules_token": "<skill 详情返回的 rules_token>",
  "rule_tokens": ["<写提示词「创作前必读」规则详情返回的 rule_token>"],
  "segment_id": "<segment_id>",
  "prompts": [
    {"pid": "A", "intro": "四秒空镜", "prompt": "完整提示词正文", "refs": ["<素材编号>"],
     "slots": {"Picture 1": "<图片素材编号>", "Audio 1": "<声音素材编号>"}},
    {"pid": "B", "intro": "备选", "prompt": "第二条提示词正文"}
  ]
}
```

- `slots` 是提示词级引用槽位，键可写 `Picture 1` / `Audio 1`，也可写 `ref_image_1` / `ref_audio_1`；写入槽位的素材会自动补进 `refs`。
- 素材必须属于当前项目；图片槽位只接受人物参考、场景、道具、姿态，声音槽位只接受声音素材。
- `rules_token` 来自 `skill` 详情；每条 `rule_token` 来自对应规则详情，规则改版后旧凭证失效。
- 数组任一条失败，整批回滚。

`delete_segment` 的级联行为：

- 不带 `force` 且该段还有提示词或生成视频时，返回 `REFERENCED`，不删除。
- 带 `force` 时，先软删除该段下全部提示词，再从素材需求和时间线采用关系中移除该段，最后软删除分镜段；生成的视频素材和对象存储文件不删除。
- 删除后自动压缩剩余段的 `order`，返回 `renumbered`。
- 属于转分镜任务；删除动作不受“创作前必读”门控，不需要 `rule_tokens`。

#### 4.4.2 批量删除

本轮新增的批量能力只覆盖删除；已有的 `create_segments` / `create_prompts` 批量新建保留，单条修改仍逐条调用，查询按项目、集、分镜段或编号范围批量返回。

- `delete_segments`：顶层传 `segment_ids` 数组，可选 `force`；`force` 统一作用于整批。
- `delete_prompts`：顶层传 `prompt_ids` 数组，可选 `force`；`force` 统一作用于整批。
- `delete_prompt_videos`：传 `prompt_ids` 数组时批量删除这些提示词的生成视频；仍可只传 `prompt_id` 删除单条。
- 一次最多 100 个编号，重复编号自动去重；空数组或非字符串数组返回 `INVALID_ARGUMENT`。
- 逐条执行，单条失败不影响其他项；返回 `deleted`（成功编号）、`skipped`（无需处理的编号及原因，例如提示词没有生成视频）、`failed`（失败编号、错误码和原因）和 `count`（成功条数）。
- 批量删除不需要 `rules_token` 或 `rule_tokens`；不传 `force` 时，仍有提示词或视频的分镜段、当前选中或已有视频的提示词会进入 `failed`，错误码为 `REFERENCED`。

### 4.5 生成与二采

- `submit_generation`：传 `prompt_id` 即可，`segment_id` 可省略并由提示词归属自动定位；只传 `segment_id` 时使用该段当前选中提示词；有视频的提示词重复提交需带 `rerun`；可选 `stage`。一次提交一条提示词，不接受重抽。
- `submit_generations`（2026-11-07 新增）：批量提交生成。顶层传 `prompt_ids`（优先，最多 100 条），或传 `segment_ids` 按各段当前选中提示词提交；逐条进入同一审核队列，由多个审核线程并行处理不同提示词（`models.llm.review_concurrency`，默认 10、上限 10）。默认 `wait=false`，立即返回 `count`、`queued`、`reviewing`、`passed`、`failed`、`skipped`、`error` 和 `items`；传 `wait=true` 时整批共用 `wait_seconds` 预算依次等待。单条编号不存在、没有选中提示词、已有视频或审核不通过只记入对应项，不影响整批。
- 单条提交先进入“最后检查”：提交生成时先核对审核状态，未审核过的内容自动先提交一次审核，审核通过才入队。默认等待审核结论：MCP 提交未传 `wait_seconds` 时按 900 秒等待（网页端沿用配置默认 300 秒），最大 1800；审核不通过直接返回问题项，不生成，通过自动进入生成队列，超时或传 `wait=false` 时返回 `reviewing`、`review_id` 和 `wait_timed_out`，之后用 `prompt_review` 查询。同一内容重复提交复用上次结果。返回带 `prompt_version`，修改提示词时使用最新版本。
- `submit_prompt_review`（2026-11-07 新增）：单独提交审核，只审不生成。传 `prompt_id`（或 `segment_id` + `prompt_id`），`wait`/`wait_seconds` 与 `submit_generation` 相同（2026-11-07 起 MCP 提交默认按 900 秒阻塞等待，等待上限放宽到 1800 秒）。已通过且内容未变直接复用通过结果；审核通过只返回通过状态和第几轮，不进生成队列；不通过返回问题项。单独审核通过后，提示词内容未变时提交生成直接入队。轮次上限、放行策略与单条提交一致。
- `submit_prompt_reviews`（2026-11-07 新增）：批量单独提交审核，只审不生成。参数和逐项返回与 `submit_generations` 相同，`prompt_ids` 优先、`segment_ids` 兜底；默认只排队并返回汇总，传 `wait=true` 时按总预算等待。
- 审核锚点（2026-11-07）：新审核把同一提示词上一轮结论、问题项摘要、规则修订号和规则修订变化写入 `review_context`；它不参与内容指纹，同一内容仍复用结果。系统提示词要求与上一轮已确认结论相反时必须写明规则依据，规则修订变化时标注“规范更新”。`prompt_review` 详情返回本次使用的 `rule_revisions`。
- 审核输入包含“最后检查”规则和项目适用 skill 的主文件与全部子文件；技能只作写法、字段和结构核对，不额外充当审核规则。
- 同一提示词累计最多审核 2 次；第三次提交不同内容时跳过审核直接生成。未配置“最后检查”规则时不阻断，标记未配置审核后直接生成。
- 审核模型连续 60 秒没有新 token、调用报错时按通过处理；输出不是合法 JSON、正文为空或思考耗尽输出上限时内部用非思考模式重试一次，仍不可解析才按通过，不消耗审核次数。
- `second_pass`：`episode_id` + 可选 `segment_ids`，只提交当前选中且已完成一采的镜头。
- `submit_refine`：当前 v4 画布一次提交同时产出节点 12 和 207；二采批次会记录 `stage=pass2`，但真实“只加载 latent 的二采”执行仍待目标机接入，OOM 时由平台内部降级重试。
- 提交返回任务编号和状态；实际执行由短剧串行队列完成。
- 直播运行期间提交返回 `LIVE_ACTIVE`，提示直播结束后重试。
- `cancel_generation`、`pause_generation` 和 `query_drama` 的 `generation_queue` 资源用于查询和控制。
- `query_drama` 的 `resource=prompt_review` 按 `prompt_id` 列出审核历史，或按 `review_id`/`id` 读取单条；提示词摘要和详情也带 `review` 状态、次数和原因。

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

- `create_asset_request` 记录完整素材字段：所属项目、类型、一级分类、所属角色、素材名称、素材说明和生成提示词，并在同一事务里生成一条无文件的占位素材。可以挂在分镜段（传 `segment_id`），也可以只传 `project_id` 建项目级需求；`segment_ids` 和 `prompt_ids` 都可选。
- `slot` 用面向人的 `Picture 1`～`Picture 4` 或 `Audio 1`～`Audio 2`，也接受 `ref_image_N` / `ref_audio_N`；`type` 取人物参考、场景、道具、声音，素材类型必须与槽位匹配。
- 生成提示词 `gen_prompt` 对人物参考、场景、道具等非声音素材必填，声音选填；`name` 不传时用 `need`。
- 素材编号 `image_no`（2026-11-07 新增）：每条素材需求必填（含声音类）、页面手动创建可不传自动生成，不超过 20 字符，格式任意；同一分镜段内唯一、不同段可重复。图片类依赖 `depends_on=[{"image_no":"<编号>","relation":"<母版重绘/同机位变体/反向机位等>"}]` 选填；依赖指向项目内不存在的编号（`DEPENDENCY_NOT_FOUND`）、命中多个分段重复编号（`AMBIGUOUS_IMAGE_NO`）、指向声音素材或自依赖都拒绝；同段重复编号返回 `DUPLICATE_IMAGE_NO`；声音类素材不设依赖。`create_asset_request` 支持 `requests` 数组一批提交，同批内依赖允许前向引用。需求响应后素材实体同样带字段（同项目合并时保留已有素材自己的编号）。依赖链供后续 ComfyUI 自动生图按拓扑排序使用，本期不做生图。
- 生成参考（2026-11-07 同日追加，晚间返工后口径）：`main_image` 主参考 1 张（可空，不能是本图或声音素材编号），按图片编号引用并随素材入库，生成该图时一起投喂生图模型；副参考列表 `ref_images` 已取消，写入即拒绝。`gen_prompt` 用中括号加编号（如 `[room-n]`）引用其他图，平台后续将中括号替换为实际投喂生图工作流的图片输入，本期不替换。
- 占位素材只在素材库“需求”分类和项目详情“响应需求”里展示，不进入正式素材列表；响应成功后转为正式素材或合并到已有素材。
- 同一素材被多个分镜段引用时，只建一条需求，`segment_ids` 填多个；响应一次后所有引用段共享。
- 响应方式只有两种：上传一个 png/jpg/wav/mp3 文件（不超过 50MB），或选择一个已有素材。上传会补文件并把需求字段转为正式素材；同项目选已有素材只关联、不改原素材；跨项目会复制源素材文件到当前项目的占位素材，名称、分类、所属和说明仍以需求为准。
- 响应后自动写入需求指定的提示词槽位；没有挂分镜段的需求只记录完成，不改提示词。已生成过视频的提示词只标记建议重跑。
- 已有需求可用 `query_drama` 的 `resource=asset_request` 查询：按项目、分镜段、`status`、`slot`、`type`、`owner` 过滤；`summary=true` 时返回 `items`、`total` 和按状态/类型/槽位/所属的汇总，详情返回占位或已关联素材；默认不返回已删除需求。
- 写入侧保留 `update_asset_request` 修改 `need`、`desc`、`gen_prompt`、`priority`、`slot`、`type`、`cat1`、`owner`、`name` 等字段；需求未响应时同步更新占位素材，已响应后不允许再改素材字段和槽位。`cancel_asset_request` 软取消需求；`delete_asset_request` 硬删除需求记录，未响应的占位素材一并删除，已响应的正式素材保留。
- 旧接口 `bind_asset_to_request` / `apply_asset_request` / `replace_asset_request` 保留兼容，页面改用上传或选择已有素材的响应动作。
- 槽位类型不匹配返回 `SLOT_TYPE_MISMATCH`；需求已完成再次响应返回 `REQUEST_STATE_INVALID`。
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

- 读取普通规则详情时返回只对该规则和当前修订号有效的 `rule_token`，有效期 40 分钟，有效期内可重复使用。
- 写剧本、转分镜、写提示词等新增和修改动作，服务端按项目和适用任务列出全部“创作前必读”规则；请求必须提交这些规则的 `rule_tokens`，缺一条返回 `RULES_NOT_READ` 并列出标题。规则改版后旧凭证失效。删除动作不要求规则凭证。
- “按需参考”不参与写入门禁，但保留在规则列表和详情中供读取。
- `save_document` 后按“文档编号 + 正文哈希”生成内容密钥，并读取该任务的“交付前检查”规则：新内容首次返回检查全文；同一内容再次保存只提示按之前文档检查；同一文档 30 分钟内提醒满 3 次后不再提醒。
- 文档写操作只返回成功摘要（编号、修订号、版本、内容哈希、字数、行数、变更行号），不回传全文。

## 5 版本、幂等与错误

### 5.1 版本

- 每次写入返回对象最新 `version` 和文本 `revision`。
- 更新和删除必须带 `expected_version`；正文编辑必须带 `expected_revision`。
- 版本不一致返回 `VERSION_CONFLICT`，要求重新读取，不自动合并。

| 操作 | `version` | 文本 `revision` | 历史版本 | 说明 |
| --- | --- | --- | --- | --- |
| `edit_prompt` 改正文/介绍/引用 | 递增 | 递增 | 修改前进 `versions` | 返回最新值 |
| `set_prompt_slots` | 递增 | 递增 | 修改前进 `versions` | 槽位变化按正文变化处理 |
| `save_prompt_version` | 递增 | 递增 | 新增一条 | 保存当前草稿 |
| `restore_prompt_revision` | 递增 | 递增 | 不删除历史 | 恢复后生成新修订 |
| `upload_document` / `upload_prompt` / `upload_knowledge` | 递增 | 递增 | 替换前内容进历史 | 需版本和修订号一致 |
| `sync_storyboard` | 递增 | 递增 | 新增一条 | 对齐段号和时长 |
| 普通 `update_*` / `edit_document` | 递增 | 文档正文变化时递增 | 按动作决定 | 只用版本号时按版本校验 |

`submit_prompt_review` / `submit_generation` 的返回里带 `prompt_version`，修改提示词后必须用最新 `version` 再提交。

### 5.2 幂等

- 写动作支持 `idempotency_key`；同键同参返回首次结果，同键异参拒绝。
- `dry_run` 不消耗幂等键。

### 5.3 错误码

沿用直播 MCP 的分类，并补充短剧专用：

失败时 `error` 除 `code`、`message`、`retryable` 外，按情况附带 `field`、`reason` 和 `allowed_values`。`field` 指向需要修正的入参字段，`reason` 是可直接读的失败原因，`allowed_values` 给出允许值或范围；不适用时不返回这些键。示例：

```json
{"isError": true, "error": {"code": "INVALID_ARGUMENT",
  "message": "duration 必须是 1～10 的整数秒", "retryable": false,
  "field": "duration", "reason": "必须是 1～10 的整数秒",
  "allowed_values": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]}}
```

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
| 生成一采、选中、二采 | `submit_generation` / `submit_generations` / `submit_refine`；单条和批量生成都先走最后检查；批量二采不写进工具描述 | 可（平台执行） |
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
