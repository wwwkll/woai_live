# skill_library.py - 扫描后端技能库并返回目录与技能全部文件

## 路径与职责

`backend/skill_library.py` 是技能库的只读加载模块，供 MCP 独立 `skill` 工具和策划系统提示词共用。它只扫描 `backend/skills`，不读写数据库、不调用模型，也不返回系统提示词、密钥或技能目录以外的文件。

## 目录约定

- 根目录固定为 `backend/skills`，总体说明固定为 `README.md`。
- 一级子目录即技能，目录名即 `skill_id`；技能主体固定为 `SKILL.md`。
- 技能目录内其他 `.md` / `.txt` 文件作为子文件，一并返回；不读取图片、二进制或目录外文件。
- 本版本只有 `planning_rules`，其中 `SKILL.md` 是策划技能主体，`template.md` 是配套模板。

## 主要入口

- `catalog()`：返回根目录 `README.md` 正文、全部含 `SKILL.md` 的技能目录、每个技能的名称和文件清单；不读取具体正文。
- `detail(skill_id)`：校验 `skill_id` 必须是根目录下的一级子目录且含 `SKILL.md`，按“主体优先、其余按路径排序”读取全部文本文件，返回逐文件 `name`、`bytes`、`content`、`main`，以及拼接后的 `content`、`digest` 和 `updated_at`。
- `_directory(skill_id)`：拒绝空值、`.`、`..` 和多级路径，解析后必须位于技能根目录，防止路径穿越。
- `_files` / `_skill_name` / `_updated`：分别负责文本文件排序、从首个一级标题取技能名、取文件最近修改时间。

## 输入输出与异常

- 输入：技能目录名；输出为普通字典，可直接被 `backend/mcp_api.py` 序列化。
- 技能不存在、缺少 `SKILL.md` 或没有可读文本时抛出 `ValueError`，由 MCP 层转换为 `NOT_FOUND`。
- 正文按 UTF-8 读取；拼接正文在每个文件前加 `<!-- file: 相对路径 -->` 标记，摘要为整段拼接正文的 SHA256。

## 依赖与调用关系

- 被 `backend/mcp_api.py` 用于技能清单、技能详情、规则摘要和 `rules_token` 失效判断。
- 被 `backend/planning_prompt.py` 间接引用同一批 `planning_rules` 文件：`SYSTEM` 逐字加载 `SKILL.md` 与 `template.md`。
- 不依赖数据库事务；文件修改后下一次读取立即生效，`rules_digest` 随之变化。

## 验证与限制

- 由 `tests/test_mcp_api.py::test_skill_tool_catalog_and_detail` 覆盖清单、详情、文件顺序、完整正文、凭证和非法 `skill_id`。
- `tests/test_planning.py` 验证 `planning_rules/SKILL.md` 与 `template.md` 已进入策划 `SYSTEM`。
- 尚未验证真实 MCP 客户端对多文件正文的消费方式；新增技能后的实际调用也仍待接入验证。
