# workflow.py - 编译短剧 v4 工作流并注入提示词与参考

代码路径：`backend/drama/workflow.py`。适用业务版本：v1.1。状态：已实现；真实提交待验收。

## 职责与需求依据

读取分镜段登记的 MiniMax H3 v4 画布，复用直播工作流编译器生成 API 图；只注入短剧业务字段：提示词、时长、Picture/Audio 参考、输出前缀、分块数和缩放。ComfyUI 节点图由用户管理，平台不改结构。

依据：[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)第 5 节。

## 入口与输入输出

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
