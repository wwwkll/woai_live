"""真实帧序及策划弱关联、幂等、失败重试；不调用外部模型/口型服务。"""
import copy
import io
import uuid

import av
import numpy as np
import pytest

from backend import media, reversing
from backend.database import Entity, VideoGroup
from backend.planning import Script
from backend.prompts import PromptEdit, save
from test_core import client, seed, eventually
from test_planning import confirmed, action, create, turn


@pytest.fixture(autouse=True)
def deterministic_worker(client):
    # 本专项手动推进每个媒体阶段，避免后台线程与故障注入争抢同一任务。
    client.service.pipeline.put(None)
    client.service.pipeline_thread.join(timeout=3)
    assert not client.service.pipeline_thread.is_alive()


def movie(path):
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        for i in range(25):
            pixels = np.full((48, 64, 3), 20+i*8, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format='rgb24')
            frame.pts = i
            for packet in stream.encode(frame): output.mux(packet)
        for packet in stream.encode(): output.mux(packet)
    return path.read_bytes()


def averages(path):
    with av.open(str(path)) as c:
        assert not c.streams.audio
        frames = list(c.decode(video=0))
        assert all(a.time < b.time for a, b in zip(frames, frames[1:]))
        return [float(f.to_ndarray(format='rgb24').mean()) for f in frames]


def prepare_card(client, reversible=True):
    batch, card = confirmed(client)
    if reversible:
        script = {**card['script'], 'reversible': True, 'reverse_name': '反向回落',
                  'reverse_description': '人物缓慢回落到自然姿态。', 'reverse_category': '回落',
                  'reverse_emotion': '平静', 'reverse_allow_speech': True}
        r = client.put('/api/planning/cards/'+card['id'], json={'version': card['version'], 'script': script})
        assert r.status_code == 200, r.text
        card = action(client, r.json(), 'confirm')
    return batch, card


def import_batch(client, card):
    r = client.post('/api/planning/cards/'+card['id']+'/import-batch', headers={'Idempotency-Key': uuid.uuid4().hex})
    assert r.status_code == 200, r.text
    return r.json()


def upload(client, batch, content, id=None):
    id = id or uuid.uuid4().hex
    r = client.post('/api/import-batches/'+batch['batch_id']+'/items/'+id,
                    files={'file': ('result.mp4', content, 'video/mp4')})
    assert r.status_code == 200, r.text
    assert r.json()['status'] != 'failed', r.text
    return r.json()


def test_real_video_reverse_crop_frames_and_timestamps(tmp_path):
    source, target = tmp_path/'source.mp4', tmp_path/'target.mp4'
    movie(source)
    meta = media.reverse_video(source, target, start=.2, end=.8)
    original, reversed_frames = averages(source)[5:20], averages(target)
    assert meta['fps'] == 25 and meta['frame_count'] == 15 and meta['duration'] == .6
    assert len(reversed_frames) == len(original)
    assert max(abs(a-b) for a,b in zip(original[::-1], reversed_frames)) < 6


def test_reverse_metadata_validation_and_old_defaults(client):
    _, card = prepare_card(client, False)
    assert Script.model_validate(card['script']).reversible is False
    for extra in ({'reversible': True}, {'reversible': True, 'reverse_name': '名称',
                  'reverse_category': '回落', 'reverse_description': 'english'}):
        r = client.put('/api/planning/cards/'+card['id'], json={
            'version': card['version'], 'script': {**card['script'], **extra}})
        assert r.status_code == 422


def test_transition_swaps_endpoints_and_both_groups_remain_linked(client, tmp_path):
    seed(client)
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'pose', {'avatar_id': 'avatar', 'scene_id': '', 'name': '侧身',
            'reference': db.get(Entity, 'A').data['reference']}, id='B')
    batch = create(client, pose_ids=['A', 'B'], purposes=['transition'])
    card = turn(client, batch['id'])['cards'][0]
    card = action(client, card, 'select')
    card = turn(client, batch['id'], 'expand', card)['cards'][0]
    script = {**card['script'], 'reversible': True, 'reverse_name': '回正面', 'reverse_category': '回正',
              'reverse_description': '人物从侧身缓慢转回正面。', 'reverse_allow_speech': False}
    card = client.put('/api/planning/cards/'+card['id'], json={'version': card['version'], 'script': script}).json()
    card = action(client, card, 'confirm')
    source = import_batch(client, card)
    content = movie(tmp_path/'source.mp4')
    first = upload(client, source, content)
    with client.service.db.transaction() as db:
        assert (first['start'], first['end']) == ('A', 'B')
        reverse = db.get(Entity, first['reverse_asset_id'])
        assert (reverse.data['start'], reverse.data['end']) == ('B', 'A')
        assert reverse.data['allow_speech'] is False
    # 关闭标记不解除已创建双组弱关联，继续追加且不改原组资料。
    card = client.get('/api/planning/batches/'+batch['id']).json()['cards'][0]
    card = client.put('/api/planning/cards/'+card['id'], json={'version': card['version'],
        'script': {**card['script'], 'reversible': False}}).json()
    card = action(client, card, 'confirm')
    assert import_batch(client, card)['reverse_group_id'] == source['reverse_group_id']


def test_weak_link_both_groups_edited_repeated_upload_and_idempotence(client, tmp_path):
    batch, card = prepare_card(client)
    source = import_batch(client, card)
    content = movie(tmp_path/'source.mp4')
    item_id = uuid.uuid4().hex
    first = upload(client, source, content, item_id)
    assert first['reverse_asset_id']
    assert upload(client, source, content, item_id)['id'] == first['id']
    with client.service.db.transaction() as db:
        before = copy.deepcopy(db.get(Entity, card['id']).data['script'])
        reverse = db.get(Entity, first['reverse_asset_id'])
        assert reverse.group_id == source['reverse_group_id'] and not reverse.data['object']
        assert reverse.data['reverse_job']['object'] == first['object']
        assert len(client.service.db.list(db, 'asset', source['batch_id'])) == 2
    for group_id, description in [(source['group_id'], '正向独立新说明'), (source['reverse_group_id'], '反向独立新说明')]:
        client.service.save_video_group({'avatar_id': 'avatar', 'name': description, 'description': description,
                                         'category': '独立分类'}, group_id)
    next_batch = import_batch(client, card)
    assert next_batch['group_id'] == source['group_id']
    assert next_batch['reverse_group_id'] == source['reverse_group_id']
    second = upload(client, next_batch, content)
    assert second['description'] == '正向独立新说明' and second['category'] == '独立分类'
    with client.service.db.transaction() as db:
        assert db.get(Entity, second['reverse_asset_id']).data['description'] == '反向独立新说明'
        assert db.get(Entity, card['id']).data['script'] == before
        assert len(client.service.db.list(db, 'planning_asset', card['id'])) == 4
        assert db.get(VideoGroup, source['group_id']).name == '正向独立新说明'
    result = client.get('/api/planning/batches/'+batch['id']).json()
    assert len(result['assets']) == 4
    for item in result['assets']:
        side = '反向' if item['asset'].get('reverse_job') else '正向'
        assert item['asset']['group_name'] == side+'独立新说明'
        assert item['asset']['group_description'] == side+'独立新说明'
    listed = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'batch_id': batch['id']}).json()['items'][0]
    assert all(item['asset'].get('group_name') for item in listed['assets'])


def test_manual_reverse_preserves_original_and_retries_failure(client, tmp_path, monkeypatch):
    _, card = prepare_card(client, False)
    source_batch = import_batch(client, card)
    forward = upload(client, source_batch, movie(tmp_path/'source.mp4'))
    value = {'version': forward['version'], 'key': 'same', 'name': '手动反向组', 'description': '反向动作说明',
             'category': '回落', 'emotions': ['平静'], 'allow_speech': True}
    r = client.post('/api/assets/'+forward['id']+'/reverse', json=value)
    assert r.status_code == 200, r.text
    reverse = r.json()
    assert reverse['group_id'] != forward['group_id'] and not reverse['enabled']
    assert client.post('/api/assets/'+forward['id']+'/reverse', json=value).json()['id'] == reverse['id']
    real = media.reverse_video
    monkeypatch.setattr(media, 'reverse_video', lambda *a, **kw: (_ for _ in ()).throw(ValueError('测试磁盘失败')))
    assert not reversing.prepare(client.service, reverse['id'])
    with client.service.db.transaction() as db:
        assert db.get(Entity, reverse['id']).data['reverse_state'] == 'failed'
        assert db.get(Entity, forward['id']).data['object'] == forward['object']
    client.service.retry_media(reverse['id'])
    monkeypatch.setattr(media, 'reverse_video', real)
    assert reversing.prepare(client.service, reverse['id'])
    with client.service.db.transaction() as db:
        row = db.get(Entity, reverse['id'])
        assert row.data['reverse_state'] == 'ready' and row.data['object'] != forward['object']
        assert row.data['trim_start'] == 0 and row.data['trim_end'] == 1
        assert not row.data['enabled'] and row.data['confirmed']
        assert row.data['endpoint_source'] == 'planning_generation'
        obj = row.data['object']
    assert averages(client.service.store.path(obj['key']))[0] > 200


@pytest.mark.parametrize('text', ['用户自定义策划规则', '字'*30000], ids=['custom', 'old-max-length'])
def test_existing_prompt_upgrade_keeps_custom_text_and_revision(client, text):
    save(client.service, 'planning', PromptEdit(version=0, content=text, note='人工'))
    # Planning实例在main闭包中；显式初始化同一服务验证升级幂等。
    from backend.planning import Planning
    planning = Planning(client.service)
    planning.initialize()
    planning.initialize()
    item = next(x for x in client.get('/api/prompts').json()['items'] if x['id'] == 'planning')
    assert item['version'] == 2 and item['content'].startswith(text)
    assert item['content'].count('【可反向素材与弱关联视频组 v1】') == 1
    assert item['content'].count('【策略生产交互 v1】') == 1


def test_reverse_pending_recovery_and_independent_lip_cache(client, tmp_path, monkeypatch):
    from backend.adapters import LocalLipSync
    _, card = prepare_card(client)
    batch = import_batch(client, card)
    forward = upload(client, batch, movie(tmp_path/'source.mp4'))
    reverse_id = forward['reverse_asset_id']
    with client.service.db.transaction() as db:
        lip = db.get(Entity, 'lip_sync')
        client.service.db.change(lip, {**lip.data, 'provider': 'musetalk', 'endpoint': 'http://mock.local'})
    client.service.simulation = False
    queued = []
    monkeypatch.setattr(client.service.pipeline, 'put', queued.append)
    client.service.initialize()
    assert reverse_id in [item[0] for item in queued]
    prepared = []
    def prepare(self, path):
        prepared.append(path.read_bytes())
        return {'key': str(len(prepared)), 'frames': 25, 'fps': 25, 'seconds': 1}
    monkeypatch.setattr(LocalLipSync, 'prepare_avatar', prepare)
    client.service.process_media(forward['id'])
    client.service.process_media(reverse_id)
    eventually(lambda: not client.service.gpu_busy())  # 两条口型缓存由GPU线程串行完成后发布。
    with client.service.db.transaction() as db:
        a, b = db.get(Entity, forward['id']).data, db.get(Entity, reverse_id).data
        assert a['media_state'] == b['media_state'] == 'ready'
        assert a['lip_cache_state'] == b['lip_cache_state'] == 'ready'
        assert a['lip_cache_key'] != b['lip_cache_key']
        assert a['proxy'] != b['proxy'] and not b['enabled']
    assert len(prepared) == 2 and prepared[0] != prepared[1]


@pytest.mark.parametrize('automatic', [False, True])
def test_reverse_eligibility_tracks_live_counterpart_and_deletion(client, tmp_path, automatic):
    _, card = prepare_card(client, automatic)
    batch = import_batch(client, card)
    forward = upload(client, batch, movie(tmp_path/'eligibility.mp4'))
    def listed(id):
        return next(a for a in client.get('/api/assets').json()['items'] if a['id'] == id)
    def request(key):
        return client.post('/api/assets/'+forward['id']+'/reverse', json={
            'version': listed(forward['id'])['version'], 'key': key, 'name': '反向独立组',
            'description': '从动作终点自然回落', 'category': '回落', 'emotions': ['平静'], 'allow_speech': True})
    if automatic:
        reverse_id = forward['reverse_asset_id']
    else:
        assert listed(forward['id'])['can_reverse']
        created = request('first')
        assert created.status_code == 200, created.text
        reverse_id = created.json()['id']
        assert request('first').json()['id'] == reverse_id
    assert listed(forward['id'])['can_reverse'] is False
    assert reverse_id in listed(forward['id'])['reverse_asset_ids']
    assert listed(reverse_id)['can_reverse'] is False
    assert request('duplicate').status_code == 409
    # 旧数据只有reverse_job回指、没有正向指针也能识别；筛选到单组不丢失关联。
    with client.service.db.transaction() as db:
        source = db.get(Entity, forward['id'])
        data = dict(source.data);data.pop('reverse_asset_id', None)
        client.service.db.change(source, data)
        reverse = db.get(Entity, reverse_id)
        client.service.db.change(reverse, {**reverse.data, 'reverse_state': 'failed'}, 'failed')
    assert listed(forward['id'])['can_reverse'] is False
    assert client.get('/api/assets', params={'group_id': forward['group_id']}).json()['items'][0]['can_reverse'] is False
    assert request('failed-duplicate').status_code == 409
    # 即使反向视频已有源文件，仍禁止倒放产物再次倒放。
    assert reversing.prepare(client.service, reverse_id)
    reverse = listed(reverse_id)
    assert reverse['object'] and reverse['can_reverse'] is False
    invalid = client.post('/api/assets/'+reverse_id+'/reverse', json={
        'version': reverse['version'], 'key': 'reverse-again', 'name': '禁止重复倒放',
        'description': '不可从反向产物再次生成', 'category': '回落', 'emotions': ['平静']})
    assert invalid.status_code == 409
    assert client.delete('/api/assets/'+reverse_id).status_code == 200
    assert listed(forward['id'])['can_reverse'] is True
    recreated = request('after-delete')
    assert recreated.status_code == 200, recreated.text
    assert recreated.json()['id'] != reverse_id
    assert listed(forward['id'])['can_reverse'] is False
