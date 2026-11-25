§ 本文件记录本次 MCP 调用提示词的过程与结论，不作为提示词正文使用。
§ 提示词正文以本地稿 doc/版本/v1.6/提示词/视频提示词/短剧H3提示词与工作流.md 为准。

# MCP 调用记录

## 调用链

1. 服务端：`python -m backend.drama.mcp_stdio --config config/config.local.json`，stdio 协议，服务名 `woai-drama-mcp` 版本 1.1。
2. 工具：`skill`、`query_drama`、`write_drama`、`suggestion`。
3. 取规则条目：`query_drama` action=detail、resource=knowledge_item、knowledge_id=d34e95c2125b4e21baa4b091dfbae504、include_body=true。
4. 返回：ok=true，title=短剧H3提示词与工作流，version=16，正文 10181 字符。

## 平台版与本地版的差异（结论：平台为旧版，本次不用）

| 检查项 | 平台版 | 本地稿 |
| --- | --- | --- |
| 每个说话人独立 Subject 与 Audio 绑定 | 无 | 有 |
| 群声单独列为群声主体 | 无 | 有 |
| Complete silence throughout | 有 | 有 |
| 最终模型说明用英文 | 有 | 有 |
| H3 六字段 | 有 | 有 |

平台正文缺少 2026-11-22 新增的说话人与群声绑定要求，与交接记录的「平台未同步」一致。

## 本次写作依据

本地稿 `doc/版本/v1.6/提示词/视频提示词/短剧H3提示词与工作流.md`（145 行，含 template、cast-and-reference-control、audio-reference-and-clip-continuity 三个附录）。

## 输出约定

- 字段名保留英文（subject_definitions、summary、retention_analysis、detailed_description、overall_soundscape、non_diegetic_music）。
- 字段内容全部用中文，便于用户审核。
- 台词保留 `<d>[Chinese]…</d>` 原样，不翻译。
- 另交一份逐字段中文对照版。
