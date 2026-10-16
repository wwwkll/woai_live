"""可独立调用的表演生成边界，不依赖弹幕、会话或画面叠加。"""
import io
from dataclasses import dataclass
from .adapters import MockModels
from .choreography import plan


@dataclass(frozen=True)
class PerformanceRequest:
    request_id: str
    config_version: int
    voice: str
    segments: list[dict]
    start: str
    end: str
    seed: int


class PerformanceEngine:
    def __init__(self, models, store):
        self.models, self.store = models, store

    def generate(self, request, assets, pools, cancelled=lambda:False):
        count, segments = 0, []
        for segment in request.segments:
            if cancelled():
                raise InterruptedError('表演请求已取消')
            wav, samples = self.models.speech(segment['text'], request.voice, segment['emotion'])
            obj = self.store.put(io.BytesIO(wav), 30 * 1024**2)
            segments.append({**segment, 'audio':obj, 'sample_count':samples, 'audio_start':count})
            count += samples
        if cancelled():
            raise InterruptedError('表演请求已取消')
        timeline = plan(assets,pools,request.start,request.end,count/48000,request.seed,
                        **request.segments[0]['action'])
        return {'request_id':request.request_id,'config_version':request.config_version,
                'segments':segments,'plan':timeline,'sample_count':count,
                'simulation':isinstance(self.models,MockModels)}
