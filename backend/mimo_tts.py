"""MiMo 云端非流式 TTS；输出沿用本地 48kHz WAV 媒体边界。"""
import base64
import io
import json
import wave
from urllib.parse import urlparse

import httpx

from .adapters import resample_wav

MIMO_MODELS = ('mimo-v2.5-tts', 'mimo-v2.5-tts-voicedesign')
MIMO_VOICES = [
    {'id': voice, 'name': voice, 'description': description}
    for voice, description in (
        ('冰糖', '中文女声'), ('茉莉', '中文女声'), ('苏打', '中文男声'), ('白桦', '中文男声'),
        ('Mia', '英文女声'), ('Chloe', '英文女声'), ('Milo', '英文男声'), ('Dean', '英文男声'),
        ('mimo_default', '随服务集群选择默认音色'))
]


def validate_endpoint(endpoint, model):
    url = urlparse(endpoint)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or url.fragment or url.path.rstrip('/') not in ('', '/v1')):
        raise ValueError('MiMo请填写HTTPS API基础地址，例如 https://api.xiaomimimo.com/v1')
    if model not in MIMO_MODELS:
        raise ValueError('请选择受支持的MiMo语音模型')


def validate_voice(model, mode, voice, params):
    expected = 'design' if model == MIMO_MODELS[1] else 'preset'
    if mode != expected:
        raise ValueError('音色来源与MiMo模型不匹配，请重新选择音色')
    if expected == 'preset' and voice and voice not in {v['id'] for v in MIMO_VOICES}:
        raise ValueError('请选择MiMo预置音色，不能沿用本地TTS音色')
    if expected == 'design' and not str(params.get('description') or '').strip():
        raise ValueError('请填写MiMo音色描述')
    if any(k not in ('description', 'instruct') for k in params):
        raise ValueError('MiMo不能沿用本地TTS抽卡参数，请重新选择音色')
    if any(not isinstance(v, str) or len(v) > 2000 for v in params.values()):
        raise ValueError('MiMo音色描述和风格须为2000字以内的文本')


class MiMoTTS:
    provider = 'mimo_tts'
    parallel = True

    def __init__(self, endpoint, model, key=None):
        validate_endpoint(endpoint, model)
        self.endpoint = endpoint.rstrip('/')
        if not self.endpoint.endswith('/v1'):
            self.endpoint += '/v1'
        self.model, self.key = model, key

    def synthesize(self, text, voice=None, instruct=None, description=None):
        if not self.key:
            raise ValueError('请在模型服务中填写MiMo API Key')
        mode = 'design' if self.model == MIMO_MODELS[1] else 'preset'
        validate_voice(self.model, mode, voice, {'description': description or ''})
        if instruct is not None and (not isinstance(instruct, str) or len(instruct) > 2200):
            raise ValueError('MiMo语气指令过长')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('合成文本不能为空')
        audio = {'format': 'wav'}
        if mode == 'preset':
            audio['voice'] = voice or '冰糖'
        else:
            audio['optimize_text_preview'] = False
        messages = []
        style = '；'.join(filter(None, [description if mode == 'design' else None, instruct]))
        if style:
            messages.append({'role': 'user', 'content': style})
        messages.append({'role': 'assistant', 'content': text})
        body = {'model': self.model, 'messages': messages, 'audio': audio, 'stream': False}
        # 不自动重试收费合成；禁止重定向携带凭据，响应设硬上限。
        try:
            with httpx.Client(timeout=120, trust_env=False, follow_redirects=False) as client:
                with client.stream('POST', self.endpoint + '/chat/completions',
                                   headers={'api-key': self.key}, json=body) as response:
                    if response.status_code != 200:
                        hint = {401: '密钥无效', 403: '无权限', 429: '额度不足或请求过快'}.get(
                            response.status_code, '服务请求失败')
                        raise ValueError(f'MiMo {hint}（HTTP {response.status_code}）')
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        if len(data) + len(chunk) > 64 * 1024 * 1024:
                            raise ValueError('MiMo音频响应超出大小限制')
                        data.extend(chunk)
        except httpx.TimeoutException:
            raise ValueError('MiMo语音合成超时，请稍后重试') from None
        except httpx.HTTPError:
            raise ValueError('MiMo连接失败，请检查服务地址和网络') from None
        try:
            encoded = json.loads(data)['choices'][0]['message']['audio']['data']
            wav = base64.b64decode(encoded, validate=True)
            if wav[:4] != b'RIFF' or wav[8:12] != b'WAVE':
                raise ValueError()
            wav = resample_wav(wav)
            with wave.open(io.BytesIO(wav), 'rb') as reader:
                if reader.getnframes() <= 0:
                    raise ValueError()
        except Exception:
            raise ValueError('MiMo未返回有效的WAV音频') from None
        return wav, {'X-Voice': voice or ('文字设计音色' if mode == 'design' else '冰糖')}

    def check(self):
        self.synthesize('你好。', description='自然清晰的中文女声' if self.model == MIMO_MODELS[1] else None)
        return {'ok': True, 'summary': 'MiMo最小语音合成通过（产生一次API调用）'}
