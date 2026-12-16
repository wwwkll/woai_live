import copy
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.mcp_api import create_router
from backend.drama.mcp_stdio import Bridge, handle
from backend.drama.pipeline import Pipeline, load_pipeline
from backend.drama.pipeline_runs import check_result, review_groups
from backend.drama.service import DramaError


def test_mcp_and_harness_discover_the_same_skills_for_their_task():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '测试项目', 'style': '悬疑'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, parent='project', id='episode')
        database.add(db, 'drama_source_document', {'title': '原文', 'revision': 1, 'line_count': 3, 'body': '甲\n乙\n丙'},
                     parent='project', id='source')
        database.add(db, 'drama_creation_task', {'project_id': 'project', 'episode_id': 'episode',
                                                 'stage': '写剧本', 'status': 'active'}, 'active', id='task')
        for title in ('小说正文转剧本', '小说正文转剧本审核'):
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                      'body': '## 2.1 覆盖\n检查是否完整。'})
        skills = {
            'common': {'stage_scope': []},
            'script-only': {'stage_scope': ['写剧本'], 'scope_mode': 'categories', 'categories': ['悬疑']},
            'director-only': {'stage_scope': ['导演设计']},
            'other-genre': {'stage_scope': ['写剧本'], 'scope_mode': 'categories', 'categories': ['都市']},
            'draft': {'skill_status': 'draft'},
            'disabled': {'skill_status': 'disabled'},
        }
        for key, fields in skills.items():
            database.add(db, 'drama_knowledge_item', {
                'kind': 'rule', 'type': 'skill', 'title': key, 'skill_id': key, 'revision': 2,
                'body': f'---\ndescription: "适用说明 {key}"\n---\n# 方法\n\n只在读取时返回的正文', **fields,
            }, id=f'row-{key}')

    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    prefix = '/api/drama-mcp'
    scope = {'project_id': 'project', 'episode_id': 'episode', 'conversation': 'chat'}
    with TestClient(app) as client:
        def call(endpoint, payload):
            response = client.post(prefix + endpoint, json=payload).json()
            assert response.get('ok'), response
            return response['data']

        bridge = Bridge.__new__(Bridge)
        bridge.http, bridge.token = client, 'test'
        reply = handle(bridge, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                       'params': {'name': 'skill', 'arguments': {'action': 'list', 'creation_task_id': 'task'}}})
        mcp_items = json.loads(reply['result']['content'][0]['text'])['data']['skills']
        assert {item['skill_id'] for item in mcp_items} == {'common', 'script-only'}
        assert all('body' not in item and 'content' not in item for item in mcp_items)
        explicit = call('/skill', {'action': 'list', 'project_id': 'project', 'stage': '写剧本'})
        assert explicit['skills'] == mcp_items
        director = call('/skill', {'action': 'list', 'project_id': 'project', 'stage': '导演设计'})
        assert {item['skill_id'] for item in director['skills']} == {'common', 'director-only'}
        administrative = call('/skill', {'action': 'list', 'status': 'all'})
        assert {item['skill_id'] for item in administrative['skills']} == set(skills) - {'disabled', 'draft'}
        restricted = call('/skill', {'action': 'list', 'creation_task_id': 'task', 'status': 'all'})
        assert restricted['skills'] == mcp_items
        wrong_stage = client.post(prefix + '/skill', json={'action': 'list', 'creation_task_id': 'task',
                                                         'stage': '导演设计'}).json()
        assert wrong_stage['error']['code'] == 'SCOPE_MISMATCH'
        hidden = client.post(prefix + '/skill', json={'action': 'detail', 'creation_task_id': 'task',
                                                     'skill_id': 'director-only'}).json()
        assert hidden['error']['code'] == 'RULE_NOT_APPLICABLE'
        opened = call('/skill', {'action': 'detail', 'creation_task_id': 'task', 'skill_id': 'script-only'})
        assert '只在读取时返回的正文' in opened['content']

        run = call('/director-run/start', {**scope, 'stage': 'script', 'request_id': 'first',
                                          'source_document_id': 'source', 'start': 1})
        route = f"/director-run/{run['run_id']}"
        task = {'task_id': run['active'][0]['task_id'], 'agent': run['active'][0]['agent']}
        packet = call(route + '/claim', {**scope, 'task_id': task['task_id']})
        harness_items = [item for item in packet['materials'] if item['kind'] == 'Skill']
        fields = ('skill_id', 'name', 'description', 'stage_scope')
        def metadata(items):
            return {item['skill_id']: {key: item[key] for key in fields} for item in items}
        assert metadata(harness_items) == metadata(mcp_items)
        assert all('body' not in item and 'content' not in item for item in harness_items)
        detail = call(route + '/material', {**scope, **task, 'material_id': 'skill:row-common'})
        assert detail['revision'] == 2 and '只在读取时返回的正文' in detail['content']

        with database.transaction() as db:
            saved = db.get(Entity, run['run_id'])
            old_refs = [{key: value for key, value in item.items()
                         if key not in {'description', 'stage_scope', 'skill_id'}}
                        for item in saved.data['skill_refs']]
            database.change(saved, {**saved.data, 'skill_refs': old_refs})
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'type': 'skill', 'title': '新增技能'})
        packet = call(route + '/claim', {**scope, 'task_id': task['task_id']})
        assert metadata([item for item in packet['materials'] if item['kind'] == 'Skill']) == metadata(mcp_items)
    engine.dispose()


def test_configured_handoff_uses_the_same_workflow_from_mcp_and_http():
    app = FastAPI()
    # With no database here, any attempt to start a transaction fails.
    app.include_router(create_router(SimpleNamespace(db=None, config={})))
    with TestClient(app) as client:
        bridge = Bridge.__new__(Bridge)
        bridge.http = client
        bridge.token = 'test'
        method = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        listed = handle(bridge, method)['result']['tools']
        schema = next(tool['inputSchema'] for tool in listed if tool['name'] == 'query_drama')
        assert 'get_workflow' in schema['properties']['action']['enum']

        action = {'action': 'get_workflow'}
        method.update(method='tools/call', params={'name': 'query_drama', 'arguments': action})
        reply = handle(bridge, method)['result']
        assert reply['isError'] is False
        exported = json.loads(reply['content'][0]['text'])
        assert exported == client.post('/api/drama-mcp/query', json=action).json()

    plan = exported['data']
    dispatch_rule = plan.pop('dispatch_rule')
    assert dispatch_rule['text']
    assert plan == load_pipeline().export()
    assert plan['review']['rounds'] == 1
    assert plan['entries']['from_director']['start_at'] == plan['world']['organize']
    by_id = {step['id']: step for step in plan['steps']}
    assert by_id['director_ideas']['rules'] == ['商业短剧表演与摄影创作 V0.7.2']
    assert by_id['director_draw']['role'] == '平台执行'
    assert by_id['director_explore']['after'] == ['director_draw']
    assert by_id['director_analysis']['after'] == ['director_artwork']
    assert plan['director']['artistic']['draw_count'] == 3
    assert by_id['image_plan']['after'] == ['storyboard_review']
    assert by_id['image_plan']['outputs'] == ['本集素材规划表', '复用关系', '待生成素材', '生成段', '机位档案']
    assert by_id['video_prompt']['after'] == ['keyframe_confirm']


def test_config_validation_and_fingerprint_follow_the_definition():
    original = load_pipeline()
    edited = original.model_dump()
    edited['review']['concurrent_reviewers'] += 1
    edited['steps'][0]['unit'] = '完整场次'
    custom = Pipeline.model_validate(edited).export()
    assert custom['fingerprint'] != original.export()['fingerprint']
    assert custom['steps'][0]['unit'] == '完整场次'

    wrong_dependency = copy.deepcopy(edited)
    wrong_dependency['steps'][0]['after'] = ['director']
    with pytest.raises(ValidationError, match='未排在前面'):
        Pipeline.model_validate(wrong_dependency)

    wrong_entry = copy.deepcopy(edited)
    wrong_entry['entries']['from_script']['satisfied'] = []
    with pytest.raises(ValidationError, match='缺少必须已完成的前置工序'):
        Pipeline.model_validate(wrong_entry)


def test_prepare_workflow_checks_real_source_and_adopted_script():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    with database.transaction() as db:
        database.add(db, 'drama_project', {}, id='project')
        database.add(db, 'drama_project', {}, id='other')
        database.add(db, 'drama_episode', {}, parent='project', id='episode')
        database.add(db, 'drama_source_document', {'revision': 2, 'line_count': 3, 'body': '甲\n乙\n丙'},
                     parent='project', id='source')
        database.add(db, 'drama_document', {'episode_id': 'episode', 'type': 'script', 'draft': '采用剧本',
                                            'revision': 4}, parent='episode', id='script')
        for identifier, title in [('script_rule', '小说正文转剧本'), ('explore', '商业短剧表演与摄影创作 V0.7.2'),
                                  ('design', '剧本转导演设计（2.5艺术整合版）'),
                                  ('review', '导演设计规则审核（2.5艺术整合版）')]:
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                      'revision': 2, 'body': '规则正文'}, id=identifier)

    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    with TestClient(app) as client:
        action = {'action': 'prepare_workflow', 'project_id': 'project', 'episode_id': 'episode'}
        missing = client.post('/api/drama-mcp/query', json=action).json()['data']
        assert missing['start_at'] is None and len(missing['missing']) == 1

        source = client.post('/api/drama-mcp/query', json={**action, 'document_id': 'source',
                                                            'start': 2, 'end': 3}).json()['data']
        assert source['start_name'] == '写剧本'
        assert source['adopted'] == {'document_id': 'source', 'revision': 2, 'start': 2, 'end': 3}

        script_params = {**action, 'script_document_id': 'script'}
        script = client.post('/api/drama-mcp/query', json=script_params).json()['data']
        assert script['start_name'] == '艺术创作第一轮'
        assert script['adopted'] == {'document_id': 'script', 'revision': 4}
        assert script['missing'] == []
        assert [(rule['knowledge_id'], rule['revision']) for rule in script['rules']] == [
            ('explore', 2), ('design', 2), ('review', 2)]

        stale = client.post('/api/drama-mcp/query', json={**script_params, 'revision': 3}).json()['data']
        assert stale['current_revision'] == 4 and stale['start_at'] is None

        wrong_scope = client.post('/api/drama-mcp/query', json={
            **script_params, 'project_id': 'other'}).json()
        assert wrong_scope['error']['code'] == 'SCOPE_MISMATCH'

        with database.transaction() as db:
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': '商业短剧表演与摄影创作 V0.7.2',
                                                      'body': '重复规则正文'}, id='duplicate')
        ambiguous = client.post('/api/drama-mcp/query', json=script_params).json()['data']
        assert ambiguous['start_at'] == 'director_ideas'
        assert ambiguous['missing'] == ['《商业短剧表演与摄影创作 V0.7.2》有多条启用记录，需明确采用版本']
    engine.dispose()


MARKED_RULE = ('【全局说明段开始】\n## 1.1 任务\n通用说明。\n【全局说明段结束】\n'
               '【A段开始】\n## 2.1 范围\n审范围。\n## 2.2 版本\n审版本。\n【A段结束】\n'
               '【B段开始】\n## 3.1 画面\n审画面。\n【B段结束】')


def rule(body, title='分镜稿最后检查', revision=3):
    return {'knowledge_id': 'rule-row', 'title': title, 'revision': revision, 'body': body}


def test_pipeline_config_declares_dispatch_defaults_and_rejects_unknown_values():
    pipeline = load_pipeline()
    exported = pipeline.export()
    assert exported['dispatch'] == {'storyboard': 'per_scene', 'review': 'per_segment'}
    data = pipeline.model_dump(mode='json')
    data['dispatch'] = {'storyboard': 'whole_episode', 'review': 'full'}
    changed = Pipeline.model_validate(data).export()
    assert changed['dispatch'] == {'storyboard': 'whole_episode', 'review': 'full'}
    assert changed['fingerprint'] != exported['fingerprint']
    for bad in ({'storyboard': 'episode', 'review': 'per_segment'},
                {'storyboard': 'per_scene', 'review': 'per_clause'},
                {'storyboard': 'per_scene', 'review': 'per_segment', 'extra': 'x'}):
        with pytest.raises(ValidationError):
            Pipeline.model_validate({**data, 'dispatch': bad})


def test_marked_rule_dispatches_one_task_per_segment_with_shared_global_text():
    groups = review_groups([rule(MARKED_RULE)])
    assert [(group['number'], group['numbers']) for group in groups] == [
        ('A', ['2.1', '2.2']), ('B', ['3.1'])]
    assert groups[0]['id'] == 'rule-row:A' and groups[0]['rule'] == '分镜稿最后检查'
    assert '通用说明' in groups[0]['body'] and '审范围' in groups[0]['body']
    assert '审画面' not in groups[0]['body']
    assert groups[0]['shared'] == '## 1.1 任务\n通用说明。'
    assert groups[1]['body'] == '## 1.1 任务\n通用说明。\n\n## 3.1 画面\n审画面。'
    full = review_groups([rule(MARKED_RULE)], granularity='full')
    assert len(full) == 1 and full[0]['number'] == '全篇'
    assert full[0]['numbers'] == ['2.1', '2.2', '3.1']


def test_shared_global_clauses_are_judged_in_first_segment():
    body = ('【全局说明段开始】\n## 2.9 共用判断\n共用判断要求。\n【全局说明段结束】\n'
            '【A段开始】\n## 2.1 范围\n审范围。\n【A段结束】\n'
            '【B段开始】\n## 3.1 画面\n审画面。\n【B段结束】')
    groups = review_groups([rule(body)])
    assert [(group['number'], group['numbers']) for group in groups] == [
        ('A', ['2.9', '2.1']), ('B', ['3.1'])]
    assert '共用判断要求' in groups[0]['body']


def test_unmarked_rule_reviews_whole_once_and_section_filter_runs_before_grouping():
    plain = rule('## 2.1 场景\n审场景。\n## 2.2 台词\n审台词。')
    groups = review_groups([plain])
    assert len(groups) == 1
    assert groups[0]['number'] == '全篇' and groups[0]['numbers'] == ['2.1', '2.2']
    assert groups[0]['body'] == plain['body']
    sections = rule('## 1.3 判断\n审判断。\n## 1.6 常见错误\n审常见错误。\n'
                    '## 1.7 摆位\n审摆位。\n## 1.4 交付\n不审交付。')
    selected = review_groups([sections], sections=['1.3', '1.6'])
    assert len(selected) == 1 and selected[0]['numbers'] == ['1.3', '1.6']
    assert '审判断' in selected[0]['body'] and '审摆位' not in selected[0]['body']
    assert '不审交付' not in selected[0]['body']


def test_grouped_review_requires_every_clause_verdict_and_a_covering_issue_clause():
    groups = review_groups([rule(MARKED_RULE)])
    task = {'phase': 'production_review', 'clause': groups[0], 'scope': None}
    passing = {'clause': 'A', 'verdict': 'pass', 'reason': '已核对',
               'clauses': [{'number': '2.1', 'verdict': 'pass', 'reason': '符合'},
                           {'number': '2.2', 'verdict': 'pass', 'reason': '符合'}], 'issues': []}
    assert check_result(task, passing, {}) is None
    with pytest.raises(DramaError):
        check_result(task, {**passing, 'clauses': passing['clauses'][:1]}, {})
    with pytest.raises(DramaError):
        check_result(task, {**passing, 'verdict': 'issues'}, {})
    issue = {'clause': '2.1', 'location': '场01', 'evidence': '漏字段', 'change': '补回字段'}
    failed = {**passing, 'verdict': 'issues', 'issues': [issue],
              'clauses': [{'number': '2.1', 'verdict': 'issues', 'reason': '漏字段'},
                          {'number': '2.2', 'verdict': 'pass', 'reason': '符合'}]}
    assert check_result(task, failed, {}) is None
    with pytest.raises(DramaError):
        check_result(task, {**failed, 'issues': [{key: value for key, value in issue.items() if key != 'clause'}]}, {})
    with pytest.raises(DramaError):
        check_result(task, {**failed, 'issues': [{**issue, 'clause': '9.9'}]}, {})
