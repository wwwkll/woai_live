# mcp_stdio.py - 把短剧 MCP 工具调用桥接到本机控制服务

代码路径：`backend/drama/mcp_stdio.py`。
适用业务版本：v1.1。
状态：已实现（stdio 桥）。

## 职责与需求依据

标准 MCP stdio 服务，把 `skill`、`query_drama`、`write_drama` 三个工具调用转发到本机控制服务的 `/api/drama-mcp`。只负责 JSON-RPC、工具描述和传输，不实现业务。

依据：[v1.1 MCP 接口规划](../../../版本/v1.1/技术方案/MCP接口规划.md)。

## 入口与输入输出

启动：

```text
python -m backend.drama.mcp_stdio [--config 配置路径]
```

支持 MCP 方法：

- `initialize`
- `tools/list`
- `tools/call`
- `ping`
- `notifications/initialized`、`notifications/cancelled`

工具调用通过 `POST /api/drama-mcp/skill|query|write` 完成；控制服务未运行时返回 `BACKEND_UNAVAILABLE`。

## 处理流程与依赖

- 从 `/api/bootstrap` 获取本机控制令牌，遇到 403 时刷新一次。
- 使用 `httpx.Client` 访问本机控制服务，不监听端口。
- 工具结果以文本 JSON 放入 `content`，`isError` 与业务结果一致。
- 工具 schema 声明查询和写入动作、资源、版本、行级编辑字段、提示词槽位与版本、软删除开关、技能凭证和逐条规则凭证。`query_drama` 的 `action=grep` 支持 `keywords`/`q`、`mode`、`regex`、`case_sensitive`、`context_lines`、`resources`、`limit`/`offset` 和标题/正文筛选；查询资源包含文档历史版本、提示词历史版本、知识条目历史版本、参考来源、参考总结、单任务和剪辑映射，不再声明没有数据模型的工作流与工作流版本。`write_drama` 声明生成、导出、参考抓取、参考总结、提示词槽位/版本/删除、分镜段删除、知识条目保存/恢复/删除、工作流档案、运行模式和 `upload_document`（配合 `file_path` 读取本机 `.md`），并声明写剧本、转分镜、写提示词所需的 `rule_tokens`；批量生成和批量二采按确认不写进工具描述。工具描述说明读取普通规则详情会返回 `rule_token`，文档写操作只回成功摘要，整篇上传只支持 `.md`、限制 200KB / 50000 字并自动识别 UTF-8/GB18030。

## 约束、异常与日志

- 不缓存旧结果。
- 不返回控制令牌、绝对路径或堆栈。
- 控制服务不可用时返回可重试错误。
- 未识别的工具或 MCP 方法返回协议错误。

## 验证与限制

与 `tests/test_drama_mcp.py` 共用同一套业务接口；`test_tool_schema_matches_dispatch` 检查 schema 与处理分支一致，`test_drama_api_full.py` 逐个调用全部 MCP 路由。stdio 协议本身尚未做真实 MCP 客户端联调。

当前仍声明但未实现的动作只剩 `replace_timeline_clip` 等外部剪辑动作；调用会返回 `NOT_IMPLEMENTED` 或明确业务错误。
