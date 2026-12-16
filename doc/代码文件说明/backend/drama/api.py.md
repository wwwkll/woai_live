# api.py - 暴露短剧项目、文档、分镜、素材、图片需求汇总、三维模型、知识库和时间线接口

代码路径：`backend/drama/api.py`。
适用业务版本：v1.1；v1.6 增加文档归属（集内/项目全局）字段与接口；v1.6.2 增加项目知识中心、分镜台图片依赖、按集图片需求汇总、素材库三维模型和返修意见读写路由。
状态：已实现（项目、集、场、文档、分镜与排序、提示词、素材需求、角色、角色提升、素材、图片需求与依赖、图片需求汇总、三维模型素材、场景大类、知识库、工作流档案、生图工作流、集时间线、运行模式、文档归属、用户反馈问题库、知识中心目录与读写、统一返修意见保存与查询）。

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
- 分镜台图片需求与依赖：`GET /api/drama/episodes/{id}/image-requests`（需求、提示词、按顺序引用、缺项、层级、可选状态、实际成品、历史）、`GET /api/drama/episodes/{id}/image-summary`（按集只读汇总：规划占位、正式需求、复用与等待，按各自实体计数）、`GET /api/drama/episodes/{id}/image-dependencies`（节点、有向边、层级、环路与受阻图）、`POST /api/drama/episodes/{id}/image-requests/batch-submit`（按唯一任务去重提交，列出跳过、复用与等待上游）、`POST /api/drama/image-requests/{id}/replace`、`POST /api/drama/image-requests/{id}/restore`（简单恢复直接切换，复杂恢复返回拟恢复版本与受影响图片等待确认）、`POST /api/drama/episodes/{id}/image-positions`（插入、重排、拆分、合并、删镜）；批量提交从应用状态取本机生成队列，图片只接受 `engine=comfyui`，视频引擎不在此路由
- 返修意见：`POST /api/drama/repair-opinions`（统一保存镜头、规划占位、图片需求、关键帧和参考图意见，可对关键帧/参考图同时打回）、`GET /api/drama/repair-opinions`（按项目、集、意见编号、目标类型、状态、需求、图位、段镜帧、关键帧、参考素材和规划条目合并查询）、`GET /api/drama/repair-opinions/{opinion_ref}`（按 `OP-*`、内部编号或存量 `repair_id` 回读单条）；查询和回读同时支持 REST 与插件入口，错误不返回空列表
- 素材库三维模型：`POST /api/drama/projects/{id}/model-assets`（模型文件与贴图等关联文件一起上传，按扩展名和文件头校验格式）、`GET /api/drama/assets/{id}/model-preview`（按素材与可选版本返回模型、贴图和关联文件清单）、`GET /api/drama/assets/{id}/model-files/{file_id}`（读取受权模型文件或贴图）
- 知识库：`GET/POST /api/drama/knowledge`、`PUT/DELETE /api/drama/knowledge/{id}`、`GET /api/drama/knowledge/{id}/revisions`、`POST /api/drama/knowledge/{id}/restore`、`GET /api/drama/knowledge/{id}/bindings`、`POST /api/drama/projects/{id}/bindings`、`DELETE /api/drama/projects/{id}/bindings/{knowledge_id}`
- 知识中心：`GET /api/drama/projects/{id}/kb`（目录，自动建库）、`POST /api/drama/projects/{id}/kb/categories`、`PUT /api/drama/projects/{id}/kb/categories/{cid}`、`POST /api/drama/projects/{id}/kb/categories/{cid}/fields`、`PUT /api/drama/projects/{id}/kb/fields/{fid}`、`GET /api/drama/projects/{id}/kb/resources`（关键词/分类/分页）与 `POST .../search`、`POST /api/drama/projects/{id}/kb/resources`、`GET/PUT /api/drama/projects/{id}/kb/resources/{rid}`、`POST /api/drama/projects/{id}/kb/relations`、`GET /api/drama/projects/{id}/kb/resources/{rid}/relations`、`POST /api/drama/projects/{id}/kb/resources/{rid}/states`、`GET .../state`（`episode_id` 与 `point=start/end`）、`POST .../rewrite-preview` 与 `POST .../rewrite-apply`、`POST /api/drama/projects/{id}/kb/batch`、`POST .../delete-preview` 与 `POST .../delete`、`GET .../migrate-preview`；路径上的编号写入正文同名字段，路由层只透传
- 工作流档案：`GET/POST /api/drama/workflow-profiles`、`PUT/DELETE /api/drama/workflow-profiles/{id}`
- 集时间线：`GET /api/drama/episodes/{id}/timeline`、`POST /api/drama/episodes/{id}/timeline/clips/{segment_id}/replace`、`POST .../adopt`、`POST .../unadopt`
- 运行模式：`GET/PUT /api/drama/mode`
- 用户反馈问题库：`GET/POST /api/drama/feedback-issues`、`GET/PUT /api/drama/feedback-issues/{id}`；列表支持 `project_id`、`episode_id`、`status`、`category`，详情支持内部编号或 `FB-*` 编号

成功返回 `{ok:true,data:...}`；业务错误由 `main.py` 的 `DramaError` 处理器返回 `{ok:false,error:{code,message}}` 和对应 HTTP 状态码。

## 处理流程与依赖

关键帧文件入口可按该帧实际引用的素材编号读取原图片版本。关键帧审核入口可对该帧的参考图片登记意见，并保留帧本身的确认状态。

- 每个写路由在 `service.db.transaction()` 中调用领域服务，由事务统一提交或回滚。
- 返修意见路由只做参数整理、事务边界和异常归一，保存、打回联动、回读核对与合并查询都交给 `repair_opinions.py`。POST 成功返回意见编号、位置、状态、快照、关联审核和回读结果，不包在 `opinion` 子字段中；GET 返回 `items`、`total`、`count`、`limit`、`offset`、`has_more`、查询范围、来源计数和回读说明。查询或保存中的未预期异常转成 500 `INTERNAL_ERROR`，不伪装成空列表。
- 切换运行模式提交后调用 `service.wake_all()`，唤醒共用队列和控制循环重建快照，避免页面继续显示旧模式。
- 依赖 `backend.drama.service.DramaService`、`backend.drama.feedback.FeedbackService`、现有 `Service.db` 和 `backend/main.py` 的安全中间件。
- 请求体使用普通字典，字段校验和版本校验在领域服务内完成。

## 约束、异常与日志

- 只挂 `/api/drama`，不占用直播路径。
- 不在路由层直接操作数据库或媒体文件。
- 不返回堆栈、绝对路径、密钥或跨项目数据。
- 请求审计和运行事件尚未接入。

## 验证与限制

`tests/test_drama.py` 覆盖主要业务路由；`tests/test_drama_api_full.py` 逐个调用 `/api/drama` 和 `/api/drama-mcp` 路由；`tests/test_drama_image_assets.py` 覆盖分镜台图片需求与依赖、替换恢复、批量去重和三维模型预览；`tests/test_drama_repair_opinions.py` 覆盖返修意见保存、目标校验、回读、合并查询与错误语义；三条意见路由和插件查询路由在 `tests/test_drama_api_full.py` 的路由覆盖登记中指向该文件。新增路由时需同步核对路由覆盖用例。

生成队列、参考库和导出路由分别位于 `queue.py`、`reference.py`、`export.py`，同样挂在 `/api/drama` 前缀下；时间线的换片和采用路由直接调用 `timeline.py`。

## v1.2 增量（2026-11-04）

新增项目原文文档（列表/创建/文件分块上传/详情/更新/追加/范围读取/历史/删除）、改编进度、每集来源引用、创作任务与附加材料、四阶段审核准备/提交/列表/详情，以及整集声音方案（读取/保存/片段增删改/提交版本/版本列表/生成请求预览）接口。原文与声音路由只读写短剧实体，不改变直播路由；审核路由复用 `stage_review.py` 的同一服务实例。`tests/test_drama_api_full.py` 新增路由逐条覆盖。

规则按题材分类适用后，新增 `GET /api/drama/categories` 返回按项目分类去重的分类目录；`GET /api/drama/knowledge` 增加 `category` 筛选；新增 `GET /api/drama/knowledge/scope-migration/preview` 只读预览迁移，`POST /api/drama/knowledge/scope-migration/apply` 执行幂等迁移。规则读写改用 `scope_mode`/`categories` 或兼容旧 `scope`，返回适用标签和迁移问题。接口不新增定时查询。

## v1.6.2 项目资料与工作流

项目资源浏览传 GET /api/drama/projects/{id}/kb?catalog=1 获取只读索引，GET /api/drama/projects/{id}/kb/profiles/{profile_id} 按需读本项目的资产档案与一层关系。知识中心还提供 configure、read、pair 和 migrate。按路径项目编号校验配置、批量读取、双端对应和迁移。素材文件读取支持 state_id 与 field，先核对本项目状态中实际登记的素材编号，再读取该状态保存的文件版本。规则列表默认只返回启用条目，后台管理显式传 include_disabled=1 加载全部。

## v1.6.2 分镜台图片与三维模型

图片相关路由把请求转给 `pipeline_images.py`：查询返回图片需求的稳定镜头图位、当前修订、提示词与生成参数、按顺序引用、缺项、依赖层级、可选状态和实际成品历史；依赖返回节点、有向边、按层分组、环路路径和受阻图位；批量提交按图片内容去重后只提交可执行唯一图，返回任务及其覆盖的图片、复用来源、跳过原因和等待上游项。

按集图片需求汇总 `GET /api/drama/episodes/{id}/image-summary` 只读返回 `project_id`、`episode_id`、已采用分镜与素材规划版本、`counts`、`count_note`、`plan_items`、`unmatched`、`waiting_items`、`reused_items`。规划项状态是英文内部码加中文 `status_label`，`counts` 含 `positions`、`planned`、`registered`、`reuse_relations`、`reused`、`waiting`、`ready`，按各自实体统计，不能相加。分镜台用它显示规划占位，并在正式需求登记后把同一位置更新为待生成。该汇总只在 REST 提供，MCP 用图片需求查询返回同结构，不另设 MCP 汇总动作。

替换保留原采用记录并清空当前成品，主位置转为待生成占位；恢复分简单和复杂两种，复杂恢复先返回拟恢复版本与受影响图片，用户确认后才执行并标记下游待重做。插入、重排、拆分、合并、删镜只改图位和时间轴归属，历史不删除。

模型素材上传保存模型主文件和贴图、`.bin` 等关联文件，预览按素材编号与可选版本返回清单；缺文件、缺贴图、无权限、格式不支持或版本变化分别返回独立错误码。模型路由只读预览，不启动渲染引擎。

## v1.6.2 返修意见读写

返修意见路由对应 [分镜台、生成队列与返修需求](../../../版本/v1.6.2/生图流程/分镜台与生成队列及返修需求.md) 3.1、4（读取意见）、6.1.3 与验收 16 至 19。`POST /api/drama/repair-opinions` 一次接收项目、集、选中的目标对象、基准修订、原文和可选的提交请求编号；目标可以是镜头、规划占位、图片需求、关键帧或参考图。无成品也可以保存意见，不补建关键帧、不改业务数据；只有关键帧和参考图可以带 `reject=true`，打回时在同一事务内写入意见和既有返修记录。同镜多图必须按本次选中的需求编号、图号或唯一图片匹配，定位不唯一返回候选而不是取第一张；对象换版、移走或改名后按原编号保留意见，不自动改挂新对象。

同一提交请求编号重试返回原意见，内容不同按冲突拒绝；提交成功后按编号回读核对目标和原文，保存失败与结果未确认分别提示。`GET /api/drama/repair-opinions` 合并已存意见与关键帧/参考图历史备注、图片需求打回记录，按编号去重，返回命中总数、分页、范围、来源和缺失关联说明；未传状态时包含刚提交的待处理意见，存量共享参考保留来源与全部引用位置。`GET /api/drama/repair-opinions/{opinion_ref}` 按意见编号或存量 `repair_id` 回读单条，跨项目按不存在处理。详细字段、冲突和错误口径见 [repair_opinions.py](repair_opinions.py.md) 与 [MCP 接口说明](../../../公共/技术规范/MCP接口说明.md)。
