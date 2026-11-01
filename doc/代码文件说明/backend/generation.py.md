# generation.py - 按台词与音色合成音频并编排逐句表演与口型任务

## 实际语音超长返修

generate新增可选repair，未传入时保留独立生成边界。仅捕获SpeechCapacityError，提供当前未发布原句段、容量与实际资产给控制器；组模式可改意图和文本，链模式把参考路径每节点实际成员锁入内存副本的_locked_asset_ids。缩写后重新规划也不能换成员，原链快照不改。只改选组时复用原音频及样本数，文本／语音属性改变时重新speech并复核取消；samples、总count、audio_start和lip_jobs按最终音频重新计算。前置无声动作和已处理前段不返修，匹配成功调用accepted后才交给媒体层。依据[超长返修方案](../../版本/v0.5/技术方案/语音超长反馈与重新生成方案.md)，验证见test_speech_repair；真实质量待验收。

句段可选tts_instruct仅传给models.speech，保留在输出句段；缺省继续三参数调用以兼容旧适配。plan仍只使用原emotion/action，语气文字不参与评分。test_multi_action验证语气逐段传递且同种子计划与原逻辑一致；真实听感待验收。

代码路径：`backend/generation.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

可脱离弹幕与展示层调用的表演生成模块。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

PerformanceRequest包含配置版本、音色、句段、起止状态与随机种子；PerformanceEngine.generate调用注入的speech后端、写音频对象，按真实样本数调用同一编排器，返回segments/plan/lip_jobs/sample_count。lip_jobs按TTS句段切分，每句帧数与音频样本严格对齐，供逐句送口型与逐句缓冲。

## 验证与限制

取消在句段边界及规划前检查，迟到结果由业务层再校验。独立调用测试不创建会话/任务或记忆。PerformanceEngine按每段动作/情绪与实际音频时长逐次调用编排器，支持段前before无声动作，维护真实姿态、近期成员与使用次数。中间句不强制回待机，末句根据return_to_end收尾；相邻姿态不匹配拒绝计划。逐句lip_jobs的帧数与音频对齐，静音不计入语音样本；真实口型仍由runtime_media逐句生成后播放。

## 编排输入与近期片段（2026-10-17）

PerformanceRequest 新增 recent（最近3个主体片段），并把当前句段的 emotion 与 action 一起传给plan。start/end由Service按会话游标和冻结结束姿态提供；previous_asset_id继续阻止逐句直接重复不允许自循环的素材。独立调用默认仍返回完整表演结果，不推断已经完成句内流式。

`generate`新增可选 `precomputed`：调用方传入已合成并写入BlobStore的音频对象与样本数时，不再调用TTS或重复存储，只按同一句段顺序完成编排。runtime_media的云端TTS并发预取使用该入口；未传入时保持原逐句合成行为。

## 逐句提前开播与阶段诊断（2026-10-17）

PerformanceRequest 增加 previous_asset_id，跨句保护禁止自行回绕的素材；generate支持minimize_tail、fit_speed_max和report可选参数，编排阶段以单调时钟记录耗时。fit_speed_max透传给plan，只影响语音结束后底片尾段的本地加速上限，口型段保持原速。独立调用默认仍返回完整表演结果；真实逐句发布由runtime_media和Service负责，不能由lip_jobs存在推断已经句内流式。

## 视频组与加权评分（2026-10-19）

PerformanceRequest新增可选scoring配置快照，generate透传给plan。请求action支持组意图；返回时间线保留组编号和两层评分证据。独立调用缺省使用默认权重；不从播放设备推断已播。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。

多段增量依据：[多段台词与动作编排方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)。PerformanceRequest.return_to_end缺省true；plan.speech_start/end为整条发声外包区间，audio_start含真实无声间隔，lip_jobs逐句保存PTS而非把空隙当语音。长于2秒的句间间隔记录degraded。专项tests/test_multi_action.py，真实模型与目标机未验收。


## 视频链接入

PerformanceRequest新增缺省空tuple的chains快照，逐段plan传入冻结链目录。原TTS、音频样本、split_speech和完整尾段仍由同一引擎处理，不新增媒体生成分支。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
