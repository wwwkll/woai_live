"""Qwen3-TTS CustomVoice 句段级封装；未在GPU目标机运行。"""
import io
import threading
import wave
from pathlib import Path

UPSTREAM = '022e286b98fbec7e1e916cb940cdf532cd9f488e'
INSTRUCTIONS = {'平静':'用自然平静的普通话说话。','开心':'用开心、明亮而自然的语气说话。',
                '安慰':'用温柔、安慰的语气说话。','疑问':'用自然疑问的语气说话。','惊讶':'用略带惊讶的语气说话。'}


class QwenBackend:
    interface_version = '1.0'

    def __init__(self, model_path, device='cuda:0', model=None):
        if model is None:
            if not Path(model_path).is_dir():
                raise ValueError('Qwen权重目录缺失；不会自动下载')
            import torch
            from qwen_tts import Qwen3TTSModel
            # 直接传device_map上GPU在本机会崩溃（0xC0000005）；改为先加载到CPU，再搬移到目标设备。
            model = Qwen3TTSModel.from_pretrained(str(Path(model_path).resolve()),
                                                 dtype=torch.bfloat16,attn_implementation='sdpa')
            model.model.to(device)
            model.device = torch.device(device)
        self.model = model
        self.lock = threading.Lock()

    def capabilities(self):
        return {'interface_version':self.interface_version,'provider':'qwen3_tts','upstream':UPSTREAM,
                'voices':list(self.model.get_supported_speakers()),'emotions':list(INSTRUCTIONS),
                'streaming':False,'timestamps':'segment','simulation':False}

    def speech(self,text,voice,emotion,cancelled=lambda:False):
        if not text.strip() or len(text)>800:raise ValueError('TTS文本非法')
        if voice not in self.model.get_supported_speakers():raise ValueError('当前模型不支持此音色')
        if emotion not in INSTRUCTIONS:raise ValueError('不支持的情绪')
        if cancelled():raise InterruptedError('已取消')
        # 单GPU请求串行；句段推理本身不能安全中断，取消后拒收结果。
        with self.lock:
            waves,sample_rate=self.model.generate_custom_voice(text=text,language='Chinese',speaker=voice,
                                                              instruct=INSTRUCTIONS[emotion])
        if cancelled():raise InterruptedError('已取消，忽略迟到音频')
        import numpy as np
        import av
        pcm=np.asarray(waves[0],dtype=np.float32).reshape(1,-1)
        frame=av.AudioFrame.from_ndarray(pcm,format='fltp',layout='mono')
        frame.sample_rate=int(sample_rate)
        resampler=av.AudioResampler(format='s16',layout='mono',rate=48000)
        frames=list(resampler.resample(frame))+list(resampler.resample(None))
        payload=b''.join(f.to_ndarray().tobytes() for f in frames)
        output=io.BytesIO()
        with wave.open(output,'wb') as wav:
            wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(48000);wav.writeframes(payload)
        return output.getvalue(),len(payload)//2
