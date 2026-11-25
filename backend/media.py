"""FFmpeg 受管视频探测、有效片段端点；不读取客户端绝对路径。"""
import io
import re
import subprocess
import tempfile
import shutil
import time
from pathlib import Path
import imageio_ffmpeg
import av
from PIL import Image


def ffmpeg():
    return imageio_ffmpeg.get_ffmpeg_exe()


def _decode_tool_output(raw):
    """外部工具报错按 UTF-8 优先、GB18030 兜底解码；中文 Windows 下 ffmpeg 常输出 GBK。"""
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('gb18030', 'replace')


VIDEO_SUFFIXES = {'.mp4', '.m4v', '.mov', '.mkv', '.webm', '.avi', '.wmv', '.flv',
                  '.mpeg', '.mpg', '.mts', '.m2ts', '.3gp', '.ogv'}

# 统一分辨率预设：原始不缩放；其余按横屏基准尺寸等比缩放，不拉伸。
RESOLUTIONS = {
    'original': None,
    '1080p': (1920, 1080),
    '720p': (1280, 720),
    '540p': (960, 540),
}
RESOLUTION_LABELS = {
    'original': '原始分辨率（不缩放）',
    '1080p': '1080p（适配1920×1080）',
    '720p': '720p（适配1280×720）',
    '540p': '540p（适配960×540）',
}


def resolution_box(value):
    """预设或 custom:宽x高 转成等比适配框；original 返回 None。"""
    if value in RESOLUTIONS:
        return RESOLUTIONS[value]
    if isinstance(value, str) and value.startswith('custom:'):
        try:
            width, height = value[7:].split('x', 1)
            width, height = int(width), int(height)
        except (TypeError, ValueError) as exc:
            raise ValueError('自定义分辨率格式非法') from exc
        if not (2 <= width <= 99999 and 2 <= height <= 99999):
            raise ValueError('自定义分辨率超出允许范围')
        return width, height
    raise ValueError('不支持的分辨率：' + str(value))


def resolution_label(value):
    if value in RESOLUTION_LABELS:
        return RESOLUTION_LABELS[value]
    if isinstance(value, str) and value.startswith('custom:'):
        return value[7:].replace('x', '×')
    return str(value)


def normalize(source, target, timeout=900, resolution='1080p', color=None):
    """把任意可解码视频转成项目统一的25fps CFR H.264代理（无音轨）。"""
    box = resolution_box(resolution)
    if box:
        scale = (f"scale='min({box[0]},iw)':'min({box[1]},ih)':force_original_aspect_ratio=decrease,")
    else:
        scale = ''
    color_filter = ''
    if color:
        from .color_matching import lut_filters
        matrix = color.get('matrix', 'bt601')
        if matrix not in ('bt601', 'bt709'):
            raise ValueError('不支持的校色色彩矩阵')
        color_filter = (f'scale=in_color_matrix={matrix},format=gbrp16le,'
                        + lut_filters(color['gain'], color.get('transfer', 'srgb'), bit_depth=16) + ',')
    filters = f"{color_filter}fps=25,{scale}scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
    if color:
        # 编码器会读取帧级色彩元数据；仅命令行标记无法覆盖继承的BT.709传递函数。
        filters += (',scale=in_range=pc:out_color_matrix=bt709:out_range=tv,format=yuv420p'
                    ',setparams=range=limited:color_primaries=bt709:color_trc=iec61966-2-1:colorspace=bt709')
    command = [ffmpeg(), '-y', '-v', 'error', '-i', str(source), '-map', '0:v:0',
               '-vf', filters, '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
               '-pix_fmt', 'yuv420p', '-fps_mode', 'cfr', '-movflags', '+faststart', str(target)]
    if color:
        command[-1:-1] = ['-colorspace', 'bt709', '-color_primaries', 'bt709',
                         '-color_trc', 'iec61966-2-1', '-color_range', 'tv']
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('视频规范化超时，请缩短素材或提高导入超时配置') from exc
    if result.returncode:
        lines = _decode_tool_output(result.stderr).strip().splitlines()
        raise ValueError('视频规范化失败：' + (lines[-1][:200] if lines else '未知错误'))
    return probe(target)


def probe(path):
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1
        width, height = stream.codec_context.width, stream.codec_context.height
        fps = float(stream.average_rate or 0)
        decoder = container.decode(stream)
        # 以视频轨帧数计算时长，不能用包含原音轨的容器时长推算帧数。
        next(decoder)
        count = stream.frames or (1 + sum(1 for _ in decoder))
        duration = count / fps if fps else 0
        if not 0 < fps <= 240 or not 0 < duration <= 3600 or width * height > 3840 * 2160:
            raise ValueError('素材超出MVP媒体限制')
        return {'width': width, 'height': height, 'fps': fps, 'source_duration': duration,
                'duration': duration, 'frame_count': count, 'has_audio_track': bool(container.streams.audio)}


def reverse_video(source, target, *, start=0, end=None, timeout=900, cancelled=lambda: False):
    """磁盘暂存25fps原始帧后逐帧逆序编码；内存只持有单帧，不倒放音轨。"""
    import numpy as np
    info = probe(source)
    with av.open(str(source)) as source_container:
        source_context = source_container.streams.video[0].codec_context
        source_transfer = int(source_context.color_trc)
        source_primaries = int(source_context.color_primaries)
    end = info['duration'] if end is None else min(end, info['duration'])
    if not 0 <= start < end:
        raise ValueError('倒放裁剪范围无效')
    width, height = info['width'] // 2 * 2, info['height'] // 2 * 2
    frame_bytes = width * height * 3
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix='reverse-', dir=Path(target).parent) as temp:
        raw = Path(temp) / 'frames.rgb'
        if shutil.disk_usage(temp).free < frame_bytes * (int((end-start)*25)+2) * 1.2:
            raise ValueError('倒放暂存磁盘空间不足，请缩短素材或释放缓存磁盘空间')
        command = [ffmpeg(), '-y', '-v', 'error', '-ss', str(start), '-i', str(source),
                   '-t', str(end-start), '-map', '0:v:0', '-vf', f'fps=25,scale={width}:{height},setsar=1',
                   '-an', '-pix_fmt', 'rgb24', '-f', 'rawvideo', str(raw)]
        try:
            result = subprocess.run(command, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ValueError('倒放解码超时') from exc
        if result.returncode:
            raise ValueError('倒放解码失败：'+_decode_tool_output(result.stderr)[-200:])
        count = raw.stat().st_size // frame_bytes
        if not count or raw.stat().st_size % frame_bytes:
            raise ValueError('倒放帧数据不完整')
        with raw.open('rb') as handle, av.open(str(target), 'w') as output:
            stream = output.add_stream('libx264', rate=25)
            stream.width, stream.height, stream.pix_fmt = width, height, 'yuv420p'
            stream.codec_context.colorspace = 1
            stream.codec_context.color_trc = source_transfer
            stream.codec_context.color_primaries = source_primaries
            stream.codec_context.color_range = 1
            stream.options = {'crf': '20', 'preset': 'veryfast'}
            for index in range(count-1, -1, -1):
                if cancelled() or time.monotonic() > deadline:
                    raise ValueError('倒放已取消或超时，可重建缓存重试')
                handle.seek(index * frame_bytes)
                frame = av.VideoFrame.from_ndarray(np.frombuffer(handle.read(frame_bytes), dtype=np.uint8)
                                                  .reshape(height, width, 3), format='rgb24')
                frame = frame.reformat(format='yuv420p', dst_colorspace='ITU709',
                                       src_color_range='JPEG', dst_color_range='MPEG')
                frame.colorspace = 1
                frame.color_range = 1
                frame.pts = count-1-index
                for packet in stream.encode(frame): output.mux(packet)
            for packet in stream.encode(): output.mux(packet)
    return probe(target)


def endpoint(path, seconds, store):
    result = subprocess.run([ffmpeg(), '-v', 'error', '-ss', str(seconds), '-i', str(path),
                             '-frames:v', '1', '-vf', 'scale=320:-2', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
                            capture_output=True, timeout=30)
    if result.returncode or not result.stdout:
        raise ValueError('提取端点失败，请检查裁剪位置')
    return store.put(io.BytesIO(result.stdout), 10 * 1024**2)


def image(stream, store):
    try:
        from .color_matching import standard_image
        picture = standard_image(stream)
        picture.thumbnail((1280, 1280))
        output = io.BytesIO()
        picture.convert('RGB').save(output, 'PNG')
        output.seek(0)
        return {**store.put(output, 10 * 1024**2), 'color_space': 'srgb'}
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError('参考图片不可读取') from exc
