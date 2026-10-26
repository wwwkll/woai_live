"""MiMo 官方非流式协议与正式语音桥的离线契约验证。"""
import base64
import io
import json
import wave

import httpx
import pytest

from backend.mimo_tts import MiMoTTS, validate_endpoint, validate_voice
from backend.runtime_media import SpeechModels


def audio_bytes():
    output = io.BytesIO()
    with wave.open(output, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(b'\0\0' * 2400)
    return output.getvalue()


@pytest.fixture
def remote(monkeypatch):
    state = {'requests': [], 'status': 200,
             'body': {'choices': [{'message': {'audio': {'data': base64.b64encode(audio_bytes()).decode()}}}]}}
    def handle(request):
        state['requests'].append(request)
        if state.get('timeout'):
            raise httpx.ReadTimeout('secret diagnostic', request=request)
        return httpx.Response(state['status'], json=state['body'])
    original = httpx.Client
    monkeypatch.setattr('backend.mimo_tts.httpx.Client',
                        lambda **options: original(transport=httpx.MockTransport(handle), **options))
    return state


@pytest.mark.parametrize('design', [False, True])
def test_mimo_runtime_contract_and_pcm_normalization(remote, design):
    model = 'mimo-v2.5-tts' + ('-voicedesign' if design else '')
    client = MiMoTTS('https://api.xiaomimimo.com/v1/', model, 'test-secret')
    params = {'instruct': '语速稍快'}
    if design:
        params['description'] = '年轻明亮的中文女声'
    snapshot = {'voice_mode': 'design' if design else 'preset', 'voice_params': params}
    wav, count = SpeechModels(client, snapshot).speech('原始回复，保持原文。', '' if design else '茉莉', '开心')
    request = remote['requests'][0]
    assert str(request.url) == 'https://api.xiaomimimo.com/v1/chat/completions'
    assert request.headers['api-key'] == 'test-secret'
    body = json.loads(request.content)
    assert body['messages'][-1] == {'role': 'assistant', 'content': '原始回复，保持原文。'}
    assert body['messages'][0]['role'] == 'user'
    assert '开心' in body['messages'][0]['content']
    assert '语速稍快' in body['messages'][0]['content']
    assert body['stream'] is False
    if design:
        assert '年轻明亮' in body['messages'][0]['content']
        assert body['audio'] == {'format': 'wav', 'optimize_text_preview': False}
    else:
        assert body['audio'] == {'format': 'wav', 'voice': '茉莉'}
    with wave.open(io.BytesIO(wav), 'rb') as reader:
        assert (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) == (48000, 1, 2)
        assert reader.getnframes() == count and count > 0


@pytest.mark.parametrize('design', [False, True])
def test_model_tone_preserves_voice_style_and_text(remote, design):
    client = MiMoTTS('https://api.xiaomimimo.com/v1',
                    'mimo-v2.5-tts' + ('-voicedesign' if design else ''), 'test-secret')
    params = {'instruct': '自然清晰'}
    if design:
        params['description'] = '年轻中文女声'
    SpeechModels(client, {'voice_mode': 'design' if design else 'preset', 'voice_params': params}).speech(
        '原样台词。', '' if design else '茉莉', '开心', tts_instruct='带一点笑意，语速稍慢')
    body = json.loads(remote['requests'][0].content)
    assert body['messages'][-1] == {'role': 'assistant', 'content': '原样台词。'}
    style = body['messages'][0]['content']
    assert '自然清晰；带一点笑意，语速稍慢' in style
    assert '用开心的语气说。' not in style
    if design:
        assert '年轻中文女声' in style
    else:
        assert body['audio']['voice'] == '茉莉'


@pytest.mark.parametrize('body', [{}, {'choices': []}, {'choices': [{'message': {'audio': {'data': '!!!'}}}]},
                                 {'choices': [{'message': {'audio': {'data': base64.b64encode(b'not wav').decode()}}}]}])
def test_mimo_rejects_invalid_audio_without_leaking_body(remote, body):
    remote['body'] = body
    with pytest.raises(ValueError, match='有效的WAV'):
        MiMoTTS('https://api.xiaomimimo.com/v1', 'mimo-v2.5-tts', 'test-secret').synthesize('你好')


@pytest.mark.parametrize('status', [401, 403, 429, 500, 302])
def test_mimo_errors_do_not_expose_credentials_or_retry(remote, status):
    remote.update(status=status, body={'error': 'test-secret diagnostic'})
    with pytest.raises(ValueError) as error:
        MiMoTTS('https://api.xiaomimimo.com/v1', 'mimo-v2.5-tts', 'test-secret').synthesize('你好')
    assert str(status) in str(error.value) and 'test-secret' not in str(error.value)
    assert len(remote['requests']) == 1


def test_mimo_missing_key_timeout_and_stale_voice(remote):
    client = MiMoTTS('https://api.xiaomimimo.com', 'mimo-v2.5-tts')
    with pytest.raises(ValueError, match='API Key'):
        client.check()
    assert not remote['requests']
    client.key = 'test-secret'
    remote['timeout'] = True
    with pytest.raises(ValueError, match='超时'):
        client.synthesize('你好')
    with pytest.raises(ValueError, match='抽卡参数'):
        validate_voice(client.model, 'preset', '冰糖', {'seed': 3})
    with pytest.raises(ValueError, match='不匹配'):
        validate_voice(client.model, 'design', '', {'description': '女声'})
    with pytest.raises(ValueError, match='本地TTS音色'):
        validate_voice(client.model, 'preset', 'Vivian', {})


def test_mimo_check_uses_explicit_chinese_default_and_rejects_unknown_model(remote):
    result = MiMoTTS('https://api.xiaomimimo.com', 'mimo-v2.5-tts', 'test-secret').check()
    assert result['ok']
    body = json.loads(remote['requests'][0].content)
    assert body['audio']['voice'] == '冰糖'
    assert body['messages'] == [{'role': 'assistant', 'content': '你好。'}]
    with pytest.raises(ValueError, match='受支持'):
        MiMoTTS('https://api.xiaomimimo.com/v1', 'mimo-v2.5-tts-voiceclone', 'test-secret')


@pytest.mark.parametrize('url', ['http://api.xiaomimimo.com/v1', 'https://user:secret@example.com/v1',
                                 'https://example.com/v1?key=secret', 'https://example.com/v1/chat/completions'])
def test_mimo_rejects_wrong_base_url(url):
    with pytest.raises(ValueError):
        validate_endpoint(url, 'mimo-v2.5-tts')
