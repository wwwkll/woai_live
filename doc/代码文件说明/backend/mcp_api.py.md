# mcp_api.py - 实现素材策划MCP技能、查询、写入接口与规则凭证校验

## 路径与职责

素材策划 MCP 接口的业务实现，挂在控制服务的 `/api/mcp/skill`、`/api/mcp/query` 和 `/api/mcp/write` 三个 POST 路由下，供 `backend/mcp_stdio.py` 转发调用。只做本机内部接入，不监听端口、不做鉴权，不返回视频、图片、路径或系统提示词。

对应需求：[素材策划MCP接口需求](../../版本/v0.5/业务需求/素材策划MCP接口需求.md)（修订 21）。

## 主要入口

- `create_mcp_router(service, planning, queue)`：构建 FastAPI `APIRouter`，由 `backend/main.py` 注册。
- `POST /api/mcp/skill`：独立技能读取工具，对应 MCP 工具 `skill`；不传 `skill_id` 返回清单，传 `skill_id` 返回详情和凭证。
- `POST /api/mcp/query`：`scopes`、`context`、`list`、`detail`、`job`、`grep` 六个动作。
- `POST /api/mcp/write`：`create_batch`、`update_batch`、`save_cards`、`edit_prompt`、`add_prompt`、`delete_prompt`、`set_state`、`check_prompt`、`check_prompts`、`generate` 十个动作。

成功返回统一外壳：`tool`、`action`、`resource`、`generated_at`、`simulation` 加业务字段。失败返回 `{"isError": true, "error": {code, message, retryable, issues?}}`，HTTP 状态仍为 200，由 MCP 客户端按 `isError` 判断。

## 规则凭证

- `skill` 是独立工具，不是 `query_materials` 的动作。不传 `skill_id` 时由 `backend.skill_library.catalog()` 返回 `backend/skills/README.md` 总体说明、全部可读取技能目录名及每个技能的文件清单，不签发凭证。
- 传 `skill_id` 时由 `backend.skill_library.detail()` 读取该目录的 `SKILL.md` 主体与全部文本子文件，返回 `files`（逐文件 `name`/`bytes`/`content`/`main`）、汇总 `content`、`rules_digest`（正文 SHA256）和 `updated_at`；`planning_rules` 另返回硬校验清单 `checks` 与限制 `limits`。
- 仅技能详情签发 `rules_token`，有效期 `RULES_TTL_SECONDS = 5400`（90 分钟），凭证保存 `skill_id`、版本和摘要于进程内字典，进程重启即失效；对应技能正文或版本变化时旧凭证立即失效。
- 只有 `save_cards`（提示词内容有变化）、`edit_prompt`、`add_prompt` 和 `delete_prompt` 调用 `require_rules_token`，且凭证必须属于 `planning_rules`；其余动作不校验。缺少返回 `RULES_NOT_READ`，过期或规则更新返回 `RULES_TOKEN_EXPIRED` / `RULES_OUTDATED`。

## 关键处理

- 人物/场景：`query_materials` 除 `scopes` 和 `grep` 外必须提供 `avatar_id`；省略 `scene_id` 使用当前场景，响应回显实际场景。
- `grep`：按行搜索直播侧正文，返回命中行号和原文；支持 `keywords`/`q`、`mode=all|any`、`regex`、`case_sensitive`、`context_lines`、`limit`/`offset`，并可用 `avatar_id`、`scene_id`、`batch_id`、`card_id`、`prompt_id`、`status`、`type`、`purpose`、`emotion`、`category` 和 `resources` 混用筛选。资源包括人物人设、场景、批次要求、策略脚本字段、当前提示词正文、历史版本提示词、素材说明、姿态说明、视频组说明和技能规则文件；不返回未命中行。
- 列表统一 `page` / `page_size`，最大 50；摘要只给名称、介绍和基本参数。
- 详情：批次含卡片摘要与可选消息；策略含完整 `script`、提示词正文（一次最多 8 条）、参考姿态和成品关联；历史版本、视频组、视频素材、生成任务各自返回口径字段。
- `save_cards`：`prepare_save` 统一校验候选上限、总量 100、单次 10 条、姿态/用途/时长、H3、组兼容和版本，再在锁内落库；`dry_run` 与正式写入使用同一份校验。`touches_prompt` 只在提示词正文真的变化时要求规则凭证，仅改公共字段并原样回传提示词不要求。
- `edit_prompt`：只支持 `replace_line`、`replace_text`、`insert_lines`、`delete_lines`，服务端基于当前正文计算新正文，再调用现有 `planning_variants.edit` 递增修订；行号或期望文本不一致返回 `LINE_MISMATCH`，行内多处匹配未指定 `occurrence` 返回 `AMBIGUOUS_MATCH`。不传 `prompt_id` 且提交完整 `content` 时新增一条提示词。
- `add_prompt`：向已有策略一次追加 1～10 条完整提示词，复用 `planning.apply_prompt_updates` 的 H3 校验、100 条上限和旧版本保存；校验版本、场景与活动生成锁，`dry_run` 不落库，成功返回新增提示词编号和策略新版本。
- `delete_prompt`：删除指定提示词，先经 `planning_variants.linked_videos` 按生产同一解析规则统计未移除的关联视频，存在视频时返回 `VALIDATION_FAILED` 与 `PROMPT_HAS_VIDEO`；仅剩一条时同样拒绝。校验通过后调用 `planning_variants.remove`，保存旧版本、重置检查结论并同步首条提示词。`dry_run` 只校验不落库。
- 素材策划时长在 MCP 层额外收紧为 0.2～7 秒、生成 2～7 整数秒，超过返回 `DURATION_EXCEEDED`；不改后端 `Brief`/`Script` 模型（仍为 0.2～60）和页面行为。
- 单次请求的提示词正文合计上限 20000 字，超过返回 `PAYLOAD_TOO_LARGE`；整体请求体上限由控制服务按 256KiB 约束。
- `generate` 复用 `comfy_queue.enqueue` 的幂等与生产校验，只返回任务号，不声称视频已生成。

## 依赖与约束

- 依赖 `backend.skill_library`、`backend.planning`、`backend.planning_variants`、`backend.h3_validation`、`backend.comfy_queue`、`backend.prompts` 和 `service.db`。技能正文改为从 `backend/skills` 运行时读取，不再从 `doc/公共/提示词规范` 读取。
- 写入遵守现有全局锁、直播锁定、批次忙碌、在途生成任务和版本冲突规则，失败整次回滚。
- 审计只通过 `LOG.info` 记录动作、参数键名、结果条数、耗时和错误码，不记录提示词正文、路径或凭证。

## 验证

- `tests/test_mcp_api.py` 覆盖独立 `skill` 工具、清单与详情两级读取、非法 `skill_id`、规则凭证、批次时长上限、无凭证拒绝、新建策略、列表与详情、试运行不落库、行级替换与两类行错误、追加多条提示词、删除提示词（缺凭证、试运行、有视频拦截、最后一条拦截）、状态确认和未知编号；`tests/test_mcp_grep.py` 覆盖直播人设和提示词按行搜索、资源与人物/策略筛选。
- 已跑：`tests/test_mcp_api.py`、`tests/test_planning.py`、`tests/test_prompts.py`、`tests/test_planning_scene_h3.py`、`tests/test_planning_variants.py`、`tests/test_planning_turns.py` 共 103 项通过；全量回归另有 1 项与本改动无关的 ComfyUI OOM 事件断言失败。

## 尚未验证

- 真实 MCP 客户端（Claude Desktop 等）经 stdio 的完整会话；当前只测了协议方法与工具清单。
- `generate` 在真实 ComfyUI 环境下的排队与回读。
- `check_prompt` / `check_prompts` 依赖系统内模型；模拟模式外未接真实供应商验收。
