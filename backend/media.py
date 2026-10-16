"""FFmpeg 受管视频探测、有效片段端点；不读取客户端绝对路径。"""
import io
import re
import subprocess
import tempfile
from pathlib import Path
import imageio_ffmpeg
from PIL import Image


def ffmpeg():
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe(path):
    frames = imageio_ffmpeg.read_frames(str(path), pix_fmt='rgb24')
    try:
        metadata = next(frames)
        # 解码首帧，拒绝仅有伪容器头的文件。
        next(frames)
        width, height = metadata['size']
        fps = metadata['fps']
        duration = metadata['duration']
        if not 0 < fps <= 240 or not 0 < duration <= 3600 or width * height > 3840 * 2160:
            raise ValueError('素材超出MVP媒体限制')
        return {'width': width, 'height': height, 'fps': fps, 'source_duration': duration,
                'duration': duration, 'frame_count': max(1, round(duration * fps))}
    finally:
        frames.close()


def endpoint(path, seconds, store):
    result = subprocess.run([ffmpeg(), '-v', 'error', '-ss', str(seconds), '-i', str(path),
                             '-frames:v', '1', '-vf', 'scale=320:-2', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
                            capture_output=True, timeout=30)
    if result.returncode or not result.stdout:
        raise ValueError('提取端点失败，请检查裁剪位置')
    return store.put(io.BytesIO(result.stdout), 10 * 1024**2)


def image(stream, store):
    try:
        picture = Image.open(stream)
        if picture.width * picture.height > 20_000_000:
            raise ValueError('参考图片过大')
        picture.load()
        picture.thumbnail((1280, 1280))
        output = io.BytesIO()
        picture.convert('RGB').save(output, 'PNG')
        output.seek(0)
        return store.put(output, 10 * 1024**2)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError('参考图片不可读取') from exc
