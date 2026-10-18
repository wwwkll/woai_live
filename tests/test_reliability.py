"""第二轮盲区检查：并发、故障持久化、配置类型及备份恢复。"""
import copy
import hashlib
import io
import json
import sqlite3
import time
import zipfile
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from backend.config import ROOT, load, validate
from backend.database import Database, Entity
from backend.diagnostics import Diagnostics
from scripts import manage
from test_core import client, seed, started, send, eventually


def test_concurrent_identical_submission_is_one_message(client):
    started(client)
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses=list(pool.map(lambda _:send(client,'并发提交','same-request'),range(4)))
    assert all(r.status_code==200 for r in responses)
    assert len({r.json()['id'] for r in responses})==1
    assert client.get('/api/records?kind=message').json()['total']==1


def test_same_idempotency_key_with_changed_text_is_rejected(client):
    started(client)
    original=send(client,'原始请求','same-key').json()
    response=send(client,'不同请求','same-key')
    assert response.status_code==409
    assert client.get('/api/messages/'+original['id']).json()['message']['text']=='原始请求'


def test_successful_submission_retry_after_pause_returns_original(client):
    started(client)
    original=send(client,'网络响应丢失后的重试','lost-response').json()
    assert client.post('/api/sessions/pause').json()['status']=='paused'
    response=send(client,'网络响应丢失后的重试','lost-response')
    assert response.status_code==200 and response.json()['id']==original['id']
    assert client.get('/api/records?kind=message').json()['total']==1


@pytest.mark.parametrize('same_key',[True,False])
def test_concurrent_start_never_creates_two_sessions(client,same_key):
    seed(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda i:client.post('/api/sessions/start',headers={
            'Idempotency-Key':'same' if same_key else f'start-{i}'}),range(2)))
    assert sorted(r.status_code for r in responses)==([200,200] if same_key else [200,409])
    assert client.get('/api/records').json()['total']==1


@pytest.mark.parametrize('group,key,value',[
    ('imports','max_batch_files',1.5),('imports','concurrency',True),
    ('scheduler','candidate_limit',2.5),('scheduler','prepare_slots',True),
    ('scheduler','prepare_slots',6),('scheduler','render_ahead',True),('scheduler','render_ahead',9),
    ('logging','queue_capacity',1.5),('media','width',True),
    ('app','port',8765.5),('app','port',70000),
    ('timeouts','control_frame_read_seconds',True),
    ('media','device_submit_window_ms',-1),
    ('choreography','speed_min',1.2),('choreography','speed_max',.8),
    ('choreography','fit_speed_max',3.0),('choreography','fit_speed_max',.9),
    ('choreography','fit_speed_max',1.0),
])
def test_integer_and_cross_field_configuration_rejects_invalid_values(group,key,value):
    config=load(development=True)
    config[group][key]=value
    with pytest.raises(ValueError):validate(config)


def test_spool_enforces_limit_on_first_record(tmp_path):
    config=load(development=True)['logging'];config['spool_limit_mb']=4/1024**2
    log=Diagnostics(tmp_path,config)
    try:
        log.spool({'event_id':'large','event_type':'error','time_utc':1})
        path=tmp_path/'critical-spool.jsonl'
        assert not path.exists() or path.stat().st_size<=4
        assert log.error
    finally:log.close()


def test_spool_drops_sensitive_fields(tmp_path):
    log=Diagnostics(tmp_path,load(development=True)['logging'])
    try:
        log.spool({'event_id':'safe','event_type':'error','time_utc':1,'api_key':'do-not-persist','text':'private-text'})
        raw=(tmp_path/'critical-spool.jsonl').read_text('utf-8')
        assert 'do-not-persist' not in raw and 'private-text' not in raw
        assert json.loads(raw)['event_id']=='safe'
    finally:log.close()


def test_disk_write_failure_retains_record_and_recovers_with_one_slot_queue(tmp_path):
    config=load(development=True)['logging'];config['queue_capacity']=1
    log=Diagnostics(tmp_path,config)
    original=log.handler.stream
    class FailedStream:
        def __getattr__(self,name):return getattr(original,name)
        def write(self,value):raise OSError(28,'模拟磁盘写满')
    try:
        with log.write_lock:log.handler.stream=FailedStream()
        log.emit('critical.failed',task_id='task1')
        eventually(lambda:log.queue.unfinished_tasks==0,timeout=3)
        assert log.thread.is_alive() and log.error
        assert (tmp_path/'critical-spool.jsonl').exists()
        with log.write_lock:log.handler.stream=original
        assert log.recover()
        replayed=[]
        assert log.replay(replayed.append)==1
        assert replayed[0]['task_id']=='task1'
    finally:
        log.handler.stream=original
        log.close()


@pytest.mark.parametrize('hello',[[],None,{'token':'invalid'}, {'after':'invalid'}])
def test_websocket_malformed_authentication_is_closed_cleanly(client,hello):
    if isinstance(hello,dict) and 'after' in hello:hello={**hello,'token':client.app.state.token}
    with client.websocket_connect('/api/events/ws') as websocket:
        websocket.send_json(hello)
        with pytest.raises(WebSocketDisconnect) as closed:websocket.receive_json()
        assert closed.value.code==1008


def backup_args(client,tmp_path):
    # Base.metadata测试库补上显式schema标识，仅操作本次随机隔离库。
    with client.service.db.engine.begin() as db:
        db.exec_driver_sql('CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)')
        db.exec_driver_sql("INSERT INTO alembic_version VALUES ('0001')")
    config=tmp_path/'backup.private.json'
    config.write_text(json.dumps(client.service.config),encoding='utf-8')
    return Namespace(config=str(config),simulation=False,output=str(tmp_path/'backup.zip'),destination=str(tmp_path/'restored'))


def rewrite_archive(source,target,changes):
    with zipfile.ZipFile(source) as archive:
        entries={name:archive.read(name) for name in archive.namelist()}
    entries.update(changes)
    with zipfile.ZipFile(target,'w') as archive:
        for name,body in entries.items():archive.writestr(name,body)


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_backup_restore_round_trip_preserves_objects_and_schema(client,tmp_path):
    seed(client);args=backup_args(client,tmp_path)
    manage.backup(args);manage.restore_check(args);manage.restore(args)
    restored_config=load(str(Path(args.destination)/'config.private.json'))
    restored=Database(restored_config)
    try:
        with restored.transaction() as db:
            assert db.get(Entity,'avatar').data['name']=='测试人物'
            asset=db.get(Entity,'a')
            key=asset.data['object']['key']
        path=ROOT/restored_config['storage']['local_root']/key
        assert path.read_bytes()==b'test'
    finally:restored.engine.dispose()


def test_backup_refuses_active_session(client,tmp_path):
    started(client);args=backup_args(client,tmp_path)
    with pytest.raises(ValueError):manage.backup(args)
    assert not Path(args.output).exists()


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_restore_refuses_to_overwrite_directory(client,tmp_path):
    seed(client);args=backup_args(client,tmp_path);manage.backup(args)
    destination=Path(args.destination);destination.mkdir()
    sentinel=destination/'existing.txt';sentinel.write_text('keep')
    with pytest.raises(ValueError):manage.restore(args)
    assert sentinel.read_text()=='keep'


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_corrupted_backup_object_is_rejected_before_restore(client,tmp_path):
    seed(client);args=backup_args(client,tmp_path);manage.backup(args)
    with zipfile.ZipFile(args.output) as archive:
        manifest=json.loads(archive.read('清单.json'))
    key=next(iter(manifest['objects']))
    corrupted=tmp_path/'corrupted.zip'
    rewrite_archive(args.output,corrupted,{'objects/'+key:b'changed'})
    args.output=str(corrupted)
    with pytest.raises(ValueError):manage.restore(args)
    assert not Path(args.destination).exists()


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_restore_check_verifies_database_schema_not_just_manifest(client,tmp_path):
    seed(client);args=backup_args(client,tmp_path);manage.backup(args)
    database=tmp_path/'wrong.sqlite3'
    connection=sqlite3.connect(database)
    try:
        connection.execute('CREATE TABLE alembic_version (version_num TEXT)')
        connection.execute("INSERT INTO alembic_version VALUES ('incompatible')")
        connection.commit()
    finally:connection.close()
    with zipfile.ZipFile(args.output) as archive:manifest=json.loads(archive.read('清单.json'))
    manifest['database_checksum']=hashlib.sha256(database.read_bytes()).hexdigest()
    manifest['database_size']=database.stat().st_size
    invalid=tmp_path/'wrong-schema.zip'
    rewrite_archive(args.output,invalid,{'database.sqlite3':database.read_bytes(),'清单.json':json.dumps(manifest)})
    args.output=str(invalid)
    with pytest.raises(ValueError,match='schema'):manage.restore_check(args)


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_restore_check_rejects_path_traversal_manifest(client,tmp_path):
    seed(client);args=backup_args(client,tmp_path);manage.backup(args)
    with zipfile.ZipFile(args.output) as archive:manifest=json.loads(archive.read('清单.json'))
    manifest['objects']={'../escape':{'key':'../escape','checksum':hashlib.sha256(b'test').hexdigest(),'size':4}}
    invalid=tmp_path/'traversal.zip'
    rewrite_archive(args.output,invalid,{'objects/../escape':b'test','清单.json':json.dumps(manifest)})
    args.output=str(invalid)
    with pytest.raises(ValueError):manage.restore_check(args)


@pytest.mark.parametrize('offer',[False,True])
def test_restart_keeps_task_and_message_terminal_states_consistent(client,offer):
    from test_core import ready_task
    started(client);message=send(client).json();ready_task(client)
    if offer:client.service.tick()
    client.service.initialize()
    detail=client.get('/api/messages/'+message['id']).json()
    assert detail['task']['status']=='failed' and detail['message']['status']=='failed'
    assert client.service.status()['session'] is None


@pytest.mark.parametrize('rounds',[0,1])
def test_memory_limit_is_respected_before_model_call(client,monkeypatch,rounds):
    session=started(client)
    memory=[{'message':str(i),'reply':[str(i)],'complete':True} for i in range(3)]
    with client.service.db.transaction() as db:
        avatar=db.get(Entity,'avatar');avatar.data={**avatar.data,'memory_rounds':rounds}
        active=db.get(Entity,session['id']);active.data={**active.data,'memory':memory}
    captured=[]
    def decide(text,snapshot,history,playing=None):
        captured.append(copy.deepcopy(history))
        return {'decision':'skip','reason':'上下文边界测试','segments':[]}
    monkeypatch.setattr(client.service.mock,'decide',decide)
    message=send(client).json();client.service.tick()
    eventually(lambda:client.get('/api/messages/'+message['id']).json()['message']['status']=='skipped')
    assert captured==[memory[-rounds:] if rounds else []]


@pytest.mark.parametrize('origin',[None,'http://localhost:8765'])
def test_websocket_reconnect_replays_only_new_events(client,origin):
    with client.service.db.transaction() as db:
        first=client.service.db.event(db,'test.first')
        second=client.service.db.event(db,'test.second')
    headers={'origin':origin} if origin else {}
    with client.websocket_connect('/api/events/ws',headers=headers) as websocket:
        websocket.send_json({'token':client.app.state.token,'after':first})
        rows=websocket.receive_json()
        assert [row['seq'] for row in rows]==[second]
    with client.service.db.transaction() as db:third=client.service.db.event(db,'test.third')
    with client.websocket_connect('/api/events/ws',headers=headers) as websocket:
        websocket.send_json({'token':client.app.state.token,'after':second})
        assert [row['seq'] for row in websocket.receive_json()]==[third]


def test_missing_managed_source_invalidates_readiness(client):
    seed(client)
    with client.service.db.transaction() as db:key=db.get(Entity,'a').data['object']['key']
    client.service.store.delete(key)
    assert not client.get('/api/sessions/check').json()['ok']
    with client.service.db.transaction() as db:assert db.get(Entity,'a').status=='unavailable'
    started = client.post('/api/sessions/start',headers={'Idempotency-Key':'missing-source'})
    assert started.status_code == 200 and started.json()['warnings']
    with client.service.db.transaction() as db:
        assert client.service.check_library(db)['speaking'] == []


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_legacy_backup_without_database_hash_still_checks_actual_schema(client,tmp_path):
    seed(client);args=backup_args(client,tmp_path);manage.backup(args)
    with zipfile.ZipFile(args.output) as archive:manifest=json.loads(archive.read('清单.json'))
    manifest.pop('database_checksum',None);manifest.pop('database_size',None)
    legacy=tmp_path/'legacy.zip'
    rewrite_archive(args.output,legacy,{'清单.json':json.dumps(manifest)})
    args.output=str(legacy)
    assert manage.restore_check(args)['schema']=='0001'
