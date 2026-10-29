# backend/mcp_api.py

## 路径与职责

素材策划 MCP 接口的业务实现，挂在控制服务的 `/api/mcp/query` 和 `/api/mcp/write` 两个 POST 路由下，供 `backend/mcp_stdio.py` 转发调用。只做本机内部接入，不监听端口、不做鉴权，不返回视频、图片、路径或系统提示词。

对应需求：[素材策划MCP接口需求](../../版本/v0.5/业务需求/素材策划MCP接口需求.md)（修订 16）。

## 主要入口

- `create_mcp_router(service, planning, queue)`：构建 FastAPI `APIRouter`，由 `backend/main.py` 注册。
- `POST /api/mcp/query`：`scopes`、`context`、`list`、`detail`、`job`、`skill` 六个动作。
- `POST /api/mcp/write`：`create_batch`、`update_batch`、`save_cards`、`edit_prompt`、`set_state`、`check_prompt`、`check_prompts`、`generate` 八个动作。

成功返回统一外壳：`tool`、`action`、`resource`、`generated_at`、`simulation` 加业务字段。失败返回 `{"isError": true, "error": {code, message, retryable, issues?}}`，HTTP 状态仍为 200，由 MCP 客户端按 `isError` 判断。

## 规则凭证

- `action=skill` 读取 `doc/公共/提示词规范/直播素材首尾帧策划技能.md` 与模板正文，返回 `content`、`rules_version`（当前策划系统提示词版本）、`rules_digest`（正文 SHA256）、硬校验清单 `checks` 和限制 `limits`。
- 同时签发 `rules_token`，有效期 `RULES_TTL_SECONDS = 1200`（20 分钟），凭证保存在进程内字典，进程重启即失效；规则正文摘要或版本变化时旧凭证立即失效。
- 只有 `save_cards`（提示词内容有变化）和 `edit_prompt` 调用 `require_rules_token`，其余动作不校验。缺少返回 `RULES_NOT_READ`，过期或规则更新返回 `RULES_TOKEN_EXPIRED` / `RULES_OUTDATED`。

## 关键处理

- 人物/场景：除 `scopes`、`skill` 外必须提供 `avatar_id`；省略 `scene_id` 使用当前场景，响应回显实际场景。
- 列表统一 `page` / `page_size`，最大 50；摘要只给名称、介绍和基本参数。
- 详情：批次含卡片摘要与可选消息；策略含完整 `script`、提示词正文（一次最多 8 条）、参考姿态和成品关联；历史版本、视频组、视频素材、生成任务各自返回口径字段。
- `save_cards`：`prepare_save` 统一校验候选上限、总量 100、单次 10 条、姿态/用途/时长、H3、组兼容和版本，再在锁内落库；`dry_run` 与正式写入使用同一份校验。`touches_prompt` 只在提示词正文真的变化时要求规则凭证，仅改公共字段并原样回传提示词不要求。
- `edit_prompt`：只支持 `replace_line`、`replace_text`、`insert_lines`、`delete_lines`，服务端基于当前正文计算新正文，再调用现有 `planning_variants.edit` 递增修订；行号或期望文本不一致返回 `LINE_MISMATCH`，行内多处匹配未指定 `occurrence` 返回 `AMBIGUOUS_MATCH`。
- 素材策划时长在 MCP 层额外收紧为 0.2～7 秒、生成 2～7 整数秒，超过返回 `DURATION_EXCEEDED`；不改后端 `Brief`/`Script` 模型（仍为 0.2～60）和页面行为。
- 单次请求的提示词正文合计上限 20000 字，超过返回 `PAYLOAD_TOO_LARGE`；整体请求体上限由控制服务按 256KiB 约束。
- `generate` 复用 `comfy_queue.enqueue` 的幂等与生产校验，只返回任务号，不声称视频已生成。

## 依赖与约束

- 依赖 `backend.planning`、`backend.planning_variants`、`backend.h3_validation`、`backend.comfy_queue`、`backend.prompts` 和 `service.db`。
- 写入遵守现有全局锁、直播锁定、批次忙碌、在途生成任务和版本冲突规则，失败整次回滚。
- 审计只通过 `LOG.info` 记录动作、参数键名、结果条数、耗时和错误码，不记录提示词正文、路径或凭证。

## 验证

- `tests/test_mcp_api.py` 覆盖规则凭证、批次时长上限、无凭证拒绝、新建策略、列表与详情、试运行不落库、行级替换与两类行错误、状态确认和未知编号。
- 已跑：`tests/test_mcp_api.py` 10 项通过；`tests/test_planning.py`、`tests/test_planning_variants.py`、`tests/test_planning_turns.py` 60 项通过。

## 尚未验证

- 真实 MCP 客户端（Claude Desktop 等）经 stdio 的完整会话；当前只测了协议方法与工具清单。
- `generate` 在真实 ComfyUI 环境下的排队与回读。
- `check_prompt` / `check_prompts` 依赖系统内模型；模拟模式外未接真实供应商验收。
