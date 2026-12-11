# api.py - 暴露短剧项目、文档、分镜、素材、知识库、知识中心和时间线接口

代码路径：`backend/drama/api.py`。
适用业务版本：v1.1；v1.6 增加文档归属（集内/项目全局）字段与接口；v1.6.2 增加项目知识中心 P0 路由。
状态：已实现（项目、集、场、文档、分镜与排序、提示词、素材需求、角色、角色提升、素材、场景大类、知识库、工作流档案、生图工作流、集时间线、运行模式、文档归属、用户反馈问题库、知识中心目录与读写）。

v1.3 新增 `GET/POST /image-workflows` 和 `PUT/DELETE /image-workflows/{id}`；生图提交和批量提交在队列路由中：`POST /asset-requests/{id}/generate`、`POST /asset-requests/generate-batch`。

## 职责与需求依据

分镜台可按集读取关键帧和历史图片版本、读取指定版本图片文件，并对当前图片版本确认或提出意见。

定义 `/api/drama` 下的短剧 REST 路由，把 HTTP 请求转给 `DramaService`。不修改现有直播路由，不新开端口，不绕过 `backend/main.py` 的本机 Host/Origin 和控制令牌校验。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md)、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)。

## 入口与输入输出

入口函数 `create_router(service)`，返回 `APIRouter`，由 `backend/main.py` 注册。

路由分组：

- 项目：`GET/POST /api/drama/projects`、`GET/PUT /api/drama/projects/{id}`
- 集：`GET/POST /api/drama/projects/{id}/episodes`、`PUT /api/drama/episodes/{id}`
- 场：`GET/POST /api/drama/episodes/{id}/scenes`、`PUT /api/drama/scenes/{id}`
- 文档：项目/集文档列表、`POST /api/drama/documents`、`PUT /api/drama/documents/{id}`、`POST .../save`、`POST .../sync-storyboard`、`GET .../revisions`、`POST .../restore`、`POST .../archive`、`POST .../set-scope`；项目/集文档列表接受 `scope=all|project|episode` 过滤，创建接受 `scope` 和 `episode_id`，详情与列表返回归一化 `scope`、`scope_label`；`set-scope` 只改归属，要求版本/修订但不要求规则凭证
- 分镜：`GET/POST /api/drama/episodes/{id}/segments`（`GET` 支持 `sort=order|no`）、`POST /api/drama/episodes/{id}/segments/reorder`、`POST /api/drama/segments/{id}/move`、`PUT/DELETE /api/drama/segments/{id}`、`PUT .../refs`
- 提示词：`GET/POST /api/drama/segments/{id}/prompts`、`PUT /api/drama/prompts/{id}`、`POST .../slots`、`POST .../save`、`GET .../revisions`、`POST .../restore`、`DELETE /api/drama/prompts/{id}`、`DELETE /api/drama/prompts/{id}/videos`、`POST /api/drama/segments/{id}/select-prompt`；后者只删除该提示词已生成的视频并保留提示词
- 素材需求：`GET/POST /api/drama/segments/{id}/asset-requests`、`GET/POST /api/drama/projects/{id}/asset-requests`、`POST /api/drama/asset-requests/{id}/upload`、`POST /api/drama/asset-requests/{id}/link`、`POST /api/drama/asset-requests/{id}/link-prompt`、`PUT /api/drama/asset-requests/{id}`、`POST .../bind`、`POST .../apply`、`POST .../replace`、`POST .../cancel`；项目级 POST 用于不挂分镜段的需求，`upload` 接收一个 png/jpg/wav/mp3 文件，`link` 关联已有素材，`link-prompt` 把未响应需求链接到一条提示词槽位
- 角色、素材、场景大类：`GET/POST /api/drama/projects/{id}/roles`、`PUT /api/drama/roles/{id}`、`POST /api/drama/roles/{id}/promote`、`GET/POST /api/drama/projects/{id}/assets`、`PUT/DELETE /api/drama/assets/{id}`、`POST/GET /api/drama/assets/{id}/file`、`GET /api/drama/assets/{id}/preview`、`GET/POST /api/drama/projects/{id}/scene-categories`、`PUT/DELETE /api/drama/scene-categories/{id}`；`POST /assets/{id}/file` 替换素材文件，图片类素材只收图片、声音素材只收音频，素材编号和引用不变；`preview` 返回最长边 512 像素的图片缩略图，声音直接返回原音频
- 知识库：`GET/POST /api/drama/knowledge`、`PUT/DELETE /api/drama/knowledge/{id}`、`GET /api/drama/knowledge/{id}/revisions`、`POST /api/drama/knowledge/{id}/restore`、`GET /api/drama/knowledge/{id}/bindings`、`POST /api/drama/projects/{id}/bindings`、`DELETE /api/drama/projects/{id}/bindings/{knowledge_id}`
- 知识中心（P0）：`GET /api/drama/projects/{id}/kb`（目录，自动建库）、`POST /api/drama/projects/{id}/kb/categories`、`PUT /api/drama/projects/{id}/kb/categories/{cid}`、`POST /api/drama/projects/{id}/kb/categories/{cid}/fields`、`PUT /api/drama/projects/{id}/kb/fields/{fid}`、`GET /api/drama/projects/{id}/kb/resources`（关键词/分类/分页）与 `POST .../search`、`POST /api/drama/projects/{id}/kb/resources`、`GET/PUT /api/drama/projects/{id}/kb/resources/{rid}`、`POST /api/drama/projects/{id}/kb/relations`、`GET /api/drama/projects/{id}/kb/resources/{rid}/relations`、`POST /api/drama/projects/{id}/kb/resources/{rid}/states`、`GET .../state`（`episode_id` 与 `point=start/end`）、`POST .../rewrite-preview` 与 `POST .../rewrite-apply`、`POST /api/drama/projects/{id}/kb/batch`、`POST .../delete-preview` 与 `POST .../delete`、`GET .../migrate-preview`；路径上的编号写入正文同名字段，路由层只透传
- 工作流档案：`GET/POST /api/drama/workflow-profiles`、`PUT/DELETE /api/drama/workflow-profiles/{id}`
- 集时间线：`GET /api/drama/episodes/{id}/timeline`、`POST /api/drama/episodes/{id}/timeline/clips/{segment_id}/replace`、`POST .../adopt`、`POST .../unadopt`
- 运行模式：`GET/PUT /api/drama/mode`
- 用户反馈问题库：`GET/POST /api/drama/feedback-issues`、`GET/PUT /api/drama/feedback-issues/{id}`；列表支持 `project_id`、`episode_id`、`status`、`category`，详情支持内部编号或 `FB-*` 编号

成功返回 `{ok:true,data:...}`；业务错误由 `main.py` 的 `DramaError` 处理器返回 `{ok:false,error:{code,message}}` 和对应 HTTP 状态码。

## 处理流程与依赖

关键帧文件入口可按该帧实际引用的素材编号读取原图片版本。关键帧审核入口可对该帧的参考图片登记意见，并保留帧本身的确认状态。

- 每个写路由在 `service.db.transaction()` 中调用领域服务，由事务统一提交或回滚。
- 切换运行模式提交后调用 `service.wake_all()`，唤醒共用队列和控制循环重建快照，避免页面继续显示旧模式。
- 依赖 `backend.drama.service.DramaService`、`backend.drama.feedback.FeedbackService`、现有 `Service.db` 和 `backend/main.py` 的安全中间件。
- 请求体使用普通字典，字段校验和版本校验在领域服务内完成。

## 约束、异常与日志

- 只挂 `/api/drama`，不占用直播路径。
- 不在路由层直接操作数据库或媒体文件。
- 不返回堆栈、绝对路径、密钥或跨项目数据。
- 请求审计和运行事件尚未接入。

## 验证与限制

`tests/test_drama.py` 覆盖主要业务路由；`tests/test_drama_api_full.py` 逐个调用 `/api/drama` 和 `/api/drama-mcp` 全部路由，并用最后一例遍历应用路由确认无遗漏，包含角色提升、素材校验与删除、参考库 Cookie 与字幕重抓、总结重新生成等新路由。

生成队列、参考库和导出路由分别位于 `queue.py`、`reference.py`、`export.py`，同样挂在 `/api/drama` 前缀下；时间线的换片和采用路由直接调用 `timeline.py`。

## v1.2 增量（2026-11-04）

新增项目原文文档（列表/创建/文件分块上传/详情/更新/追加/范围读取/历史/删除）、改编进度、每集来源引用、创作任务与附加材料、四阶段审核准备/提交/列表/详情，以及整集声音方案（读取/保存/片段增删改/提交版本/版本列表/生成请求预览）接口。原文与声音路由只读写短剧实体，不改变直播路由；审核路由复用 `stage_review.py` 的同一服务实例。`tests/test_drama_api_full.py` 新增路由逐条覆盖。

规则按题材分类适用后，新增 `GET /api/drama/categories` 返回按项目分类去重的分类目录；`GET /api/drama/knowledge` 增加 `category` 筛选；新增 `GET /api/drama/knowledge/scope-migration/preview` 只读预览迁移，`POST /api/drama/knowledge/scope-migration/apply` 执行幂等迁移。规则读写改用 `scope_mode`/`categories` 或兼容旧 `scope`，返回适用标签和迁移问题。接口不新增定时查询。

