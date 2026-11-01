"""真实编码反例、场景隔离、首次补选与完整颜色版本的发布/回退。"""
import io
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from backend import color_matching as colors, media
from backend.database import Entity, VideoGroup, dump
from backend.schemas import AssetEdit
from scripts.verify_color_matching import write_video
from test_core import client, seed, eventually


@pytest.fixture
def reference(tmp_path):
    image = Image.new('RGB', (320, 568), (155, 142, 116))
    d = ImageDraw.Draw(image)
    d.rectangle((90, 150, 230, 500), fill=(90, 80, 70))
    # 各角背景仍同一画面，可用于局部结构和色彩比较。
    for x in range(0, 320, 20):
        d.line((x, 0, x, 568), fill=(154, 141, 115))
    path = tmp_path/'reference.png'
    image.save(path)
    return path


@pytest.mark.parametrize('mode', ['normal', 'bias', 'watermark_one', 'watermark_two', 'occlusion', 'drift', 'two_modes', 'blocked'])
def test_encoded_perturbations(reference, tmp_path, mode):
    source = tmp_path/f'{mode}.mp4'
    bias = write_video(source, colors.standard_image(reference), mode)
    result = colors.analyze(source, reference)
    if mode in ('drift', 'two_modes', 'blocked'):
        assert result['state'] == 'review', result
    else:
        assert result['usable'], result
        assert np.max(np.abs(np.array(result['gain'])*bias-1)) < .06
        if mode == 'occlusion':
            assert .04 <= result['invalid_ratio'] <= .12
        output = tmp_path/'corrected.mp4'
        meta = media.normalize(source, output, resolution='original', color={**result, 'matrix': 'bt601'})
        assert meta['fps'] == 25
        check = colors.analyze(output, reference, centers=result['centers'])
        assert check['before_delta_e76'] < 3, check


def test_mean_sample_not_single_pixel(reference):
    r = np.asarray(colors.standard_image(reference))
    v = r.copy()
    v[round(568*.06), round(320*.06)] = [255, 0, 255]
    rows = colors.measurements(v, r, colors.CENTERS, 'srgb')
    assert np.max(np.abs(rows[0][0]-1)) < .01


def test_fixed_positions_with_various_watermarks(reference):
    original = colors.standard_image(reference)
    r = np.asarray(original)
    rows = []
    rng = np.random.default_rng(20261021)
    for index in range(40):
        image = original.convert('RGBA')
        layer = Image.new('RGBA', image.size)
        draw = ImageDraw.Draw(layer)
        # 位置、透明度、颜色和内容变动；不根据平台名字或水印移动采样区。
        for corner in rng.choice(4, 2, replace=False):
            x, y = colors.CENTERS[corner]
            draw.text((int(x*320)-3, int(y*568)-3), 'X' if index%2 else 'A',
                      fill=(*rng.integers(20, 240, 3).tolist(), int(rng.integers(70, 220))))
        pixels = np.asarray(Image.alpha_composite(image, layer).convert('RGB'))
        rows.append(colors.measurements(pixels, r, colors.CENTERS, 'srgb'))
    result = colors.estimate(rows, list(np.arange(40)/25), [1/25]*40)
    assert result['usable'], result
    assert np.max(np.abs(np.array(result['gain'])-1)) < .02


def test_known_linear_gains_without_codec_quantization():
    bias = np.array([1.1, .98, .92])
    records = [(1/bias, np.array([.2, .3, .4])*bias, np.array([.2, .3, .4]), 0., 0., 1.) for _ in range(4)]
    result = colors.estimate([records]*40, list(np.arange(40)/25), [1/25]*40)
    assert result['usable']
    assert np.max(np.abs(np.asarray(result['gain'])*bias-1)) < 1e-10


def test_matching_means_different_structure_is_not_background():
    r = np.full((256, 256, 3), 150, np.uint8)
    v = r.copy()
    v[10:15, 10:20] = 90
    v[15:20, 10:20] = 210
    row = colors.measurements(v, r, colors.CENTERS, 'srgb')[0]
    assert row is None or row[3] > .14 or row[4] > .22


def test_image_alpha_and_orientation(reference, tmp_path):
    transparent = Image.new('RGBA', (128, 128), (50, 60, 70, 0))
    buffer = io.BytesIO()
    transparent.save(buffer, 'PNG');buffer.seek(0)
    with pytest.raises(ValueError, match='透明'):
        colors.standard_image(buffer)
    picture = Image.new('RGB', (100, 150))
    exif = picture.getexif();exif[274] = 6
    p = tmp_path/'rotated.jpg';picture.save(p, exif=exif)
    assert colors.standard_image(p).size == (150, 100)


def wait_asset(client, asset_id):
    deadline = time.monotonic()+20
    while time.monotonic() < deadline:
        with client.service.lock, client.service.db.transaction() as db:
            row = db.get(Entity, asset_id)
            result = dump(row)
        if not result.get('color_building') and not result.get('color_pending') and result.get('media_state') in ('ready', 'failed'):
            return result
        time.sleep(.05)
    raise AssertionError('素材流水线未完成')


def import_video(client, reference, tmp_path, start=''):
    source = tmp_path/'normal.mp4'
    write_video(source, colors.standard_image(reference), 'normal')
    with reference.open('rb') as f:
        assert client.post('/api/pose-states/A/reference', files={'file': ('ref.png', f, 'image/png')}).status_code == 200
    batch = client.post('/api/import-batches', json={'purpose': 'idle'}).json()
    if start:
        assert client.put('/api/import-batches/'+batch['id'], json={'defaults': {'start': start, 'end': start}}).status_code == 200
    with source.open('rb') as f:
        response = client.post('/api/import-batches/'+batch['id']+'/items/color1', files={'file': ('test.mp4', f, 'video/mp4')})
    assert response.status_code == 200, response.text
    return wait_asset(client, 'color1')


def test_first_selection_rebuilds_but_later_pose_switch_keeps_version(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path)
    assert initial['color_analysis']['state'] == 'waiting_reference'
    values = AssetEdit.model_validate({**{k: initial[k] for k in AssetEdit.model_fields if k in initial}, 'start': 'A', 'end': 'A'})
    client.service.edit_asset('color1', values)
    applied = wait_asset(client, 'color1')
    assert applied['color_version'] and applied['color_analysis']['state'] == 'unchanged', applied
    fingerprint = applied['color_version']['fingerprint']
    other = client.post('/api/pose-states', json={'name': '另一动作'}).json()['id']
    values.start = other
    changed = client.service.edit_asset('color1', values)
    assert changed['color_version']['fingerprint'] == fingerprint
    assert not changed.get('color_pending')
    with reference.open('rb') as f:
        client.post('/api/pose-states/'+other+'/reference', files={'file': ('ref.png', f, 'image/png')})
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'color1')
        assert row.data['color_version']['fingerprint'] == fingerprint
        assert not row.data.get('color_pending')


def test_scene_isolation_and_batch_freezes_owner(client):
    first = client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '在家'}).json()
    second = client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '户外'}).json()
    assert client.post('/api/avatars/avatar/scene', json={'scene_id': first['id']}).status_code == 200
    poses = client.get('/api/pose-states').json()
    assert len(poses) == 1 and poses[0]['scene_id'] == first['id']
    batch = client.post('/api/import-batches', json={}).json()
    assert batch['scene_id'] == first['id']
    group = client.post('/api/video-groups', json={'name': '动作'}).json()
    assert group['scene_id'] == first['id']
    assert client.post('/api/avatars/avatar/scene', json={'scene_id': second['id']}).status_code == 200
    assert client.get('/api/video-groups').json() == []
    assert client.put('/api/import-batches/'+batch['id'], json={'defaults': {'start': client.get('/api/pose-states').json()[0]['id']}}).status_code == 409
    assert client.post('/api/import-batches', json={'group_id': group['id']}).status_code == 409
    wrong = client.post('/api/sessions/start', json={'avatar_id': 'avatar', 'scene_id': first['id']},
                        headers={'Idempotency-Key': 'wrong-scene'})
    assert wrong.status_code == 409
    assert '场景' in wrong.json()['detail']
    with client.service.db.transaction() as db:
        group_row = db.get(VideoGroup, group['id'])
        before = dict(group_row.data)
        asset = client.service.db.add(db, 'asset', {'avatar_id': 'avatar', 'scene_id': first['id'],
                                                    'name': '同场景重复归类'}, id='same-scene')
        asset.group_id = group['id']
    assert client.post('/api/assets/same-scene/scene', json={'scene_id': first['id']}).status_code == 200
    with client.service.db.transaction() as db:
        assert db.get(VideoGroup, group['id']).data == before


def test_batch_group_edit_first_calibrates_and_preserves_description(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path)
    response = client.post('/api/video-groups/batch', json={
        'ids': [initial['group_id']], 'avatar_id': 'avatar',
        'fields': {'start': 'A', 'end': 'A', 'description': '保留组动作描述'}})
    assert response.status_code == 200, response.text
    applied = wait_asset(client, initial['id'])
    assert applied.get('color_version'), applied
    assert applied['description'] == '保留组动作描述'
    fingerprint = applied['color_version']['fingerprint']
    response = client.post('/api/video-groups/batch', json={
        'ids': [initial['group_id']], 'fields': {'description': '更新动作描述'}})
    assert response.status_code == 200, response.text
    with client.service.db.transaction() as db:
        data = db.get(Entity, initial['id']).data
        assert data['color_version']['fingerprint'] == fingerprint
        assert not data.get('color_pending')


def test_batch_group_edit_rejects_other_scene_and_pose_updates_allow_same_name(client):
    scenes = [client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': name}).json()
              for name in ('室内', '室外')]
    groups, poses = [], []
    for scene in scenes:
        assert client.post('/api/avatars/avatar/scene', json={'scene_id': scene['id']}).status_code == 200
        groups.append(client.post('/api/video-groups', json={'name': '当前动作组'}).json())
        poses.append(client.post('/api/pose-states', json={'name': '相同动作'}).json())
    response = client.post('/api/video-groups/batch', json={
        'ids': [groups[1]['id'], groups[0]['id']], 'fields': {'description': '禁止跨场景覆盖'}})
    assert response.status_code == 409
    with client.service.db.transaction() as db:
        assert db.get(VideoGroup, groups[1]['id']).data.get('description', '') == ''
    response = client.put('/api/pose-states/'+poses[1]['id'], json={'description': '当前场景的姿态说明'})
    assert response.status_code == 200, response.text


def test_failed_prepare_preserves_full_old_version(client, reference, tmp_path, monkeypatch):
    initial = import_video(client, reference, tmp_path, 'A')
    assert initial.get('color_version'), initial
    client.service.simulation = False
    with client.service.db.transaction() as db:
        lip = db.get(Entity, 'lip_sync')
        client.service.db.change(lip, {**lip.data, 'provider': 'musetalk', 'endpoint': 'http://127.0.0.1:8770'})
    class Broken:
        def __init__(self, *args): pass
        def prepare_avatar(self, *args): raise ValueError('故障注入：缓存失败')
    monkeypatch.setattr('backend.materials.LocalLipSync', Broken)
    client.post('/api/assets/color1/white-balance')
    failed = wait_asset(client, 'color1')
    assert failed['color_analysis']['state'] == initial['color_analysis']['state']
    assert failed['media_failure_stage'] == 'lip_cache'
    assert failed['media_steps']['transcode']['state'] == 'ready'
    assert failed['media_steps']['lip_cache']['state'] == 'failed'
    assert failed['proxy'] == initial['proxy']
    assert failed['color_version'] == initial['color_version']
    assert failed['lip_cache_state'] == initial['lip_cache_state']
    # 准备期间更换服务配置，旧结果也不能混入当前版本；持久化待办留待下一轮重建。
    client.service.pipeline.put(None)
    client.service.pipeline_thread.join(timeout=3)
    class ChangedService:
        def __init__(self, *args): pass
        def prepare_avatar(self, *args):
            with client.service.db.transaction() as db:
                lip = db.get(Entity, 'lip_sync')
                client.service.db.change(lip, {**lip.data, 'endpoint': 'http://127.0.0.1:8779'})
            return {'key': 'stale-cache', 'frames': 50, 'fps': 25}
    monkeypatch.setattr('backend.materials.LocalLipSync', ChangedService)
    client.service.request_color('color1', force=True)
    client.service.process_media('color1')
    eventually(lambda: not client.service.gpu_busy())  # 口型prepare在GPU线程执行，完成后才写发布结论。
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'color1')
        assert row.data['proxy'] == initial['proxy']
        assert row.data['color_version'] == initial['color_version']
        assert row.data['color_media_pending'] and not row.data['color_building']


def test_failed_explicit_cache_retry_with_old_proxy_finishes_failed(client, reference, tmp_path, monkeypatch):
    initial = import_video(client, reference, tmp_path, 'A')
    client.service.pipeline.put(None)
    client.service.pipeline_thread.join(timeout=3)
    client.service.simulation = False
    with client.service.db.transaction() as db:
        lip = db.get(Entity, 'lip_sync')
        client.service.db.change(lip, {**lip.data, 'provider': 'musetalk'})
    class Broken:
        def __init__(self, *args): pass
        def prepare_avatar(self, *args): raise ValueError('对口型服务不可达')
    monkeypatch.setattr('backend.materials.LocalLipSync', Broken)
    client.service.retry_media('color1')
    client.service.process_media('color1')
    eventually(lambda: not client.service.gpu_busy())  # 口型失败结论由GPU线程的尾段写入。
    with client.service.db.transaction() as db:
        data = db.get(Entity, 'color1').data
        assert data['media_state'] == 'failed'
        assert data['lip_cache_state'] == 'failed'
        assert '对口型服务不可达' in data['media_error']
        assert not data['color_building'] and not data['color_media_pending']
        assert data['proxy'] == initial['proxy']
        assert data['color_version'] == initial['color_version']

    # 缓存失败后统一处理复用已完成的转码/白平衡候选，只重试缓存。
    candidate = data['media_candidate']['proxy']
    class Ready:
        def __init__(self, *args): pass
        def prepare_avatar(self, *args): return {'key': 'reused-cache', 'frames': 50, 'fps': 25}
    monkeypatch.setattr('backend.materials.LocalLipSync', Ready)
    monkeypatch.setattr(media, 'normalize', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('已完成转码不得重复')))
    monkeypatch.setattr(colors, 'analyze', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('已完成白平衡不得重复')))
    assert client.post('/api/assets/color1/process').status_code == 200
    client.service.process_media('color1')
    eventually(lambda: not client.service.gpu_busy())  # 复用候选重试口型同样经GPU线程发布。
    with client.service.db.transaction() as db:
        data = db.get(Entity, 'color1').data
        assert data['media_state'] == 'ready' and data['lip_cache_state'] == 'ready'
        assert data['proxy'] == candidate and data['media_candidate'] is None
        assert data['process_check_pending']


def test_cancel_does_not_claim_all_frames_passed(reference, tmp_path):
    source = tmp_path/'cancel.mp4'
    write_video(source, colors.standard_image(reference), 'normal')
    with pytest.raises(ValueError, match='取消'):
        colors.analyze(source, reference, cancelled=lambda: True)


@pytest.mark.parametrize('points', [
    [[.1,.1]]*4,
    [[.1,.1],[.12,.12],[.8,.1],[.8,.8]],
    [[0,.1],[.9,.1],[.1,.9],[.9,.9]],
    [[float('nan'),.1],[.9,.1],[.1,.9],[.9,.9]],
    [['0.1',.1],[.9,.1],[.1,.9],[.9,.9]],
    None, {}, [[.1,.1]]*3,
])
def test_custom_region_validation(points):
    if points is None:
        assert colors.regions(None) == colors.CENTERS
    else:
        with pytest.raises(ValueError):
            colors.regions(points)


def test_custom_regions_publish_reset_and_reject_stale_image(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path, 'A')
    assert initial['color_version'], initial
    checksum = client.get('/api/pose-states').json()[0]['reference']['checksum']
    centers = [[.12,.08],[.88,.10],[.10,.88],[.90,.90]]
    response = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': centers, 'pose_id': 'A', 'reference_checksum': checksum})
    assert response.status_code == 200, response.text
    assert response.json()['centers'] == centers
    custom = wait_asset(client, 'color1')
    assert custom['color_analysis']['state'] == 'unchanged', custom
    assert custom['color_version']['centers'] == centers
    assert custom['color_version']['fingerprint'] != initial['color_version']['fingerprint']
    assert custom['variants'][custom['resolution']]['color_fingerprint'] == custom['color_version']['fingerprint']
    before = custom['color_generation']
    stale = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': centers, 'pose_id': 'A', 'reference_checksum': '0'*64})
    assert stale.status_code == 409
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'color1')
        assert row.data['color_generation'] == before
        assert row.data['color_centers'] == centers
    invalid = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': [[.1,.1]]*4, 'pose_id': 'A', 'reference_checksum': checksum})
    assert invalid.status_code == 422
    defaults = [list(point) for point in colors.CENTERS]
    restored = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': defaults, 'pose_id': 'A', 'reference_checksum': checksum})
    assert restored.status_code == 200
    assert wait_asset(client, 'color1')['color_version']['centers'] == defaults


def test_custom_regions_wait_for_reference_and_obey_session_lock(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path)
    result = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': [list(p) for p in colors.CENTERS], 'pose_id': 'A', 'reference_checksum': '0'*64})
    assert result.status_code == 409
    with client.service.db.transaction() as db:
        assert db.get(Entity, 'color1').data.get('color_centers') is None
    client.service.start('sample-lock')
    locked = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': [list(p) for p in colors.CENTERS], 'pose_id': 'A',
        'reference_checksum': client.get('/api/pose-states').json()[0]['reference']['checksum']})
    assert locked.status_code == 409 and '会话' in locked.json()['detail']


def test_scene_points_shared_by_all_assets_and_future_imports(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path, 'A')
    checksum = client.get('/api/pose-states').json()[0]['reference']['checksum']
    points = [[.12,.08],[.88,.10],[.10,.88],[.90,.90]]
    scene = client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '隔离场景'}).json()
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'asset', {'avatar_id': 'avatar', 'scene_id': scene['id'],
            'name': '不应改动', 'object': initial['object']}, id='outside')
        client.service.db.add(db, 'asset', {**initial, 'color_version': None,
            'color_pending': False, 'color_building': False}, id='same-scene')
    response = client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json={
        'centers': points, 'pose_id': 'A', 'reference_checksum': checksum})
    assert response.status_code == 200, response.text
    assert response.json()['queued'] == 2
    for asset_id in ('color1', 'same-scene'):
        result = wait_asset(client, asset_id)
        assert result['color_version']['centers'] == points, result
    with client.service.lock, client.service.db.transaction() as db:
        assert 'color_centers' not in db.get(Entity, 'outside').data
        future = client.service.db.add(db, 'asset', {'avatar_id': 'avatar',
            'object': initial['object'], 'start': 'A'}, id='future')
        assert client.service.color_request(db, future)
        assert future.data['color_centers'] == points
    assert client.post('/api/assets/color1/white-balance', json={
        'centers': points, 'pose_id': 'A', 'reference_checksum': checksum}).status_code == 409


def test_stable_large_bias_is_corrected_but_extreme_bias_rejected():
    reference = np.array([.2, .3, .25])
    for gain, usable in [(np.array([1.4, 1.2, 1.1]), True), (np.array([3., 1., 1.]), False)]:
        records = [(gain, reference/gain, reference, 0., 0., 1.) for _ in range(4)]
        report = colors.estimate([records]*10, list(np.arange(10)/25), [.04]*10)
        assert report['usable'] == usable, report
        if usable:
            assert report['after_delta_e76'] < 1e-8


def test_gain_refinement_reduces_perceptual_error():
    targets = [np.array([v, v*.95, v*.8]) for v in (.08, .15, .3, .5)]
    gains = [np.array([v,v,v]) for v in (1.05,1.08,1.15,1.20)]
    row = [(g, r/g, r, 0., 0., 1.) for g,r in zip(gains,targets)]
    initial = np.mean(gains, axis=0)
    refined = colors.refine_gain([row], [True], [1.], initial)
    cost = lambda g: sum(float(colors.distance(r/gain*g, r))**2 for gain,r in zip(gains,targets))
    assert cost(refined) < cost(initial)


def test_reference_comparison_ignores_small_variations_and_detects_color_cast(reference, tmp_path):
    source = np.asarray(colors.standard_image(reference))
    slightly = tmp_path/'slightly.png'
    Image.fromarray(np.clip(source.astype(float)+2,0,255).astype('uint8')).save(slightly)
    assert colors.compare_references(reference, [('正常图', slightly)]) == []
    biased = tmp_path/'cast.png'
    Image.fromarray(np.clip(colors.encoded(colors.linear(source/255.)*np.array([1.25,1.,.8]))*255,0,255).astype('uint8')).save(biased)
    assert any('色调不同' in w for w in colors.compare_references(reference, [('偏色图', biased)]))


def test_larger_stable_correction_roundtrips_real_encoding(reference, tmp_path):
    pixels = np.asarray(colors.standard_image(reference))
    expected = np.array([1.4, 1.2, 1.1])
    darker = Image.fromarray(np.clip(colors.encoded(colors.linear(pixels/255.)/expected)*255, 0, 255).astype('uint8'))
    source, output = tmp_path/'darker.mp4', tmp_path/'corrected.mp4'
    write_video(source, darker, 'normal')
    report = colors.analyze(source, reference)
    assert report['usable'], report
    assert max(colors.clipping(source, report['gain']).values()) <= .005
    media.normalize(source, output, resolution='original', color={**report, 'matrix': 'bt601'})
    checked = colors.analyze(output, reference)
    assert checked['before_delta_e76'] < 3, checked
    assert checked['before_p95'] < 6, checked


def test_named_scene_sampling_is_atomic_and_rejects_foreign_reference(client, reference):
    scene = client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '共享位置场景'}).json()
    client.post('/api/avatars/avatar/scene', json={'scene_id': scene['id']})
    pose = client.get('/api/pose-states').json()[0]
    with reference.open('rb') as f:
        client.post('/api/pose-states/'+pose['id']+'/reference', files={'file': ('ref.png', f, 'image/png')})
    pose = client.get('/api/pose-states').json()[0]
    payload = {'centers': [list(p) for p in colors.CENTERS], 'pose_id': pose['id'],
               'reference_checksum': pose['reference']['checksum']}
    endpoint = '/api/avatars/avatar/scenes/'+scene['id']+'/white-balance'
    assert client.post(endpoint, json=payload).status_code == 200
    assert next(s for s in client.get('/api/scenes?avatar_id=avatar').json()['items']
                if s['id'] == scene['id'])['color_centers'] == payload['centers']
    with client.service.lock, client.service.db.transaction() as db:
        client.service.db.add(db, 'asset', {'avatar_id': 'avatar', 'scene_id': scene['id'],
            'color_building': True, 'color_generation': 7}, id='in-progress')
    payload['centers'] = [[.1,.1],[.9,.1],[.1,.9],[.9,.9]]
    assert client.post(endpoint, json=payload).status_code == 409
    with client.service.db.transaction() as db:
        assert db.get(Entity, scene['id']).data['color_centers'] == [list(p) for p in colors.CENTERS]
        assert db.get(Entity, 'in-progress').data['color_generation'] == 7
    # 同人物另一场景的图片也不能作为当前场景保存凭据。
    assert client.post('/api/avatars/avatar/scenes/__legacy__/white-balance', json=payload).status_code == 409


def test_exposure_variation_is_not_misclassified_as_chromatic_drift():
    rows = []
    target = np.array([.25,.23,.2])
    for exposure in np.linspace(.97,1.04,50):
        gain = np.array([1.05,1.,.98])/exposure
        rows.append([(gain,target/gain,target,0.,0.,1.) for _ in range(4)])
    result = colors.estimate(rows, list(np.arange(50)/25), [.04]*50)
    assert result['usable'], result
    assert result['chroma_log_range'] < .001
    assert result['exposure_log_range'] > .06


def test_tagged_bt709_correction_keeps_srgb_frame_metadata(reference, tmp_path):
    import subprocess
    source = tmp_path/'normal.mp4'
    write_video(source, colors.standard_image(reference), 'normal')
    tagged = tmp_path/'bt709.mp4'
    subprocess.run([media.ffmpeg(), '-v', 'error', '-y', '-i', str(source), '-vf',
        'setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709',
        '-an', '-c:v', 'libx264', '-colorspace', 'bt709', '-color_trc', 'bt709', str(tagged)], check=True, capture_output=True)
    assert next(colors.video_frames(tagged))[3] == 'bt709'
    reversed_path = tmp_path/'reversed-bt709.mp4'
    media.reverse_video(tagged, reversed_path)
    assert next(colors.video_frames(reversed_path))[3] == 'bt709'
    report = colors.analyze(tagged, reference)
    assert report['usable'], report
    output = tmp_path/'corrected.mp4'
    media.normalize(tagged, output, resolution='original', color={**report,'matrix':'bt709'})
    assert next(colors.video_frames(output))[3] == 'srgb'
    checked = colors.verify_encoded(tagged, output, reference, colors.CENTERS, report['gain'])
    assert checked['usable'], checked
    # 复检必须能拦住没有应用要求增益的代理，不能只复用原片的通过结果。
    wrong = colors.verify_encoded(tagged, tagged, reference, colors.CENTERS, [1.8,1.8,1.8])
    assert not wrong['usable'] and wrong['encoding_error_p95'] > 2
    truncated = tmp_path/'truncated.mp4'
    subprocess.run([media.ffmpeg(),'-v','error','-y','-i',str(output),'-t','0.8','-c','copy',str(truncated)],check=True,capture_output=True)
    with pytest.raises(ValueError, match='时长'):
        colors.verify_encoded(tagged, truncated, reference, colors.CENTERS, report['gain'])


def test_transcode_failure_does_not_claim_lip_or_white_balance_failure(client, reference, tmp_path, monkeypatch):
    initial = import_video(client, reference, tmp_path, 'A')
    client.service.pipeline.put(None);client.service.pipeline_thread.join(timeout=3)
    monkeypatch.setattr(media, 'normalize', lambda *a, **kw: (_ for _ in ()).throw(ValueError('编码器故障注入')))
    client.service.request_color('color1', force=True)
    client.service.process_media('color1')
    with client.service.db.transaction() as db:
        data = db.get(Entity, 'color1').data
        assert data['media_failure_stage'] == 'transcode'
        assert data['media_steps']['transcode']['state'] == 'failed'
        assert data['media_steps']['lip_cache']['state'] == 'pending'
        assert data['color_analysis']['state'] != 'failed'
        assert data['color_version'] == initial['color_version']


def test_manual_current_acceptance_preserves_warning_and_allows_enable(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path, 'A')
    client.service.pipeline.put(None);client.service.pipeline_thread.join(timeout=3)
    with client.service.db.transaction() as db:
        row = db.get(Entity,'color1')
        client.service.db.change(row,{**row.data,'color_analysis':{'state':'review','warnings':['背景区域不一致']},'confirmed':True})
        version = row.version
    response=client.post('/api/assets/color1/white-balance/review',json={'version':version,'mode':'current'})
    assert response.status_code==200,response.text
    accepted=response.json()
    assert accepted['color_review']['applied'] and accepted['color_review']['mode']=='current'
    assert accepted['color_analysis']=={'state':'review','warnings':['背景区域不一致']}
    assert accepted['proxy']==initial['proxy'] and accepted['color_version']==initial['color_version']
    assert client.get('/api/assets',params={'q':'color1'}).json()['color_warning_count']==0
    assert client.get('/api/assets',params={'q':'color1','color_warning':'true'}).json()['total']==0
    assert client.post('/api/assets/color1/enabled',json={'enabled':True}).status_code==200
    client.service.check_asset('color1')
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        assert row.data['color_review']['applied'] and not row.data.get('color_pending')
    client.service.request_color('color1',force=True)
    with client.service.db.transaction() as db:
        assert db.get(Entity,'color1').data['color_review'] is None
        assert db.get(Entity,'color1').data['color_pending']


def test_manual_original_rebuild_skips_rejected_calibration(client, reference, tmp_path, monkeypatch):
    initial=import_video(client,reference,tmp_path,'A')
    client.service.pipeline.put(None);client.service.pipeline_thread.join(timeout=3)
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        client.service.db.change(row,{**row.data,'color_analysis':{'state':'failed','warnings':['编码后色差不通过']}})
        version=row.version
    response=client.post('/api/assets/color1/white-balance/review',json={'version':version,'mode':'original'})
    assert response.status_code==200,response.text
    assert not response.json()['color_review']['applied']
    normalize=media.normalize
    def original_only(*args,**kwargs):
        assert not kwargs.get('color')
        return normalize(*args,**kwargs)
    monkeypatch.setattr(media,'normalize',original_only)
    monkeypatch.setattr(colors,'analyze',lambda *a,**kw: (_ for _ in ()).throw(AssertionError('不得重新执行被放弃的自动校色')))
    client.service.process_media('color1')
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        assert row.data['media_state']=='ready' and row.data['color_version'] is None
        assert row.data['color_review']['applied'] and row.data['color_review']['mode']=='original'
        assert row.data['color_analysis']['warnings']==['编码后色差不通过']
        assert not client.service.color_request(db,row)
        assert not row.data.get('color_pending')
    assert client.post('/api/assets/color1/enabled',json={'enabled':True}).status_code==200
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        client.service.db.change(row,{**row.data,'trim_start':.04})
        assert client.service.color_request(db,row)
        assert row.data['color_review'] is None


def test_manual_review_rejects_stale_processing_and_session(client, reference, tmp_path):
    initial=import_video(client,reference,tmp_path,'A')
    endpoint='/api/assets/color1/white-balance/review'
    assert client.post(endpoint,json={'version':initial['version']+10,'mode':'current'}).status_code==409
    assert client.post(endpoint,json={'version':initial['version'],'mode':'force'}).status_code==422
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        client.service.db.change(row,{**row.data,'color_building':True})
        version=row.version
    assert client.post(endpoint,json={'version':version,'mode':'current'}).status_code==409
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        assert not row.data.get('color_review')
        client.service.db.change(row,{**row.data,'color_building':False})
        version=row.version
    client.service.start('manual-review-lock')
    assert client.post(endpoint,json={'version':version,'mode':'current'}).status_code==409


def test_manual_original_cannot_bypass_invalid_source(client, reference, tmp_path):
    initial=import_video(client,reference,tmp_path,'A')
    client.service.pipeline.put(None);client.service.pipeline_thread.join(timeout=3)
    obj=client.service.store.put(io.BytesIO(b'not a valid video'),1024)
    with client.service.db.transaction() as db:
        row=db.get(Entity,'color1')
        client.service.db.change(row,{**row.data,'object':obj,'proxy':None,'color_version':None,
            'media_state':'failed','color_analysis':{'state':'failed','warnings':['源视频解码失败']}})
        version=row.version
    assert client.post('/api/assets/color1/white-balance/review',json={'version':version,'mode':'current'}).status_code==409
    response=client.post('/api/assets/color1/white-balance/review',json={'version':version,'mode':'original'})
    assert response.status_code==200,response.text
    client.service.process_media('color1')
    with client.service.db.transaction() as db:
        data=db.get(Entity,'color1').data
        assert not data['color_review']['applied']
        assert data['media_steps']['transcode']['state']=='failed' and data['media_state']=='failed'
    assert client.post('/api/assets/color1/enabled',json={'enabled':True}).status_code==409


def test_batch_actions_ignore_color_diagnostics_and_only_cache_broken_media(client):
    seed(client)
    client.service.pipeline.put(None)
    client.service.pipeline_thread.join(timeout=5)
    with client.service.db.transaction() as db:
        row=db.get(Entity,'a')
        row.status='unchecked'
        client.service.db.change(row,{**row.data,'enabled':False,'media_state':'ready','proxy':row.data['object'],
            'color_analysis':{'state':'failed','warnings':['背景偏色']}})
    summary=client.get('/api/assets?q=a').json()
    assert summary['counts']=={'total':1,'enabled':0,'needs_check':1,'needs_cache':0,'color_warning':1}
    enabled=client.post('/api/assets/batch/enabled',json={'enabled':True,'q':'a','color_warning':True}).json()
    assert enabled['updated']==['a'] and not enabled['skipped'], enabled
    with client.service.db.transaction() as db:
        assert db.get(Entity,'a').data['enabled']
    checked=client.post('/api/assets/batch/check',json={'q':'a'}).json()
    assert checked['total']==1 and checked['checked']==1 and not checked['failed']
    skipped=client.post('/api/assets/batch/cache',json={'q':'a'}).json()
    assert skipped['queued']==[] and skipped['skipped']==['a']
    with client.service.db.transaction() as db:
        row=db.get(Entity,'a')
        client.service.db.change(row,{**row.data,'media_state':'failed','media_failure_stage':'transcode'})
    queued=client.post('/api/assets/batch/cache',json={'q':'a'}).json()
    assert queued['queued']==['a'] and not queued['skipped'] and not queued['failed'], queued



def perceptual_background_records():
    # 真实样片的区域平均统计缩写：第三点是局部变亮的桌垫，其余三点可共同校正。
    sources = np.array([[.259463,.184147,.153352], [.212731,.162115,.147698],
                        [.036565,.033896,.035196], [.471461,.266906,.151750]])
    targets = np.array([[.249011,.154794,.121116], [.200648,.134987,.116743],
                        [.018779,.014928,.015799], [.535379,.237084,.109609]])
    return [(target/source, source, target, .02, .03, .98)
            for source, target in zip(sources, targets)]


def test_perceptual_consensus_accepts_unique_three_regions_near_ratio_boundary():
    rows = []
    for variation in np.linspace(-.008, .008, 50):
        records = perceptual_background_records()
        q, source, target, *rest = records[3]
        changed = source * np.array([1+variation, 1., 1.])
        records[3] = (target/changed, changed, target, *rest)
        assert colors.consensus(records) == (0, 1, 3)
        rows.append(records)
    result = colors.estimate(rows, list(np.arange(50)*.04), [.04]*50)
    assert result['usable'] and result['invalid_ratio'] == 0, result
    assert result['after_p95'] <= 6
    assert result['after_delta_e76'] < result['before_delta_e76']


def test_perceptual_consensus_still_rejects_two_regions_and_ambiguous_groups():
    records = perceptual_background_records()
    records[2] = records[3] = None
    assert colors.consensus(records) == ()
    source = np.full(3, .1)
    gains = [np.ones(3)]*2 + [np.array([1.2,.95,.95])]*2
    conflicting = [(g, source, source*g, 0., 0., 1.) for g in gains]
    assert colors.consensus(conflicting) == ()


def test_perceptual_consensus_rejects_visible_error_despite_moderate_ratios():
    source = np.full(3, .7)
    gains = [np.ones(3), np.ones(3), np.array([1.2,.9,.9])]
    records = [(g, source, source*g, 0., 0., 1.) for g in gains] + [None]
    assert colors.consensus(records) == ()



def temporal_background_rows(reverse=False):
    targets = np.array([[.249011,.154794,.121116], [.200648,.134987,.116743],
                        [.018779,.014928,.015799], [.535379,.237084,.109609]])
    if reverse:
        first = np.array([[.950,.835,.786], [.936,.825,.793], [.518,.447,.461], [1.124,.885,.722]])
        last = np.array([[1.121,1.002,.994], [1.011,.933,.926], [.450,.421,.471], [1.098,.869,.700]])
    else:
        first = np.array([[.920,.799,.743], [.931,.828,.770], [.549,.498,.492], [1.106,.885,.731]])
        last = np.array([[.781,.667,.591], [.862,.730,.656], [.649,.542,.499], [1.129,.895,.741]])
    rows = []
    for progress in np.linspace(0, 1, 75):
        # 前段停留，后段正常姿态过渡引起缓慢明暗变化。
        phase = max(0., (progress-.45)/.55) if reverse else progress
        gains = first * (1-phase) + last * phase
        rows.append([(gain, target/gain, target, .02, .03, .98)
                     for gain, target in zip(gains, targets)])
    return rows


@pytest.mark.parametrize('reverse', [False, True])
def test_fixed_whole_clip_plan_corrects_mild_brightness_change_without_false_occlusion(reverse):
    rows = temporal_background_rows(reverse)
    times, durations = list(np.arange(75)*.04), [.04]*75
    old = colors.estimate_fixed(rows, times, durations)
    assert not old['usable'], old
    result = colors.estimate(rows, times, durations)
    assert result['usable'], result
    assert result['fixed_regions'] == [1, 2, 4]
    assert result['invalid_ratio'] <= .2
    assert result['after_delta_e76'] <= 4 and result['after_p95'] <= 6
    assert result['chroma_log_range'] <= .06
    assert not result['warnings']


def test_temporal_plan_does_not_promote_two_conflicting_pairs_to_global_consensus():
    source = np.full(3, .1)
    gains = [np.ones(3)]*2 + [np.array([1.2,.95,.95])]*2
    row = [(g, source, source*g, 0., 0., 1.) for g in gains]
    result = colors.estimate([row]*50, list(np.arange(50)*.04), [.04]*50)
    assert not result['usable']
    assert not result.get('fixed_regions')


def test_temporal_plan_rejects_large_uncorrectable_brightness_change():
    target = np.full(3, .4)
    rows = [[(np.full(3,gain), target/gain, target, 0., 0., 1.) for _ in range(4)]
            for gain in np.linspace(.6, 1.8, 75)]
    result = colors.estimate(rows, list(np.arange(75)*.04), [.04]*75)
    assert not result['usable'], result



def test_auto_applied_reference_hints_do_not_request_manual_review_or_enter_warning_filter(client):
    import copy
    seed(client)
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        data = {**asset.data, 'enabled': False, 'media_state': 'ready',
                'color_version': {'gain': [1., 1., 1.]},
                'color_analysis': {'state': 'applied', 'usable': True,
                                   'warnings': ['参考图“其他姿态”背景对应信息不足']},
                'media_steps': {'white_balance': {'state': 'ready', 'verified': True}}}
        client.service.db.change(asset, data)
        client.service.db.add(db, 'asset', {**copy.deepcopy(data), 'name': '需处理', 'color_version': None,
            'color_analysis': {'state': 'review', 'usable': False, 'warnings': ['背景颜色无法可靠校正']},
            'media_steps': {'white_balance': {'state': 'review'}}}, 'available', id='needs-color')
        client.service.db.add(db, 'asset', {**copy.deepcopy(data), 'name': '人工已接受', 'color_version': None,
            'color_analysis': {'state': 'review', 'warnings': ['背景颜色无法可靠校正']},
            'color_review': {'mode': 'current', 'applied': True}}, 'available', id='accepted-color')
    result = client.get('/api/assets').json()
    by_id = {a['id']: a for a in result['items']}
    assert not by_id['a']['color_needs_review']
    assert by_id['a']['color_analysis']['warnings']  # 保留参考图诊断原文，不删历史。
    assert by_id['needs-color']['color_needs_review']
    assert not by_id['accepted-color']['color_needs_review']
    assert result['counts']['color_warning'] == result['color_warning_count'] == 1
    filtered = client.get('/api/assets', params={'color_warning': True}).json()
    assert [a['id'] for a in filtered['items']] == ['needs-color']
    abnormal = client.get('/api/assets', params={'status': 'abnormal'}).json()
    assert 'a' not in [a['id'] for a in abnormal['items']]


@pytest.mark.parametrize('state', ['queued', 'analyzing', 'matched'])
def test_white_balance_waiting_for_processing_does_not_request_manual_review(state):
    from backend.service import Service
    assert not Service.needs_color_review({'color_analysis': {'state': state}})
    assert Service.needs_color_review({'color_analysis': {'state': 'applied'},
                                      'media_steps': {'white_balance': {'state': 'failed'}}})



def test_endpoint_guard_keeps_already_correct_colors_unchanged(reference, tmp_path):
    source, output = tmp_path/'endpoint-normal.mp4', tmp_path/'endpoint-normal-proxy.mp4'
    write_video(source, colors.standard_image(reference), 'normal')
    report = colors.analyze(source, reference, end_reference=reference)
    assert report['usable'] and report['state'] == 'unchanged', report
    assert report['gain'] == [1., 1., 1.]
    assert set(report['endpoint_analysis']) == {'start', 'end'}
    media.normalize(source, output, resolution='original', color={**report, 'matrix':'bt601'})
    checked = colors.verify_encoded(source, output, reference, report['centers'], report['gain'], end_reference=reference)
    assert checked['usable'], checked
    assert all(v['after_delta_e76'] <= v['limit'] for v in checked['encoded_endpoint_checks'].values())


def test_endpoint_guard_rejects_whole_clip_fit_that_damages_matching_ends(reference, tmp_path):
    import av
    original = np.asarray(colors.standard_image(reference))
    biased = np.uint8(np.clip(colors.encoded(colors.linear(original/255.) * [1.2,.95,.8])*255,0,255))
    source, output = tmp_path/'matching-ends.mp4', tmp_path/'damaged-ends.mp4'
    with av.open(str(source), 'w') as container:
        stream = container.add_stream('libx264', rate=25)
        stream.width, stream.height = original.shape[1], original.shape[0]
        stream.pix_fmt = 'yuv420p'
        stream.options = {'crf':'14', 'preset':'veryfast'}
        for i, image in enumerate([original]+[biased]*100+[original]):
            frame = av.VideoFrame.from_ndarray(image, format='rgb24')
            frame.pts = i
            for packet in stream.encode(frame): container.mux(packet)
        for packet in stream.encode(None): container.mux(packet)
    old = colors.analyze(source, reference)
    assert old['usable'], old
    protected = colors.analyze(source, reference, end_reference=reference)
    assert not protected['usable'] and protected['endpoint_analysis'], protected
    media.normalize(source, output, resolution='original', color={**old,'matrix':'bt601'})
    assert colors.verify_encoded(source, output, reference, old['centers'], old['gain'])['usable']
    checked = colors.verify_encoded(source, output, reference, old['centers'], old['gain'], end_reference=reference)
    assert not checked['usable'], checked
    assert any(v['after_delta_e76'] > v['limit'] for v in checked['encoded_endpoint_checks'].values())


def test_color_request_freezes_end_reference_in_addition_to_start(client, reference):
    seed(client)
    with reference.open('rb') as stream:
        obj = client.service.store.put(stream, 2_000_000)
    with client.service.lock, client.service.db.transaction() as db:
        client.service.db.add(db, 'pose', {'avatar_id':'avatar','name':'尾姿态','reference':obj}, id='B')
        asset = db.get(Entity,'a')
        client.service.db.change(asset,{**asset.data,'end':'B','color_version':None})
        assert client.service.color_request(db,asset,force=True)
        assert asset.data['color_end_reference'] == obj
        old_signature = asset.data['color_request_key']
        pose = db.get(Entity,'B')
        client.service.db.change(pose,{**pose.data,'reference':{**obj,'checksum':'a'*64}})
        assert asset.data['color_end_reference'] == obj
        assert client.service.color_request(db,asset,force=True)
        assert asset.data['color_request_key'] != old_signature
