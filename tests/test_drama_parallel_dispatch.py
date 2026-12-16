"""并行派工与续作：共享审核名额、中断暂停、任务时间线、交稿前检查与开工预览。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.mcp_api import create_router
from backend.drama.pipeline import load_pipeline
from backend.drama.pipeline_production import IMAGE_CHECKS
from backend.drama.pipeline_runs import RUN_KIND, DirectorRuns
from test_drama_production_pipeline import image_pipeline, review_result  # noqa: F401


def memory_database():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    return engine, database


def review_task(task_id, order):
    return {'id': task_id, 'phase': 'review', 'name': '审核', 'outputs': ['逐条审核结论'],
            'scope': None, 'agent': None, 'state': 'ready', 'order': order}


def add_run(database, run_id, created, tasks, *, policy=None, project='project'):
    with database.transaction() as db:
        row = database.add(db, RUN_KIND, {'conversation': 'shared-chat', 'request': {},
                                          'adopted': {'document_id': 'doc', 'revision': 1},
                                          'fingerprint': 'fp', 'steps': {'review': {'name': '审核'}},
                                          'tasks': tasks, 'agents': {},
                                          'policy': policy or {'reviewer_capacity': 1}},
                           status='running', parent=project, id=run_id)
        row.created = created
    return run_id


def load(database, *run_ids):
    with database.transaction() as db:
        return {run_id: json.loads(json.dumps(db.get(Entity, run_id).data)) for run_id in run_ids}


def review_agents(data):
    return [task['agent'] for task in data['tasks']
            if task['agent'] and task['state'] in ('ready', 'running')]


def assignable_review_tasks(data):
    return [task for task in data['tasks']
            if task['phase'] in {'review', 'world_review', 'production_review', 'production_evidence_review'}
            and task['state'] in ('ready', 'running')]


def test_review_capacity_is_shared_across_runs_and_refilled_after_completion():
    engine, database = memory_database()
    runs = DirectorRuns(SimpleNamespace(db=database), {'review': {'concurrent_reviewers': 2}})
    add_run(database, 'run-a', 1.0, [review_task('a1', 0), review_task('a2', 1)])
    add_run(database, 'run-b', 2.0, [review_task('b1', 0), review_task('b2', 1)])
    with database.transaction() as db:
        runs._review_queue(db)

    rows = load(database, 'run-a', 'run-b')
    assigned = review_agents(rows['run-a']) + review_agents(rows['run-b'])
    assert len(set(assigned)) == 2                 # 总量不超过并发审核员上限
    assert set(review_agents(rows['run-a']))       # 先到先分
    assert not set(review_agents(rows['run-b']))   # 名额已满的轮次等待
    for task in assignable_review_tasks(rows['run-a']):
        assert task['agent'] and isinstance(task['assigned_at'], int)

    # 一个审核任务收稿后实际空出名额，等待中的轮次补位。
    with database.transaction() as db:
        row = db.get(Entity, 'run-a')
        data = json.loads(json.dumps(row.data))
        data['tasks'][0].update(state='received', received_at=10,
                                receipt={'task_id': 'a1', 'phase': 'review', 'receipt_id': 'r-a1'})
        database.change(row, data)
        runs._review_queue(db)

    rows = load(database, 'run-a', 'run-b')
    agents = set(review_agents(rows['run-a']) + review_agents(rows['run-b']))
    assert len(agents) == 2
    assert rows['run-b']['tasks'][0]['agent']
    assert not rows['run-b']['tasks'][1]['agent']
    for agent in agents:
        assert sum(task['agent'] == agent for data in rows.values()
                   for task in assignable_review_tasks(data)) <= 1

    # 没有变化时不重复写回，任务和审核员保持稳定。
    before = load(database, 'run-a', 'run-b')
    with database.transaction() as db:
        runs._review_queue(db)
    assert load(database, 'run-a', 'run-b') == before
    engine.dispose()


def make_pause_run(database, run_id, tasks, *, created=1.0):
    with database.transaction() as db:
        database.add(db, RUN_KIND, {'conversation': 'pause-chat',
                                    'request': {'episode_id': 'episode'},
                                    'adopted': {'document_id': 'doc', 'revision': 1},
                                    'fingerprint': 'fp',
                                    'steps': {'production': {'name': '转分镜'}},
                                    'tasks': tasks, 'agents': {'director': 'original-author'},
                                    'policy': {'reviewer_capacity': 1}},
                     status='running', parent='project', id=run_id)
    return run_id


def pause_task(task_id, phase, state):
    return {'id': task_id, 'phase': phase, 'name': phase, 'outputs': ['产物'], 'scope': None,
            'agent': 'original-author', 'state': state, 'order': 0, 'claimed_at': 100}


def test_fail_records_reason_and_resume_restores_only_the_paused_task():
    engine, database = memory_database()
    definition = {'review': {'concurrent_reviewers': 2}}
    runs = DirectorRuns(SimpleNamespace(db=database), definition)
    make_pause_run(database, 'run-pause', [pause_task('t1', 'production', 'running'),
                                           pause_task('t2', 'design', 'running')])

    runs.fail('run-pause', 'pause-chat', {'task_id': 't1', 'error': '用户手动停止',
                                          'reason_kind': 'user_stop'})
    view = runs.snapshot('run-pause', 'pause-chat')
    assert view['status'] == 'paused'
    assert view['pause']['kind'] == 'user_stop'
    assert view['pause']['message'] == '用户手动停止'
    assert view['pause']['task_id'] == 't1'
    with database.transaction() as db:
        assert db.get(Entity, 'run-pause').status == 'paused'

    resumed = runs.resume('run-pause', 'pause-chat')
    assert resumed['status'] == 'running' and resumed['pause'] is None
    tasks = {task['task_id']: task for task in resumed['timeline']}
    assert tasks['t1']['state'] == 'ready' and tasks['t1']['agent'] == 'original-author'
    assert tasks['t2']['state'] == 'running'   # 其他仍在执行的任务不动

    # 非法原因按未知处理，仍保留暂停记录。
    make_pause_run(database, 'run-unknown', [pause_task('u1', 'production', 'running')])
    runs.fail('run-unknown', 'pause-chat', {'task_id': 'u1', 'error': '没有原因'})
    assert runs.snapshot('run-unknown', 'pause-chat')['pause']['kind'] == 'unknown'
    engine.dispose()


@pytest.fixture
def director_harness():
    engine, database = memory_database()
    root = Path(__file__).resolve().parents[1]
    script = (root / 'doc/实测结果/2026-11-14_蒲公英女孩_平台项目/01/剧本.md').read_text(encoding='utf-8')
    definition = load_pipeline().export()
    director = definition['director']
    stage_ids = [director[key] for key in ('ideas', 'analysis', 'design', 'review')]
    stage_ids += [director['artistic'][key] for key in ('explore', 'text')]
    relevant = {step['id']: step for step in definition['steps'] if step['id'] in stage_ids}
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '并行派工试验', 'format': '横屏'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='episode', parent='project')
        database.add(db, 'drama_source_document', {'title': '试验原文', 'revision': 1,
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
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    common = {'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
              'conversation': 'parallel-chat', 'request_id': 'first'}
    with TestClient(app) as client:
        started = client.post('/api/drama-mcp/director-run/start', json=common).json()['data']
        yield SimpleNamespace(database=database, client=client, common=common, started=started,
                              definition=definition, base='/api/drama-mcp/director-run/')
    engine.dispose()


def test_repeated_start_reuses_the_same_run_without_duplicate_dispatch(director_harness):
    harness = director_harness
    client, base, common = harness.client, harness.base, harness.common
    before = runs_count(harness.database)

    again = client.post(base + 'start', json={**common, 'request_id': 'second'}).json()['data']
    assert again['run_id'] == harness.started['run_id'] and again.get('reused') is True
    assert runs_count(harness.database) == before

    # 不同对话不合并。
    other = client.post(base + 'start', json={**common, 'conversation': 'another-chat',
                                              'request_id': 'third'}).json()['data']
    assert other['run_id'] != harness.started['run_id'] and not other.get('reused')
    assert runs_count(harness.database) == before + 1

    # 暂停中的原轮次继续沿用，不重新建行、不重置任务。
    task = harness.started['active'][0]
    claimed = client.post(f"{base}{harness.started['run_id']}/claim",
                          json={**common, 'task_id': task['task_id']}).json()
    assert claimed['ok'], claimed
    reply = client.post(f"{base}{harness.started['run_id']}/fail",
                        json={**common, 'task_id': task['task_id'], 'error': '用户停止',
                              'reason_kind': 'user_stop'}).json()
    assert reply['ok']
    paused = client.post(base + 'start', json={**common, 'request_id': 'fourth'}).json()['data']
    assert paused['run_id'] == harness.started['run_id'] and paused.get('reused') is True
    assert paused['status'] == 'paused' and paused['pause']['kind'] == 'user_stop'
    assert runs_count(harness.database) == before + 1


def runs_count(database):
    with database.transaction() as db:
        return len(database.list(db, RUN_KIND, 'project'))


def test_preview_returns_start_plan_without_creating_a_run(director_harness):
    harness = director_harness
    before = runs_count(harness.database)
    # 预览不要求提交编号，也不落任何行。
    preview = harness.client.post(harness.base + 'start', json={
        'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
        'conversation': 'preview-chat', 'preview_only': True}).json()
    assert preview['ok'], preview
    data = preview['data']
    assert data['preview'] is True and data['status'] == 'ready'
    assert data['episode_no'] == 1
    assert data['adopted'] == {'document_id': 'adopted', 'revision': 1}
    assert data['dispatch'] == {'write': 'per_scene', 'review': 'per_segment',
                                'write_label': '逐场', 'review_label': '按段'}
    assert [item['id'] for item in data['chain']][:2] == ['director', 'world']
    assert data['missing'] == []
    assert runs_count(harness.database) == before
    # 缺项时汇报等待而不是建轮。
    waiting = harness.client.post(harness.base + 'start', json={
        'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'missing',
        'conversation': 'preview-chat', 'preview_only': True}).json()
    assert waiting.get('isError') or waiting['data']['status'] == 'waiting'
    assert runs_count(harness.database) == before


def test_check_validates_like_submit_without_changing_the_run(director_harness):
    harness = director_harness
    client, base, common = harness.client, harness.base, harness.common
    run_id = harness.started['run_id']
    task_id = harness.started['active'][0]['task_id']
    packet = client.post(f'{base}{run_id}/claim', json={**common, 'task_id': task_id}).json()['data']
    assert packet['phase'] == 'ideas'

    def check(payload):
        return client.post(f'{base}{run_id}/check', json={**common, 'task_id': task_id,
                                                          'agent': packet['agent'], **payload}).json()

    def run_data():
        with harness.database.transaction() as db:
            return json.loads(json.dumps(db.get(Entity, run_id).data))

    before = run_data()
    invalid = check({'result': {'错误的交付项': {}}})
    assert invalid.get('isError') and invalid['error']['code'] == 'INVALID_ARGUMENT', invalid
    assert check({'result': {'错误的交付项': {}}, 'agent': 'other-agent'}).get('isError')
    other_chat = client.post(f'{base}{run_id}/check', json={'conversation': 'other-chat', 'task_id': task_id,
                                                            'agent': packet['agent'],
                                                            'result': {'错误的交付项': {}}}).json()
    assert other_chat.get('isError')
    assert run_data() == before      # 检查不改轮次数据、不写回执、不推进流程

    plan = {'schema': 'artistic_creation_plan.v1',
            'project': {'name': '并行派工试验', 'episode': 1, 'script_version': 1, 'scope': '整集'},
            'overall_conception': '初版',
            'creation_plans': [{'creation_id': 'AC-001',
                                'location': {'scene': '场01', 'start_anchor': '开始', 'end_anchor': '结束'},
                                'basis': '采用剧本', 'conception': '道具交接', 'decision': 'primary'}],
            'combinations': [], 'conflicts': [], 'unresolved_conditions': []}
    checked = check({'result': plan})
    assert checked['ok'], checked
    assert checked['data']['valid'] is True
    assert checked['data']['checked']['phase'] == 'ideas'
    assert checked['data']['checked']['task_id'] == task_id
    assert run_data() == before
    received = client.post(f'{base}{run_id}/submit', json={**common, 'task_id': task_id,
                                                           'agent': packet['agent'],
                                                           'result': plan}).json()
    assert received['ok'], received
    repeat = client.post(f'{base}{run_id}/check', json={**common, 'task_id': task_id,
                                                        'agent': packet['agent'],
                                                        'result': plan}).json()
    assert repeat['ok'] and repeat['data']['valid'] is True and repeat['data']['received'] is True


def test_short_codes_resolve_for_preview_run_task_and_receipt(director_harness):
    harness = director_harness
    client, base, common = harness.client, harness.base, harness.common
    run_id, run_code = harness.started['run_id'], harness.started['code']
    task = harness.started['active'][0]
    assert len(run_code) == 6 and len(task['code']) == 6

    # 预览给出采用的集与稿件的短编号，且不建轮次。
    preview = client.post(base + 'start', json={
        'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
        'conversation': 'preview-chat', 'preview_only': True}).json()['data']
    assert len(preview['episode_code']) == 6 and len(preview['adopted_code']) == 6

    # 轮次编号可用短编号读取同一轮次。
    snapshot = client.post(f'{base}{run_code}/snapshot', json=common).json()
    assert snapshot['ok'], snapshot
    assert snapshot['data']['run_id'] == run_id and snapshot['data']['code'] == run_code

    # 任务编号可用短编号领取，返回的包同时带轮次和任务短编号。
    packet = client.post(f'{base}{run_id}/claim', json={**common, 'task_id': task['code']}).json()
    assert packet['ok'], packet
    assert packet['data']['task_id'] == task['task_id']
    assert packet['data']['task_code'] == task['code'] and packet['data']['run_code'] == run_code

    # 旧长编号继续有效，检查模式也能用短任务编号。
    by_long = client.post(f'{base}{run_id}/snapshot', json=common).json()
    assert by_long['ok'] and by_long['data']['code'] == run_code
    invalid = client.post(f'{base}{run_id}/check', json={**common, 'task_id': task['code'],
                                                         'agent': packet['data']['agent'],
                                                         'result': {'错误的交付项': {}}}).json()
    assert invalid.get('isError') and invalid['error']['code'] == 'INVALID_ARGUMENT'
    unknown = client.post(f'{base}ABCDEF/snapshot', json=common).json()
    assert unknown.get('isError') and unknown['error']['code'] == 'NOT_FOUND'


def test_view_timeline_queue_and_console_reflect_real_receipts(image_pipeline):  # noqa: F811
    pipe = image_pipeline
    run = pipe.start('image_prepare', 'timeline-run', image_plan_document_id='plan')
    task = pipe.claim(run)
    view = pipe.action(run, 'snapshot')
    production = next(item for item in view['timeline'] if item['task_id'] == task['task_id'])
    assert production['phase'] == 'production' and production['state'] == 'running'
    assert production['claimed_at'] and 'received_at' not in production
    assert view['pause'] is None
    assert view['queue']['reviewer_limit'] == 2 and view['queue']['reviewer_capacity'] == 3

    result = {'requests': [{'segment_id': pipe.segments['S01'], 'shot': 'S01', 'frame': 1, 'image_no': 'S01',
                            'type': '场景', 'cat1': '场景', 'need': '正式画面', 'desc': '山顶',
                            'gen_mode': 'text_to_image', 'gen_prompt': '山顶', 'camera': pipe.camera,
                            '图号绑定表': [],
                            '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'} for name in IMAGE_CHECKS},
                            '路线记录': {'category': 'G', 'world_tier': '四档', 'skill': '文生图',
                                         'reason': '空场'}}],
              'waiting': []}
    receipt = pipe.submit(run, task, result)
    view = pipe.action(run, 'snapshot')
    production = next(item for item in view['timeline'] if item['task_id'] == task['task_id'])
    assert production['state'] == 'received' and production['received_at']
    reviews = [item for item in view['timeline'] if item['phase'] == 'production_review']
    assert reviews and all(item['agent'] and isinstance(item['assigned_at'], int) for item in reviews)
    assert view['queue']['active_reviewers'] >= 1

    review_task_packet = pipe.claim(run)
    assert review_task_packet['phase'] == 'production_review'
    review_view = pipe.action(run, 'snapshot')
    review_entry = next(item for item in review_view['timeline']
                        if item['task_id'] == review_task_packet['task_id'])
    assert review_entry['claimed_at'] and review_entry['state'] == 'running'
    review_receipt = pipe.submit(run, review_task_packet, review_result(review_task_packet))

    with pipe.db.transaction() as db:
        overview = pipe.stage_reviews.harness_reviews.console_overview(db, 'p', 'native-chat')
    row = next(item for item in overview if item['run_id'] == run['run_id'])
    assert row['pause'] is None
    assert row['queue']['reviewer_capacity'] == 3 and row['queue']['reviewer_limit'] == 2
    assert {'production', 'production_review'} <= {item['phase'] for item in row['received_range']}
    assert any(item['received_at'] for item in row['received_range'])
    assert row['last_receipt'] == {'task_id': review_task_packet['task_id'], 'phase': 'production_review',
                                   'receipt_id': review_receipt['receipt_id']}
    assert row['project_write'] is None      # 未放行前没有项目写入结果
    release = pipe.claim(run)
    assert release['phase'] == 'production_release'
    pipe.submit(run, release, {'candidate': release['candidate'], 'self_checked': True, 'resolutions': {}})
    finished = pipe.action(run, 'snapshot')
    assert finished['status'] == 'released'
    with pipe.db.transaction() as db:
        overview = pipe.stage_reviews.harness_reviews.console_overview(db, 'p', 'native-chat')
    row = next(item for item in overview if item['run_id'] == run['run_id'])
    assert row['received_range'] and row['last_receipt']['phase'] == 'production_release'
    assert isinstance(row['project_write'], list)   # 已放行才给项目写入结果
    assert row['status'] == '已放行'


def test_writer_reassignment_preserves_original_and_allows_author_check(director_harness):
    h = director_harness
    run = h.started['run_id']
    task = h.started['active'][0]['task_id']

    def call(action, **values):
        return h.client.post(f'{h.base}{run}/{action}',
                             json={**h.common, 'task_id': task, **values}).json()

    def sequence():
        with h.database.transaction() as db:
            return db.get(Entity, run).version

    original = call('claim')['data']
    seq = sequence()
    change = dict(reassign_to='new-writer', reason='原会话已删除', expected_sequence=seq)
    assert call('claim', conversation=original['agent'], **change).get('isError')
    packet = call('claim', **change)
    assert packet.get('ok'), packet
    binding = packet['data']['dispatch_binding']
    assert binding['author'] == 'new-writer' and binding['writer_generation'] == 1
    assert call('claim', **{**change, 'reassign_to': 'other'})['isError']
    plan = {'schema': 'artistic_creation_plan.v1',
            'project': {'name': '并行派工试验', 'episode': 1, 'script_version': 1, 'scope': '整集'},
            'overall_conception': '初版',
            'creation_plans': [{'creation_id': 'AC-001',
                                'location': {'scene': '场01', 'start_anchor': '开始', 'end_anchor': '结束'},
                                'basis': '采用剧本', 'conception': '道具交接', 'decision': 'primary'}],
            'combinations': [], 'conflicts': [], 'unresolved_conditions': []}
    # B 口径：原作者仍在授权范围内，改派后迟交不再按身份拒绝，只做预检不占正式回执。
    assert call('check', agent=original['agent'], result=plan)['ok']
    assert call('check', agent='new-writer', result=plan, dispatch_binding=binding)['ok']
    driver = h.common['conversation']
    packet = call('claim', reassign_to=driver, expected_sequence=sequence(), reason='接手自检')
    assert packet.get('ok'), packet
    current = packet['data']['dispatch_binding']
    assert current['writer_generation'] == 2
    assert call('submit', agent=driver, result=plan, dispatch_binding=binding)['isError']
    received = call('submit', agent=driver, result=plan, dispatch_binding=current)
    assert received.get('ok'), received
    assert call('claim', **change)['isError']
    with h.database.transaction() as db:
        saved = next(t for t in db.get(Entity, run).data['tasks'] if t['id'] == task)
        assert saved['original_agent'] == original['agent']
        assert len(saved['writer_changes']) == 2

# ---------------------------------------------------------------- 派工交法、归属与日志（P1）
def test_claim_returns_single_submit_action_and_keeps_dispatch_log(director_harness):
    """HTTP 派工入口只给一个有效交稿动作；领取、预检、收稿与重复通知都有路由日志。"""
    harness = director_harness
    client, base, common = harness.client, harness.base, harness.common
    run_id = harness.started['run_id']
    task_id = harness.started['active'][0]['task_id']

    def call(action, **values):
        return client.post(f'{base}{run_id}/{action}',
                           json={**common, 'task_id': task_id, **values}).json()

    packet = call('claim', turn_id='turn-9', plugin_version='plugin-1.6.2')
    assert packet.get('ok'), packet
    data = packet['data']
    action = data['submit_action']
    assert action['requires_full_text'] is True
    assert action['accepts_chat_final_reply'] is (action['mode'] == 'document')
    assert data['dispatch_binding']['dispatch_generation'] == 1
    assert data['binding_check']['trigger'] == 'claim'
    assert data['binding_check']['consistent'] is True

    plan = {'schema': 'artistic_creation_plan.v1',
            'project': {'name': '并行派工试验', 'episode': 1, 'script_version': 1,
                        'scope': '整集'},
            'overall_conception': '初版',
            'creation_plans': [{'creation_id': 'AC-001',
                                'location': {'scene': '场01', 'start_anchor': '开始',
                                             'end_anchor': '结束'},
                                'basis': '采用剧本', 'conception': '道具交接',
                                'decision': 'primary'}],
            'combinations': [], 'conflicts': [], 'unresolved_conditions': []}
    checked = call('check', agent=data['agent'], result=plan,
                   delivery_channel='chat_final_reply')
    assert checked.get('ok'), checked
    received = call('submit', agent=data['agent'], result=plan,
                    delivery_channel='tool_submit')
    assert received.get('ok'), received
    receipt = received['data']
    assert receipt['receipt_id']
    # 工具正式收稿成功后，聊天里同稿重复通知只复用原回执，不签发新回执。
    duplicate = call('submit', agent=data['agent'], result=plan,
                     delivery_channel='chat_final_reply',
                     resend_reason='two_entry_notification')
    assert duplicate.get('ok') and duplicate['data']['receipt_id'] == receipt['receipt_id']

    snapshot = client.post(f'{base}{run_id}/snapshot', json=common).json()['data']
    events = [item for item in snapshot['dispatch_log']
              if item['event'] in ('claim', 'submit', 'precheck')]
    assert {item['event'] for item in events} >= {'claim', 'submit'}
    claim_event = next(item for item in events if item['event'] == 'claim')
    assert claim_event['turn_id'] == 'turn-9'
    assert claim_event['plugin_version'] == 'plugin-1.6.2'
    assert 'backend_version' in claim_event and 'delivery_channel' in claim_event
    submit_events = [item for item in events if item['event'] == 'submit']
    assert any(item['result'] == 'accepted' for item in submit_events)
    assert any(item['result'] == 'duplicate'
               and item['resend_reason'] == 'two_entry_notification'
               for item in submit_events)
    assert 'length' in claim_event and 'raw_fingerprint' in claim_event
