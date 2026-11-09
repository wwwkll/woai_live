# sound_prompt.py - 把简短声音需求转换成音频工作流提示词

代码路径：`backend/drama/sound_prompt.py`。适用业务版本：v1.3。状态：已实现；依赖已绑定的语言模型场景。

## 职责与需求依据

外部写作模型只写简单的声音需求；平台在本机调用语言模型，把需求、类别、用途、剧情作用和目标时长转换成音频工作流需要的最终提示词 JSON。依据：[声音设计与音频生成方案](../../../版本/v1.3/技术方案/声音设计与音频生成方案.md)。

只处理配乐、环境底声和后配音效；后配对白、旁白和画内同步事件声不走这里。

## 入口与输入输出

- `SoundPromptService(service, llm_services)`：持有短剧服务和语言模型服务。
- `generate(db, episode_id, clip_id)`：读取声音方案和片段，取出音频画布的系统提示词，调用语言模型，解析 JSON，把结果写回片段并返回片段与工作流编号。
- `_system_prompt(workflow, category)`：配乐直接使用画布系统提示词；环境底声和后配音效追加“非音乐音效”覆盖指令，要求以 `TrackType: SoundEffect, VocalType: None.` 开头。
- `_user_prompt(plan, clip)`：把类别、名称、用途、剧情作用、时间位置、目标时长和原始需求拼成用户消息。
- `_parse_json(content)`：容忍代码块围栏，提取 JSON 对象。

## 处理流程与约束

1. 场景优先取“声音提示词”（`sound_prompt`），未绑定时回落到“审核”（`review`）；两者都没有时返回可读错误。
2. 最终提示词缺少 `Length:` 时自动补目标时长；配乐缺少 `BPM:` 时尝试补 JSON 里的 BPM。
3. 写回片段字段：`audio_prompt`、`audio_prompt_json`、`audio_prompt_at`、`audio_prompt_model`、`audio_prompt_workflow`、`generation_status=planned`，并清空生成错误。
4. 当前音频工作流只允许 150 秒以内；超出按 150 秒生成。
5. 不覆盖已采用音频，只更新提示词；真正生成由队列执行。

## 验证与限制

覆盖逻辑由 `tests/test_drama_v12.py` 的声音生成队列用例间接验证（无提示词时进入准备阶段）；语言模型调用本身未做在线验证，需要目标机绑定“声音提示词”场景后联调。提示词质量与 Stable Audio 的实际听感待验收。
