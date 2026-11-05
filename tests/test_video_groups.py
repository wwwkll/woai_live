"""视频组、两层加权评分、消费计数与显式历史迁移回归。"""
import importlib.util
import random
import shutil
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from backend.choreography import plan
from backend.database import Entity, VideoGroup
from backend.selection import choose_grouped, duration_fit, freshness, DEFAULT_WEIGHTS
from backend.video_groups import singleton_id
from test_core import client, edge, seed, started, ready_task, send, ack


def video(id, group, **extra):
    return edge(id, group_id=group, **extra)


def pick(options, usage=None, **kwargs):
    return choose_grouped(options, options, usage or {}, (), random.Random(7), **kwargs)


def test_group_before_video_does_not_bias_towards_large_group():
    assets = [video('a1', 'g1'), video('a2', 'g1'), video('b', 'g2')]
    selected, trace = pick(assets, {'a1': 5})
    assert selected['id'] == 'b'
    assert trace['group_usage'] == {'g1': 5, 'g2': 0}


def test_llm_group_has_largest_default_weight_and_member_avoids_used():
    assets = [video('a1', 'g1'), video('a2', 'g1'), video('b', 'g2')]
    result = plan(assets, {'speaking': [a['id'] for a in assets]}, 'A', 'A', 2, 7,
                  group_id='g1', usage=(('a1', 5),))
    assert result['segments'][0]['asset_id'] == 'a2'
    assert result['segments'][0]['group_id'] == 'g1'
    assert result['choices'][0]['group_scores']['g1']['dimensions']['llm'] == 1
    assert result['choices'][0]['group_scores']['g2']['dimensions']['llm'] == 0


def test_new_video_wins_over_used_shortest_when_scores_otherwise_match():
    assets = [video('short', 'g1', duration=2), video('fresh', 'g2', duration=2.04)]
    result = plan(assets, {'speaking': ['short', 'fresh']}, 'A', 'A', 2, 7,
                  minimize_tail=True, usage=(('short', 6),))
    assert result['segments'][0]['asset_id'] == 'fresh'


@pytest.mark.parametrize('target,expected', [(4/1.1, 1), (4, 1), (4/.9, 1), (2, None), (6, None)])
def test_duration_score_uses_allowed_speed_interval(target, expected):
    score = duration_fit(edge(duration=4, speed_min=.9, speed_max=1.1), target)
    assert score == pytest.approx(expected) if expected else 0 < score < 1


def test_custom_weights_change_winner_and_trace_is_reproducible():
    assets = [video('llm', 'g1', duration=20), video('fit', 'g2', duration=2)]
    llm_score = lambda a: float(a['id'] == 'llm')
    assert pick(assets, llm_score=llm_score, target=2)[0]['id'] == 'llm'
    weights = {stage: {'llm': 0, 'freshness': 0, 'duration': 100} for stage in ('group', 'video')}
    selected, trace = pick(assets, llm_score=llm_score, target=2, scoring=weights)
    assert selected['id'] == 'fit'
    assert trace['group_scores']['g2']['total'] == 1
    assert (selected, trace) == pick(assets, llm_score=llm_score, target=2, scoring=weights)


def test_idle_breath_freshness_decays_slower_and_allows_repeats():
    # 待机呼吸被连续选中后仍保留明显高于普通待机的避重分，但累计次数仍会缓慢衰减。
    assert freshness('breath', 1, ['breath'], 'idle_breath') > freshness('idle', 1, ['idle'], 'idle')
    assert freshness('breath', 3, ['breath'], 'idle_breath') > freshness('idle', 3, ['idle'], 'idle')
    assert freshness('breath', 1, ['breath'], 'idle_breath') > freshness('breath', 10, ['breath'], 'idle_breath')
    # 非呼吸用途继续使用原衰减，不受新曲线影响。
    assert freshness('idle', 1, ['idle'], 'idle') == .5 / 2
    assert freshness('other', 1, ['other']) == .5 / 2


def test_usage_not_double_counted_with_recent():
    assets = [video('a', 'g1'), video('b', 'g2')]
    _, trace = choose_grouped(assets, assets, {'a': 1}, ['a'], random.Random(1))
    assert trace['group_usage']['g1'] == 1


def test_hard_constraints_not_overridden_by_weights():
    assets = [video('disabled', 'g1', enabled=False), video('legal', 'g2')]
    result = plan(assets, {'speaking': ['disabled', 'legal']}, 'A', 'A', 1, 3, group_id='g1')
    assert result['segments'][0]['asset_id'] == 'legal'
    assert result['degraded']


def prepare_groups(client):
    seed(client)
    service = client.service
    service.assign_video_group('a')
    with service.db.transaction() as db:
        a = db.get(Entity, 'a')
        service.db.add(db, 'asset', {**a.data, 'name': '同动作另一条', 'duration': 2.1}, 'available', id='b')
        group = a.group_id
    service.assign_video_group('b', group)
    return group


def test_group_list_members_and_filter(client):
    group = prepare_groups(client)
    rows = client.get('/api/video-groups?avatar_id=avatar').json()
    assert rows[0]['id'] == group and rows[0]['member_count'] == 2
    data = client.get('/api/assets', params={'group_id': group}).json()
    assert {a['id'] for a in data['items']} == {'a', 'b'}
    assert all(a['group_id'] == group for a in data['items'])


def test_group_edit_propagates_common_fields_and_requires_review(client):
    group = prepare_groups(client)
    response = client.put('/api/video-groups/' + group, json={'name': '同动作', 'category': '挥手'})
    assert response.status_code == 200, response.text
    with client.service.db.transaction() as db:
        assert db.get(VideoGroup, group).data['category'] == '挥手'
        for id in ('a', 'b'):
            data = db.get(Entity, id).data
            assert data['category'] == '挥手'
            assert data['enabled'] is False and data['confirmed'] is False
        assert db.get(Entity, 'b').data['duration'] == 2.1


def test_group_rename_does_not_disable_members(client):
    group = prepare_groups(client)
    response = client.put('/api/video-groups/' + group, json={'name': '新组名'})
    assert response.status_code == 200
    with client.service.db.transaction() as db:
        assert db.get(Entity, 'a').data['enabled']


def test_group_move_rejects_different_rules_and_other_avatar(client):
    group = prepare_groups(client)
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'asset', {**db.get(Entity, 'a').data, 'start': 'B'}, 'available', id='c')
        db.add(VideoGroup(id='foreign', avatar_id='other', name='其他人物', data={}))
    assert client.post('/api/assets/c/group', json={'group_id': group}).status_code == 409
    assert client.post('/api/assets/a/group', json={'group_id': 'foreign'}).status_code == 409
    response = client.post('/api/assets/a/group', json={'group_id': None})
    assert response.status_code == 200 and response.json()['group_id'] != group


def test_weight_settings_validation_and_snapshot(client):
    assert client.get('/api/playback-settings').json()['selection_weights'] == DEFAULT_WEIGHTS
    invalid = {stage: {'llm': 0, 'freshness': 0, 'duration': 0} for stage in ('group', 'video')}
    assert client.put('/api/playback-settings', json={'selection_weights': invalid}).status_code == 422
    invalid['group']['llm'] = float('nan')
    from backend.schemas import PlaybackSettings
    with pytest.raises(ValueError):
        PlaybackSettings.model_validate({'selection_weights': invalid})
    started(client)
    send(client)
    task = ready_task(client)
    modified = {stage: {'llm': 0, 'freshness': 100, 'duration': 0} for stage in ('group', 'video')}
    assert client.put('/api/playback-settings', json={'selection_weights': modified}).status_code == 200
    assert task['snapshot']['selection_weights'] == DEFAULT_WEIGHTS


def test_idle_selection_count_is_idempotent(client):
    state = started(client)
    body = {'epoch': state['epoch'], 'asset_id': 'a', 'start': 'A', 'end': 'A', 'duration': 2,
            'selection_id': 'selected-1'}
    assert client.post('/api/playback/idle', json=body).status_code == 200
    assert client.post('/api/playback/idle', json=body).status_code == 200
    assert client.service.status()['session']['usage']['a'] == 1


def test_consumption_repeated_ack_and_completion_do_not_double_count(client):
    from collections import Counter
    session = started(client)
    send(client)
    task = ready_task(client)
    client.service.tick()
    assert ack(client, session, task, 1).status_code == 200
    assert ack(client, session, task, 1).status_code == 200
    assert client.service.status()['session']['usage'] == {task['plan']['segments'][0]['asset_id']: 1}
    assert ack(client, session, task, task['plan']['end_pts']).status_code == 200
    expected = Counter(s['asset_id'] for s in task['plan']['segments'])
    assert client.service.status()['session']['usage'] == dict(expected)


def test_prior_planned_videos_are_reserved_without_counting_failed_tasks(client):
    group = prepare_groups(client)
    state = client.post('/api/sessions/start', headers={'Idempotency-Key': 'groups'}).json()
    service = client.service
    with service.db.transaction() as db:
        s = db.get(Entity, state['id'])
        service.db.add(db, 'task', {'plan': {'segments': [{'asset_id': 'a'}, {'asset_id': 'b'}]},
                                   'played_asset_indices': [0]}, 'ready', s.id, id='earlier')
        service.db.add(db, 'task', {}, 'preparing', s.id, id='later')
        service.db.change(s, {**s.data, 'current': 'earlier', 'queue': ['later'], 'usage': {'a': 1}})
        recent, usage = service.scheduling_history(db, s, 'later')
        assert dict(usage) == {'a': 1, 'b': 1}
        service.db.change(db.get(Entity, 'earlier'), status='failed')
        assert dict(service.scheduling_history(db, s, 'later')[1]) == {'a': 1}


def revision(name):
    path = Path(__file__).resolve().parents[1] / 'migrations' / 'versions' / name
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_preserves_history_and_builds_one_group_per_video(tmp_path):
    engine = sa.create_engine('sqlite:///' + str(tmp_path / 'old.sqlite3'))
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        revision('0001_initial.py').upgrade()
        table = sa.Table('entities', sa.MetaData(), autoload_with=connection)
        original = {'name': '旧视频', 'avatar_id': 'avatar', 'purpose': 'idle', 'start': 'A', 'end': 'A',
                    'enabled': True, 'object': {'key': 'unchanged'}, 'confirmed': True}
        connection.execute(table.insert(), [{'id': 'avatar', 'kind': 'avatar', 'status': 'new', 'version': 4,
            'created': 1., 'updated': 2., 'data': {}}, {'id': 'a', 'kind': 'asset', 'status': 'available',
            'version': 7, 'created': 3., 'updated': 4., 'data': original}, {'id': 'b', 'kind': 'asset',
            'status': 'removed', 'version': 2, 'created': 5., 'updated': 6., 'data': {'name': '已移除'}}])
        revision('0003_video_groups.py').upgrade()
        assets = connection.execute(sa.text("SELECT id, group_id, version, data FROM entities WHERE kind='asset'"))
        assets = {r.id: r for r in assets}
        assert assets['a'].group_id == singleton_id('a')
        assert assets['a'].version == 7
        import json
        assert json.loads(assets['a'].data) == original
        assert connection.execute(sa.text('SELECT count(*) FROM video_groups')).scalar() == 2
        assert connection.execute(sa.text('PRAGMA foreign_key_check')).all() == []
    engine.dispose()


def test_migration_refuses_active_session_before_ddl(tmp_path):
    engine = sa.create_engine('sqlite:///' + str(tmp_path / 'active.sqlite3'))
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        revision('0001_initial.py').upgrade()
        table = sa.Table('entities', sa.MetaData(), autoload_with=connection)
        connection.execute(table.insert().values(id='session', kind='session', status='running', version=1,
                                                created=1., updated=1., data={}))
        with pytest.raises(RuntimeError, match='结束活动会话'):
            revision('0003_video_groups.py').upgrade()
        assert 'video_groups' not in sa.inspect(connection).get_table_names()
    engine.dispose()


def test_upload_creates_singletons_or_joins_selected_group(client, monkeypatch):
    import io
    from backend import media
    seed(client)
    monkeypatch.setattr(client.service.pipeline, 'put', lambda value: None)
    monkeypatch.setattr(media, 'probe', lambda path: {'width': 256, 'height': 256, 'fps': 25,
        'frame_count': 25, 'duration': 1, 'source_duration': 1})
    group = client.post('/api/video-groups', json={'name': '批量同动作', 'purpose': 'idle',
        'start': 'A', 'end': 'A'}).json()['id']
    batch = client.post('/api/import-batches', json={'avatar_id': 'avatar', 'group_id': group}).json()['id']
    for id in ('new-a', 'new-b'):
        result = client.service.import_item(batch, id, io.BytesIO(id.encode()), id + '.mp4')
        assert result['group_id'] == group
        assert result['purpose'] == 'idle'
        assert result['start'] == result['end'] == 'A'
    batch = client.post('/api/import-batches', json={'avatar_id': 'avatar'}).json()['id']
    result = client.service.import_item(batch, 'new-c', io.BytesIO(b'new-c'), 'new-c.mp4')
    assert result['group_id'] == singleton_id('new-c')


def test_initial_idle_accepts_group_and_retains_group_id(client):
    group = prepare_groups(client)
    from backend.schemas import Avatar
    row = client.get('/api/avatar').json()
    values = {k: v for k, v in row.items() if k in Avatar.model_fields}
    values['initial_idle'] = group
    assert client.put('/api/avatar', json=values).status_code == 200
    state = client.post('/api/sessions/start', headers={'Idempotency-Key': 'group-initial'}).json()
    assert state['initial_idle'] == group


def test_real_alembic_upgrade_is_repeatable_and_old_schema_backup_works(tmp_path, monkeypatch):
    import json
    import uuid
    from types import SimpleNamespace
    from alembic import command
    from alembic.config import Config
    from backend.config import ROOT, load
    from scripts import manage
    config = load(development=True)
    database_path = ROOT / 'data' / ('test-alembic-groups-' + uuid.uuid4().hex + '.sqlite3')
    config['database']['path'] = str(database_path)
    config['storage']['local_root'] = str(tmp_path / 'objects')
    path = tmp_path / 'upgrade.private.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    monkeypatch.setenv('WOAI_SIMULATION', '0')
    monkeypatch.setenv('WOAI_CONFIG', str(path))
    command.upgrade(Config(str(ROOT / 'alembic.ini')), '0002')
    engine = sa.create_engine('sqlite:///' + config['database']['path'])
    with engine.begin() as connection:
        entities = sa.Table('entities', sa.MetaData(), autoload_with=connection)
        connection.execute(entities.insert(), [{'id': 'avatar', 'kind': 'avatar', 'status': 'new', 'version': 1,
            'created': 1., 'updated': 1., 'data': {}}, {'id': 'old', 'kind': 'asset', 'status': 'incomplete',
            'version': 1, 'created': 2., 'updated': 2., 'data': {'name': '历史素材'}}])
    archive = ROOT / 'data' / ('test-group-before-' + uuid.uuid4().hex + '.zip')
    args = SimpleNamespace(config=str(path), simulation=False, output=str(archive))
    try:
        manage.backup(args)  # 新版代码须能备份还没有group_id列的旧库。
        manage.restore_check(args)
        monkeypatch.setenv('WOAI_SIMULATION', '1')  # 明确--config不得被遗留模拟环境覆盖。
        manage.migrate(args)
        manage.migrate(args)
        manage.check_video_groups(args)
        with engine.connect() as connection:
            assert connection.execute(sa.text('SELECT version_num FROM alembic_version')).scalar() == '0003'
            assert connection.execute(sa.text('SELECT count(*) FROM video_groups')).scalar() == 1
    finally:
        engine.dispose()
        # 先移出受保护的项目目录，再在系统临时目录删除，避免删除进入回收站。
        for path in (archive, database_path):
            try:
                target = tmp_path / path.name
                shutil.move(str(path), str(target))
                target.unlink(missing_ok=True)
            except OSError:
                path.unlink(missing_ok=True)


def test_batch_group_edit_updates_selected_groups_members_and_description(client):
    seed(client)
    service = client.service
    first = client.post('/api/video-groups', json={'name': '第一组', 'avatar_id': 'avatar',
        'purpose': 'interaction', 'category': '普通说话'}).json()['id']
    second = client.post('/api/video-groups', json={'name': '第二组', 'avatar_id': 'avatar',
        'purpose': 'idle', 'category': '其他'}).json()['id']
    service.assign_video_group('a', first)
    fields = {'purpose': 'idle', 'category': '颔首', 'emotions': ['开心'],
              'description': '统一组说明', 'start': 'A', 'end': 'A', 'allow_speech': False}
    response = client.post('/api/video-groups/batch', json={'ids': [first, second],
                                                             'avatar_id': 'avatar', 'fields': fields})
    assert response.status_code == 200, response.text
    rows = {row['id']: row for row in response.json()}
    assert set(rows) == {first, second}
    assert rows[first]['name'] == '第一组' and rows[second]['name'] == '第二组'
    for row in rows.values():
        assert row['description'] == '统一组说明' and row['purpose'] == 'idle'
    with service.db.transaction() as db:
        for group_id in (first, second):
            group = db.get(VideoGroup, group_id)
            assert group.data['description'] == '统一组说明'
            assert group.data['category'] == '颔首'
        asset = db.get(Entity, 'a')
        assert asset.data['description'] == '统一组说明'
        assert asset.data['enabled'] is False and asset.data['confirmed'] is False


def test_auto_check_ready_enables_after_media_and_cache_are_ready(client):
    import io
    seed(client)
    service = client.service
    obj = service.store.put(io.BytesIO(b'auto'), 100)
    with service.db.transaction() as db:
        batch = service.db.add(db, 'batch', {'auto_enable': True, 'defaults': {'purpose': 'idle'},
                                             'avatar_id': 'avatar'}, 'open')
        service.db.add(db, 'asset', {**edge(enabled=False), 'avatar_id': 'avatar', 'object': obj,
                                     'media_state': 'ready', 'lip_cache_state': 'skipped'},
                       'incomplete', parent=batch.id, id='auto-check')
    service.auto_check_ready('auto-check')
    with service.db.transaction() as db:
        row = db.get(Entity, 'auto-check')
        assert row.data['enabled'] is True
        assert row.status == 'available'
