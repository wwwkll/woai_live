# mcp_stdio.py - 提供MCP stdio桥，转发策划查询写入并回传结果

## 路径与职责

素材策划 MCP 的 stdio 桥。作为第三方 agent 启动的子进程，只负责 MCP JSON-RPC 协议、工具清单和 HTTP 转发；不监听端口、不读写数据库，业务规则全部在 `backend/mcp_api.py`。

对应需求：[素材策划MCP接口需求](../../版本/v0.5/业务需求/素材策划MCP接口需求.md)（修订 20）。

## 启动方式

```
python -m backend.mcp_stdio [--config 配置路径]
```

由 MCP 客户端把它作为 stdio 服务器拉起；进程随客户端退出而结束。

## 主要结构

- `SKILL_SCHEMA` / `QUERY_SCHEMA` / `WRITE_SCHEMA`：三个工具的输入 JSON Schema，`additionalProperties=false`；`skill` 只有可选 `skill_id`。`QUERY_SCHEMA` 的 `action` 包含 `grep`，并声明 `keywords`/`q`、`mode`、`regex`、`case_sensitive`、`context_lines`、`resources`、`limit`/`offset` 及人物/场景/批次/策略精确筛选。`WRITE_SCHEMA` 的 `action` 包含 `add_prompt` 和 `delete_prompt`，并声明最多 10 条的 `prompts` 字符串数组用于追加多提示词；删除提示词复用 `card_id`、`prompt_id`、`expected_version` 等已有字段。
- `TOOLS`：固定三个工具，`skill`（`readOnlyHint=true`）、`query_materials`（`readOnlyHint=true`）与 `write_materials`（`readOnlyHint=false`）。
- `Bridge`：按配置拼出 `http://127.0.0.1:<port>`，先用 `GET /api/bootstrap` 取本地控制令牌，再带 `x-control-token` 按工具名分别调 `/api/mcp/skill`、`/api/mcp/query` 或 `/api/mcp/write`。
- `handle(bridge, message)`：处理 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`；未知方法返回 JSON-RPC `-32601`。
- `main()`：逐行读取 stdin 的 JSON-RPC，结果写回 stdout，每行一个 JSON 对象。所有工具调用统一进入 8 路并发池执行，桥内不再按读/写串行；需要串行的事项由业务层队列控制，stdout 整行加锁写出。这样一次长时间写入或外部等待不会阻塞后续查询。

## 输入输出

- 输入：JSON-RPC 2.0 单行消息。
- 输出：`tools/call` 的结果放在 `content[0].text`，内容是业务 JSON；业务错误保留 `isError` 字段，便于客户端识别。
- 控制服务不可用或超时时返回 `BACKEND_UNAVAILABLE`，不返回缓存结果；403 会刷新一次控制令牌后重试一次。

## 约束

- 不提供鉴权、不监听端口，只作为本机 stdio 子进程运行。
- 不在桥内做业务校验、不落库、不记录提示词正文。
- 工具入参字段与需求文档一致，新增动作需要同步修改 Schema 和 `mcp_api.py`。

## 2026-11-12 增量（凭证有效期 90 分钟）

`skill` 详情签发的 `rules_token` 有效期由 20 分钟改为 90 分钟；`SKILL_SCHEMA` 与 `skill` 工具说明同步改为“90 分钟”。后端常量 `RULES_TTL_SECONDS` 同步改为 5400。工具数量、schema 字段、转发路径和 stdio 行为不变。

## 2026-11-14 增量（全并发）

原实现按读 4、写 1 分池，长时间写入仍会占满写线程、拖慢后续查询；现改为所有工具调用统一进入 8 路并发池，桥内不排队。业务层需要串行的事项（同一素材、同一批次）仍由后端控制。协议、工具清单、转发路径和错误返回不变。

## 验证

- `tests/test_mcp_api.py::test_stdio_protocol_exposes_three_tools` 验证 `initialize`、`tools/list` 只暴露三个工具，以及未知方法返回 `-32601`。
- `tests/test_mcp_api.py::test_skill_tool_catalog_and_detail` 覆盖经控制服务的两级技能读取；stdio 桥本身只透传参数。

## 尚未验证

- 与真实 MCP 客户端（Claude Desktop 等）的完整握手和长会话。
- 控制服务重启后令牌刷新和大响应分行的边界情况。

## 2026-11-23 增量（中文编码兼容）

- `main()` 入口最早处把输入输出固定成 UTF-8，不跟随窗口代码页；协议仍为 UTF-8 JSON。
