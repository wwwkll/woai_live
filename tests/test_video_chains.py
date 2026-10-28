"""视频链数据隔离、模型意图、顺序与语音容量回归。"""
import copy
import pytest
from backend.video_chains import inspect, plan_chain
from backend.choreography import usable, plan, PlanError, split_speech
from backend.action_catalog import build_catalog
from backend.adapters import validate_decision, decision_messages, DecisionValidationError, SYSTEM, CHAIN_RULE
from backend.database import Entity
from backend.generation import PerformanceEngine, PerformanceRequest
from test_core import client, edge, seed


def fixture_chain():
    assets = [edge('lead', 'A', 'B', group_id='g1', chain_only=True, allow_speech=False),
              edge('talk', 'B', 'B', group_id='g2', chain_only=True, natural_loop_confirmed=True),
              edge('tail', 'B', 'A', group_id='g3', chain_only=True, allow_speech=False)]
    chain = {'id': 'chain', 'version': 1, 'name': '拿杯聊天', 'description': '轻松聊天后放下杯子',
             'nodes': [{'name': name, 'group_ids': [gid]} for name, gid in [('拿杯','g1'),('说话','g2'),('放杯','g3')]]}
    return chain, assets


def test_chain_only_excluded_from_normal_candidates_and_catalog():
    chain, assets = fixture_chain()
    assert not usable(assets)
    assert not build_catalog(assets)
    assert inspect(chain, assets)['ok']
    with pytest.raises(PlanError):
        plan(assets, {'speaking': []}, 'A', 'A', 3, 1, asset_id='talk')


def test_long_speech_repeats_only_talking_node_and_keeps_complete_ending():
    chain, assets = fixture_chain()
    original = copy.deepcopy(assets)
    result = plan_chain(chain, assets, 'A', 'A', 8, 1)
    ids = [p['asset_id'] for p in result['segments']]
    assert ids[0] == 'lead' and ids[-1] == 'tail'
    assert ids.count('lead') == ids.count('tail') == 1
    assert ids.count('talk') >= 4
    assert result['speech_end'] - result['speech_start'] == 8*48000
    assert result['end_pts'] > result['speech_end']
    assert all(.9 <= p['speed'] <= 1.1 for p in result['segments'])
    assert split_speech(result, [8*48000])['frame_count'] == 200
    assert assets == original


def test_short_speech_does_not_cut_off_remaining_action_or_tail():
    chain, assets = fixture_chain()
    result = plan_chain(chain, assets, 'A', 'A', .8, 4)
    assert len(result['segments']) == 3
    assert result['segments'][1]['duration_ticks'] == 96000
    assert result['segments'][-1]['asset_id'] == 'tail'


def test_no_natural_loop_confirmation_rejects_long_speech():
    chain, assets = fixture_chain()
    assets[1]['natural_loop_confirmed'] = False
    with pytest.raises(PlanError, match='语音过长'):
        plan_chain(chain, assets, 'A', 'A', 15, 1)


def test_speaking_cache_failure_excludes_chain_but_silent_needs_no_cache():
    chain, assets = fixture_chain()
    assets[0]['lip_cache_state']='failed'
    assert inspect(chain, assets)['ok']
    assets[1]['lip_cache_state']='failed'
    assert not inspect(chain, assets)['ok']


def test_lookahead_chooses_only_duration_feasible_candidates():
    chain, assets = fixture_chain()
    bad = {**assets[1], 'id':'bad', 'group_id':'bad', 'natural_loop_confirmed':False}
    chain['nodes'][1]['group_ids'].append('bad')
    result = plan_chain(chain, assets+[bad], 'A', 'A', 13, 2)
    assert 'bad' not in [p['asset_id'] for p in result['segments']]


def test_structure_errors_mixed_speech_and_disconnected_nodes():
    chain, assets = fixture_chain()
    assets[2]['start'] = 'C'
    assert not inspect(chain, assets)['ok']
    chain['nodes'][0]['group_ids'].append('g2')
    assert any('资格一致' in e['message'] for e in inspect(chain, assets)['errors'])


def test_model_chain_intent_is_frozen_and_exclusive():
    chain, _ = fixture_chain()
    result = {'decision':'reply','segments':[{'id':1,'text':'你好','emotion':'平静','action':{'chain_id':'chain'}}]}
    assert validate_decision(result, [], [chain]) == result
    with pytest.raises(DecisionValidationError):
        validate_decision(result, [], [])
    result['segments'][0]['action']['group_id'] = 'g1'
    with pytest.raises(DecisionValidationError):
        validate_decision(result, [], [chain])
    snapshot = {'persona':'测试','memory_rounds':0,'llm_system_prompt':SYSTEM,'video_chains':[chain]}
    messages = decision_messages('你好', snapshot, [], enforce_budget=False)
    assert CHAIN_RULE in messages[0]['content']
    assert messages[0]['content'].startswith(SYSTEM)
    assert '拿杯聊天' in messages[1]['content']
    assert snapshot['llm_system_prompt'] == SYSTEM


def test_chain_crud_version_and_avatar_isolation(client):
    owner = client.get('/api/avatars').json()[0]['id']
    payload = {'avatar_id':owner,'name':'测试链','description':'测试说明','nodes':[]}
    response = client.post('/api/video-chains', json=payload)
    assert response.status_code == 200, response.text
    chain = response.json()
    assert not chain['check']['ok']
    update = {**payload,'version':chain['version'],'name':'修改名称'}
    assert client.put('/api/video-chains/'+chain['id'],json=update).status_code == 200
    assert client.put('/api/video-chains/'+chain['id'],json=update).status_code == 409
    other = client.post('/api/avatars',json={'name':'另一个人物'}).json()
    assert client.get('/api/video-chains',params={'avatar_id':other['id']}).json() == []
    assert client.post('/api/video-chains/'+chain['id']+'/plan',json={'avatar_id':other['id']}).status_code == 409
    assert client.delete('/api/video-chains/'+chain['id']).status_code == 200
    assert client.get('/api/video-chains',params={'avatar_id':owner}).json() == []


def test_pose_special_type_and_group_guard(client):
    seed(client)
    owner = client.get('/api/avatars').json()[0]['id']
    pose = client.post('/api/pose-states',json={'avatar_id':owner,'name':'持杯','chain_only':True}).json()
    normal = client.get('/api/pose-states',params={'avatar_id':owner,'include_chain':'false'}).json()
    assert pose['id'] not in {p['id'] for p in normal}
    data={'avatar_id':owner,'name':'持杯组','start':pose['id'],'end':pose['id'],'chain_only':False}
    assert client.post('/api/video-groups',json=data).status_code == 409
    data['chain_only']=True
    assert client.post('/api/video-groups',json=data).status_code == 200


def test_chain_runs_through_live_task_with_frozen_catalog(client, monkeypatch):
    from backend.database import VideoGroup
    from test_core import started, send, ready_task
    started(client)
    chain, assets = fixture_chain()
    with client.service.lock, client.service.db.transaction() as db:
        for a in assets:
            values = {k:v for k,v in a.items() if k not in ('id','version','status','group_id')}
            db.add(VideoGroup(id=a['group_id'],avatar_id='avatar',name=a['id'],data=values))
            row=client.service.db.add(db,'asset',values,'available',id=a['id'])
            row.group_id=a['group_id']
        client.service.db.add(db,'video_chain',{**chain,'avatar_id':'avatar','scene_id':''},id='chain')
    def decide(text, snapshot, memory, playing=None):
        assert snapshot['video_chains'][0]['description'] == chain['description']
        assert not any(g['id'] in ('g1','g2','g3') for g in snapshot['actions'])
        return {'decision':'reply','segments':[{'id':1,'text':'你好，我们慢慢聊','emotion':'平静','action':{'chain_id':'chain'}}]}
    monkeypatch.setattr(client.service.mock,'decide',decide)
    send(client)
    task=ready_task(client)
    with client.service.db.transaction() as db:
        row=db.get(Entity,task['id'])
        assert row.data['plan']['chain_id']=='chain'
        assert row.data['plan']['segments'][0]['asset_id']=='lead'
        assert row.data['plan']['segments'][-1]['asset_id']=='tail'
        assert row.data['snapshot']['video_chains'][0]['version']==1


def test_real_file_stream_uses_only_speaking_sources_and_reuses_cache(tmp_path):
    from test_streaming import video, wav
    from backend.storage import LocalStore
    from backend.runtime_media import stream_performance
    store=LocalStore(tmp_path/'objects')
    chain, assets=fixture_chain()
    for a, frames in zip(assets, (40,50,60)):
        source=tmp_path/(a['id']+'.mp4')
        video(source,frames)
        with source.open('rb') as f:
            a['object']=a['proxy']=store.put(f,1024**2)
        a.update(frame_count=frames,duration=frames/25)
    class TTS:
        def synthesize(self,*args,**kwargs):return wav(8*48000),8*48000
    class Lips:
        calls=[]
        def start_stream(self,source,audio,*args):
            self.calls.append(str(source))
            return {'job_id':str(len(self.calls))}
        def wait_stream(self,*args):pass
        def cancel_stream(self,*args):pass
    request=PerformanceRequest('test',1,'test',[{'id':1,'text':'你好','emotion':'平静','action':{'chain_id':'chain'}}],
                               'A','A',1,chains=(chain,))
    lips=Lips()
    result=list(stream_performance(request,{},assets,{'speaking':[]},TTS(),lips,store,tmp_path/'cache'))
    assert result[0]['plan']['segments'][-1]['asset_id']=='tail'
    assert len(lips.calls)==4
    assert set(lips.calls)=={str(store.path(assets[1]['object']['key']).resolve())}
    assert result[-1]['kind']=='render_complete'


def test_decoder_does_not_queue_chain_intro_before_first_lip_frame(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from PIL import Image
    import av
    from workbench.video import VideoFrames
    requested, release = threading.Event(), threading.Event()
    frame=av.VideoFrame.from_image(Image.new('RGB',(32,32),'green'))
    from fractions import Fraction
    frame.pts=0
    frame.time_base=Fraction(1,25)
    class Container:
        streams=SimpleNamespace(video=[SimpleNamespace(thread_count=1,average_rate=25,
                codec_context=SimpleNamespace(width=32,height=32))])
        def __init__(self,live):self.live=live
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def close(self):pass
        def decode(self,**kwargs):
            if self.live:
                requested.set()
                release.wait(3)
            yield frame
    monkeypatch.setattr('workbench.video.av.open',lambda path,**kwargs:Container(str(path).startswith('http')))
    decoder=VideoFrames()
    try:
        decoder.open('base.mp4',stream_url='http://isolated',speech_frames=(50,51),require_lip_ready=True)
        assert requested.wait(2)
        assert decoder.frames.empty() and decoder.available_until==0
        release.set()
        deadline=time.monotonic()+2
        while decoder.available_until==0 and time.monotonic()<deadline:time.sleep(.01)
        assert decoder.available_until>0
    finally:
        release.set()
        decoder.stop()
