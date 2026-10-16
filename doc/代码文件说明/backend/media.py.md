# media.py

代码路径：`backend/media.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

受管MP4探测、实际首尾帧提取与参考图片标准化。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

imageio-ffmpeg内置FFmpeg以参数数组调用，不拼shell；probe解码首帧读取尺寸/帧率/时长；endpoint按有效区间提PNG；image用Pillow限像素、缩略后编码PNG进入BlobStore。

## 验证与限制

媒体限制为最长3600秒、帧率≤240、画布≤3840×2160；提帧30秒超时。真实合成MP4导入、裁剪、端点API测试通过；当前帧映射按名义帧率，VFR标准化与完整源PTS映射尚未实现。

