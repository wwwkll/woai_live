# workflow.py - 编译短剧工作流并衔接一采二采声音

代码路径：`backend/drama/workflow.py`。适用业务版本：v1.1。状态：已实现；2026-11-10单条真实一采二采图链路通过，音轨逐样本及编码帧一致；业务候选回收本轮未做真实写入，视听观感待样片验收。

## 职责与需求依据

生成校验与执行接收视频任务入队时保存的单次时长上限，旧任务默认 10 秒。

读取分镜段登记的 MiniMax H3 v4 画布，复用直播工作流编译器生成 API 图，注入提示词、时长、Picture/Audio 参考、输出前缀、分块数和缩放；显式启用声音策略时在编译副本装配声音重采与一采二采交接，不覆盖用户源画布。

依据：[v1.1 技术方案]()第 5 节。

## 入口与输入输出

2026-11-10声音接入：工作流档案的`shared_params.h3_audio_pipeline`显式设为`{version:1, reference_seconds:0.5, audio_steps:20}`时，`load_workflow`将策略附到本次画布副本；`compile_template`核对新增节点后调用`h3_audio.configure_graph`装配声音支路。旧存储对象与段级自定义画布不被覆写，但同档案段在编译时采用该声音策略；未启用的档案保持原链路。未知策略版本或参数拒绝处理。

启用后，一采八步视频之后由无加速底模二十步重采声音，解码并保存最终画面与声音latent。一采成片用该最终声音；二采从保存结果还原，最终合成只解码保存的声音latent，忽略二采采样产生的声音，不执行一采/声音重采。渲染后裁去无输出依赖的支路，声音种子与本次随机噪声种子一致。参考音频强制为`reference_only`且不选择原音轨驱动，不以文字声明替代节点设置。

旧档案二采声音解码输入也改接加载的中间结果，避免旧音频支路依赖一采采样。原画布、参考、提示词、原二采采样/放大设置均保留；不能把这一兼容修正当作所有旧素材效果已验收。

- `load_workflow(segment, store, source_root, profile=None)`：优先读取分镜段登记的画布，其次读取工作流档案里的模板，返回工作流和 SHA256。
- `profile_for(segment, profiles)`：分镜段绑定了档案就用该档案；未绑定且只有一个启用档案时用该档案；绑定了但不存在则报错。
- `compile_template(workflow, client)`：调用 `compile_workflow(..., require_combat=False)`，短剧画布不要求武打 LoRA 组。
- `reference_inputs(prompt, assets)`：把提示词槽位整理成 `ref_image_N/ref_audio_N` 和 ComfyUI 输入文件名；`Picture N`/`Audio N` 旧别名会转成机器名，同名槽位优先使用机器名那份。
- `render(template, prompt_text, duration, refs, output_prefix, megapixels, n_tiles, scale, stage, latents)`：生成可提交的 API 图；`stage=pass1` 时只保留一采成片并追加两个保存 latent 的节点，`stage=pass2` 时移除一采成片、用两份 latent 还原后放大精修；`full` 保留整图。
- `validate(...)`：提交前检查时长、提示词、参考槽位和 `refine_seams`。
- `chunk_count(duration)`：1～5 秒 1 块，6～7 秒 2 块，8～10 秒 3 块；渲染时同时把分块开关打开，只改块数不会生效。

## 处理流程与依赖

1. 分镜段保存的工作流元数据包含 `media_key`、`source_path`、`checksum`。
2. 编译时用 ComfyUI `/object_info` 校验节点类型和必填参数。
3. 渲染时清空历史 `gh_state_json` 和所有参考槽位（只匹配 `ref_image_N`、`ref_audio_N`、`ref_video_N`），再按本段实际引用写回；`ref_image_size` 这类同前缀的控件参数必须原样保留，否则 ComfyUI 会以“值不在可选项内”为由拒绝整张图。
4. 节点 12/207 输出前缀按项目、集、段、提示词生成；RandomNoise 每次重新取种子。
5. 分块和缩放用于 OOM 降级：`n_tiles` 先增，`mode.scale` 再降；`refine_seams` 始终保持 True。

## 约束、异常与日志

- 工作流缺失、结构变化、参考槽位不存在或素材没有 ComfyUI 输入名时抛 `WorkflowError`。
- 单段时长必须在 1～10 秒；不允许关闭 `refine_seams`。
- 不修改用户源工作流文件，不写绝对路径到提示词。

## 验证与限制

已用本机 ComfyUI `/object_info` 实际编译第一集 v4 画布：44 个画布节点编译为 23 个 API 节点，节点 185 为输入、207 为输出，参考图/声音和 5 秒时长注入正确。真实生成、二采 OOM 和目标机参数一致性待验收。

## 2026-11-23 增量（中文编码兼容）

- 画布 JSON 按 UTF-8 优先、GB18030 兜底解码；GBK 存的画布不再误报非法 JSON。


视频执行图缺省保留画布中的画幅、一采像素和二采倍率；只有显式试跑参数或已存在的显存不足处理才覆盖相关值。对已排队且无新版标记的旧任务，兼容原来的平台参数。离线回归使用非默认工作流参数来区分复制模板和平台静默覆盖。
