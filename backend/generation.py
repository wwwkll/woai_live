"""可独立调用的表演生成边界，不依赖弹幕、会话或画面叠加。"""
import io
import time
from dataclasses import dataclass
from .adapters import MockModels
from .choreography import plan, split_speech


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


class PerformanceEngine:
    def __init__(self, models, store):
        self.models, self.store = models, store

    def generate(self, request, assets, pools, cancelled=lambda:False, minimize_tail=False, report=lambda *args: None,
                 precomputed=None, fit_speed_max=1.3):
        count, segments = 0, []
        for index, segment in enumerate(request.segments):
            if cancelled():
                raise InterruptedError('表演请求已取消')
            if precomputed is not None:
                obj, samples = precomputed[index]
            else:
                wav, samples = self.models.speech(segment['text'], request.voice, segment['emotion'])
                obj = self.store.put(io.BytesIO(wav), 30 * 1024**2)
            segments.append({**segment, 'audio':obj, 'sample_count':samples, 'audio_start':count})
            count += samples
        if cancelled():
            raise InterruptedError('表演请求已取消')
        started = time.monotonic()
        first = request.segments[0]
        try:
            timeline = plan(assets,pools,request.start,request.end,count/48000,request.seed,
                            **first['action'], emotion=first.get('emotion'), recent=request.recent,
                            usage=request.usage, minimize_tail=minimize_tail,
                            previous_asset_id=request.previous_asset_id,
                            scoring=request.scoring,
                            fit_speed_max=fit_speed_max)
        finally:
            report('choreography.plan', {'duration_ms': round((time.monotonic() - started) * 1000, 3)})
        # 口型按句段提交：每句帧数由TTS样本数决定，帧数与音频严格对齐。
        lip_jobs = split_speech(timeline, [segment['sample_count'] for segment in segments])
        return {'request_id':request.request_id,'config_version':request.config_version,
                'segments':segments,'plan':timeline,'lip_jobs':lip_jobs,'sample_count':count,
                'simulation':isinstance(self.models,MockModels)}
