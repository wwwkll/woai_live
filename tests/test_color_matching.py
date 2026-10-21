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
from test_core import client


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
    assert failed['color_analysis']['state'] == 'failed'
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
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'color1')
        assert row.data['proxy'] == initial['proxy']
        assert row.data['color_version'] == initial['color_version']
        assert row.data['color_media_pending'] and not row.data['color_building']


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
    response = client.post('/api/assets/color1/white-balance', json={
        'centers': centers, 'pose_id': 'A', 'reference_checksum': checksum})
    assert response.status_code == 200, response.text
    assert response.json()['color_centers'] == centers
    custom = wait_asset(client, 'color1')
    assert custom['color_analysis']['state'] == 'unchanged', custom
    assert custom['color_version']['centers'] == centers
    assert custom['color_version']['fingerprint'] != initial['color_version']['fingerprint']
    assert custom['variants'][custom['resolution']]['color_fingerprint'] == custom['color_version']['fingerprint']
    before = custom['color_generation']
    stale = client.post('/api/assets/color1/white-balance', json={
        'centers': centers, 'pose_id': 'A', 'reference_checksum': '0'*64})
    assert stale.status_code == 409
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'color1')
        assert row.data['color_generation'] == before
        assert row.data['color_centers'] == centers
    invalid = client.post('/api/assets/color1/white-balance', json={
        'centers': [[.1,.1]]*4, 'pose_id': 'A', 'reference_checksum': checksum})
    assert invalid.status_code == 422
    defaults = [list(point) for point in colors.CENTERS]
    restored = client.post('/api/assets/color1/white-balance', json={
        'centers': defaults, 'pose_id': 'A', 'reference_checksum': checksum})
    assert restored.status_code == 200
    assert wait_asset(client, 'color1')['color_version']['centers'] == defaults


def test_custom_regions_wait_for_reference_and_obey_session_lock(client, reference, tmp_path):
    initial = import_video(client, reference, tmp_path)
    result = client.post('/api/assets/color1/white-balance', json={
        'centers': [list(p) for p in colors.CENTERS], 'pose_id': 'A', 'reference_checksum': '0'*64})
    assert result.status_code == 409
    with client.service.db.transaction() as db:
        assert db.get(Entity, 'color1').data.get('color_centers') is None
    client.service.start('sample-lock')
    locked = client.post('/api/assets/color1/white-balance', json={
        'centers': [list(p) for p in colors.CENTERS], 'pose_id': 'A',
        'reference_checksum': client.get('/api/pose-states').json()[0]['reference']['checksum']})
    assert locked.status_code == 409 and '会话' in locked.json()['detail']
