"""原声内容约束、真实消费冷却及历史精确版本推断；不调用模型。"""
import io
import wave

import numpy as np
import pytest

from backend.original_audio import infer_prompt, permission, OriginalAudioGate, COOLDOWN_SAMPLES, AUDIO_LAYOUT
from backend.schemas import OriginalAudioEdit
from backend.database import Entity
from test_core import client


def asset(**extra):
    return {'purpose': 'interaction', 'has_original_audio': True, 'original_audio_types': ['environment'],
            'original_audio_description': '室内环境声', 'original_audio_source': 'manual', **extra}


@pytest.mark.parametrize('extra,tts,allowed', [
    ({}, True, True), ({'original_audio_types': ['effect']}, True, True),
    ({'original_audio_types': ['person']}, True, False),
    ({'original_audio_types': ['person', 'environment']}, True, False),
    ({'original_audio_types': ['person']}, False, True),
    ({'purpose': 'idle'}, False, False), ({'purpose': 'transition'}, False, False),
    ({'has_original_audio': None}, False, False), ({'has_original_audio': False}, False, False),
    ({'original_audio_source': 'prompt'}, False, False),
    ({'original_audio_types': ['other']}, False, False),
])
def test_audio_rules_are_programmatic(extra, tts, allowed):
    assert permission(asset(**extra), tts)[0] is allowed


def test_idle_prefers_quiet_within_stable_candidates_without_chasing_transitions():
    import random
    from backend.selection import choose_grouped
    from test_core import edge
    noisy = edge('noisy', has_original_audio=True, original_audio_source='manual')
    quiet = edge('quiet', has_original_audio=False, original_audio_source='no_track')
    transition = edge('transition', end='B', has_original_audio=False, original_audio_source='manual')
    options = [noisy, quiet, transition]
    chosen, _ = choose_grouped(options, options, {'quiet': 100}, ['quiet'], random.Random(1),
                               prefer_stable=True, prefer_quiet=True)
    assert chosen['id'] == 'quiet'
    chosen, _ = choose_grouped([noisy, transition], options, {}, [], random.Random(1),
                               prefer_stable=True, prefer_quiet=True)
    assert chosen['id'] == 'noisy'


def test_prompt_inference_distinguishes_negations_and_never_confirms():
    inferred = infer_prompt('overall_soundscape: NO BACKGROUND MUSIC. No audible breathing, panting or sighing. Only quiet room tone and clothing rustle. non_diegetic_music: N/A')
    assert inferred['original_audio_types'] == ['environment']
    assert inferred['original_audio_source'] == 'prompt'
    assert permission(asset(**inferred), False)[0] is False
    inferred = infer_prompt('overall_soundscape: A short sigh with room tone and a chime. non_diegetic_music: N/A')
    assert set(inferred['original_audio_types']) == {'person', 'environment', 'effect'}
    assert infer_prompt('no sound section')['has_original_audio'] is None


def stereo(length=100):
    return np.column_stack((np.full(length, 1000), np.full(length, 2000))).astype('<i2').tobytes()


def test_cooldown_uses_consumed_end_and_is_global_across_videos():
    gate = OriginalAudioGate()
    region = [{'start': 0, 'end': 100, 'asset_id': 'a'}]
    _, decisions = gate.mix(stereo(), region, 0, 0)
    assert decisions[0]['played_original_audio']
    assert gate.last_end is None  # 尚未消费，预开或提交不算已听见。
    gate.observe(100)
    assert gate.last_end == 100
    different = [{**region[0], 'asset_id': 'another-group'}]
    pcm, decisions = gate.mix(stereo(), different, COOLDOWN_SAMPLES + 99, 100)
    assert not decisions[0]['played_original_audio']
    assert np.all(np.frombuffer(pcm, dtype='<i2') == 1000)  # 只保留台词。
    _, decisions = gate.mix(stereo(), different, COOLDOWN_SAMPLES + 100, COOLDOWN_SAMPLES + 100)
    assert decisions[0]['played_original_audio']


def test_cancelled_unheard_audio_does_not_consume_cooldown_and_silence_is_free():
    gate = OriginalAudioGate()
    region = [{'start': 0, 'end': 100, 'asset_id': 'a'}]
    gate.mix(stereo(), region, 1000, 0)
    _, decisions = gate.mix(stereo(), region, 2000, 500)
    assert decisions[0]['played_original_audio']
    silent = np.zeros((100, 2), dtype='<i2').tobytes()
    gate = OriginalAudioGate()
    gate.mix(silent, region, 0, 0)
    gate.observe(100)
    assert gate.last_end is None


def test_partial_playback_cooldown_starts_at_heard_end():
    gate = OriginalAudioGate()
    region = [{'start': 0, 'end': 100, 'asset_id': 'a'}]
    gate.mix(stereo(), region, 0, 0)
    gate.observe(40)
    assert gate.last_end == 40
    _, decisions = gate.mix(stereo(), region, COOLDOWN_SAMPLES + 40, 40)
    assert decisions[0]['played_original_audio']


def test_irrevocably_submitted_device_tail_is_included_when_switching():
    gate = OriginalAudioGate()
    region = [{'start': 0, 'end': 100, 'asset_id': 'a'}]
    gate.mix(stereo(), region, 0, 0)
    _, decisions = gate.mix(stereo(), region, COOLDOWN_SAMPLES + 40, 40, submitted=100)
    assert gate.last_end == 100
    assert not decisions[0]['played_original_audio']


def test_device_restart_keeps_cooldown_within_same_session(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    import workbench.player as module
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(module.time, 'monotonic', lambda: 100.0)
    player = module.Player(software_clock=True)
    player.start_session('same-session')
    player.original_audio_gate.last_end = 100
    player.output_consumed = 100
    player.stop()
    player.start_session('same-session')
    _, decisions = player.original_audio_gate.mix(stereo(), [{'start': 0, 'end': 100, 'asset_id': 'a'}], 0, 0)
    assert not decisions[0]['played_original_audio']
    player.stop()
    player.start_session('different-session')
    assert player.original_audio_gate.last_end is None
    player.stop()


def test_invalid_sound_metadata_rejected():
    with pytest.raises(ValueError):
        OriginalAudioEdit(version=1, has_original_audio=True)
    with pytest.raises(ValueError):
        OriginalAudioEdit(version=1, has_original_audio=False, original_audio_types=['person'])


def test_legacy_mix_falls_back_to_tts_and_split_format_is_explicit():
    from workbench.player import playback_segments, read_playback_wav
    task = {'playback_audio': {'checksum': 'legacy'}, 'segments': [{'audio': {'checksum': 'tts'}}]}
    assert playback_segments(task) == task['segments'] and task['_tts_only']
    task['audio_layout'] = AUDIO_LAYOUT
    assert playback_segments(task) == [{'audio': task['playback_audio']}]
    data = io.BytesIO()
    with wave.open(data, 'wb') as writer:
        writer.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        writer.writeframes(stereo())
    with wave.open(io.BytesIO(data.getvalue()), 'rb') as reader:
        assert read_playback_wav(reader, task) == stereo()


def test_metadata_endpoint_versions_and_keeps_media_caches(client):
    service = client.service
    with service.db.transaction() as db:
        row = service.db.add(db, 'asset', {'object': {'key': 'source'}, 'enabled': True,
            'proxy': {'checksum': 'unchanged'}, 'lip_ready': True}, 'available', id='sound-asset')
        version = row.version
    value = {'version': version, 'has_original_audio': True, 'original_audio_types': ['person'],
             'original_audio_description': '人物轻叹一声'}
    response = client.put('/api/assets/sound-asset/original-audio', json=value)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row['original_audio_source'] == 'manual'
    assert row['enabled'] and row['lip_ready'] and row['proxy']['checksum'] == 'unchanged'
    assert client.put('/api/assets/sound-asset/original-audio', json=value).status_code == 409


def test_backfill_uses_exact_old_revision_and_preserves_manual(client):
    from backend.planning import Planning
    service = client.service
    with service.db.transaction() as db:
        service.db.add(db, 'planning_card', {'script_revision': 2,
            'script': {'prompt': 'overall_soundscape: Only room tone. non_diegetic_music: N/A'}}, id='sound-card')
        service.db.add(db, 'planning_revision', {'script_revision': 1,
            'script': {'prompt': 'overall_soundscape: A short sigh. non_diegetic_music: N/A'}}, parent='sound-card')
        service.db.add(db, 'batch', {'planning_card_id': 'sound-card', 'planning_script_revision': 1}, id='sound-batch')
        service.db.add(db, 'asset', {'object': {'key': 'missing-source'}}, 'available', 'sound-batch', 'old-sound')
        service.db.add(db, 'asset', asset(object={'key': 'manual-source'}), 'available', 'sound-batch', 'manual-sound')
        service.db.add(db, 'asset', {'object': {'key': 'removed'}}, 'removed', 'sound-batch', 'removed-sound')
        result = Planning(service).backfill_audio(db)
        assert result['inferred'] == 1 and result['preserved'] == 1
        assert db.get(Entity, 'old-sound').data['original_audio_types'] == ['person']
        assert db.get(Entity, 'manual-sound').data['original_audio_source'] == 'manual'
        assert 'has_original_audio' not in db.get(Entity, 'removed-sound').data
        version = db.get(Entity, 'old-sound').version
        Planning(service).backfill_audio(db)
        assert db.get(Entity, 'old-sound').version == version


def test_backfill_cli_dry_run_rolls_back_and_apply_saves_backup(client, tmp_path, monkeypatch):
    import json
    import scripts.backfill_original_audio as migration
    service = client.service
    with service.db.transaction() as db:
        service.db.add(db, 'asset', {'object': {'key': 'no-file'}}, 'available', id='migration-sound')
    monkeypatch.setattr(migration, 'project_path', lambda value: tmp_path / 'backups')
    result = migration.run(service.config)
    assert not result['applied']
    with service.db.transaction() as db:
        assert 'original_audio_source' not in db.get(Entity, 'migration-sound').data
    result = migration.run(service.config, apply=True)
    snapshot = json.loads(__import__('pathlib').Path(result['backup']).read_text(encoding='utf-8'))
    assert snapshot['before'][0]['metadata'] == {}
    with service.db.transaction() as db:
        assert db.get(Entity, 'migration-sound').data['original_audio_source'] == 'unknown'
