# SystemSettings.vue - 系统设置模块：模型服务、提示词、运行模式、MCP 与存储

代码路径：`frontend-admin/src/SystemSettings.vue`。
适用业务版本：v1.1。
状态：已实现（页面已用真实浏览器验收旧版；MCP 与存储分区为本次新增）。

## 职责与需求依据

短剧与直播共用的“系统设置”一级模块内容，挂在 `App.vue` 的 `settings` 模块下。收纳模型服务、提示词管理、运行模式和外部工具/存储说明，不改变后端既有接口路径。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md) 2.4、第 3 节；[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md) 3.2、6.1。

## 入口与输入输出

- 由 `App.vue` 以 `<SystemSettings :api="api" :tab="settingsTab" :avatars="avatars" :avatar-id="avatarId" />` 挂载，`tab` 通过 `@tab` 更新。
- 六个分区：`services`（模型服务）、`prompts`（复用 `PromptManager`）、`generation`（资源生成类型，v1.3 新增只读展示）、`runtime`（运行模式）、`mcp`（外部工具 MCP）、`storage`（存储与日志）。
- 资源生成类型分区只读展示一采工作流、二采工作流、生图工作流和音频工作流；生图工作流注明包含文生图、图生图、参考生图三种模式，音频工作流服务配乐、环境底声和后配音效，不在本版提供配置。
- 读取 `GET /api/model-services`、`GET /api/drama/mode`、`GET /api/drama/image-workflows`、`GET /api/drama/audio-workflows`；保存模型服务调用 `PUT /api/model-services/{id}` 和 `/check`；切换模式调用 `PUT /api/drama/mode`。

## 处理流程与依赖

- `load()` 同时读取模型服务和短剧运行模式；短剧接口返回 `{ok,data}`，页面取 `data` 后再渲染。
- 运行模式提供 `IDLE/LIVE/DRAMA/MAINTENANCE` 四个按钮；冲突由后端拒绝，页面只展示后端错误。
- MCP 分区只展示短剧 MCP 和直播素材 MCP 两套已启用服务，并保留“AI 能力外置”说明；不把外部剪辑列为第三套 MCP 服务。
- 模型服务保存后重新读取列表；提示词管理直接复用现有组件，不复制状态。

## 约束、异常与日志

- 不显示密钥明文；密钥输入使用密码框，留空表示沿用。
- 不在前端持久化运行模式；刷新后重新读取后端。
- 对象存储和素材上传按用户要求后置，本页只说明沿用本地配置。

## 验证与限制

`tests/SystemSettings.test.ts` 覆盖运行模式展示和切换、共用队列分区；真实浏览器已确认旧版设置页标签、四个模式按钮、当前模式 `IDLE` 和右上角共用队列入口。模型服务真实检查仍依赖本机或云端服务，未在本轮重新验收；MCP 和存储分区当前是状态说明，没有可编辑配置。

## v1.2 增量（2026-11-04）

页签增加“语言模型”，加载独立 `LanguageModels.vue`；“模型服务”页过滤旧 `llm` 服务卡，只保留 TTS、口型等非语言服务。浏览器联调确认新页签、服务/模型状态和直播/审核场景卡。
