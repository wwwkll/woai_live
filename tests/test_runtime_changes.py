"""日志分离、分级轮询与策划只读工具的契约验证。"""
import copy
import json
import time

import httpx
import pytest
from sqlalchemy import select

from backend.adapters import DeepSeek, ContextBudgetError
from backend.config import load
from backend.database import Database, Entity, Event
from backend.polling import interval
from backend.runtime_events import RuntimeEvents
from backend.planning_tools import PlanningReader, POLICY
from test_core import client, started, send, ready_task
from test_planning import create, turn


def test_runtime_events_commit_rollback_and_no_mysql_writes(client):
    database = client.service.db
    with database.transaction() as db:
        seq = database.event(db, 'generation.stage', {'stage': 'tts', 'duration_ms': 1.5,
                            'nested': {'api_key': 'hidden', 'count': 1}}, task_id='t')
        assert database.events(after=seq-1) == []
        assert db.scalar(select(Event).where(Event.seq == seq)) is None
    row = database.events(after=seq-1)[0]
    assert row['seq'] == seq and row['data']['duration_ms'] == 1.5
    assert row['data']['nested'] == {'count': 1}
    with pytest.raises(ValueError):
        with database.transaction() as db:
            rolled_back = database.event(db, 'generation.stage')
            raise ValueError('rollback')
    assert database.events(after=rolled_back-1) == []
    with database.transaction() as db:
        audit = database.event(db, 'prompt.updated', {'module': 'planning'})
        assert db.scalar(select(Event).where(Event.seq == audit)) is None
    assert database.events(after=audit-1)[0]['kind'] == 'prompt.updated'


def test_pending_event_barrier_does_not_skip_late_commit(tmp_path):
    store = RuntimeEvents(tmp_path/'events.sqlite3', load(development=True)['logging'])
    first = store.reserve('first')
    second = store.reserve('second')
    store.finish([second], True)
    assert store.query() == []
    store.finish([first], True)
    assert [row['seq'] for row in store.query()] == [first, second]


def test_legacy_and_restart_cursors(client):
    database = client.service.db
    with database.transaction() as db:
        seq = database.event(db, 'generation.stage', {'stage': 'test'})
    replacement = Database(database.config)
    try:
        replacement.initialize_events()
        assert replacement.events(after=seq-1)[0]['seq'] == seq
        with replacement.transaction() as db:
            new_seq = replacement.event(db, 'generation.stage')
        assert new_seq > seq
    finally:
        replacement.engine.dispose()


def test_old_mysql_events_remain_readable(client):
    database = client.service.db
    # 独立新索引模拟已有历史库首次升级，不操作用户数据。
    with database.factory.begin() as db:
        db.add(Event(seq=1000, event_id='old', kind='legacy.event', time=time.time(), data={'count': 1}))
    config = copy.deepcopy(database.config)
    config['logging']['root'] += '-legacy'
    replacement = Database(config)
    try:
        replacement.initialize_events()
        assert replacement.events(after=999)[0]['event_id'] == 'old'
        with replacement.transaction() as db:
            seq = replacement.event(db, 'generation.stage')
        assert seq > 1000
        assert [row['seq'] for row in replacement.events(after=999)] == [1000, seq]
    finally:
        replacement.engine.dispose()


def test_runtime_cleanup_budget_and_spool_replay(tmp_path):
    config = load(development=True)['logging']
    config['event_index_limit_mb'] = 1
    store = RuntimeEvents(tmp_path/'events.sqlite3', config)
    seq = store.reserve('old', timestamp=time.time()-30*86400)
    store.finish([seq], True)
    store.last_cleanup = 0
    store.cleanup()
    assert not store.query()
    value = {'event_id': 'replay', 'event_type': 'control.persistence_failed', 'time_utc': time.time()}
    store.replay(value)
    store.replay(value)
    assert len(store.query()) == 1
    assert store.path.stat().st_size <= 1024**2


@pytest.mark.parametrize('session,busy,expected', [(None, False, 1),
    ({'status': 'running'}, False, .5), ({'status': 'running'}, True, .1),
    ({'status': 'ending'}, False, .1), ({'status': 'paused'}, False, .5)])
def test_polling_intervals(session, busy, expected):
    assert interval(session, busy) == expected


def test_control_idle_interval_can_be_relaxed_without_changing_workbench_default():
    assert interval(None, idle=30) == 30
    assert interval(None) == 1


def test_native_tool_conversation_preserves_original_prompt_and_reads(monkeypatch):
    model = DeepSeek('https://model.test', 'model', 'private-key')
    requests = []
    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            message = {'content': None, 'tool_calls': [{'id': 'call-1', 'type': 'function',
                'function': {'name': 'read_planning_prompts', 'arguments': '{"card_ids":["a"]}'}}]}
            finish = 'tool_calls'
        else:
            message, finish = {'content': '{"reply":"参考后答复","cards":[]}'}, 'stop'
        return httpx.Response(200, json={'choices': [{'finish_reason': finish, 'message': message}]})
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **kw: original(*a, transport=httpx.MockTransport(handle), **kw))
    model.tool_handler = lambda name, args: {'references': [{'card_id': args['card_ids'][0], 'content': '既有稿'}]}
    original_prompt = '原规则\n逐字保留'
    result = model.structured(original_prompt, {}, 32768)
    assert result['cards'] == [] and len(requests) == 2
    assert requests[0]['messages'][0]['content'] == original_prompt+'\n\n'+POLICY
    assert requests[0]['tools'][0]['function']['name'] == 'read_planning_prompts'
    returned = requests[1]['messages'][-1]
    assert returned['role'] == 'tool' and returned['tool_call_id'] == 'call-1'
    assert json.loads(returned['content'])['references'][0]['content'] == '既有稿'


def test_tool_round_limit_and_budget_are_enforced(monkeypatch):
    model = DeepSeek('https://model.test', 'model', 'key')
    model.tool_handler = lambda *args: {}
    calls = []
    def message(payload, limit):
        calls.append(payload)
        return {'tool_calls': [{'id': str(len(calls)), 'type': 'function',
                'function': {'name': 'read_planning_prompts', 'arguments': '{}'}}]}
    monkeypatch.setattr(model, 'request_message', message)
    with pytest.raises(ValueError, match='上限'):
        model.structured('原规则', {}, 32768)
    assert len(calls) == 5 and 'tools' not in calls[-1]
    with pytest.raises(ContextBudgetError):
        model.structured('原规则', {'text': '长'*20000}, 8192)
    model.cancelled = lambda: True
    with pytest.raises(ValueError, match='关闭'):
        model.structured('原规则', {}, 32768)


def reader_fixture(client):
    source = create(client)
    result = turn(client, source['id'])
    card = result['cards'][0]
    target = create(client, title='读取已有文稿')
    planning = client.app.state.planning
    with client.service.db.transaction() as db:
        batch = db.get(Entity, target['id'])
        catalog = PlanningReader.catalog_for(planning, db, batch.data['avatar_id'], batch.data.get('scene_id', ''))
    return PlanningReader(planning, target['id'], catalog), card, target


def test_reader_reads_cross_batch_without_writing(client):
    reader, card, target = reader_fixture(client)
    with client.service.db.transaction() as db:
        before = copy.deepcopy(db.get(Entity, card['id']).data)
        version = db.get(Entity, card['id']).version
    value = reader('read_planning_prompts', {'card_ids': [card['id']]})
    assert value['references'][0]['prompts'][0]['content']
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        assert row.data == before and row.version == version
    assert reader.trace[-1]['status'] == 'read'


@pytest.mark.parametrize('case', ['unknown', 'other_avatar', 'other_scene', 'changed', 'oversize'])
def test_reader_rejects_unauthorized_or_stale_documents(client, case):
    reader, card, target = reader_fixture(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        batch = db.get(Entity, row.parent)
        if case == 'other_avatar':
            batch.data = {**batch.data, 'avatar_id': 'foreign'}
        elif case == 'other_scene':
            batch.data = {**batch.data, 'scene_id': 'foreign'}
        elif case == 'changed':
            client.service.db.change(row, row.data)
        elif case == 'oversize':
            row.data = {**row.data, 'prompts': [{'id': 'x', 'content': '大'*20000}]}
    id = 'foreign' if case == 'unknown' else card['id']
    result = reader('read_planning_prompts', {'card_ids': [id]})
    assert 'error' in result and 'references' not in result


def test_planning_real_multiturn_integration_uses_readonly_catalog(client, monkeypatch):
    reader, card, target = reader_fixture(client)
    service = client.service
    with service.db.transaction() as db:
        llm = db.get(Entity, 'llm')
        service.db.change(llm, {**llm.data, 'provider': 'deepseek', 'endpoint': 'https://model.test',
                               'model': 'test', 'key_ref': 'a'*32})
    monkeypatch.setattr(service.vault, 'get', lambda ref: 'dummy-test-key')
    requests = []
    original = httpx.Client
    def handle(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            msg = {'tool_calls': [{'id': 'read-1', 'type': 'function', 'function': {
                'name': 'read_planning_prompts', 'arguments': json.dumps({'card_ids': [card['id']]})}}]}
            reason = 'tool_calls'
        else:
            msg, reason = {'content': '{"reply":"已读取参考，未修改其他批次","cards":[]}'}, 'stop'
        return httpx.Response(200, json={'choices': [{'finish_reason': reason, 'message': msg}]})
    monkeypatch.setattr(httpx, 'Client', lambda *a, **kw: original(*a, transport=httpx.MockTransport(handle), **kw))
    service.simulation = False
    try:
        result = turn(client, target['id'], 'discuss')
        assert result['job']['status'] == 'completed', result['job'].get('error')
        assert len(requests) == 2 and result['job']['tool_reads'][0]['card_ids'] == [card['id']]
        assert result['job']['prompt_messages'][-1]['role'] == 'tool'
    finally:
        service.simulation = True


def test_local_index_rotates_at_hard_capacity(tmp_path):
    config = load(development=True)['logging']
    config['event_index_limit_mb'] = 1
    store = RuntimeEvents(tmp_path/'bounded.sqlite3', config)
    last = 0
    for _ in range(70):
        seq = store.reserve('generation.stage', {'payload': 'x'*20000})
        assert seq > last
        store.finish([seq], True)
        last = seq
    assert store.path.stat().st_size <= 1024**2
    assert store.pruned_through > 0
    assert store.query(after=last-1)[0]['seq'] == last
    assert not store.error


def test_pending_visibility_retries_after_storage_recovery(tmp_path, monkeypatch):
    from contextlib import contextmanager
    store = RuntimeEvents(tmp_path/'recover.sqlite3', load(development=True)['logging'])
    seq = store.reserve('generation.stage')
    original = store.connect
    @contextmanager
    def broken():
        raise OSError('disk unavailable')
        yield
    monkeypatch.setattr(store, 'connect', broken)
    with pytest.raises(OSError):
        store.finish([seq], True)
    assert store.pending_finishes == {seq: True}
    monkeypatch.setattr(store, 'connect', original)
    later = store.reserve('later')
    store.finish([later], True)
    assert store.error and store.query() == []  # 后续成功不能掩盖先前待恢复提交
    store.probe()
    assert store.query()[0]['seq'] == seq and not store.pending_finishes and not store.error


def test_workbench_status_timer_changes_without_touching_media_timers(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    bridge.needs_resync = False
    base = {'simulation': True, 'session': None, 'current': None, 'next': None, 'avatar': {}, 'overlay': ''}
    try:
        bridge.update(base)
        assert bridge.timer.interval() == 1000
        session = {'id': 's', 'epoch': 'e', 'status': 'running'}
        bridge.update({**base, 'session': session})
        assert bridge.timer.interval() == 500
        bridge.update({**base, 'session': session, 'next': {'id': 'next'}})
        assert bridge.timer.interval() == 100
        assert bridge.video_timer.interval() == 20 and bridge.stream_timer.interval() == 40
    finally:
        bridge.close()
        app.processEvents()


def test_playback_metrics_remain_outside_business_task_json(client):
    session = started(client)
    message = send(client).json()
    task = ready_task(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, task['id'])
        row.data = {**row.data, 'media_chunks': [{'index': 0}]}
        before = row.version
    payload = {'epoch': session['epoch'], 'task_id': task['id'], 'stage': 'playback.fetch',
               'chunk_index': 0, 'duration_ms': 12.5}
    for _ in range(2):
        response = client.post('/api/playback/metrics', json=payload)
        assert response.status_code == 200 and response.json()['recorded']
    with client.service.db.transaction() as db:
        row = db.get(Entity, task['id'])
        assert 'playback_metrics' not in row.data and row.version == before
        assert not list(db.scalars(select(Event).where(Event.kind == 'playback.stage')))
    detail = client.get('/api/messages/'+message['id']).json()
    assert detail['task']['playback_metrics']['playback.fetch:0']['duration_ms'] == 12.5
    assert len(client.service.db.events(task_id=task['id'], kind='playback.stage')) == 1


def test_tool_final_bad_json_preserves_existing_validation_feedback(monkeypatch):
    model = DeepSeek('https://model.test', 'model', 'key')
    model.tool_handler = lambda *args: {}
    monkeypatch.setattr(model, 'request_message', lambda *args: {'content': 'invalid-json'})
    result = model.structured('原规则', {}, 32768)
    assert result == {'unparsed_model_output': 'invalid-json'}


def test_reader_can_select_one_variant_without_truncating_other_variants(client):
    reader, card, target = reader_fixture(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        row.data = {**row.data, 'prompts': [{'id': 'one', 'content': '甲'*10000},
                                           {'id': 'two', 'content': '乙'*10000}]}
    assert 'error' in reader('read_planning_prompts', {'card_ids': [card['id']]})
    result = reader('read_planning_prompts', {'card_ids': [card['id']], 'prompt_ids': ['one']})
    assert result['references'][0]['prompts'] == [{'id': 'one', 'content': '甲'*10000}]
    rejected = reader('read_planning_prompts', {'card_ids': [card['id']], 'prompt_ids': ['foreign']})
    assert 'error' in rejected and 'references' not in rejected
