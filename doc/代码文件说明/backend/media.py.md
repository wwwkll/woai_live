# media.py

代码路径：`backend/media.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

受管视频探测、任意视频的25fps规范化代理、实际首尾帧提取与参考图片标准化。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

imageio-ffmpeg内置FFmpeg以参数数组调用，不拼shell；probe解码首帧读取尺寸/帧率/时长；endpoint按有效区间提PNG；image用Pillow限像素、缩略后编码PNG进入BlobStore。

`VIDEO_SUFFIXES`列出允许导入的常见容器。`RESOLUTIONS`/`RESOLUTION_LABELS`定义统一分辨率预设：`original`不缩放，`1080p/720p/540p`分别等比适配 1920×1080、1280×720、960×540；`resolution_box`同时解析`custom:宽x高`（2～99999像素），`resolution_label`生成显示文本。`normalize(source,target,timeout=900,resolution='1080p')`把可解码视频转成对应代理：恒定25fps、H.264、yuv420p、无音轨、faststart，保持比例不拉伸。帧率转换使用FFmpeg `fps=25`，通过复制/丢弃最接近时间戳的帧实现，不做混合插帧；例如23fps转为25fps时每秒约补2帧，时长和音画关系保持不变。超时或FFmpeg失败返回明确错误，不静默使用未规范化文件。

## 验证与限制

媒体限制为最长3600秒、帧率≤240、画布≤3840×2160；提帧30秒超时。真实合成MP4导入、裁剪、端点API测试通过。新增23fps MP4和24fps MOV导入回归，验证代理为25fps、帧数按25fps重算且原片元数据保留。

probe已改用PyAV视频轨帧数与帧率计算源时长，先解码首帧确认媒体可读；轨道未声明帧数时计数实际解码帧。不能再用含音频的容器时长乘fps推算帧数，避免002实际241帧却被估为242的末帧越界。导入与裁剪回归已覆盖；旧素材元数据在runtime_media生成快照中重新核对，不静默改写数据库历史版本。

规范化不改变原片；导入时由后台流水线执行，用户切换统一分辨率时会从原片重新生成对应代理。旧分辨率代理保留，大文件或4K素材会增加转码耗时。新增720×1280竖屏回归：1080p预设得到608×1080，原始分辨率得到720×1280。



## 场景与白平衡

normalize新增可选color参数，通过固定RGB LUT执行线性通道增益，并明确输入矩阵、输出BT.709 limited与sRGB传递标记；无color保持原规范化行为。image改用color_matching.standard_image，在缩略/入库前EXIF转正、ICC转换并拒绝透明背景，保存color_space=srgb。编码后效果由独立解码检查，不能只检查标签。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。
