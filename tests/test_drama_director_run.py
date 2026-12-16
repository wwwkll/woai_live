import json
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.mcp_api import create_router
from backend.drama.pipeline import load_pipeline
from backend.drama.pipeline_production import director_units, structured
from backend.drama.service import DramaService


def test_adopted_script_runs_director_once_and_reuses_the_original_author():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    root = Path(__file__).resolve().parents[1]
    script = (root / 'doc/实测结果/2026-11-14_蒲公英女孩_平台项目/01/剧本.md').read_text(encoding='utf-8')
    definition = load_pipeline().export()
    director = definition['director']
    stage_ids = [director[key] for key in ('ideas', 'analysis', 'design', 'review')]
    stage_ids += [director['artistic'][key] for key in ('explore', 'text')]
    relevant = {step['id']: step for step in definition['steps'] if step['id'] in stage_ids}
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '蒲公英女孩', 'format': '横屏'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='episode', parent='project')
        database.add(db, 'drama_source_document', {'title': '实测原文', 'revision': 1, 'body': '上一行\n采用原句\n后文'},
                     id='source', parent='project')
        database.add(db, 'drama_document', {'episode_id': 'episode', 'project_id': 'project', 'type': 'script',
                                            'draft': script, 'revision': 1,
                                            'adopted_source': {'document_id': 'source', 'revision': 1, 'start': 2, 'end': 2}},
                     id='adopted', parent='episode')
        for step in relevant.values():
            for title in step['rules']:
                body = ('## 1 全局说明\n\n### 1.6 基础正确性\n查事实。\n'
                        '### 2.1 场景\n核对剧本拍法。\n### 2.2 台词\n核对原句。'
                        if step['role'] == '审核' else f'# {title}\n执行本项。')
                if not any(row.data['title'] == title for row in database.list(db, 'drama_knowledge_item')):
                    database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title, 'body': body})

    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    with TestClient(app) as client:
        params = {'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
                  'conversation': 'original-chat', 'request_id': 'first'}
        base = '/api/drama-mcp/director-run/'
        started = client.post(base + 'start', json=params).json()['data']
        run_id = started['run_id']
        assert client.post(base + 'start', json=params).json()['data']['run_id'] == run_id
        assert client.post(base + run_id + '/snapshot', json={'conversation': 'other-chat'}).json()['isError']

        def call(action, **data):
            return client.post(f'{base}{run_id}/{action}', json={'conversation': 'original-chat', **data}).json()

        phase_agents = {}
        project = {'name': '蒲公英女孩', 'episode': 1, 'script_version': 1, 'scope': '整集'}
        location = {'scene': '场01', 'start_anchor': '开始', 'end_anchor': '结束'}
        plan = {'schema': 'artistic_creation_plan.v1', 'project': project, 'overall_conception': '初版',
                'creation_plans': [{'creation_id': 'AC-001', 'location': location, 'basis': '采用剧本',
                                    'conception': '道具交接', 'decision': 'primary'}],
                'combinations': [], 'conflicts': [], 'unresolved_conditions': []}
        final_plan = {**plan, 'overall_conception': '结合启发模块后的新版'}
        text = {'schema': 'artistic_creation_text.v1', 'project': project,
                'creations': [{'creation_id': 'AC-001', 'location': location, 'domains': ['performance'],
                               'status': 'primary', 'operation': ['development'], 'creation_text': '递交烟斗并接稳',
                               'artistic_core': '道具交接', 'conditions_and_continuity': '场01'}]}
        analysis = {'结构版本': '导演分析稿v1', '一_任务与采用依据': {'采用剧本及版本': 'adopted r1'},
                    '二_逐段分析': [{'场段': '场01', '拍法落点': '场01 单元01'}]}
        analysis_ref = None
        while (status := call('snapshot')['data'])['status'] == 'running':
            assert status['active'], status
            packet = call('claim', task_id=status['active'][0]['task_id'])['data']
            task_id, agent, phase = packet['task_id'], packet['agent'], packet['phase']
            phase_agents.setdefault(phase, set()).add(agent)
            if phase == 'ideas':
                assert [item['title'] for item in packet['rules']] == ['商业短剧表演与摄影创作 V0.7.2']
                assert packet['script'] == script and 'inspiration_modules' not in packet
                assert 'inspiration' not in status
                assert call('submit', task_id=task_id, agent=agent, result={'creative_library.v1': {}})['isError']
                result = plan
            elif phase == 'artistic_explore':
                assert packet['initial_plan'] == plan
                modules = packet['inspiration_modules']
                assert len({module['id'] for module in modules}) == 3
                assert 'inspiration' not in status  # sampling follows the saved first-round receipt
                draw = call('snapshot')['data']['inspiration']
                assert [module['id'] for module in draw['modules']] == [module['id'] for module in modules]
                assert all(module['body'].startswith('# 模块') for module in modules)
                assert 'seed' in draw
                assert call('fail', task_id=task_id, error='连接暂时断开')['ok']
                assert call('resume')['data']['active'] == status['active']
                recovered = call('claim', task_id=task_id, full_context=True)['data']
                assert recovered['agent'] == agent and recovered['inspiration_modules'] == modules
                assert recovered['script'] == script and len(recovered['rules']) == 1
                result = final_plan
            elif phase == 'artistic_text':
                assert packet['plan'] == final_plan
                mismatched = {**text, 'creations': [{**text['creations'][0], 'status': 'alternative'}]}
                assert call('submit', task_id=task_id, agent=agent, result=mismatched)['isError']
                result = text
            elif phase == 'analysis':
                assert packet['plan'] == final_plan and packet['artwork'] == text
                assert 'initial_plan' not in packet and 'inspiration_modules' not in packet
                assert not any(item['id'] == 'source' for item in packet['materials'])
                assert call('fail', task_id=task_id, error='连接暂时断开')['ok']
                resumed = call('resume')['data']
                assert resumed['active'] == status['active']
                result = analysis
            elif phase == 'review':
                clause = packet['clause']
                number = clause['number']
                assert number == '全篇' and clause['numbers'] == ['1.6', '2.1', '2.2']
                if 'rules' in packet:
                    assert packet['rules'][0]['title'] == '剧本转导演设计（2.5艺术整合版）'
                    assert packet['plan'] == final_plan and packet['artwork'] == text
                    assert packet['source_excerpt']['content'] == '采用原句'
                    assert packet['analysis_ref'] == analysis_ref
                    assert 'inspiration_modules' not in packet
                result = {'clause': number, 'reason': '对照采用剧本和正文', 'verdict': 'issues',
                          'issues': [{'clause': '2.1', 'location': '首批', 'evidence': '未写烟斗去向',
                                      'change': '补足烟斗交接'}],
                          'clauses': [{'number': '1.6', 'verdict': 'pass', 'reason': '事实一致'},
                                      {'number': '2.1', 'verdict': 'issues', 'reason': '未写烟斗去向'},
                                      {'number': '2.2', 'verdict': 'pass', 'reason': '原句一致'}]}
            elif phase == 'release':
                unchanged = {'design': packet['design'], 'self_checked': True,
                             'resolutions': {item['id']: '已复核' for item in packet['issues']}}
                assert call('submit', task_id=task_id, agent=agent, result=unchanged)['isError']
                assert call('fail', task_id=task_id, error='核对改稿位置')['ok']
                assert call('resume')['ok']
                assert call('claim', task_id=task_id)['data']['delivery_error'] == '核对改稿位置'
                assert packet['scene_locations_by_batch'][0] == [{'场段': '场01', '设计单元': ['单元01']}]
                result = {'self_checked': True, 'resolutions': unchanged['resolutions'],
                          'analysis': {**analysis, '二_逐段分析': [{'场段': '场01', '拍法落点': '烟斗交接'}]},
                          'changes': [{'batch': 1, 'path': [packet['outputs'][0], '一_逐段连续拍法', {'场段': '场01'},
                                                           '设计单元', {'单元编号': '单元01'}, '交接'],
                                       'value': '烟斗随马克一同离开山顶'}]}
            elif phase == 'design':
                analysis_ref = packet['analysis_ref']
                saved_analysis = {**analysis, '编号': analysis_ref['id'], '修订': analysis_ref['revision']}
                assert packet['analysis'] == saved_analysis
                with database.transaction() as db:
                    assert structured(db.get(Entity, analysis_ref['id']).data['draft']) == saved_analysis
                result = {'结构版本': '导演设计v1', '首部': {'关联分析稿': analysis_ref['id']},
                          '一_逐段连续拍法': [{'场段': '场01', '设计单元': [{'单元编号': '单元01'}]}],
                          '二_制作交接与未决事项': {'技术可调范围与未决事项': '由原导演保留在制作交接中'}}
            else:
                result = {key: {'内容': '按采用剧本整理'} for key in packet['outputs']}
            assert call('submit', task_id=task_id, agent='other', result=result)['isError']
            received = call('submit', task_id=task_id, agent=agent, result=result)
            assert received['ok'], received
            assert call('submit', task_id=task_id, agent=agent, result=result) == received

        assert status['status'] == 'released'
        assert phase_agents['ideas'] == phase_agents['artistic_explore'] == phase_agents['artistic_text']
        assert not phase_agents['ideas'] & phase_agents['analysis']
        assert phase_agents['analysis'] == phase_agents['design'] == phase_agents['release']
        assert not phase_agents['design'] & phase_agents['review']
        assert sum(receipt['phase'] == 'review' for receipt in status['receipts']) == 1
        assert sum(receipt['phase'] == 'release' for receipt in status['receipts']) == 1
        with database.transaction() as db:
            live = db.get(Entity, status['documents']['director_design']['id'])
            assert '烟斗随马克一同离开山顶' in live.data['draft']
            assert '由原导演保留在制作交接中' in live.data['draft']
            assert live.data['adopted_script'] == {'document_id': 'adopted', 'revision': 1}
            assert live.data['adopted_analysis'] == {'document_id': analysis_ref['id'], 'revision': 2}
            assert director_units(live.data['draft']) == [['单元01']]
            saved = db.get(Entity, run_id).data['artistic']
            assert saved['initial_plan'] == plan and saved['plan'] == final_plan
    engine.dispose()


def test_physical_world_writes_assets_and_only_opens_storyboard_after_author_release(monkeypatch):
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    root = Path(__file__).resolve().parents[1] / 'doc/版本/v1.6.2/生图流程'
    service = SimpleNamespace(db=database, config={})
    drama = DramaService(service)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '蒲公英女孩'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='episode', parent='project')
        database.add(db, 'drama_document', {'episode_id': 'episode', 'project_id': 'project', 'type': 'script',
                                            'draft': '马克带烟斗来到山顶。', 'revision': 4}, id='script', parent='episode')
        database.add(db, 'drama_document', {'episode_id': 'episode', 'project_id': 'project', 'type': 'director_design',
                                            'draft': '场01 马克带烟斗来到山顶。', 'revision': 2,
                                            'adopted_script': {'document_id': 'script', 'revision': 4}},
                     id='director', parent='episode')
        profile = drama.save_asset_profile(db, 'project', {'name': '马克', 'type': '人物', 'description': '常穿棕色外套'})
        drama.save_asset_state(db, 'project', {'profile_id': profile['id'], 'description': '棕色外套，随身有烟斗'})
        for name, filename in [('物理世界整理', '物理世界整理/物理世界整理.md'),
                               ('物理世界记录审核', '正式提示词/物理世界记录审核.md')]:
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': name,
                                                     'body': (root / filename).read_text(encoding='utf-8')})

    app = FastAPI()
    pipeline = load_pipeline()
    monkeypatch.setattr('backend.drama.mcp_api.load_pipeline', lambda: pipeline.model_copy(
        update={'world': pipeline.world.model_copy(update={'revision_batch_size': 1})}))
    app.include_router(create_router(service))
    with TestClient(app) as client:
        base = '/api/drama-mcp/director-run/'
        params = {'project_id': 'project', 'episode_id': 'episode', 'director_document_id': 'director',
                  'conversation': 'original-chat', 'request_id': 'world'}
        mcp = client.post('/api/drama-mcp/query', json={**params, 'action': 'prepare_workflow'}).json()['data']
        assert mcp['start_at'] == 'world' and mcp['adopted_script']['revision'] == 4
        assert [item['title'] for item in mcp['rules']] == ['物理世界整理', '物理世界记录审核']
        assert client.post(base + 'start', json={**params, 'revision': 1}).json()['data']['status'] == 'waiting'
        run_id = client.post(base + 'start', json={**params, 'revision': 2}).json()['data']['run_id']
        storyboard = {'action': 'prepare', 'project_id': 'project', 'episode_id': 'episode', 'stage': '转分镜'}
        assert client.post('/api/drama-mcp/query', json=storyboard).json()['error']['code'] == 'PHYSICAL_WORLD_NOT_READY'

        def call(action, **data):
            return client.post(f'{base}{run_id}/{action}', json={'conversation': 'original-chat', **data}).json()

        phase_agents, numbers = {}, set()
        while (status := call('snapshot')['data'])['status'] == 'running':
            task_id = status['active'][0]['task_id']
            packet = call('claim', task_id=task_id)['data']
            phase, agent = packet['phase'], packet['agent']
            phase_agents.setdefault(phase, set()).add(agent)
            if phase == 'world':
                assert packet['adopted_script']['revision'] == 4
                assert packet['world'][0]['adopted_state']['description'] == '棕色外套，随身有烟斗'
                records, handoff = packet['outputs']
                result = {records: {'assets': [{'name': '马克', 'type': '人物', 'profile_id': profile['id']},
                                               {'name': '烟斗', 'type': '道具', 'description': '棕色木烟斗',
                                                'initial_state': '由马克随身携带', 'episode_end_state': '完好'}],
                                    'relations': [{'from': '马克', 'to': '烟斗', 'label': '携带', 'description': '随身携带'}]},
                          handoff: {'scenes': [{'scene': '场01', 'handoff': '山顶初见，马克随身携带烟斗'}], 'pending': []}}
            elif phase == 'world_review':
                clause = packet['clause']
                assert clause['number'] == '全篇'
                numbers.update(clause['numbers'])
                has_issue = {'5.5', '5.7'} & set(clause['numbers'])
                issues = [{'clause': number, 'location': '场01 烟斗', 'evidence': '末态只写完好',
                           'change': '补足烟斗仍由马克携带'} for number in ('5.5', '5.7') if number in has_issue]
                result = {'clause': clause['number'], 'verdict': 'issues' if issues else 'pass',
                          'reason': '对照实际采用资料', 'issues': issues,
                          'clauses': [{'number': number,
                                       'verdict': 'issues' if number in has_issue else 'pass',
                                       'reason': '对照实际采用资料'} for number in clause['numbers']]}
            elif phase == 'world_revision':
                assert len(packet['issues']) == 1
                result = {'changes': [{'batch': 1, 'path': [packet['outputs'][0], 'assets', 1, 'episode_end_state'],
                                       'value': '完好，由马克随身携带'}],
                          'resolution_groups': [{'numbers': [packet['issues'][0]['no']], 'note': '补齐烟斗末态与归属'}]}
            else:
                assert packet['revisions_complete']
                checks = {number: {'result': 'passed', 'evidence': '对照场01及采用记录'}
                          for number in packet['check_numbers']}
                result = {'self_checked': True, 'checks': checks}
                incomplete = {**result, 'checks': {key: value for key, value in checks.items() if key != '9.15'}}
                assert call('submit', task_id=task_id, agent=agent, result=incomplete)['isError']
                with database.transaction() as db:
                    assert len(database.list(db, 'drama_asset_profile')) == 1
                    assert not db.get(Entity, 'episode').data.get('physical_world_check')
                assert call('submit', task_id=task_id, agent='different-author', result=result)['isError']
            received = call('submit', task_id=task_id, agent=agent, result=result)
            assert received['ok'], received
            assert call('submit', task_id=task_id, agent=agent, result=result) == received

        assert status['status'] == 'released'
        assert len(numbers) == 28
        assert phase_agents['world'] == phase_agents['world_revision'] == phase_agents['world_release']
        assert not phase_agents['world'] & phase_agents['world_review']
        next_stage = client.post('/api/drama-mcp/query', json=storyboard).json()['data']['production_handoff']
        assert next_stage['director']['id'] == 'director'
        assert next_stage['physical_world']['id'] == status['documents']['world']['id']
        with database.transaction() as db:
            director, world = drama.require_physical_world_release(db, 'episode')
            assert director.id == 'director' and world.id == status['documents']['world']['id']
            assert world.data['adopted_director'] == {'document_id': 'director', 'revision': 2}
            assert '完好，由马克随身携带' in world.data['draft']
            assert len(status['documents']['world']['profiles']['烟斗']['state_ids']) == 2
            assert len(database.list(db, 'drama_asset_profile')) == 2
            assert len(database.list(db, 'drama_asset_relation')) == 1
            database.change(director, {**director.data, 'revision': 3})
        assert client.post('/api/drama-mcp/query', json=storyboard).json()['error']['code'] == 'PHYSICAL_WORLD_NOT_READY'
    engine.dispose()


def prepare_project(database):
    """建最小项目、集、采用剧本和审核规则，供执行设置与零问题放行用例复用。"""
    engine_root = Path(__file__).resolve().parents[1]
    script = (engine_root / 'doc/实测结果/2026-11-14_蒲公英女孩_平台项目/01/剧本.md').read_text(encoding='utf-8')
    definition = load_pipeline().export()
    director = definition['director']
    stage_ids = [director[key] for key in ('ideas', 'analysis', 'design', 'review')]
    stage_ids += [director['artistic'][key] for key in ('explore', 'text')]
    relevant = {step['id']: step for step in definition['steps'] if step['id'] in stage_ids}
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '蒲公英女孩', 'format': '横屏'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='episode', parent='project')
        database.add(db, 'drama_source_document', {'title': '实测原文', 'revision': 1,
                                                   'body': '上一行\n采用原句\n后文'}, id='source', parent='project')
        database.add(db, 'drama_document', {'episode_id': 'episode', 'project_id': 'project', 'type': 'script',
                                            'draft': script, 'revision': 1,
                                            'adopted_source': {'document_id': 'source', 'revision': 1,
                                                               'start': 2, 'end': 2}},
                     id='adopted', parent='episode')
        for step in relevant.values():
            for title in step['rules']:
                body = ('## 1 全局说明\n\n### 1.6 基础正确性\n查事实。\n'
                        '### 2.1 场景\n核对剧本拍法。\n### 2.2 台词\n核对原句。'
                        if step['role'] == '审核' else f'# {title}\n执行本项。')
                if not any(row.data['title'] == title for row in database.list(db, 'drama_knowledge_item')):
                    database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title, 'body': body})
    return definition


AVAILABLE_MODELS = [{'provider': 'deepseek', 'model': 'deepseek-v4.1', 'available': True,
                     'levels': ['high', 'max'], 'supports_off': True, 'supports_auto': True,
                     'capabilities_known': True}]


def test_task_settings_survive_dispatch_and_block_unavailable_model():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    prepare_project(database)
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    base = '/api/drama-mcp/director-run/'
    config = {'provider': 'deepseek', 'model': 'deepseek-v4.1', 'reasoning_effort': 'off',
              'source': 'user', 'initiator': 'original-chat'}
    with TestClient(app) as client:
        started = client.post(base + 'start', json={
            'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
            'conversation': 'original-chat', 'request_id': 'settings', 'task_settings': config,
            'available_models': AVAILABLE_MODELS}).json()['data']
        run_id = started['run_id']
        assert started['task_settings']['model'] == 'deepseek-v4.1'
        assert started['task_settings']['reasoning_state'] == 'off'
        assert started['task_settings_effective']['basis'] == 'task'
        assert started['task_settings_effective']['verified'] == 'verified'
        assert started['task_settings_text']
        first = started['active'][0]
        assert started['timeline'][0]['dispatch_settings']['requested']['model'] == 'deepseek-v4.1'

        def raw(action, **data):
            return client.post(f'{base}{run_id}/{action}', json={'conversation': 'original-chat', **data}).json()

        def call(action, **data):
            body = raw(action, **data)
            return body if body.get('isError') else body['data']

        unavailable = [{'provider': 'deepseek', 'model': 'deepseek-v4.1', 'available': False,
                        'levels': ['high'], 'supports_off': True, 'supports_auto': True,
                        'capabilities_known': True}]
        denied = call('claim', task_id=first['task_id'], agent=first['agent'],
                      available_models=unavailable)
        assert denied['isError'] and denied['error']['code'] == 'CONFLICT'
        assert denied['error']['settings_verification']['blocked']
        assert '保留当前任务和已收成果' in denied['error']['next_action']
        # 拒绝后任务仍在原处，没有被静默降级或重复派发。
        status = call('snapshot')
        assert status['status'] == 'running'
        assert status['task_settings']['model'] == 'deepseek-v4.1'
        assert status['completed'] == 0 and status['receipts'] == []

        resumed = call('resume', available_models=unavailable)
        assert resumed['isError'] and resumed['error']['code'] == 'CONFLICT'

        # 宿主清单正常时领取成功，模型与思考强度按发起设置下发，阶段配置不覆盖。
        packet = call('claim', task_id=first['task_id'], agent=first['agent'],
                      available_models=AVAILABLE_MODELS)
        assert not packet.get('isError'), packet
        assert packet['model'] == 'deepseek-v4.1'
        assert packet['reasoning_effort'] == 'off'
        assert packet['dispatch_settings']['verification'] == 'verified'
        assert packet['task_settings_effective']['reasoning_state'] == 'off'
    engine.dispose()


def test_authorization_switches_model_and_zero_issue_release_publishes_original():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    prepare_project(database)
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    base = '/api/drama-mcp/director-run/'
    catalog = AVAILABLE_MODELS + [{'provider': 'deepseek', 'model': 'deepseek-v4.1-pro',
                                   'available': True, 'levels': ['max'], 'supports_off': True,
                                   'supports_auto': True, 'capabilities_known': True}]
    with TestClient(app) as client:
        started = client.post(base + 'start', json={
            'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
            'conversation': 'original-chat', 'request_id': 'authorized',
            'task_settings': {'provider': 'deepseek', 'model': 'deepseek-v4.1',
                              'reasoning_effort': 'off', 'source': 'user'},
            'task_settings_authorization': {
                'target': {'model': 'deepseek-v4.1-pro', 'reasoning_effort': 'max'},
                'scope': 'run', 'source': 'user',
                'expires_at': int(time.time()) + 3600},
            'available_models': catalog}).json()['data']
        run_id = started['run_id']
        assert started['task_settings_effective']['basis'] == 'authorization'
        assert started['task_settings_effective']['model'] == 'deepseek-v4.1-pro'
        assert started['task_settings_authorization']['target']['reasoning_effort'] == 'max'

        # 把该轮替换成零问题放行任务，验证空对象 {} 预检与正式提交都复用原稿。
        with database.transaction() as db:
            row = db.get(Entity, run_id)
            data = dict(row.data)
            data['tasks'] = [{'id': 'release-task', 'phase': 'release', 'name': '原作者自检放行',
                              'outputs': ['design'], 'scope': None, 'agent': 'original-chat',
                              'state': 'running', 'order': 0, 'claimed_at': 1}]
            data['agents'] = {'director': 'original-chat'}
            data['draft'] = [{'design': {'一_逐段连续拍法': [
                {'场段': '场01', '设计单元': [{'单元编号': '单元01', '交接': '原样保留'}]}]}}]
            data['issues'] = []
            data['analysis'] = {'结构版本': '导演分析稿v1', '一_任务与采用依据': {},
                                '二_逐段分析': [{'段': '场01'}]}
            data['document_delivery'] = ['release']
            data.pop('artistic', None)
            data.pop('pause', None)
            data.pop('error', None)
            database.change(row, data, status='running')

        def raw(action, **extra):
            return client.post(f'{base}{run_id}/{action}', json={'conversation': 'original-chat', **extra}).json()

        def call(action, **extra):
            body = raw(action, **extra)
            return body if body.get('isError') else body['data']

        checked = call('check', task_id='release-task', agent='original-chat', result={})
        assert not checked.get('isError'), json.dumps(checked, ensure_ascii=False)
        assert checked['valid'] is True
        status = call('snapshot')
        assert status['status'] == 'running' and status['completed'] == 0

        receipt = call('submit', task_id='release-task', agent='original-chat', result={})
        assert not receipt.get('isError'), receipt
        assert receipt['input_revision'] == 1
        assert receipt['delivery'] in ('document', 'tool')
        status = call('snapshot')
        assert status['status'] == 'released'
        assert status['documents'].get('director_design')
    engine.dispose()
