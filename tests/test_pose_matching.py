"""端点建议：扰动容忍、近似姿态拒识、真实视频解码及人工优先。"""
import io

import av
import pytest
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

from backend import pose_matching as matching
from backend.database import Entity
from backend.schemas import AssetEdit
from backend.endpoint_policy import trusted_updates
from test_core import client, seed


def pose(arm=0):
    picture = Image.new('RGB', (256, 256), (175, 185, 195))
    draw = ImageDraw.Draw(picture)
    for x in range(0, 256, 32):
        draw.line((x, 0, x, 256), fill=(160, 170, 180), width=2)
    draw.ellipse((100, 22, 154, 80), fill=(210, 165, 125))
    draw.rectangle((92, 80, 164, 212), fill=(45, 65, 105))
    draw.line((96, 94, 56, 166 + arm), fill=(60, 70, 110), width=15)
    draw.line((158, 94, 210, 166 - arm), fill=(60, 70, 110), width=15)
    draw.ellipse((111, 42, 117, 48), fill='black')
    return picture


@pytest.mark.parametrize('change', ['brightness', 'shift', 'blur', 'jpeg', 'resize', 'zoom', 'expression'])
def test_generation_like_perturbations(change):
    picture = pose()
    modified = picture.copy()
    if change == 'brightness':
        modified = ImageEnhance.Brightness(modified).enhance(1.15)
    elif change == 'shift':
        modified = ImageChops.offset(modified, 5, -4)
    elif change == 'blur':
        modified = modified.filter(ImageFilter.GaussianBlur(1.5))
    elif change == 'resize':
        modified = modified.resize((512, 512))
    elif change == 'zoom':
        modified = modified.crop((3, 3, 253, 253)).resize((256, 256))
    elif change == 'expression':
        ImageDraw.Draw(modified).arc((116, 55, 141, 68), 0, 180, fill='black', width=3)
    else:
        buffer = io.BytesIO()
        modified.save(buffer, 'JPEG', quality=40)
        buffer.seek(0)
        modified = Image.open(buffer)
    result = matching.rank(modified, {'A': picture, 'B': pose(40)})
    assert result['pose_id'] == 'A', result


def test_same_person_background_but_arm_pose_differs():
    references = {'A': pose(0), 'B': pose(35)}
    assert matching.rank(pose(35), references)['pose_id'] == 'B'
    assert matching.rank(pose(0), references)['pose_id'] == 'A'


def test_compound_shift_and_contrast_do_not_reject_valid_pose():
    picture = ImageEnhance.Contrast(ImageChops.offset(pose(), 14, -14)).enhance(1.4)
    result = matching.rank(picture, {'A': pose(), 'B': pose(40)})
    assert result['pose_id'] == 'A' and result['score'] > .9


def test_planning_source_skips_visual_recognition_and_keeps_reference_snapshot(client, tmp_path, monkeypatch):
    service = prepare_asset(client, tmp_path)
    head, tail = image_object(service.store, pose()), image_object(service.store, pose(35))
    with service.db.transaction() as db:
        batch = service.db.add(db, 'batch', {'avatar_id': 'avatar', 'planning_card_id': 'planning-card',
            'planning_script_revision': 1, 'defaults': {'start': 'A', 'end': 'B', 'scene_id': ''}}, 'open')
        row = db.get(Entity, 'a')
        row.parent = batch.id
        service.db.change(row, {**row.data, 'avatar_id': 'avatar', 'scene_id': '',
            'start': 'A', 'end': 'B', 'head': head, 'tail': tail, 'original_duration': 1,
            'trim_start': 0, 'trim_end': 1, 'endpoint_source': 'batch_pose'})
    def unexpected(*args):
        pytest.fail('策划生成视频不得重新做视觉识别')
    monkeypatch.setattr(matching, 'recognize', unexpected)
    result = service.check_asset('a')
    assert result['confirmed'] and result['endpoint_source'] == 'planning_generation'
    assert not result.get('endpoint_recognition')
    assert result['head'] == head and result['tail'] == tail
    assert not any('首尾与姿态参考图尚未确认' in w for w in result['warnings'])
    with service.db.transaction() as db:
        ref = db.get(Entity, 'A')
        service.db.change(ref, {**ref.data, 'reference': tail})
    # 参考图库后续换图不改写已经生成的视频历史。
    assert service.check_asset('a')['head'] == head
    values = AssetEdit(**{key: value for key, value in result.items() if key in AssetEdit.model_fields})
    values.trim_start = .04
    cropped = service.edit_asset('a', values)
    assert not cropped['confirmed'] and cropped['endpoint_confirmation_invalidated']
    assert not trusted_updates(cropped)


@pytest.mark.parametrize('change', [{'trim_start': .1}, {'start': 'C'}, {'scene_id': 'other'},
                                  {'object': {'key': 'other'}}, {'head': {'key': 'new'}},
                                  {'endpoint_confirmation_invalidated': True}])
def test_generated_trust_cannot_survive_changed_inputs(change):
    data = {'avatar_id': 'avatar', 'scene_id': '', 'start': 'A', 'end': 'B',
        'trim_start': 0, 'trim_end': 1, 'original_duration': 1, 'object': {'key': 'video'},
        'head': {'key': 'head'}, 'tail': {'key': 'tail'}, 'endpoint_source': 'batch_pose'}
    batch = {'avatar_id': 'avatar', 'planning_card_id': 'card',
             'defaults': {'scene_id': '', 'start': 'A', 'end': 'B'}}
    data.update(trusted_updates(data, batch))
    assert data['confirmed']
    assert not trusted_updates({**data, **change}, batch)


def test_ordinary_upload_does_not_inherit_generated_trust():
    assert not trusted_updates({'endpoint_source': 'batch_pose'}, {'avatar_id': 'avatar'})


def test_nearly_identical_poses_need_manual_decision():
    result = matching.rank(pose(), {'A': pose(), 'B': pose(2)})
    assert result['pose_id'] is None
    assert result['reason'] == 'ambiguous'
    assert len(result['candidates']) == 2


def test_duplicate_flat_and_unrelated_references_are_not_confident():
    assert matching.rank(pose(), {'A': pose(), 'B': pose()})['pose_id'] is None
    assert matching.rank(Image.new('RGB', (256, 256), 'gray'), {'A': pose()})['pose_id'] is None
    assert matching.rank(pose(), {'A': Image.new('RGB', (256, 256), 'gray')})['pose_id'] is None


def make_video(path):
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width = stream.height = 256
        stream.pix_fmt = 'yuv420p'
        for index in range(25):
            frame = av.VideoFrame.from_image(pose(0 if index < 12 else 35))
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


def test_decodes_actual_trim_boundaries(tmp_path):
    video = tmp_path / '动作.mp4'
    make_video(video)
    frames = matching.video_endpoints(video, .2, .8)
    assert frames['start'][1] == pytest.approx(.2)
    assert frames['end'][1] == pytest.approx(.76)
    assert matching.rank(frames['start'][0], {'A': pose(), 'B': pose(35)})['pose_id'] == 'A'
    assert matching.rank(frames['end'][0], {'A': pose(), 'B': pose(35)})['pose_id'] == 'B'


def image_object(store, picture):
    buffer = io.BytesIO()
    picture.save(buffer, 'PNG')
    buffer.seek(0)
    return store.put(buffer, 1000000)


def prepare_asset(client, tmp_path):
    seed(client)
    service = client.service
    video = tmp_path / '动作.mp4'
    make_video(video)
    with video.open('rb') as source:
        obj = service.store.put(source, 1000000)
    with service.db.transaction() as db:
        a = db.get(Entity, 'a')
        service.db.change(a, {**a.data, 'object': obj, 'start': '', 'end': '', 'confirmed': False,
                              'allow_self_loop': False, 'name': '测试动作',
                              'source_duration': 1, 'duration': 1, 'trim_end': 1})
        p = db.get(Entity, 'A')
        service.db.change(p, {**p.data, 'reference': image_object(service.store, pose())})
        service.db.add(db, 'pose', {'name': '抬手', 'reference': image_object(service.store, pose(35)),
                                   'avatar_id': 'avatar'}, id='B')
    return service


def test_check_prefills_real_endpoints_but_never_confirms(client, tmp_path):
    service = prepare_asset(client, tmp_path)
    result = client.post('/api/assets/a/check')
    assert result.status_code == 200, result.text
    data = result.json()
    assert (data['start'], data['end']) == ('A', 'B')
    assert data['confirmed'] is False
    assert data['observed_head'] != data['observed_tail']
    assert data['endpoint_recognition']['end']['applied'] is True
    assert data['enabled'] is True  # 检查不更改已有使用授权。


def test_check_preserves_manual_pose_and_endpoint(client, tmp_path):
    service = prepare_asset(client, tmp_path)
    manual = image_object(service.store, pose(15))
    with service.db.transaction() as db:
        a = db.get(Entity, 'a')
        service.db.change(a, {**a.data, 'start': 'B', 'head': manual, 'endpoint_source': 'manual',
                              'overrides': ['start']})
    data = client.post('/api/assets/a/check').json()
    assert data['start'] == 'B'
    assert data['head'] == manual
    assert data['observed_head'] != manual
    assert data['endpoint_recognition']['start']['pose_id'] == 'A'
    assert data['endpoint_recognition']['start']['applied'] is False


def test_other_avatar_reference_is_excluded(client, tmp_path):
    service = prepare_asset(client, tmp_path)
    with service.db.transaction() as db:
        service.db.add(db, 'pose', {'name': '其他人物', 'reference': image_object(service.store, pose()),
                                   'avatar_id': 'other'}, id='C')
    data = client.post('/api/assets/a/check').json()
    assert data['start'] == 'A'
    assert 'C' not in [c['pose_id'] for c in data['endpoint_recognition']['start']['candidates']]


def test_concurrent_asset_change_rejects_stale_result(client, tmp_path, monkeypatch):
    service = prepare_asset(client, tmp_path)
    original = matching.recognize
    def changed(*args):
        result = original(*args)
        with service.db.transaction() as db:
            a = db.get(Entity, 'a')
            service.db.change(a, {**a.data, 'start': 'B'})
        return result
    monkeypatch.setattr(matching, 'recognize', changed)
    response = client.post('/api/assets/a/check')
    assert response.status_code == 409
    with service.db.transaction() as db:
        assert db.get(Entity, 'a').data['start'] == 'B'


def test_cache_progress_during_recognition_keeps_result_and_new_cache(client, tmp_path, monkeypatch):
    service = prepare_asset(client, tmp_path)
    original = matching.recognize
    def changed(*args):
        result = original(*args)
        with service.lock, service.db.transaction() as db:
            a = db.get(Entity, 'a')
            service.db.change(a, {**a.data, 'media_state': 'caching', 'lip_cache_key': 'new-independent-key'})
        return result
    monkeypatch.setattr(matching, 'recognize', changed)
    response = client.post('/api/assets/a/check')
    assert response.status_code == 200, response.text
    assert response.json()['start'] == 'A'
    assert response.json()['lip_cache_key'] == 'new-independent-key'


def test_removed_during_recognition_does_not_resurrect(client, tmp_path, monkeypatch):
    service = prepare_asset(client, tmp_path)
    original = matching.recognize
    def changed(*args):
        result = original(*args)
        with service.lock, service.db.transaction() as db:
            service.db.change(db.get(Entity, 'a'), status='removed')
        return result
    monkeypatch.setattr(matching, 'recognize', changed)
    assert client.post('/api/assets/a/check').status_code == 409
    with service.db.transaction() as db:
        assert db.get(Entity, 'a').status == 'removed'


def test_recognition_failure_stays_nonblocking(client):
    seed(client)
    with client.service.db.transaction() as db:
        a = db.get(Entity, 'a')
        client.service.db.change(a, {**a.data, 'confirmed': False})
    response = client.post('/api/assets/a/check')
    assert response.status_code == 200
    assert any('识别失败' in message for message in response.json()['warnings'])


def test_confirm_then_check_keeps_human_result(client, tmp_path, monkeypatch):
    service = prepare_asset(client, tmp_path)
    data = service.check_asset('a')
    values = AssetEdit(**{key: value for key, value in data.items() if key in AssetEdit.model_fields})
    values.confirmed = True
    service.edit_asset('a', values)
    def unexpected(*args):
        pytest.fail('已确认项不得再次识别')
    monkeypatch.setattr(matching, 'recognize', unexpected)
    result = service.check_asset('a')
    assert result['confirmed'] is True
    assert set(result['overrides']) >= {'start', 'end'}


def test_crop_discards_auto_frames_and_reextracts(client, tmp_path):
    service = prepare_asset(client, tmp_path)
    data = service.check_asset('a')
    values = AssetEdit(**{key: value for key, value in data.items() if key in AssetEdit.model_fields})
    values.trim_start = .52
    result = service.edit_asset('a', values)
    assert result.get('head') is None and result.get('tail') is None
    assert result.get('endpoint_recognition') is None
    assert result['start'] == ''
    result = service.check_asset('a')
    assert result['start'] == 'B'
    assert result['endpoint_recognition']['start']['time'] == pytest.approx(.52)


def test_reference_changed_during_check_rejects_old_result(client, tmp_path, monkeypatch):
    service = prepare_asset(client, tmp_path)
    original = matching.recognize
    def changed(*args):
        result = original(*args)
        with service.db.transaction() as db:
            p = db.get(Entity, 'A')
            service.db.change(p, {**p.data, 'reference': image_object(service.store, pose(10))})
        return result
    monkeypatch.setattr(matching, 'recognize', changed)
    assert client.post('/api/assets/a/check').status_code == 409
    with service.db.transaction() as db:
        assert db.get(Entity, 'a').data['start'] == ''
