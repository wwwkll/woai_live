# materials.py - 管理场景实体与白平衡校色，发布颜色媒体代理和口型版本

## 当前行为（2026-10-26）

reusable_media_candidate校验原片、裁剪、分辨率、颜色代次与请求签名并确认对象存在。转码和编码后复检完成即持久化候选代理/参数/颜色/步骤；缓存失败后复用候选，输入改变重新计算；完整发布后清除候选。既有递归引用扫描覆盖候选，失败保持旧成功版本且记录具体阶段。

依据：视频素材交互与统一处理需求及方案（doc/版本/v0.5）。既有段落中的策划采用门槛、折叠明细和分散检查按钮由本节覆盖。

## 真实功能验收修复（2026-10-25）

显式重建缓存失败时，即使保存旧proxy，也必须将新queued/transcoding任务结束为media_state=failed、写media_error/error；允许对口型的成员同时lip_cache_state=failed。从ready发起的白平衡重校准失败仍保留旧完整成功状态和文件。实际服务不可达复现永久queued，新增回归覆盖恢复行为；真实运行服务修复待用户重启。

2026-10-25直播场景上下文：新增live_context供直播预览和真实接纳任务共用，按当前数字人与冻结开播场景返回身份、场景名称/服装外貌/背景、当前场景姿态文字；历史场景读legacy_scene。不附带图片对象或URL。

## 当前场景与策划增量（2026-10-24）

场景保存支持appearance/background（各4000字符）、名称校验、同人物重名检查及可选实体version冲突检查；__legacy__编辑历史场景说明。select_scene按场景保存并恢复initial_idle，旧历史入口保留在avatar.legacy_scene，避免切换清空。场景编辑仍受会话锁约束，媒体归类/白平衡链路沿用原实现。

当前依据：场景与策划上下文需求/方案；专项tests/test_planning_scene_h3.py及既有回归。真实模型和目标机效果待验收。

代码路径：`backend/materials.py`。适用版本：v0.5。状态：已实现开发版，真实MuseTalk与目标机待验收。

## 职责与依据

依据[白平衡方案](../../版本/v0.5/技术方案/场景与素材白平衡方案.md)，为Service提供场景实体、历史兼容、校色触发及完整代理/口型版本发布。依赖数据库Entity/VideoGroup、BlobStore、color_matching/media、LocalLipSync。

## 入口与数据

`scenes/save_scene/select_scene/validate_scene`管理同人物场景；空scene_id为历史待整理，创建场景生成自己的自然正面姿态。`move_scene`按整个视频组归类，清除旧场景动作引用和确认。`color_request`在事务内冻结起始动作图片、输入指纹及递增color_generation；已有color_version时普通动作/图片修改不重算。`request_color`用于显式重校准；首次补选和补图由调用方自动入队。

`process_color_media`对color_managed素材接管旧转码入口：锁内取快照，锁外全帧分析/高光保护/编码/全帧复检，然后同一事务更新variants、顶层proxy与口型引用、color_version和color_analysis。白平衡不可靠时原色转码并告警；重校准失败保留旧整套引用。模拟模式跳过真实口型，真实模式调用已配置MuseTalk，图片及视频对象按哈希入库。返回False表示交旧流水线；口型缓存移交GPU线程时返回'gpu'（见“口型prepare移交GPU线程”节），其余True表示本条已在CPU段完整处理。

## 生命周期与异常

新源数据、裁剪及显式重校准使用新代次；已校准改动作/图保留原参考快照。发布核对代次、当前分辨率、口型服务版本及会话锁，迟到结果拒绝并保留重建待办；color_pending/color_media_pending持久化待办，color_building记录在制，重启由Service恢复。临时目录finally回收。未完成缓存不能发布新颜色版本，分辨率变体含color_fingerprint。失败事件`asset.color_failed`、成功事件`asset.color_published`不含大帧或凭据。

测试覆盖首次补选、成功后编辑不重算、场景隔离及prepare故障原子回退；详见[验证报告](../../版本/v0.5/白平衡验证报告.md)。不新增DDL；旧JSON缺字段按兼容默认读取，不自动全库重转码。未实现场景删除及自动跨场景切播。

同场景重复归类是无副作用操作，不清空组规则。

## 场景统一采样位置

`scene_color_centers`按人物/场景读取共享位置，历史场景读avatar.legacy_scene；`color_request`将共享位置冻结到素材color_centers及请求签名，已发布成功版本仍不因普通图片/动作编辑而改变。`save_scene_sampling`一次事务核对四点、人物/场景、展示图pose_id/reference_checksum、会话锁及全场景在制状态，保存共享设置并给全部未移除成员强制写重校准待办，提交后逐个排队。无图成员保留waiting_reference并走原色处理。新上传和单条重试均读取共享位置；旧独立改点请求409，单条无请求体重试保留。事件scene.color_regions_saved不含凭据。

批量保存逐成员原子发布，不保证全场景同时完成；部分失败保留该成员旧完整版本。全帧/中央主体过曝保护仍有效。覆盖共享更新、未来导入、跨场景不改、过期图回滚、默认恢复、会话只读及旧入口拒绝；用户当前样片、真实模型/目标机效果待复验。

## 分阶段结果与复检

process_color_media独立保存media_steps（white_balance/transcode/store_proxy/lip_cache/publish）与media_failure_stage，步骤由pending/processing到ready/review/skipped/failed，转码published区分候选完成与已发布，白平衡verified区分仅分析与已复检。progress在短事务内核对素材未移除和当前代次后更新步骤；耗时工作仍在锁外。

编码后调用verify_encoded，沿用源PTS及可靠区域，不再对代理重新拟合筛帧；报告保存encoded_delta_e76/encoded_p95/encoding_error_p95/encoded_invalid_ratio/encoded_frames。转码/缓存异常只标对应步骤，不把白平衡报告统一改成failed；复检失败才标白平衡失败，原有review原因保留。aggregate media_state仍表示整套是否可用，旧成功版本不受新候选失败破坏，不发布半套文件；事件asset.color_failed附stage。无新增DDL、模型服务调用或配置开关。真实缓存停用由用户保留，本轮验证只使用替身及离线文件。

## 人工接受与原色继续

review_color(asset_id,version,mode)在锁/事务内核对会话、版本、实体/源文件及无处理待办；current要求ready代理并stat文件，保存color_review后沿用完整旧版本；original若ready原色可复用则直接接受，否则写color_media_pending并排队无color转码，完整发布后置applied。失败原子回退不变，不自动启用。color_review_key绑定源对象/场景/裁剪/场景centers；普通检查跳过已接受输入，force或输入变更清除选择，跨场景移动明确清空。color_analysis仍保存原失败/告警；事件asset.color_reviewed记录处置。version过期或在制返回409，无新DDL。专项覆盖接受后启用/不重试、原色不走分析、输入失效、会话/过期/在制拒绝及坏文件不可绕过。


## v7首尾色调保护

color_request除起始图外冻结同人物/场景结束姿态图片到color_end_reference，待办签名覆盖end及end_reference。新分析传end_reference，生成color_version保存冻结结束图，编码复检使用该快照而非查询当前结束图。没有结束图时兼容旧入口，不伪造双端验证；成功版本仍不因图片编辑自动重算，force才重建，直播会话保护保持。

## 颜色媒体口型缓存接入

process_color_media通过LipCache.prepare登记代理引用，并按冻结snapshot.process_force_pending传递force；已转码候选重试同样保留强制语义。发布的当前版本及分辨率variant保存lip_cache_cached/rebuilt/generation，color_published事件带证据；skipped时证据置空，不把模拟当重建。prepare异常沿用既有失败/旧版本保留与候选重试规则。tests/test_lip_cache.py隔离候选验证，真实服务待联调。


## 队列控制与故障诊断（2026-10-27）

颜色progress增加取消检查及media_current_stage，结束上一步processing；分析/复检逐帧回调感知停止。发布事务再次检查停止，防止外部prepare晚返回后仍发布；已发布标记交AssetUpdates保留。显式重新校准清除取消墓碑。

## 口型prepare移交GPU线程（2026-10-27）

真实模式且MuseTalk发声素材：CPU段（分析/复检/转码/代理落库）完成后，process_color_media把`lip_cache.prepare`、组装variant、发布事务与失败收口封装为闭包移交`service.gpu_pipeline`并返回'gpu'，CPU流水线随即处理下一条。GPU线程串行执行闭包：prepare前检查取消墓碑，成功后锁内发布（代次/会话/口型服务版本核对与直通路径一致），publish或color_failure异常同样在GPU线程落库；发布后的自动检查与对账由Service的PostGpuCheck尾段完成。白平衡失败、候选复用直通或跳过口型的素材不进GPU，行为不变；失败收口改由闭包`color_failure`统一执行，规则与原except一致。测试见tests/test_asset_update_queue.py流水线专项；真实单卡未验收。


## 视频链接入

live_context的普通pose_context排除视频链专用关键帧。图片、白平衡、颜色版本及媒体处理不改变；链复用已有校色代理和允许对口型素材的prepare。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
