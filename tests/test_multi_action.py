"""多句台词、无声插入和首尾衔接的开发验证，不调用真实模型。"""
import copy
import pytest

from backend.action_catalog import build_catalog
from backend.adapters import MockModels, validate_decision
from backend.choreography import PlanError
from backend.generation import PerformanceEngine, PerformanceRequest
from backend.storage import LocalStore
from backend.video_groups import group_key
from workbench.player import append_segment_audio
from test_core import edge


def fixture_assets():
    return [edge('talk1', 'A', 'B', purpose='interaction', duration=1, frame_count=25),
            edge('C', 'B', 'C', purpose='transition', allow_speech=False, duration=.4, frame_count=10),
            edge('D', 'C', 'D', purpose='transition', allow_speech=False, duration=.6, frame_count=15),
            edge('talk2', 'D', 'A', purpose='interaction', duration=1, frame_count=25),
            edge('loop', 'A', 'A', purpose='idle')]


def segments(assets):
    ids = {a['id']: group_key(a) for a in assets}
    return [{'id': 1, 'text': '甲', 'emotion': '平静', 'action': {'group_id': ids['talk1']}},
            {'id': 2, 'text': '乙', 'emotion': '开心', 'action': {'group_id': ids['talk2']},
             'before': [{'group_id': ids['C']}, {'group_id': ids['D']}]}]


def generate(tmp_path, assets=None, cues=None):
    assets = fixture_assets() if assets is None else assets
    cues = segments(assets) if cues is None else cues
    request = PerformanceRequest('test', 1, '模拟音色', cues, 'A', 'A', 9)
    return PerformanceEngine(MockModels(), LocalStore(tmp_path)).generate(
        request, assets, {'speaking': ['talk1', 'talk2', 'loop']})


def test_two_speeches_with_ordered_silent_c_d_and_continuous_poses(tmp_path):
    result = generate(tmp_path)
    parts = result['plan']['segments']
    assert [p['asset_id'] for p in parts] == ['talk1', 'C', 'D', 'talk2']
    assert [p['mode'] for p in parts] == ['lip', 'silent', 'silent', 'lip']
    assert all(a['end'] == b['start'] for a, b in zip(parts, parts[1:]))
    assert result['plan']['end'] == 'A'
    assert result['segments'][1]['audio_start'] == 96000
    assert result['sample_count'] == 96000  # 静音不是合成语音样本。
    assert [j['pts'] for j in result['lip_jobs']['segments']] == [0, 96000]
    assert [j['frame_count'] for j in result['lip_jobs']['segments']] == [25, 25]
    assert all(f['asset_id'] == 'talk2' for f in result['lip_jobs']['segments'][1]['frames'])
    assert not result['plan']['degraded']


def test_no_unconditional_return_to_idle_between_sentences(tmp_path):
    assets = [edge('talk1', 'A', 'B', purpose='interaction', duration=1, frame_count=25),
              edge('talk2', 'B', 'A', purpose='interaction', duration=1, frame_count=25)]
    cues = [{'id': i + 1, 'text': '甲', 'emotion': '平静', 'action': {'asset_id': a['id']}}
            for i, a in enumerate(assets)]
    result = generate(tmp_path, assets, cues)
    assert [p['asset_id'] for p in result['plan']['segments']] == ['talk1', 'talk2']
    assert result['segments'][1]['audio_start'] == 48000


def test_unreachable_insertion_is_not_silently_skipped(tmp_path):
    assets = fixture_assets()
    assets[1]['start'] = 'unreachable'
    with pytest.raises(PlanError, match='插入动作'):
        generate(tmp_path, assets)


def test_long_gap_warns_but_keeps_complete_actions(tmp_path):
    assets = fixture_assets()
    assets[1].update(duration=3, frame_count=75)
    result = generate(tmp_path, assets)
    assert any('无声间隔3.60秒' in reason for reason in result['plan']['degraded'])
    c = next(p for p in result['plan']['segments'] if p['asset_id'] == 'C')
    assert c['duration_ticks'] == 144000
    assert len(c['source_indices']) == 75


def test_catalog_and_model_schema_keep_legacy_and_validate_insertions():
    assets = fixture_assets()
    catalog = build_catalog(assets)
    cues = segments(assets)
    value = {'decision': 'reply', 'segments': cues}
    assert validate_decision(value, catalog) == value
    c = next(g for g in catalog if g['id'] == group_key(assets[1]))
    assert c['silent_selectable'] and not c['reply_selectable']
    for before in ([{'group_id': 'invented'}], [{'asset_id': 'C'}],
                   [{'group_id': group_key(assets[1])}] * 5, 'C'):
        bad = copy.deepcopy(value)
        bad['segments'][1]['before'] = before
        with pytest.raises(ValueError):
            validate_decision(bad, catalog)
    assets[1]['enabled'] = False
    with pytest.raises(ValueError, match='可用无声目录'):
        validate_decision(value, build_catalog(assets))
    assert validate_decision({'decision': 'reply', 'segments': [cues[0]]}, catalog)


def test_player_inserts_silence_at_audio_offset_and_rejects_overlap():
    buffers = []
    append_segment_audio(buffers, {'audio_start': 0}, b'\x01\x00' * 48000)
    append_segment_audio(buffers, {'audio_start': 96000}, b'\x02\x00' * 48000)
    pcm = b''.join(buffers)
    assert len(pcm) == 144000 * 2
    assert pcm[48000*2:96000*2] == b'\0' * 96000
    assert pcm[96000*2:] == b'\x02\x00' * 48000
    with pytest.raises(ValueError, match='重叠'):
        append_segment_audio(buffers, {'audio_start': 0}, b'\0\0')


@pytest.mark.parametrize('streaming', [False, True])
def test_file_bridge_keeps_insertions_out_of_lipsync(tmp_path, streaming):
    import wave
    from backend.runtime_media import stream_performance
    from test_streaming import video, wav
    store = LocalStore(tmp_path / 'objects')
    assets = fixture_assets()
    for asset in assets:
        source = tmp_path / (asset['id'] + '.mp4')
        video(source, frames=asset['frame_count'])
        with source.open('rb') as handle:
            asset['object'] = store.put(handle, 1024**2)
    heard = []
    instructions = []

    class TTS:
        def synthesize(self, *args, **kwargs):
            instructions.append(kwargs['instruct'])
            return wav(48000), {}

    class Lips:
        def render(self, source, audio, **options):
            with wave.open(str(audio), 'rb') as reader:
                heard.append(reader.getnframes())
            return source.read_bytes()

    class StreamingLips:
        def start_stream(self, source, audio, *args):
            with wave.open(str(audio), 'rb') as reader:
                heard.append(reader.getnframes())
            return {'id': str(len(heard))}

        def wait_stream(self, *args):
            return None

    cues = segments(assets)
    cues[0]['tts_instruct'] = '亲切自然，轻声回应'
    request = PerformanceRequest('test', 1, 'test', cues, 'A', 'A', 3)
    results = list(stream_performance(request, {}, assets, {'speaking': ['talk1', 'talk2', 'loop']},
                   TTS(), StreamingLips() if streaming else Lips(), store, tmp_path / 'cache', fit_speed_max=1.0))
    chunks = [c for c in results if c.get('kind') != 'render_complete']
    assert heard == [48000, 48000]
    assert instructions == ['亲切自然，轻声回应', '用开心的语气说。']
    assert len(chunks) == 2
    assert [p['asset_id'] for c in chunks for p in c['plan']['segments']] == ['talk1', 'C', 'D', 'talk2']
    assert chunks[0]['plan']['end'] == 'B'
    assert chunks[1]['plan']['speech_start'] == 48000
    assert chunks[1]['offset'] == 48000
    assert chunks[1]['final']


@pytest.mark.parametrize('value', ['', '   ', None, 1, [], '长' * 181])
def test_tts_instruct_validation(value):
    cues = segments(fixture_assets())
    cues[0]['tts_instruct'] = value
    with pytest.raises(ValueError, match='语气指令'):
        validate_decision({'decision': 'reply', 'segments': cues})


def test_tts_instruct_reaches_engine_without_changing_plan(tmp_path):
    class Models(MockModels):
        calls = []

        def speech(self, text, voice, emotion, tts_instruct=None):
            self.calls.append((text, emotion, tts_instruct))
            return super().speech(text, voice, emotion)

    assets = fixture_assets()
    cues = segments(assets)
    cues[0]['tts_instruct'] = '亲切自然，轻声回应'
    validate_decision({'decision': 'reply', 'segments': cues}, build_catalog(assets))
    models = Models()
    result = PerformanceEngine(models, LocalStore(tmp_path)).generate(
        PerformanceRequest('test', 1, 'test', cues, 'A', 'A', 9), assets,
        {'speaking': ['talk1', 'talk2', 'loop']})
    assert models.calls == [('甲', '平静', '亲切自然，轻声回应'), ('乙', '开心', None)]
    assert result['plan'] == generate(tmp_path / 'baseline')['plan']


@pytest.mark.parametrize('parallel', [False, True])
def test_prepared_speech_preserves_per_segment_instructions(tmp_path, parallel):
    from backend.runtime_media import prepare_speech
    from test_streaming import wav

    class TTS:
        def synthesize(self, text, **kwargs):
            assert kwargs['instruct'] == {'甲': '轻声回应', '乙': '用开心的语气说。'}[text]
            return wav(48000), {}

    tts = TTS()
    tts.parallel = parallel
    cues = segments(fixture_assets())
    cues[0]['tts_instruct'] = '轻声回应'
    prepared = prepare_speech(PerformanceRequest('test', 1, 'test', cues, 'A', 'A', 9),
                              {}, tts, LocalStore(tmp_path))
    assert [samples for _, samples in prepared] == [48000, 48000]
