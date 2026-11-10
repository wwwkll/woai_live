"""正式 H3 声音支路与只读参考副本；仅对显式启用的档案生效。"""
import contextlib
import copy
import subprocess
import tempfile
from pathlib import Path


POLICY_KEY = 'h3_audio_pipeline'
POLICY_VERSION = 1


def configure_graph(graph):
    """保留 GH 视频采样，另用未加速底模重采声音。"""
    graph = copy.deepcopy(graph)
    for key in ('124', '127', '264', '10', '244', '12', '207'):
        if key not in graph:
            raise ValueError('H3声音接入缺少已核对的节点：' + key)
    if graph.get('126', {}).get('inputs', {}).get('steps') != 8:
        raise ValueError('H3声音方案要求保留已核对的视频八步画布')
    if any(key in graph for key in ('950', '951', '952')):
        raise ValueError('H3声音节点编号冲突，需重新核对画布')
    # 不接视频加速及锐化 LoRA，也不加 Kijai 参考 LoRA。
    graph['950'] = {'class_type': 'MiniMaxH3DualClockSamplerT8', 'inputs': {
        'model': ['264', 0], 'av_latent': ['10', 1], 'steps': 20,
        'shift_video': 12.0, 'shift_audio': 3.0,
        'sampler_name': 'euler', 'scheduler': 'simple'}}
    graph['952'] = {'class_type': 'ConditioningZeroOut', 'inputs': {
        'conditioning': ['124', 0]}}
    graph['951'] = {'class_type': 'H3AudioRefineSampler', 'inputs': {
        'model': ['950', 0], 'positive': ['124', 0], 'negative': ['952', 0],
        'latent': ['10', 1], 'seed': 0, 'steps': 20, 'cfg': 1.0,
        'sampler_name': 'euler', 'scheduler': 'simple',
        'audio_denoise': 1.0, 'video_denoise': 0.0}}
    # 与试听相同的解码方式，避免 GH 的起始清理仅在一采发生。
    graph['127']['class_type'] = 'MiniMaxH3AVDecodeT8'
    graph['127']['inputs']['av_latent'] = ['951', 0]
    graph['244']['inputs']['av_latent'] = ['951', 0]
    graph['12']['inputs']['audio'] = ['127', 1]
    graph['207']['inputs']['audio'] = ['127', 1]
    return graph


def output_dependencies(graph):
    """仅保留实际输出的依赖，二采不携带未执行的一采声音支路。"""
    roots = [key for key, node in graph.items()
             if node['class_type'] in ('VHS_VideoCombine', 'SaveLatent', 'SaveAudio')]
    kept = set()

    def visit(key):
        if key in kept:
            return
        if key not in graph:
            raise ValueError('工作流引用缺失节点：' + key)
        kept.add(key)
        for value in graph[key]['inputs'].values():
            if (isinstance(value, list) and len(value) == 2
                    and isinstance(value[0], str) and isinstance(value[1], int)):
                visit(value[0])
    for key in roots:
        visit(key)
    return {key: value for key, value in graph.items() if key in kept}


@contextlib.contextmanager
def short_reference(source, seconds):
    """转存首段为临时 PCM WAV；不改原件，异常时不偷偷上传整段。"""
    import imageio_ffmpeg

    with tempfile.TemporaryDirectory(prefix='woai_h3_ref_') as directory:
        original = Path(directory) / 'source'
        with original.open('wb') as target:
            import shutil
            shutil.copyfileobj(source, target)
        result = Path(directory) / 'reference.wav'
        command = [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-v', 'error',
                   '-i', str(original), '-t', str(float(seconds)), '-vn',
                   '-c:a', 'pcm_s24le', '-y', str(result)]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=60)
        except (subprocess.SubprocessError, OSError):
            raise ValueError('H3短参考副本生成失败，未改动原素材') from None
        with result.open('rb') as handle:
            yield handle
