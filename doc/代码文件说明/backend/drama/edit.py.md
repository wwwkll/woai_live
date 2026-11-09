# edit.py - 集级剪辑时间线的初始化、增量同步与保存

代码路径：`backend/drama/edit.py`。
适用业务版本：v1.2。
状态：已实现（初始化计划/执行、增量同步、整体保存、读取视图）；前端拖拽与预览配合使用。

## 职责与需求依据

实现[剧情剪辑需求](../../../版本/v1.2/业务需求/剧情剪辑需求.md)的集级"剪辑时间线"数据层：条目只引用素材（采用视频、声音方案片段），保存入出点、位置、音量、变速与效果参数；切分产物不回写分镜段。技术方案见[剧情剪辑技术方案](../../../版本/v1.2/技术方案/剧情剪辑技术方案.md)。

与 v1.1 `timeline.py` 的关系：v1.1 时间线不改，继续承担镜头采用/换片/二采与旧导出；剪辑初始化从它取当前采用视频，增量同步也从它判定"当前视频是否变化"。

## 入口与输入输出

- 实体 `drama_edit_timeline`，id `edit-{集ID}`，父级为集；数据含 `initialized`、`init`（分镜/视频/音频/字幕/占位数）、`revision`、`tracks`、`items`。
- `EditService.plan_initialize` / `initialize`：确认计划（分镜数、将带入视频数、音频数、占位数、是否重置）与执行；未带 confirm 不落库。
- `EditService.sync`：增量同步（分镜删除清条目、新分镜末尾追加、采用变化换来源、占位就地换入、只换来源不重排）。
- `EditService.save` / `view`：整体替换 tracks+items（带 revision 冲突校验）与读取视图（条目带 preview_url、available、summary、音频轨建议上限提示）。
- `create_router`：`GET/PUT /api/drama/episodes/{id}/edit-timeline`、`POST .../edit-timeline/initialize|sync`，由 `backend/main.py` 注册。
- `_materialize_item`：条目统一校验（最短 0.2 秒、音量 0～2、变速 0.1～10、关键帧属性 x/y/scale/rotation/alpha）。

## 处理流程与依赖

初始化按需求 4.2：视频按分镜 order 从 v1.1 采用视图取当前视频（探测真实时长收口出点，读不到回退规划时长），无视频则占位；音频按声音方案（`sound.py` 的 `drama_sound_plan`）中带分镜锚点的片段、按音轨分组落到 `audio-N`；字幕镜像段台词。同步逻辑与读取按需触发，不轮询数据库。

依赖：`timeline.build`（采用视图）、`sound.plan_id`（声音方案）、`media.probe`（素材真实时长）、`service.store`（对象路径）。

## 约束、异常与日志

- 未初始化返回 `EDIT_NOT_INITIALIZED`；重置计划未确认时返回 executed=false，不再单独抛错；版本冲突 409 `EDIT_VERSION_CONFLICT`。
- 保存只写本实体，不改分镜、提示词或素材；音频轨超过建议值 8 只提示不阻断。
- 同步写入带 revision 自增；无变化不写库。

## 验证与限制

`tests/test_drama_edit.py` 覆盖初始化计划/确认、占位位置收口、保存冲突与校验、同步（追加末尾/换来源位置不变/删除段清条目）、音频轨建议提示；`tests/test_drama_api_full.py` 登记 5 个路由覆盖。

尚未验证：浏览器联调（拖拽、吸附、预览手感）、声音方案接入生成后音频占位就地换入路径（当前生成未接入，仅保留逻辑）。
