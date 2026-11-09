"""v1.2 剧情剪辑：初始化规则、增量同步、保存冲突与导出。"""
import io
import json

from backend.database import Entity
from backend import media as media_module
from backend.drama.edit_export import _render_mp4
from test_core import client  # noqa: F401  pytest 复用隔离客户端


def call(client, method, path, payload=None):
    method = method.upper()
    if payload is not None:
        return client.request(method, '/api/drama' + path, json=payload)
    return client.request(method, '/api/drama' + path)


def ok(client, method, path, payload=None):
    response = call(client, method, path, payload)
    assert response.status_code == 200, response.text
    return response.json()['data']


def failed(client, method, path, payload=None):
    response = call(client, method, path, payload)
    assert response.status_code != 200, response.text
    return response.json()['error']


def base(client, segments=2):
    project = ok(client, 'POST', '/projects', {'name': '剪辑剧', 'intro': '', 'format': '横屏',
                                               'style': '轻喜剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    ids = {'project': project['id'], 'episode': episode['id'], 'segments': []}
    for index in range(segments):
        segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'], {
            'no': index + 1, 'duration': 5, 'intro': '', 'dialogue': '第%d段台词' % (index + 1)})
        prompt = ok(client, 'POST', '/segments/%s/prompts' % segment['id'],
                    {'pid': 'P%d' % (index + 1), 'prompt': '提示词'})
        ids['segments'].append({'segment': segment['id'], 'prompt': prompt['id']})
    return ids


def add_video(client, ids, segment_index, media_key='mediakey', stage='pass1'):
    service = client.service
    with service.db.transaction() as db:
        obj = service.store.put(io.BytesIO(b'data'), 4)
        key = obj['key'] if isinstance(obj, dict) else obj
        asset = service.db.add(db, 'drama_asset', {
            'media_key': key, 'checksum': 'c', 'size': 4, 'source_path': 'a.mp4',
        }, 'active', parent=ids['project'])
        row = db.get(Entity, ids['segments'][segment_index]['prompt'])
        videos = list(row.data.get('videos') or [])
        videos.append({'asset_id': asset.id, 'stage': stage, 'media_key': key,
                       'checksum': 'c', 'size': 4, 'filename': 'a%d.mp4' % segment_index})
        service.db.change(row, {**row.data, 'videos': videos})
        return asset.id


def probe_patch(monkeypatch):
    """探测结果固定，避免测试里真实解析视频文件。"""
    monkeypatch.setattr(media_module, 'probe',
                        lambda path: {'width': 1920, 'height': 1080,
                                      'duration': 4.0, 'fps': 30.0})


def test_edit_timeline_initialize_and_reset(client):
    ids = base(client)
    add_video(client, ids, 0)
    planed = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'])
    assert planed['executed'] is False and planed['segments'] == 2
    assert planed['videos'] == 2 and planed['placeholders'] == 1
    view = ok(client, 'GET', '/episodes/%s/edit-timeline' % ids['episode'])
    assert view['initialized'] is False and view['tracks'] == []
    view = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
              {'confirm': True})
    assert view['initialized'] is True
    videos = [item for item in view['items'] if item['track_id'] == 'video-1']
    placeholders = [item for item in videos if not item['available']]
    assert len(videos) == 2 and len(placeholders) == 1  # 只有第一段有视频
    assert videos[0]['position'] == 0 and videos[1]['position'] == videos[0]['position'] + 5
    # 再次初始化：未确认只返回计划且标记 reset，确认后执行重置
    replaned = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'])
    assert replaned['executed'] is False and replaned['reset'] is True
    reset = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
               {'confirm': True})
    assert reset['revision'] == view['revision'] + 1


def test_edit_save_conflict_and_validation(client):
    ids = base(client)
    view = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
              {'confirm': True})
    payload = {'revision': view['revision'], 'tracks': view['tracks'],
               'items': view['items']}
    saved = ok(client, 'PUT', '/episodes/%s/edit-timeline' % ids['episode'], payload)
    assert saved['revision'] == view['revision'] + 1
    conflict = failed(client, 'PUT', '/episodes/%s/edit-timeline' % ids['episode'],
                      {**payload, 'revision': view['revision']})
    assert conflict['code'] == 'EDIT_VERSION_CONFLICT'
    bad = failed(client, 'PUT', '/episodes/%s/edit-timeline' % ids['episode'], {
        'revision': saved['revision'], 'tracks': view['tracks'],
        'items': [{**saved['items'][0], 'in': 0, 'out': 0}]})
    assert bad['code'] == 'INVALID_ARGUMENT'
    missing_revision = failed(client, 'PUT', '/episodes/%s/edit-timeline' % ids['episode'],
                              {**payload, 'revision': 999})
    assert missing_revision['code'] == 'EDIT_VERSION_CONFLICT'


def test_edit_sync_rules(client):
    ids = base(client, segments=2)
    add_video(client, ids, 0, stage='pass2')
    view = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
              {'confirm': True})
    first_video = [item for item in view['items'] if item['track_id'] == 'video-1'][0]
    assert first_video['available'] and not first_video['placeholder']

    # 新增分镜段：同步后追加到末尾
    third = ok(client, 'POST', '/episodes/%s/segments' % ids['episode'],
               {'no': 3, 'duration': 4, 'dialogue': '第三段'})
    synced = ok(client, 'POST', '/episodes/%s/edit-timeline/sync' % ids['episode'])
    videos = [item for item in synced['items'] if item['track_id'] == 'video-1']
    assert len(videos) == 3 and videos[-1]['segment_id'] == third['id']
    assert videos[-1]['position'] == videos[1]['position'] + 5  # 追加在末尾
    assert any('追加' in notice for notice in synced['notices'])

    # 采用视频变化：位置与入出点保留，只换来源
    one = add_video(client, ids, 0, stage='pass1')
    swapped = ok(client, 'POST',
                 '/episodes/%s/timeline/clips/%s/replace' % (ids['episode'],
                                                             ids['segments'][0]['segment']),
                 {'asset_id': one})
    assert swapped['clips'][0]['asset_id'] == one
    after = ok(client, 'POST', '/episodes/%s/edit-timeline/sync' % ids['episode'])
    after_video = [item for item in after['items']
                   if item['segment_id'] == ids['segments'][0]['segment']
                   and item['track_id'] == 'video-1'][0]
    assert after_video['asset_id'] == one
    assert after_video['position'] == first_video['position']

    # 删除分镜段：移除该段全部条目
    ok(client, 'DELETE', '/segments/%s' % ids['segments'][1]['segment'], {'force': True})
    pruned = ok(client, 'POST', '/episodes/%s/edit-timeline/sync' % ids['episode'])
    assert all(item['segment_id'] != ids['segments'][1]['segment']
               for item in pruned['items'])
    assert any('删除' in notice for notice in pruned['notices'])


def test_edit_expand_placeholder_after_generation(client):
    ids = base(client, segments=1)
    view = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
              {'confirm': True})
    assert all(item['placeholder'] for item in view['items'] if item['track_id'] == 'video-1')
    add_video(client, ids, 0, stage='pass1')
    synced = ok(client, 'POST', '/episodes/%s/edit-timeline/sync' % ids['episode'])
    video = [item for item in synced['items'] if item['track_id'] == 'video-1'][0]
    assert video['available'] and not video['placeholder']
    assert video['position'] == view['items'][0]['position']  # 就地替换，位置不变


def test_edit_tracks_warning_and_rename(client):
    ids = base(client, segments=1)
    view = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
              {'confirm': True})
    tracks = view['tracks'] + [{'id': 'audio-%d' % n, 'type': 'audio', 'name': '音频轨 %d' % n,
                                'volume': 1, 'muted': False, 'order': n}
                               for n in range(2, 11)]
    saved = ok(client, 'PUT', '/episodes/%s/edit-timeline' % ids['episode'],
               {'revision': view['revision'], 'tracks': tracks, 'items': view['items']})
    assert '8' in saved['audio_tracks_warning']


def test_jianying_tracks_draft_fields(client):
    from backend.drama.jianying import build_tracks_draft
    video = [{'file': 'c:/a.mp4', 'in': 0.5, 'duration': 2.0, 'source_duration': 6.0,
              'position': 1.0, 'volume': 1.5, 'speed': 2.0, 'kind': 'video',
              'width': 1920, 'height': 1080, 'transform': {'alpha': 0.8, 'scale': 1.2},
              'keyframes': [{'prop': 'alpha', 'time': 0, 'value': 0},
                            {'prop': 'alpha', 'time': 1, 'value': 1}],
              'fade_in': 0.5, 'transition': '推检', 'transition_duration': 0.5}]
    audio = [{'name': '配乐轨', 'clips': [{'file': 'c:/b.mp4', 'in': 0, 'duration': 3,
                                               'source_duration': 5, 'position': 0.5,
                                               'volume': 0.8, 'kind': 'audio',
                                               'fade_in': 1}]}]
    draft = build_tracks_draft(video, audio)
    tracks = draft['tracks']
    types = [track['type'] for track in tracks]
    assert 'audio' in types and 'video' in types
    video_clip = [seg for track in tracks if track['type'] == 'video'
                  for seg in track['segments']][0]
    audio_clip = [seg for track in tracks if track['type'] == 'audio'
                  for seg in track['segments']][0]
    assert video_clip['volume'] == 1.5
    assert video_clip['clip']['alpha'] == 0.8
    assert abs(video_clip['speed'] - 2.0) < 0.01
    assert video_clip['common_keyframes'] and 'KPAlpha' in [k['property_type']
                                                            for k in video_clip['common_keyframes']]
    assert audio_clip['volume'] == 0.8
    assert draft['materials']['audio_fades']  # 音频淡入写成材料
    assert draft['materials']['transitions'][0]['name'] == '推检'


def test_edit_export_package_and_download(client, monkeypatch, tmp_path):
    ids = base(client, segments=1)
    add_video(client, ids, 0, stage='pass2')
    probe_patch(monkeypatch)
    ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
       {'confirm': True})
    blocked = failed(client, 'POST', '/episodes/%s/edit-export' % ids['episode'], {})
    assert blocked['code'] == 'CONFIRM_REQUIRED'  # 有占位需要确认，并列出缺段
    assert blocked.get('missing')
    result = ok(client, 'POST', '/episodes/%s/edit-export' % ids['episode'],
                {'target': 'jianying', 'allow_missing': True})
    assert result['download'].startswith('/api/drama/exports/')
    assert result['manifest']['items'], result['missing']
    name = result['download'].rsplit('/', 1)[-1]
    downloaded = client.get('/api/drama/exports/' + name)
    assert downloaded.status_code == 200
    assert downloaded.content[:2] == b'PK'
    # 缺失的清单明确列出占位
    missing_labels = [item['reason'] for item in result['missing']]
    assert any('占位' in reason for reason in missing_labels)


def test_mp4_filter_graph_renders_with_fakes(client, monkeypatch, tmp_path):
    """MP4 导出：子进程被替换，验证滤镜图与命令组装不真实转码。"""
    import backend.drama.edit_export as module
    ids = base(client, segments=1)
    add_video(client, ids, 0, stage='pass1')
    probe_patch(monkeypatch)
    ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % ids['episode'],
       {'confirm': True})
    calls = {}

    def fake_run(command, capture_output, text, timeout):
        calls['command'] = command
        class Done:
            returncode = 0
            stderr = ''
        output = tmp_path / 'out.mp4'
        output.write_bytes(b'fake')
        # 伪装输出文件由调用方决定；这里直接返回成功
        return Done()

    monkeypatch.setattr(module, '_ffmpeg', lambda: 'ffmpeg')
    # 渲染函数写文件：替换 subprocess.run 即可，输出路径由调用者传入
    output = tmp_path / 'edit.mp4'
    rows = {'video': [{'file': 'src.mp4', 'in': 0, 'source_duration': 4.0,
                       'timeline_span': 2.0, 'position': 0.5, 'volume': 1.0,
                       'speed': 1.0, 'muted': False, 'fade_in': 0.4, 'fade_out': 0.2,
                       'has_audio': True, 'width': 1920, 'height': 1080}],
            'audio': {}, 'text': []}
    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    info = _render_mp4(rows, 2.5, output, 1920, 1080, 30.0)
    assert info['file'] == str(output)
    graph = calls['command'][calls['command'].index('-filter_complex') + 1]
    assert 'color=c=black' in graph and 'overlay' in graph
    assert 'atempo' in graph and 'adelay' in graph  # 音频延迟与变速
