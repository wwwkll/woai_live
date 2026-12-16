# drama-image-workflows.json - 登记 v1.6.2 内置生图路线及图模板

代码路径：配置 config/drama-image-workflows.json，后端由 backend/drama/image_workflow.py 读取。
需求依据：[生图路线总览](../../版本/v1.6.2/生图流程/Reference/生图路线总览.md)、[规划判定](../../版本/v1.6.2/生图流程/正式提示词/规划判定.md)、[MCP 接口需求](../../版本/v1.6.2/生图流程/MCP接口需求.md)和[H3-Image 工作流](../../版本/v1.6.2/生图流程/Reference/H3Image工作流.md)。

- workflows 为当前模板列表。id 是传给正式图片需求的稳定编号，version 是任务锁定的工作流版本，gen_mode 是生成形式，routes 是适用路线。min_references、max_references 限制参考图张数；fixed_size 声明全景和定妆照的固定规格，default_size 声明常规 H3 的 2560×1440 默认规格。
- graphs 保存 H3-Image 基础 API 图和千问改机位 API 图。白模出空景底图将深度图编码为初始 latent；场景底图加人先生成不改变原素材的加噪副本，再同时注入参考与底图 latent。
- 千问改机位采用 H3-Image 工作流说明第 12 节指向的本机 Qwen 2.1 Turbo 图构建方案：一张底图、负面提示留空。NextScene 备选链不与该图混用，也不作为模型缺失的自动回退。
- 平台在读取时合并内置模板与现有数据库档案，不往运行库登记副本、不删除历史 Flux。新提交不选停用的 Flux.3 Klein；存量任务按已冻结的编号和版本读取。
- MCP 备图预检、正式登记和插件派工共享可选工作流列表。可从已明确的路线和生成形式推导唯一内置模板；无法唯一选中时由作者明确指定，不从提示词或旧任务猜选。

验证使用图编译回归及本机 ComfyUI 节点和模型枚举，只确认接口条件；不等同于实际出图验收。

- repaint_base_policy 为 first 时只有图 1 加轻噪；为 marked 时在实际传入图中选择唯一标记的底图，明确全部只借风格则不加。缺省不在参考图文件中加噪。模板配方改变时递增版本，不将正在排队的旧配方替换成新配方。
