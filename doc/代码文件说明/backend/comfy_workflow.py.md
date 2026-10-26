# comfy_workflow.py

代码路径：`backend/comfy_workflow.py`。适用v0.5，[需求](../../版本/v0.5/业务需求/ComfyUI视频生成队列需求.md)、[方案](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)。后端实现，真实生成未验收。

`load_workflow`读取本地用户画布及SHA256；`compile_workflow`以画布和当前object_info为输入返回API图、输入/输出节点及批量语义；`render_workflow`绑定有效剧本、上传后的首尾文件标识和每次独立随机种子，返回独立图，不修改原画布。

只适配已核对的MiniMax GH二采图，解析Get/Set、滑块、旁路和实际依赖；保留12及207输出链，关闭267～270武打组补丁，保留275去油及其他采样参数。清除旧媒体及GH序列化状态，保留ref_image_size，防止旧DOM状态覆盖新输入。VHS格式控件与动态mode.scale单独保留。工作流节点变化、缺失必需参数和无法安全旁路均ValueError，不猜测替代。

时长为2～30秒整数；同剧本首尾图和编码输入完全相同，每次（含首个）以secrets.randbits(64)随机填入RandomNoise种子，忽略画布Fixed/Random网页控件；不改模板原种子。无网络提交、模型加载、日志或后台线程。被ComfyQueue调用，tests/test_comfyui.py验证原参数、虚拟图解析、武打关闭、旧状态清理、时长和输入缓存一致性。实际API执行与图像效果待真实任务验收。
