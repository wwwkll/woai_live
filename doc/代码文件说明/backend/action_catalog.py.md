# action_catalog.py - 把素材按视频组整理成供大模型选择动作的受限目录

代码路径：`backend/action_catalog.py`。适用版本：v0.5当前增量F06。依据：[全量视频组目录与模型选组](../../版本/v0.5/技术方案/全量视频目录与模型选组.md)。

build_catalog(assets)接收Service已按当前人物与未移除筛选的完整素材列表，先用choreography.usable排除未启用、媒体未就绪、源文件无效及无有效首尾/时长/帧参数成员，再要求status为available，只汇总可播放成员；返回按组编号排序的actions。每组保存共享说明、类别、情绪、用途、首尾姿态和组级摘要：video_count、duration_min/max、speaking_duration_min/max、silent_duration_min/max、has_original_audio、original_audio_types、original_audio_confirmed。只含无效成员的组不出现。目录不发送任何成员id或逐条明细，无24组上限、无描述截断，不将媒体对象、URL、路径或凭据复制给模型，不修改传入列表。组说明优先取`group_description`，旧数据回退成员description。

reply_selectable依据usable(...,True)及非transition判断，组为任意有效成员可用；它是说话素材可用性提示，不能证明当前姿态可达。未启用、未就绪及只含无效成员的组不进入目录；有效的无声/衔接素材仍计入silent_selectable，最终是否播放由原评分编排决定。group_key兼容旧单视频组；人物隔离和软删除过滤由调用方Service.assets负责。

actions顶层是视频组，也是模型唯一可引用的对象。组级摘要只用于理解时长、声音和可用性；模型只选择组或分类，系统按原评分编排选择实际播放视频。

组及成员的silent_selectable由usable(assets)计算，支持允许无声播放但不允许说话的衔接素材；与reply_selectable分开，二者都不承诺当前姿态可达。目录仍使用兼容结构版本2，新增字段不需要数据库迁移。多段无声编排依据[方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)，专项tests/test_multi_action.py；真实模型效果待验收。

Service在接纳任务时冻结目录；DeepSeek将完整可播放组级目录发送并校验组/分类返回。tests/test_action_catalog.py覆盖大量组、组级时长/原声聚合、无效/停用成员排除、组说明、白名单、可用性、人物隔离、快照及旧模板追加规则；真实模型效果待目标机验证。现场167条素材过滤14条无效后为62组/153条，组级摘要约52KiB，已低于262144字节本地预算。



## 视频级原声目录

build_catalog按组汇总是否有原声、类型和是否人工确认；未填写时显式null，无可识别类型时省略。组内不再传逐条原声描述或来源，声音资格与reply_selectable/silent_selectable保持独立，仍不传媒体地址/凭据。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


## 视频链接入

build_catalog在构建普通actions前排除chain_only素材。专用组通过独立video_chains目录由模型选择，成员仍不作为模型可选项；旧普通组目录、预算和白名单不变。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
