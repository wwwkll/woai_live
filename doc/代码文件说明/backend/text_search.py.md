# text_search.py - 为两套 MCP 提供按行关键词搜索

代码路径：`backend/text_search.py`。适用业务版本：v1.1，同时服务 v0.5 直播 MCP。状态：已实现。

## 职责与需求依据

给直播素材 MCP 和短剧 MCP 共用的正文搜索工具：把长文档按行切开，返回命中关键词的行号、原文和命中词；支持多关键词全部/任一命中、正则、大小写和上下文行。行号与行级编辑的 `split('\n')` 口径一致，模型可以先搜索定位，再用 `replace_line` 等动作精确修改。

依据：用户要求的“所有 MCP 都支持 grep 式正文搜索、关键词和多条件混用、返回命中行”。

## 入口与输入输出

- `TextMatcher(keywords, mode='all', regex=False, case_sensitive=False)`：校验关键词和模式，编译匹配器。
- `matcher.matches(text)`：返回单个文本中命中的关键词列表；`all` 模式必须全部命中。
- `matcher.lines(text, start=1)`：逐行返回 `{line_no, line, matches}`，不返回未命中行。
- `matcher.field(name, value)`：搜索标题、人设、说明等单行字段，返回 `line_no=0` 和字段名。
- `with_context(text, hits, context_lines)`：按实际文本行号附加 `before`/`after`，最多 3 行。

## 处理流程与依赖

关键词默认按字面量转义，`regex=true` 时按正则编译；长度超过 20 个关键词、空关键词、非法模式或非法正则抛出 `ValueError`，由两套 MCP 转成 `INVALID_ARGUMENT`。不访问数据库、不读写文件、不记录日志。

## 约束、异常与日志

- 单次关键词最多 20 个，`mode` 只能是 `all` 或 `any`。
- 行号从 1 开始，与文档/提示词行级编辑一致。
- 不返回完整正文，只返回命中行和可选上下文。
- 不缓存、不审计正文；调用方负责结果数量和权限过滤。

## 验证与限制

`tests/test_mcp_grep.py` 覆盖短剧文档/提示词和直播人设/提示词的行号、原文、资源筛选、类型/项目筛选和 all/any 多关键词。正则和大小写选项已实现，尚未对超大文档做性能压测。
