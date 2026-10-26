"""原片音效、混音与旧无声代理兼容；无需模型或音频设备。"""
import io
import wave

import numpy as np

from backend.source_audio import attach_playback_audio, plan_pcm, source_pcm, asset_pcm
from backend.original_audio import OriginalAudioGate
from backend.storage import LocalStore
from test_streaming import video


def audio(store, samples):
    data = io.BytesIO()
    with wave.open(data, 'wb') as output:
        output.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        output.writeframes(np.asarray(samples, dtype='<i2').tobytes())
    data.seek(0)
    return store.put(data, 10**7)


def test_mix_and_silent_cache(tmp_path):
    store = LocalStore(tmp_path / 'store')
    original = audio(store, np.full(9600, 12000))
    speech = audio(store, np.full(1920, 25000))
    proxy = tmp_path / 'proxy.mp4'
    video(proxy, 5)
    before = proxy.read_bytes()
    assets = [{'id': 'a', 'object': original, 'fps': 25, 'purpose': 'interaction',
               'has_original_audio': True, 'original_audio_types': ['environment'],
               'original_audio_description': '环境声', 'original_audio_source': 'manual'}]
    timeline = {'end_pts': 7680, 'speech_start': 1920, 'speech_end': 3840,
                'segments': [{'asset_id': 'a', 'pts': 0, 'duration_ticks': 7680,
                              'source_indices': [0, 1, 2, 3], 'speed': 1}]}
    result = {'plan': timeline, 'segments': [{'audio': speech, 'audio_start': 0}]}
    attach_playback_audio(result, assets, store)
    with store.get(result['playback_audio']['key']) as handle, wave.open(handle, 'rb') as reader:
        assert reader.getnchannels() == 2
        channels = reader.readframes(reader.getnframes())
    mixed, decisions = OriginalAudioGate().mix(channels, result['original_audio_regions'], 0, 0)
    mixed = np.frombuffer(mixed, dtype='<i2')
    assert decisions[0]['played_original_audio'] is True
    assert len(mixed) == 7680
    assert np.all(mixed[:1920] == 12000)
    assert np.all(mixed[1920:3840] == 32767)
    assert np.all(mixed[3840:] == 12000)
    assert result['segments'][0]['audio'] == speech
    assert result['plan']['speech_start'] == 1920
    assert proxy.read_bytes() == before
    assert np.all(source_pcm(proxy, 0, .16) == 0)


def test_trim_loop_speed_tail_and_reverse(tmp_path):
    store = LocalStore(tmp_path / 'store')
    obj = audio(store, np.arange(24000))
    assets = [{'id': 'a', 'object': obj, 'fps': 25}]
    part = {'asset_id': 'a', 'pts': 0, 'duration_ticks': 7680,
            'source_indices': [2, 4, 2, 4], 'speed': 2}
    pcm = plan_pcm({'end_pts': 7680, 'segments': [part]}, assets, store)
    np.testing.assert_allclose(pcm[[0, 1920, 3840]], [3840, 7680, 3840], atol=2)
    part.update(source_indices=[0, 1, 2, 4], speed=1, tail_speed=2, tail_frames=2)
    pcm = plan_pcm({'end_pts': 7680, 'segments': [part]}, assets, store)
    np.testing.assert_allclose(pcm[[4800, 6720]], [5760, 9600], atol=2)
    reverse = asset_pcm(store.path(obj['key']), 0, .04, {'start': 0, 'end': .2})
    np.testing.assert_allclose(reverse[[0, -1]], [9599, 7680], atol=2)


def test_person_original_is_not_decoded_or_mixed_during_tts(tmp_path, monkeypatch):
    import backend.source_audio as module
    store = LocalStore(tmp_path / 'store')
    speech = audio(store, np.full(1920, 1234))
    def forbidden(*args):
        raise AssertionError('人物原声不应进入解码/混音')
    monkeypatch.setattr(module, 'asset_pcm', forbidden)
    assets = [{'id': 'a', 'object': {'key': 'source'}, 'fps': 25, 'purpose': 'interaction',
        'has_original_audio': True, 'original_audio_types': ['person', 'environment'],
        'original_audio_description': '叹气及衣服摩擦', 'original_audio_source': 'manual'}]
    result = {'plan': {'end_pts': 7680, 'speech_start': 1920, 'speech_end': 3840,
        'segments': [{'asset_id': 'a', 'pts': 0, 'duration_ticks': 7680, 'source_indices': [0, 1, 2, 3]}]},
        'segments': [{'audio': speech, 'audio_start': 0, 'sample_count': 1920}]}
    attach_playback_audio(result, assets, store)
    with store.get(result['playback_audio']['key']) as handle, wave.open(handle, 'rb') as reader:
        channels = np.frombuffer(reader.readframes(reader.getnframes()), dtype='<i2').reshape(-1, 2)
    assert not channels[:, 1].any()
    assert np.all(channels[1920:3840, 0] == 1234)
    assert result['original_audio_regions'] == []


def test_player_uses_plan_origin_for_mix_and_keeps_legacy_offset(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    from workbench.player import Player
    app = QGuiApplication.instance() or QGuiApplication([])
    player = Player(software_clock=True)
    plan = {'speech_start': 1920, 'end_pts': 7680}
    player.offer({'plan': plan, 'playback_audio': {'key': 'mixed'}}, b'\0' * 15360)
    assert player.audio_start == 0
    assert plan['speech_start'] == 1920
    player.offer({'plan': plan}, b'\0' * 3840)
    assert player.audio_start == 1920
    player.stop()
