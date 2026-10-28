# action_catalog.py

代码路径：`backend/action_catalog.py`。适用版本：v0.5当前增量F06。依据：[全量视频组目录与模型选组](../../版本/v0.5/技术方案/全量视频目录与模型选组.md)。

build_catalog(assets)接收Service已按当前人物与未移除筛选的完整素材列表，返回按组编号排序的actions；每组videos按视频编号排序，保留名称/编码/时长/速度/启用状态等白名单字段，组本身保存共享说明、类别、情绪、用途和首尾姿态。无24组上限、无描述截断，不将媒体对象、URL、路径或凭据复制给模型，不修改传入列表。组说明优先取`group_description`，旧数据回退成员description；成员description不再单独发送。

reply_selectable依据usable(...,True)及非transition判断，组为任意成员可用；它是说话素材可用性提示，不能证明当前姿态可达。未启用/未就绪/不允许说话的素材依然可见，最终是否播放由原评分编排决定。group_key兼容旧单视频组；人物隔离和软删除过滤由调用方Service.assets负责。

actions顶层是视频组，videos只提供该组成员的媒体/可用性补充信息，成员id不是模型独立可选项。模型只选择组或分类，系统选择实际播放视频。

组及成员的silent_selectable由usable(assets)计算，支持允许无声播放但不允许说话的衔接素材；与reply_selectable分开，二者都不承诺当前姿态可达。目录仍使用兼容结构版本2，新增字段不需要数据库迁移。多段无声编排依据[方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)，专项tests/test_multi_action.py；真实模型效果待验收。

Service在接纳任务时冻结目录；DeepSeek将完整数据发送并校验组/分类返回。tests/test_action_catalog.py覆盖大量组、组说明、白名单、可用性、人物隔离与快照；真实模型效果待目标机验证。


## 视频级原声目录

build_catalog将每个视频的是否有原声、类型、描述、来源传入模型；未填写时显式null/unknown。声音资格与reply_selectable/silent_selectable保持独立，仍不传媒体地址/凭据。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


## 视频链接入

build_catalog在构建普通actions前排除chain_only素材。专用组通过独立video_chains目录由模型选择，成员仍不作为模型可选项；旧普通组目录、预算和白名单不变。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
