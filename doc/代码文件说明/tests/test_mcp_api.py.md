# tests/test_mcp_api.py - 素材策划MCP接口回归测试

## 路径与职责

素材策划 MCP 接口的后端回归测试，覆盖规则凭证、查询、写入、多提示词追加、提示词删除、行级编辑、试运行和 stdio 协议。使用 `test_core.py` 的隔离客户端与种子数据，不依赖真实数据库、模型或 ComfyUI。

对应需求：[素材策划MCP接口需求](../../版本/v0.5/业务需求/素材策划MCP接口需求.md)（修订 21）。

## 主要用例

- `test_skill_tool_catalog_and_detail`：不传 `skill_id` 返回总体说明与技能目录；传 `planning_rules` 返回 `SKILL.md` 与 `template.md` 全文、硬校验清单和 `rules_token`；非法路径 `skill_id` 报错。
- `test_create_batch_rejects_over_seven_seconds`：批次时长超过 7 秒返回 `DURATION_EXCEEDED`。
- `test_save_cards_requires_rules_token`：未读规则写提示词返回 `RULES_NOT_READ`。
- `test_save_cards_then_list_and_detail`：新建策略后列表与详情口径正确，首条提示词为 `prompt-1`。
- `test_save_cards_dry_run_does_not_write`：`dry_run` 返回校验结果且不落库。
- `test_save_cards_rejects_prompts_inside_script`：`script.prompts` 被拒绝并提示改用 `extra_prompts` 或 `add_prompt`。
- `test_add_prompt_appends_multiple_prompts`：一次追加多条提示词，返回新增编号、总数和新版本，首条提示词不变。
- `test_add_prompt_requires_token_and_dry_run_does_not_write`：缺规则凭证、版本冲突和试运行不落库。
- `test_delete_prompt_requires_token_and_dry_run_does_not_write`：删除提示词缺少 `rules_token` 返回 `RULES_NOT_READ`，试运行只返回剩余数量且不落库。
- `test_delete_prompt_blocks_prompt_with_video_and_last_prompt`：直接挂载关联视频后删除返回 `PROMPT_HAS_VIDEO`，删除无视频提示词后同步首条正文，删除最后一条被拒绝。
- `test_edit_prompt_line_mismatch_and_ambiguous`：期望行不一致与行内多处匹配的错误码。
- `test_edit_prompt_replaces_only_target_line`：只改目标行，其余行逐字符保留。
- `test_stdio_protocol_exposes_three_tools`：stdio 桥只暴露 `skill`、`query_materials`、`write_materials` 三个工具，未知方法返回 `-32601`。
- `test_set_state_confirm_and_scope_isolation`：状态确认成功，未知编号返回 `NOT_FOUND`。

## 运行

```
.venv\Scripts\python.exe -m pytest tests/test_mcp_api.py --basetemp=.pytest_tmp
```

Windows 下系统临时目录可能无权限，需用 `--basetemp` 指向项目内可写目录。

## 尚未覆盖

- 真实 MCP 客户端会话、真实 ComfyUI 生成回读、真实模型检查与修复。
- 资产、视频组和历史版本的详情断言只做了结构级覆盖，未逐字段校验。
