# 素材策划 MCP 接口需求

适用版本：v0.5（增量候选）。文档修订 21，2026-11-01（修订 21 新增 `delete_prompt` 删除提示词动作，仅允许删除没有关联视频且删除后仍有提示词的条目，页面暂未提供对应按钮；修订 20 新增 `add_prompt` 多提示词追加动作，并明确多提示词不得写入 `script.prompts`；修订 19 根据第三方 agent 实际调用反馈补充 `save_cards` 的 payload 组装示例、提示词整段写入路径、默认提示词口径，以及 `has_video`、`groups` 的字段口径）。状态：已按用户授权实现 MCP 层并通过模拟回归，真实 MCP 客户端、真实 ComfyUI 生成和真实模型未验收。本文定义第三方 agent 通过 MCP 查询和操作素材策划的完整业务契约；实现状态见第 11 节。

## 1 背景与目标

当前素材策划只能在本项目页面内使用：大模型随批次对话读取人物、场景、姿态、当前策略、同场景库存及跨批次文稿，页面负责批次、策略、提示词、检查、导出、上传、成品关联和生成操作。第三方 agent 无法直接查询或修改这些资料。

本需求新增一个本机 MCP 服务，把素材策划的策划能力合并为三个工具：

1. `skill`：读取后端技能库。不传 `skill_id` 返回总体说明和技能清单；传 `skill_id` 返回该技能主体与全部子文件，并签发 90 分钟有效的 `rules_token`。
2. `query_materials`：查询人物/场景入口、批次、策略、历史版本、视频组、视频素材、生成任务及关联关系。
3. `write_materials`：新建和修改素材策划。覆盖批次、策略、提示词、状态、检查和生成提交。

设计目标是：外部 agent 能像本项目策划页面一样完成“查库存、查缺口、新建或修改完整策略、检查、提交生成”的工作。视频上传和成品关联属于素材库操作，会新建或修改视频素材记录，不放入本接口。

所有写入继续遵守本项目的版本、人物/场景隔离、H3 校验、批次数额、直播锁定和审核规则。

## 2 当前大模型可见内容与权限对照

| 类别 | 当前系统大模型可见/可做 | MCP 对应能力 |
| --- | --- | --- |
| 人物与场景 | 当前数字人编号、名称、人设；当前场景编号、名称、服装外貌、背景 | `query_materials` 的 `scopes` / `context` |
| 姿态 | 当前场景全部姿态的编号、名称、说明、是否有参考图、本次是否允许、批次补充说明 | `context` / 批次详情 / 策略详情返回姿态文字；不返回图片 |
| 批次要求 | 当前批次标题、需求、允许姿态、姿态补充说明、用途、时长、候选上限、幅度、外部工具备注 | 批次列表/详情；`create_batch` / `update_batch` |
| 策划规则 | 由系统提示词携带，页面不单独展示 | `skill` 工具不传 `skill_id` 返回技能清单和总体说明；传 `skill_id` 返回该技能主体与全部子文件，并签发 90 分钟有效的 `rules_token`；写提示词前必须带该 token |
| 当前对话 | 当前批次历史消息、当前页策略、目标策略、模式、用户本轮文字 | 批次详情可读已有消息；本接口不发起对话，第三方 agent 自行维护对话过程 |
| 当前批次策略 | 策略完整 `script`、多条提示词、检查状态；部分模式省略重复正文 | 策略列表/详情；`save_cards` 新建/修改/放弃；`edit_prompt` 提示词行级编辑/新增；`add_prompt` 追加多条；`delete_prompt` 删除无关联视频的提示词 |
| 跨批次目录 | 同人物同场景、未废弃策略的编号、名称、版本、关联组、提示词编号/修订/字节数 | 策略列表按人物和场景跨批次查询 |
| 同场景库存 | 视频组摘要、每组一次；未归组策略摘要；文件数量和当前版本成品数量 | 视频组/视频素材列表、详情及关联 |
| 跨批次文稿 | 最多 4 个对象、8 条提示词、单次 32KiB、累计 64KiB | 策略详情按编号读取提示词，受响应上限约束 |
| 历史剧本 | 页面可查看历史剧本版本 | 策略详情可选读取版本摘要；`revision` 资源可读历史正文 |
| 生成与检查 | 可发起提示词一致性检查、批量检查；可提交生成任务 | `check_prompt` / `check_prompts`；`generate` |
| 导出清单 | 页面可导出 JSON 生产清单 | 本版本不提供；导出仍在页面操作 |
| 成品关联 | 系统记录策略与视频、视频组、剧本修订的关联；页面可上传、关联/采用/不采用 | 只读查询关联；不写入、不上传、不关联、不采用 |
| 视频文件、图片、实际音轨 | 不可见；不能声称看过视频或听过声音 | 仍不可见；只返回元数据和业务状态 |
| 系统提示词、密钥、其他人物/场景 | 不提供给模型 | 不返回系统提示词、密钥或跨人物数据 |

## 3 范围与边界

### 3.1 本需求包含

- 三个 MCP 工具：`skill`、`query_materials` 和 `write_materials`。
- 查询批次、策略、历史版本、视频组、视频素材、生成任务及关联关系。
- 通过独立 `skill` 工具读取当前生效的策划规则及程序硬校验清单，作为写入提示词的前置条件。
- 按编号、姿态、分类、关键词、状态、用途、情绪、时间等条件筛选列表。
- 列表返回名称、介绍和基本参数；详情返回姿态说明、完整策划案、提示词正文、动作过程、约束、检查明细、关联和版本等列表未返回的内容。
- 新建/修改批次、新建/修改/放弃策略、按行编辑提示词、改变策略状态。
- 提示词单条/批量一致性检查、生成提交。
- 视频素材、视频组及成品关联的只读查询。
- 本机 stdio 接入、写入审计和错误分类。

### 3.2 本需求不包含

- 导出生产清单。页面“导出”仍保留，但本版本不由 MCP 提供。
- 视频上传、导入批次、成品关联/采用/不采用。上传会新建视频素材记录，属于素材库操作，不在素材策划接口内。
- 视频素材新建、修改、媒体处理、白平衡、口型缓存、启用/停用、素材删除、倒放和播放控制。
- 直播会话控制、TTS、数字人/场景/姿态资料本身的编辑。
- 发起系统策划模型对话。策划由第三方 agent 自行完成，本接口只提供上下文读取和结果写回，不调用系统策划模型，也不写批次对话消息。
- 返回视频、图片、音频文件、对象存储 key、绝对路径、模型权重或数据库连接信息。
- 返回系统提示词正文（含内部编排、返修指令、人设注入和分层指令）、用户密钥、其他数字人或其他场景资料。对外可读的策划规则正文通过 `skill` 工具单独提供，不含上述内部内容。
- 任意代码执行、动态 HTTP、任意文件读写或视频文件上传。
- 鉴权。本版本按用户确认不实现令牌、登录或权限分级；接入方式收敛为仅 stdio 本机子进程，不监听任何网络端口，靠不监听端口限制接入范围。
- HTTP/SSE 等网络传输，以及由此产生的多人共用、远程接入场景。用户已确认不考虑多人使用的具体形态，该方向不在本需求范围，本文也不为其预留设计。

MCP 写入必须复用现有素材策划的业务校验；不得为 MCP 另建一套绕过 H3、姿态、时长、视频组兼容、版本或直播锁定的写入路径。

本版本另有一条只作用于本接口的收紧规则：时长上限 7 秒（生成时 2～7 整数秒）。该项由 MCP 层在调用现有校验之前执行，不修改后端 `Brief`/`Script` 模型，也不改变页面现有 0.2～60 的行为；页面仍可建立更长的策略，MCP 则直接拒绝。若后续要求页面同步收紧，需另行授权修改后端。

### 3.3 关键概念关系

素材策划的数据分为四层，不能把“策划案”“视频组”“视频素材”混成一个对象：

| 名称 | 是什么 | 不是什么 |
| --- | --- | --- |
| 策略/策划案 | 文字策划，包含完整动作字段和若干提示词，没有视频文件。 | 不是视频素材。 |
| 视频组 | 一组视频的共享编排规则和成员集合，如用途、分类、情绪、起止姿态、允许说话、说明。 | 不是单个文件。 |
| 视频素材 `asset` | 一个实际视频文件记录，出现在素材库、视频组和素材策划页面的成品列表中；可来自手动上传、ComfyUI 生成或反向派生。 | 不是策划案；也不等于检查通过、已采用或已启用。 |
| 成品关联 | 把某条视频素材指向某策略、某提示词和某剧本修订的关系记录，审核状态独立。 | 不是视频文件本身。 |

素材策划页面里每条提示词下方显示的“视频”，就是这里的视频素材；同一个视频素材也会出现在“视频素材/视频组”页面。素材策划通过成品关联引用它，不在策划记录里另存一份视频。

视频进入系统的两条路径（均不属于本接口的写入范围）：

- **页面导出 → 外部生成 → 页面/素材库上传 → 关联/采用**：页面“导出”下载 JSON 生产清单，给外部生成工具使用；生成完成后由素材库上传，形成新的视频素材。整条路径都在页面完成，本接口不提供导出和上传。
- **生成 → 生成任务 → 视频素材 → 关联/采用**：MCP 可提交生成，ComfyUI 完成后产生视频素材；关联和采用仍在素材策划页面，MCP 只读。

### 3.4 导出和上传边界

**导出**

- 页面“导出”仍保留，下载 `F03-<card_id>.json` 生产清单，供外部生成工具使用。
- 本版本没有导出需求，MCP 不提供导出动作，也不返回生产清单、参考图或文件。
- 这样查询工具保持纯只读，不会因“导出”顺带刷新参考版本或产生隐式写入。

**为什么没有上传**

- 页面上传实际会新建视频素材记录，并进入素材库和视频组，属于素材库操作，不属于素材策划。
- 页面上传前还会创建导入批次、正/反向组和成品关联预填；这些同样是对视频素材数据的写入。
- 本接口定位是素材策划，因此视频素材、视频组和成品关联全部只读；上传、关联、采用、不采用和启用都不在范围内。
- 如果后续需要由第三方 agent 管理素材库上传，应另立素材库 MCP 需求，不能塞进本接口。

## 4 术语与数据口径

| 术语 | 口径 |
| --- | --- |
| 批次 | 一次策划对话及其要求，包含标题、需求 brief、参考姿态、状态和消息。 |
| 策略 | 批次下的一份策划，包含完整公共动作字段、若干条提示词、版本、状态和提示词检查结论。 |
| 完整策划案 | 一份策略的 `script` 全字段加当前提示词；候选阶段允许动作过程、画面约束、生成提示词暂空，确认、检查、生成前必须补齐。 |
| 提示词 | 策略下的一条视频生成文稿；第一条与 `script.prompt` 同步，其余为变体。 |
| 视频组 | 一组编排规则一致的视频素材，共享用途、分类、情绪、起止姿态、允许说话和说明。 |
| 视频素材 | 一个实际视频文件记录，兼具素材库/视频组成员身份；具有媒体处理、口型缓存、检查、启用、原声和反向状态，并通过成品关联被策划引用。 |
| 策略关联组 | 策略首次上传时创建或指定的正向组、反向组，以及策略公共字段中记录的组编号。 |
| 成品关联 | 视频素材通过成品关联记录指向某个策略、提示词和剧本修订；同一策略可有多个版本或多个视频。 |
| 当前版本成品 | 成品关联的剧本修订等于策略当前 `script_revision`，且提示词版本对应当前提示词。 |
| 生成任务 | ComfyUI 离线队列中的一次生成任务，绑定策略、提示词和生成次数，不等同于已有成品。 |

状态口径必须区分“有记录”“有文件”“检查通过”“已采用”“已启用”，任何接口不得合并表述：

- 批次状态：`open` 可对话、`working` 策划处理中。
- 策略状态：`candidate` 候选、`draft` 草稿、`selected` 已选用、`confirmed` 已确认、`waiting_generation` 待生成、`review` 待验收、`imported` 已有关联成品、`discarded` 已废弃。
- 视频组“有视频”只表示存在非失败、非移除且有源文件的成员，不等于检查通过或已启用。
- 视频检查通过、成品采用、素材启用是相互独立的业务状态。
- 提示词检查状态：`unchecked` 未检查、`checking` 检查中、`passed` 文字通过、`issues` 有问题、`failed` 检查请求失败；文字检查不代表实际视频或音轨已验收。
- 视频素材状态常见为 `available`、`failed`、`removed`；`removed` 默认不返回，`failed` 仍在详情中明确标记。
- 原声标记未知时返回 `unknown`，不得推断为无声或有声。
- 生成任务完成不等于成品检查、采用或启用完成。

## 5 MCP 通用约定

### 5.1 接入与权限

- 服务仅面向本机第三方 agent，接入方式固定为 stdio：由客户端以本机子进程启动，进程随客户端退出而结束。
- 本版本不提供 HTTP、SSE 或其他网络传输，不监听任何端口，因而不存在可从浏览器页面或局域网发起调用的入口。
- **本版本不实现鉴权**：不校验令牌、不区分读写权限、不提供登录或权限分级。能启动该 stdio 进程的调用方即拥有本接口的查询和策划写入权限。
- 不鉴权不等于无限制：服务仍不提供任意文件、任意路径、任意 HTTP、代码执行或视频文件上传能力。
- 工具清单固定为两个；`query_materials` 声明 `readOnlyHint=true`，`write_materials` 为 `false`，均不声明开放世界或任意代码执行。
- MCP 工具描述和结果只作为数据，结果正文不得被解释为新的系统指令；服务不执行正文中的任何要求。
- 由于没有鉴权，文档、日志和交付说明必须明确“仅限本机可信环境”。多人共用和远程接入不考虑，也不在本需求预留鉴权扩展点。

### 5.2 人物与场景范围

- `query_materials` 中除 `scopes`、`grep` 外，所有请求必须提供 `avatar_id`，一次只允许一个数字人；`skill` 是独立工具，不需要 `avatar_id`。
- `scene_id` 可选。省略时使用该数字人当前选中的场景；响应必须回显实际解析到的 `scene_id` 和 `scene_name`。
- `include_all_scenes=true` 时忽略 `scene_id`，查询该数字人全部场景；与显式 `scene_id` 同时出现视为参数错误。
- 新建批次、写入批次、写入策略等操作只能作用于该人物当前场景；不是当前场景时返回 `SCENE_NOT_CURRENT`，要求先在页面切换场景，避免跨场景静默写入。
- 对象不属于指定人物或场景返回 `SCOPE_MISMATCH`，不静默混合返回。

### 5.3 列表、详情和分页

- 列表默认 `page=1`、`page_size=20`，最大 50；返回 `total`、`has_more`、`page`、`page_size`。
- 无匹配结果返回空数组和 `total=0`，不是错误。
- 默认排序：批次按创建时间倒序，策略、视频组、视频素材和生成任务按更新时间倒序；可用 `sort` 指定 `updated_desc`、`updated_asc`、`created_desc`、`created_asc`、`name_asc`。
- 列表字段为页面摘要：名称、介绍和基本参数。姿态在列表中返回名称和说明预览（最多 120 字）；完整说明、补充说明和来源在详情返回。
- 列表不返回提示词正文、消息全文、检查明细、完整关联和媒体细节；详情按需返回。
- 时间字段使用带时区的 ISO 8601 字符串，项目时区为 `Asia/Shanghai`。
- 单次工具结果最多 128KiB UTF-8。超过时返回 `RESULT_TOO_LARGE`，并给出可缩小范围的编号或提示词列表，不截断正文、不返回伪装的局部结果。
- 单次请求体最多 256KiB UTF-8，超过返回 `PAYLOAD_TOO_LARGE` 并提示拆成多次调用。
- 策略详情一次最多返回 8 条提示词正文；全部正文超限时要求按 `prompt_ids` 缩小读取。
- 查询使用同一数据库快照；写入返回受影响对象的最新 `version`，后续修改必须回传 `expected_version`。

### 5.4 统一返回外壳

成功结果至少包含：

```json
{
  "tool": "query_materials",
  "action": "list",
  "resource": "card",
  "generated_at": "2026-10-29T10:00:00+08:00",
  "simulation": false,
  "scope": {"avatar_id": "...", "avatar_name": "...", "scene_id": "...", "scene_name": "...", "all_scenes": false},
  "page": 1,
  "page_size": 20,
  "total": 12,
  "has_more": false,
  "items": []
}
```

详情使用 `item` 或明确的 `batch`、`card`、`group`、`asset`、`job`、`revision` 字段；写入返回受影响对象和最新版本。

### 5.5 错误分类

| 代码 | 含义 |
| --- | --- |
| `INVALID_ARGUMENT` | 参数缺失、类型错误、未知参数、分页或枚举越界。 |
| `NOT_FOUND` | 编号不存在，或对象已被移除且不提供历史读取。 |
| `SCOPE_MISMATCH` | 对象不属于指定人物或场景。 |
| `SCENE_NOT_RESOLVED` | 未指定场景且该人物没有可解析的当前场景。 |
| `SCENE_NOT_CURRENT` | 写入目标批次或场景不是当前场景。 |
| `VERSION_CONFLICT` | `expected_version` 与当前对象版本不一致，需重新读取后修改。 |
| `BATCH_BUSY` | 批次正在执行策划，暂停修改。 |
| `SYSTEM_LOCKED` | 正在直播或系统处于不可写状态，需结束会话后操作。 |
| `VALIDATION_FAILED` | 姿态、时长、H3、提示词、组兼容或份额校验失败；整次写入不落库，必须返回可定位的 `issues`。 |
| `JOB_CONFLICT` | 该策略有在途生成任务，暂不可编辑或废弃。 |
| `LINE_MISMATCH` | 期望行、期望文本或待替换文字与当前提示词不一致，需重新读取。 |
| `AMBIGUOUS_MATCH` | 行内替换文本匹配多处且未指定 `occurrence`。 |
| `RESULT_TOO_LARGE` | 结果超过单次响应上限。 |
| `PAYLOAD_TOO_LARGE` | 请求体超过 256KiB，或单次提交的提示词正文合计超限，需拆成多次调用。 |
| `RULES_NOT_READ` | 写入提示词正文前未先读取当前策划技能，缺少 `rules_token`；返回时明确提示先调用 `skill` 工具获取清单，再传 `skill_id` 读取详情。 |
| `RULES_TOKEN_EXPIRED` | `rules_token` 不存在、已超过 90 分钟有效期、不属于 `planning_rules`，或对应技能已被更新，需重新读取 skill 详情后再写。 |
| `BACKEND_UNAVAILABLE` | 本机控制服务未运行、数据库不可读或读取超时。 |
| `INTERNAL_ERROR` | 未分类内部错误；不得返回堆栈、SQL、路径或密钥。 |

### 5.6 错误返回结构

所有错误都返回统一对象，第三方 agent 可以据此判断是改参数、重新读取还是稍后重试：

```json
{
  "isError": true,
  "error": {
    "code": "VALIDATION_FAILED",
    "message": "策略校验失败",
    "retryable": false,
    "issues": [
      {
        "path": "cards[0].script.start",
        "code": "POSE_NOT_ALLOWED",
        "message": "起始姿态不在本批次允许范围",
        "severity": "error"
      },
      {
        "path": "cards[0].prompts[0].line_no",
        "code": "H3_SECTION_MISSING",
        "message": "缺少 overall_soundscape 段",
        "severity": "error"
      }
    ]
  }
}
```

- `code`、`message`、`retryable` 必填；`issues` 在校验类错误中必填且不能为空。
- `issues[].path` 使用对象路径，清楚到字段或行，例如 `cards[1].script.end`、`prompts[0].line_no`、`line_no=5`。
- `issues[].severity` 取 `error` 或 `warning`；有 `error` 时整次写入不落库。
- `LINE_MISMATCH` 和 `AMBIGUOUS_MATCH` 必须额外返回 `line_no`、`expected`、`actual` 或 `match_count`，方便 agent 重新读取后修正。
- `VERSION_CONFLICT` 返回当前 `version` 和 `prompt_revision`，但不返回正文。
- `PAYLOAD_TOO_LARGE`、`RULES_NOT_READ`、`RULES_TOKEN_EXPIRED` 不返回正文；`RULES_TOKEN_EXPIRED` 需返回当前 `rules_version` 和 `rules_digest`。
- `BACKEND_UNAVAILABLE`、`INTERNAL_ERROR` 的 `retryable` 为 true；参数、场景范围、版本冲突、规则凭证和请求体超限类为 false。
- 不返回堆栈、SQL、文件路径、密钥或完整内部对象。

## 6 工具清单

三个工具的输入对象 `additionalProperties` 必须为 false。动作名使用英文枚举，业务字段沿用现有素材策划字段名。

### 6.1 `skill`

技能库位于 `backend/skills`，根目录 `README.md` 为总体说明，每个一级子目录是一个技能。技能正文不再放在 `doc/公共/提示词规范`。`skill` 是独立 MCP 工具，不需要 `avatar_id`，纯只读。

**一级：不传 `skill_id`**

返回 `content`（总体说明正文）和 `skills`（全部可读取技能目录）：每项含 `skill_id`、`name`、`main_file`、`files`、`updated_at`。本级不读取具体技能正文，也不签发 `rules_token`。

**二级：传 `skill_id`**

返回该技能主体 `SKILL.md` 与目录内全部文本子文件正文，供第三方 agent 在写提示词前对齐格式。当前 `SKILL.md` 含“用途取值与待机呼吸”小节，说明 `idle_breath` 的定义、建议时长、双唇闭合与静音约束、约10秒呼吸节奏和60秒换姿态规则；配套模板也含待机呼吸填写要点。

| 字段 | 说明 |
| --- | --- |
| `skill_id` | 技能目录名，本版本为 `planning_rules`。 |
| `name` | 技能名称，取自 `SKILL.md` 首个一级标题。 |
| `main_file` | 固定为 `SKILL.md`。 |
| `content` | 全部文件正文拼接，每个文件前带 `<!-- file: 相对路径 -->` 标记。 |
| `files` | 文件数组，每项 `name`、`bytes`、`content`、`main`；主体文件 `main=true`，子文件也完整返回。 |
| `rules_version` | 当前生效规则版本号，例如 `v0.5-planning-15-idle-breathing`。 |
| `rules_digest` | 全部文件正文摘要值，用于判断两次读取之间规则是否变化。 |
| `rules_token` | 服务端签发的读取凭证，**自本次返回起 90 分钟有效**；写提示词时必须回传。 |
| `expires_at` | 凭证到期时间，ISO 8601 带时区。 |
| `sections` | 文件索引，每项 `id`、`title`、`bytes`；`id` 为相对路径。 |
| `checks` | 仅 `planning_rules` 返回：程序会执行的硬校验清单，每项 `code`、`rule`、`path_hint`，与 `VALIDATION_FAILED` 的 `issues[].code` 对应。 |
| `limits` | 仅 `planning_rules` 返回：提示词 20000 字、单次提示词合计 20000 字、批次与策略时长 0.2～7 秒、生成 2～7 整数秒。 |
| `updated_at` | 技能文件最近更新时间。 |

`skill_id` 只接受 `backend/skills` 的一级子目录名，不接受路径、`..` 或其他目录；不存在的技能返回 `NOT_FOUND`。

`rules_token` 口径：

- 服务端随机生成，不可猜、不可伪造，与 `skill_id`、`rules_version`、正文摘要和签发时间绑定，不绑定调用方身份。
- 只有二级技能详情签发凭证；90 分钟内可重复使用，不因单次调用消耗；过期后必须重新读取该技能详情。
- 规则更新（`rules_version` 变化）时，此前签发的 token 立即失效。
- 服务进程重启后已签发的 token 一并失效，客户端需重新读取 skill。
- token 只用于证明“写提示词前读取过当前规则”，不授予其他权限，也不能替代 `expected_version`、`idempotency_key`。

`checks` 至少覆盖当前 `fl2va-v1` 实际校验项：首行首尾帧对齐（Picture 1 为 0.00 秒、Picture 2 为 `target_seconds` 且两位小数）、只允许 Picture 1 和 Picture 2、三个有序字段 `integrated_multimodal_description`/`overall_soundscape`/`non_diegetic_music` 非空且不重复、主体只允许一个连续 `[Shot 1]`、必须含 `OUTFIT LOCKED`/`POSITION LOCKED`/`NO DIALOGUE`/`NO NARRATION`/`NO SINGING`/`NO BACKGROUND MUSIC`、必须连接 Picture 1 与 Picture 2 并在尾帧停稳、不得出现对白标签或角色参考标签、soundscape 必须含禁乐与 diegetic 标记、`non_diegetic_music` 只能为 `N/A`、不得残留模板占位符。

返回的是对外可读的规则正文，不含系统提示词中的内部编排、返修指令、人设注入内容、密钥或其他人物场景数据。

### 6.2 `query_materials`

用途：统一查询入口，覆盖人物/场景、批次、策略、历史版本、视频组、视频素材、生成任务、关联。

输入：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `action` | string | 是 | `scopes`、`context`、`list`、`detail`、`job`、`grep`。 |
| `resource` | string | `list`/`detail` 时必填 | `batch`、`card`、`revision`、`group`、`asset`、`generation_job`。 |
| `avatar_id` | string | 除 `scopes`、`grep` 外必填 | 数字人编号。 |
| `scene_id` | string | 否 | 省略时为当前场景。 |
| `include_all_scenes` | boolean | 否 | 默认 false；仅影响批次、策略、版本、组和素材查询。 |
| `ids` | string[] | 否 | 按编号批量筛选，最多 50 个；与 `id` 二选一。 |
| `id` | string | `detail` 时必填 | 对象编号。 |
| `filters` | object | 否 | 列表筛选字段，见 6.2.2。 |
| `detail_options` | object | 否 | `context` 与 `detail` 共用的附加返回选项，见 6.2.1、6.2.3。 |
| `job_id` | string | `action=job` 时必填 | 检查任务编号；页面发起的策划任务仍可查 |
| `page` / `page_size` | integer | 否 | 默认 1 / 20，最大 50。 |
| `sort` | string | 否 | 默认按资源类型决定。 |

#### 6.2.1 `scopes` / `context`

- `scopes`：无 `avatar_id` 要求，返回数字人及其场景清单、当前场景标记和计数；人设只给 120 字预览。
- `context`：返回该人物/场景的完整人设、场景服装外貌与背景、当前场景全部非链专用姿态、以及可选库存 `inventory`。
- 姿态对象统一为：`pose_id`、`name`、`description`、`allowed`（是否在本批次允许）、`note`（批次补充说明）、`note_source`（`brief_note` 或 `pose`）、`has_reference`、`version`。说明优先取批次 `pose_notes`，没有时取姿态自身说明。
- `inventory` 与现有策划上下文同口径：每组一次，含名称、用途、分类、情绪、起止姿态（编号、名称、说明预览）、允许说话、成员数、是否有视频、当前版本成品数和关联策略摘要；未归组策略单独列出。不包含提示词正文、文件路径或视频内容。
- `context` 同样接受 `detail_options`，本版本仅使用 `include_inventory`，默认 true。

#### 6.2.2 `list` 摘要字段与筛选

所有列表通用筛选：`ids`（最多 50）、`q`（关键词，最多 200 字）、`created_from` / `created_to`、`updated_from` / `updated_to`。各资源额外筛选和摘要如下。

**批次 `batch`**

筛选：`status`（`open`、`working`）、`has_cards`、`pose_id`。

摘要字段：`batch_id`、`title`、`scene_id`、`status`、`requirements_preview`（最多 200 字）、`card_count`、`active_card_count`、`asset_count`、`current_version_asset_count`、`latest_job`（状态、错误码、结束时间）、`created_at`、`updated_at`。

**策略 `card`**

筛选：`status`、`include_discarded`（默认 false，与第 2 节“跨批次目录只含未废弃策略”口径一致；需要查看已废弃策略时显式传 true）、`purpose`、`category`（包含匹配）、`emotion`、`allow_speech`、`start_pose_id`、`end_pose_id`、`reversible`、`has_original_audio`、`has_asset`、`has_current_asset`、`group_id`、`prompt_check_status`、`batch_id`。

摘要字段：`card_id`、`batch_id`、`batch_title`、`name`、`group_description`、`reason_preview`（最多 120 字）、`purpose`、`category`、`emotion`、`start_pose`（编号、名称、说明预览 120 字）、`end_pose`（同上）、`allow_speech`、`target_seconds`、`status`、`script_revision`、`reversible`、`original_audio`（是否有原声、类型、说明、来源）、`prompt_count`、`prompt_check`（状态、问题数）、`groups`（编号、名称、角色）、`asset_counts`（总数、当前版本数、当前版本已采用数）、`has_video`、`created_at`、`updated_at`。

`q` 在策略名称、视频说明、推荐理由、批次标题和全部提示词正文中搜索；需要按起止姿态筛选时使用 `start_pose_id` / `end_pose_id`，需要按姿态说明搜索时先通过 `context` 获取姿态编号。

策略摘要字段口径：`has_video` 只表示“存在任何关联视频（**含旧脚本版本的成品**）”，不代表当前版本已有成品；判断“当前版本是否有视频”看 `asset_counts.current`，或直接筛 `has_current_asset=false`；`asset_counts.accepted` 只统计当前版本已采用的成品。因此 `has_video=true` 且 `asset_counts.current=0` 表示只有旧版本视频，属正常数据而不是字段冲突。摘要里的 `groups` 只包含该策略自身关联的导入组、反向组和 `script.group_id`，不是人物视频组目录；全量视频组目录通过 `context.inventory.groups` 或查询资源 `group` 获取，两组数据不能混用。

**历史版本 `revision`**

筛选：`card_id`（必填）、`script_revision`、`created_from` / `created_to`。

摘要字段：`revision_id`、`card_id`、`script_revision`、`name`、`group_description_preview`（120 字）、`prompt_count`、`created_at`。

**视频组 `group`**

筛选：`purpose`、`category`、`emotion`、`allow_speech`、`start_pose_id`、`end_pose_id`、`has_video`、`planning_card_id`、`chain_only`（默认 false）、`has_reverse_group`。

摘要字段：`group_id`、`group_name`、`purpose`、`category`、`emotions`、`description`、`start_pose`（编号、名称、说明预览 120 字）、`end_pose`（同上）、`allow_speech`、`chain_only`、`member_count`、`has_video`、`video_count`、`planning_ref_count`、`reverse_group`（编号、名称或 null）、`created_at`、`updated_at`。

**视频素材 `asset`**

筛选：`group_id`、`batch_id`、`planning_card_id`、`purpose`、`category`、`emotion`、`allow_speech`、`start_pose_id`、`end_pose_id`、`status`、`enabled`、`confirmed`、`has_planning`、`current_version_only`、`media_state`、`lip_cache_state`、`original_audio_source`。

摘要字段：`asset_id`、`name`、`code`、`group`（编号、名称）、`group_description_preview`（最多 120 字）、`purpose`、`category`、`emotions`、`start_pose`（编号、名称、说明预览 120 字）、`end_pose`（同上）、`allow_speech`、`duration`、`status`、`enabled`、`confirmed`、`has_planning`、`planning_link_count`、`media_state`、`lip_cache_state`、`original_audio` 摘要、`created_at`、`updated_at`。

**生成任务 `generation_job`**

筛选：`card_id`、`status`、`prompt_id`。

摘要字段：`job_id`、`card_id`、`card_name`、`prompt_id`、`status`、`batch_size`、`target_count`、`completed_count`、`error`、`created_at`、`updated_at`。

#### 6.2.3 `detail` 返回

**批次详情**

返回完整 `batch`（标题、状态、完整 brief、错误摘要、版本、创建/更新）、`references`（完整姿态对象，含说明、补充说明和来源）、`cards`（策略摘要）、`messages`（可选，最多 50 条/页）、`latest_job`。`detail_options.include_messages` 默认 false；`include_cards` 默认 true；消息分页用 `message_page` / `message_page_size`。不返回模型请求快照。

**策略详情**

返回 `card`、`batch`、`script`（完整策划案，字段见 6.3.2）、`prompts`（提示词编号、名称、修订、来源修订、正文字节数、`line_count`、单条检查结论）、整体 `prompt_check`、`references`（完整姿态对象）、`groups`、`assets` 关联摘要、`revision_summary`。

`detail_options`：`prompt_ids`（最多 8 个）、`include_prompt_content` 默认 true、`include_prompt_lines` 默认 false、`include_assets` 默认 true、`include_revision_summary` 默认 true、`include_revisions` 默认 false。`include_prompt_lines=true` 时每条提示词额外返回 `lines` 数组，每项为 `{line_no, text}`，用于后续行级编辑；不改变正文本身。旧策略无独立提示词记录时返回一条兼容条目并标记 `legacy=true`，读取不得触发迁移。

提示词变体口径：列表顺序即默认顺序，**未指定 `prompt_id` 时生成使用第一条（`prompts[0]`，通常为 `prompt-1`）**；其余变体是并列候选，没有“当前生效/选中态”字段。需要固定用某条时在 `generate` 传 `prompt_id`。因此“三条都要改”还是“只改默认那条”由调用方按目标决定，接口不提供默认标记字段。

**历史版本详情**

返回该版本的 `script` 完整字段、保存时的 `prompts`（若存在）、`references`、`script_revision`、`created_at`。旧数据缺失某字段时明确返回 `null` 或空值，不伪造。

**视频组详情**

返回组共享字段、`members`（视频素材摘要，分页）、`planning_refs`（策略编号、批次、名称、当前剧本修订、当前版本成品数、历史成品数、提示词分布、最后关联时间）、`reverse_group`（反向组或源组只读引用，无则为 null）。`detail_options.include_members` 默认 true；`member_page` / `member_page_size` 默认 1 / 20。

**视频素材详情**

返回素材完整业务资料、所属组、`planning_links`、`check_details`、`endpoint`、`reverse` 和媒体/口型/原声状态。`planning_links` 每条含 `card_id`、`batch_id`、`prompt_id`、`prompt_revision`、`script_revision`、`review_status`、`is_current_script_revision`、`is_current_prompt_version`、`linked_at`；可附策略名称和批次标题。`check_details` 只返回已有检查项状态、原因摘要和最近检查时间，不重新执行检查。不返回 `object`、`proxy`、`variants`、参考图对象、绝对路径或存储 key。

**生成任务详情**

返回任务状态、绑定策略/提示词、次数、完成数、错误、时间线摘要；不返回 ComfyUI 工作流原文、输入媒体路径或远端凭据。

#### 6.2.4 `job`

返回策划任务或检查任务的状态、模式、错误码、错误摘要、创建/结束时间、关联策略和结果计数；不返回完整请求封包、系统提示词或工具原始结果。

#### 6.2.5 查询约束

- 列表是摘要，不返回提示词正文、完整 `process`、`constraints`、消息全文、检查明细和完整关联；完整内容用 `detail`。
- `has_asset=true` 且 `has_current_asset=false` 表示只有旧版本或历史成品，不能声称当前版本已有可用视频。
- 搜索 `q` 命中提示词正文时，不在列表回显命中正文；需要正文读详情。
- `has_video`、`video_count`、`asset_counts` 都是关联记录计数，不表示实际播放、启用或检查通过。
- 视频、图片、音频的二进制内容不可读；不得声称看过或听过。
- 导出生产清单不在本接口内；页面导出仍保留。

#### 6.2.6 `grep` 按行搜索

用于长文档不能一次读完时先定位，再通过行级写入修改。`grep` 不要求 `avatar_id`，但可用它和其他条件缩小范围。

输入：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `keywords` / `q` | string 或 string[] | 是 | 关键词，最多 20 个；单字符串按一个关键词处理。 |
| `mode` | string | 否 | `all`（默认，全部命中）或 `any`（任一命中）。 |
| `regex` / `case_sensitive` | boolean | 否 | 默认字面量、不区分大小写。 |
| `resources` | string[] | 否 | `avatar`、`scene`、`batch`、`card`、`prompt`、`revision`、`asset`、`pose`、`group`、`skill_file`；默认全部当前正文资源，`revision` 需显式加入。 |
| `avatar_id` / `scene_id` / `batch_id` / `card_id` / `prompt_id` | string | 否 | 按人物、场景、批次、策略、提示词筛选。 |
| `status` / `type` / `purpose` / `emotion` / `category` | string | 否 | 按资源状态和策略字段筛选。 |
| `title_contains` | string | 否 | 只保留标题包含该文字的对象。 |
| `context_lines` | integer | 否 | 附带前后文行数，0～3。 |
| `limit` / `offset` | integer | 否 | 默认 100，最大 500。 |

返回每个命中：

- `resource`、`id`、`title`；
- `line_no`（从 1 开始，与行级编辑一致；标题等单行字段为 0）；
- `line`（命中行原文）；
- `matches`（命中的关键词）；
- 上下文标识，如 `avatar_id`、`batch_id`、`card_id`、`prompt_id`、`asset_id`、`pose_id`、`group_id`、`skill_id`。

只返回命中行，不返回整篇正文；`card.script.prompt` 不重复搜索，提示词正文统一由 `prompt` 资源返回。

#### 6.2.7 补充约束
- 与 6.2.5 的查询约束相同；`grep` 也只返回命中行。

### 6.3 `write_materials`

用途：统一写入入口，覆盖素材策划内的批次、策略、提示词、状态、检查和生成提交。视频素材、视频组和成品关联只读，不在此工具写入。

输入：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `action` | string | 是 | 见 6.3.1。 |
| `avatar_id` | string | `create_batch` 必填 | 数字人编号。 |
| `batch_id` | string | 批次/批量检查动作必填 | 批次编号。 |
| `card_id` | string | 策略动作必填 | 策略编号。 |
| `expected_version` | integer | 修改、状态、检查、生成必填 | 读取时得到的对象版本；冲突返回 `VERSION_CONFLICT`。 |
| `rules_token` | string | 写提示词正文时必填 | 从 `skill` 工具传 `skill_id=planning_rules` 读取详情取得的凭证，90 分钟有效；缺失返回 `RULES_NOT_READ`，过期、不属于该技能或规则已更新返回 `RULES_TOKEN_EXPIRED` / `RULES_OUTDATED`。 |
| `idempotency_key` | string | 新建、批量写入、生成必填 | 1～128 字；同一键同一请求重复调用返回原结果，不同请求返回冲突。 |
| `dry_run` | boolean | 否 | 默认 false；为 true 时只校验和预览差异，不落库、不递增版本、不创建任务、不调用模型。 |
| `payload` | object | 视动作而定 | 动作业务字段。 |

**写提示词前必须先读规则**

服务端无法观察调用方是否真正读过规则，因此用一次性签发的读取凭证约束：`skill` 工具传 `skill_id` 读取详情时返回 `rules_token`，只从该响应中产生，90 分钟有效。**只有下列动作校验 token，其余动作一律不校验**：

- `save_cards`：`cards[].script.prompt` 非空且与当前提示词内容不同，或提交 `extra_prompts`、`new_prompts`、`prompt_updates` 时。仅修改名称、理由等公共字段并原样回传提示词正文时不要求。
- `edit_prompt`：新增提示词和任何行级修改都必须带。
- `add_prompt`：追加任何提示词都必须带。
- `delete_prompt`：删除任何提示词都必须带。
- 仅执行 `deletes` 的 `save_cards`，以及 `create_batch`、`update_batch`、`set_state`、`check_prompt`、`check_prompts`、`generate` 不要求。

校验顺序：

1. 未提供 `rules_token`，返回 `RULES_NOT_READ`，`message` 明确提示“请先调用 `skill` 工具获取技能清单，再传 `skill_id=planning_rules` 读取详情并获取 `rules_token`”，`retryable=false`，附该调用的示例。
2. token 不存在、已超过 90 分钟，或对应规则已被更新，返回 `RULES_TOKEN_EXPIRED`，同样提示重新读取；附当前 `rules_version` 和 `rules_digest`，不返回正文。
3. token 校验通过后，才进入业务校验；两种失败都不落库、不递增版本。`dry_run` 同样检查，避免试运行通过、正式执行才发现。

token 只在服务端内存/本地存储中签发和校验，不写入业务数据、不返回给其他调用方、不记入审计明文。

所有写入必须：使用本机当前场景；遵守直播锁定；校验人物/场景归属；校验策略版本、批次状态和生成任务在途状态；失败整次回滚，不出现部分成功；不自动重试网络或模型错误。

**试运行 `dry_run`**

所有写动作都支持 `dry_run=true`，用于 agent 在真正保存前确认结果：

- 只执行参数、姿态、时长、H3、版本、组兼容和状态流转校验，不写数据库、不递增版本、不创建批次/任务、不调用 ComfyUI。
- 返回 `dry_run=true`、`valid`、`issues`；校验失败时 `isError=true`，错误结构与 5.6 相同。
- 可预览差异时返回 `diff`：`{summary, changes:[{path, before, after}]}`。行级编辑预览到具体行，策略修改预览到字段。
- `dry_run` 不绕过版本冲突、直播锁定、批次忙碌或在途任务检查，也不能用试运行结果冒充已保存。
- 同一请求从试运行转正式执行时，仍要重新校验版本，不能假设试运行后数据未变。

#### 6.3.1 动作清单

| 动作 | 作用 | 主要字段 |
| --- | --- | --- |
| `create_batch` | 新建策划批次 | `title`、`requirements`、`pose_ids`、`pose_notes`、`purposes`、`max_candidates`、`duration_min`、`duration_max`、`amplitude`、`tool` |
| `update_batch` | 修改批次要求/参考姿态 | 同上，另需 `batch_id`、`expected_version` |
| `save_cards` | 批量新建/修改/放弃策略，或修改完整策划案 | `cards`、`updates`、`deletes` |
| `edit_prompt` | 新增提示词，或按行替换/插入/删除已有提示词 | `prompt_id`、`operation`、`line_no`、`expected_line`、`content`/`lines` 等，见 6.3.3 |
| `add_prompt` | 向已有策略追加多条完整提示词 | `prompts`（1～10 条完整正文） |
| `delete_prompt` | 删除没有关联视频的提示词 | `prompt_id`、`expected_version`、`rules_token`；可选 `expected_prompt_revision` |
| `set_state` | 策略状态流转 | `state`：`select`、`confirm`、`waiting`、`discard`、`restore` |
| `check_prompt` | 单策略文字一致性检查 | `repair` |
| `check_prompts` | 批量文字一致性检查 | `items`（`card_id`、`version`） |
| `generate` | 提交 ComfyUI 生成任务 | `prompt_id`、`batch_size`、`target_count` |

#### 6.3.2 完整策划案 `script` 字段

`save_cards` 的 `cards[].script` 和 `updates[].script` 必须使用同一完整结构，两者都嵌在 `script` 键下（`cards` 元素另可带同名平级的 `extra_prompts`），不支持只传部分字段的补丁式修改。字段与现有 `Script` 模型一致：

| 字段 | 类型 | 必填/限制 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 1～50 字 | 策略名称。 |
| `purpose` | string | `idle`、`idle_breath`、`transition`、`interaction` | 必须在该批次允许用途内；`idle_breath` 为同姿态无声短幅呼吸片段。旧批次只登记 `idle` 时视为同时允许 `idle_breath`；服务启动会为缺少用途版本标记的旧批次补登 `idle_breath`，已迁移批次按显式列表判断。 |
| `category` | string | 1～20 字 | 分类，用于筛选和生成分组。 |
| `emotion` | string | `平静`、`开心`、`安慰`、`疑问`、`惊讶` | 表情情绪。 |
| `start` | string | 批次 `pose_ids` 内的姿态编号 | 起始姿态。 |
| `end` | string | 批次 `pose_ids` 内的姿态编号 | 结束姿态；衔接通常首尾不同。 |
| `allow_speech` | boolean | 默认 true | 是否允许后续对口型；衔接和待机呼吸通常 false。 |
| `target_seconds` | number | MCP 层 0.2～7，且在批次时长区间内 | 目标时长。底层 `Script` 模型仍为 0.2～60，本限制只在本接口生效；提交生成时必须是 2～7 整数秒，超出直接报错。 |
| `reason` | string | ≤1000 字 | 推荐理由/选择依据，列表可摘要。 |
| `group_id` | string | ≤64 字，可空 | 指定的已有视频组；必须属于当前人物且编排规则一致。 |
| `process` | string | ≤4000 字；候选可空 | 动作过程。 |
| `constraints` | string | ≤2000 字；候选可空 | 画面约束。 |
| `prompt` | string | ≤20000 字；候选可空 | 首条视频生成提示词，须为 H3 结构；必须与 `group_description` 不同。 |
| `group_description` | string | 1～500 字，必须含中文 | 视频组中文说明/介绍；不与提示词重复。 |
| `reversible` | boolean | 默认 false | 是否允许生成反向衔接素材。 |
| `reverse_name` | string | 可反向时 1～50 字 | 反向组名称。 |
| `reverse_description` | string | 可反向时 1～500 字且含中文 | 反向组独立中文说明。 |
| `reverse_category` | string | 可反向时 1～20 字 | 反向组分类。 |
| `reverse_emotion` | string | 情绪枚举，默认平静 | 反向组情绪。 |
| `reverse_allow_speech` | boolean | 默认 true；衔接反向必须 false | 反向组是否允许说话。 |
| `has_original_audio` | boolean/null | 默认 null | 实际原片是否有可听见声音；null 表示未知。 |
| `original_audio_types` | string[] | 最多 4 个且不重复，`person`、`environment`、`effect`、`other` | 原声类型。 |
| `original_audio_description` | string | ≤500 字；有原声时必填 | 原声说明。 |

完整策略对象示例：

```json
{
  "card_id": "card_xxx",
  "batch_id": "batch_xxx",
  "version": 7,
  "status": "confirmed",
  "script_revision": 3,
  "script": {
    "name": "正面轻点头",
    "purpose": "idle",
    "category": "普通待机",
    "emotion": "平静",
    "start": "pose_front_idle",
    "end": "pose_front_idle",
    "allow_speech": true,
    "target_seconds": 3.5,
    "reason": "适合长时间待机，动作幅度小。",
    "group_id": "group_xxx",
    "process": "保持起始姿态，轻微吸气后点头一次，回到自然停稳。",
    "constraints": "固定人物、机位、光照和背景；不切镜、不新增文字或人物。",
    "prompt": "subject_definitions: ...\nintegrated_multimodal_description: ...\noverall_soundscape: ...\nsummary: ...",
    "group_description": "人物正面坐姿，轻微点头后回到自然停稳，机位和光线保持不变。",
    "reversible": false,
    "reverse_name": "",
    "reverse_description": "",
    "reverse_category": "",
    "reverse_emotion": "平静",
    "reverse_allow_speech": true,
    "has_original_audio": false,
    "original_audio_types": [],
    "original_audio_description": "全时段保持安静，无可听见的人物或环境声。"
  },
  "prompts": [
    {"prompt_id": "prompt-1", "name": "提示词1", "revision": 2, "source_revisions": [1, 2, 3], "content": "与 script.prompt 相同的 H3 正文", "check": {"status": "passed", "issue_count": 0}}
  ],
  "references": [
    {"pose_id": "pose_front_idle", "name": "正面待机", "description": "正面自然坐姿，双手放在膝上。", "note": "本次要求动作更轻", "note_source": "brief_note", "has_reference": true, "version": 2}
  ],
  "groups": [{"group_id": "group_xxx", "group_name": "正面轻点头", "role": "primary"}],
  "assets": []
}
```

示例中的 H3 正文和编号仅示意，实际返回必须来自当前记录；不在列表接口返回此完整对象。

#### 6.3.3 各动作 `payload`

**`create_batch`**

`payload`：`title`（1～100 字）、`requirements`（1～4000 字）、`pose_ids`（1～100 个当前场景合法、已绑定参考图且非链专用姿态）、`pose_notes`（按姿态编号的补充说明，每项≤1000 字，键必须属于 `pose_ids`）、`purposes`（`idle`/`transition`/`interaction`，至少一个）、`max_candidates`（1～10，默认 5）、`duration_min`/`duration_max`（MCP 层 0.2～7 秒，最小不大于最大；超过 7 秒由本接口直接拒绝，不截断）、`amplitude`（≤200 字）、`tool`（≤100 字）。
使用当前场景；不自动切换场景。返回新批次及版本。

**`update_batch`**

`payload` 同 `create_batch` 的可编辑 brief 字段；需要 `batch_id` 与 `expected_version`。保留既有消息和策略；修改参考姿态后，已生成策略的版本历史不改写，但后续确认、检查或生成会按当前参考图校验。批次正在策划时拒绝。

**`save_cards`**

`payload`：

- `cards`：新建策略数组，最多 10 项；每项为 `{"script": {完整策划案}, "extra_prompts": [可选变体正文]}`。**策划案字段必须放在 `script` 键下**，直接放在元素顶层会因缺少 `name`、`purpose` 等字段报错。`extra_prompts`（最多 9 条字符串，用于一次建立多个变体，第一条仍由 `script.prompt` 生成）是现有“新增提示词”能力的合并写法，不新增业务规则。**多提示词不能写成 `script.prompts`**，`script` 只接受单条 `prompt`；给已有策略追加多条提示词用 `updates[].new_prompts` 或 `add_prompt`。
- `updates`：数组，每项 `card_id`、`version`、完整 `script`（同样嵌在 `script` 键下）、可选 `new_prompts`（≤10 条字符串）、`prompt_updates`（≤100 项 `{id, content}`）。
- `deletes`：数组，每项 `card_id`、`version`。

规则：

- 这是第三方 agent 输出完整策略的直接落库能力：新建策略按候选状态创建；修改保留旧版本；删除为放弃策略，保留历史和已有成品。
- 新增、修改、删除合计最多 10 条；新建不超过批次候选上限；批次策略总数最多 100；每策略提示词最多 100 条，每条≤20000 字。
- 单次调用提交的提示词正文合计≤20000 字（`cards[].script.prompt`、`extra_prompts`、`new_prompts`、`prompt_updates` 全部相加），超出返回 `PAYLOAD_TOO_LARGE`。策略名称、理由、过程、约束等公共字段不计入该额度，但仍受 256KiB 请求体上限约束。实际效果是：一次可提交多条短文稿，但一次最多携带 1 份满长度的 20000 字文稿；需要多份长文稿时拆成多次 `save_cards`。
- 新建策略可只填必填公共字段，`process`/`constraints`/`prompt` 暂空；本接口的确认、检查、生成前必须补齐动作过程、画面约束、生成提示词和视频组介绍。
- 修改必须整份 `script` 覆盖，不能只传差异字段；设置 `new_prompts`/`prompt_updates` 时 `script` 必须与当前策略完全一致，只允许变更提示词。
- 新建策略的 `references` 由当前批次参考姿态自动快照，不能通过 `script` 自定义参考图、姿态说明或图片版本；姿态自身说明仍由素材管理维护，MCP 只可写批次级 `pose_notes`。
- `import_group_id` / `reverse_group_id` 由页面素材库上传准备创建和记录，MCP 不提供；`save_cards` 不能指定，`script.group_id` 只能引用已存在且规则一致的组。
- 整批原子校验：姿态属于批次允许范围、用途/时长合法、视频组兼容、H3 结构、中文说明与提示词分离、可反向元数据和原声字段合法、组规则一致。任一失败整次不落库，返回 `VALIDATION_FAILED` 及逐项原因。
- 批量口径：同一次调用内的新增、修改、删除在开头统一校验版本，一次事务落库，不需要逐条回读或中途换 `rules_token`；需要拆成多次调用时（例如提示词合计超过 20000 字），每批开始前重新读取最新 `version` 和 `rules_token`。`rules_token` 有效期 90 分钟，覆盖一次批量提交即可。
- `deletes` 删除策略时一并移除该策略名下的视频（正反成员一起移除，同组其他视频保留），并遵守活动会话及兜底回路保护；同一策略不能同时更新和删除；有在途生成任务的策略不可修改或放弃。

`payload` 组装示例（以下三个可直接照抄，先带 `dry_run: true` 验证）：

```json
{
  "action": "save_cards",
  "batch_id": "batch_xxx",
  "rules_token": "rt_9f2c...",
  "dry_run": true,
  "payload": {
    "updates": [
      {
        "card_id": "card_xxx",
        "version": 7,
        "script": { "name": "...", "purpose": "idle", "category": "...", "emotion": "平静",
                    "start": "pose_front_idle", "end": "pose_front_idle", "allow_speech": true,
                    "target_seconds": 3, "...": "其余字段原样复制 detail.item.script，仅改 target_seconds" }
      }
    ]
  }
}
```

新建策略（`cards` 每项同样把策划案放在 `script` 键下，`extra_prompts` 与 `script` 同级）：

```json
{
  "action": "save_cards",
  "batch_id": "batch_xxx",
  "rules_token": "rt_9f2c...",
  "dry_run": true,
  "payload": {
    "cards": [
      {
        "script": {
          "name": "正面轻点头",
          "purpose": "idle",
          "category": "普通待机",
          "emotion": "平静",
          "start": "pose_front_idle",
          "end": "pose_front_idle",
          "allow_speech": true,
          "target_seconds": 4,
          "reason": "适合长时间待机。",
          "group_description": "人物正面坐姿，轻点头一次后回到自然停稳，机位和光线不变。",
          "prompt": "subject_definitions: ...\nintegrated_multimodal_description: ...\noverall_soundscape: ...\nsummary: ..."
        },
        "extra_prompts": ["（可选）第二条变体正文", "（可选）第三条变体正文"]
      }
    ]
  }
}
```

整段写提示词（空提示词或整份重写用这个入口，一次调用原子完成，不要拆成两次行级编辑）：

```json
{
  "action": "save_cards",
  "batch_id": "batch_xxx",
  "rules_token": "rt_9f2c...",
  "dry_run": true,
  "payload": {
    "updates": [
      {
        "card_id": "card_xxx",
        "version": 7,
        "script": { "...": "必须与当前 detail.item.script 完全一致，一个字段都不能改" },
        "prompt_updates": [
          {"id": "prompt-1", "content": "第1行\n第2行\n……\n第10行"}
        ]
      }
    ]
  }
}
```

要点：`cards` 和 `updates` 的策划案都嵌在 `script` 键下，这是最常见的参数错误来源；`version` 取 `list`/`detail` 返回的策略 `version`；`updates` 必须整份覆盖 `script`，只改提示词时 `script` 要与当前完全一致，否则返回 `SCRIPT_CHANGED`；`prompt_updates` 每条仍执行 H3 校验。

**`edit_prompt`**

修改已有提示词时只允许按行局部编辑，**不接受整份 `content` 覆盖**；只有新增提示词（不传 `prompt_id`）才提交完整正文。

公共字段：`prompt_id`（编辑已有必填）、`expected_version`（编辑已有必填）、`expected_prompt_revision`（编辑已有必填）、`operation`（编辑已有必填）、`rules_token`（必填，来自 `skill` 工具，90 分钟有效）。

| `operation` | 作用 | 必填字段 |
| --- | --- | --- |
| `replace_line` | 替换一整行 | `line_no`、`expected_line`、`content`（单行，不含换行） |
| `replace_text` | 替换行内一段文字 | `line_no`、`expected_line`、`old_text`、`new_text`；多处匹配时 `occurrence` |
| `insert_lines` | 在锚点前/后插入若干行 | `anchor_line`（`null` 表示末尾）、`position`（`before`/`after`，默认 `after`）、`expected_anchor`（锚点非 null 时必填）、`lines`（1～20 行，每项单行） |
| `delete_lines` | 删除连续若干行 | `line_no`、`line_count`（默认 1）、`expected_lines`（逐行精确匹配） |

行号口径：把当前提示词正文按 `\n` 切分，行号从 1 开始；空行和末尾空行都计数。`expected_line` / `expected_lines` 必须与当前文本逐字符一致（含空格，不含行尾换行），不一致返回 `LINE_MISMATCH`。

规则：

- 只改目标行或目标区间；其余行必须原样保留，包括空格、标点、空行和换行。不得重新生成整份提示词，不得重新排版、trim 或格式化。
- 修改后总长必须≤20000 字，并通过现有 H3 结构校验；删除必填结构行导致文稿不完整时整次拒绝，返回 `VALIDATION_FAILED`。
- `replace_text` 默认匹配该行唯一一处；有多处时必须指定 `occurrence`（从 1 开始），否则返回 `AMBIGUOUS_MATCH`。
- 每次调用只做一种操作，整次原子；多处非连续修改分多次调用，每次使用最新 `expected_version` 和 `expected_prompt_revision`。
- 成功后递增该提示词修订，首条提示词同步到 `script.prompt`，该策略提示词检查结论置为未检查；返回 `prompt_id`、`revision`、`line_count`、`changed_line_numbers`、`card_version`，不返回整份正文。
- 新增提示词只提交完整 `content`，不带 `operation`，名称自动按“提示词N”生成；改名不在本接口范围。
- `save_cards` 的 `prompt_updates` 用于第三方 agent 整份重写提示词（如重写整条视频文稿），不作为手工局部编辑入口；只改一行或一段必须用 `edit_prompt`。
- 提示词正文为空、只有一行空行，或需要整份重写时，**不要**用“先改第 1 行再插入若干行”分两次调用：直接走 `save_cards` 的 `prompt_updates` 一次原子写入。两次行级编辑中途失败会留下半截正文，不是推荐做法。

行内替换示例（只改第 5 行中的一处文字，其余内容不动）：

```json
{
  "action": "edit_prompt",
  "prompt_id": "prompt-1",
  "expected_version": 12,
  "expected_prompt_revision": 3,
  "rules_token": "rt_9f2c...",
  "operation": "replace_text",
  "line_no": 5,
  "expected_line": "overall_soundscape: 室内环境音，无背景音乐。",
  "old_text": "室内环境音",
  "new_text": "室内轻微环境音",
  "occurrence": 1
}
```

删除整行示例：把 `operation` 改为 `delete_lines`，传 `line_no`、`line_count=1` 和 `expected_lines`；插入则用 `insert_lines`、`anchor_line`、`position`、`expected_anchor`、`lines`。两种操作都不接受整份正文。

**`add_prompt`**

向已有策略一次追加 1～10 条完整提示词，与页面“一个素材挂多条提示词”一致，不修改名称、用途、说明、姿态等公共策划字段。

公共字段：`card_id`、`expected_version`、`rules_token` 必填；`prompts` 为完整正文数组（每条≤20000 字，单次合计≤20000 字）。`dry_run=true` 只校验和预览，不落库。

规则：

- 版本、场景和活动生成锁校验与 `edit_prompt` 一致；已放弃策略、存在在途生成任务时拒绝。
- 每条正文都执行当前 H3 结构校验；整次原子，任一失败全部不写入。
- 追加后策略提示词总数最多 100 条；首条提示词不变，仍同步在 `script.prompt`。
- 成功后提示词检查结论置为未检查，并保存旧版本；返回 `card_id`、新 `version`、`prompt_count` 以及本次新增的 `prompt_id`/`name`/`revision`，不返回整份正文。

```json
{
  "action": "add_prompt",
  "card_id": "c1a2...",
  "expected_version": 7,
  "rules_token": "rt_9f2c...",
  "prompts": ["（第二条完整提示词正文）", "（第三条完整提示词正文）"]
}
```

**`delete_prompt`**

删除已有策略下的一条提示词，用于清理不再需要的动作变体。页面当前没有删除提示词按钮，本动作只在 MCP 提供。

公共字段：`card_id`、`prompt_id`、`expected_version`、`rules_token` 必填；`expected_prompt_revision` 可选，传入时必须与当前提示词修订一致。`dry_run=true` 只校验和预览，不落库。

规则：

- 版本、场景、直播和活动生成锁校验与 `edit_prompt` 一致；已放弃策略、存在在途生成任务时拒绝。
- **该提示词存在关联视频时不允许删除**，返回 `VALIDATION_FAILED`，`issues[0].code=PROMPT_HAS_VIDEO` 并给出关联视频数量；须先在页面删除这些视频后再删提示词。视频归属按 `prompt_version_id` 解析，旧记录缺少该字段时按 `script_revision` 对应的提示词来源判定，已移除的视频不计入。
- 删除后该策略必须至少保留一条提示词；仅剩一条时返回 `VALIDATION_FAILED`，此时应改用 `edit_prompt` 修改正文。
- 成功后保存旧版本，提示词检查结论置为未检查；若删除的是第一条，`script.prompt` 同步为新的第一条正文。
- 返回 `card_id`、新 `version`、`deleted_prompt_id` 和剩余 `prompt_count`，不返回整份正文。

```json
{
  "action": "delete_prompt",
  "card_id": "c1a2...",
  "prompt_id": "prompt-2",
  "expected_version": 7,
  "expected_prompt_revision": 2,
  "rules_token": "rt_9f2c..."
}
```

**`set_state`**

`payload`：`state`（`select`、`confirm`、`waiting`、`discard`、`restore`）。
执行与页面相同的状态流转：`select` 候选/已放弃→已选用，`confirm`→已确认，`waiting`→待生成，`discard`→已废弃，`restore`→草稿。确认和待生成要求完整策划案、合法姿态、H3 通过和当前参考图；放弃保留历史，不删除视频，并取消排队中的生成任务。

**`check_prompt`**

`payload`：`repair`（布尔，默认 false）。
对单条策略全部提示词执行文字一致性检查；`repair=true` 时按检查失败项修复并独立复检。返回 `job_id`，不伪造检查结论；检查结果只代表文字层面，不代表实际视频或音轨已验收。

**`check_prompts`**

`payload`：`items`（1～100 项，每项 `card_id` 和 `version`）。
对选中策略批量检查，跳过已有有效结论；同一批次不能重复选择；已有批量检查在途时返回冲突。返回批量任务编号。

**`generate`**

`payload`：`prompt_id`（可选；不传时使用第一条提示词 `prompts[0]`）、`batch_size`（1～100，默认 2）、`target_count`（1～100，可选）。
把当前策略指定提示词提交到 ComfyUI 生成队列。提交前按现有生产校验逐项检查，任一不通过即拒绝：

- 策略已废弃时不能生成，需先恢复。
- 参考图必须是当前批次快照；批次改过参考姿态后，旧策略需重新保存再生成。
- 动作过程、画面约束、提示词、视频组介绍必须齐全，提示词必须通过当前规则的硬校验。
- `target_seconds` 在本接口必须为 2～7 之间的整数秒；超过 7 秒、小于 2 秒或带小数一律直接拒绝并返回 `issues`（`DURATION_EXCEEDED`），不截断、不自动取整。该限制由 MCP 层执行，底层生成校验仍为 2～30 整数秒。
- 同一提示词已在生成队列中时拒绝，队列已满（100 条）时拒绝。
- 需要 `idempotency_key`；返回任务编号，不等待完成，不声称视频已生成。

不要求策略先处于“已确认”或“待生成”状态；状态只影响页面按钮，接口以生产校验为准。若希望页面展示一致，仍建议先 `set_state confirm`。

#### 6.3.4 写入返回

- 新建/修改批次：返回最新批次对象和 `version`。
- `check_prompt`、`check_prompts`、`generate`：返回 `job_id` 和初始状态。
- `save_cards`：返回 `cards_created`、`cards_updated`、`cards_deleted`（编号和最新版本）及批次版本；新建策略附带首条提示词编号。
- `edit_prompt`：编辑已有提示词时返回 `prompt_id`、`revision`、`line_count`、`changed_line_numbers`、`card_version`，不返回整份正文；新增提示词时额外返回新提示词编号。
- `delete_prompt`：返回 `card_id`、新 `version`、`deleted_prompt_id` 和剩余 `prompt_count`。
- `set_state`：返回最新策略对象和版本。

#### 6.3.5 写入能力清单

| 对象/能力 | 可写内容 | 入口 |
| --- | --- | --- |
| 批次 | 标题、需求、参考姿态、逐姿态补充说明、用途、候选上限、时长区间、动作幅度、外部工具备注 | `create_batch`、`update_batch` |
| 批次级姿态说明 | `pose_notes`：按姿态编号覆盖说明，每项≤1000 字；进入批次上下文和策略参考快照 | `create_batch`、`update_batch` |
| 策略公共字段 | 名称、用途、分类、情绪、首尾姿态、允许说话、目标时长、推荐理由、指定组、动作过程、画面约束、首条提示词、视频组介绍、可反向元数据、原声元数据 | `save_cards` |
| 提示词 | 新增全文（支持一次追加多条）；已有提示词按行替换、行内替换、插入、删除；删除无关联视频的提示词 | `add_prompt`；`edit_prompt`；`delete_prompt`；`save_cards` 的 `new_prompts` / `prompt_updates` 用于第三方 agent 整份重写 |
| 策略状态 | 选用、确认、待生成、放弃、恢复 | `set_state`、`save_cards.deletes` |
| 检查 | 单策略检查/修复、批量检查 | `check_prompt`、`check_prompts` |
| 生成 | 提交生成次数/目标数量 | `generate` |
| 视频素材/视频组/成品关联 | 只读查询 | `query_materials`；不写入 |

以下字段和对象**不可直接写入**，只能由对应业务流程产生：

- 姿态自身的名称、说明、参考图及场景归属：由素材管理维护，MCP 只能读取和写批次级 `pose_notes`。
- `script_revision`、`version`、`created_at`、`updated_at`、`simulation`、`references` 快照、`prompt_check` 结论、`prompt_format`、`confirmed_revision`、`import_group_id`、`reverse_group_id`、成品关联审核状态、视频媒体状态和启用状态。
- 批次 `working`/`open` 状态由页面对话任务自动维护；MCP 不发起对话，因此通过 MCP 新建的批次保持 `open`，不会进入 `working`。策略 `review`/`imported` 由页面素材库上传和成品采用自动维护，不能通过 `set_state` 直接设置。
- 视频素材、视频组、成品关联、导入批次及其审核/采用/启用状态不可写。
- 视频文件的物理删除、策略物理删除、提示词改名不在现有素材策划接口中，MCP 不提供；提示词删除只提供 `delete_prompt`（仅限无关联视频且至少保留一条），页面暂无对应按钮。

#### 6.3.6 写入共性约束

- 写入时若正在直播返回 `SYSTEM_LOCKED`；批次正在策划返回 `BATCH_BUSY`；策略有在途生成任务返回 `JOB_CONFLICT`。
- 所有写动作都必须带审计：动作、人物、场景、批次、策略、提示词、结果、错误码、耗时；不记录完整提示词正文和视频路径。
- 写入不自动触发模型重试、不自动生成视频、不自动启用素材、不自动修改其他批次或其他场景。
- MCP 不提供物理删除策略或视频；`deletes` 和 `discard` 都是放弃并保留历史。
- 当前系统没有单独的“提示词改名”“策略物理删除”“批次删除”接口，MCP 不新建绕过现有业务的能力；提示词删除按用户授权新增 `delete_prompt`，只删无关联视频的提示词且至少保留一条，页面暂未开放。
- 生成队列的暂停/恢复、删除任务、修改任务次数、顺序调整属于生产队列管理，确定不开放给第三方 agent，也不在本需求的三个工具内，只保留页面操作。

## 7 关联关系口径

### 7.1 策略到视频的关联

`planning_links` 从成品关联记录得出，不通过名称、时间或文件名猜测。每条至少包含 `card_id`、`batch_id`、`prompt_id`、`prompt_revision`、`script_revision`、`review_status`、`is_current_script_revision`、`is_current_prompt_version`、`linked_at`。

同一视频若来自手动上传或尚未回收，`planning_links` 为空。旧版成品仍保留关联，但 `is_current_*` 为 false，不能表示当前策略已有完成品。

### 7.2 策略到视频组的关联

策略的组关系同时来自策略记录的正向组、反向组和公共字段中的组编号，并从组侧通过成员和成品关联反查。返回时必须标出 `role`：`primary` 正向组、`reverse` 反向组、`script` 公共字段引用组、`manual` 仅由成员关联推导的关系。

组侧 `planning_refs` 给出策略编号、批次、当前剧本修订、当前版本成品数和历史成品数；不得把组名、说明或成员数量相同就判定为同一策略。

### 7.3 视频组到视频的关联

组详情中的成员排除已移除成员；失败成员仍可出现在详情并明确 `status=failed`，但不计入 `has_video=true`。组被编辑后，成员共享字段以组当前值为准；策略历史关联不因组资料变化而改写。

## 8 运行约束与审计

- 本版本不做鉴权，接入固定为 stdio 本机子进程且不监听端口，任何能启动该进程的调用方都拥有本接口的查询和策划写入能力；交付和部署说明必须明确该风险，并说明不得额外包装成网络服务对外暴露。
- 审计至少记录：调用时间、客户端自报标识（如有）、工具、动作、人物/场景、批次/策略、筛选条件摘要、结果数量、响应字节数、耗时、错误码。审计不记录完整提示词正文、视频路径、密钥或完整返回体。
- 审计留存 30 天，到期清理；清理只删除审计记录，不影响业务数据。不做长期归档，也不提供审计导出。
- 工具结果不得包含绝对路径、对象存储 key、数据库连接串、模型密钥、系统提示词全文、密码或环境变量值；本接口不接收视频文件，因此不存在上传路径回显。
- 本机调用为主，不设拒绝式限流。每分钟 600 次工具调用以内直接执行；超出该软阈值的请求按到达顺序排队等待，不返回限流错误、不丢弃请求。批量动作仍按每 20 项折算 1 次额度计算排队位置，避免大批量长期占位。排队不改变写入的原子性和锁顺序；客户端等待超时由其自行控制，服务端不因此判定业务失败。审计记录排队时长。
- 写入按现有全局锁和批次锁执行；读取不持有写锁，不阻塞策划、生成或播放。
- 控制服务不可用时返回 `BACKEND_UNAVAILABLE`，不返回缓存旧结果冒充当前数据。
- 模拟模式仍可读写模拟批次和策略，但必须返回 `simulation=true`；生成按现有模拟边界处理，不得把模拟结果说成真实视频。

## 9 验收

本轮只验收需求设计，不验收实现。授权开发后至少覆盖：

1. 标准 MCP 客户端以 stdio 子进程启动服务后能发现且只发现三个工具：`skill`、`query_materials`、`write_materials`；本机无鉴权即可调用技能读取、查询和写入；服务不监听任何网络端口，本机其他进程无法通过端口直接调用。
2. `query_materials` 的 `scopes`、`context` 正确隔离人物/场景；上下文含人设、场景、姿态完整说明、补充说明和库存摘要。
3. 批次、策略、历史版本、视频组、视频素材、生成任务列表分别按编号、姿态、分类、关键词、状态、用途、情绪、时间、关联条件筛选；默认字段符合“名称、介绍、基本参数”，姿态含说明预览。
4. 策略详情读取完整策划案全部字段、姿态完整说明及来源、指定提示词正文、检查结论、组和成品关联；超过 8 条或 128KiB 时按编号缩小且不截断。
5. 历史版本列表和详情读取旧剧本、旧提示词和旧参考姿态，不伪造成当前版本。
6. 视频组/素材详情读取成员、策略关联、当前/旧版本判断、媒体/口型/检查/启用/原声/反向状态；不返回路径和媒体字节。
7. `create_batch` / `update_batch` 遵守当前场景、brief 限制、姿态补充说明和版本冲突；时长超过 7 秒由 MCP 层直接报错，不截断，且不影响页面既有行为。
8. 本接口不发起系统策划模型对话、不写批次消息；`create_batch` 新建批次保持 `open`，批次详情消息只读；第三方 agent 读取 `context`、批次和策略后，用 `save_cards` 独立完成从需求到策略的产出。
9. `save_cards` 能新建、修改、放弃策略及新增/修改提示词；任一非法项整次回滚；份额、姿态、组兼容、可反向、原声和版本校验与页面一致；时长除本接口 7 秒上限外与页面一致。`add_prompt` 一次向同一策略追加 1～10 条完整提示词，H3、100 条上限、版本、场景和在途生成校验与新增提示词一致，成功后首条提示词不变。
10. `edit_prompt` 的行级替换、行内替换、插入、删除均只改目标行，其他行逐字符保留；行号或期望文本过期返回 `LINE_MISMATCH`，多处匹配返回 `AMBIGUOUS_MATCH`，H3 不完整返回 `VALIDATION_FAILED`；成功后检查结论失效并同步首条提示词。`set_state`、`check_prompt`、`check_prompts` 与页面行为一致；检查结果不冒充实际视频通过。
11. `query_materials` 不提供导出，页面导出不受影响；`generate` 只返回生成任务，不冒充已生成视频，也不新建视频素材。
12. 跨人物、跨场景、非当前场景写入、直播锁定、批次忙碌、生成在途、未知编号、已移除对象均返回明确错误，不混合写入。
13. 每次读取前后核对数据库无意外新增或修改；旧策略读取不生成提示词记录或修订。
14. 审计记录完整且不含正文、路径、密钥，留存 30 天后可清理；模拟模式标记正确；超过每分钟 600 次时请求排队而不报错；控制服务不可用和超大结果返回对应错误码。
15. 所有写动作的 `dry_run` 都不产生任何数据变化、版本递增、任务或模型调用；返回校验结果和可用的差异预览。
16. `VALIDATION_FAILED` 返回可定位的 `issues`，包含字段或行路径；`LINE_MISMATCH` 和 `AMBIGUOUS_MATCH` 返回行号及期望/实际信息。
17. `skill` 工具分两级：不传 `skill_id` 返回总体说明和全部技能目录，不含具体正文、不签发 token；传 `skill_id` 返回该技能 `SKILL.md` 主体与全部子文件正文、`rules_version`、`rules_digest`、`rules_token`、`expires_at` 及 `planning_rules` 的硬校验清单，连续读取会得到不同 token，同一 token 在 90 分钟内可重复使用。
18. 未读技能直接写提示词返回 `RULES_NOT_READ` 并提示先调用 `skill` 工具获取清单、再传 `skill_id` 读取详情；token 超过 90 分钟、不属于 `planning_rules`、或技能更新后返回 `RULES_TOKEN_EXPIRED` / `RULES_OUTDATED`；两者都不落库、不进入业务校验，`dry_run` 同样拦截；不涉及提示词正文的写入不受影响。
19. 请求体超过 256KiB 或单次提示词合计超过 20000 字返回 `PAYLOAD_TOO_LARGE`，拆分后可正常写入。
20. `delete_prompt` 只删除没有关联视频的提示词：关联视频按 `prompt_version_id` 及旧记录的 `script_revision` 来源解析，存在未移除视频时返回 `VALIDATION_FAILED` 和 `PROMPT_HAS_VIDEO`；删除最后一条提示词被拒绝；成功时保留其余提示词、重置检查结论、保存旧版本，删除首条时同步 `script.prompt`；`dry_run` 不落库；版本冲突和缺 `rules_token` 的拦截与 `edit_prompt` 一致。

## 10 已确认事项

本节记录 2026-10-29 讨论确认的结论，本文不再保留待确认项。

1. **传输方式**：仅 stdio 本机子进程，不提供 HTTP/SSE，不监听任何端口。多人使用的具体形态不再考虑，也不在本文预留网络传输或多人设计。
2. **鉴权**：维持完全不实现，与仅 stdio 的接入方式配套；交付说明须标注“仅限本机可信环境”。
3. **ComfyUI 队列管理**（暂停/恢复、删除任务、改次数、调整顺序）：确定不开放给第三方 agent，仍只在页面操作；MCP 仅保留 `generate` 提交，也不作为后续候选。
4. **审计**：审计留存 30 天，到期清理，不做长期归档，也不提供审计导出；限流口径见第 9 条。
5. **策略列表已废弃口径**：`include_discarded` 默认 false，与“跨批次目录只含未废弃策略”一致，需要时显式传 true。
6. **`context` 的参数归属**：`context` 与 `detail` 共用 `detail_options`，本版本 `context` 只使用 `include_inventory`。
7. **不发起系统策划模型对话**：原 `send_turn` 动作取消，写入动作由 9 个减为 8 个。策划由第三方 agent 自行完成，本接口只读上下文、写回结果，不调用系统策划模型，也不写批次对话消息；相应不再有策划任务的并发与排队约束。
8. **两级技能读取（skill）**：`skill` 工具不传 `skill_id` 时返回 `backend/skills/README.md` 总体说明和全部技能目录名；传 `skill_id` 时返回该技能 `SKILL.md` 主体及全部子文件正文、`rules_version`、`rules_digest` 和 `planning_rules` 程序硬校验清单，并签发 **90 分钟有效的 `rules_token`**。技能正文从 `backend/skills` 读取，不再从 `doc/公共/提示词规范` 读取，后续可在同一目录新增其他技能。写提示词正文的动作必须带 `planning_rules` 的 token：未带返回 `RULES_NOT_READ` 并提示先读技能清单；token 过期、不属于该技能或规则已更新返回 `RULES_TOKEN_EXPIRED` / `RULES_OUTDATED`。这是带时效的读取凭证，不能证明调用方逐字读过正文，但能保证写之前最近一次读取有效。
9. **限流改为排队**：从 60 次/分拒绝改为 600 次/分软阈值，超出按到达顺序排队，不返回 `RATE_LIMITED`，客户端自行控制等待超时。
10. **单次提交量限制**：请求体 ≤256KiB，单次提交的提示词正文合计 ≤20000 字，超出返回 `PAYLOAD_TOO_LARGE`；公共字段不计入该额度。避免一次传入十几份长文稿导致超时和回滚。
11. **`generate` 前置条件按实际实现写明**：策略未废弃、参考图为当前快照、四项内容齐全、硬校验通过、时长 2～7 整数秒、同一提示词不在队列、队列未满 100；不要求先“已确认”。
12. **时长上限 7 秒仅在 MCP 层校验**：本接口对批次时长区间、`script.target_seconds` 和生成时长限制为 0.2～7 秒（生成 2～7 整数秒），超过直接报错。不改后端 `Brief`/`Script` 模型和生成校验，页面行为保持原样（0.2～60、生成 2～30）；本项不写回业务全局规则。
13. **保留检查修复**：`check_prompt` 的 `repair=true` 继续可用，修复阶段调用系统内检查修复能力。该能力属于检查流程，不属于被取消的策划对话，不视为恢复 `send_turn`。

## 11 实现状态（2026-11-01）

| 组成 | 位置 | 说明 |
| --- | --- | --- |
| 业务实现 | `backend/mcp_api.py` | `/api/mcp/query`、`/api/mcp/write` 两个路由；规则凭证、查询、写入、行级编辑、提示词删除和试运行 |
| 技能库 | `backend/skills/` | `README.md` 总体说明；`planning_rules/SKILL.md` 与 `template.md` 为当前技能主体和子文件 |
| 技能扫描 | `backend/skill_library.py` | 技能清单、路径校验、全部文本文件读取、正文拼接和摘要 |
| stdio 桥 | `backend/mcp_stdio.py` | `python -m backend.mcp_stdio`，JSON-RPC、工具清单、令牌获取和转发；不监听端口 |
| 路由注册 | `backend/main.py` | `create_mcp_router(service, planning, comfy_queue)` |
| 回归测试 | `tests/test_mcp_api.py` | 两级技能读取、失败路径及写入凭证；MCP 与策划相关回归 103 项通过 |

已实现：三个工具、`skill` 清单/详情两级读取、查询与写入全部动作（含 `delete_prompt` 删除无关联视频的提示词）、`rules_token` 90 分钟凭证、`dry_run`、版本冲突、结构化错误、接口层 7 秒限制、单次提示词合计 20000 字、审计日志。

尚未实现或未验证：

- 600 次/分软阈值目前不做强制排队计数，服务端按调用顺序直接处理；真实高频排队行为未压测。
- 审计当前写入控制服务运行日志，30 天清理依赖既有日志保留策略，未单独实现审计表。
- 真实 MCP 客户端（Claude Desktop 等）会话、真实 ComfyUI 生成回读、真实模型检查与修复未验收。
- 视频组详情中的 `planning_refs` 复用库存摘要，字段少于第 6.3.3 节理想口径，属于实现简化，待后续对齐。
