# test_streaming.py

代码路径：`tests/test_streaming.py`。适用业务版本：v0.5（MVP）。状态：替身集成测试，不调用真实GPU、在线模型或音频硬件。

使用隔离SQLite、BlobStore、小尺寸真实MP4和可阻塞的TTS替身，验证第二句仍阻塞时首句已经发布并消费、首句结束不提前完成整任务、后段失败保留已播记忆、取消后拒绝迟到结果、最多两句未消费以及不可跳句确认。

验证只把真实语音样本送口型、完整合法动作出口保留（短语音可加速收尾）；短候选优化不覆盖精确动作，跨句不非法回绕；阶段事件JSON精确时间不依赖历史FLOAT舍入，诊断不包含额外私密字段。Qt offscreen软件时钟实际驱动Bridge/Player/VideoFrames与控制API，确认两句各开播一次、累计PTS单调以及六项播放阶段指标。

迁移测试只检查MySQL精度DDL参数，SQLite分支无表重建；备份测试核对0002清单与实际库版本，因`tmp_path`不在项目`data/`目录已标记`skip`。未证明真实API吞吐、口型视觉、无声收尾视觉衔接或扬声器实际出声时间。


## 流式与动作完整性修正（2026-10-17）

setup_real允许注入支持流式方法的口型替身，供新增fMP4生命周期集成测试复用；默认替身保持完整MP4兼容测试，不调用外部API。新增`parallel`与`barrier`参数：可声明TTS替身支持并发，并用线程屏障验证多句合成确实同时开始，同时保持发布顺序断言。

完整MP4静音收尾测试参数化GFPGAN开启/关闭，同时断言options.gfpgan透传及完整动作出口；不验证真实增强模型的效果或性能。

## 待机解码器误开播回归（2026-10-17）

新增Bridge级回归：待机仍在播放、staged已创建但未激活时，`start_pending_video`不得把`video_mode`提前置为task；待机解码器发出ready只能更新待机状态，不能调用`player.offer`。即使`video_mode`被误置为task，只要staged尚未激活，`video_ready`也拒绝用旧解码器开播。使用FakeFrames隔离真实视频和MuseTalk，验证的是工作台本地解码器选择，不证明真实渲染时序。

## 预开下一句与待机指标（2026-10-18）

Bridge回归补充当前句播放且下一句入口等于当前句出口时提前创建staged解码器、`staged_ready`在当前句未结束时不切换，以及真正开播时才补记`boundary_wait`/`decode_startup`。`test_workbench_consumes_each_sentence_once_with_local_timestamps`继续要求六项播放阶段指标，并允许指标属于current或next任务。待机选择回归验证后端记录实际片段。均为软件时钟替身，不证明真实声卡或模型吞吐。

## 任务激活后被待机覆盖回归（2026-10-18）

新增`test_workbench_does_not_restart_idle_after_staged_task_activates`：模拟待机片段在本帧结束、staged已就绪并激活的同一时序，断言`task_id`和`video_mode='task'`保持、`staged_video`清空、`player.offer`只发生一次且`start_idle`不再调用。该用例对应现场“只有声音、人物不动、10.04秒后缓冲超时”的本地状态，使用FakeFrames隔离真实视频与MuseTalk。

新增`test_workbench_returns_to_idle_after_playback_failure`：`fail('流式口型缓冲超时')`后断言任务编号清空、视频模式恢复`idle`、启动待机片段、残留弹幕清空且不调用`video.stop()`；随后收到`faulted`会话状态时仍保持待机并保留解码器。验证的是故障后的本地画面回退，不改变服务端任务失败事实。

新增`test_workbench_playback_queue_labels_video_kinds`：待机播放时队列项标记为`待机`；当前流式句段与下一条纯静音句段分别标记为`口型`、`衔接`，并区分`当前播放`与`待播`。该用例只验证队列标签映射，不证明真实播放时序。

## 回答与渲染队列（2026-10-18）

新增`test_next_message_accepted_while_current_still_generating`：当前流式任务只发布部分句段时提交第二条弹幕，`tick`仍接纳为等待任务，并断言回答队列候选计数归零。新增`test_prepare_queue_accepts_multiple_waiting_tasks`：当前任务未结束时连续提交4条弹幕，等待队列按`prepare_slots`接纳3条、第4条仍为候选；三条任务的`depends_on`依次指向当前任务和前一条，结束会话时全部等待任务被取消并清空队列。验证的是接纳与生命周期，不证明真实LLM/TTS并发或GPU吞吐。

## 时长贴合与跨回复预载（2026-10-18）

更新完整动作收尾测试：完整动作仍播放到合法出口，但语音结束后的底片按`fit_speed_max`本地加速，语音段速度保持1.0。新增`test_minimize_tail_prefers_close_duration_and_accelerates_tail`：3.68秒语音在4秒和10秒素材中选择4秒素材，尾段按1.3倍加速，计划终点与语音终点相差小于0.5秒。新增`test_fit_speed_caps_overlong_asset_tail`：仅有10秒素材、5.12秒语音时语音段速度1.0，尾段被限制在1.3倍，尾部小于4秒，验证只加速底片且未截断。

新增`test_workbench_preloads_next_reply_without_idle_when_pose_matches`：当前回复最后一句`final=true`、下一条回复首句姿态一致时，`prefetch_next`下载并预开独立`next_staged`；下一条成为current后`update_stream`直接接管，`task_id`切换到下一条、`idle_clip`为空、预载字段清空。FakeFrames隔离真实解码，验证的是工作台交接状态机，不证明真实MuseTalk预载时延。

## 回复边界与短衔接待机（2026-10-18）

新增`test_wait_generation_returns_after_previous_reply_submitted`：构造`streaming=true、planning_complete=true、generation_complete=false`的上一条任务，`wait_generation`在0.5秒内返回而不是继续等待渲染；若退回旧逻辑会在超时后抛`InterruptedError`，用例可稳定失败。

新增`test_workbench_prefers_shortest_transition_while_bridging`：状态中存在当前任务时，`start_idle`从10秒`idle`和1.2秒`transition`中优先选择1.2秒过渡片段，验证等待下一句时的短衔接策略；普通待机仍走原有避重随机。该用例使用FakeFrames/空回调，不加载真实视频或MuseTalk。

## 原片音效回归

逐句发布断言playback_audio对象随media_chunks保留；待机恢复测试使用替身PCM并等待Qt异步回调，保持任务预开解码与待机隔离验证。真实设备未覆盖。


## 安静待机回归适配

播放失败后恢复待机的测试不再替换asset_pcm，因为待机按新规则生成零PCM；继续验证实际失败状态、任务清理和画面恢复。

## 待机跨姿态回路回归（2026-10-27）

新增`test_workbench_idle_uses_reachable_transition_after_stable_cycle`：当前姿态的稳定待机已出现在`idle_recent`时，`start_idle`选择能落到另一稳定待机姿态的过渡片段，而不是永久重复同姿态片段。

新增`test_workbench_idle_skips_dead_end_and_repeats_only_legal_path`：终点没有任何素材起点的过渡不进入候选；只有唯一合法待机且被标记为上一片段时仍允许重复，并断言未报回路缺失。两项均使用FakeFrames和空加载回调，只验证工作台候选与姿态推进逻辑，不证明真实视频播放或目标机连续性。

新增`test_workbench_idle_targets_pending_task_entry_pose`：存在待播任务且当前姿态不等于任务首段入口时，`start_idle`优先选择终点等于任务入口姿态的过渡，而不是继续在稳定待机间避重；验证任务已就绪但姿态未收口时不会长时间游走。该用例同样不加载真实视频或MuseTalk。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。

## 本地事件与总期限兼容（2026-10-28）

阶段事件精度/脱敏和待机选片日志改经Database.events及事件API核对，并明确断言generation.stage不再存在于业务Event表；既有FLOAT(53)历史DDL检查保留。播放指标详情、WebSocket及逐句消费语义继续验证。 验证结果见当前实施状态，目标机真实效果另验收。


待播背压回归将模型总期限缩短至50ms，验证正常排队150ms仍可继续发布和消费，不误用生成总期限。
