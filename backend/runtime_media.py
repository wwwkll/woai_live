"""逐句文件媒体桥；自然句提前发布，无声收尾绕过口型推理。"""
import io
import copy
import hashlib
import json
import math
import os
import shutil
import tempfile
import threading
import wave
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from fractions import Fraction

import av
from PIL import ImageOps

from .adapters import resample_wav
from .generation import PerformanceEngine
from .speech_repair import SpeechRepairError
from .media import probe
from .source_audio import attach_playback_audio
from .mimo_tts import validate_voice


_probe_cache, _probe_lock = {}, threading.Lock()


def cached_probe(path):
    """同一文件未变化时复用已读取的媒体参数，避免每句重新打开全部素材。"""
    try:
        status = os.stat(path)
        signature = (status.st_mtime_ns, status.st_size)
    except OSError:
        return probe(path)
    with _probe_lock:
        entry = _probe_cache.get(str(path))
        if entry and entry[0] == signature:
            return dict(entry[1])
    metadata = probe(path)
    with _probe_lock:
        if len(_probe_cache) >= 1024:
            _probe_cache.clear()
        _probe_cache[str(path)] = (signature, dict(metadata))
    return dict(metadata)


@contextmanager
def stage(report, name, segment_id=None):
    started = time.monotonic()
    status = 'completed'
    try:
        yield
    except BaseException:
        status = 'failed'
        raise
    finally:
        report(name, {'segment_id': segment_id, 'duration_ms': round((time.monotonic() - started) * 1000, 3),
                      'status': status})


class SpeechModels:
    def __init__(self, tts, snapshot, report=lambda *args: None):
        self.tts, self.snapshot, self.report = tts, snapshot, report

    def speech(self, text, voice, emotion, tts_instruct=None):
        params = self.snapshot.get('voice_params', {})
        options = {k: params[k] for k in ('gender', 'age', 'language', 'seed', 'temperature',
                   'top_k', 'top_p', 'repetition_penalty', 'do_sample') if k in params}
        actual_voice = params.get('voice') if self.snapshot.get('voice_mode') == 'design' else voice
        style = params.get('instruct') if self.snapshot.get('voice_mode') == 'design' else ''
        if getattr(self.tts, 'provider', None) == 'mimo_tts':
            validate_voice(self.tts.model, self.snapshot.get('voice_mode', 'preset'), voice, params)
            options = {'description': params.get('description')}
            actual_voice, style = voice, params.get('instruct')
        with stage(self.report, 'tts.request'):
            data, _ = self.tts.synthesize(text, voice=actual_voice or None,
                                         instruct='；'.join(filter(None, [style, tts_instruct or '用' + emotion + '的语气说。'])), **options)
        with stage(self.report, 'audio.resample'):
            wav = resample_wav(data)
        with wave.open(io.BytesIO(wav), 'rb') as reader:
            count = reader.getnframes()
        if count <= 0:
            raise ValueError('TTS返回空音频')
        return wav, count


def media_object(asset):
    """播放与口型统一使用25fps规范化代理；存量无代理素材回退原片。"""
    return asset.get('proxy') or asset.get('object')


def direct_base_object(timeline, assets):
    """单段自然前缀且速度1.0时，代理本身即可作为底片，无需重新编码。"""
    segments = timeline.get('segments') or []
    if len(segments) != 1:
        return None
    segment = segments[0]
    if segment.get('mode') != 'lip' or abs(float(segment.get('speed', 1)) - 1.0) > 1e-6:
        return None
    asset = next((a for a in assets if a['id'] == segment.get('asset_id')), None)
    if not asset or abs(float(asset.get('fps') or 0) - 25) > 1e-6 or asset.get('trim_start', 0) != 0:
        return None
    indices = segment.get('source_indices') or []
    if not indices or indices != list(range(len(indices))):
        return None
    if int(asset.get('frame_count') or 0) < len(indices):
        return None
    if timeline.get('end_pts', 0) > len(indices) * 1920:
        return None
    return media_object(asset)


def write_plan(path, timeline, assets, store, cancelled=lambda: False,
               frame_range=None, replacement=None, max_height=None, preset='fast', crf=20):
    """按已批准的源帧索引写25fps静音底片，不使用反放或隐式循环。"""
    by_id = {a['id']: a for a in assets}
    first = by_id[timeline['segments'][0]['asset_id']]
    with av.open(str(store.path(media_object(first)['key']))) as source:
        codec = source.streams.video[0].codec_context
        width, height = codec.width // 2 * 2, codec.height // 2 * 2
    if max_height and height > max_height:
        scale = max_height / height
        height = int(max_height) // 2 * 2
        width = max(2, int(width * scale) // 2 * 2)
    with av.open(str(path), 'w', format='mp4') as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = width, height, 'yuv420p'
        stream.thread_count = 2
        stream.options = {'crf': str(crf), 'preset': preset}
        produced = 0
        written = 0
        target = (timeline['end_pts'] + 1919) // 1920
        for part in timeline['segments']:
            asset = by_id[part['asset_id']]
            with av.open(str(store.path(media_object(asset)['key']))) as source:
                source.streams.video[0].thread_count = 1
                decoder = enumerate(source.decode(video=0))
                index, frame = -1, None
                for wanted in part['source_indices']:
                    if produced >= target:
                        break
                    if produced % 25 == 0 and cancelled():
                        raise InterruptedError('媒体生成已取消')
                    while index < wanted:
                        try:
                            index, frame = next(decoder)
                        except StopIteration as exc:
                            raise ValueError('视频实际帧数不足，源帧索引不可读取') from exc
                    at = produced
                    produced += 1
                    if frame_range and not frame_range[0] <= at < frame_range[1]:
                        continue
                    if replacement and replacement[0] <= at < replacement[1]:
                        image = next(replacement[2]).to_image()
                    else:
                        image = frame.to_image()
                    if image.size != (width, height):
                        image = ImageOps.pad(image, (width, height), color='black')
                    converted = av.VideoFrame.from_image(image)
                    converted.pts = written
                    for packet in stream.encode(converted):
                        output.mux(packet)
                    written += 1
        if produced < target:
            raise ValueError('编排画面不足以覆盖时间线')
        for packet in stream.encode(None):
            output.mux(packet)


def stable_lip_source(timeline, assets, store, cache_root, frame_range, cancelled=lambda: False):
    """返回(口型源路径, 提交给MuseTalk的speed)。

    25fps素材的自然语音前缀直接把原视频/代理交给服务端，由服务端按speed推进源帧；
    prepare缓存按文件内容计算，不包含speed，同一素材所有速度共用一份缓存。多段、
    裁剪起点非0、内部循环或非25fps存量素材仍生成逐句派生文件，速度已烘焙到源帧
    索引，speed=1.0。语音结束后的尾段加速帧不会送给MuseTalk，因此不参与自然前缀
    判断，避免同一素材因句长不同反复生成新源文件、击穿服务端prepare缓存。
    """
    by_id = {a['id']: a for a in assets}
    lip = [s for s in timeline['segments'] if s.get('mode') == 'lip']
    if len(lip) == 1:
        segment = lip[0]
        asset = by_id.get(segment['asset_id'])
        indices = segment.get('source_indices') or []
        lead_ticks = sum(s['duration_ticks'] for s in timeline['segments']
                         if s is not segment and s['pts'] < segment['pts'])
        fps = float((asset or {}).get('fps') or 0)
        duration = float((asset or {}).get('duration') or 0)
        speed = float(segment.get('speed', 1))
        last_source = min(int((asset or {}).get('frame_count', 1)) - 1,
                          math.ceil(duration * fps - 1e-8) - 1) if fps else -1
        expected = [min(last_source, int(n * speed / 25 * fps + 1e-9)) for n in range(len(indices))]
        # 只校验语音范围内的源帧。speech_end 之后的尾段加速帧由平台本地底片处理，
        # 不会送进 MuseTalk；它们变化时不应让整段源文件变成新的内容哈希。
        speech_frames = max(0, frame_range[1] - frame_range[0])
        natural_prefix = (asset and indices and speech_frames > 0
                          and len(indices) >= speech_frames
                          and indices[:speech_frames] == expected[:speech_frames]
                          and indices[0] == 0
                          and asset.get('trim_start', 0) == 0 and lead_ticks % 1920 == 0)
        if natural_prefix and abs(fps - 25) < 1e-6:
            return Path(store.path(media_object(asset)['key'])), speed
    payload = {'frame_range': list(frame_range), 'segments': [
        {k: s.get(k) for k in ('asset_id', 'asset_version', 'source_indices', 'duration_ticks', 'speed', 'mode')}
        for s in timeline['segments']]}
    key = hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    path = Path(cache_root) / 'lip-sources' / (key + '.mp4')
    if path.exists():
        return path, 1.0
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + '.part')
    try:
        write_plan(partial, timeline, assets, store, cancelled, frame_range=frame_range)
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return path, 1.0


def cached_lip_parts(timeline, assets, store, frame_range):
    """按底片实际输出帧拆分多素材口型；不改变语音或动作路径。

    仅接受每段从代理第0帧自然推进的25fps素材。返回空列表时沿用兼容路径；
    裁剪/内部循环等不能冒充原代理映射。边界以write_plan累加的帧数为准，
    不能用变速后未必对齐40ms的segment.pts代替实际编码帧边界。
    """
    by_id = {a['id']: a for a in assets}
    parts, cursor = [], 0
    for segment in timeline['segments']:
        indices = segment.get('source_indices') or []
        begin, end = max(cursor, frame_range[0]), min(cursor + len(indices), frame_range[1])
        if begin < end:
            asset = by_id[segment['asset_id']]
            speed = float(segment.get('speed', 1))
            count = end - cursor
            last = int(asset.get('frame_count') or 0) - 1
            expected = [min(last, int(n * speed + 1e-9)) for n in range(count)]
            if (segment.get('mode') != 'lip' or begin != cursor or last < 0
                    or abs(float(asset.get('fps') or 0) - 25) > 1e-6
                    or asset.get('trim_start', 0) != 0 or indices[:count] != expected):
                return []
            parts.append({'source': Path(store.path(media_object(asset)['key'])),
                          'speed': speed, 'first_frame': begin, 'last_frame': end})
        cursor += len(indices)
    if (len(parts) < 2 or parts[0]['first_frame'] != frame_range[0]
            or parts[-1]['last_frame'] != frame_range[1]
            or any(a['last_frame'] != b['first_frame'] for a, b in zip(parts, parts[1:]))):
        return []
    return parts


def pad_result_tail(data, timeline):
    expected = (timeline['end_pts'] + 1919) // 1920
    with av.open(io.BytesIO(data)) as source:
        stream = source.streams.video[0]
        stream.thread_count = 1
        if stream.average_rate != 25:
            raise ValueError('口型结果须为25fps')
        count = sum(1 for _ in source.decode(stream))
    if count >= expected:
        return data
    if count != expected - 1:
        raise ValueError('口型结果画面不足以覆盖计划，拒绝提前报告完成')
    # 后端按音频时长向下取整，至多补一帧尾画面；不循环或延长语音。
    output_bytes = io.BytesIO()
    with av.open(io.BytesIO(data)) as source, av.open(output_bytes, 'w', format='mp4') as output:
        source.streams.video[0].thread_count = 1
        stream = output.add_stream('libx264', rate=25)
        stream.width = source.streams.video[0].codec_context.width
        stream.height = source.streams.video[0].codec_context.height
        stream.pix_fmt, stream.thread_count = 'yuv420p', 2
        stream.options = {'preset': 'fast', 'crf': '20'}
        last = None
        for index, frame in enumerate(source.decode(video=0)):
            frame.pts, frame.time_base = index, Fraction(1, 25)
            last = frame
            for packet in stream.encode(frame):
                output.mux(packet)
        final = av.VideoFrame.from_image(last.to_image())
        final.pts, final.time_base = count, Fraction(1, 25)
        for packet in stream.encode(final):
            output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    timeline['degraded'].append('口型后端时长取整少一帧，末帧补齐40ms以内画面；语音未延长')
    return output_bytes.getvalue()


def prepare_performance(request, snapshot, assets, pools, tts, store, cancelled, report, audio=None,
                        fit_speed_max=1.3, repair=None):
    assets = copy.deepcopy(assets)
    corrections = []
    started = time.monotonic()
    for asset in assets:
        if not asset.get('enabled') or not asset.get('object'):
            continue
        metadata = cached_probe(store.path(media_object(asset)['key']))
        start = asset.get('trim_start', 0)
        end = min(asset.get('trim_end') or metadata['source_duration'], metadata['source_duration'])
        if end <= start:
            raise ValueError('实际视频轨不能覆盖裁剪区间')
        if asset['frame_count'] != metadata['frame_count']:
            corrections.append('素材' + asset['id'] + '已按实际视频轨帧数校正旧元数据')
        asset.update(metadata)
        asset.update(duration=end-start, trim_end=end)
    report('assets.probe', {'duration_ms': round((time.monotonic() - started) * 1000, 3)})
    performance = PerformanceEngine(SpeechModels(tts, snapshot, report), store).generate(
        request, assets, pools, cancelled, minimize_tail=True, report=report,
        precomputed=[audio] if audio is not None else None, fit_speed_max=fit_speed_max, repair=repair)
    timeline = performance['plan']
    timeline['degraded'].extend(corrections)
    return performance, assets


def render_performance(request, snapshot, assets, pools, tts, lips, store, cache_root,
                       cancelled=lambda: False, report=lambda *args: None, fit_speed_max=1.3,
                       repair=None, audio=None):
    performance, assets = prepare_performance(request, snapshot, assets, pools, tts, store, cancelled, report,
                                              fit_speed_max=fit_speed_max, repair=repair, audio=audio)
    timeline = performance['plan']
    cache_root = Path(cache_root)
    cache_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='render-', dir=cache_root) as directory:
        root = Path(directory)
        video, audio = root / 'source.mp4', root / 'speech.wav'
        first = timeline['speech_start'] // 1920
        last = (timeline['speech_end'] + 1919) // 1920
        with stage(report, 'video.encode_input'):
            write_plan(video, timeline, assets, store, cancelled, frame_range=(first, last))
        with wave.open(str(audio), 'wb') as wav:
            wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0' * ((timeline['speech_start'] - first * 1920) * 2))
            for segment in performance['segments']:
                with store.get(segment['audio']['key']) as source:
                    with wave.open(source, 'rb') as reader:
                        wav.writeframes(reader.readframes(reader.getnframes()))
        if cancelled():
            raise InterruptedError('口型任务已取消')
        with stage(report, 'lipsync.request'):
            result = lips.render(video.resolve(), audio.resolve(), options={'gfpgan': getattr(lips, 'gfpgan', False)},
                                 timeout=300, cancelled=cancelled, report=report)
        if cancelled():
            raise InterruptedError('口型任务已取消')
        with stage(report, 'video.validate_and_compose'):
            lip_plan = {'end_pts': timeline['speech_end'] - first * 1920, 'degraded': timeline['degraded']}
            result = pad_result_tail(result, lip_plan)
            if first or last < (timeline['end_pts'] + 1919) // 1920:
                final = root / 'final.mp4'
                with av.open(io.BytesIO(result)) as source:
                    source.streams.video[0].thread_count = 1
                    write_plan(final, timeline, assets, store, cancelled,
                               replacement=(first, last, iter(source.decode(video=0))))
                result = final.read_bytes()
        with stage(report, 'media.store'):
            performance['video'] = store.put(io.BytesIO(result), 500 * 1024**2)
        return attach_playback_audio(performance, assets, store, cancelled)


def prepare_speech(request, snapshot, tts, store, cancelled=lambda: False,
                   report=lambda *args: None):
    """并行合成整条回复语音，返回按句序排列的 (音频对象, 样本数)。

    语音合成本身不依赖姿态和编排，可与上一条回复的渲染同时进行；真正提交
    MuseTalk 仍由 stream_performance 按句序执行，保证 GPU 队列与播放顺序一致。
    """
    segments = list(request.segments)
    if not segments:
        return []
    workers = 2 if getattr(tts, 'parallel', False) else 1
    workers = min(workers, len(segments))
    def run(index):
        segment = segments[index]
        if cancelled():
            raise InterruptedError('语音预合成已取消')
        def sentence_report(name, values):
            report(name, {**values, 'segment_id': segment['id'], 'chunk_index': index})
        return SpeechModels(tts, snapshot, sentence_report).speech(
            segment['text'], request.voice, segment['emotion'], **(
                {'tts_instruct': segment['tts_instruct']} if 'tts_instruct' in segment else {}))
    if workers <= 1:
        waves = [run(index) for index in range(len(segments))]
    else:
        waves = [None] * len(segments)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {index: pool.submit(run, index) for index in range(len(segments))}
            try:
                for index, future in futures.items():
                    waves[index] = future.result()
            except BaseException:
                for future in futures.values():
                    future.cancel()
                raise
    # 存储写入留在调用线程，避免并发创建同一内容对象时的目录竞争。
    return [(store.put(io.BytesIO(wav), 30 * 1024**2), samples) for wav, samples in waves]


def stream_performance(request, snapshot, assets, pools, tts, lips, store, cache_root,
                       cancelled=lambda: False, report=lambda *args: None, prepared_audio=None,
                       fit_speed_max=1.3, repair=None):
    """逐自然句生成并立即发布，句末始终回到预留姿态；API仍为逐句文件输入。

    云端TTS不再与本地MuseTalk争用同一台机器，下一句的TTS和底片编码可在上一句
    口型渲染期间完成；这里只连续提交任务，渲染结果在全部句段发布后按序收取。
    prepared_audio 为已预合成的整条语音，存在时不再调用TTS，只按句序提交渲染。
    """
    if prepared_audio is not None and len(prepared_audio) != len(request.segments):
        raise ValueError('预合成语音数量与句段不一致')
    offset = 0
    previous = request.previous_asset_id
    pose = request.start
    recent = list(request.recent)
    usage = dict(request.usage)
    pending = []
    # 云端TTS支持并发时，预先并行合成后续句段；MuseTalk与发布仍严格按句序执行。
    parallel = bool(prepared_audio is None and getattr(tts, 'parallel', False)
                    and hasattr(lips, 'start_stream'))
    executor = ThreadPoolExecutor(max_workers=2) if parallel else None
    futures = {}
    def make_report(index):
        segment = request.segments[index]
        def sentence_report(name, values):
            report(name, {**values, 'segment_id': segment['id'], 'chunk_index': index})
        return sentence_report
    def submit_tts(index):
        segment = request.segments[index]
        def run():
            wav, samples = SpeechModels(tts, snapshot, make_report(index)).speech(
                segment['text'], request.voice, segment['emotion'], **(
                    {'tts_instruct': segment['tts_instruct']} if 'tts_instruct' in segment else {}))
            obj = store.put(io.BytesIO(wav), 30 * 1024**2)
            return obj, samples
        futures[index] = executor.submit(run)
    if parallel:
        for index in range(min(2, len(request.segments))):
            submit_tts(index)
    def discard(entry):
        shutil.rmtree(entry['directory'], ignore_errors=True)
    def cancel_pending():
        directories = set()
        while pending:
            entry = pending.pop(0)
            directories.add(entry['directory'])
            try:
                lips.cancel_stream(entry['job'])
            except Exception:
                pass
        for directory in directories:
            shutil.rmtree(directory, ignore_errors=True)
    try:
        for index, segment in enumerate(request.segments):
            if cancelled():
                raise InterruptedError('逐句生成已取消')
            sentence_report = make_report(index)
            if prepared_audio is not None:
                speech_audio = prepared_audio[index]
            else:
                speech_audio = None
                if parallel:
                    if index not in futures:
                        submit_tts(index)
                    speech_audio = futures.pop(index).result()
                    ahead = index + 2
                    if ahead < len(request.segments):
                        submit_tts(ahead)
            sentence = replace(request, segments=[segment], seed=request.seed + index, previous_asset_id=previous,
                               start=pose, recent=tuple(recent), usage=tuple(sorted(usage.items())),
                               return_to_end=index == len(request.segments) - 1 and request.return_to_end)
            try:
                if not hasattr(lips, 'start_stream'):
                    result = render_performance(sentence, snapshot, assets, pools, tts, lips, store, cache_root,
                                                cancelled, sentence_report, fit_speed_max=fit_speed_max,
                                                repair=repair, audio=speech_audio)
                else:
                    result, checked = prepare_performance(sentence, snapshot, assets, pools, tts, store, cancelled,
                                                          sentence_report, audio=speech_audio,
                                                          fit_speed_max=fit_speed_max, repair=repair)
            except (SpeechRepairError, InterruptedError) as exc:
                if index == 0 or (isinstance(exc, InterruptedError) and cancelled()):
                    raise
                # 不改已发布PTS，也不取消先前可播放的口型；排空后按实际消费失败收尾。
                yield {'kind': 'generation_failed', 'index': index, 'error': str(exc)}
                break
            if not hasattr(lips, 'start_stream'):
                timeline = result['plan']
                lip_assets = [s['asset_id'] for s in timeline['segments']]
                recent = (recent + lip_assets)[-3:]
                for asset_id in lip_assets:
                    usage[asset_id] = usage.get(asset_id, 0) + 1
                pose = timeline['segments'][-1]['end']
                yield {**result, 'index': index, 'offset': offset,
                       'final': index == len(request.segments) - 1}
                offset += result['plan']['end_pts']
                previous = result['plan']['segments'][-1]['asset_id']
                continue
            timeline = result['plan']
            lip_assets = [s['asset_id'] for s in timeline['segments']]
            recent = (recent + lip_assets)[-3:]
            for asset_id in lip_assets:
                usage[asset_id] = usage.get(asset_id, 0) + 1
            pose = timeline['segments'][-1]['end']
            first, last = timeline['speech_start'] // 1920, (timeline['speech_end'] + 1919) // 1920
            Path(cache_root).mkdir(parents=True, exist_ok=True)
            # API按路径异步读取输入，目录须保留到该任务终态，不能随提交立即删除。
            directory = tempfile.mkdtemp(prefix='live-', dir=cache_root)
            root = Path(directory)
            base, source, audio = root / 'base.mp4', root / 'speech.mp4', root / 'speech.wav'
            jobs, lip_parts = [], []
            try:
                with wave.open(str(audio), 'wb') as output:
                    output.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
                    output.writeframes(b'\0' * ((timeline['speech_start'] - first * 1920) * 2))
                    for seg in result['segments']:
                        with store.get(seg['audio']['key']) as handle, wave.open(handle, 'rb') as reader:
                            output.writeframes(reader.readframes(reader.getnframes()))
                # 先提交口型任务，让GPU开始渲染；底片编码随后在CPU并行完成。
                parts = cached_lip_parts(timeline, checked, store, (first, last))
                if parts:
                    with wave.open(str(audio), 'rb') as reader:
                        pcm = reader.readframes(reader.getnframes())
                    for part_index, part in enumerate(parts):
                        if cancelled():
                            raise InterruptedError('分段口型已取消')
                        part_audio = root / f'speech-{part_index}.wav'
                        begin = (part['first_frame'] - first) * 1920
                        end = (part['last_frame'] - first) * 1920
                        with wave.open(str(part_audio), 'wb') as output:
                            output.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
                            # 模型按整帧输出；仅口型输入末尾补不足40ms的零样本，
                            # 播放仍使用未切分的原始PCM，不延长声音或计划。
                            piece = pcm[begin * 2:end * 2]
                            output.writeframes(piece.ljust((end - begin) * 2, b'\0'))
                        job = lips.start_stream(part['source'].resolve(), part_audio.resolve(),
                                                cancelled, sentence_report, part['speed'])
                        jobs.append(job)
                        lip_parts.append({k: part[k] for k in ('first_frame', 'last_frame')})
                        lip_parts[-1]['job'] = job
                    sentence_report('lipsync.split', {'parts': len(parts)})
                else:
                    source, lip_speed = stable_lip_source(timeline, checked, store, cache_root, (first, last), cancelled)
                    jobs.append(lips.start_stream(source.resolve(), audio.resolve(), cancelled, sentence_report, lip_speed))
                with stage(sentence_report, 'video.encode_input'):
                    direct = direct_base_object(timeline, checked)
                    if direct:
                        # 单段自然前缀且速度1.0：代理本身就是完整动作底片的前缀。
                        result['video'] = direct
                    else:
                        # 动作底片直接沿用当前代理分辨率；不再二次缩到720高，
                        # 否则720×1280竖屏会被压成405×720，整段画面明显变糊。
                        write_plan(base, timeline, checked, store, cancelled,
                                   preset='veryfast', crf=20)
                        with base.open('rb') as handle:
                            result['video'] = store.put(handle, 500 * 1024**2)
                with stage(sentence_report, 'audio.source_mix'):
                    attach_playback_audio(result, checked, store, cancelled)
            except BaseException:
                for job in jobs:
                    if hasattr(lips, 'cancel_stream'):
                        try:
                            lips.cancel_stream(job)
                        except Exception:
                            pass
                shutil.rmtree(directory, ignore_errors=True)
                raise
            result.update(lip_job=jobs[0], lip_first_frame=first, lip_last_frame=last, render_complete=False)
            if lip_parts:
                result['lip_parts'] = lip_parts
            for job_index, job in enumerate(jobs):
                pending.append({'index': index, 'job': job, 'directory': directory,
                                'report': sentence_report, 'last_part': job_index == len(jobs) - 1})
            yield {**result, 'index': index, 'offset': offset,
                   'final': index == len(request.segments) - 1}
            offset += timeline['end_pts']
            previous = timeline['segments'][-1]['asset_id']
        # 全部句段已提交，按提交顺序收取渲染结果，保证完成事件与发布顺序一致。
        while pending:
            entry = pending.pop(0)
            try:
                lips.wait_stream(entry['job'], cancelled, entry['report'])
                if entry['last_part']:
                    yield {'kind': 'render_complete', 'index': entry['index']}
            except BaseException:
                try:
                    lips.cancel_stream(entry['job'])
                except Exception:
                    pass
                raise
            finally:
                if not any(p['directory'] == entry['directory'] for p in pending):
                    discard(entry)
    finally:
        cancel_pending()
        if executor is not None:
            # 已在途的TTS请求无法中途取消，等待其自然结束；未开始的排队项丢弃。
            executor.shutdown(wait=False, cancel_futures=True)
