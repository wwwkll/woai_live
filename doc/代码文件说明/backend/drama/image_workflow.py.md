# image_workflow.py - 编译生图执行图并解析工作流配方

代码路径：`backend/drama/image_workflow.py`。适用业务版本：v1.3。状态：已实现；真实 ComfyUI 待验收。

## 职责与需求依据

新提交入口识别并排除已停用的 Flux.3 Klein 档案，不改动旧工作流文件或历史任务。[v1.6.2 生图目录](../../config/drama-image-workflows.json.md)提供内置 H3-Image、千问改机位图，按稳定编号读取具体图模板。白模深度或场景底图从首图编码初始 latent；千问仅接一张底图，缺省采用工作流自己的像素和比例。H3-Image API 图走原生条件节点，按实际文件顺序挂接 `LoadImage`，保留子目录。旧画布仍走原编译入口。

多图输入按工作流配置的 LoadImage 节点注入，并检查节点存在且接线。旧单图模式继续沿用原有入口。

读取文生图、图生图、参考生图三种 FLUX.3 Klein UI 画布，展开子图，注入提示词、参考图和 16:9/2 百万像素参数，生成可提交给 ComfyUI 的 API 执行图。依据：[ComfyUI生图接入方案]()。

不修改用户源工作流文件；不负责提交、回收或素材入库。

## 入口与输入输出

H3-Image 的潜空间尺寸按 16 像素对齐。要求指定成品尺寸时，先将模型输入宽高向上对齐，再在保存前居中裁到指定宽高。整除 16 时直接保存。

- `load_workflow(meta, store, source_root)`：按对象存储键或来源路径读取 JSON，返回工作流和 SHA256。
- `inject(workflow, prompt_text, negative_prompt, reference_name, megapixels, aspect)`：在 UI 画布上写入 Prompt、Negative、LoadImage、16:9、2.0 百万像素，并强制关闭本地 Prompt Upsampler；负面节点在顶层时按其数值控件写入，在子图画布内（文生图、图生图的 Negative Prompt 编码节点）时按标题识别并写入子图定义，展开后随节点一起进入 API 图。
- `expand_workflow(workflow)`：展开 `definitions.subgraphs`，返回扁平节点、输入连线、常量和子图输出映射。
- `compile_image(workflow, info, overrides=None)`：从 SaveImage 反向遍历可达节点，生成 API 图；`overrides` 按节点类型替换模型文件名，并在提交前校验下拉值是否已安装，缺模型时直接报出可用值。
- `randomize_seeds(graph, seed=None)`：向 KSampler 和 RandomNoise 写入传入的固定种子。没有传入时保留原有随机种子行为，供声音生成沿用。

## 处理流程与依赖

1. 子图实例的输入边界（来源槽位 -10）映射到实例输入；实例控件值作为常量写入内部节点。
2. 子图输出边界（目标槽位 -20）映射回外部消费方。
3. 名为 Prompt Upsampler 的子图整体旁路，输出直接取 prompt 输入，不执行本地大模型。
4. 节点类型和必填参数用 ComfyUI `/object_info` 校验；缺节点或必填参数直接拒绝，不猜参数。
5. 旁路模式节点按同类型单输入重新接线；关闭节点若在成品链路上则拒绝。
6. 只有 `widgets_values` 的旧画布按 schema 位置回填；带 `control_after_generate` 的控件（如 KSampler 的 seed）会额外消费一个控制值，避免后续步骤、采样器和调度器错位。
7. 动态下拉（`COMFY_DYNAMICCOMBO_V3`，如参考图多潜空间节点的“保持原分辨率/resize”）选中项下的嵌套控件紧跟下拉值保存；编译时按“下拉名.子控件名”写入 API 图，画布没有保存子控件值时用 schema 默认值补齐，避免选中 resize 却漏传像素数被 ComfyUI 拒收。

## 约束、异常与日志

- 工作流缺失、JSON 非法、缺 SaveImage、循环连线、缺节点、缺必填参数时抛 `ImageWorkflowError`。
- 不写绝对路径、不记录提示词全文。
- 只支持三类已核对 FLUX 画布；结构变化时拒绝，不静默猜映射。

## 验证与限制

`tests/test_drama_image_workflow.py` 覆盖最小子图展开、Upsampler 旁路、三份真实画布的注入与编译。真实 ComfyUI `/object_info`、显存和生成效果待目标机验收。

## 2026-11-23 增量（中文编码兼容）

- 画布 JSON 按 UTF-8 优先、GB18030 兜底解码；GBK 存的画布不再误报非法 JSON。

## 工作流分辨率与底图预处理

`image_output_size` 优先保留固定规格，非固定配方允许成对指定宽高，未指定时取模板默认，不读项目格式。H3 常规模板默认 2560×1440，千问不覆盖工作流内置像素口径。全景和人物定妆保留各自固定尺寸。

`image_repaint_base_slot` 决定唯一需加噪的输入位置。场景底图加改人、同机位续帧、定妆换装和千问改机位保留第 1 张为底图；参考生图按明确标记定位（单图缺省按底图，仅借风格须明确标注）。给选中的输入副本以固定种子叠加轻噪，其他参考和原素材保持不变；白模、全景、拼图和纯文生图不经过这一步。隔离测试验证配置和执行图，不代表真实目标机已经出图。
