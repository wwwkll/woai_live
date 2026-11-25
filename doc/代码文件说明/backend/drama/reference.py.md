﻿﻿# reference.py - 抓取 B 站字幕并维护参考库任务与总结

代码路径：`backend/drama/reference.py`。适用业务版本：v1.1。状态：已实现；2026-11-14 单集真实抓取已验证，合集、UP 主和 B 站接口变化待验证。

## 职责与需求依据

包装 B 站字幕抓取能力，支持单集、合集、UP 主三种入口；只保存字幕、标题、链接和元数据，不保存视频。Cookie 可加密保存在本机文件，也可随单次请求临时传入；接口只返回是否已保存，不回显、不写数据库、不写日志。已抓记录按视频地址和标题双重匹配跳过。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md)第 5 节、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)第 7 节；上游参考 `doc/版本/v1.1/参考资料/B站字幕抓取工具/bili_subs.py`。

## 入口与输入输出

- `BiliClient.fetch(target)`：单集字幕，返回 `Transcript`。
- `BiliClient.season_info(target)`：合集名和分集列表。
- `BiliClient.list_up_videos(mid, order, limit)`：UP 主投稿。
- `ReferenceWorker.submit(payload)`：创建 `drama_reference_task` 并入内存队列；`list_only` 只列投稿不抓字幕，仅允许 UP 主模式，单集和合集提交时直接拒绝；单集固定 1 条、总数按 1 计。
- `ReferenceWorker.wait_detail(task_id, version, timeout)`：等待任务版本变化或结束再返回，最多 20 秒；页面提交后用它自动刷新，不做固定间隔轮询。
- `ReferenceWorker.list_up_videos(payload)`：抓取前同步列出 UP 主投稿，供页面勾选。
- `ReferenceWorker.fetch_selected(task_id, payload)` / `fetch_bvids(payload)`：按勾选 BV 号创建单集任务。
- `ReferenceWorker.retry_item(task_id, payload)`：对失败条目单条重试，不重跑整批。
- `ReferenceWorker.delete_episode(id)` / `refetch_episode(id, payload)`：删除原始字幕，或按原 BV 号提交新任务后软删除旧字幕；已绑定项目的条目先要求解绑。
- `save_cookie/load_cookie/clear_cookie/cookie_configured`：Cookie 加密保存到 `data/drama/reference_cookie.enc`，密钥文件同目录，接口不回显内容。保存前校验格式，拒绝视频链接、BV 号和缺少 SESSDATA 的内容；保存和重新验证都会询问 B 站登录状态，网络异常时只返回“未验证”而不阻塞保存。
- `resolve_short_link(raw)` / `absolute_subtitle_url(url)`：解析 b23.tv 分享短链；字幕地址以 `//` 开头时补 `https:`，已是完整链接时原样使用。
- `sync_segments(segments, body)`：字幕全文修改后同步时间轴；行数不变时只换文本，行数变化时按原总时长重新均分。
- `update_summary(db, knowledge_id, payload, service)`：参考总结和原始字幕的统一编辑入口，支持行级或整篇改正文，并把旧内容追加到历史版本；原始字幕同时同步时间轴。REST 和 MCP 的参考库编辑都走这里。
- `parse_srt(text)`：解析 SRT 起止时间和文本，用于旧导入字幕补齐时间轴。
- `rebuild_missing_timelines()`：参考库启动时一次性检查缺时间轴的原始字幕，从已保存的 SRT 补齐；没有 SRT 或解析为空时跳过，不影响启动。
- `normalize_source_refs(db, refs)`：把来源统一为 `{knowledge_id,title,url,start,end,quote}`，兼容旧的纯 ID 写法。
- `regenerate_summary(id)`：把当前正文冻结为历史版本，生成来源片段上下文并记录重新生成请求，正文由 Agent 通过 MCP 写回。
- REST：`POST/GET /api/drama/reference/tasks`、`GET /api/drama/reference/tasks/{id}`、`GET /api/drama/reference/tasks/{id}/wait`、`POST /api/drama/reference/tasks/{id}/fetch-selected`、`POST /api/drama/reference/tasks/{id}/retry`、`POST /api/drama/reference/fetch-selected`、`POST /api/drama/reference/up-videos`、`GET /api/drama/reference/episodes`、`GET/PUT/DELETE /api/drama/reference/episodes/{id}`、`POST /api/drama/reference/episodes/{id}/refetch`、`POST /api/drama/reference/episodes/{id}/rebuild-timeline`、`GET /api/drama/reference/episodes/{id}/search`、`POST /api/drama/reference/summaries`、`PUT /api/drama/reference/summaries/{id}`、`POST /api/drama/reference/summaries/{id}/regenerate`、`GET/PUT/DELETE /api/drama/reference/cookie`、`POST /api/drama/reference/cookie/check`。`rebuild-timeline` 从已保存的 SRT 重新生成时间轴，只适用于原始字幕。
- 参考条目列表和详情都返回 `is_summary`，用于区分原始字幕和总结文档；旧数据没有该字段时按是否存在 `source_refs` 推断。列表另含标题、类型、来源、字幕段数、`version`、`status`、`source_refs` 和 `bound_projects`；详情额外返回条目版本与状态，供页面删除和编辑时做版本校验。来源字段包含 UP 主名。

## 处理流程与依赖

1. 校验模式、目标、Cookie、数量和起始集；目标先解析 b23.tv 短链；请求未带 Cookie 时读取本机加密保存的凭证。单集强制为 1 条；`list_only` 只允许 UP 主模式。
2. 后台线程串行处理任务；单集直接抓取，合集按开始集和数量切片，UP 主先分页列投稿。
3. 抓取成功写入 `drama_knowledge_item`（kind=reference，type=内容，`is_summary=false`），保存 `source`（bvid、cid、标题、URL、发布时间、UP 主 mid 和名字）、`segments` 时间轴和正文。视频信息命中付费或充电专属标记时直接失败并返回可读原因。总结文档写入 `is_summary=true`，列表不再靠字幕段数猜测类型。
4. 失败分类：无字幕、未登录、付费或充电专属、限流、网络失败；限流立即停止任务，不连续重试。
5. 总结文档类型固定为内容、故事情节、笑话、写作技巧，默认不绑定项目；支持多来源 `source_refs`、项目绑定和行级编辑。来源可精确到时间段和短引用；总结更新可改正文、标题、类型和来源，每次修改先把旧内容追加到历史版本，再递增修订号。重新生成已冻结过一次的相同正文不会重复追加历史版本。
6. 字幕搜索按关键词返回命中的序号、起止时间和原文；项目过滤只返回已绑定或 `bound_projects` 命中的参考。字幕全文保存会同步时间轴，避免正文和时间轴长期不一致；字幕的普通编辑和 MCP 整篇上传都会把旧正文和时间轴追加到历史版本。

## 约束、异常与日志

- 缺少 Cookie、目标无法识别、类型不合法、Cookie 填成链接或缺少 SESSDATA 时返回 `DramaError`。
- 单次请求传入的 Cookie 只在内存任务项中存在，任务结束清空；本机保存的 Cookie 使用本机密钥加密，接口只返回 `configured`，不写日志、不回显。
- 请求间隔默认 1.2 秒；任务状态区分 queued、running、completed、failed、rate_limited。
- 不下载视频，不公开分发字幕。

## 验证与限制

接口参数校验、总结创建/编辑、来源时间段与短引用、重新生成请求、字幕全文同步时间轴、原始字幕删除、Cookie 加密保存与清除、UP 投稿列取、勾选抓取、单条重试、字幕搜索和项目隔离已由 `tests/test_drama_runtime.py` 与 `tests/test_drama_api_full.py` 覆盖（B 站列表接口在测试中替换为假数据）。2026-11-14 用本机保存的真实 Cookie 对 `BV1jLug6LEgp` 做了单集实测：任务完成并抓到 202 段时间轴，B 站登录验证、字幕地址、逐条结果和等待接口均正常。合集、UP 主、付费/充电专属识别和风控变化尚未在目标环境实测；重新生成只负责冻结旧版本并提供来源上下文，正文仍由 Agent 通过 MCP 写回。

## 2026-11-23 增量（中文编码兼容）

- 字幕时间轴恢复按 UTF-8 优先、GB18030 兜底解码；外部拷入的 GBK 字幕也能恢复，不改变正常抓取路径。
