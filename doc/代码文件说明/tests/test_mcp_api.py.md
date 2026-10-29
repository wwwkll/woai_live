# tests/test_mcp_api.py

## 路径与职责

素材策划 MCP 接口的后端回归测试，覆盖规则凭证、查询、写入、行级编辑、试运行和 stdio 协议。使用 `test_core.py` 的隔离客户端与种子数据，不依赖真实数据库、模型或 ComfyUI。

对应需求：[素材策划MCP接口需求](../../版本/v0.5/业务需求/素材策划MCP接口需求.md)（修订 16）。

## 主要用例

- `test_skill_returns_rules_and_token`：skill 返回规则正文、硬校验清单和 `rules_token`。
- `test_create_batch_rejects_over_seven_seconds`：批次时长超过 7 秒返回 `DURATION_EXCEEDED`。
- `test_save_cards_requires_rules_token`：未读规则写提示词返回 `RULES_NOT_READ`。
- `test_save_cards_then_list_and_detail`：新建策略后列表与详情口径正确，首条提示词为 `prompt-1`。
- `test_save_cards_dry_run_does_not_write`：`dry_run` 返回校验结果且不落库。
- `test_edit_prompt_line_mismatch_and_ambiguous`：期望行不一致与行内多处匹配的错误码。
- `test_edit_prompt_replaces_only_target_line`：只改目标行，其余行逐字符保留。
- `test_stdio_protocol_exposes_two_tools`：stdio 桥只暴露两个工具，未知方法返回 `-32601`。
- `test_set_state_confirm_and_scope_isolation`：状态确认成功，未知编号返回 `NOT_FOUND`。

## 运行

```
.venv\Scripts\python.exe -m pytest tests/test_mcp_api.py --basetemp=.pytest_tmp
```

Windows 下系统临时目录可能无权限，需用 `--basetemp` 指向项目内可写目录。

## 尚未覆盖

- 真实 MCP 客户端会话、真实 ComfyUI 生成回读、真实模型检查与修复。
- 资产、视频组和历史版本的详情断言只做了结构级覆盖，未逐字段校验。
