import copy
import gc
import io
import json
import multiprocessing
import socket
import struct
import time
import uuid
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from backend.config import load, validate, ROOT
from backend.database import Base, Entity, dump
from backend.main import create_app
from backend.choreography import inspect_pools, plan, path, split_speech
from backend.protocol import SharedRing, ConsumptionClock, encode, receive
from backend.storage import LocalStore
from backend.adapters import validate_decision


def edge(id='a', start='A', end='A', purpose='idle', **extra):
    return {'id':id, 'version':1, 'start':start, 'end':end, 'duration':2, 'purpose':purpose,
            'category':'普通说话','emotions':['平静'], 'enabled':True, 'status':'available', 'confirmed':True,
            'allow_speech':True,'lip_ready':True,'fps':25,'frame_count':50,'trim_start':0,
            'allow_self_loop':True, **extra}


@pytest.fixture
def client(tmp_path,request):
    config = load(development=True)
    file = ROOT / 'data' / ('test-' + uuid.uuid4().hex + '.sqlite3')
    config['database']['path'] = str(file)
    config['storage']['local_root'] = str(tmp_path / 'objects')
    config['logging']['root'] = str(tmp_path / 'logs')
    config['cache']['root'] = str(tmp_path / 'cache')
    app = create_app(config, background=getattr(request,'param',False))
    service = app.state.service
    from backend.credentials import Vault
    service.vault=Vault(tmp_path/'credentials')
    Base.metadata.create_all(service.db.engine)
    with TestClient(app) as client:
        client.headers['x-control-token'] = app.state.token
        client.service = service
        yield client
    # Windows下循环引用中的SQLite游标可能晚于连接池释放；删除隔离库前回收。
    gc.collect()
    service.db.engine.dispose()
    file.unlink(missing_ok=True)


def seed(client):
    service = client.service
    obj = service.store.put(io.BytesIO(b'test'), 100)
    with service.db.transaction() as db:
        pose = db.get(Entity, 'A')
        pose.data = {'name':'自然正面', 'reference':obj}
        a = edge(object=obj)
        service.db.add(db, 'asset', {k:v for k,v in a.items() if k not in ('id','version','status')}, 'available', id='a')
        avatar = db.get(Entity, 'avatar')
        avatar.data = {**avatar.data, 'name':'测试人物', 'persona':'简短陪聊', 'voice':'模拟音色', 'idle_pool':['a'], 'speaking_pool':['a']}
        for id in ('llm','tts','lip_sync'):
            s = db.get(Entity,id)
            s.data = {**s.data, 'checked':True}


def started(client):
    seed(client)
    r = client.post('/api/sessions/start', headers={'Idempotency-Key':'start1'})
    assert r.status_code == 200, r.text
    return r.json()


def send(client, text='你好', key='m1'):
    return client.post('/api/messages', json={'text':text}, headers={'Idempotency-Key':key})


def ready_task(client):
    client.service.tick()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = client.service.status()
        if status['next'] and status['next']['status'] in ('ready','failed'):
            assert status['next']['status'] == 'ready', status
            return status['next']
        time.sleep(.02)
    raise AssertionError('任务准备超时')


def ack(client, session, task, pts):
    return client.post('/api/playback/ack', json={'epoch':session['epoch'],'task_id':task['id'],
                       'played_pts':pts,'clock_quality':'simulation'})


def test_config_budget_and_isolation():
    c = load(development=True)
    validate(c)
    c['media']['pixel_budget_mb'] = 1
    with pytest.raises(ValueError): validate(c)
    c = load(development=True)
    c['database']['path'] = 'C:/other.sqlite'
    with pytest.raises(ValueError): validate(c)
    c = load()
    c['database']['database'] = 'finance_board'
    with pytest.raises(ValueError): validate(c)


def test_playback_settings_validate_and_freeze_into_task_snapshot(client):
    assert client.get('/api/playback-settings').json()['fit_speed_max'] == 1.3
    assert client.put('/api/playback-settings', json={'fit_speed_max': 1.25}).status_code == 200
    assert client.get('/api/playback-settings').json()['fit_speed_max'] == 1.25
    assert client.put('/api/playback-settings', json={'fit_speed_max': 2.5}).status_code == 422
    started(client)
    assert send(client).status_code == 200
    task = ready_task(client)
    assert task['snapshot']['fit_speed_max'] == 1.25


def test_graph_cross_clip_and_disconnected():
    edges = [edge('a','A','B', allow_self_loop=False), edge('b','B','A',allow_self_loop=False)]
    result = inspect_pools(edges,['a','b'],['a','b'])
    assert result['ok']
    timeline = plan(edges,result,'A','A',20,42)
    assert timeline['speech_end'] - timeline['speech_start'] == 960000
    assert timeline['end_pts'] >= timeline['speech_end']
    for left,right in zip(timeline['segments'],timeline['segments'][1:]): assert left['end']==right['start']
    assert all(.9 <= s['speed'] <= 1.1 for s in timeline['segments'])
    assert plan(edges,result,'A','A',20,42)==timeline
    result=inspect_pools([edge('a'),edge('b','B','B')],['a'],['b'])
    assert not result['ok'] and '双向转换' in ''.join(result['errors'])


def test_dead_end_and_three_seconds():
    edges=[edge(),edge('dead','A','B'),edge('long',duration=3.01)]
    result=inspect_pools(edges,['a','dead','long'],['a'])
    assert result['ok'] and result['idle']==['a', 'long']
    assert len(result['warnings'])==2
    assert inspect_pools([edge(duration=3)],['a'],['a'])['ok']


def test_unchecked_speech_assets_need_no_lip_preparation():
    assets = [edge(status='unchecked', confirmed=False, lip_ready=False, duration=10)]
    pools = inspect_pools(assets, ['a'], ['a'])
    assert pools['ok'] and pools['speaking'] == ['a']
    assert len(pools['warnings']) == 2
    assert plan(assets, pools, 'A', 'A', 12, 42)['speech_end'] == 12 * 48000
    assets[0]['allow_speech'] = False
    assert not inspect_pools(assets, ['a'], ['a'])['ok']


def test_real_asset_check_is_advisory_without_manual_preparation(client):
    seed(client)
    client.service.simulation = False
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'a')
        row.data = {**row.data, 'duration': 10, 'lip_ready': False, 'confirmed': False}
    checked = client.post('/api/assets/a/check').json()
    assert checked['status'] == 'available' and checked['enabled']
    assert not checked['lip_ready'] and len(checked['warnings']) == 3
    assert any('识别失败' in warning for warning in checked['warnings'])
    options = client.get('/api/pool-options').json()
    assert options[0]['id'] == 'a' and options[0]['allow_speech']
    result = client.post('/api/sessions/start', headers={'Idempotency-Key': 'unchecked'})
    assert result.status_code == 200 and result.json()['warnings']
    assert client.post('/api/sessions/pause').status_code == 200
    assert client.post('/api/sessions/resume').status_code == 200


def test_source_mapping_and_exact():
    edges=[edge(),edge('b',purpose='interaction',frame_count=100,trim_start=1)]
    p=plan(edges,{'speaking':['a']},'A','A',1,3,asset_id='b')
    assert p['segments'][0]['asset_id']=='b'
    assert p['segments'][0]['source_indices'][0]==25
    assert p['end_pts']>p['speech_end']


def test_internal_loop_only_uses_confirmed_interval():
    confirmed=edge(duration=2,frame_count=50,advanced_confirmed=True,loop_start=.4,loop_end=1.2)
    p=plan([confirmed],{'speaking':['a']},'A','A',5,5)
    lip=[s for s in p['segments'] if s['mode']=='lip']
    assert len(lip)==1
    assert all(10<=i<=29 for i in lip[0]['source_indices'])
    assert lip[0]['source_indices'][0]==10 and lip[0]['source_indices'][20]==10
    assert p['end_pts']>=p['speech_end']
    unconfirmed=edge(duration=2,frame_count=50,loop_start=.4,loop_end=1.2)
    repeated=plan([unconfirmed],{'speaking':['a']},'A','A',5,5)
    assert len([s for s in repeated['segments'] if s['mode']=='lip'])>1
    assert all(0<=i<=49 for i in repeated['segments'][0]['source_indices'])


def test_short_speech_uses_only_marked_safe_end():
    marked=edge(duration=4,frame_count=100,advanced_confirmed=True,safe_ends=[1.5,3])
    p=plan([marked],{'speaking':['a']},'A','A',1,5)
    assert p['end_pts']==72000
    assert p['segments'][-1]['source_indices'][0]==0
    assert p['segments'][-1]['source_indices'][-1]==37
    plain=edge(duration=4,frame_count=100)
    assert plan([plain],{'speaking':['a']},'A','A',1,5)['end_pts']==192000
    unconfirmed=edge(duration=4,frame_count=100,safe_ends=[1.5])
    assert plan([unconfirmed],{'speaking':['a']},'A','A',1,5)['end_pts']==192000


def test_generic_speaking_stays_inside_configured_pool():
    pooled=edge('pool','A','A',emotions=['平静'])
    one_shot=edge('one','A','A',purpose='interaction',emotions=['开心'],allow_self_loop=False)
    p=plan([pooled,one_shot],{'speaking':['pool']},'A','A',4,5,category='普通说话',emotion='开心')
    assert all(s['asset_id']=='pool' for s in p['segments'] if s['mode']=='lip')
    assert one_shot['id'] not in [s['asset_id'] for s in p['segments']]


def test_explicit_category_can_use_unpooled_interaction_once():
    pooled=edge('pool','A','A')
    wave=edge('wave','A','A',purpose='interaction',category='挥手',allow_self_loop=False)
    p=plan([pooled,wave],{'speaking':['pool']},'A','A',2,5,category='挥手')
    assert p['segments'][0]['asset_id']=='wave'
    p=plan([pooled,wave],{'speaking':['pool']},'A','A',6,5,category='挥手')
    assert p['segments'][0]['asset_id']=='wave'
    assert any(s['asset_id']=='pool' for s in p['segments'][1:])


def test_emotion_prefers_matching_asset_in_pool():
    calm=edge('calm','A','A',emotions=['平静'])
    happy=edge('happy','A','A',emotions=['开心'])
    p=plan([calm,happy],{'speaking':['calm','happy']},'A','A',2,5,emotion='开心')
    assert p['segments'][0]['asset_id']=='happy'


def test_same_intent_prefers_fewer_bridge_segments():
    direct=edge('direct','A','A')
    indirect=edge('indirect','B','B')
    there=edge('there','A','B',purpose='transition',allow_speech=False)
    back=edge('back','B','A',purpose='transition',allow_speech=False)
    p=plan([direct,indirect,there,back],{'speaking':['direct','indirect']},'A','A',2,5)
    assert p['segments'][0]['asset_id']=='direct'


def test_invalid_exact_asset_and_recent_window_are_reported():
    assets=[edge('a'),edge('b')]
    p=plan(assets,{'speaking':['a','b']},'A','A',2,5,asset_id='missing')
    assert any('指定素材无效' in item for item in p['degraded'])
    p=plan(assets,{'speaking':['a','b']},'A','A',2,5,recent=('a','b','a'))
    assert p['segments'][0]['asset_id']=='b'
    p=plan([edge('a')],{'speaking':['a']},'A','A',2,5,recent=('a','a','a'))
    assert p['choices'][0]['repeat_reason']


def test_cumulative_usage_prefers_less_used_asset():
    p=plan([edge('a'),edge('b')],{'speaking':['a','b']},'A','A',2,5,usage=(('a',5),('b',0)))
    assert p['segments'][0]['asset_id']=='b'


def test_task_freezes_small_action_catalog_from_speaking_pool_and_interactions(client):
    started(client);send(client);task=ready_task(client)
    actions=task['snapshot']['actions']
    from backend.video_groups import singleton_id
    assert actions and actions[0]['id']==singleton_id('a')
    assert {'id','category','emotions','purpose'} <= set(actions[0])


def test_deepseek_receives_small_action_catalog(monkeypatch):
    import json
    import httpx
    from backend.adapters import DeepSeek
    payloads=[]
    def handle(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop',
            'message':{'content':'{"decision":"skip","reason":"test","segments":[]}'}}]})
    original=httpx.Client
    monkeypatch.setattr(httpx,'Client',lambda *a,**k: original(*a,transport=httpx.MockTransport(handle),**k))
    result=DeepSeek('http://test','deepseek-flash','key').decide('你好',{'persona':'p','memory_rounds':0,
        'actions':[{'id':'a','category':'普通说话','emotions':['平静'],'purpose':'idle'}]},[])
    assert result['decision']=='skip'
    assert json.loads(payloads[0]['messages'][1]['content'])['actions'][0]['id']=='a'


def test_store_limits_and_traversal(tmp_path):
    s=LocalStore(tmp_path)
    obj=s.put(io.BytesIO(b'abc'),3)
    with s.get(obj['key']) as opened:
        assert opened.read()==b'abc'
        assert s.put(io.BytesIO(b'abc'),3)==obj
    with pytest.raises(ValueError):s.path('../secret')
    with pytest.raises(ValueError):s.put(io.BytesIO(b'abcd'),3)
    assert not list(tmp_path.glob('.pending-*'))


def test_protocol_ring_and_clock():
    ring=SharedRing(1,16)
    try:
        descriptor=ring.publish(b'hello')
        with pytest.raises(TimeoutError):ring.publish(b'world',timeout=.01)
        assert ring.read(descriptor)==b'hello'
        assert ring.release(descriptor)
        assert not ring.release(descriptor)
        newer=ring.publish(b'new')
        with pytest.raises(ValueError):ring.read(descriptor)
        assert not ring.release(descriptor)
        assert ring.read(newer)==b'new'
        ring.abort()
        with pytest.raises(InterruptedError):ring.publish(b'x')
    finally:ring.close()
    c=ConsumptionClock()
    assert c.update(submitted=9600,queued=4800)['played_pts']==4800
    assert c.update(consumed=5000)['played_pts']==5000
    with pytest.raises(ValueError):c.update(submitted=10000)
    with pytest.raises(ValueError):c.update(consumed=4000)


def test_control_encoding_partial_and_invalid():
    a,b=socket.socketpair()
    try:
        msg={'message_id':'1','type':'OFFER','epoch':'new','payload':{}}
        a.sendall(encode(msg))
        assert receive(b)==msg
        a.sendall(struct.pack('<I',0))
        with pytest.raises(ValueError):receive(b)
    finally:a.close();b.close()


def test_empty_install_and_security(client):
    assert not client.get('/api/sessions/check').json()['ok']
    check = client.get('/api/sessions/check').json()
    assert check['can_start'] and check['warnings'] and check['errors'] == []
    start = client.post('/api/sessions/start',headers={'Idempotency-Key':'x'})
    assert start.status_code == 200 and start.json()['warnings']
    assert client.post('/api/messages',json={'text':'x'},headers={'x-control-token':''}).status_code==403
    assert client.get('/api/avatar',headers={'Origin':'https://evil.example'}).status_code==403
    assert client.get('/api/avatar',headers={'Host':'evil.example'}).status_code==403


@pytest.mark.parametrize('occupied,reason', [('test_active', '请先退出编排测试'),
                                           ('preview_active', '请先结束音色试听')])
def test_start_check_reports_the_same_blocker_as_start(client, occupied, reason):
    seed(client)
    setattr(client.service, occupied, True)
    try:
        check = client.get('/api/sessions/check').json()
        assert not check['can_start'] and check['errors'] == [reason]
        result = client.post('/api/sessions/start', headers={'Idempotency-Key': 'blocked-check'})
        assert result.status_code == 409 and reason in result.text
    finally:
        setattr(client.service, occupied, False)
    assert client.get('/api/sessions/check').json()['can_start']


def test_start_check_reports_existing_session(client):
    started(client)
    check = client.get('/api/sessions/check').json()
    assert not check['can_start'] and any('已有活动会话' in e for e in check['errors'])
    assert client.post('/api/sessions/start', headers={'Idempotency-Key': 'second'}).status_code == 409


def test_multiple_avatars_isolate_data_and_freeze_session(client):
    seed(client)
    default = client.get('/api/avatars').json()[0]
    assert client.get('/api/assets').json()['total'] == 1
    second = client.post('/api/avatars', json={'name': '数字人二'}).json()
    assert second['id'] != default['id']
    assert client.post('/api/avatars', json={'name': '数字人二'}).status_code == 409
    assert client.get(f"/api/assets?avatar_id={second['id']}").json()['total'] == 0
    second_poses = client.get(f"/api/pose-states?avatar_id={second['id']}").json()
    assert second_poses and second_poses[0]['avatar_id'] == second['id']
    session = client.post('/api/sessions/start', json={'avatar_id': second['id']},
                          headers={'Idempotency-Key': 'multi'}).json()
    assert session['avatar_id'] == second['id'] and session['avatar_name'] == '数字人二'
    assert client.get('/api/sessions/current').json()['avatar']['id'] == second['id']
    values = {k: client.get(f"/api/avatar?avatar_id={second['id']}").json()[k]
              for k in ('name', 'persona', 'voice', 'voice_mode', 'voice_params', 'voice_service_version',
                        'idle_pool', 'speaking_pool', 'memory_rounds', 'overlay')}
    values['name'] = '开播后改名'
    assert client.put(f"/api/avatar?avatar_id={second['id']}", json=values).status_code == 409
    assert client.delete(f"/api/avatars/{second['id']}").status_code == 409
    assert client.post('/api/sessions/end').json()['status'] == 'ended'
    assert client.delete(f"/api/avatars/{second['id']}").status_code == 200
    assert [a['id'] for a in client.get('/api/avatars').json()] == [default['id']]
    assert client.delete(f"/api/avatars/{default['id']}").status_code == 409


@pytest.mark.parametrize('text',['', '   ', 'a'*501])
def test_message_validation(client,text):
    started(client)
    assert send(client,text).status_code==422


def test_idempotency_snapshot_next_pause_and_end(client):
    session=started(client)
    assert client.post('/api/sessions/start',headers={'Idempotency-Key':'start1'}).json()['id']==session['id']
    a=send(client).json()
    assert send(client).json()['id']==a['id']
    task=ready_task(client)
    client.service.tick()
    assert client.service.status()['current']['id']==task['id']
    assert not client.service.status()['overlay']
    assert ack(client,session,task,1).status_code==200
    assert client.service.status()['overlay']=='你好'
    avatar=client.get('/api/avatar').json()
    values={k:avatar[k] for k in ('name','persona','voice','voice_service_version','idle_pool','speaking_pool','memory_rounds','overlay')}
    values['persona']='新人设'
    assert client.put('/api/avatar',json=values).status_code==200
    send(client,'B','b')
    next_task=ready_task(client)
    send(client,'C','c')
    assert client.service.status()['next']['id']==next_task['id']
    assert next_task['snapshot']['persona']=='新人设'
    assert task['snapshot']['persona']=='简短陪聊'
    assert client.post('/api/sessions/pause').json()['status']=='pausing'
    assert send(client,'D','d').status_code==409
    ack(client,session,task,task['plan']['end_pts'])
    client.service.tick()
    assert client.service.status()['current']['id']==next_task['id']
    ack(client,session,next_task,next_task['plan']['end_pts'])
    client.service.tick()
    assert client.service.status()['session']['status']=='paused'
    assert client.post('/api/sessions/end').json()['status']=='ended'


def test_expiry_oldest_first_and_freeze(client):
    started(client)
    first=send(client,'old','old').json()
    last=send(client,'new','new').json()
    task=ready_task(client)
    assert task['message_id']==first['id']
    with client.service.db.transaction() as db:
        old=db.get(Entity,first['id']);old.data={**old.data, 'received_at':old.data['received_at']-61}
        waiting=db.get(Entity,last['id']);waiting.data={**waiting.data, 'received_at':waiting.data['received_at']-61}
    client.service.tick()
    with client.service.db.transaction() as db:
        assert db.get(Entity,first['id']).status!='expired'
        assert db.get(Entity,last['id']).status=='expired'


def test_end_without_playing_cancels_ready(client):
    started(client);send(client);task=ready_task(client)
    assert client.post('/api/sessions/end').json()['status']=='ended'
    with client.service.db.transaction() as db:assert db.get(Entity,task['id']).status=='cancelled'


def test_old_epoch_ack_and_stall(client):
    session=started(client);send(client);task=ready_task(client);client.service.tick()
    assert ack(client,{**session,'epoch':'old'},task,1).status_code==409
    client.service.heartbeat-=3
    client.service.tick()
    status=client.service.status()
    assert status['session']['status']=='faulted' and not status['overlay']
    assert not status['session']['memory']


def test_immutable_assets_and_service(client):
    started(client)
    assert client.post('/api/assets/a/enabled',json={'enabled':False}).status_code==409
    assert client.post('/api/pose-states',json={'name':'x'}).status_code==409
    assert client.post('/api/model-services/tts/check').status_code==409
    assert client.delete('/api/assets/a').status_code==409


def test_reference_invalidation_and_remove_protection(client):
    seed(client)
    assert client.delete('/api/assets/a').status_code==409
    assert client.delete('/api/pose-states/A').status_code==409
    from PIL import Image
    stream=io.BytesIO();Image.new('RGB',(10,10)).save(stream,'PNG')
    assert client.post('/api/pose-states/A/reference',files={'file':('ref.png',stream.getvalue(),'image/png')}).status_code==200
    with client.service.db.transaction() as db:
        a=db.get(Entity,'a');assert not a.data['confirmed'] and not a.data['lip_ready'] and not a.data['enabled']


def test_pose_description_can_be_updated(client):
    seed(client)
    response = client.put('/api/pose-states/A', json={'name': '自然正面', 'description': '正面坐姿，双手放在桌上'})
    assert response.status_code == 200, response.text
    pose = next(p for p in client.get('/api/pose-states?avatar_id=avatar').json() if p['id'] == 'A')
    assert pose['name'] == '自然正面' and pose['description'] == '正面坐姿，双手放在桌上'
    created = client.post('/api/pose-states', json={'name': '手在桌上', 'avatar_id': 'avatar'}).json()
    duplicate = client.put('/api/pose-states/' + created['id'], json={'name': '自然正面', 'description': ''})
    assert duplicate.status_code == 409


def test_restart_cancels_not_replays(client):
    started(client);send(client);task=ready_task(client)
    client.service.initialize()
    assert not client.service.status()['session']
    with client.service.db.transaction() as db:assert db.get(Entity,task['id']).status=='failed'


def test_diagnostics_excludes_text_and_key(client):
    started(client);send(client,'隐私原文');ready_task(client)
    result=client.get('/api/diagnostics')
    assert '隐私原文' not in result.text and 'persona' not in result.text and 'key_ref' not in result.text


def test_invalid_model_results():
    for value in ({'decision':'reply','segments':[]},{'decision':'skip','segments':[{}]}, {'decision':'oops'}):
        with pytest.raises(ValueError):validate_decision(value)


def test_real_mp4_import_crop_check_and_retry(client,tmp_path):
    import subprocess
    from backend.media import ffmpeg
    video=tmp_path/'sample.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=blue:s=128x96:r=25:d=4',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
    batch=client.post('/api/import-batches',json={'purpose':'idle'}).json()
    good=client.post(f"/api/import-batches/{batch['id']}/items/good",files={'file':('idle.mp4',video.read_bytes(),'video/mp4')}).json()
    bad=client.post(f"/api/import-batches/{batch['id']}/items/bad",files={'file':('bad.mp4',b'invalid','video/mp4')}).json()
    assert good['status']=='incomplete' and bad['status']=='failed'
    retry=client.post(f"/api/import-batches/{batch['id']}/items/bad",files={'file':('ok.mp4',video.read_bytes(),'video/mp4')}).json()
    assert retry['id']=='bad' and retry['status']=='incomplete'
    good=wait_media(client,'good');retry=wait_media(client,'bad')
    from PIL import Image
    buffer=io.BytesIO();Image.new('RGB',(320,240),'blue').save(buffer,'PNG');png=buffer.getvalue()
    uploaded=client.post('/api/assets/good/endpoints/start',files={'file':('head.png',png,'image/png')}).json()
    assert uploaded['head']
    pose=client.post('/api/pose-states',json={'name':'参考姿态','asset_id':'good','side':'start'}).json()
    assert pose['reference']
    values={k:good[k] for k in ('name','purpose','category','emotions','description','start','end','confirmed','allow_speech',
                               'allow_self_loop','natural_loop_confirmed','trim_start','trim_end','speed_min','speed_max')}
    values.update(start=pose['id'],end=pose['id'],confirmed=True)
    assert client.put('/api/assets/good',json=values).status_code==200
    checked=client.post('/api/assets/good/check').json()
    assert checked['status']=='available' and any('3秒' in w for w in checked['warnings'])
    values['trim_end']=2
    cropped=client.put('/api/assets/good',json=values).json()
    assert not cropped['confirmed'] and cropped['duration']==2
    assert client.put('/api/assets/good',json=values).json()['confirmed']
    assert client.post('/api/assets/good/check').json()['lip_ready']
    assert client.post('/api/assets/good/enabled',json={'enabled':True}).status_code==200
    assert client.get('/api/objects/'+uploaded['head']['checksum']).headers['content-type']=='image/png'


def test_import_normalizes_container_and_frame_rate(client,tmp_path):
    import subprocess
    import av
    from backend.media import ffmpeg
    batch=client.post('/api/import-batches',json={'purpose':'interaction'}).json()
    for item,filename,rate in (('odd23','odd23.mp4','23'),('odd24','odd24.mov','24')):
        video=tmp_path/filename
        subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i',f'color=c=blue:s=128x96:r={rate}:d=2',
                        '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
        result=client.post(f"/api/import-batches/{batch['id']}/items/{item}",
                           files={'file':(filename,video.read_bytes(),'application/octet-stream')}).json()
        assert result['media_state']=='queued'
        result=wait_media(client,item)
        assert result['status']=='incomplete', result.get('error')
        assert result['fps']==25 and result['source_fps']==float(rate)
        assert result['object'] and result['proxy']
        assert result['frame_count']==50 and result['source_frame_count']==int(rate)*2
        with av.open(str(client.service.store.path(result['proxy']['key']))) as source:
            assert float(source.streams.video[0].average_rate)==25
            assert sum(1 for _ in source.decode(video=0))==50


def test_auto_candidates_and_initial_idle(client):
    seed(client)
    service=client.service
    with service.db.transaction() as db:
        obj=service.store.put(io.BytesIO(b'test'),100)
        for asset in (edge('b',start='A',end='B'),edge('c',start='B',end='A'),
                      edge('t',start='B',end='A',purpose='transition',allow_speech=False),
                      edge('i',start='A',end='A',purpose='interaction')):
            service.db.add(db,'asset',{**asset,'object':obj},'available',id=asset['id'])
    avatar=client.get('/api/avatar').json()
    values={k:avatar[k] for k in ('name','persona','voice','voice_service_version','idle_pool',
                                  'speaking_pool','initial_idle','memory_rounds','overlay')}
    values['initial_idle']='i'
    assert client.put('/api/avatar',json=values).status_code==409
    values['initial_idle']='c'; values['idle_pool']=['fake']; values['speaking_pool']=[]
    saved=client.put('/api/avatar',json=values)
    assert saved.status_code==200, saved.text
    saved=saved.json()
    assert set(saved['idle_pool'])=={'a','b','c','t'}
    assert set(saved['speaking_pool'])=={'a','b','c','i'}
    options=client.get('/api/pool-options').json()
    assert {a['id'] for a in options if a.get('purpose') in ('idle','transition')}=={'a','b','c','t'}
    session=client.post('/api/sessions/start',headers={'Idempotency-Key':'initial-idle'}).json()
    assert session['entry']=='B' and session['initial_idle']=='c'
    assert client.get('/api/sessions/current').json()['initial_idle']=='c'


def test_upload_batch_assigns_asset_to_selected_avatar(client,tmp_path):
    import subprocess
    from backend.media import ffmpeg
    second=client.post('/api/avatars',json={'name':'数字人二'}).json()
    video=tmp_path/'assigned.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=green:s=64x48:r=25:d=1',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
    batch=client.post('/api/import-batches',json={'purpose':'interaction','avatar_id':second['id']}).json()
    # 模拟前端“仅补充未修改字段”：更新批次默认值不能丢掉 avatar_id。
    updated=client.put(f"/api/import-batches/{batch['id']}",
                       json={'defaults':{'purpose':'interaction','category':'普通说话'}})
    assert updated.status_code==200 and updated.json()['avatar_id']==second['id']
    imported=client.post(f"/api/import-batches/{batch['id']}/items/assigned",
                         files={'file':('归属于第二人.mp4',video.read_bytes(),'video/mp4')}).json()
    assert imported['id']=='assigned'
    wait_media(client,'assigned',avatar_id=second['id'])
    second_items=client.get(f"/api/assets?avatar_id={second['id']}").json()['items']
    assert [a['id'] for a in second_items]==['assigned']
    assert client.get('/api/assets?avatar_id=avatar').json()['total']==0


def test_chinese_asset_name_uses_ascii_code(client,tmp_path):
    import subprocess
    from backend.media import ffmpeg
    video=tmp_path/'素材.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=blue:s=64x48:r=25:d=1',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
    batch=client.post('/api/import-batches',json={'purpose':'idle'}).json()
    imported=client.post(f"/api/import-batches/{batch['id']}/items/cn",
                         files={'file':('中文测试素材.mp4',video.read_bytes(),'video/mp4')}).json()
    assert imported['name']=='中文测试素材' and imported['filename']=='中文测试素材.mp4'
    assert imported['code'].startswith('VID-') and imported['code'].isascii()
    assert client.post(f"/api/import-batches/{batch['id']}/items/中文编号",
                       files={'file':('x.mp4',video.read_bytes(),'video/mp4')}).status_code==409
    item=wait_media(client,'cn')
    values={k:item[k] for k in ('name','purpose','category','emotions','description','start','end','confirmed',
                                'allow_speech','allow_self_loop','natural_loop_confirmed','trim_start','trim_end',
                                'speed_min','speed_max')}
    values['name']='中文改名'
    renamed=client.put('/api/assets/cn',json=values).json()
    assert renamed['name']=='中文改名' and renamed['code']==item['code']
    listed=client.get('/api/assets?q=中文').json()['items']
    assert listed[0]['name']=='中文改名' and listed[0]['code'].isascii()


def test_media_pipeline_transcodes_and_caches_before_ready(client,tmp_path,monkeypatch):
    import subprocess
    import backend.service as service_module
    from backend.media import ffmpeg
    video=tmp_path/'pipe24.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=blue:s=64x48:r=24:d=1',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
    with video.open('rb') as handle:
        obj=client.service.store.put(handle,1024**2)
    with client.service.db.transaction() as db:
        client.service.db.add(db,'asset',{**edge(object=obj,duration=1,frame_count=24,fps=24,trim_start=0),
                           'media_state':'queued','lip_cache_state':'pending'},'incomplete',id='pipe24')
    calls=[]
    class Lips:
        def __init__(self,*args,**kwargs): pass
        def prepare_avatar(self,path):
            calls.append(str(path))
            return {'ok':True,'key':'cache-key','cached':False,'seconds':1.2,
                    'frames':25,'latents':25,'fps':25}
    monkeypatch.setattr(service_module,'LocalLipSync',Lips)
    client.service.simulation=False
    with client.service.db.transaction() as db:
        lip=db.get(Entity,'lip_sync')
        lip.data={**lip.data,'provider':'musetalk','endpoint':'http://test'}
    client.service.process_media('pipe24')
    eventually(lambda: not client.service.gpu_busy())  # 口型缓存由GPU线程异步完成后发布。
    with client.service.db.transaction() as db:
        row=db.get(Entity,'pipe24')
        assert row.data['media_state']=='ready' and row.data['lip_cache_state']=='ready', row.data.get('lip_cache_error')
        assert row.data['lip_cache_key']=='cache-key' and row.data['fps']==25
        assert row.data['proxy'] and row.data['source_fps']==24
    assert calls


def test_resolution_presets_reuse_variants_and_keep_original(client,tmp_path):
    import subprocess
    from backend.media import ffmpeg
    video=tmp_path/'portrait.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=blue:s=720x1280:r=25:d=1',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=60)
    batch=client.post('/api/import-batches',json={'purpose':'idle'}).json()
    imported=client.post(f"/api/import-batches/{batch['id']}/items/res",
                         files={'file':('portrait.mp4',video.read_bytes(),'video/mp4')}).json()
    assert imported['resolution']=='1080p' and imported['source_width']==720 and imported['source_height']==1280
    current=wait_media(client,'res')
    assert (current['width'],current['height'])==(608,1080)
    checksum_1080=current['proxy']['checksum']
    assert client.post('/api/assets/res/enabled',json={'enabled':True}).status_code==200

    options=client.get('/api/avatars/avatar/resolutions').json()
    custom=[item for item in options['custom'] if item['value']=='custom:720x1280']
    assert custom and custom[0]['count']==1
    assert client.post('/api/avatars/avatar/resolution',json={'resolution':'custom:100x100'}).status_code==409

    custom_switch=client.post('/api/avatars/avatar/resolution',json={'resolution':'custom:720x1280'})
    assert custom_switch.status_code==200 and custom_switch.json()['queued']==1
    current=wait_media(client,'res')
    assert current['resolution']=='custom:720x1280' and (current['width'],current['height'])==(720,1280)
    assert current['enabled'] is True

    switched=client.post('/api/avatars/avatar/resolution',json={'resolution':'original'})
    assert switched.status_code==200 and switched.json()['queued']==1
    assert client.get('/api/avatar').json()['render_resolution']=='original'
    current=wait_media(client,'res')
    assert current['resolution']=='original' and (current['width'],current['height'])==(720,1280)
    assert current['enabled'] is True
    assert set(current['variant_states'])=={'1080p','original','custom:720x1280'}

    reused=client.post('/api/avatars/avatar/resolution',json={'resolution':'1080p'}).json()
    assert reused['queued']==0
    restored=wait_media(client,'res')
    assert restored['resolution']=='1080p' and (restored['width'],restored['height'])==(608,1080)
    assert restored['proxy']['checksum']==checksum_1080


def test_advanced_loop_and_safe_end_require_confirmation(client,tmp_path):
    import subprocess
    from backend.media import ffmpeg
    video=tmp_path/'advanced.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=blue:s=128x96:r=25:d=4',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
    batch=client.post('/api/import-batches',json={'purpose':'interaction'}).json()
    item=client.post(f"/api/import-batches/{batch['id']}/items/advanced",
                     files={'file':('advanced.mp4',video.read_bytes(),'video/mp4')}).json()
    item=wait_media(client,'advanced')
    values={'name':item['name'],'purpose':'interaction','category':'普通说话','emotions':['平静'],
            'description':'','start':'A','end':'A','confirmed':True,'loop_start':.4,'loop_end':1.2,
            'safe_ends':[2.0],'advanced_confirmed':False}
    assert client.put('/api/assets/advanced',json=values).status_code==409
    values['advanced_confirmed']=True
    saved=client.put('/api/assets/advanced',json=values).json()
    assert (saved['loop_start'],saved['loop_end'],saved['safe_ends'])==(.4,1.2,[2.0])
    values['loop_end']=5
    assert client.put('/api/assets/advanced',json=values).status_code==409
    values.update(loop_end=1.2,trim_start=1,trim_end=3)
    cropped=client.put('/api/assets/advanced',json=values).json()
    assert cropped['loop_start']==0 and cropped['loop_end'] is None and cropped['safe_ends']==[]
    assert not cropped['advanced_confirmed'] and not cropped['confirmed']


def test_model_change_reselect_and_secret_mask(client):
    seed(client)
    result=client.put('/api/model-services/tts',json={'provider':'mock','api_key':'private-test-secret'})
    assert result.status_code==200 and result.json()['has_key']
    assert 'private-test-secret' not in client.get('/api/model-services').text
    assert not client.get('/api/sessions/check').json()['ok']
    assert client.post('/api/model-services/tts/check').status_code==200
    avatar=client.get('/api/avatar').json()
    data={k:avatar[k] for k in ('name','persona','voice','voice_service_version','idle_pool','speaking_pool','memory_rounds','overlay')}
    assert client.put('/api/avatar',json=data).status_code==409
    data['voice_service_version']=result.json()['version']
    assert client.put('/api/avatar',json=data).status_code==200


def test_end_timeout_and_late_result(client):
    session=started(client);send(client);task=ready_task(client);client.service.tick()
    assert client.post('/api/sessions/end').json()['status']=='ending'
    with client.service.db.transaction() as db:
        s=db.get(Entity,session['id']);s.data={**s.data,'end_deadline':time.monotonic()-1}
    client.service.tick()
    assert not client.service.status()['session']
    with client.service.db.transaction() as db:
        assert db.get(Entity,task['id']).status=='failed'
    assert ack(client,session,task,task['plan']['end_pts']).status_code==409


def test_choreography_isolation_and_independent_generation(client):
    seed(client)
    assert client.post('/api/choreography-tests/enter').status_code==200
    assert client.post('/api/sessions/start',headers={'Idempotency-Key':'test'}).status_code==409
    assert client.post('/api/choreography-tests',json={'start':'A','end':'A','duration':10,'seed':7}).status_code==200
    assert not client.get('/api/records?kind=task').json()['items']
    assert client.delete('/api/choreography-tests').status_code==200
    from backend.generation import PerformanceEngine,PerformanceRequest
    engine=PerformanceEngine(client.service.mock,client.service.store)
    request=PerformanceRequest('standalone',1,'模拟音色',[{'id':1,'text':'独立生成验证','emotion':'平静','action':{}}],'A','A',7)
    with client.service.db.transaction() as db:
        result=engine.generate(request,client.service.assets(db),client.service.check_library(db))
    assert result['simulation'] and result['sample_count']>0
    assert not client.get('/api/records?kind=session').json()['items']


def child_ring(ring,queue):
    d=ring.publish(b'cross-process',timeout=2)
    queue.put(d)
    ring.memory.close()


def test_cross_process_shared_memory():
    context=multiprocessing.get_context('spawn')
    ring=SharedRing(2,64)
    q=context.Queue()
    process=context.Process(target=child_ring,args=(ring,q))
    try:
        process.start()
        descriptor=q.get(timeout=10)
        assert ring.read(descriptor)==b'cross-process'
        assert ring.release(descriptor)
        process.join(timeout=10)
        assert process.exitcode==0
    finally:
        if process.is_alive():process.terminate();process.join()
        q.close();ring.close()


def test_diagnostic_redaction_and_rotation(tmp_path):
    from backend.diagnostics import Diagnostics
    config=load(development=True)['logging'];config.update(rotate_mb=.001,file_total_limit_mb=.01)
    log=Diagnostics(tmp_path,config)
    for i in range(100):log.emit('test',event_seq=i,api_key='secret',text='private-content')
    log.queue.join();log.close()
    assert len(list(tmp_path.glob('control.jsonl*')))>1
    assert all('secret' not in p.read_text('utf-8') and 'private-content' not in p.read_text('utf-8') for p in tmp_path.glob('*.jsonl*'))


def test_batch_defaults_preserve_overrides(client):
    batch=client.post('/api/import-batches',json={'purpose':'interaction'}).json()
    service=client.service
    with service.db.transaction() as db:
        service.db.add(db,'asset',{**edge('x'),'name':'逐项名称','category':'欢迎','overrides':['category'],
                                  'lip_ready':False,'confirmed':False},'incomplete',batch['id'],id='x')
    result=client.put('/api/import-batches/'+batch['id'],json={'defaults':{'purpose':'transition','category':'点头'},'auto_enable':True})
    assert result.status_code==200
    with service.db.transaction() as db:
        row=db.get(Entity,'x');assert row.data['category']=='欢迎' and not row.data['allow_speech']
        assert db.get(Entity,batch['id']).data['auto_enable']
    result=client.put('/api/import-batches/'+batch['id'],json={'defaults':{'category':'点头'},'overwrite':True})
    assert result.status_code==200
    with service.db.transaction() as db:
        row=db.get(Entity,'x');assert row.data['category']=='点头' and 'category' not in row.data['overrides']


def test_voice_design_roll_and_preview(client):
    catalog=client.get('/api/voices').json()
    assert catalog['modes']==['preset','design']
    assert set(catalog['design']['parameters'])=={'voice','gender','age','language','instruct','seed','temperature','top_k','top_p'}
    first=client.post('/api/voices/roll',json={'seed':7}).json()
    again=client.post('/api/voices/roll',json={'seed':7}).json()
    assert first==again and first['seed']==7 and first['mode']=='design'
    assert {'voice','gender','age','instruct','seed'} <= set(first['params'])
    preview=client.post('/api/voices/preview',json={'text':'你好','params':first['params']})
    assert preview.status_code==200 and preview.headers['content-type'].startswith('audio/wav')


def test_voice_preview_isolated_and_limited(client):
    seed(client)
    response=client.post('/api/voice-preview',json={'text':'你好','voice':'模拟音色','emotion':'开心'})
    assert response.status_code==200 and response.content[:4]==b'RIFF'
    assert not client.get('/api/records?kind=task').json()['items']
    assert client.post('/api/voice-preview',json={'text':'x'*201,'voice':'模拟音色'}).status_code==422
    session=client.post('/api/sessions/start',headers={'Idempotency-Key':'start'}).json()
    assert client.post('/api/voice-preview',json={'text':'你好','voice':'模拟音色'}).status_code==409


def test_single_clip_loop_permission():
    assert not inspect_pools([edge(allow_self_loop=False)],['a'],['a'])['ok']
    edges=[edge(allow_self_loop=False),edge('b',allow_self_loop=False)]
    pools=inspect_pools(edges,['a','b'],['a','b'])
    assert pools['ok']
    result=plan(edges,pools,'A','A',20,3)
    assert all(a['asset_id']!=b['asset_id'] for a,b in zip(result['segments'],result['segments'][1:]))


def test_full_diagnostic_requires_task(client):
    session=started(client);message=send(client,'需要明确选择的原文').json();task=ready_task(client)
    assert client.get('/api/diagnostics?full_content=true').status_code==409
    assert '需要明确选择的原文' not in client.get('/api/diagnostics?task_id='+task['id']).text
    result=client.get('/api/diagnostics?full_content=true&task_id='+task['id']).json()
    assert result['content']['text']=='需要明确选择的原文'
    detail=client.get('/api/messages/'+message['id']).json()
    assert detail['task']['id']==task['id'] and detail['events']


def test_spool_retry_and_replay(tmp_path):
    from backend.diagnostics import Diagnostics
    log=Diagnostics(tmp_path,load(development=True)['logging'])
    log.spool({'event_id':'one','event_type':'failed','time_utc':1})
    log.spool({'event_id':'two','event_type':'failed','time_utc':2})
    seen=set()
    def fail_after_first(value):
        if value['event_id']=='two':raise OSError('模拟数据库断开')
        seen.add(value['event_id'])
    with pytest.raises(OSError):log.replay(fail_after_first)
    assert (tmp_path/'critical-spool.jsonl').exists()
    assert log.replay(lambda value:seen.add(value['event_id']))==2
    assert seen=={'one','two'} and not (tmp_path/'critical-spool.jsonl').exists()
    log.close()


def test_retention_preserves_assets_and_active_session(client):
    from backend.maintenance import maintain
    old=started(client);client.post('/api/sessions/end')
    with client.service.db.transaction() as db:
        row=db.get(Entity,old['id']);row.data={**row.data,'ended_at':time.time()-100*86400}
        client.service.db.add(db,'message',{'text':'old'},'completed',old['id'],id='old-message')
    new=client.post('/api/sessions/start',headers={'Idempotency-Key':'new'}).json()
    result=maintain(client.service)
    assert result['sessions_removed']==1
    with client.service.db.transaction() as db:
        assert db.get(Entity,old['id']) is None and db.get(Entity,'old-message') is None
        assert db.get(Entity,'a') is not None and db.get(Entity,new['id']).status=='running'


def test_simulation_storage_isolated_and_maintenance_keeps_foreign_objects(client, tmp_path, monkeypatch):
    import os
    from backend import maintenance
    from backend.storage import LocalStore
    cfg = load(development=True)
    assert cfg['storage']['local_root'] == './data/simulation/objects'
    assert cfg['cache']['root'] == './data/simulation/cache'
    monkeypatch.setattr(maintenance, 'ROOT', tmp_path)
    store = LocalStore(tmp_path / 'data' / 'objects')
    client.service.store = store
    obj = store.put(io.BytesIO(b'object-referenced-by-another-database'), 100)
    old = time.time() - 3 * 86400
    os.utime(store.path(obj['key']), (old, old))
    maintenance.maintain(client.service)
    assert store.path(obj['key']).read_bytes() == b'object-referenced-by-another-database'


def test_logging_error_does_not_block_safe_end(client):
    started(client)
    client.app.state.runtime_error='模拟日志故障'
    assert send(client).status_code==503
    assert client.post('/api/sessions/end').json()['status']=='ended'


@pytest.mark.parametrize('duration',[1,3.7,20,59.9])
def test_each_clip_honors_its_own_speed_range(duration):
    edges=[edge('a','A','B',allow_self_loop=False,speed_min=1.05,speed_max=1.1),
           edge('b','B','A',allow_self_loop=False,speed_min=.9,speed_max=.95)]
    pools=inspect_pools(edges,['a','b'],['a','b'])
    result=plan(edges,pools,'A','A',duration,12)
    by_id={e['id']:e for e in edges}
    for segment in result['segments']:
        original=by_id[segment['asset_id']]
        assert original['speed_min']<=segment['speed']<=original['speed_max']
    assert result['end_pts']>=result['speech_end']


@pytest.mark.parametrize('body',[None,[],1,'message',{'message_id':1,'type':'OFFER','epoch':'e','payload':{}},
                                 {'message_id':'1','type':'OFFER','epoch':'e','payload':[]}])
def test_control_rejects_invalid_envelope_types(body):
    a,b=socket.socketpair()
    try:
        raw=json.dumps(body).encode()
        a.sendall(struct.pack('<I',len(raw))+raw)
        with pytest.raises(ValueError):receive(b)
    finally:a.close();b.close()


@pytest.mark.parametrize('size',[-1,0,3,100])
def test_forged_shared_memory_length_cannot_read_adjacent_slot(size):
    ring=SharedRing(2,8)
    try:
        first=ring.publish(b'ab');second=ring.publish(b'secret')
        forged=(*first[:3],size)
        with pytest.raises(ValueError):ring.read(forged)
        assert ring.read(first)==b'ab'
        ring.release(first)
        assert ring.read(second)==b'secret'
        ring.release(second)
    finally:ring.close()


@pytest.mark.parametrize('change',[{'id':[]},{'id':True},{'id':0},{'action':{'asset_id':['a']}},
                                   {'action':{'category':''}},{'emotion':[]},{'text':7},None])
def test_model_malformed_segment_is_a_normal_validation_error(change):
    segment={'id':1,'text':'你好','emotion':'平静','action':{'category':'普通说话'}}
    if change is None:segment=None
    else:segment.update(change)
    with pytest.raises(ValueError):validate_decision({'decision':'reply','segments':[segment]})


def test_skip_does_not_generate_audio_then_selects_next_candidate(client,monkeypatch):
    started(client)
    skipped=send(client,'/skip','skip').json()
    older=send(client,'较旧候选','older').json()
    generated=[]
    original=client.service.mock.speech
    monkeypatch.setattr(client.service.mock,'speech',lambda *args:(generated.append(args) or original(*args)))
    client.service.tick()
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        if client.get('/api/messages/'+skipped['id']).json()['message']['status']=='skipped':break
        time.sleep(.01)
    else:pytest.fail('skip未到终态')
    assert not generated and not client.service.status()['session']['memory']
    task=ready_task(client)
    assert task['message_id']==older['id'] and len(generated)==1


def test_live_media_first_chunk_uses_cold_start_timeout(client, monkeypatch):
    session=started(client);send(client);task=ready_task(client)
    with client.service.db.transaction() as db:
        row=db.get(Entity,task['id'])
        client.service.db.change(row,{**row.data,'streaming':True,'media_chunks':[
            {'index':0,'offset':0,'lip_job':'job0','segments':[],
             'plan':{'end_pts':1920,'speech_start':0,'speech_end':1920,'end':'A','segments':[]}},
            {'index':1,'offset':1920,'lip_job':'job1','segments':[],
             'plan':{'end_pts':1920,'speech_start':0,'speech_end':1920,'end':'A','segments':[]}}]})
        s=db.get(Entity,session['id']);client.service.db.change(s,{**s.data,'current':task['id']})
    timeouts=[]
    class Lip:
        def __init__(self,*args,**kwargs):pass
        def stream_bytes(self,job,timeout=30):
            timeouts.append((job,timeout));yield b'x'
    monkeypatch.setattr('backend.adapters.LocalLipSync',Lip)
    for index in (0,1):
        response=client.get(f'/api/live-media/{task["id"]}/{index}?epoch={session["epoch"]}')
        assert response.status_code==200
    assert timeouts==[('job0',client.service.config['timeouts']['model_cold_start_seconds']),
                      ('job1',client.service.config['timeouts']['model_first_chunk_seconds'])]


def test_candidates_capacity_excludes_accepted_task(client):
    session=started(client)
    send(client);task=ready_task(client)
    client.service.config['scheduler']['candidate_limit']=3
    ids=[send(client,f'候选{i}',f'capacity-{i}').json()['id'] for i in range(5)]
    with client.service.db.transaction() as db:
        assert [db.get(Entity,id).status for id in ids]==['evicted','evicted','candidate','candidate','candidate']
        assert db.get(Entity,task['id']).status=='ready'


def test_overlay_toggle_and_silent_tail_do_not_complete_early(client):
    session=started(client);send(client,'x'*90);task=ready_task(client);client.service.tick()
    assert ack(client,session,task,0).status_code==200
    assert client.service.status()['current']['status']=='ready'
    assert not client.service.status()['overlay']
    ack(client,session,task,1)
    assert client.service.status()['overlay']=='x'*80+'…'
    avatar=client.get('/api/avatar').json()
    data={k:avatar[k] for k in ('name','persona','voice','voice_service_version','idle_pool','speaking_pool','memory_rounds','overlay')}
    data['overlay']=False;assert client.put('/api/avatar',json=data).status_code==200
    assert not client.service.status()['overlay']
    data['overlay']=True;client.put('/api/avatar',json=data)
    assert client.service.status()['overlay']
    assert task['plan']['speech_end']<task['plan']['end_pts']
    ack(client,session,task,task['plan']['speech_end'])
    assert not client.service.status()['overlay']
    assert client.service.status()['current']['status']=='playing'
    assert not client.service.status()['session']['memory']
    ack(client,session,task,task['plan']['end_pts'])
    assert len(client.service.status()['session']['memory'])==1


def test_fault_ack_retains_latest_fully_consumed_segment(client,monkeypatch):
    session=started(client)
    segments=[{'id':i,'text':'完整句子','emotion':'平静','action':{'category':'普通说话'}} for i in (1,2)]
    monkeypatch.setattr(client.service.mock,'decide',lambda *args,**kwargs:{'decision':'reply','segments':segments})
    send(client);task=ready_task(client);client.service.tick()
    first_end=task['plan']['speech_start']+task['segments'][0]['sample_count']
    result=client.post('/api/playback/ack',json={'epoch':session['epoch'],'task_id':task['id'],
        'played_pts':first_end,'clock_quality':'simulation','fault':'模拟设备断开'})
    assert result.status_code==200
    status=client.service.status()
    assert status['session']['status']=='faulted' and not status['overlay']
    assert status['session']['memory']==[{'message':'你好','reply':['完整句子'],'complete':False}]
    detail=client.get('/api/messages/'+task['message_id']).json()['task']
    assert detail['played_pts']==first_end and detail['played_segments']==[1]


def test_late_generation_after_end_cannot_revive_new_session(client,monkeypatch):
    import threading
    session=started(client)
    entered,released,finished=threading.Event(),threading.Event(),threading.Event()
    original_speech=client.service.mock.speech
    original_prepare=client.service.prepare
    def blocked_speech(*args):
        entered.set()
        if not released.wait(5):raise TimeoutError('测试等待超时')
        return original_speech(*args)
    def observed_prepare(id):
        try:original_prepare(id)
        finally:finished.set()
    monkeypatch.setattr(client.service.mock,'speech',blocked_speech)
    monkeypatch.setattr(client.service,'prepare',observed_prepare)
    try:
        message=send(client).json();client.service.tick();assert entered.wait(5)
        assert client.post('/api/sessions/end').json()['status']=='ended'
        new=client.post('/api/sessions/start',headers={'Idempotency-Key':'new-after-cancel'}).json()
        assert new['epoch']!=session['epoch']
    finally:
        released.set();assert finished.wait(5)
    assert client.get('/api/messages/'+message['id']).json()['task']['status']=='cancelled'
    status=client.service.status()
    assert status['session']['id']==new['id'] and not status['current'] and not status['next']
    assert not status['session']['memory'] and not status['overlay']


def eventually(check,timeout=8):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=check()
        if value:return value
        time.sleep(.02)
    pytest.fail('等待异步状态超时')


def wait_media(client, asset_id, timeout=20, avatar_id=None):
    def check():
        url='/api/assets?q='+asset_id+'&page=1'+(('&avatar_id='+avatar_id) if avatar_id else '')
        items=client.get(url).json()['items']
        row=next((a for a in items if a['id']==asset_id), None)
        if not row:return None
        if row.get('media_state')=='failed':
            raise AssertionError(row.get('media_error') or row.get('error'))
        return row if row.get('media_state')=='ready' else None
    return eventually(check,timeout)


@pytest.mark.parametrize('client',[True],indirect=True)
def test_full_api_flow_from_real_mp4_to_background_scheduler(client,tmp_path):
    """从空安装走公开API；运行真实后台循环，软件消费确认不冒充设备播放。"""
    import subprocess
    import wave
    from backend.media import ffmpeg
    video=tmp_path/'full-flow.mp4'
    subprocess.run([ffmpeg(),'-v','error','-f','lavfi','-i','color=c=green:s=128x96:r=25:d=2',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(video)],check=True,timeout=30)
    batch=client.post('/api/import-batches',json={'purpose':'idle'}).json()
    imported=client.post(f"/api/import-batches/{batch['id']}/items/flow",files={'file':('flow.mp4',video.read_bytes(),'video/mp4')}).json()
    assert imported['status']=='incomplete' and not imported['enabled']
    imported=wait_media(client,'flow')
    from PIL import Image
    buffer=io.BytesIO();Image.new('RGB',(320,240),'green').save(buffer,'PNG');png=buffer.getvalue()
    assert client.post('/api/assets/flow/endpoints/start',files={'file':('a.png',png,'image/png')}).status_code==200
    assert client.post('/api/assets/flow/endpoints/end',files={'file':('b.png',png,'image/png')}).status_code==200
    assert client.post('/api/pose-states/A/reference',files={'file':('a.png',png,'image/png')}).status_code==200
    values={k:imported[k] for k in ('name','purpose','category','emotions','description','start','end','confirmed','allow_speech',
                                   'allow_self_loop','natural_loop_confirmed','trim_start','trim_end','speed_min','speed_max')}
    values.update(start='A',end='A',confirmed=True,allow_self_loop=True,natural_loop_confirmed=True)
    assert client.put('/api/assets/flow',json=values).status_code==200
    assert client.post('/api/assets/flow/check').json()['status']=='available'
    assert client.post('/api/assets/flow/enabled',json={'enabled':True}).status_code==200
    for service_id in ('llm','tts','lip_sync'):
        assert client.post('/api/model-services/'+service_id+'/check').json()['checked']
    from backend.schemas import Avatar
    avatar=Avatar(name='端到端模拟人物',persona='仅验证模拟流程',voice='模拟音色',idle_pool=['flow'],speaking_pool=['flow'])
    assert client.put('/api/avatar',json=avatar.model_dump()).status_code==200
    assert client.get('/api/sessions/check').json()['ok']
    session=client.post('/api/sessions/start',headers={'Idempotency-Key':'full-start'}).json()
    message=send(client,'/long 从上传到播放确认','full-long').json()
    current=eventually(lambda:client.get('/api/sessions/current').json().get('current'))
    assert current['message_id']==message['id'] and current['simulation']
    wav=client.get('/api/objects/'+current['segments'][0]['audio']['checksum'])
    assert wav.status_code==200
    with wave.open(io.BytesIO(wav.content),'rb') as audio:
        assert (audio.getframerate(),audio.getnchannels(),audio.getsampwidth(),audio.getnframes())==(48000,1,2,960000)
    assert all(0<=index<50 for s in current['plan']['segments'] for index in s['source_indices'])
    ack(client,session,current,48000)
    assert client.get('/api/sessions/current').json()['overlay']=='/long 从上传到播放确认'
    send(client,'下一条要排空','full-next')
    next_task=eventually(lambda:(lambda row:row if row and row['status']=='ready' else None)(
        client.get('/api/sessions/current').json()['next']))
    assert client.post('/api/sessions/pause').json()['status']=='pausing'
    ack(client,session,current,current['plan']['end_pts'])
    offered=eventually(lambda:(lambda row:row if row and row['id']==next_task['id'] else None)(
        client.get('/api/sessions/current').json()['current']))
    ack(client,session,offered,offered['plan']['end_pts'])
    paused=eventually(lambda:(lambda row:row if row['session']['status']=='paused' else None)(
        client.get('/api/sessions/current').json()))
    assert len(paused['session']['memory'])==2 and not paused['overlay']
    assert client.post('/api/sessions/end').json()['status']=='ended'
    record=client.get('/api/records').json()['items'][0]
    assert record['counts']=={'completed':2,'skipped':0,'failed':0}
    names={e['kind'] for e in client.get('/api/events?session_id='+session['id']).json()}
    assert {'playback.started','playback.ended','session.paused','session.ended'}<=names
    assert client.app.state.runtime_error is None


@pytest.mark.parametrize('client',[True],indirect=True)
def test_background_persistence_failure_spools_and_requires_manual_resume(client,monkeypatch):
    import threading
    from contextlib import contextmanager
    session=started(client);send(client)
    current=eventually(lambda:client.get('/api/sessions/current').json().get('current'))
    ack(client,session,current,1)
    original=client.service.db.transaction
    disconnected=threading.Event()
    @contextmanager
    def fail_transaction():
        if disconnected.is_set():raise OSError('模拟事务连接中断')
        with original() as db:yield db
    monkeypatch.setattr(client.service.db,'transaction',fail_transaction)
    try:
        disconnected.set()
        eventually(lambda:client.app.state.runtime_error,timeout=3)
        assert client.service.suspended
    finally:disconnected.clear()
    eventually(lambda:client.app.state.runtime_error is None,timeout=8)
    state=client.get('/api/sessions/current').json()
    assert state['session']['status']=='faulted' and not state['current'] and not state['overlay']
    detail=client.get('/api/messages/'+current['message_id']).json()
    assert detail['task']['status']=='failed'
    events=client.get('/api/events?kind=control.persistence_failed').json()
    assert len(events)==1 and events[0]['data']['error_code']=='PERSISTENCE_UNAVAILABLE'
    assert not (client.app.state.diagnostics.root/'critical-spool.jsonl').exists()
    assert client.post('/api/sessions/resume').json()['status']=='running'
    assert client.post('/api/sessions/end').json()['status']=='ended'


def test_fragmented_utf8_control_and_truncated_connection():
    class TinyReader:
        def __init__(self,sock):self.sock=sock
        def settimeout(self,value):self.sock.settimeout(value)
        def recv(self,size):return self.sock.recv(min(size,1))
    a,b=socket.socketpair()
    try:
        message={'message_id':'分包','type':'READY','epoch':'新代次','payload':{'text':'你好🙂'}}
        a.sendall(encode(message))
        assert receive(TinyReader(b))==message
        a.sendall(struct.pack('<I',50)+b'{')
        a.shutdown(socket.SHUT_WR)
        with pytest.raises(ConnectionError):receive(b)
    finally:a.close();b.close()


def test_full_ring_abort_wakes_producer_and_forged_release_keeps_slot():
    import threading
    from concurrent.futures import ThreadPoolExecutor
    ring=SharedRing(1,8)
    try:
        descriptor=ring.publish(b'ab')
        ring.read(descriptor)
        assert not ring.release((*descriptor[:3],8))
        started=threading.Event()
        def blocked():
            started.set()
            ring.publish(b'next',timeout=5)
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending=executor.submit(blocked)
            assert started.wait(1)
            ring.abort()
            with pytest.raises(InterruptedError):pending.result(timeout=1)
        assert ring.release(descriptor)
    finally:ring.close()


def test_invalid_fault_ack_does_not_mutate_active_task(client):
    session=started(client);send(client);task=ready_task(client);client.service.tick()
    assert ack(client,session,task,1000).status_code==200
    result=client.post('/api/playback/ack',json={'epoch':session['epoch'],'task_id':task['id'],
        'played_pts':999,'clock_quality':'simulation','fault':'不合法的倒退回报'})
    assert result.status_code==409
    state=client.service.status()
    assert state['session']['status']=='running' and state['current']['played_pts']==1000


def test_segment_buffer_startup_capacity_and_underrun():
    from backend.lipsync import SegmentBuffer, BufferFull, BufferEmpty
    buffer=SegmentBuffer(1000,2000)
    buffer.push(24000)
    assert not buffer.ready
    buffer.push(24000)
    assert buffer.ready
    buffer.start()
    buffer.push(48000)
    assert buffer.full
    with pytest.raises(BufferFull):
        buffer.push(1)
    buffer.consume(48000)
    assert not buffer.full
    buffer.finish()
    with pytest.raises(BufferEmpty):
        buffer.consume(96000)
    assert buffer.underruns==1
    assert buffer.state=='underrun'


def test_speech_split_aligns_frames_to_tts_samples():
    edges=[edge('a','A','A',duration=2,purpose='interaction',frame_count=50)]
    samples=[48000,105600]
    result=plan(edges,{'speaking':['a']},'A','A',sum(samples)/48000,5)
    jobs=split_speech(result,samples)
    assert jobs['frame_count']==(sum(samples)+1919)//1920
    assert sum(s['frame_count'] for s in jobs['segments'])==jobs['frame_count']
    assert jobs['segments'][0]['frame_count']==25
    assert jobs['segments'][1]['frame_count']==55
    assert jobs['segments'][0]['pts']==result['speech_start']
    assert jobs['segments'][-1]['end_pts']==result['speech_end']
    assert all(len(s['frames'])==s['frame_count'] for s in jobs['segments'])


@pytest.mark.parametrize('speed',[.9,1.0,1.1])
def test_frame_mapping_stays_inside_effective_crop(speed):
    asset=edge(duration=.21,trim_start=.1,trim_end=.31,frame_count=100,speed_min=speed,speed_max=speed)
    result=plan([asset],{'speaking':['a']},'A','A',2,4)
    for segment in result['segments']:
        assert all(2<=index<=7 for index in segment['source_indices'])
        assert segment['speed']==speed
    assert result['end_pts']>=result['speech_end']


@pytest.mark.parametrize('tts_provider', ['qwen3_tts', 'mimo_tts'])
def test_real_service_generates_video_and_requires_playback_ack(client, tmp_path, monkeypatch, tts_provider):
    import av
    from PIL import Image
    seed(client)
    source = tmp_path / 'source.mp4'
    with av.open(str(source), 'w') as output:
        stream = output.add_stream('libx264', rate=24)
        stream.width, stream.height, stream.pix_fmt = 128, 96, 'yuv420p'
        for n in range(48):
            frame = av.VideoFrame.from_image(Image.new('RGB', (128, 96), (n * 4, 40, 90)))
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    obj = client.service.store.put(source.open('rb'), 1024**2)
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        asset.data = {**asset.data, 'object': obj, 'fps': 24, 'frame_count': 49,
                      'duration': 2.04, 'source_duration': 2.04, 'trim_end': 2.04}
        for id, provider in [('llm','deepseek'), ('tts',tts_provider), ('lip_sync','musetalk')]:
            row = db.get(Entity, id)
            row.data = {**row.data, 'provider': provider, 'endpoint': 'http://test', 'model': 'test'}
    client.service.simulation = False
    monkeypatch.setattr(client.service.vault, 'get', lambda _: 'test-key')
    monkeypatch.setattr('backend.service.DeepSeek', lambda *args: client.service.mock)
    calls = []
    constructors = []
    class TTS:
        def __init__(self, *args): constructors.append(args)
        def synthesize(self, text, **options):
            calls.append(('tts', options))
            return client.service.mock.speech(text, 'test', '平静')[0], {}
    class Lips:
        def __init__(self, *args): pass
        def render(self, video, audio, **options):
            assert Path(audio).exists() and not options['cancelled']()
            calls.append(('lips', options['options']))
            return Path(video).read_bytes()
    monkeypatch.setattr('backend.service.LocalTTS', TTS)
    monkeypatch.setattr('backend.service.MiMoTTS', TTS)
    monkeypatch.setattr('backend.service.LocalLipSync', Lips)
    session = client.post('/api/sessions/start', headers={'Idempotency-Key': 'real'}).json()
    assert client.get('/api/sessions/current').json()['idle_clips'][0]['object'] == obj
    assert send(client).status_code == 200
    task = ready_task(client)
    assert not task['simulation'] and task['video']['size'] > 0
    assert any('校正旧元数据' in reason for reason in task['plan']['degraded'])
    client.service.tick()
    video = client.get('/api/objects/' + task['video']['checksum'])
    assert video.status_code == 200 and video.headers['content-type'] == 'video/mp4'
    assert client.service.status()['current']['status'] == 'ready'
    assert [stage for stage, _ in calls] == ['tts', 'lips']
    assert len(constructors[0]) == (3 if tts_provider == 'mimo_tts' else 2)
    assert ack(client, session, task, task['plan']['end_pts']).status_code == 200
    assert client.service.status()['current'] is None


def test_video_decoder_is_bounded_and_cancellation_stops_old_stream(tmp_path):
    import av
    from PIL import Image
    from workbench.video import VideoFrames
    path = tmp_path / 'clip.mp4'
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        for n in range(25):
            for packet in stream.encode(av.VideoFrame.from_image(Image.new('RGB', (64, 48), 'red'))):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    decoder = VideoFrames()
    decoder.open(path)
    deadline = time.monotonic() + 3
    while decoder.frames.qsize() < 4 and time.monotonic() < deadline:
        time.sleep(.01)
    assert decoder.frames.qsize() == 4
    assert decoder.present(0) is not None
    assert not decoder.done
    while not decoder.done and time.monotonic() < deadline:
        decoder.present(48000)
        time.sleep(.01)
    assert decoder.done and decoder.frames.qsize() <= 4
    generation = decoder.generation
    decoder.stop()
    assert decoder.generation != generation and decoder.last is None
    from backend.runtime_media import pad_result_tail
    timeline = {'end_pts': 26 * 1920, 'degraded': []}
    padded = pad_result_tail(path.read_bytes(), timeline)
    with av.open(io.BytesIO(padded)) as source:
        assert sum(1 for _ in source.decode(video=0)) == 26
    assert timeline['degraded']
    with pytest.raises(ValueError):
        pad_result_tail(path.read_bytes(), {'end_pts': 28 * 1920, 'degraded': []})


def test_message_ttl_uses_precise_received_time(client):
    started(client)
    message = send(client).json()
    with client.service.db.transaction() as db:
        row = db.get(Entity, message['id'])
        # 模拟MySQL历史FLOAT列把Unix时间戳舍入到很久之前，JSON接收时间仍精确。
        row.created = round(time.time() - 3600, -4)
    ready_task(client)
    with client.service.db.transaction() as db:
        assert db.get(Entity, message['id']).status != 'expired'


def test_mimo_settings_catalog_preview_and_voice_migration(client, monkeypatch):
    seed(client)
    assert client.put('/api/model-services/tts', json={'provider': 'mock', 'api_key': 'old-key'}).status_code == 200
    values = {'provider': 'mimo_tts', 'endpoint': 'https://api.xiaomimimo.com/v1', 'model': 'mimo-v2.5-tts'}
    changed = client.put('/api/model-services/tts', json=values)
    assert changed.status_code == 200 and not changed.json()['has_key']
    assert client.get('/api/voices').json()['modes'] == ['preset']
    assert '冰糖' in [v['id'] for v in client.get('/api/voices').json()['preset']['items']]
    assert client.post('/api/voices/roll', json={}).status_code == 409
    avatar = client.get('/api/avatar').json()
    fields = ('name','persona','voice','voice_mode','voice_params','voice_service_version','idle_pool','speaking_pool','memory_rounds','overlay')
    avatar = {k:avatar[k] for k in fields}
    avatar.update(voice='冰糖', voice_mode='preset', voice_params={})
    assert client.put('/api/avatar', json=avatar).status_code == 409
    avatar['voice_service_version'] = changed.json()['version']
    assert client.put('/api/avatar', json=avatar).status_code == 200
    client.service.simulation = False
    # 缺少密钥明确返回错误，失败后试听锁必须释放。
    preview = {'text': '你好', 'voice': '冰糖', 'voice_params': {}}
    assert 'API Key' in client.post('/api/voice-preview', json=preview).json()['detail']
    assert not client.service.preview_active
    calls = []
    def synthesize(self, text, **options):
        calls.append((self.model, text, options))
        return client.service.mock.speech(text, 'test', '平静')[0], {'X-Voice': '冰糖'}
    monkeypatch.setattr('backend.mimo_tts.MiMoTTS.synthesize', synthesize)
    response = client.post('/api/voice-preview', json=preview)
    assert response.status_code == 200 and response.content[:4] == b'RIFF'
    assert response.headers['X-Simulation'] == 'false'
    checked = client.post('/api/model-services/tts/check')
    assert checked.status_code == 200 and checked.json()['checked']
    values['model'] = 'mimo-v2.5-tts-voicedesign'
    changed = client.put('/api/model-services/tts', json=values)
    assert client.get('/api/voices').json()['modes'] == ['design']
    avatar.update(voice='', voice_mode='design', voice_service_version=changed.json()['version'])
    assert client.put('/api/avatar', json=avatar).status_code == 409
    avatar['voice_params'] = {'description':'年轻明亮的中文女声', 'instruct': '自然亲切'}
    assert client.put('/api/avatar', json=avatar).status_code == 200
    response = client.post('/api/voices/preview', json={'text':'保持原文', 'params':avatar['voice_params']})
    assert response.status_code == 200 and calls[-1][0] == values['model']
    assert calls[-1][2]['description'] == '年轻明亮的中文女声'
    assert 'seed' not in calls[-1][2]
