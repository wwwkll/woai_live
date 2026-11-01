# api.py - 暴露短剧项目、文档、分镜、素材、知识库和时间线接口

代码路径：`backend/drama/api.py`。
适用业务版本：v1.1。
状态：已实现（项目、集、场、文档、分镜、提示词、素材需求、角色、角色提升、素材、场景大类、知识库、工作流档案、集时间线、运行模式）。

## 职责与需求依据

定义 `/api/drama` 下的短剧 REST 路由，把 HTTP 请求转给 `DramaService`。不修改现有直播路由，不新开端口，不绕过 `backend/main.py` 的本机 Host/Origin 和控制令牌校验。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md)、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)。

## 入口与输入输出

入口函数 `create_router(service)`，返回 `APIRouter`，由 `backend/main.py` 注册。

路由分组：

- 项目：`GET/POST /api/drama/projects`、`GET/PUT /api/drama/projects/{id}`
- 集：`GET/POST /api/drama/projects/{id}/episodes`、`PUT /api/drama/episodes/{id}`
- 场：`GET/POST /api/drama/episodes/{id}/scenes`、`PUT /api/drama/scenes/{id}`
- 文档：项目/集文档列表、`POST /api/drama/documents`、`PUT /api/drama/documents/{id}`、`POST .../save`、`GET .../revisions`、`POST .../restore`、`POST .../archive`
- 分镜：`GET/POST /api/drama/episodes/{id}/segments`、`PUT/DELETE /api/drama/segments/{id}`、`PUT .../refs`
- 提示词：`GET/POST /api/drama/segments/{id}/prompts`、`PUT /api/drama/prompts/{id}`、`POST .../slots`、`POST .../save`、`GET .../revisions`、`POST .../restore`、`DELETE /api/drama/prompts/{id}`、`POST /api/drama/segments/{id}/select-prompt`
- 素材需求：`GET/POST /api/drama/segments/{id}/asset-requests`、`GET /api/drama/projects/{id}/asset-requests`、`PUT /api/drama/asset-requests/{id}`、`POST .../bind`、`POST .../apply`、`POST .../replace`、`POST .../cancel`
- 角色、素材、场景大类：`GET/POST /api/drama/projects/{id}/roles`、`PUT /api/drama/roles/{id}`、`POST /api/drama/roles/{id}/promote`、`GET/POST /api/drama/projects/{id}/assets`、`PUT/DELETE /api/drama/assets/{id}`、`GET /api/drama/assets/{id}/file`、`GET/POST /api/drama/projects/{id}/scene-categories`、`PUT/DELETE /api/drama/scene-categories/{id}`
- 知识库：`GET/POST /api/drama/knowledge`、`PUT/DELETE /api/drama/knowledge/{id}`、`GET /api/drama/knowledge/{id}/revisions`、`POST /api/drama/knowledge/{id}/restore`、`GET /api/drama/knowledge/{id}/bindings`、`POST /api/drama/projects/{id}/bindings`、`DELETE /api/drama/projects/{id}/bindings/{knowledge_id}`
- 工作流档案：`GET/POST /api/drama/workflow-profiles`、`PUT/DELETE /api/drama/workflow-profiles/{id}`
- 集时间线：`GET /api/drama/episodes/{id}/timeline`、`POST /api/drama/episodes/{id}/timeline/clips/{segment_id}/replace`、`POST .../adopt`、`POST .../unadopt`
- 运行模式：`GET/PUT /api/drama/mode`

成功返回 `{ok:true,data:...}`；业务错误由 `main.py` 的 `DramaError` 处理器返回 `{ok:false,error:{code,message}}` 和对应 HTTP 状态码。

## 处理流程与依赖

- 每个写路由在 `service.db.transaction()` 中调用领域服务，由事务统一提交或回滚。
- 切换运行模式提交后调用 `service.wake_all()`，唤醒共用队列和控制循环重建快照，避免页面继续显示旧模式。
- 依赖 `backend.drama.service.DramaService`、现有 `Service.db` 和 `backend/main.py` 的安全中间件。
- 请求体使用普通字典，字段校验和版本校验在领域服务内完成。

## 约束、异常与日志

- 只挂 `/api/drama`，不占用直播路径。
- 不在路由层直接操作数据库或媒体文件。
- 不返回堆栈、绝对路径、密钥或跨项目数据。
- 请求审计和运行事件尚未接入。

## 验证与限制

`tests/test_drama.py` 覆盖主要业务路由；`tests/test_drama_api_full.py` 逐个调用 `/api/drama` 和 `/api/drama-mcp` 全部路由，并用最后一例遍历应用路由确认无遗漏，包含角色提升、素材校验与删除、参考库 Cookie 与字幕重抓、总结重新生成等新路由。

生成队列、参考库和导出路由分别位于 `queue.py`、`reference.py`、`export.py`，同样挂在 `/api/drama` 前缀下；时间线的换片和采用路由直接调用 `timeline.py`。
