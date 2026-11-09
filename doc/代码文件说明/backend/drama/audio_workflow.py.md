# audio_workflow.py - 读取音频画布、注入提示词与时长并编译执行图

代码路径：`backend/drama/audio_workflow.py`。适用业务版本：v1.3。状态：已实现；真实音频生成待验收。

## 职责与需求依据

把 Stable Audio 类纯音乐/声音工作流从 UI 画布编译成 ComfyUI API 执行图，并在提交前写入平台生成的最终音频提示词、目标时长和输出前缀。依据：[声音设计与音频生成方案](../../../版本/v1.3/技术方案/声音设计与音频生成方案.md)。

不负责调用语言模型、判断声音类别或回收音频；这些在声音提示词服务和生成队列里完成。

## 入口与输入输出

- `load_audio_workflow(meta, store, source_root)`：按对象存储键或本地路径读取画布 JSON，返回工作流和 SHA256。
- `extract_system_prompt(workflow)`：读取画布里的系统提示词原文，供平台内部语言模型把简短声音需求转成最终提示词。兼容三种来源：带“系统提示词/音乐规划”标题的多行文本、包含 `TrackType:` 或 `stable_audio_prompt` 的文本，以及把多类别提示词放在一个 JSON 字符串里的画布；都找不到时取最长的一段说明文本。
- `inject_audio(workflow, prompt_text, duration_seconds, negative_prompt, filename_prefix)`：断开正向文本节点原有连线，写入最终提示词；写入 `EmptyLatentAudio.seconds`；把 `SaveAudioAdvanced` 的输出前缀设为 `filename_prefix`、格式设为 `flac`。时长限制在 1～150 秒。
- `compile_audio(workflow, info, overrides=None)`：复用生图编译器，成品节点类型改为 `SaveAudioAdvanced`，并重新随机采样种子，返回 API 图、成品节点和实际时长。
- `workflow_checksum(workflow)`：画布内容校验和。

## 处理流程与约束

1. 优先读取 `widgets_values_named`；旧画布只有 `widgets_values` 时按位置读取第一个文本值。
2. 正向节点优先取文本以 `TrackType:` 开头或包含 `Music` 的 `CLIPTextEncode`；没有类别标记时选文本输入未连线、可直接覆盖的节点。
3. 找不到可注入节点时抛 `ImageWorkflowError`，不提交画布。
4. 画布同时带 Stable Audio 和 ACE-Step 两条成品分支时，默认只保留名称含 `stable` 的成品节点；未选中的成品节点改类型，不参与编译，避免未安装的 ACE-Step 模型让整张图失败。
5. 时长节点若被表达式或浮点节点连线，先断开再写入目标时长，确保平台时长生效。
6. 时长上限 150 秒；超过时写入前截断，入队阶段还会提前拒绝，避免到 ComfyUI 才爆显存。

## 验证与限制

`tests/test_drama_image_workflow.py::test_audio_prompt_injection_and_compile` 覆盖提示词与时长注入、150 秒截断、成品节点识别和 API 图编译。已用本机真实画布 `纯音乐生成stable audio 3&AceStep 1.5XL.json` 和 ComfyUI `/object_info` 编译出 10 个 API 节点，并真实生成 8 秒 FLAC（实际 7.99 秒、约 442KB）；长音频、接近 150 秒的显存占用和音质仍需验收。
