# start_tts_compat.py - 以禁用内存映射方式启动TTS服务的兼容启动器

代码路径：`scripts/start_tts_compat.py`。适用业务版本：v0.5（MVP）。状态：本机TTS依赖兼容启动器。

## 职责与依据

真实短回复暴露现有环境在Transformers加载safetensors权重时触发torch_cpu.dll访问冲突。该脚本使用已安装库支持的disable_mmap参数，以进程内适配绕过权重内存映射，不编辑第三方源码、安装包或模型权重。依据为故障栈与本机Transformers的from_pretrained加载参数，不将推测视为已修复；实际生成结果见版本测试报告。

## 入口与处理

必须由已有TTS专用Python环境运行。位置参数service为已有tts_service_fast.py路径，其余参数原样转交服务；不存在路径立即拒绝。导入Qwen3TTSModel后仅为本进程包装from_pretrained，强制disable_mmap=True，默认HF_DEACTIVATE_ASYNC_LOAD=1，然后runpy加载原服务并调用其main。可选 --release-on-evict 在显存管理器切换模型时调用原_release_all并回收GC/CUDA缓存，不把TTS权重保留在CPU；增加重新加载次数，用于本机提交内存不足的联调。服务仍沿用原模型、音色、端口、鉴权与显存管理器，不在控制服务环境安装模型。

## 限制与异常

禁用mmap会增加加载时RAM占用和耗时；库不支持该参数时应明确失败，不能静默回退到会崩溃的加载方式。首次加载、音色效果、显存竞争与完整部署包仍需实测。退出清理由原服务负责；该适配不修改持久配置，不构成第三方版本锁或完整安装方案。

本轮验证：关闭异步和限制线程仍不能加载原1.7B；禁用mmap的0.6B曾成功生成，但常驻进程资源仍影响MuseTalk加载。最终成功路径改用tts_low_memory.py每条退出模型子进程。本脚本保留为兼容排查入口，不作为当前运行服务。

