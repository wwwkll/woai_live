"""可独立调用的表演生成边界，不依赖弹幕、会话或画面叠加。"""
import io
import time
from dataclasses import dataclass
from .adapters import MockModels
from .speech_repair import SpeechRepairError
from .choreography import plan, split_speech, silent_prefix, FRAME_TICKS, PlanError, SpeechCapacityError


@dataclass(frozen=True)
class PerformanceRequest:
    request_id: str
    config_version: int
    voice: str
    segments: list[dict]
    start: str
    end: str
    seed: int
    previous_asset_id: str | None = None
    recent: tuple[str, ...] = ()
    usage: tuple[tuple[str, int], ...] = ()
    scoring: dict | None = None
    return_to_end: bool = True
    chains: tuple = ()


class PerformanceEngine:
    def __init__(self, models, store):
        self.models, self.store = models, store

    def generate(self, request, assets, pools, cancelled=lambda:False, minimize_tail=False, report=lambda *args: None,
                 precomputed=None, fit_speed_max=1.3, repair=None):
        count, segments = 0, []
        for index, segment in enumerate(request.segments):
            if cancelled():
                raise InterruptedError('表演请求已取消')
            if precomputed is not None:
                obj, samples = precomputed[index]
            else:
                wav, samples = self.models.speech(segment['text'], request.voice, segment['emotion'], **(
                    {'tts_instruct': segment['tts_instruct']} if 'tts_instruct' in segment else {}))
                obj = self.store.put(io.BytesIO(wav), 30 * 1024**2)
            segments.append({**segment, 'audio':obj, 'sample_count':samples, 'audio_start':count})
            count += samples
        if cancelled():
            raise InterruptedError('表演请求已取消')
        started = time.monotonic()
        timeline, jobs = None, []
        pose, previous = request.start, request.previous_asset_id
        recent, usage = list(request.recent), dict(request.usage)
        offset, first_speech, frame_count = 0, None, 0
        try:
            for index, segment in enumerate(segments):
                if cancelled():
                    raise InterruptedError('表演请求已取消')
                prefix, pose, previous = silent_prefix(assets, pose, segment.get('before', []), previous)
                prefix_ticks = sum(p['duration_ticks'] for p in prefix)
                for p in prefix:
                    recent.append(p['asset_id'])
                    usage[p['asset_id']] = usage.get(p['asset_id'], 0) + 1
                active_chains = request.chains
                while True:
                    if cancelled():
                        if getattr(repair, 'pending', {}).get(segment['id']) is not None:
                            raise SpeechRepairError('时长返修超过准备期限或已取消')
                        raise InterruptedError('时长匹配时表演请求已取消')
                    try:
                        local = plan(assets, pools, pose, request.end, segment['sample_count']/48000,
                                     request.seed + index, chains=active_chains, **segment['action'], emotion=segment.get('emotion'),
                                     recent=tuple(recent), usage=tuple(sorted(usage.items())),
                                     minimize_tail=minimize_tail, previous_asset_id=previous,
                                     scoring=request.scoring, fit_speed_max=fit_speed_max,
                                     return_to_end=request.return_to_end and index == len(segments) - 1)
                        break
                    except SpeechCapacityError as exc:
                        if repair is None:
                            raise
                        if segment['action'].get('chain_id'):
                            # 首次容量不足时的实际节点成员永久锁定；缩写后不重新评分换片。
                            locked = []
                            for chain in active_chains:
                                chain = dict(chain)
                                if chain['id'] == segment['action']['chain_id']:
                                    chain['_locked_asset_ids'] = [next(p['asset_id'] for p in exc.reference_plan['segments']
                                        if p.get('chain_node') == node) for node in range(len(chain['nodes']))]
                                locked.append(chain)
                            active_chains = tuple(locked)
                        original = {k: v for k, v in segment.items() if k in
                                    ('id', 'text', 'emotion', 'action', 'before', 'tts_instruct')}
                        revised = repair(original, exc, assets)
                        if cancelled():
                            raise SpeechRepairError('拒绝迟到的时长返修结果')
                        old_samples = segment['sample_count']
                        obj, samples = segment['audio'], old_samples
                        if any(revised.get(k) != original.get(k) for k in ('text', 'emotion', 'tts_instruct')):
                            try:
                                wav, samples = self.models.speech(revised['text'], request.voice, revised['emotion'], **(
                                    {'tts_instruct': revised['tts_instruct']} if 'tts_instruct' in revised else {}))
                            except Exception as error:
                                raise SpeechRepairError('时长返修后的语音合成失败；未自动重发') from error
                            if cancelled():
                                raise SpeechRepairError('拒绝迟到的返修语音')
                            obj = self.store.put(io.BytesIO(wav), 30 * 1024**2)
                        segment.clear()
                        segment.update(revised, audio=obj, sample_count=samples, audio_start=0)
                        count += samples - old_samples
                accepted = getattr(repair, 'accepted', None)
                if accepted:
                    accepted({k: v for k, v in segment.items() if k in
                              ('id', 'text', 'emotion', 'action', 'before', 'tts_instruct')},
                             segment['sample_count'], local)
                local_jobs = split_speech(local, [segment['sample_count']])
                speech_start = offset + prefix_ticks + local['speech_start']
                if first_speech is None:
                    first_speech = speech_start
                segment['audio_start'] = speech_start - first_speech
                for job in local_jobs['segments']:
                    jobs.append({**job, 'index': index, 'pts': job['pts'] + offset + prefix_ticks,
                                 'end_pts': job['end_pts'] + offset + prefix_ticks})
                frame_count += local_jobs['frame_count']
                parts = [{**p, 'pts': p['pts'] + offset} for p in prefix]
                parts += [{**p, 'pts': p['pts'] + offset + prefix_ticks} for p in local['segments']]
                if timeline is None:
                    timeline = {**local, 'segments': [], 'choices': [], 'degraded': [], 'excluded': []}
                timeline['segments'].extend(parts)
                for key in ('choices', 'degraded', 'excluded'):
                    timeline[key].extend(local[key])
                if index:
                    gap = speech_start - timeline['speech_end']
                    if gap > 2 * 48000:
                        timeline['degraded'].append(f'第{segment["id"]}段前无声间隔{gap/48000:.2f}秒，超过建议2秒；保留完整动作与合法衔接')
                offset += prefix_ticks + local['end_pts']
                timeline.update(speech_start=first_speech, speech_end=speech_start + segment['sample_count'],
                                end_pts=offset, end=local['end'], duration=offset/48000)
                pose, previous = local['end'], parts[-1]['asset_id']
                for p in local['segments']:
                    recent.append(p['asset_id'])
                    usage[p['asset_id']] = usage.get(p['asset_id'], 0) + 1
                recent = recent[-3:]
            for left, right in zip(timeline['segments'], timeline['segments'][1:]):
                if left['end'] != right['start']:
                    raise PlanError('编排相邻片段首尾姿态不匹配')
        finally:
            report('choreography.plan', {'duration_ms': round((time.monotonic() - started) * 1000, 3)})
        # 口型按句段提交：每句帧数由TTS样本数决定，帧数与音频严格对齐。
        lip_jobs = {'frame_ticks': FRAME_TICKS, 'speech_start': timeline['speech_start'],
                    'speech_end': timeline['speech_end'], 'frame_count': frame_count, 'segments': jobs}
        return {'request_id':request.request_id,'config_version':request.config_version,
                'segments':segments,'plan':timeline,'lip_jobs':lip_jobs,'sample_count':count,
                'simulation':isinstance(self.models,MockModels)}
