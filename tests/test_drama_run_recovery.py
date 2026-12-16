"""运行恢复后端到端用例：长稿恢复查询、接管与交接、研发验收、旧回执纠正与缺料等待。

全部使用隔离 SQLite，不连生产库、不依赖固定端口；大数据量场景用仿真实体验证查询路径。
"""
import asyncio
import importlib.util
import json

import time
from copy import deepcopy

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama import pipeline_runs as runs_module
from backend.drama.mcp_api import create_router
from backend.drama.pipeline_runs import ACCEPTANCE_KIND, RUN_KIND, DirectorRuns
from backend.drama.service import DramaError, DramaService

ROOT = Path(__file__).resolve().parents[1]
TASK_PHASE_REVIEW = 'production_review'


def memory_database():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    return engine, database


def director(database, reviewers=1, *, project_lookup=False, definition=None, diagnostics=None):
    mcp = SimpleNamespace(db=database)
    if diagnostics is not None:
        mcp.diagnostics = diagnostics
    if project_lookup:
        def find_project(db, project_id):
            row = db.get(Entity, project_id)
            if row is None or row.kind != 'drama_project':
                raise DramaError('NOT_FOUND', '项目不存在', 404)
            return row
        mcp._project = find_project
    return DirectorRuns(mcp, definition or {'review': {'concurrent_reviewers': reviewers}})


class CaptureDiagnostics:
    """测试用控制日志出口：记录派工事件，不写文件、不碰数据库。"""

    def __init__(self):
        self.events = []

    def emit(self, kind, **fields):
        self.events.append({'kind': kind, 'fields': fields})

    def of_kind(self, kind):
        return [item['fields'] for item in self.events if item['kind'] == kind]



def review_task(task_id, *, agent='reviewer-1', state='running', order=0, numbers=('1.1',),
                receipt=None, result=None):
    task = {'id': task_id, 'phase': TASK_PHASE_REVIEW, 'name': '审核', 'outputs': ['逐条审核结论'],
            'scope': None, 'agent': agent, 'state': state, 'order': order,
            'clause': {'id': 'clause-' + task_id, 'number': '全篇', 'numbers': list(numbers),
                       'body': '审核条款'}}
    if state != 'ready':
        task['claimed_at'] = 1
    if receipt is not None:
        task['receipt'] = receipt
        task['fingerprint'] = 'old-fingerprint'
        task['result'] = result or {'clause': '全篇', 'verdict': 'pass', 'issues': [],
                                    'reason': '原回执依据', 'clauses': [
                                        {'number': number, 'verdict': 'pass', 'reason': '原回执依据'}
                                        for number in numbers]}
    return task


def review_run_data(*, tasks=None, conversation='chat', episode_id='episode', stage='script',
                    document_id='doc', revision=1, author='author-1', numbers=('1.1',)):
    return {
        'conversation': conversation,
        'request': {'episode_id': episode_id, 'project_id': 'project'},
        'adopted': {'document_id': document_id, 'revision': revision},
        'fingerprint': 'fp',
        'production_stage': stage,
        'inputs': {'review_stage': '写剧本'},
        'steps': {
            'production': {'id': 'production', 'name': '写剧本', 'outputs': ['body'], 'rules': [],
                           'instructions': '执行本项'},
            'production_review': {'id': 'production_review', 'name': '内容审核', 'outputs': ['逐条审核结论'],
                                  'rules': [], 'instructions': '执行本项'},
            'production_release': {'id': 'production_release', 'name': '原作者自检', 'outputs': ['body'],
                                   'rules': [], 'instructions': '执行本项'},
        },
        'agents': {'production': author},
        'tasks': tasks if tasks is not None else [review_task('rv1', numbers=numbers)],
        'clauses': [{'id': 'clause-rv1', 'number': '全篇', 'numbers': list(numbers), 'body': '审核条款'}],
        'issues': [], 'document_delivery': [], 'policy': {'reviewer_capacity': 1},
        'production_draft': {'body': '正式稿'}, 'dispatch': {'write': 'per_scene', 'review': 'per_segment'},
        'rules': {}, 'project': {'name': '项目'}, 'reasoning_effort': 'off',
    }


def add_run(database, run_id, data, *, created=1.0, project='project', status='running'):
    with database.transaction() as db:
        row = database.add(db, RUN_KIND, data, status=status, parent=project, id=run_id)
        row.created = created
    return run_id


def run_data(database, run_id):
    with database.transaction() as db:
        return json.loads(json.dumps(db.get(Entity, run_id).data))


def run_status(database, run_id):
    with database.transaction() as db:
        return db.get(Entity, run_id).status


def review_submission(numbers, *, verdict='pass', reason='逐条对照实际稿件核对', correction_id=None):
    result = {'clause': '全篇', 'verdict': verdict, 'issues': [],
              'reason': reason,
              'clauses': [{'number': number, 'verdict': 'pass', 'reason': '%s：对照实际稿件核对' % number}
                          for number in numbers]}
    if correction_id:
        result['correction_id'] = correction_id
    return result


# ------------------------------------------------------------------ B3 恢复查询

def test_large_body_recovery_queries_sort_only_narrow_columns():
    engine, database = memory_database()
    # 约 1.3 万条实体模拟库中已有大量素材与稿件；只有少数运行轮次带大篇幅正文。
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
        for index in range(13000):
            database.add(db, 'drama_document', {'title': '素材%d' % index, 'draft': '正文'},
                         id='filler-%05d' % index, parent='project')
    big = '第1场 山顶\n' + ('长稿正文' * 50000)
    for index in range(4):
        data = review_run_data(tasks=[review_task('big-%d' % index)])
        data['script'] = big
        add_run(database, 'big-run-%d' % index, data, created=float(index))
    runs = director(database)

    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        with database.transaction() as db:
            stats = runs._review_stats(db)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    # 审核容量仍按全部有效轮次统一计算。
    assert stats['reviewer_limit'] == 1
    ordered = [item for item in statements if 'ORDER BY entities.created' in item]
    assert ordered, statements
    assert all('entities.data' not in item for item in ordered), ordered
    assert all('ORDER BY entities.data' not in item for item in statements)
    fetched = [item for item in statements if 'entities.id IN (' in item]
    assert fetched and all('ORDER BY' not in item for item in fetched)


def test_review_queue_and_image_owners_keep_order_without_row_sorting():
    engine, database = memory_database()
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    runs = director(database, reviewers=2)
    add_run(database, 'run-a', review_run_data(tasks=[review_task('a1', state='ready', numbers=('1.1', '1.2'))]),
            created=1.0)
    add_run(database, 'run-b', review_run_data(tasks=[review_task('b1', state='ready', numbers=('2.1',))]),
            created=2.0)
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        with database.transaction() as db:
            runs._review_queue(db)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert not any('ORDER BY entities.data' in item for item in statements)
    ordered = [item for item in statements if 'ORDER BY entities.created' in item]
    assert ordered and all('entities.data' not in item for item in ordered)
    assigned = [task['agent'] for run_id in ('run-a', 'run-b') for task in run_data(database, run_id)['tasks']
                if task['agent']]
    assert len(set(assigned)) == 2 and len(assigned) == 2


def test_video_prompt_candidates_use_created_desc_then_primary_key():
    engine, database = memory_database()
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    runs = director(database)
    for index, created in enumerate((1.0, 3.0, 2.0)):
        data = review_run_data(conversation='chat', episode_id='episode')
        data['production_stage'] = 'video_prompt'
        data['request']['segment_id'] = 'segment-1'
        add_run(database, 'video-%d' % index, data, created=created)
    with database.transaction() as db:
        rows = runs._video_prompt_candidates(db, 'project', 'chat', 'segment-1')
        assert [row.id for row in rows] == ['video-1', 'video-2', 'video-0']
        assert rows[0].data['production_stage'] == 'video_prompt'


def test_image_review_owners_separate_two_episodes_across_ten_groups(tmp_path):
    path = tmp_path / 'recovery.db'
    engine = create_engine('sqlite:///%s' % path)
    Base.metadata.create_all(engine)
    writer = Database.__new__(Database)
    writer.factory = sessionmaker(engine, expire_on_commit=False)
    writer.runtime = None
    for group in range(10):
        with writer.transaction() as db:
            for episode in (1, 2):
                run_id = 'image-%d-%d' % (group, episode)
                writer.add(db, RUN_KIND, {
                    'conversation': 'chat', 'request': {'episode_id': 'episode-%d' % episode},
                    'production_stage': 'image_review',
                    'inputs': {'images': [{'request_id': 'req-%d-%d' % (group, episode)}]},
                    'tasks': [], 'agents': {},
                }, status='running', parent='project', id=run_id)

    def owners_for(episode):
        local = Database.__new__(Database)
        local.factory = sessionmaker(engine, expire_on_commit=False)
        local.runtime = None
        with local.transaction() as db:
            return DirectorRuns._image_review_owners(db, 'project', 'episode-%d' % episode, 'chat')

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(owners_for, [1, 2] * 10))
    episode_one = set().union(*(owners for index, owners in enumerate(results) if index % 2 == 0))
    episode_two = set().union(*(owners for index, owners in enumerate(results) if index % 2 == 1))
    assert episode_one == {'req-%d-1' % group for group in range(10)}
    assert episode_two == {'req-%d-2' % group for group in range(10)}
    for index, owners in enumerate(results):
        episode = (index % 2) + 1
        assert set(owners) == {'req-%d-%d' % (group, episode) for group in range(10)}
        assert all(row.id == 'image-%s-%s' % (request_id.split('-')[1], episode)
                   for request_id, row in owners.items())
    assert not episode_one & episode_two


def test_migration_adds_and_removes_recovery_index(tmp_path):
    spec = importlib.util.spec_from_file_location(
        'migration_0004', ROOT / 'migrations/versions/0004_entities_run_index.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    engine = create_engine('sqlite:///%s' % (tmp_path / 'migration.db'))
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            module.upgrade()
        assert module.INDEX_NAME in {item['name'] for item in inspect(connection).get_indexes('entities')}
        with Operations.context(context):
            module.downgrade()
        assert module.INDEX_NAME not in {item['name'] for item in inspect(connection).get_indexes('entities')}


# ------------------------------------------------------------------ B5 接管

def host_dispatch_target(id):
    return {'agent_id': id, 'delegate_capable': True, 'verified': True}


def accept_handover(runs, run_id, target, invitation):
    """模拟真实目标会话本人经过宿主核对后确认授权，不由发起人冒用目标身份。"""
    assert invitation['status'] == 'handover_pending' and not invitation['assigned']
    return runs.takeover(run_id, target, {
        'dispatcher': target, 'delegate_capable': True, 'target_resolution': host_dispatch_target(target),
        'handover_id': invitation['pending_handover']['handover_id']})


def take_over(runs, run_id, current, target, extra=None, *, mode='takeover'):
    method = getattr(runs, mode)
    result = method(run_id, current, {'dispatcher': target, 'delegate_capable': True,
                                     'target_resolution': host_dispatch_target(target), **(extra or {})})
    return accept_handover(runs, run_id, target, result) if result.get('pending_handover') else result


def test_takeover_resets_claims_and_rejects_other_conversations_or_members():
    engine, database = memory_database()
    runs = director(database)
    data = review_run_data(tasks=[review_task('rv1')])
    add_run(database, 'run-1', data)
    original = run_data(database, 'run-1')

    with pytest.raises(DramaError) as other_chat:
        runs.takeover('run-1', 'other-chat', {'dispatcher': 'sub-1', 'delegate_capable': True})
    assert other_chat.value.status == 404

    with pytest.raises(DramaError) as sibling:
        runs.takeover('run-1', 'chat', {'dispatcher': 'sibling-1', 'requested_by': 'sibling-1'})
    assert sibling.value.status == 403

    first = take_over(runs, 'run-1', 'chat', 'sub-1')
    assert first['takeovers'] == 1 and not first['reused']
    assert first['dispatcher'] == 'sub-1'

    repeated = runs.takeover('run-1', 'chat', {'dispatcher': 'sub-1', 'delegate_capable': True})
    assert repeated['reused'] is True and repeated['takeovers'] == 1

    after = run_data(database, 'run-1')
    assert after['agents']['production'] != original['agents']['production']
    task = after['tasks'][0]
    assert task['agent'] != original['tasks'][0]['agent']
    assert task['original_agent'] == original['tasks'][0]['agent']
    assert task['state'] == 'ready' and task.get('claimed_at') is None
    assert task['agent'] == first['rebuilt_bindings'][0]['to']
    assert after['dispatch_owner']['agent_id'] == 'sub-1'
    assert after['dispatch_owner']['takeovers'] == 1

    # 旧调度者迟到的续跑请求不得再推进。
    with pytest.raises(DramaError) as stale:
        runs.resume('run-1', 'chat', {'dispatcher': 'old-scheduler'})
    assert stale.value.status == 409
    assert run_data(database, 'run-1') == after

    # 当前调度者只能交回主对话，主对话再分配。
    with pytest.raises(DramaError) as extra:
        runs.takeover('run-1', 'chat', {'dispatcher': 'sub-2', 'requested_by': 'sub-1',
                                        'delegate_capable': True})
    assert extra.value.status == 403
    back = take_over(runs, 'run-1', 'sub-1', 'chat')
    assert back['takeovers'] == 2 and back['dispatcher'] == 'chat'

    # 主对话可再分配给另一个获授权成员；调度者身份同时接受为轮次推进依据。
    assigned = take_over(runs, 'run-1', 'chat', 'sub-2')
    assert assigned['takeovers'] == 3
    with pytest.raises(DramaError) as wrong:
        runs.resume('run-1', 'chat', {'dispatcher': 'sub-1'})
    assert wrong.value.status == 409


def test_takeover_requires_delegate_capability_for_members():
    engine, database = memory_database()
    runs = director(database)
    add_run(database, 'run-1', review_run_data())
    with pytest.raises(DramaError) as denied:
        runs.takeover('run-1', 'chat', {'dispatcher': 'sub-1'})
    assert denied.value.extra['reason_code'] == 'HANDOVER_TARGET_NOT_VERIFIED'
    assert 'dispatch_owner' not in run_data(database, 'run-1')


# ------------------------------------------------------------------ B6 独立审核交接

def add_handoff(database, run_id, *, author='author-1', revision=1, target='doc'):
    with database.transaction() as db:
        database.add(db, runs_module.REVIEW_REQUEST_KIND,
                     {'stage': '写剧本', 'target_id': target, 'revision': revision,
                      'author_session_id': author, 'conversation': 'chat', 'run_id': run_id},
                     status='claimed', parent='project', id='handoff-%s' % run_id)


def test_review_transfer_checks_author_revision_and_permission():
    engine, database = memory_database()
    runs = director(database)
    unknown_data = review_run_data(document_id='doc-d', revision=2)
    unknown_data['production_stage'] = 'adopted_review'
    unknown_data['inputs'] = {'review_stage': '导演设计'}
    unknown_data['agents'] = {}
    add_run(database, 'review-unknown', unknown_data)
    waiting = runs.transfer_review('review-unknown', 'chat', {'dispatcher': 'sub-1',
                                                            'delegate_capable': True})
    assert waiting['status'] == 'waiting'
    assert 'author_link' in waiting['missing_kinds']
    assert waiting['continue']['action'] == 'resume'
    assert 'dispatch_owner' not in run_data(database, 'review-unknown')

    data = review_run_data(document_id='doc-d', revision=2)
    data['production_stage'] = 'adopted_review'
    data['inputs'] = {'review_stage': '导演设计'}
    add_run(database, 'review-1', data)
    add_handoff(database, 'review-1', author='author-1', revision=2, target='doc-d')

    mismatch = runs.transfer_review('review-1', 'chat', {'dispatcher': 'sub-1',
                                                         'author_session_id': 'author-2'})
    assert mismatch['status'] == 'waiting' and 'author_link' in mismatch['missing_kinds']

    revision = runs.transfer_review('review-1', 'chat', {'dispatcher': 'sub-1',
                                                         'author_session_id': 'author-1',
                                                         'expected_revision': 3})
    assert revision['status'] == 'waiting' and 'revision' in revision['missing_kinds']

    denied = runs.transfer_review('review-1', 'chat', {'dispatcher': 'sibling-1',
                                                       'requested_by': 'sibling-1',
                                                       'author_session_id': 'author-1'})
    assert denied['status'] == 'waiting' and 'dispatch_permission' in denied['missing_kinds']

    with pytest.raises(DramaError) as self_review:
        runs.transfer_review('review-1', 'chat', {'dispatcher': 'author-1',
                                                  'author_session_id': 'author-1'})
    assert self_review.value.status == 403

    moved = take_over(runs, 'review-1', 'chat', 'sub-1', {'author_session_id': 'author-1'},
                      mode='transfer_review')
    assert moved['status'] == 'running' and moved['dispatcher'] == 'sub-1'
    assert moved['author_session_id'] == 'author-1' and not moved['reused']
    repeated = runs.transfer_review('review-1', 'chat', {'dispatcher': 'sub-1',
                                                          'delegate_capable': True,
                                                          'author_session_id': 'author-1'})
    assert repeated['reused'] is True and repeated['run_id'] == 'review-1'

    after = run_data(database, 'review-1')
    assert after['review_handover_author'] == 'author-1'       # 稿件原作者仍可追溯
    task = after['tasks'][0]
    assert task['original_agent'] == 'reviewer-1' and task['agent'] != 'reviewer-1'
    assert task['state'] == 'ready' and task.get('claimed_at') is None
    assert after['dispatch_owner']['agent_id'] == 'sub-1'
    with database.transaction() as db:
        handoff = db.get(Entity, 'handoff-review-1')
        assert handoff.data['assigned_owner'] == 'sub-1'
        assert handoff.data['author_session_id'] == 'author-1'


def test_task_exception_retries_bounded_and_never_stops_other_tasks(monkeypatch):
    engine, database = memory_database()
    runs = director(database, reviewers=2)
    data = review_run_data(tasks=[review_task('rv1'),
                                 review_task('rv2', agent='reviewer-2', state='ready', order=1)])
    data['skill_refs'] = []
    data['tasks'].append({**review_task('rv3', state='ready', order=2), 'phase': 'production'})
    add_run(database, 'run-exception', data)
    timestamp = [int(runs_module.time.time())]
    monkeypatch.setattr(runs_module.time, 'time', lambda: timestamp[0])

    def claim(task_id):
        return runs.claim('run-exception', 'chat', {'task_id': task_id})['dispatch_binding']

    def report(task_id, report_id, binding, reason):
        return runs.fail('run-exception', 'chat', {
            'task_id': task_id, 'conversation': 'chat', 'dispatcher': 'chat',
            'reason_kind': reason, 'error': 'fixture failure', 'failure_report_id': report_id,
            'dispatch_binding': binding})

    first = claim('rv1')
    result = report('rv1', 'failure-1', first, 'provider_error')
    assert result['status'] == 'running'
    assert result['interruption']['state'] == 'retry_wait'
    assert report('rv1', 'failure-1', first, 'provider_error')['idempotent']
    assert report('rv1', 'late-event', first, 'provider_error')['obsolete']
    blocked = run_data(database, 'run-exception')['tasks'][0]
    assert blocked['state'] == 'ready' and len(blocked['interruption_history']) == 1
    assert not blocked.get('receipt')
    active = {item['task_id']: item for item in runs.snapshot('run-exception', 'chat')['active']}
    assert active['rv1']['agent'] == active['rv3']['agent'] == 'reviewer-1'
    assert active['rv1']['interruption']['state'] == 'retry_wait'
    assert 'interruption' not in active['rv3']
    with pytest.raises(DramaError) as early:
        claim('rv1')
    assert early.value.code == 'TASK_RETRY_WAIT'

    independent = claim('rv2')
    assert independent['claimed'] and run_status(database, 'run-exception') == 'running'
    timestamp[0] += 4
    second = claim('rv1')
    assert second['dispatch_generation'] > first['dispatch_generation']
    with pytest.raises(DramaError) as stale:
        report('rv1', 'late-after-reclaim', first, 'provider_error')
    assert stale.value.extra['reason_code'] == 'AUTHORIZATION_EXPIRED'
    assert report('rv1', 'failure-2', second, 'host_cancel')['interruption']['attempt'] == 2
    timestamp[0] += 16
    third = claim('rv1')
    final = report('rv1', 'failure-3', third, 'provider_error')['interruption']
    assert final['state'] == 'needs_attention' and final['attempt'] == 2
    with pytest.raises(DramaError) as needs_attention:
        claim('rv1')
    assert needs_attention.value.code == 'TASK_NEEDS_ATTENTION'
    tasks = run_data(database, 'run-exception')['tasks']
    assert tasks[1]['state'] == 'running' and tasks[1].get('claimed_at')
    assert all(not task.get('receipt') for task in tasks)
    assert run_status(database, 'run-exception') == 'running'
    engine.dispose()

def test_review_transfer_preview_does_not_change_owner():
    engine, database = memory_database()
    runs = director(database)
    data = review_run_data(revision=2, document_id='doc-d')
    data['production_stage'] = 'adopted_review'
    data['inputs'] = {'review_stage': '导演设计'}
    add_run(database, 'review-1', data)
    add_handoff(database, 'review-1', author='author-1', revision=2, target='doc-d')
    preview = runs.transfer_review('review-1', 'chat', {'dispatcher': 'sub-1',
                                                        'delegate_capable': True,
                                                        'target_resolution': host_dispatch_target('sub-1'),
                                                        'author_session_id': 'author-1',
                                                        'preview_only': True})
    assert preview['preview'] is True and preview['dispatcher'] == 'sub-1'
    assert 'dispatch_owner' not in run_data(database, 'review-1')


# ------------------------------------------------------------------ B12 研发验收

def acceptance_payload(**overrides):
    payload = {'project_id': 'project', 'conversation': 'chat', 'line': '导演设计实测线路',
               'episodes': [1], 'stages': ['director'],
               'promoter': '推进人甲', 'acceptor': '验收人乙',
               'scope': '从采用剧本开工到导演设计放行'}
    payload.update(overrides)
    return payload


def test_acceptance_record_is_separate_and_needs_explicit_result():
    engine, database = memory_database()
    runs = director(database, project_lookup=True)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    add_run(database, 'run-1', review_run_data(tasks=[
        review_task('rv1', state='received', receipt={'receipt_id': 'r-1', 'task_id': 'rv1',
                                                      'phase': TASK_PHASE_REVIEW})]),
        status='released')

    started = runs.acceptance('start', acceptance_payload())
    assert started['status'] == 'running' and started['result'] is None
    assert started['promoter'] == '推进人甲' and started['acceptor'] == '验收人乙'
    assert run_status(database, started['acceptance_id']) == 'running'
    listed = runs.acceptance('list', {'project_id': 'project', 'conversation': 'chat'})
    assert [item['acceptance_id'] for item in listed] == [started['acceptance_id']]
    assert runs.acceptance('list', {'project_id': 'project', 'conversation': 'other-chat'}) == []
    # 任务结束（轮次已放行）不会自动把研发验收判成通过。
    assert runs.acceptance('detail', {'project_id': 'project', 'conversation': 'chat',
                                      'acceptance_id': started['acceptance_id']})['result'] is None

    with pytest.raises(DramaError) as missing_result:
        runs.acceptance('finish', {'acceptance_id': started['acceptance_id'],
                                   'conversation': 'chat'})
    assert missing_result.value.code == 'INVALID_ARGUMENT'
    with pytest.raises(DramaError) as missing_versions:
        runs.acceptance('finish', {'acceptance_id': started['acceptance_id'],
                                   'conversation': 'chat', 'result': 'pass',
                                   'rounds': [{'run_id': 'run-1', 'receipt_ids': ['r-1']}]})
    assert missing_versions.value.code == 'INVALID_ARGUMENT'
    with pytest.raises(DramaError) as bad_round:
        runs.acceptance('finish', {'acceptance_id': started['acceptance_id'],
                                   'conversation': 'chat', 'result': 'pass',
                                   'plugin_version': 'plugin-1', 'service_version': 'service-1',
                                   'rounds': [{'run_id': 'missing-run', 'receipt_ids': []}]})
    assert bad_round.value.code == 'INVALID_ARGUMENT'

    finished = runs.acceptance('finish', {
        'acceptance_id': started['acceptance_id'], 'conversation': 'chat', 'result': 'pass',
        'plugin_version': 'plugin-0.4.2', 'service_version': 'backend-1.6.2',
        'rounds': [{'run_id': 'run-1', 'receipt_ids': ['r-1'], 'adopted_revision': 1}],
        'unverified': ['真实模型并发未测']})
    assert finished['status'] == 'finished' and finished['result'] == 'pass'
    assert finished['rounds'][0]['run_id'] == 'run-1'
    assert finished['unverified'] == ['真实模型并发未测']
    # 研发验收记录与生产审核回执分开存放。
    with database.transaction() as db:
        assert db.get(Entity, started['acceptance_id']).kind == ACCEPTANCE_KIND
        assert db.get(Entity, 'run-1').data['tasks'][0]['receipt']['receipt_id'] == 'r-1'
    repeated = runs.acceptance('finish', {
        'acceptance_id': started['acceptance_id'], 'conversation': 'chat', 'result': 'pass',
        'plugin_version': 'plugin-0.4.2', 'service_version': 'backend-1.6.2',
        'rounds': [{'run_id': 'run-1', 'receipt_ids': ['r-1'], 'adopted_revision': 1}],
        'unverified': ['真实模型并发未测']})
    assert repeated['reused'] is True
    with pytest.raises(DramaError) as overwrite:
        runs.acceptance('finish', {'acceptance_id': started['acceptance_id'],
                                   'conversation': 'chat', 'result': 'fail',
                                   'reasons': ['项目稿件缺失']})
    assert overwrite.value.status == 409
    with pytest.raises(DramaError) as other_chat:
        runs.acceptance('finish', {'acceptance_id': started['acceptance_id'],
                                   'conversation': 'other-chat', 'result': 'fail',
                                   'reasons': ['项目稿件缺失']})
    assert other_chat.value.status == 403


# ------------------------------------------------------------------ B13/B14 旧回执纠正与缺料

def received_placeholder_task(numbers):
    return review_task('rv1', state='received', numbers=numbers,
                       receipt={'receipt_id': 'r-old', 'task_id': 'rv1',
                                'phase': TASK_PHASE_REVIEW},
                       result={'clause': '全篇', 'verdict': 'pass', 'issues': [],
                               'reason': '占位文字',
                               'clauses': [{'number': number, 'verdict': 'pass',
                                            'reason': '占位文字'} for number in numbers]})


def test_placeholder_review_is_rejected_before_formal_submit():
    engine, database = memory_database()
    runs = director(database)
    numbers = tuple('%d.1' % index for index in range(1, 91))
    add_run(database, 'script-1', review_run_data(tasks=[review_task('rv1', numbers=numbers)],
                                                  numbers=numbers))
    placeholder = {'clause': '全篇', 'verdict': 'pass', 'issues': [], 'reason': '占位文字',
                   'clauses': [{'number': number, 'verdict': 'pass', 'reason': '占位文字'}
                               for number in numbers]}
    with pytest.raises(DramaError) as rejected:
        runs.check('script-1', 'chat', {'task_id': 'rv1', 'agent': 'reviewer-1', 'result': placeholder})
    assert rejected.value.code == 'INVALID_ARGUMENT'
    with pytest.raises(DramaError):
        runs.submit('script-1', 'chat', {'task_id': 'rv1', 'agent': 'reviewer-1',
                                         'result': placeholder})
    assert run_data(database, 'script-1')['tasks'][0]['state'] == 'running'

    # 缺料被当成整组不适用同样不能受理。
    inapplicable = review_submission(numbers, verdict='not_applicable', reason='缺少审核材料，无法读取稿件')
    with pytest.raises(DramaError):
        runs.check('script-1', 'chat', {'task_id': 'rv1', 'agent': 'reviewer-1', 'result': inapplicable})
    trial = review_submission(numbers, reason='先试交一版，走个流程看看格式')
    with pytest.raises(DramaError):
        runs.check('script-1', 'chat', {'task_id': 'rv1', 'agent': 'reviewer-1', 'result': trial})
    assert runs_module.review_correction_kinds(trial) == ['trial']


def test_old_receipt_correction_keeps_history_and_applies_once():
    engine, database = memory_database()
    runs = director(database)
    numbers = tuple('%d.1' % index for index in range(1, 91))
    add_run(database, 'script-1', review_run_data(tasks=[received_placeholder_task(numbers)],
                                                  numbers=numbers))

    correction = runs.correct_receipt('script-1', 'chat', {
        'task_id': 'rv1', 'expected_receipt_id': 'r-old', 'invalid_kind': 'placeholder',
        'invalid_scope': {'clauses': list(numbers)},
        'reason': '旧回执 90 条依据均为占位文字，按失效范围纠正'})
    assert correction['counted_as_verdict'] is False
    record = correction['correction']
    assert record['invalid_kind'] == 'placeholder' and record['old_receipt']['receipt_id'] == 'r-old'
    assert record['invalid_scope']['clauses'] and set(record['invalid_scope']['clauses']) == set(numbers)
    assert record['detected_kinds'] == ['placeholder'] and record['detected_mismatch'] is False
    after = run_data(database, 'script-1')['tasks'][0]
    assert after['state'] == 'running' and after['correction_pending'] == record['id']
    assert [item['receipt_id'] for item in after['receipt_history']] == ['r-old']

    # 重复纠正同一旧回执返回现有记录，不重复生效。
    repeated = runs.correct_receipt('script-1', 'chat', {
        'task_id': 'rv1', 'expected_receipt_id': 'r-old', 'invalid_kind': 'placeholder',
        'invalid_scope': {'clauses': list(numbers)},
        'reason': '旧回执 90 条依据均为占位文字，按失效范围纠正'})
    assert repeated['reused'] is True

    # 历史请求（不带纠正记录）不能覆盖新结论。
    with pytest.raises(DramaError) as stale:
        runs.submit('script-1', 'chat', {'task_id': 'rv1', 'agent': 'reviewer-1',
                                         'result': review_submission(numbers)})
    assert stale.value.status == 409

    new_receipt = runs.submit('script-1', 'chat', {
        'task_id': 'rv1', 'agent': 'reviewer-1', 'correction_id': record['id'],
        'result': review_submission(numbers, reason='逐条对照同版剧本原文核对依据')})
    assert new_receipt['receipt_id'] != 'r-old'
    assert new_receipt['correction_id'] == record['id']
    again = runs.submit('script-1', 'chat', {
        'task_id': 'rv1', 'agent': 'reviewer-1', 'correction_id': record['id'],
        'result': review_submission(numbers, reason='逐条对照同版剧本原文核对依据')})
    assert again == new_receipt                                     # 重复补交只生效一次
    after = run_data(database, 'script-1')['tasks'][0]
    assert [item['receipt_id'] for item in after['receipt_history']] == ['r-old']
    assert after['receipt']['receipt_id'] == new_receipt['receipt_id']
    assert after['state'] == 'received'
    assert any(item.get('new_receipt_id') == new_receipt['receipt_id'] for item in after['corrections'])

    # 旧回执编号再次纠正时被拒绝，避免历史请求覆盖新结果。
    with pytest.raises(DramaError) as outdated:
        runs.correct_receipt('script-1', 'chat', {
            'task_id': 'rv1', 'expected_receipt_id': 'r-old', 'invalid_kind': 'placeholder',
            'reason': '再次纠正'})
    assert outdated.value.status == 409


def test_missing_material_is_waiting_reason_and_not_a_verdict():
    engine, database = memory_database()
    runs = director(database, project_lookup=True)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    numbers = tuple('%d.1' % index for index in range(1, 47))   # B 组 46 条缺料条款
    valid_a = review_task('rv-a', state='received', numbers=('5.1',),
                          receipt={'receipt_id': 'r-a', 'task_id': 'rv-a',
                                   'phase': TASK_PHASE_REVIEW})
    add_run(database, 'world-1', review_run_data(
        tasks=[valid_a, review_task('rv-b', numbers=numbers)], numbers=numbers))
    before = run_data(database, 'world-1')

    waiting = runs.wait_material('world-1', 'chat', {
        'task_id': 'rv-b', 'missing': ['导演 B 组正式稿', '艺术规划正文'],
        'clauses': list(numbers), 'reason': 'B 组审核材料尚未提供'})
    assert waiting['counted_as_verdict'] is False
    assert waiting['waiting_material']['missing'] == ['导演 B 组正式稿', '艺术规划正文']
    assert set(waiting['waiting_material']['clauses']) == set(numbers)
    after = run_data(database, 'world-1')
    task_b = next(item for item in after['tasks'] if item['id'] == 'rv-b')
    assert task_b['state'] == 'running' and 'result' not in task_b
    assert after['waiting_material']['task_id'] == 'rv-b'
    # A 组已收的有效结果和回执不受影响。
    task_a = next(item for item in after['tasks'] if item['id'] == 'rv-a')
    assert task_a['state'] == 'received' and task_a['receipt']['receipt_id'] == 'r-a'
    assert task_a == before['tasks'][0]
    assert run_status(database, 'world-1') == 'running'
    view = runs.snapshot('world-1', 'chat')
    assert view['waiting_material']['task_id'] == 'rv-b'
    with database.transaction() as db:
        overview = runs.console_overview(db, 'project', 'chat')
    assert any('等补料' in (item.get('waiting_on') or '') for item in overview)

    receipt = runs.submit('world-1', 'chat', {
        'task_id': 'rv-b', 'agent': 'reviewer-1',
        'result': review_submission(numbers, reason='补齐导演稿和艺术规划后逐条核对')})
    assert receipt['task_id'] == 'rv-b'
    cleared = run_data(database, 'world-1')
    assert 'waiting_material' not in cleared
    assert 'waiting_material' not in next(item for item in cleared['tasks'] if item['id'] == 'rv-b')


def test_correction_reports_downstream_recheck_without_reopening_released_runs():
    engine, database = memory_database()
    runs = director(database)
    numbers = ('1.1',)
    upstream = review_run_data(tasks=[received_placeholder_task(numbers)], numbers=numbers,
                               document_id='doc-d', revision=1)
    upstream['production_stage'] = 'adopted_review'
    upstream['inputs'] = {'review_stage': '导演设计'}
    add_run(database, 'review-1', upstream, created=1.0)
    downstream = review_run_data(document_id='doc-d', revision=1, stage='storyboard')
    downstream['adopted'] = {'document_id': 'doc-d', 'revision': 1}
    add_run(database, 'storyboard-1', downstream, created=2.0, status='released')

    correction = runs.correct_receipt('review-1', 'chat', {
        'task_id': 'rv1', 'expected_receipt_id': 'r-old', 'invalid_kind': 'placeholder',
        'reason': '旧回执为占位结论', 'upstream_changed': True})
    scope = correction['correction']['downstream_recheck']
    assert [item['run_id'] for item in scope] == ['storyboard-1']
    assert scope[0]['status'] == '已放行'
    # 只报告复查范围，不批量重开已放行轮次。
    assert run_status(database, 'storyboard-1') == 'released'
    assert 'superseded_by' not in run_data(database, 'storyboard-1')

# ------------------------------------------------ 路由级回归：插件叫得到、平台接得住

@pytest.fixture
def recovery_http():
    """真实路由夹具：与插件相同的 HTTP 端点，业务数据用隔离 SQLite。"""
    engine, database = memory_database()
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='episode', parent='project')
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    with TestClient(app) as client:
        yield SimpleNamespace(database=database, client=client,
                              base='/api/drama-mcp/director-run/')
    engine.dispose()


def post(harness, run_id, action, payload):
    return harness.client.post('%s%s/%s' % (harness.base, run_id, action), json=payload).json()


def reachable(response):
    """路由必须可达：允许业务拒绝（404/403/409），但不能是未接住的内部错误。"""
    if response.get('isError'):
        assert response['error']['code'] != 'INTERNAL_ERROR', response
        return response
    assert response['ok'] is True, response
    return response


def test_http_correct_route_marks_placeholder_receipt_and_replays_only_once(recovery_http):
    harness = recovery_http
    numbers = ('1.1',)
    add_run(harness.database, 'http-correct',
            review_run_data(tasks=[received_placeholder_task(numbers)], numbers=numbers))
    body = {'conversation': 'chat', 'task_id': 'rv1', 'expected_receipt_id': 'r-old',
            'invalid_kind': 'placeholder', 'invalid_scope': {'clauses': list(numbers)},
            'reason': '旧回执 90 条依据均为占位文字，按失效范围纠正'}

    other_chat = post(harness, 'http-correct', 'correct', {**body, 'conversation': 'other-chat'})
    assert other_chat.get('isError') and other_chat['error']['code'] == 'NOT_FOUND'

    corrected = reachable(post(harness, 'http-correct', 'correct', body))['data']
    assert corrected['counted_as_verdict'] is False
    record = corrected['correction']
    assert record['invalid_kind'] == 'placeholder' and record['old_receipt']['receipt_id'] == 'r-old'
    after = run_data(harness.database, 'http-correct')['tasks'][0]
    assert after['state'] == 'running' and after['correction_pending'] == record['id']

    # 重复纠正同一旧回执返回现有记录，不重复生效。
    repeated = reachable(post(harness, 'http-correct', 'correct', body))['data']
    assert repeated['reused'] is True and repeated['correction']['id'] == record['id']

    # 纠正后的补交领取包带纠正编号，插件据此在同轮补交。
    packet = reachable(post(harness, 'http-correct', 'claim',
                            {'conversation': 'chat', 'task_id': 'rv1'}))['data']
    assert packet['correction_pending'] == record['id']
    receipt = reachable(post(harness, 'http-correct', 'submit', {
        'conversation': 'chat', 'task_id': 'rv1', 'agent': 'reviewer-1',
        'correction_id': record['id'],
        'result': review_submission(numbers, reason='逐条对照同版剧本原文核对依据')}))['data']
    assert receipt['correction_id'] == record['id'] and receipt['receipt_id'] != 'r-old'

    # 旧回执已被新结果替代，历史请求再纠正按冲突拒绝。
    stale = post(harness, 'http-correct', 'correct',
                 {**body, 'reason': '再次纠正旧回执'})
    assert stale.get('isError') and stale['error']['code'] == 'CONFLICT'


def test_http_need_material_route_keeps_verdict_unchanged(recovery_http):
    harness = recovery_http
    numbers = ('5.1',)
    add_run(harness.database, 'http-material',
            review_run_data(tasks=[review_task('rv1', state='running', numbers=numbers)],
                            numbers=numbers))
    waiting = reachable(post(harness, 'http-material', 'need_material', {
        'conversation': 'chat', 'task_id': 'rv1',
        'missing': ['导演 B 组正式稿', '艺术规划正文'],
        'clauses': list(numbers), 'reason': 'B 组审核材料尚未提供'}))['data']
    assert waiting['counted_as_verdict'] is False
    assert waiting['waiting_material']['missing'] == ['导演 B 组正式稿', '艺术规划正文']
    after = run_data(harness.database, 'http-material')
    assert after['tasks'][0]['state'] == 'running'
    assert 'result' not in after['tasks'][0] and 'receipt' not in after['tasks'][0]
    assert after['waiting_material']['task_id'] == 'rv1'

    # 领取包下发缺料清单，插件提示等待而不是判交稿失败。
    packet = reachable(post(harness, 'http-material', 'claim',
                            {'conversation': 'chat', 'task_id': 'rv1'}))['data']
    assert packet['waiting_material'] == ['导演 B 组正式稿', '艺术规划正文']
    receipt = reachable(post(harness, 'http-material', 'submit', {
        'conversation': 'chat', 'task_id': 'rv1', 'agent': 'reviewer-1',
        'result': review_submission(numbers, reason='补齐导演稿和艺术规划后逐条核对')}))['data']
    assert receipt['task_id'] == 'rv1'
    assert 'waiting_material' not in run_data(harness.database, 'http-material')

    # 已收稿的审核任务不能再登记缺料等待。
    add_run(harness.database, 'http-material-received', review_run_data(tasks=[
        review_task('rv1', state='received', receipt={'receipt_id': 'r-1', 'task_id': 'rv1',
                                                      'phase': TASK_PHASE_REVIEW})]))
    conflict = post(harness, 'http-material-received', 'need_material', {
        'conversation': 'chat', 'task_id': 'rv1', 'missing': ['导演稿']})
    assert conflict.get('isError') and conflict['error']['code'] == 'CONFLICT'


def test_http_transfer_route_returns_waiting_then_hands_over(recovery_http):
    harness = recovery_http
    # 缺原作者关联：返回等待结果和原负责人继续入口，不报内部错误。
    missing_data = review_run_data(tasks=[review_task('rv1', numbers=('1.1',))])
    missing_data['agents'] = {}
    add_run(harness.database, 'http-transfer-wait', missing_data)
    waiting = reachable(post(harness, 'http-transfer-wait', 'transfer', {
        'conversation': 'chat', 'dispatcher': 'sub-1', 'delegate_capable': True}))['data']
    assert waiting['status'] == 'waiting' and 'author_link' in waiting['missing_kinds']
    assert waiting['continue']['action'] == 'resume'
    assert 'dispatch_owner' not in run_data(harness.database, 'http-transfer-wait')

    # 依据齐全时成功交接；重复交接沿用原审核轮次，不换原作者和审核员。
    add_run(harness.database, 'http-transfer',
            review_run_data(tasks=[review_task('rv1', numbers=('1.1',))]))
    invitation = reachable(post(harness, 'http-transfer', 'transfer', {
        'conversation': 'chat', 'dispatcher': 'sub-1', 'delegate_capable': True,
        'target_resolution': host_dispatch_target('sub-1'),
        'author_session_id': 'author-1'}))['data']
    assert invitation['dispatcher'] == 'chat' and invitation['status'] == 'handover_pending'
    moved = reachable(post(harness, 'http-transfer', 'takeover', {
        'conversation': 'sub-1', 'dispatcher': 'sub-1', 'delegate_capable': True,
        'target_resolution': host_dispatch_target('sub-1'),
        'handover_id': invitation['pending_handover']['handover_id']}))['data']
    assert moved['dispatcher'] == 'sub-1' and moved['author_session_id'] == 'author-1'
    assert moved['reused'] is False
    repeated = reachable(post(harness, 'http-transfer', 'transfer', {
        'conversation': 'sub-1', 'dispatcher': 'sub-1', 'delegate_capable': True,
        'author_session_id': 'author-1'}))['data']
    assert repeated['reused'] is True
    after = run_data(harness.database, 'http-transfer')
    assert after['review_handover_author'] == 'author-1'
    assert after['tasks'][0]['original_agent'] == 'reviewer-1'
    assert after['tasks'][0]['agent'] != 'reviewer-1' and after['tasks'][0]['state'] == 'ready'

    other_chat = post(harness, 'http-transfer', 'transfer', {
        'conversation': 'other-chat', 'dispatcher': 'sub-1'})
    assert other_chat.get('isError') and other_chat['error']['code'] == 'NOT_FOUND'
    self_review = post(harness, 'http-transfer', 'transfer', {
        'conversation': 'chat', 'dispatcher': 'author-1', 'author_session_id': 'author-1'})
    assert self_review.get('isError') and self_review['error']['code'] == 'SCOPE_MISMATCH'


def test_handover_invalid_target_keeps_signed_history_and_existing_driver(recovery_http):
    harness = recovery_http
    run_id = 'handover-invalid'
    data = review_run_data(tasks=[review_task('rv1')])
    add_run(harness.database, run_id, data)
    before = run_data(harness.database, run_id)
    for action in ('transfer', 'takeover'):
        rejected = post(harness, run_id, action, {
            'conversation': 'chat', 'dispatcher': 'mistyped-session', 'delegate_capable': True})
        assert rejected['error']['reason_code'] == 'HANDOVER_TARGET_NOT_VERIFIED'
        assert run_data(harness.database, run_id) == before
    unauthorized = reachable(post(harness, run_id, 'transfer', {
        'conversation': 'author-1', 'dispatcher': 'third-party', 'delegate_capable': True,
        'target_resolution': host_dispatch_target('third-party')}))['data']
    assert 'dispatch_permission' in unauthorized['missing_kinds']
    assert run_data(harness.database, run_id) == before


def test_admin_grants_orphan_takeover_and_only_authorized_receiver_can_accept(recovery_http):
    harness = recovery_http
    run_id = 'handover-orphan'
    data = review_run_data(tasks=[review_task('rv1')], conversation='old-root')
    data.update(dispatch_owner={'agent_id': 'missing-owner', 'takeovers': 4},
                pause={'kind': 'user_stop', 'manual_interrupt': True})
    data['tasks'].append({'id': 'w1', 'order': 1, 'agent': 'author-1', 'phase': 'production',
                          'state': 'received', 'receipt': {'receipt_id': 'old-signed'}})
    add_run(harness.database, run_id, data, status='paused')
    runs = director(harness.database, project_lookup=True)
    grant = runs.restore_scheduler({'run_id': run_id, 'project_id': 'project',
                                    'dispatcher': 'rescue-driver', 'reason': '旧负责人失联'})
    assert grant['status'] == 'handover_pending' and not grant['assigned']
    token = grant['pending_handover']['handover_id']
    payload = {'handover_id': token, 'project_id': 'project', 'delegate_capable': True}
    for caller, project in [('author-1', 'project'), ('reviewer-1', 'project'),
                            ('peer-driver', 'project'), ('rescue-driver', 'wrong-project')]:
        denied = post(harness, run_id, 'takeover', {
            **payload, 'project_id': project, 'conversation': caller, 'dispatcher': caller,
            'target_resolution': host_dispatch_target(caller)})
        assert denied.get('isError')
    frozen = run_data(harness.database, run_id)
    assert frozen['dispatch_owner']['agent_id'] == 'missing-owner'
    assert frozen['tasks'][1]['receipt'] == {'receipt_id': 'old-signed'}
    named = {**payload, 'conversation': 'rescue-driver', 'dispatcher': 'rescue-driver',
             'target_resolution': host_dispatch_target('rescue-driver')}
    accepted = reachable(post(harness, run_id, 'takeover', named))['data']
    assert accepted['takeovers'] == 5 and accepted['dispatcher'] == 'rescue-driver'
    assert accepted['status'] == 'paused'
    repeated = reachable(post(harness, run_id, 'takeover', named))['data']
    assert repeated['reused'] and repeated['takeovers'] == 5
    latest = run_data(harness.database, run_id)
    assert latest['pause'] == frozen['pause']
    assert latest['tasks'][1] == frozen['tasks'][1]
    assert latest['dispatch_owner']['history'][-1]['reason'] == '旧负责人失联'
    denied = post(harness, run_id, 'claim', {'conversation': 'missing-owner',
                                             'dispatcher': 'missing-owner', 'task_id': 'rv1'})
    assert denied.get('isError') and run_data(harness.database, run_id) == latest


def test_handover_expiration_and_stale_authorization_never_change_owner(recovery_http, monkeypatch):
    harness = recovery_http
    run_id = 'handover-stale'
    add_run(harness.database, run_id, review_run_data())
    now = int(time.time())
    monkeypatch.setattr(runs_module.time, 'time', lambda: now)
    base = {'conversation': 'chat', 'delegate_capable': True}
    def offer(target):
        return reachable(post(harness, run_id, 'transfer', {
            **base, 'dispatcher': target, 'target_resolution': host_dispatch_target(target)}))['data']
    def accept(target, grant):
        return post(harness, run_id, 'takeover', {
            'conversation': target, 'dispatcher': target, 'delegate_capable': True,
            'target_resolution': host_dispatch_target(target),
            'handover_id': grant['pending_handover']['handover_id']})
    first = offer('new-one')
    same = offer('new-one')
    assert same['reused'] and same['pending_handover']['handover_id'] == first['pending_handover']['handover_id']
    second = offer('new-two')
    assert accept('new-one', first).get('isError')
    now += runs_module.DISPATCH_HANDOVER_TTL + 1
    late = accept('new-two', second)
    assert late['error']['reason_code'] == 'DISPATCH_HANDOVER_STALE'
    assert 'dispatch_owner' not in run_data(harness.database, run_id)


def test_original_host_root_can_start_orphan_recovery_without_old_driver(recovery_http, monkeypatch):
    harness = recovery_http
    run_id, origin, root, ghost = 'root-recovery-case', 'original-driver', 'original-root', 'absent-driver'
    data = review_run_data(tasks=[review_task('rv1')], conversation=origin)
    data.update(code='3QRSTV', dispatch_owner={'agent_id': ghost, 'takeovers': 4},
                pause={'kind': 'user_stop', 'manual_interrupt': True})
    data['tasks'].append({'id': 'signed-w1', 'order': 1, 'agent': 'author-1', 'phase': 'production',
                          'state': 'received', 'receipt': {'receipt_id': 'keep-this-receipt'}})
    add_run(harness.database, run_id, data, status='paused')
    # 旧插件的记录中 responsible 跟随实际调度者变化，不覆盖原归属的三字段。
    record = {'conversation': origin, 'watchers': [{
        'run_id': run_id, 'conversation': origin, 'parent_session': origin, 'root_session': root,
        'accepted_at': '2026-12-15T14:44:37.835Z',
        'responsible': {'dispatcher': ghost, 'supervisor': None}}]}
    monkeypatch.setattr(DirectorRuns, '_read_origin_recovery_record',
                        staticmethod(lambda known: record if known == origin else None))
    def request(caller=root, **fields):
        return post(harness, run_id, 'orphan_takeover', {
            'conversation': caller, 'dispatcher': caller, 'project_id': 'project',
            'delegate_capable': True, 'target_resolution': host_dispatch_target(caller),
            'reason': '原负责人编号不存在', **fields})
    before = run_data(harness.database, run_id)
    # 老入口接到预览标记时即使请求者确有权限也不能创建邀请或改变归属。
    for legacy in ({'dispatcher': origin}, {'dispatcher': 'another-driver'},
                   {'dispatcher': origin, 'handover_id': 'unused-handover'}):
        blocked = post(harness, run_id, 'takeover', {
            'conversation': origin, 'preview_only': True, 'delegate_capable': True, **legacy})
        assert blocked['error']['reason_code'] == 'TAKEOVER_PREVIEW_WRONG_ACTION'
    checked = post(harness, '3QRSTV', 'orphan_takeover', {
        'conversation': root, 'dispatcher': root, 'delegate_capable': True,
        'target_resolution': host_dispatch_target(root), 'preview_only': True})
    preview_from_short = reachable(checked)['data']
    assert preview_from_short['status'] == 'orphan_probe'
    assert preview_from_short['project_id'] == 'project'
    assert preview_from_short['assigned'] is False
    for alien in ('same-project-peer', 'author-1', 'reviewer-1'):
        refused = post(harness, '3QRSTV', 'orphan_takeover', {
            'conversation': alien, 'dispatcher': alien, 'delegate_capable': True,
            'target_resolution': host_dispatch_target(alien), 'preview_only': True})
        assert refused.get('isError') and 'project_id' not in refused['error']
    assert run_data(harness.database, run_id) == before
    assert request(project_id=None, preview_only=False).get('isError')
    assert request(reason=None, preview_only=False).get('isError')
    for caller in ('same-project-peer', 'author-1', 'reviewer-1'):
        assert request(caller, preview_only=True)['error']['reason_code'] == 'ORPHAN_RECOVERY_ROOT_UNVERIFIED'
    assert request(project_id='wrong-project', preview_only=True).get('isError')
    preview = reachable(request(preview_only=True))['data']
    assert preview['status'] == 'orphan_probe' and preview['dispatcher'] == ghost
    assert run_data(harness.database, run_id) == before
    clean = {'agent_id': ghost, 'state': 'not_found', 'live_registry': True,
             'persistent_tree': True, 'session_query': True}
    assert request(expected_takeover_generation=3, owner_probe=clean)['error']['reason_code'] == 'ORPHAN_OWNER_CHANGED'
    for incomplete in [{'state': 'unknown'}, {'persistent_tree': False}, {'session_query': False}]:
        refused = request(expected_takeover_generation=4, owner_probe={**clean, **incomplete})
        assert refused['error']['reason_code'] == 'ORPHAN_LIVENESS_UNVERIFIED'
    with harness.database.transaction() as db:
        row = db.get(Entity, run_id)
        harness.database.change(row, {**row.data, 'dispatch_watch': {'active': True, 'state': 'watching',
                                                                    'last_seen_at': int(time.time())}})
    assert request(expected_takeover_generation=4, owner_probe=clean)['error']['reason_code'] == 'ORPHAN_SUPERVISOR_ACTIVE'
    with harness.database.transaction() as db:
        row = db.get(Entity, run_id)
        details = dict(row.data)
        details.pop('dispatch_watch')
        harness.database.change(row, details)
    final = reachable(request(expected_takeover_generation=4, owner_probe=clean))['data']
    assert final['dispatcher'] == root and final['takeovers'] == 5 and final['status'] == 'paused'
    assert final['previous_dispatcher'] == ghost and final['authority'] == 'original_harness_root'
    after = run_data(harness.database, run_id)
    assert after['pause'] == before['pause'] and after['tasks'][1] == before['tasks'][1]
    assert after['dispatch_owner']['history'][-1]['authority'] == 'original_harness_root'
    again = reachable(request(preview_only=True))['data']
    assert again['reused'] and again['takeovers'] == 5
    assert run_data(harness.database, run_id) == after


def test_conflicting_local_origin_records_never_grant_orphan_authority(monkeypatch):
    origin, run_id = 'real-origin', 'same-round'
    row = SimpleNamespace(id=run_id)
    watch = {'run_id': run_id, 'conversation': origin, 'parent_session': origin,
             'accepted_at': '2026-12-15T14:44:37.835Z', 'root_session': 'expected-root'}
    engine, database = memory_database()
    try:
        runs = director(database)
        for records in [[], [{**watch, 'run_id': 'different-round'}],
                        [watch, {**watch, 'root_session': 'unexpected-root'}],
                        [{**watch, 'responsible': {'root_session': 'unexpected-root'}}]]:
            monkeypatch.setattr(runs, '_read_origin_recovery_record',
                                lambda _: {'conversation': origin, 'watchers': records})
            assert runs._original_harness_root(row, {'conversation': origin}) is None
    finally:
        engine.dispose()


def test_http_takeover_route_success_repeat_and_scope(recovery_http):
    harness = recovery_http
    add_run(harness.database, 'http-takeover', review_run_data(tasks=[review_task('rv1')]))
    grant = reachable(post(harness, 'http-takeover', 'takeover', {
        'conversation': 'chat', 'dispatcher': 'sub-1', 'delegate_capable': True,
        'target_resolution': host_dispatch_target('sub-1')}))['data']
    assert grant['dispatcher'] == 'chat'
    first = reachable(post(harness, 'http-takeover', 'takeover', {
        'conversation': 'sub-1', 'dispatcher': 'sub-1', 'delegate_capable': True,
        'target_resolution': host_dispatch_target('sub-1'),
        'handover_id': grant['pending_handover']['handover_id']}))['data']
    assert first['dispatcher'] == 'sub-1' and first['takeovers'] == 1 and first['reused'] is False

    # 接管后实际调度者会话可以继续读同一轮次，不再 404。
    snapshot = reachable(post(harness, 'http-takeover', 'snapshot',
                              {'conversation': 'sub-1'}))['data']
    assert snapshot['run_id'] == 'http-takeover'
    assert snapshot['dispatch_owner']['agent_id'] == 'sub-1'

    repeated = reachable(post(harness, 'http-takeover', 'takeover', {
        'conversation': 'sub-1', 'dispatcher': 'sub-1'}))['data']
    assert repeated['reused'] is True and repeated['takeovers'] == 1

    # 其他对话仍按轮次不存在处理；未获分配的成员不能接管。
    other_chat = post(harness, 'http-takeover', 'snapshot', {'conversation': 'other-chat'})
    assert other_chat.get('isError') and other_chat['error']['code'] == 'NOT_FOUND'
    add_run(harness.database, 'http-takeover-denied', review_run_data(tasks=[review_task('rv1')]))
    denied = post(harness, 'http-takeover-denied', 'takeover', {
        'conversation': 'chat', 'dispatcher': 'sub-2', 'requested_by': 'sibling-1',
        'delegate_capable': True})
    assert denied.get('isError') and denied['error']['code'] == 'SCOPE_MISMATCH'


def test_http_fail_output_limit_pauses_as_author_output_limit_then_resumes(recovery_http):
    """插件以 output_limit 上报作者回合输出上限：HTTP 失败登记为非人工暂停，续跑恢复运行。"""
    harness = recovery_http
    add_run(harness.database, 'http-limit', release_run_data(issues=[]))
    claimed = reachable(post(harness, 'http-limit', 'claim',
                             {'conversation': 'chat', 'task_id': 'rel1'}))
    assert claimed['ok'] and claimed['data']['task_id'] == 'rel1'
    message = ('作者回合达到单回合输出上限（max-tokens），正文未完整；'
               '失败步骤：作者回合结束；待补交范围：本任务全部未交内容')
    failed = reachable(post(harness, 'http-limit', 'fail', {
        'conversation': 'chat', 'task_id': 'rel1', 'error': message,
        'reason_kind': 'output_limit'}))['data']
    assert failed['status'] == 'paused'
    pause = failed['pause']
    assert pause['kind'] == 'output_limit' and pause['message'] == message
    assert pause['manual_interrupt'] is False and pause['interrupt_class'] == 'automatic'
    assert 'USER_STOPPED' not in pause['blocked_by']
    assert 'USER_STOPPED' not in (failed['recovery'].get('blocked_by') or [])

    view = reachable(post(harness, 'http-limit', 'recover',
                          {'conversation': 'chat', 'task_id': 'rel1'}))['data']
    assert view['user_stopped'] is False and view['stop'] is None
    assert '可继续' in view['status_label'] and '作者输出上限' in view['status_label']
    assert view['pause']['label'] == '作者输出上限'
    assert view['pause']['manual_interrupt'] is False
    assert view['interrupt']['manual'] is False and view['interrupt']['class'] == 'automatic'
    assert 'USER_STOPPED' not in view['blocked_by'] and view['auto_resume_allowed'] is True
    assert '可自动续跑' in view['recovery']['next_action']
    # 任务、错误和待补交范围保留在平台，不按用户叫停改写。
    stored = run_data(harness.database, 'http-limit')
    assert stored['tasks'][0]['state'] == 'running'
    assert stored['tasks'][0]['error'] == message and stored['error'] == message

    resumed = reachable(post(harness, 'http-limit', 'resume', {'conversation': 'chat'}))['data']
    assert resumed['status'] == 'running'
    assert run_status(harness.database, 'http-limit') == 'running'
    after = run_data(harness.database, 'http-limit')
    assert 'pause' not in after and after['pause_history'][-1]['kind'] == 'output_limit'
    assert after['pause_history'][-1]['manual_interrupt'] is False
    assert after['tasks'][0]['state'] == 'ready'
    assert after['tasks'][0]['error'] == message


def test_packet_carries_correction_material_and_storyboard_segments():
    engine, database = memory_database()
    runs = DirectorRuns(SimpleNamespace(db=database),
                        {'review': {'concurrent_reviewers': 1},
                         'director': {'document_delivery': []}})
    data = review_run_data()
    data['production_stage'] = 'storyboard'
    data['steps']['production'] = {'id': 'production', 'name': '转分镜', 'outputs': ['storyboard'],
                                   'rules': [], 'instructions': '执行本项'}
    task = {'id': 'p1', 'phase': 'production', 'name': '转分镜', 'outputs': ['storyboard'],
            'scope': None, 'agent': 'author-1', 'state': 'running', 'order': 0,
            'correction_pending': 'corr-1',
            'waiting_material': {'missing': ['导演 B 组正式稿'], 'clauses': ['1.1']}}
    with database.transaction() as db:
        database.add(db, 'drama_segment', {'no': 1, 'order': 1, 'duration': 5}, id='seg-1',
                     parent='episode')
        database.add(db, 'drama_segment', {'no': 3, 'order': 2, 'duration': 6}, id='seg-2',
                     parent='episode')
        packet = runs._packet(data, task, db=db)
    assert packet['correction_pending'] == 'corr-1'
    assert packet['waiting_material'] == ['导演 B 组正式稿']
    # 段落清单用现有分镜段的最新状态，按 order 排列，供整篇交稿时原样带回核对。
    assert packet['storyboard_segments'] == [{'no': 1, 'order': 1, 'duration': 5},
                                             {'no': 3, 'order': 2, 'duration': 6}]

    # 没有纠正、缺料和分镜段的任务不凭空带这些字段。
    plain = {'id': 'p2', 'phase': 'production', 'name': '写剧本', 'outputs': ['body'],
             'scope': None, 'agent': 'author-1', 'state': 'running', 'order': 0}
    plain_data = review_run_data()
    plain_data['production_stage'] = 'director'
    with database.transaction() as db:
        plain_packet = runs._packet(plain_data, plain, db=db)
    assert 'correction_pending' not in plain_packet
    assert 'waiting_material' not in plain_packet
    assert 'storyboard_segments' not in plain_packet
    engine.dispose()


# ------------------------------------------- 放行交稿：零问题、短序号与改动拦截

DESIGN_DRAFT = [{'design': {'一_逐段连续拍法': [
    {'场段': '场01', '设计单元': [{'单元编号': '单元01', '交接': '旧动作'}]},
    {'场段': '场02', '设计单元': [{'单元编号': '单元02', '交接': '旧动作二'}]}]}}]


def release_run_data(*, issues=None, draft=None, state='running', claim=True):
    draft = draft if draft is not None else json.loads(json.dumps(DESIGN_DRAFT))
    task = {'id': 'rel1', 'phase': 'release', 'name': '原作者自检放行', 'outputs': ['design'],
            'scope': None, 'agent': 'author-1', 'state': state, 'order': 0}
    if claim:
        task['claimed_at'] = 1
    data = review_run_data(tasks=[task])
    data.update(draft=draft, issues=list(issues or []), document_delivery=['release'],
                analysis={'结构版本': '导演分析稿v1'})
    data['steps']['design'] = {'id': 'design', 'name': '交稿', 'outputs': ['design'],
                               'rules': [], 'instructions': '执行本项'}
    return data


def release_issue(*, issue_id='rv1:1', location='场01 单元01 交接'):
    return {'id': issue_id, 'clause': '2.1', 'location': location,
            'evidence': '实际稿件仍写旧动作', 'change': '改成新动作'}


def changed_design(draft, *, batch=0, value='新动作'):
    final = json.loads(json.dumps(draft))
    final[batch]['design']['一_逐段连续拍法'][0]['设计单元'][0]['交接'] = value
    return final


def test_zero_issue_release_accepts_empty_object_and_notice_keeps_original():
    engine, database = memory_database()
    runs = director(database)
    data = release_run_data(issues=[])
    add_run(database, 'release-0', data)
    payload = {'task_id': 'rel1', 'agent': 'author-1', 'result': {}}

    # 预检：零问题空对象 {} 直接通过，且不签发回执、不改任务状态、不推进轮次。
    checked = runs.check('release-0', 'chat', payload)
    assert checked['valid'] is True
    after = run_data(database, 'release-0')
    assert after['tasks'][0]['state'] == 'running' and 'receipt' not in after['tasks'][0]
    assert after['tasks'][0].get('result') is None
    assert run_status(database, 'release-0') == 'running'

    # 空对象归一成 {"resolutions": {}}，放行直接复用原稿，不要求重交全文。
    with database.transaction() as db:
        task = next(item for item in after['tasks'] if item['id'] == 'rel1')
        normalized = runs._normalize_result(after, task, {})
    assert normalized['resolutions'] == {}
    final = runs_module.check_result(task, normalized, after)
    assert final == data['draft']

    # 零问题却提交数组或整稿替换会被退回，并给出可填写的空对象样例。
    with pytest.raises(DramaError) as array_form:
        runs.check('release-0', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': {'resolutions': []}})
    assert array_form.value.code == 'INVALID_ARGUMENT'
    assert '{}' in array_form.value.message
    with pytest.raises(DramaError) as replace:
        runs.check('release-0', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': {'design': changed_design(data['draft'])}})
    assert '零问题放行直接发布原稿' in replace.value.message
    engine.dispose()


def test_short_issue_numbers_map_to_full_ids_and_report_missing_extra_duplicate_wrong_round():
    engine, database = memory_database()
    runs = director(database)
    issue = release_issue()
    data = release_run_data(issues=[issue])
    add_run(database, 'release-1', data)
    final = changed_design(data['draft'])
    base = {'task_id': 'rel1', 'agent': 'author-1'}

    valid = runs.check('release-1', 'chat', {**base, 'result': {
        'design': final, 'self_checked': True, 'resolutions': {'1': '已把旧动作改成新动作'}}})
    assert valid['valid'] is True

    with pytest.raises(DramaError) as missing:
        runs.check('release-1', 'chat', {**base, 'result': {
            'design': final, 'self_checked': True, 'resolutions': {'2': '填错轮次'}}})
    assert missing.value.extra['missing'] == [1]
    assert missing.value.extra['wrong_round'] == ['2']
    assert missing.value.extra['required_numbers'] == [1]

    with pytest.raises(DramaError) as extra:
        runs.check('release-1', 'chat', {**base, 'result': {
            'design': final, 'self_checked': True,
            'resolutions': {'1': '已改', 'processor': '顺手多填'}}})
    assert extra.value.extra['extra'] == ['processor']

    with pytest.raises(DramaError) as duplicate:
        runs.check('release-1', 'chat', {**base, 'result': {
            'design': final, 'self_checked': True,
            'resolutions': [{'number': 1, 'note': '第一次'}, {'number': 1, 'note': '第二次'}]}})
    assert duplicate.value.extra['duplicate'] == [1]

    with pytest.raises(DramaError) as wrong_round:
        runs.check('release-1', 'chat', {**base, 'result': {
            'design': final, 'self_checked': True, 'resolutions': {'rv2:1': '别的轮次'}}})
    assert wrong_round.value.extra['wrong_round'] == ['rv2:1']
    # 完整问题编号写法与短序号等价，都映射回本轮问题编号。
    with database.transaction() as db:
        task = next(item for item in run_data(database, 'release-1')['tasks'] if item['id'] == 'rel1')
        normalized = runs._normalize_result(run_data(database, 'release-1'), task, {
            'design': final, 'self_checked': True, 'resolutions': {'rv1:1': '已改'}})
    assert normalized['resolutions'] == {'rv1:1': '已改'}
    engine.dispose()


def test_release_blocks_abbreviation_and_unrelated_batches():
    engine, database = memory_database()
    runs = director(database)
    issue = release_issue(location='场02 单元02 交接')
    scenes = DESIGN_DRAFT[0]['design']['一_逐段连续拍法']
    # 两批稿子各含一个场段：问题定位在第 2 批，改动落在第 1 批即为无关改动。
    two_batches = [{'design': {'一_逐段连续拍法': [scenes[0]]}},
                   {'design': {'一_逐段连续拍法': [scenes[1]]}}]
    data = release_run_data(issues=[issue], draft=two_batches)
    data['draft'][0]['design']['一_逐段连续拍法'][0]['设计单元'][0]['补充'] = '很长很长的动作描写' * 20
    add_run(database, 'release-2', data)
    base = {'task_id': 'rel1', 'agent': 'author-1'}
    shortened = [{'design': {'一_逐段连续拍法': [
        {'场段': '场01', '设计单元': [{'单元编号': '单元01', '交接': '短'}]}]}}]
    with pytest.raises(DramaError) as abbreviated:
        runs.check('release-2', 'chat', {**base, 'result': {
            'design': shortened, 'self_checked': True, 'resolutions': {'1': '缩写'}}})
    assert '全文缩写' in abbreviated.value.message

    # 问题定位在场02，却只改了第 1 批（场01），按无关改动拦截。
    final = changed_design(data['draft'], batch=0)
    with pytest.raises(DramaError) as unrelated:
        runs.check('release-2', 'chat', {**base, 'result': {
            'design': final, 'self_checked': True, 'resolutions': {'1': '改到别处'}}})
    assert '无关改动' in unrelated.value.message
    assert unrelated.value.extra['unrelated_batches'] == [1]
    # 用 related_changes 列明批次和原因后作为连带调整受理。
    runs.check('release-2', 'chat', {**base, 'result': {
        'design': final, 'self_checked': True, 'resolutions': {'1': '按问题改第 2 批'},
        'related_changes': [{'batch': 1, 'reason': '第 2 批的改动要求同步调整第 1 批同一单元'}]}})
    engine.dispose()


def test_claim_packet_carries_issue_table_settings_and_same_content_returns_original_receipt():
    engine, database = memory_database()
    runs = director(database, project_lookup=True)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    runs._advance = lambda db, row, data, phase: 'running'
    issue = release_issue(location='场01 单元01 交接')
    data = release_run_data(issues=[issue])
    data['task_settings'] = runs_module.normalize_task_settings(
        {'provider': 'deepseek', 'model': 'deepseek-v4.1', 'reasoning_effort': 'off',
         'source': 'user', 'initiator': 'chat'})
    data['task_settings_verification'] = {'verified': 'verified', 'at': 1}
    add_run(database, 'release-3', data)

    packet = runs.claim('release-3', 'chat', {'task_id': 'rel1'})
    assert packet['issue_table'] == [{'number': 1, 'clause': '2.1', 'location': '场01 单元01 交接',
                                      'evidence': '实际稿件仍写旧动作', 'change': '改成新动作'}]
    assert packet['resolutions_sample'] == {'1': '已按第 1 项处理并核对前后衔接'}
    assert packet['dispatch_settings']['requested']['model'] == 'deepseek-v4.1'
    assert packet['dispatch_settings']['verification'] == 'verified'
    assert packet['task_settings_effective']['reasoning_state'] == 'off'
    assert packet['task_settings_text']

    final = changed_design(run_data(database, 'release-3')['draft'])
    first = runs.submit('release-3', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': final, 'self_checked': True, 'resolutions': {'1': '已把旧动作改成新动作'}}})
    assert first['input_revision'] == 1 and first['delivery'] in ('document', 'tool')
    # 短序号和完整问题编号写法归一后是同内容：返回原回执，不新增回执。
    second = runs.submit('release-3', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': final, 'self_checked': True, 'resolutions': {'rv1:1': '已把旧动作改成新动作'}}})
    assert second['receipt_id'] == first['receipt_id']
    with pytest.raises(DramaError) as different:
        runs.submit('release-3', 'chat', {
            'task_id': 'rel1', 'agent': 'author-1',
            'result': {'design': final, 'self_checked': True, 'resolutions': {'1': '换了一种说法'}}})
    assert different.value.status == 409 and different.value.code == 'ALREADY_RECEIVED'
    engine.dispose()


def test_settings_inherit_to_serial_plan_and_claim_rejects_unavailable_target():
    engine, database = memory_database()
    runs = director(database, project_lookup=True)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    settings = {'provider': 'deepseek', 'model': 'deepseek-v4.1',
                'reasoning_effort': 'high', 'source': 'user'}
    authorization = {'target': {'model': 'deepseek-v4.1-pro'}, 'scope': 'run',
                     'source': 'user', 'expires_at': int(time.time()) + 3600}
    with database.transaction() as db:
        plan = runs.set_serial_plan(db, 'project', {
            'conversation': 'chat', 'script_target': 2, 'downstream_target': 0,
            'task_settings': settings, 'task_settings_authorization': authorization})
    with database.transaction() as db:
        stored = db.get(Entity, runs.serial_plan_id('project')).data
    assert stored['task_settings']['model'] == 'deepseek-v4.1'
    assert stored['task_settings_authorization']['target']['model'] == 'deepseek-v4.1-pro'
    assert plan['started'] == []

    data = release_run_data(issues=[release_issue()])
    data['task_settings'] = runs_module.normalize_task_settings(settings)
    data['task_settings_verification'] = {'verified': 'verified', 'at': 1}
    add_run(database, 'release-4', data)
    expected = {'provider': 'deepseek', 'model': 'deepseek-v4.1', 'reasoning_effort': 'high'}
    request = {}
    runs._inherit_task_settings(request, stored)
    assert request['task_settings']['model'] == 'deepseek-v4.1'
    assert request['task_settings_authorization']['target']['model'] == 'deepseek-v4.1-pro'

    # 宿主清单里目标模型已下线时，领取前拒绝派工，保留原任务与已收成果。
    with pytest.raises(DramaError) as blocked:
        runs.claim('release-4', 'chat', {
            'task_id': 'rel1', 'available_models': [
                {'provider': 'deepseek', 'model': 'deepseek-v4.1', 'available': False,
                 'levels': ['high'], 'supports_off': True, 'supports_auto': True,
                 'capabilities_known': True}]})
    assert blocked.value.status == 409
    assert blocked.value.extra['settings_verification']['blocked']
    assert '保留当前任务和已收成果' in blocked.value.extra['next_action']
    after = run_data(database, 'release-4')
    assert after['tasks'][0]['state'] == 'running' and 'receipt' not in after['tasks'][0]
    assert expected['model'] == after['task_settings']['model']
    engine.dispose()


# --------------------------- 身份恢复、派工绑定、暂存隔离与预检一致（v1.6.2 放行续交）

def project_database():
    engine, database = memory_database()
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '项目'}, id='project')
    return engine, database


def test_recover_identity_matrix_short_codes_and_cross_run_task():
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-1', release_run_data(issues=[]))
    add_run(database, 'run-2', review_run_data(tasks=[review_task('rv2')]))
    packet = runs.claim('run-1', 'chat', {'task_id': 'rel1'})
    binding = packet['dispatch_binding']
    assert binding['conversation'] == 'chat' and binding['author'] == 'author-1'
    assert binding['dispatcher'] == 'chat' and binding['claimed'] is True
    assert binding['takeover_generation'] == 0 and binding['expired'] is False
    assert binding['delivery_mode'] == 'document' and binding['task_code']
    assert run_data(database, 'run-1')['tasks'][0]['dispatch_binding']['task_code'] == binding['task_code']

    # 司机按轮次长号和任务短码都能定位；省略任务时唯一匹配自动关联。
    by_long = runs.recover('run-1', 'chat')
    by_task_code = runs.recover(binding['task_code'], 'chat')
    assert by_long['task']['task_id'] == by_task_code['task']['task_id'] == 'rel1'
    assert by_long['status'] == 'running' and by_long['auto_dispatch_allowed'] is True
    assert by_long['only_current_node'] is True and by_long['received'] is False
    with database.transaction() as db:
        run_code = runs._run_code(db, db.get(Entity, 'run-1'))
    assert runs.recover(run_code, 'chat')['run_id'] == 'run-1'

    # 原作者会话可交稿；root 不带作者身份看不到该轮次；冒充作者被拒。
    assert runs.check('run-1', 'author-1', {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})['valid']
    with pytest.raises(DramaError) as root:
        runs.recover('run-1', 'root-chat')
    assert root.value.code == 'RUN_NOT_FOUND' and root.value.status == 404
    # 调用会话不是调度会话、但宿主携带真实作者身份时，按作者身份恢复最小绑定；
    # 不用根会话当轮次归属，也不把轮次里其他任务和项目资料带出去。
    author_view = runs.recover('run-1', 'sibling-1', {'task_id': 'rel1', 'author': 'author-1'})
    assert author_view['scope'] == 'author'
    assert author_view['dispatch_binding']['conversation'] == 'chat'
    assert author_view['dispatch_binding']['author'] == 'author-1'
    assert author_view['author'] == 'author-1' and author_view['task_id'] == 'rel1'
    assert 'project_id' not in author_view and 'world' not in author_view
    assert 'stage' not in author_view and author_view['auto_dispatch_allowed'] is False
    # 别人的作者身份恢复不到该任务，统一按轮次不存在处理，不泄露轮次内容。
    with pytest.raises(DramaError) as foreign_author:
        runs.recover('run-1', 'root-chat', {'task_id': 'rel1', 'author': 'author-2'})
    assert foreign_author.value.code == 'RUN_NOT_FOUND'
    with pytest.raises(DramaError) as wrong_author:
        runs.recover('run-1', 'chat', {'task_id': 'rel1', 'author': 'author-2'})
    assert wrong_author.value.code == 'AUTHOR_MISMATCH' and wrong_author.value.status == 403
    # 作者不能自行领取/恢复调度。
    with pytest.raises(DramaError) as author_claim:
        runs.claim('run-1', 'author-1', {'task_id': 'rel1'})
    assert author_claim.value.code == 'DISPATCH_SESSION_MISMATCH'

    # 跨轮次使用别的轮次的任务短码被拒。
    other_packet = runs.claim('run-2', 'chat', {'task_id': 'rv2'})
    with pytest.raises(DramaError) as cross:
        runs.recover('run-1', 'chat', {'task_id': other_packet['task_code']})
    assert cross.value.code == 'TASK_NOT_IN_RUN'

    # 省略任务但有多项匹配时，列出该作者有权查看的任务短码。
    data = release_run_data(issues=[release_issue()])
    data['tasks'].append({**data['tasks'][0], 'id': 'rel2', 'order': 1})
    add_run(database, 'run-3', data)
    with pytest.raises(DramaError) as ambiguous:
        runs.recover('run-3', 'chat', {'author': 'author-1'})
    assert ambiguous.value.code == 'TASK_NOT_IN_RUN'
    assert len(ambiguous.value.extra['candidates']) == 2
    assert all(runs_module.short_ids.is_valid(code) for code in ambiguous.value.extra['candidates'])

    # 换司机后新派工用新作者会话；旧代次绑定不得再领取或提交。
    takeover = take_over(runs, 'run-1', 'chat', 'sub-1')
    author = takeover['rebuilt_bindings'][0]['to']
    assert author != 'author-1'
    stale = {**binding, 'takeover_generation': 0}
    with pytest.raises(DramaError) as stale_claim:
        runs.claim('run-1', 'sub-1', {'task_id': 'rel1', 'dispatch_binding': stale})
    assert stale_claim.value.code == 'DISPATCH_SESSION_MISMATCH'
    with pytest.raises(DramaError) as stale_binding:
        runs.submit('run-1', 'sub-1', {'task_id': 'rel1', 'agent': 'author-1',
                                       'dispatch_binding': stale, 'result': {}})
    assert stale_binding.value.code == 'DISPATCH_SESSION_MISMATCH'
    # 旧代次绑定不是“轮次不存在”，也不是普通调度不符：按授权过期留痕，提示刷新绑定后重领。
    assert stale_binding.value.extra['reason_code'] == 'AUTHORIZATION_EXPIRED'
    assert stale_binding.value.extra['isolated']['reason_code'] == 'authorization_expired'
    claimed = runs.claim('run-1', 'sub-1', {'task_id': 'rel1', 'dispatcher': 'sub-1'})
    recovered = runs.recover('run-1', 'sub-1', {'author': author})
    assert recovered['dispatch_binding']['dispatcher'] == 'sub-1'
    assert recovered['takeover_generation'] == 1
    assert recovered['task']['author'] == author == claimed['agent']
    receipt = runs.submit('run-1', 'sub-1', {'task_id': 'rel1', 'agent': author,
                                             'dispatch_binding': recovered['dispatch_binding'],
                                             'result': {}})
    assert receipt['dispatch_binding']['dispatcher'] == 'sub-1'
    assert receipt['dispatch_binding']['takeover_generation'] == 1
    # 任务结束后清理派工绑定；恢复查询按平台记录重建。
    assert 'dispatch_binding' not in run_data(database, 'run-1')['tasks'][0]
    rebuilt = runs.recover('run-1', 'sub-1', {'author': author})
    assert rebuilt['receipt']['receipt_id'] == receipt['receipt_id']
    assert rebuilt['status'] in ('received', 'released')
    assert rebuilt['dispatch_binding']['author'] == author
    engine.dispose()


def test_recover_reports_manual_stop_waiting_material_and_holds_dispatch():
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    data['pause'] = {'kind': 'user_stop', 'message': '现场人工打断', 'task_id': 'rel1', 'at': 1}
    add_run(database, 'run-stop', data, status='paused')
    stopped = runs.recover('run-stop', 'chat')
    # 用户明确叫停与待补料、超时、断线等可恢复暂停分开：叫停后不自动推进，
    # 迟到正式交稿只保存为待处理内容，需用户明确继续后才转正式收稿。
    assert stopped['status'] == 'manual_stop' and '已叫停' in stopped['status_label']
    assert stopped['auto_dispatch_allowed'] is False
    assert stopped['user_stopped'] is True and stopped['stop']['kind'] == 'user_stop'
    assert '明确继续' in stopped['next_action'] and '待处理' in stopped['next_action']

    # 叫停期间迟到的正式交稿：保存为待处理内容，不签发回执、不推进、不改任务状态。
    draft = run_data(database, 'run-stop')['draft']
    held = runs.submit('run-stop', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': changed_design(draft, value='停机期间迟到稿'), 'self_checked': True,
                   'resolutions': {'1': '已把旧动作改成停机期间迟到稿'}}})
    assert held['received'] is False and held['held'] is True and held['saved_pending'] is True
    assert held['reason_code'] == 'USER_STOPPED' and held['receipt'] is None
    assert held['pending']['status'] == 'pending_user_stop' and held['retryable'] is False
    after = run_data(database, 'run-stop')
    assert run_status(database, 'run-stop') == 'paused' and after['tasks'][0]['state'] == 'running'
    assert 'receipt' not in after['tasks'][0] and after['pause']['kind'] == 'user_stop'
    assert after['tasks'][0]['held_submissions'][0]['status'] == 'pending_user_stop'
    assert runs.recover('run-stop', 'chat')['held_pending'] == 1

    waiting = release_run_data(issues=[release_issue()])
    waiting['waiting_material'] = {'missing': ['世界资产清单'], 'task_id': 'rel1'}
    waiting['tasks'][0]['waiting_material'] = ['世界资产清单']
    add_run(database, 'run-wait', waiting)
    resumed = runs.recover('run-wait', 'chat')
    assert resumed['status'] == 'waiting_material'
    assert resumed['waiting_material']['missing'] == ['世界资产清单']

    # 只恢复当前节点：恢复后记录恢复范围，不连带启动下游工序。
    view = runs.resume('run-stop', 'chat', {'only_current': True})
    assert view['status'] == 'running'
    assert view['resume_scope']['scope'] == 'current_node'
    assert view['resume_scope']['downstream_started'] is False
    assert run_data(database, 'run-stop')['tasks'][0]['state'] == 'ready'

    # 恢复后同一份待处理稿件正式收稿：照常签发回执，并把待处理内容标记为已处理。
    received = runs.submit('run-stop', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': changed_design(draft, value='停机期间迟到稿'), 'self_checked': True,
                   'resolutions': {'1': '已把旧动作改成停机期间迟到稿'}}})
    assert received['receipt_id']
    stored = run_data(database, 'run-stop')
    assert stored['tasks'][0]['state'] == 'received'
    assert stored['tasks'][0]['held_submissions'][0]['resolved'] is True
    assert stored['tasks'][0]['held_submissions'][0]['receipt_id'] == received['receipt_id']
    engine.dispose()


def test_recoverable_pause_still_accepts_late_submission_and_resumes_running():
    """可恢复暂停（超时/待补料/断线）不是用户叫停：迟到正式交稿照常收稿并恢复运行。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    data['pause'] = {'kind': 'timeout', 'message': '等待子 Agent 超时', 'task_id': 'rel1', 'at': 1}
    add_run(database, 'run-timeout', data, status='paused')
    recovered = runs.recover('run-timeout', 'chat')
    assert recovered['status'] == 'interrupted' and '可继续' in recovered['status_label']
    assert recovered['user_stopped'] is False and recovered['auto_dispatch_allowed'] is False
    draft = run_data(database, 'run-timeout')['draft']
    receipt = runs.submit('run-timeout', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': changed_design(draft, value='超时后补交'), 'self_checked': True,
                   'resolutions': {'1': '已把旧动作改成超时后补交'}}})
    assert receipt['receipt_id'] and receipt.get('held') is not True
    after = run_data(database, 'run-timeout')
    assert after['tasks'][0]['state'] == 'received'
    assert run_status(database, 'run-timeout') == 'running'
    assert 'held_submissions' not in after['tasks'][0]
    engine.dispose()


def test_stage_dedupes_isolates_and_returns_candidates_for_author_confirmation():
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-stage', data)
    runs.claim('run-stage', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-stage')['draft']
    first_result = {'design': changed_design(draft, value='新动作甲'), 'self_checked': True,
                    'resolutions': {'1': '已把旧动作改成新动作甲'}}
    other_result = {'design': changed_design(draft, value='新动作乙'), 'self_checked': True,
                    'resolutions': {'1': '已把旧动作改成新动作乙'}}

    first = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                             'result': first_result})
    assert first['received'] is False and first['staged']['status'] == 'staged'
    assert first['retryable'] is False and first['needs_author_confirmation'] is False
    # 同一任务同一修订同稿只登记一次。
    repeated = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                'result': first_result})
    assert repeated['reused'] is True and repeated['staged']['id'] == first['staged']['id']
    # 另一份不同但有效候选：两份都保留为有效候选，交原作者确认，不按时间自动选稿。
    second = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                              'result': other_result})
    assert second['needs_author_confirmation'] is True
    assert len(second['candidates']) == 2

    # 业务校验失败与身份不符分别隔离，可直接修正后重交，无需删除暂存文件。
    broken = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                              'result': {'design': changed_design(draft, value='仅改一处'),
                                                         'self_checked': True,
                                                         'resolutions': {'2': '填错轮次'}}})
    assert broken['isolated']['reason_code'] == 'validation_failed'
    assert broken['retryable'] is False
    identity = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-2',
                                                'result': first_result})
    assert identity['isolated']['reason_code'] == 'author_mismatch'

    # 网络中断但内容与身份正确的稿件才标记可自动重传。
    retryable_result = {'design': changed_design(draft, value='新动作丙'), 'self_checked': True,
                        'resolutions': {'1': '已把旧动作改成新动作丙'}}
    retryable = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                 'result': retryable_result,
                                                 'transport_error': 'network'})
    assert retryable['retryable'] is True and retryable['auto_retry_allowed'] is True

    # 多份有效候选须作者明确选择：确认前直接提交其中一份会被要求先确认。
    listing = runs.candidates('run-stage', 'chat', {'task_id': 'rel1'})
    assert listing['state'] == 'multiple' and len(listing['candidates']) == 3
    first_code = next(item['candidate_code'] for item in listing['candidates']
                      if item['fingerprint'] == first['staged']['fingerprint'])
    with pytest.raises(DramaError) as unconfirmed:
        runs.submit('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                          'result': first_result})
    assert unconfirmed.value.code == 'CANDIDATE_CONFIRMATION_REQUIRED'
    chosen = runs.confirm_candidate('run-stage', 'chat', {
        'task_id': 'rel1', 'candidate_code': first_code,
        'candidate_set_version': listing['candidate_set_version']})
    assert chosen['confirmed'] is True and chosen['selected_candidate_code'] == first_code
    # 正式收稿后再登记：同稿复用回执，异稿隔离为已被修订并交作者确认。
    receipt = runs.submit('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                'result': first_result})
    same = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                            'result': first_result})
    assert same['received'] is True and same['reused'] is True
    assert same['receipt']['receipt_id'] == receipt['receipt_id']
    different = runs.stage('run-stage', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                 'result': other_result})
    assert different['needs_author_confirmation'] is True
    assert different['isolated']['reason_code'] == 'superseded'

    # 从未领取过的任务不产生正式交稿，暂存按未领取隔离。
    add_run(database, 'run-unclaimed', release_run_data(issues=[], state='ready', claim=False))
    unclaimed = runs.stage('run-unclaimed', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                     'result': first_result})
    assert unclaimed['isolated']['reason_code'] == 'not_claimed'
    assert 'receipt' not in run_data(database, 'run-unclaimed')['tasks'][0]
    engine.dispose()


def world_release_run_data(*, task_id='wrel1', conversation='chat'):
    task = {'id': task_id, 'phase': 'world_release', 'name': '物理世界整理自检',
            'outputs': ['资产记录', '本集变化'], 'scope': None, 'agent': 'world-author',
            'state': 'running', 'order': 0, 'claimed_at': 1}
    data = review_run_data(tasks=[task], conversation=conversation, author='world-author')
    data.update(production_stage='world', world=[{'id': 'p1', 'name': '夕阳山', 'type': '场地',
                                                  'version': 2, 'description': '公用说明'}],
                world_draft={}, world_resolutions={}, issues=[], document_delivery=['world_release'])
    return data


def test_world_release_reassign_after_both_conversations_deleted():
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs.mcp.drama = SimpleNamespace(PHYSICAL_CHECKS=[])
    data = world_release_run_data()
    data.update(adopted_script={}, script='剧本', director='导演稿', skill_refs=[])
    data['steps']['world'] = dict(data['steps']['production'])
    data['tasks'][0]['staging'] = [{'fingerprint': 'old'}]
    data['tasks'].append(review_task('reviewed', agent='reviewer', state='received'))
    add_run(database, 'world-1', data)
    invitation = runs.restore_scheduler({'project_id': 'project', 'run_id': 'world-1',
                                        'dispatcher': 'new-driver', 'reason': '对话删除'})
    accept_handover(runs, 'world-1', 'new-driver', invitation)
    view = runs.snapshot('world-1', 'new-driver')
    args = dict(task_id='wrel1', expected_sequence=view['sequence'], reason='接替放行')
    with pytest.raises(DramaError):
        runs.claim('world-1', 'new-driver', dict(args, reassign_to='reviewer'))
    with pytest.raises(DramaError):
        runs.claim('world-1', 'chat', dict(args, reassign_to='chat'))
    packet = runs.claim('world-1', 'new-driver', dict(args, reassign_to='successor'))
    assert packet['delivery'] == 'tool' and packet['director'] == '导演稿'
    binding = packet['dispatch_binding']
    restored = runs.recover(packet['run_code'], 'successor', {'task_id': packet['task_code']})
    assert restored['dispatch_binding']['writer_generation'] == binding['writer_generation']
    assert restored['dispatch_binding']['dispatcher'] == 'new-driver'
    assert run_data(database, 'world-1')['tasks'][0]['staging'][0]['superseded']
    engine.dispose()


def test_world_release_precheck_shares_validator_and_rechecks_after_change(monkeypatch):
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    calls = []

    def validator(drama, db, row, data, final=None, **kwargs):
        calls.append({'world': json.loads(json.dumps(data.get('world'))), 'final': final})
        fingerprint = 'fp-%d' % len(data.get('world') or [])
        return {'valid': True, 'errors': [], 'actions': [],
                'diff': {'input_fingerprint': fingerprint, 'missing_snapshot': not data.get('world')}}

    monkeypatch.setattr(runs_module.pipeline_world, 'world_release_validate', validator, raising=False)
    monkeypatch.setattr(runs_module, 'check_result',
                        lambda task, result, data: {'candidate': {}, 'records': {}, 'checks': {}})
    monkeypatch.setattr(runs_module, 'publish_world',
                        lambda drama, db, row, data, final: {'world': 'doc-1'})
    monkeypatch.setattr(DirectorRuns, '_normalize_result', lambda self, data, task, result: result)
    statuses = []

    def fake_advance(db, row, data, phase):
        statuses.append(phase)
        return 'released'

    runs._advance = fake_advance
    add_run(database, 'world-1', world_release_run_data())

    # 预检：与正式提交同一校验器，不写库、不占回执。
    checked = runs.check('world-1', 'chat', {'task_id': 'wrel1', 'agent': 'world-author',
                                             'result': {'candidate': {}, 'self_checked': True}})
    assert checked['valid'] is True and checked['precheck'] is True and checked['received'] is False
    assert checked['precheck_token'] == 'fp-1'
    assert checked['world_check']['valid'] is True
    assert checked['note'].startswith('仅预检，未收稿')
    assert len(calls) == 1
    after_check = run_data(database, 'world-1')
    assert after_check['tasks'][0]['state'] == 'running' and 'receipt' not in after_check['tasks'][0]
    assert 'staging_isolation' not in after_check
    assert run_status(database, 'world-1') == 'running'

    receipt = runs.submit('world-1', 'chat', {'task_id': 'wrel1', 'agent': 'world-author',
                                              'precheck_token': 'fp-1',
                                              'result': {'candidate': {}, 'self_checked': True},
                                              'stop_after_release': True})
    assert receipt['prechecked'] is True and receipt['input_revision'] == 1
    assert len(calls) == 2
    stored = run_data(database, 'world-1')
    assert stored['release_stop']['requested_stop'] is True
    assert stored['release_stop']['downstream_started'] is False
    assert statuses == ['world_release']

    # 预检后资料被并发改动：正式提交返回新差异，不部分写入，并把本稿隔离留痕。
    add_run(database, 'world-2', world_release_run_data())
    first = runs.check('world-2', 'chat', {'task_id': 'wrel1', 'agent': 'world-author',
                                           'result': {'candidate': {}, 'self_checked': True}})
    assert first['precheck_token'] == 'fp-1'
    with database.transaction() as db:
        row = db.get(Entity, 'world-2')
        changed = json.loads(json.dumps(row.data))
        changed['world'].append({'id': 'p2', 'name': '未晴', 'type': '人物', 'version': 3})
        database.change(row, changed)
    with pytest.raises(DramaError) as changed_version:
        runs.submit('world-2', 'chat', {'task_id': 'wrel1', 'agent': 'world-author',
                                        'precheck_token': 'fp-1',
                                        'result': {'candidate': {}, 'self_checked': True}})
    assert changed_version.value.code == 'WORLD_VERSION_CHANGED'
    assert changed_version.value.extra['precheck_token'] == 'fp-2'
    assert changed_version.value.extra['isolated']['reason_code'] == 'world_version_changed'
    assert 'receipt' not in run_data(database, 'world-2')['tasks'][0]

    # 校验器返回全部同类错项时，预检原样带回错误、差异与可处理方式。
    def invalid(drama, db, row, data, final=None, **kwargs):
        return {'valid': False, 'errors': [
                    {'code': 'WORLD_SNAPSHOT_MISSING', 'step': 'snapshot', 'field': 'world',
                     'location': '项目', 'reason': '开工时保存的资产清单为空'},
                    {'code': 'WORLD_VERSION_CHANGED', 'step': 'assets', 'field': 'version',
                     'location': '夕阳山', 'reason': '开工后档案版本已变化'}],
                'actions': [{'code': 'REUSE_CURRENT', 'reason': '核实身份后显式采用当前档案'}],
                'diff': {'missing_snapshot': True, 'conflicts': []}}

    monkeypatch.setattr(runs_module.pipeline_world, 'world_release_validate', invalid, raising=False)
    add_run(database, 'world-3', world_release_run_data())
    with pytest.raises(DramaError) as missing:
        runs.check('world-3', 'chat', {'task_id': 'wrel1', 'agent': 'world-author',
                                       'result': {'candidate': {}, 'self_checked': True}})
    assert missing.value.code == 'WORLD_SNAPSHOT_MISSING'
    assert [item['code'] for item in missing.value.extra['errors']] == [
        'WORLD_SNAPSHOT_MISSING', 'WORLD_VERSION_CHANGED']
    details = missing.value.details()
    assert details['first_error']['code'] == 'WORLD_SNAPSHOT_MISSING'
    assert details['error_count'] == 2
    assert details['fixable'] == ['world', 'version']
    assert missing.value.extra['actions'][0]['code'] == 'REUSE_CURRENT'
    assert 'receipt' not in run_data(database, 'world-3')['tasks'][0]
    engine.dispose()


def test_concurrent_duplicate_submits_produce_one_receipt():
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    add_run(database, 'run-concurrent', release_run_data(issues=[]))
    runs.claim('run-concurrent', 'chat', {'task_id': 'rel1'})
    payload = {'task_id': 'rel1', 'agent': 'author-1', 'result': {}}

    def submit(_):
        return runs.submit('run-concurrent', 'chat', dict(payload))

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(submit, range(4)))
    assert len({item['receipt_id'] for item in receipts}) == 1
    stored = run_data(database, 'run-concurrent')
    assert len([task for task in stored['tasks'] if task.get('receipt')]) == 1
    assert run_status(database, 'run-concurrent') == 'released'
    # 并发重放不产生额外暂时隔离或重复回执。
    assert not [item for item in stored.get('staging_isolation') or []
                if item.get('reason_code') != 'superseded']
    engine.dispose()


# ------------------------------------------------- 原作者身份恢复与改派接手代交

def historical_run_data(*, conversation='driver-9', task_agent='author-1', state='ready',
                        claimed=True, phase='release', document_delivery=('release',)):
    """历史轮次：任务上没有派工绑定，作者会话不在轮次成员表，轮次只留调度会话。"""
    data = release_run_data(issues=[], state=state, claim=claimed)
    data['conversation'] = conversation
    data['agents'] = {'production': conversation}
    data['document_delivery'] = list(document_delivery)
    task = data['tasks'][0]
    task.update(agent=task_agent, phase=phase, dispatch_binding=None)
    task.pop('dispatch_binding', None)
    return data


def test_author_identity_recovery_without_binding_and_short_codes_in_content():
    """历史轮次无绑定 + 根会话携带作者身份：只凭任务短码恢复，不补登记也不拿根会话当归属。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    data = historical_run_data()
    # 存量轮次只在内容里保存短码，短编号登记行缺失；恢复必须按内容兜底解析。
    data['code'] = 'M829DN'
    data['tasks'][0]['code'] = 'KH4TDU'
    add_run(database, 'run-historical', data)

    view = runs.recover(None, 'root-main', {'task_id': 'KH4TDU', 'author': 'author-1'})
    binding = view['dispatch_binding']
    assert view['scope'] == 'author' and view['run_id'] == 'run-historical'
    assert view['run_code'] == 'M829DN' and view['task_code'] == 'KH4TDU'
    assert binding['conversation'] == 'driver-9' and binding['dispatcher'] == 'driver-9'
    assert binding['author'] == 'author-1' and binding['original_author'] == 'author-1'
    assert binding['writer_generation'] == 0 and binding['input_revision'] == 1
    assert binding['claimed'] is True and binding['state'] == 'ready'
    assert binding['delivery_mode'] == 'document' and view['delivery_mode'] == 'document'
    # 根会话只作为调用入口，不是轮次归属；恢复不补写短编号登记。
    assert binding['conversation'] != 'root-main'
    with database.transaction() as db:
        assert runs.short_ids.lookup(db, 'M829DN') is None
        assert runs.short_ids.lookup(db, 'KH4TDU') is None
        assert db.get(Entity, 'run-historical').data['tasks'][0].get('dispatch_binding') is None

    # 只传轮次短码、省略任务时，按作者唯一匹配自动关联同一任务。
    by_run = runs.recover('M829DN', 'root-main', {'author': 'author-1'})
    assert by_run['task_id'] == 'rel1' and by_run['task_code'] == 'KH4TDU'
    # 同一个作者与同一任务，正常调度会话和根会话返回同一份绑定字段。
    scheduler = runs.recover('M829DN', 'driver-9', {'author': 'author-1'})
    assert scheduler['dispatch_binding']['task_id'] == binding['task_id']
    assert scheduler['dispatch_binding']['conversation'] == binding['conversation']
    engine.dispose()


def test_recovered_author_binding_submits_formally_from_registered_identity():
    """主对话→司机→作者三级代理：根会话按登记身份恢复出司机绑定，登记身份可直接交稿并自动留痕。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    data = historical_run_data()
    data['tasks'][0].update(state='running')
    add_run(database, 'run-proxy', data)

    recovered = runs.recover('run-proxy', 'root-main', {'task_id': 'rel1', 'author': 'author-1'})
    binding = recovered['dispatch_binding']
    assert binding['conversation'] == 'driver-9'
    # 司机是本轮登记身份，可直接交稿；平台自动登记实际提交人，不要求先改派。
    receipt = runs.submit('run-proxy', 'root-main',
                          {'task_id': binding['task_id'], 'agent': 'driver-9',
                           'dispatch_binding': binding, 'result': {}})
    assert receipt['agent'] == 'driver-9'
    assert receipt['original_agent'] == 'author-1'
    assert receipt['submitted_by'] == 'driver-9'
    assert receipt['writer_changes'][-1]['reason'] == '交稿人自动登记'
    assert receipt['dispatch_binding']['author'] == 'driver-9'
    assert receipt['dispatch_binding']['original_author'] == 'author-1'
    assert receipt['dispatch_binding']['conversation'] == 'driver-9'
    assert receipt['dispatch_binding']['input_revision'] == 1
    assert receipt['dispatch_binding']['delivery_mode'] == 'document'
    stored = run_data(database, 'run-proxy')
    assert stored['tasks'][0]['state'] == 'received'
    assert stored['tasks'][0]['original_agent'] == 'author-1'
    assert stored['tasks'][0]['agent'] == 'driver-9'
    # 作者不能借恢复接口恢复调度，调度仍由司机负责。
    with pytest.raises(DramaError) as author_claim:
        runs.claim('run-proxy', 'author-1', {'task_id': 'rel1'})
    assert author_claim.value.code in ('DISPATCH_SESSION_MISMATCH', 'SCOPE_MISMATCH')
    engine.dispose()


def test_submission_authorization_table_rejects_reviewer_and_unrelated_session():
    """交稿授权表：本轮登记身份可提交，独立审核员不能提交创作稿，无关会话拒绝。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    for run_id in ('run-auth-author', 'run-auth-reviewer', 'run-auth-unrelated'):
        data = historical_run_data()
        data['tasks'][0]['state'] = 'running'
        data['agents']['review_1'] = 'reviewer-x'
        add_run(database, run_id, data)

    # 原作者（本任务责任人）直接提交。
    receipt = runs.submit('run-auth-author', 'driver-9',
                          {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})
    assert receipt['agent'] == 'author-1' and receipt['submitted_by'] == 'author-1'
    # 独立审核员不能提交创作稿。
    with pytest.raises(DramaError) as reviewer:
        runs.submit('run-auth-reviewer', 'driver-9',
                    {'task_id': 'rel1', 'agent': 'reviewer-x', 'result': {}})
    assert reviewer.value.code == 'SCOPE_MISMATCH'
    assert reviewer.value.extra['reason_code'] == 'REVIEWER_CANNOT_CREATE'
    # 与本轮无关的会话不能代交，也不泄露其他轮次资料。
    with pytest.raises(DramaError) as unrelated:
        runs.submit('run-auth-unrelated', 'stranger-chat',
                    {'task_id': 'rel1', 'agent': 'stranger-chat', 'result': {}})
    assert unrelated.value.code == 'SUBMITTER_NOT_AUTHORIZED'
    assert unrelated.value.extra['next_action']
    assert not run_data(database, 'run-auth-unrelated')['tasks'][0].get('receipt')
    engine.dispose()


def test_submit_by_task_short_code_only_and_duplicate_keeps_original_receipt():
    """交稿可只传任务短码：平台自动定位轮次与任务；重复提交不覆盖已收稿。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    data = historical_run_data(claimed=True, state='running')
    add_run(database, 'run-short', data)
    with database.transaction() as db:
        row = db.get(Entity, 'run-short')
        task = runs._payload_task(db, row, row.data, {'task_id': 'rel1'}, 'run-short')
        code = runs._task_code(db, row, task)
    assert runs_module.short_ids.is_valid(code)

    first = runs.submit(code, 'driver-9', {'task_id': code, 'agent': 'author-1', 'result': {}})
    assert first['task_code'] == code and first['receipt_id']
    again = runs.submit(code, 'driver-9', {'task_id': code, 'agent': 'author-1', 'result': {}})
    assert again['receipt_id'] == first['receipt_id'] and again.get('reused') is not True
    stored = run_data(database, 'run-short')
    assert len([task for task in stored['tasks'] if task.get('receipt')]) == 1
    engine.dispose()


def test_author_recovery_rejects_unclaimed_cross_run_stale_generation_and_dispatcher():
    """作者身份恢复的拒绝矩阵：未领取、跨轮次短码、旧接管代次和旧调度者都不放行。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    add_run(database, 'run-identity', historical_run_data(claimed=False, state='ready'))
    other_data = historical_run_data(conversation='driver-other')
    other_data['tasks'][0]['id'] = 'rel-other'
    add_run(database, 'run-other', other_data)
    with database.transaction() as db:
        other_row = db.get(Entity, 'run-other')
        other_code = runs._task_code(db, other_row, other_row.data['tasks'][0])
    # 未领取的任务不能按作者身份恢复交稿，错误里带交付方式和原因码。
    with pytest.raises(DramaError) as unclaimed:
        runs.recover('run-identity', 'root-main', {'task_id': 'rel1', 'author': 'author-1'})
    assert unclaimed.value.code == 'NOT_CLAIMED'
    assert unclaimed.value.extra['reason_code'] == 'NOT_CLAIMED'
    assert unclaimed.value.extra['delivery_mode'] == 'document'
    # 跨轮次任务短码仍拒绝，不按作者身份改交其他轮次任务。
    with pytest.raises(DramaError) as cross:
        runs.recover('run-identity', 'root-main', {'task_id': other_code,
                                                   'author': 'author-1'})
    assert cross.value.code in ('TASK_NOT_IN_RUN', 'RUN_NOT_FOUND')

    # 接管后旧代次和旧调度者身份都过期；当前调度者按作者身份恢复仍可用。
    take_over(runs, 'run-identity', 'driver-9', 'driver-new')
    with pytest.raises(DramaError) as stale_generation:
        runs.recover('run-identity', 'root-main', {'task_id': 'rel1', 'author': 'author-1',
                                                  'takeover_generation': 0})
    assert stale_generation.value.code == 'DISPATCH_SESSION_MISMATCH'
    with pytest.raises(DramaError) as stale_dispatcher:
        runs.recover('run-identity', 'root-main', {'task_id': 'rel1', 'author': 'author-1',
                                                   'dispatcher': 'driver-9'})
    assert stale_dispatcher.value.code == 'DISPATCH_SESSION_MISMATCH'
    # 该任务未领取，当前调度者仍需先恢复领取；这里只核对调度代次校验已通过。
    with pytest.raises(DramaError) as still_unclaimed:
        runs.recover('run-identity', 'root-main', {'task_id': 'rel1', 'author': 'author-1',
                                                   'takeover_generation': 1})
    assert still_unclaimed.value.code == 'NOT_CLAIMED'
    engine.dispose()


def test_reassign_successor_submits_with_latest_binding_after_author_unavailable():
    """原作者不可用：调度者显式改派后由接手者代交成功；无关会话和旧绑定都无效。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    data = historical_run_data()
    data['tasks'][0]['state'] = 'running'
    add_run(database, 'run-reassign', data)
    with database.transaction() as db:
        sequence = db.get(Entity, 'run-reassign').version
    stale = runs.recover('run-reassign', 'driver-9', {'task_id': 'rel1'})['dispatch_binding']

    # 与本轮无关的会话不能代交。
    with pytest.raises(DramaError) as unrelated:
        runs.submit('run-reassign', 'stranger-chat',
                    {'task_id': 'rel1', 'agent': 'stranger-chat', 'result': {}})
    assert unrelated.value.code == 'SUBMITTER_NOT_AUTHORIZED'

    packet = runs.claim('run-reassign', 'driver-9',
                        {'task_id': 'rel1', 'reassign_to': 'author-2', 'reason': '原作者会话不可用',
                         'expected_sequence': sequence})
    binding = packet['dispatch_binding']
    assert packet['agent'] == 'author-2' and binding['author'] == 'author-2'
    assert binding['original_author'] == 'author-1' and binding['writer_generation'] == 1
    assert binding['dispatcher'] == 'driver-9' and binding['claimed'] is True
    stored = run_data(database, 'run-reassign')['tasks'][0]
    assert stored['writer_changes'][-1]['from'] == 'author-1'
    assert stored['writer_changes'][-1]['to'] == 'author-2'

    # 改派后旧绑定提交按过期拒绝，不覆盖新领取记录。
    with pytest.raises(DramaError) as old_binding:
        runs.submit('run-reassign', 'driver-9',
                    {'task_id': 'rel1', 'agent': 'author-2', 'dispatch_binding': stale,
                     'result': {}})
    assert old_binding.value.code == 'CONFLICT'
    assert old_binding.value.extra['reason_code'] == 'DISPATCH_SESSION_MISMATCH'

    # 接手者只读恢复拿到最新绑定分量，按该绑定正式提交并签发回执。
    recovered = runs.recover('run-reassign', 'author-2', {'task_id': 'rel1'})
    assert recovered['dispatch_binding']['writer_generation'] == 1
    assert recovered['dispatch_binding']['author'] == 'author-2'
    receipt = runs.submit('run-reassign', 'driver-9',
                          {'task_id': 'rel1', 'agent': 'author-2',
                           'dispatch_binding': recovered['dispatch_binding'], 'result': {}})
    assert receipt['agent'] == 'author-2' and receipt['original_agent'] == 'author-1'
    assert receipt['submitted_by'] == 'author-2' and receipt['writer_changes'][-1]['to'] == 'author-2'
    assert receipt['dispatch_binding']['writer_generation'] == 1
    # 显式改派后由接手者走工具交付；交稿时自动登记的接手不改变原交付方式。
    assert receipt['dispatch_binding']['delivery_mode'] == 'tool'
    engine.dispose()


def test_unavailable_author_and_dispatcher_are_replaced_by_registered_successor():
    """原作者与原调度会话都不存在时：新负责人接管原轮次、改派接手并补交完整稿。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    data = historical_run_data(conversation='lost-driver')
    data['tasks'][0]['state'] = 'running'
    add_run(database, 'run-lost', data)
    # 新负责人登记为当前调度者，原轮次、稿件与进度保留。
    invitation = runs.restore_scheduler({'project_id': 'project', 'run_id': 'run-lost',
                                        'dispatcher': 'new-driver', 'reason': '原调度会话已删除'})
    accept_handover(runs, 'run-lost', 'new-driver', invitation)
    with database.transaction() as db:
        sequence = db.get(Entity, 'run-lost').version
    packet = runs.claim('run-lost', 'new-driver',
                        {'task_id': 'rel1', 'reassign_to': 'successor-2',
                         'reason': '原作者会话已删除', 'expected_sequence': sequence})
    assert packet['agent'] == 'successor-2'
    assert packet['dispatch_binding']['dispatcher'] == 'new-driver'
    assert packet['dispatch_binding']['original_author'] == 'author-1'
    receipt = runs.submit('run-lost', 'new-driver',
                          {'task_id': 'rel1', 'agent': 'successor-2',
                           'dispatch_binding': packet['dispatch_binding'], 'result': {}})
    assert receipt['agent'] == 'successor-2' and receipt['original_agent'] == 'author-1'
    assert receipt['dispatch_binding']['dispatcher'] == 'new-driver'
    engine.dispose()


def test_world_release_delivery_mode_defaults_to_document_without_delivery_list():
    """世界放行缺交付名单时仍按文稿交付返回；非文稿任务保持工具交付。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    data = historical_run_data(phase='world_release', document_delivery=())
    add_run(database, 'run-world-doc', data)
    view = runs.recover('run-world-doc', 'root-main', {'task_id': 'rel1', 'author': 'author-1'})
    assert view['delivery_mode'] == 'document'
    assert view['dispatch_binding']['delivery_mode'] == 'document'
    for field in runs_module.DISPATCH_BINDING_FIELDS:
        assert field in view['dispatch_binding'], field
    review = historical_run_data(phase='review', document_delivery=())
    add_run(database, 'run-tool-doc', review)
    tool_view = runs.recover('run-tool-doc', 'root-main', {'task_id': 'rel1',
                                                           'author': 'author-1'})
    assert tool_view['delivery_mode'] == 'tool'
    engine.dispose()


# ------------------------------------------------- 拒收原因、归属错误码与换司机通道

def test_submit_rejections_always_carry_reason_code_reason_and_next_action():
    """任何隔离或拒收都带稳定原因码、一句话原因和下一步，不返回空 isolated。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'released'
    paused = historical_run_data()
    paused['tasks'][0]['state'] = 'running'
    add_run(database, 'run-paused', paused, status='paused')
    # 平台不再因暂停/人工打断封锁交稿：暂停过的轮次照常预检、交稿并签发回执。
    receipt = runs.submit('run-paused', 'driver-9',
                          {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})
    assert receipt['task_id'] == 'rel1' and receipt['receipt_id']
    checked = runs.check('run-paused', 'driver-9', {'task_id': 'rel1', 'agent': 'author-1',
                                                    'result': {}})
    assert checked['valid'] is True and checked['precheck'] is True

    # 与本轮无关的会话：给出专门的授权原因码，不误报轮次不存在，也不落库伪造隔离记录。
    unrelated = historical_run_data()
    add_run(database, 'run-unrelated', unrelated)
    with pytest.raises(DramaError) as stranger:
        runs.submit('run-unrelated', 'stranger-chat',
                    {'task_id': 'rel1', 'agent': 'stranger-chat', 'result': {}})
    assert stranger.value.code == 'SUBMITTER_NOT_AUTHORIZED'
    assert stranger.value.extra['isolated']['reason_code'] == 'submitter_not_authorized'
    assert stranger.value.extra['isolated']['next_action']
    # 轮次真的不存在时才用轮次不存在原因码。
    with pytest.raises(DramaError) as missing:
        runs.submit('missing-run', 'driver-9', {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})
    assert missing.value.extra['reason_code'] == 'RUN_NOT_FOUND'
    assert missing.value.extra['isolated']['reason_code'] == 'run_not_found'

    # 未领取与不同稿重复提交分别给未领取和已被新回执取代的原因，均有下一步。
    unclaimed = historical_run_data(claimed=False, state='running')
    add_run(database, 'run-unclaimed', unclaimed)
    with pytest.raises(DramaError) as not_claimed:
        runs.submit('run-unclaimed', 'driver-9', {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})
    assert not_claimed.value.extra['isolated']['reason_code'] == 'not_claimed'
    assert not_claimed.value.extra['isolated']['next_action']
    received = historical_run_data()
    received['tasks'][0]['state'] = 'running'
    add_run(database, 'run-received', received)
    first = runs.submit('run-received', 'driver-9', {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})
    with pytest.raises(DramaError) as superseded:
        runs.submit('run-received', 'driver-9',
                    {'task_id': 'rel1', 'agent': 'author-1', 'result': {'changed': 1}})
    assert superseded.value.code == 'ALREADY_RECEIVED'
    assert superseded.value.extra['isolated']['reason_code'] == 'superseded'
    assert superseded.value.extra['needs_author_confirmation'] is True
    assert superseded.value.extra['isolated']['next_action']
    stored = run_data(database, 'run-received')
    assert stored['tasks'][0]['receipt']['receipt_id'] == first['receipt_id']
    engine.dispose()


def stage_handover_data(stage, *, conversation='driver-9', received=False):
    """素材规划、生图备图、物理世界整理三种阶段的轮次：无审核任务，但允许换司机。"""
    data = historical_run_data(conversation=conversation)
    data['production_stage'] = stage
    data['tasks'] = [{'id': 'stage-task', 'phase': 'world' if stage == 'world' else 'production',
                      'name': '当前任务', 'outputs': ['body'], 'scope': None,
                      'agent': 'author-1', 'state': 'running', 'order': 0, 'claimed_at': 1}]
    if received:
        data['tasks'].append({'id': 'stage-done', 'phase': 'production', 'name': '已收稿任务',
                              'outputs': ['body'], 'scope': None, 'agent': 'author-2',
                              'state': 'received', 'order': 1, 'claimed_at': 1,
                              'receipt': {'receipt_id': 'old-receipt'}})
    data['agents'] = {'production': 'author-1'}
    return data


def test_stage_handover_covers_world_image_plan_and_prepare_without_touching_received():
    """换司机通道覆盖素材规划、生图备图和物理世界整理；未收稿任务随轮次换人，已收稿不变。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    for index, stage in enumerate(('world', 'image_plan', 'image_prepare')):
        run_id = 'run-stage-%d' % index
        add_run(database, run_id, stage_handover_data(stage, received=True))
        result = take_over(runs, run_id, 'driver-9', 'new-driver',
                           {'reason': '原司机会话已删除，按用户授权换人'}, mode='transfer_review')
        assert result['handover_type'] == 'driver' and result['dispatcher'] == 'new-driver'
        assert result['takeovers'] == 1 and result['stage'] == {
            'world': '物理世界整理', 'image_plan': '素材规划',
            'image_prepare': '生图备图'}[stage]
        assert [item['task_id'] for item in result['pending_tasks']] == ['stage-task']
        stored = run_data(database, run_id)
        assert stored['dispatch_owner']['agent_id'] == 'new-driver'
        handover = stored['stage_handovers'][-1]
        assert handover['from'] == 'driver-9' and handover['to'] == 'new-driver'
        assert handover['isolated_review_preserved'] is False
        assert handover['received_tasks_unchanged'] == ['stage-done']
        # 已收稿任务的责任人和回执保持不变；未收稿任务仍归原作者，等待新调度者推进。
        tasks = {task['id']: task for task in stored['tasks']}
        assert tasks['stage-done']['agent'] == 'author-2'
        assert tasks['stage-done']['receipt']['receipt_id'] == 'old-receipt'
        assert tasks['stage-task']['original_agent'] == 'author-1'
        assert tasks['stage-task']['agent'] != 'author-1' and tasks['stage-task']['state'] == 'ready'
        assert tasks['stage-task'].get('claimed_at') is None
    # 独立审核交接仍走隔离审核通道，不并入换司机。
    add_run(database, 'run-review-handover', review_run_data(tasks=[review_task('rv1')]))
    reviewed = take_over(runs, 'run-review-handover', 'chat', 'review-driver-2',
                         mode='transfer_review')
    assert reviewed['handover_type'] == 'isolated_review'
    assert reviewed['dispatcher'] == 'review-driver-2'
    engine.dispose()



# ------------------------------------------------ 世界放行：空清单、逐项差异与确认沿用

def test_recovery_view_separates_snapshot_states_and_reports_stage_conflict():
    """恢复视图区分开工快照的四种状态；步骤与任务冲突时停止并按事实报告，不默认导演流程。"""
    engine, database = project_database()
    runs = director(database)

    def view_of(run_id, world_marker):
        data = world_release_run_data()
        data.pop('production_stage', None)
        data['steps'] = {'world': {'id': 'world', 'name': '物理世界整理',
                                   'outputs': ['资产记录', '本集变化'], 'rules': [],
                                   'instructions': '执行本项'},
                         'world_review': {'id': 'world_review', 'name': '物理世界记录审核',
                                          'outputs': ['逐条审核结论'], 'rules': [],
                                          'instructions': '执行本项'}}
        if world_marker == 'missing':
            data.pop('world')
        elif world_marker == 'invalid':
            data['world'] = '夕阳山'
        elif world_marker == 'entry':
            data['world'] = [{'id': 'p1', 'name': '夕阳山'}]
        else:
            data['world'] = []
        add_run(database, run_id, data)
        return runs.recover(run_id, 'chat', {'task_id': 'wrel1'})

    missing = view_of('snap-missing', 'missing')
    assert missing['world']['snapshot_state'] == 'missing'
    assert missing['world']['snapshot_missing'] is True
    assert '缺失' in missing['next_action'] or '快照' in missing['next_action']

    empty = view_of('snap-empty', 'empty')
    # 空列表是开工时的已知状态，不等于缺快照；提示按未知逐项确认。
    assert empty['world']['snapshot_state'] == 'empty'
    assert empty['world']['snapshot_empty'] is True
    assert empty['world']['snapshot_missing'] is False
    assert '未知' in empty['next_action'] or '逐项确认' in empty['next_action']

    invalid = view_of('snap-invalid', 'invalid')
    assert invalid['world']['snapshot_state'] == 'invalid'
    assert invalid['world']['snapshot_missing'] is True
    assert invalid['world']['snapshot_problems']

    entry = view_of('snap-entry', 'entry')
    assert entry['world']['snapshot_state'] == 'present'
    assert entry['world']['snapshot_missing'] is False
    assert [item['field'] for item in entry['world']['snapshot_problems']] == ['version']

    # 无 production_stage 的单阶段轮次按步骤和任务推断为世界整理。
    assert missing['stage'] == 'world' and missing['stage_source'] in ('steps', 'tasks')
    # 步骤指向导演流程、任务却是世界整理时停止报告，不猜阶段。
    conflict = world_release_run_data()
    conflict.pop('production_stage', None)
    add_run(database, 'stage-conflict', conflict)
    conflicted = runs.recover('stage-conflict', 'chat', {'task_id': 'wrel1'})
    assert conflicted['stage'] is None
    assert conflicted['stage_conflict']['reason']
    with database.transaction() as db:
        assert runs._console_stage_of(db.get(Entity, 'stage-conflict').data) is None
    engine.dispose()


def test_world_confirm_records_adoptions_idempotent_and_rejects_stale_preview(monkeypatch):
    """放行前确认沿用：写采用记录并保留原稿与回执，重复确认幂等，版本再变按新差异退回。"""
    engine, database = project_database()
    drama = DramaService(SimpleNamespace(db=database, config={}))
    mcp = SimpleNamespace(db=database, drama=drama)
    runs = DirectorRuns(mcp, {'review': {'concurrent_reviewers': 1}})
    candidate = {'资产记录': {'assets': [
        {'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡', 'initial_state': '午后'},
        {'name': '岸边树荫', 'type': '场地', 'description': '岸边树荫', 'initial_state': '空无一人'},
        {'name': '未晴', 'type': '人物', 'description': '短发少女', 'initial_state': '刚出场'}],
        'relations': []},
        '本集变化与待确认项': {'scenes': [{'scene': '场01', 'handoff': '按采用导演稿'}],
                              'pending': []}}
    with database.transaction() as db:
        database.add(db, 'drama_episode', {'no': 2}, id='ep2', parent='project')
        database.add(db, 'drama_document', {'type': 'script', 'episode_id': 'ep2',
                                            'project_id': 'project', 'title': '第02集剧本',
                                            'draft': '第二集剧本正文。', 'revision': 2},
                     id='script2', parent='ep2')
        database.add(db, 'drama_document', {'type': 'director_design', 'episode_id': 'ep2',
                                            'project_id': 'project', 'title': '第02集导演稿',
                                            'draft': '场01 夕阳山下。', 'revision': 2},
                     id='director2', parent='ep2')
        sunset = drama.save_asset_profile(db, 'project', {
            'name': '夕阳山', 'type': '场地', 'description': '公用说明'})['id']
        weiqing = drama.save_asset_profile(db, 'project', {
            'name': '未晴', 'type': '人物', 'description': '短发少女'})['id']
    data = world_release_run_data()
    data.update(world=[], world_draft=candidate, prior_check=None, prior_adoption=None,
                request={'project_id': 'project', 'episode_id': 'ep2', 'revision': 1},
                adopted={'document_id': 'director2', 'revision': 2},
                adopted_script={'document_id': 'script2', 'revision': 2})
    data['steps']['world_review'] = {'id': 'world_review', 'name': '物理世界记录审核',
                                     'outputs': ['逐条审核结论'], 'rules': [], 'instructions': '执行本项'}
    add_run(database, 'world-1', data)
    monkeypatch.setattr(runs_module, 'check_result',
                        lambda task, result, data: {'candidate': candidate,
                                                    'records': candidate['资产记录'], 'checks': {}})
    submission = {'task_id': 'wrel1', 'agent': 'world-author',
                  'result': {'candidate': candidate, 'self_checked': True}}

    # 预检：逐项给出候选档案、当前版本、位置、原因、允许操作与下游影响，并给预览令牌。
    with pytest.raises(DramaError) as precheck:
        runs.check('world-1', 'chat', dict(submission))
    assert precheck.value.code in runs_module.WORLD_RELEASE_CODES
    extra = precheck.value.extra
    preview = extra['reuse_preview']
    assert preview['preview_version'] and preview['preview_version'] == extra['preview_version']
    items = {item['name']: item for item in preview['items']}
    sunset_item = items['夕阳山']
    assert sunset_item['status'] == 'candidate' and sunset_item['location']
    assert sunset_item['candidates'][0]['profile_id'] == sunset
    assert sunset_item['candidates'][0]['current_version'] == 1
    assert sunset_item['reason'] and sunset_item['allowed_actions']
    assert items['岸边树荫']['status'] == 'new' and not items['岸边树荫']['blocking']
    assert extra['blockers']
    assert run_data(database, 'world-1')['tasks'][0]['state'] == 'running'

    adoptions = [{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': 1},
                 {'name': '未晴', 'profile_id': weiqing, 'adopted_version': 1}]
    confirmed = runs.confirm_world_reuse('world-1', 'chat', {
        **submission, 'adoptions': adoptions, 'preview_version': extra['preview_version'],
        'reason': '同名同实体，按当前档案沿用'})
    assert confirmed['confirmed'] is True and confirmed['valid'] is True
    assert confirmed['blockers'] == []
    stored = run_data(database, 'world-1')
    # 原开工快照、原稿与回执都不改写；只追加采用记录与确认人、时间、原因。
    assert stored['world'] == [] and stored['world_draft']['资产记录']['assets']
    assert stored['tasks'][0]['state'] == 'running' and 'receipt' not in stored['tasks'][0]
    assert {item['profile_id'] for item in stored['world_adoptions']} == {sunset, weiqing}
    assert stored['world_reuse']['confirmation_id'] == confirmed['confirmation_id']
    assert stored['world_reuse']['confirmed_by'] == 'world-author'
    assert stored['world_reuse']['reason'] == '同名同实体，按当前档案沿用'
    assert stored['world_release_blockers'] == []
    assert stored['world_reuse_history'][-1]['confirmation_id'] == confirmed['confirmation_id']
    # 合并后的候选可直接预检通过：沿用档案的旧新建字段已去掉，公用说明沿用档案。
    passed = runs.check('world-1', 'chat', dict(submission))
    assert passed['valid'] is True and passed['precheck'] is True

    # 同一份资料重复确认：返回原记录，不新增确认历史。
    repeated = runs.confirm_world_reuse('world-1', 'chat', {
        **submission, 'adoptions': adoptions, 'preview_version': passed['precheck_token'],
        'reason': '同名同实体，按当前档案沿用'})
    assert repeated['confirmed'] is True and repeated['already_confirmed'] is True
    assert len(run_data(database, 'world-1')['world_reuse_history']) == 1

    # 预览后档案版本再变：退回新差异与新的预览令牌，旧令牌不能确认。
    with database.transaction() as db:
        row = db.get(Entity, sunset)
        database.change(row, {**row.data, 'description': '公用说明（新）'})
    with pytest.raises(DramaError) as stale:
        runs.confirm_world_reuse('world-1', 'chat', {
            **submission, 'adoptions': adoptions, 'preview_version': passed['precheck_token'],
            'reason': '按新版本沿用'})
    assert stale.value.code == 'WORLD_VERSION_CHANGED'
    assert stale.value.extra['preview_version'] != passed['precheck_token']
    assert stale.value.extra['reuse_preview']['preview_version'] == stale.value.extra['preview_version']
    assert stale.value.extra['blockers']
    engine.dispose()


def test_world_confirm_rejects_unauthorized_and_unclaimed_without_leaking():
    """确认沿用沿用交稿授权：无关会话不确认轮次是否存在，未领取先要求领取。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    add_run(database, 'world-confirm', world_release_run_data())
    adoptions = [{'name': '夕阳山', 'profile_id': 'p1', 'adopted_version': 2}]
    with pytest.raises(DramaError) as unauthorized:
        runs.confirm_world_reuse('world-confirm', 'stranger',
                                 {'task_id': 'wrel1', 'agent': 'stranger',
                                  'adoptions': adoptions})
    assert unauthorized.value.code == 'SUBMITTER_NOT_AUTHORIZED'
    # 无权时不确认轮次存在、也不确认仍在等收稿。
    assert '仍然有效' not in unauthorized.value.message
    # 审核员代交他人任务同样拒绝，并报范围不匹配而不是笼统“未授权”。
    with pytest.raises(DramaError) as reviewer:
        runs.confirm_world_reuse('world-confirm', 'chat',
                                 {'task_id': 'wrel1', 'agent': 'reviewer-1',
                                  'adoptions': adoptions})
    assert reviewer.value.code == 'SCOPE_MISMATCH'
    assert '仍然有效' not in reviewer.value.message
    unclaimed_data = world_release_run_data(task_id='wrel2')
    unclaimed_data['tasks'][0].pop('claimed_at')
    add_run(database, 'world-unclaimed', unclaimed_data)
    with pytest.raises(DramaError) as unclaimed:
        runs.confirm_world_reuse('world-unclaimed', 'chat',
                                 {'task_id': 'wrel2', 'agent': 'world-author',
                                  'adoptions': adoptions})
    assert unclaimed.value.code == 'NOT_CLAIMED'
    engine.dispose()


def test_world_release_submit_rolls_back_when_confirmed_version_changes(monkeypatch):
    """确认沿用后档案再变：正式提交在事务内重验失败并整体回滚，不部分写入、不签发回执。"""
    engine, database = project_database()
    drama = DramaService(SimpleNamespace(db=database, config={}))
    runs = DirectorRuns(SimpleNamespace(db=database, drama=drama),
                        {'review': {'concurrent_reviewers': 1}})
    candidate = {'资产记录': {'assets': [
        {'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡', 'initial_state': '午后'},
        {'name': '岸边树荫', 'type': '场地', 'description': '岸边树荫', 'initial_state': '空无一人'}],
        'relations': []},
        '本集变化与待确认项': {'scenes': [{'scene': '场01', 'handoff': '按采用导演稿'}],
                              'pending': []}}
    with database.transaction() as db:
        database.add(db, 'drama_episode', {'no': 2}, id='ep2', parent='project')
        database.add(db, 'drama_document', {'type': 'script', 'episode_id': 'ep2',
                                            'project_id': 'project', 'title': '第02集剧本',
                                            'draft': '第二集剧本正文。', 'revision': 2},
                     id='script2', parent='ep2')
        database.add(db, 'drama_document', {'type': 'director_design', 'episode_id': 'ep2',
                                            'project_id': 'project', 'title': '第02集导演稿',
                                            'draft': '场01 夕阳山下。', 'revision': 2},
                     id='director2', parent='ep2')
        sunset = drama.save_asset_profile(db, 'project', {
            'name': '夕阳山', 'type': '场地', 'description': '公用说明'})['id']
    data = world_release_run_data()
    data.update(world=[], world_draft=candidate, prior_check=None, prior_adoption=None,
                request={'project_id': 'project', 'episode_id': 'ep2', 'revision': 1},
                adopted={'document_id': 'director2', 'revision': 2},
                adopted_script={'document_id': 'script2', 'revision': 2})
    data['steps']['world_review'] = {'id': 'world_review', 'name': '物理世界记录审核',
                                     'outputs': ['逐条审核结论'], 'rules': [],
                                     'instructions': '执行本项'}
    add_run(database, 'world-1', data)
    monkeypatch.setattr(runs_module, 'check_result',
                        lambda task, result, data: {'candidate': candidate,
                                                    'records': candidate['资产记录'], 'checks': {}})
    submission = {'task_id': 'wrel1', 'agent': 'world-author',
                  'result': {'candidate': candidate, 'self_checked': True}}
    confirmed = runs.confirm_world_reuse('world-1', 'chat', {
        **submission,
        'adoptions': [{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': 1}],
        'reason': '同名同实体，按当前档案沿用'})
    assert confirmed['confirmed'] is True
    checked = runs.check('world-1', 'chat', dict(submission))
    assert checked['valid'] is True
    before = run_data(database, 'world-1')
    # 确认之后、正式提交之前档案版本又变：事务内重验失败，整笔交稿回滚。
    with database.transaction() as db:
        row = db.get(Entity, sunset)
        database.change(row, {**row.data, 'description': '公用说明（新）'})
    with pytest.raises(DramaError) as stale:
        runs.submit('world-1', 'chat', {**submission,
                                        'precheck_token': checked['precheck_token']})
    assert stale.value.code == 'WORLD_VERSION_CHANGED'
    stored = run_data(database, 'world-1')
    assert 'receipt' not in stored['tasks'][0]
    assert stored['tasks'][0]['state'] == 'running'
    assert stored['world'] == []
    assert stored['world_draft'] == before['world_draft']
    assert stored['world_adoptions'] == before['world_adoptions']
    assert stored['world_reuse_history'] == before['world_reuse_history']
    assert 'world_documents' not in stored


# ---------------------------------------------------------------- 跨入口隐患 P0-3 / P0-4 / P0-5 / P1-2
def test_received_task_content_verdict_is_readable_across_check_stage_and_submit():
    """旧回执只能证明原稿：同稿只读沿用，不同稿在各入口都不得判本次通过。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-verdict', data)
    runs.claim('run-verdict', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-verdict')['draft']
    first_result = {'design': changed_design(draft, value='新动作甲'), 'self_checked': True,
                    'resolutions': {'1': '已把旧动作改成新动作甲'}}
    first = runs.submit('run-verdict', 'chat',
                        {'task_id': 'rel1', 'agent': 'author-1', 'result': first_result})
    assert first['receipt_id']

    # 同一份内容换等价写法（短序号 -> 完整问题编号）仍按同稿：返回原回执，不判为新交稿。
    same_note = first_result['resolutions']['1']
    checked_same = runs.check('run-verdict', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': first_result['design'], 'self_checked': True,
                   'resolutions': {'rv1:1': same_note}}})
    assert checked_same['valid'] is True and checked_same['received'] is True
    assert checked_same['same_content'] is True and checked_same['content_match'] == 'same'
    assert checked_same['content_verdict']['matched_by'] == 'normalized'
    assert checked_same['receipt']['receipt_id'] == first['receipt_id']

    # 不同稿：不得按已收稿通过，也不得把旧回执当成本次回执带出去。
    different_result = {'design': first_result['design'], 'self_checked': True,
                        'resolutions': {'1': '换成另外处理说明'}}
    checked_diff = runs.check('run-verdict', 'chat',
                              {'task_id': 'rel1', 'agent': 'author-1', 'result': different_result})
    assert checked_diff['valid'] is False and checked_diff['received'] is False
    assert checked_diff['already_received'] is True and checked_diff['stale_receipt'] is True
    assert checked_diff['reason_code'] == 'CONTENT_MISMATCH'
    assert checked_diff['content_match'] == 'different'
    assert checked_diff['same_content'] is False
    assert 'receipt' not in checked_diff

    # 暂存入口同样区分同稿/异稿：同稿只读返回，异稿只保留候选、不给回执。
    staged_same = runs.stage('run-verdict', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': first_result['design'], 'self_checked': True,
                   'resolutions': {'rv1:1': same_note}}})
    assert staged_same['received'] is True and staged_same['reused'] is True
    assert staged_same['same_content'] is True and staged_same['content_match'] == 'same'
    staged_diff = runs.stage('run-verdict', 'chat',
                             {'task_id': 'rel1', 'agent': 'author-1', 'result': different_result})
    assert staged_diff['received'] is False and staged_diff['already_received'] is True
    assert staged_diff['stale_receipt'] is True and staged_diff['reason_code'] == 'CONTENT_MISMATCH'
    assert 'receipt' not in staged_diff and staged_diff['received_receipt']['receipt_id'] == first['receipt_id']

    # 正式提交异稿：按冲突退回并保留原回执，不把本次正文当成已收稿。
    with pytest.raises(DramaError) as conflict:
        runs.submit('run-verdict', 'chat',
                    {'task_id': 'rel1', 'agent': 'author-1', 'result': different_result})
    assert conflict.value.status == 409 and conflict.value.code == 'ALREADY_RECEIVED'
    assert conflict.value.extra['content_match'] == 'different'
    assert conflict.value.extra['same_content'] is False
    assert conflict.value.extra['receipt']['receipt_id'] == first['receipt_id']
    stored = run_data(database, 'run-verdict')['tasks'][0]
    assert stored['state'] == 'received' and stored['receipt']['receipt_id'] == first['receipt_id']
    assert stored['result']['design'] == first_result['design']
    engine.dispose()


def test_round_snapshot_receipt_exposes_raw_and_normalized_fingerprints():
    """轮次快照回执同时给出原始与规范化内容指纹，字段名与预检一致；历史回执从任务记录回填。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-fingerprint', release_run_data(issues=[release_issue()]))
    runs.claim('run-fingerprint', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-fingerprint')['draft']
    result = {'design': changed_design(draft, value='新动作乙'), 'self_checked': True,
              'resolutions': {'1': '已把旧动作改成新动作乙'}}
    first = runs.submit('run-fingerprint', 'chat',
                         {'task_id': 'rel1', 'agent': 'author-1', 'result': result})
    assert first['raw_fingerprint'] and first['normalized_fingerprint']
    assert first['raw_fingerprint'] != first['normalized_fingerprint']

    receipt = runs.snapshot('run-fingerprint', 'chat')['receipts'][0]
    assert receipt['receipt_id'] == first['receipt_id']
    assert receipt['raw_fingerprint'] == first['raw_fingerprint']
    assert receipt['normalized_fingerprint'] == first['normalized_fingerprint']

    # 同稿换等价写法：预检给出的已收稿指纹与快照回执同名同值，原始不同、规范化相同。
    checked = runs.check('run-fingerprint', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': result['design'], 'self_checked': True,
                   'resolutions': {'rv1:1': result['resolutions']['1']}}})
    assert checked['receipt']['raw_fingerprint'] == receipt['raw_fingerprint']
    assert checked['content_verdict']['raw_fingerprint'] == receipt['raw_fingerprint']
    assert checked['content_verdict']['normalized_fingerprint'] == receipt['normalized_fingerprint']
    assert checked['content_verdict']['submitted_fingerprint'] != receipt['raw_fingerprint']
    assert (checked['content_verdict']['submitted_normalized_fingerprint']
            == receipt['normalized_fingerprint'])

    # 历史回执没存两类指纹时，快照从任务记录回填，回读口径不变。
    with database.transaction() as db:
        row = db.get(Entity, 'run-fingerprint')
        task = row.data['tasks'][0]
        task['receipt'].pop('raw_fingerprint')
        task['receipt'].pop('normalized_fingerprint')
        database.change(row, {**row.data})
    legacy = runs.snapshot('run-fingerprint', 'chat')['receipts'][0]
    assert legacy['raw_fingerprint'] == first['raw_fingerprint']
    assert legacy['normalized_fingerprint'] == first['normalized_fingerprint']
    engine.dispose()


def test_event_subscription_resolves_run_and_task_short_codes_to_one_internal_run():
    """事件订阅先把轮次短码、任务短码解析成内部轮次编号；唤醒只发生在该轮次。"""
    import threading
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    data = historical_run_data(claimed=True, state='running')
    add_run(database, 'run-event', data)
    with database.transaction() as db:
        row = db.get(Entity, 'run-event')
        task = runs._payload_task(db, row, row.data, {'task_id': 'rel1'}, 'run-event')
        task_code = runs._task_code(db, row, task)
        run_code = runs._run_code(db, row)
    assert task_code and run_code
    assert runs._event_key('run-event', 'driver-9') == 'run-event'
    assert runs._event_key(run_code, 'driver-9') == 'run-event'
    assert runs._event_key(task_code, 'driver-9') == 'run-event'
    with pytest.raises(DramaError) as unrelated:
        runs._event_key(task_code, 'stranger-chat')
    assert unrelated.value.code in ('RUN_NOT_FOUND', 'NOT_FOUND')

    class FakeLoop:
        def __init__(self):
            self.calls = 0

        def is_closed(self):
            return False

        def call_soon_threadsafe(self, callback):
            self.calls += 1
            callback()

    same_loop, other_loop = FakeLoop(), FakeLoop()
    same_wake, other_wake = threading.Event(), threading.Event()
    runs.subscribers['run-event'].add((same_loop, same_wake))
    runs.subscribers['run-other'].add((other_loop, other_wake))
    # 正式收稿等动作现在都按内部编号唤醒；任务短码只用于定位，不直接作为唤醒键。
    runs._notify(run_code)
    assert not same_wake.is_set() and not other_wake.is_set()
    runs._notify('run-event')
    assert same_wake.is_set() and same_loop.calls == 1
    assert not other_wake.is_set() and other_loop.calls == 0
    engine.dispose()


def test_resume_scope_aliases_stop_single_node_serial_and_full_resume_clears_release_stop():
    """只恢复当前节点的三种写法等价；单节点放行不连写，明确恢复全流程才解除放行即停。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    for alias in ('only_current', 'recover_only', 'stop_after_release'):
        name = 'run-scope-' + alias
        data = release_run_data(issues=[release_issue()])
        data['pause'] = {'kind': 'timeout', 'message': '等待超时', 'task_id': 'rel1', 'at': 1}
        data['release_stop'] = {'task_id': 'rel1', 'at': 1, 'requested_stop': True,
                                'downstream_started': False}
        add_run(database, name, data, status='paused')
        view = runs.resume(name, 'chat', {alias: True})
        assert view['status'] == 'running'
        assert view['resume_scope']['scope'] == 'current_node'
        assert view['resume_scope']['task_id'] == 'rel1'
        assert view['resume_scope']['downstream_started'] is False
        stored = run_data(database, name)
        assert stored['resume_scope']['scope'] == 'current_node'
        assert stored['release_stop']['requested_stop'] is True
        # 单节点恢复范围内，本步放行只记录“未自动续写”，不改连写目标、不补开轮次。
        with runs.lock, runs.database.transaction() as db:
            row = db.get(Entity, name)
            runs._maybe_continue_serial(db, row, row.data, 'released')
        skipped = run_data(database, name)['serial_skipped']
        assert skipped['resume_scope']['scope'] == 'current_node'
        assert '未自动续写' in skipped['reason']

    # 明确恢复全流程：解除本次恢复的放行即停限制。
    data = release_run_data(issues=[release_issue()])
    data['pause'] = {'kind': 'timeout', 'message': '等待超时', 'task_id': 'rel1', 'at': 1}
    data['resume_scope'] = {'scope': 'current_node', 'run_id': 'run-scope-full',
                            'task_id': 'rel1', 'downstream_started': False}
    data['release_stop'] = {'task_id': 'rel1', 'at': 1, 'requested_stop': True,
                            'downstream_started': False}
    add_run(database, 'run-scope-full', data, status='paused')
    full = runs.resume('run-scope-full', 'chat', {})
    assert full['resume_scope']['scope'] == 'full'
    stored = run_data(database, 'run-scope-full')
    assert 'release_stop' not in stored
    assert stored['resume_scope']['scope'] == 'full'
    engine.dispose()


def test_start_after_input_revision_change_reports_differences_instead_of_reusing_round():
    """开工依据（导演稿修订）变了：不再静默沿用旧轮次进度，先列出差异等用户明确继续。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    runs._advance = lambda db, row, data, phase: 'running'
    with database.transaction() as db:
        database.add(db, 'drama_document', {'type': 'script', 'revision': 3, 'draft': '剧本正文'},
                     id='doc-script', parent='project')
        database.add(db, 'drama_document', {'type': 'director_design', 'revision': 1, 'draft': '导演稿'},
                     id='doc-director', parent='project')
    request = {'project_id': 'project', 'episode_id': 'ep', 'stage': 'storyboard',
               'director_document_id': 'doc-director', 'revision': 1, 'request_id': 'sig-1'}
    with database.transaction() as db:
        signature = runs._input_signature(db, request)
    data = release_run_data(issues=[release_issue()])
    data.update(request={'project_id': 'project', 'episode_id': 'ep', 'stage': 'storyboard',
                         'director_document_id': 'doc-director', 'revision': 1,
                         'request_id': 'sig-1'},
                production_stage='storyboard', input_signature=signature)
    add_run(database, 'run-old', data)
    # 导演稿改版后按同一开工依据重开：返回差异说明和原轮次入口，不新建或沿用旧进度。
    with database.transaction() as db:
        document = db.get(Entity, 'doc-director')
        database.change(document, {**document.data, 'revision': 2})
    with database.transaction() as db:
        changed = runs._reuse_run(db, 'chat', data['request'])
    reused, view = changed
    assert reused is None and view['status'] == 'waiting'
    assert view['reason_code'] == 'INPUT_VERSION_CHANGED' and view['input_changed'] is True
    assert view['existing_round']['run_id'] == 'run-old'
    assert view['continue']['action'] == 'resume'
    differences = {item['field']: item for item in view['blockers']}
    assert differences['director_document_id']['previous_revision'] == 1
    assert differences['director_document_id']['current_revision'] == 2
    assert '第1版' in differences['director_document_id']['message']
    # 依据未变时仍按原行为复用旧轮次，不重复派工。
    with database.transaction() as db:
        document = db.get(Entity, 'doc-director')
        database.change(document, {**document.data, 'revision': 1})
    with database.transaction() as db:
        same_row, changed_view = runs._reuse_run(db, 'chat', data['request'])
    assert same_row is not None and changed_view is None
    engine.dispose()

    engine.dispose()


# ---------------------------------------------------------------- 跨入口隐患 P0-3 / P0-4 / P0-5 / P1-2


# ---------------------------------------------------------------- 派工归属、交法与日志（P1）
def test_dispatch_delivery_contract_records_required_channel_and_outcomes():
    """每次派工只给一个有效交稿动作；要求交法、实际渠道、预检/暂存/正式收稿结果分开记录。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture)
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-dispatch', release_run_data(issues=[release_issue()]))
    packet = runs.claim('run-dispatch', 'chat', {'task_id': 'rel1', 'turn_id': 'turn-1',
                                                 'plugin_version': 'plugin-1.6.2'})
    action = packet['submit_action']
    assert action['action'] == 'chat_final_reply' and action['mode'] == 'document'
    assert action['accepts_chat_final_reply'] is True and action['requires_full_text'] is True
    binding = packet['dispatch_binding']
    assert binding['dispatch_generation'] == 1 and binding['turn_id'] == 'turn-1'
    assert binding['required_delivery'] == 'document' and binding['episode_id'] == 'episode'
    task = run_data(database, 'run-dispatch')['tasks'][0]
    assert task['dispatch_binding_history'][-1]['event'] == 'established'
    assert task['dispatch_binding_history'][-1]['reason'] == 'claimed'
    claim_event = capture.of_kind('drama_dispatch.event')[-1]
    assert claim_event['event'] == 'claim' and claim_event['dispatch_generation'] == 1
    assert claim_event['required_delivery'] == 'document' and 'length' in claim_event

    # 预检只记录，不改轮次数据，也不签发回执。
    draft = run_data(database, 'run-dispatch')['draft']
    result = {'design': changed_design(draft, value='新动作甲'), 'self_checked': True,
              'resolutions': {'1': '已把旧动作改成新动作甲'}}
    before = run_data(database, 'run-dispatch')
    checked = runs.check('run-dispatch', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                  'result': result,
                                                  'delivery_channel': 'chat_final_reply',
                                                  'check_version': 'rules-7',
                                                  'plugin_version': 'plugin-1.6.2'})
    assert checked['valid'] is True and run_data(database, 'run-dispatch') == before
    precheck = capture.of_kind('drama_dispatch.event')[-1]
    assert precheck['event'] == 'precheck' and precheck['result'] == 'passed'
    assert precheck['delivery_channel'] == 'chat_final_reply'
    assert precheck['required_delivery'] == 'document' and precheck['delivery_matches'] is True
    assert precheck['check_version'] == 'rules-7'
    assert precheck['backend_version'] and precheck['plugin_version'] == 'plugin-1.6.2'

    # 暂存记录渠道、两类指纹、派工代次与校验版本，但暂存成功不算正式收稿。
    staged = runs.stage('run-dispatch', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                 'result': result,
                                                 'delivery_channel': 'chat_final_reply',
                                                 'resend_reason': 'same_content_recapture'})
    assert staged['staged']['delivery_channel'] == 'chat_final_reply'
    assert staged['staged']['dispatch_generation'] == 1
    assert staged['staged']['fingerprint'] and staged['staged']['normalized_fingerprint']
    stage_event = capture.of_kind('drama_dispatch.event')[-1]
    assert stage_event['event'] == 'stage' and stage_event['result'] == 'staged'
    assert stage_event['raw_fingerprint'] and stage_event['normalized_fingerprint']
    assert stage_event['resend_reason'] == 'same_content_recapture'

    # 正式收稿：回执记录要求交法与实际渠道；活动绑定清理并保留原因和历史。
    receipt = runs.submit('run-dispatch', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                   'result': result,
                                                   'delivery_channel': 'chat_final_reply'})
    assert receipt['delivery'] == 'document' and receipt['delivery_channel'] == 'chat_final_reply'
    after = run_data(database, 'run-dispatch')['tasks'][0]
    assert 'dispatch_binding' not in after
    cleared = after['dispatch_binding_history'][-1]
    assert cleared['event'] == 'cleared' and cleared['reason'] == 'receipt_accepted'
    assert cleared['detail']['receipt_id'] == receipt['receipt_id']
    accepted = capture.of_kind('drama_dispatch.event')[-1]
    assert accepted['event'] == 'submit' and accepted['result'] == 'accepted'
    assert accepted['receipt_id'] == receipt['receipt_id']
    assert accepted['delivery_channel'] == 'chat_final_reply'

    # 工具正式交稿成功后不再收聊天回执：同稿重复投递只复用原回执，并记双入口重复通知。
    duplicate = runs.submit('run-dispatch', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                      'result': result,
                                                      'delivery_channel': 'tool_submit',
                                                      'resend_reason': 'two_entry_notification'})
    assert duplicate['receipt_id'] == receipt['receipt_id']
    repeated = capture.of_kind('drama_dispatch.event')[-1]
    assert repeated['event'] == 'submit' and repeated['result'] == 'duplicate'
    assert repeated['resend_reason'] == 'two_entry_notification'

    # 异稿不再借旧回执：隔离并记录拒绝原因，日志只有元数据、不含正文。
    with pytest.raises(DramaError) as conflict:
        runs.submit('run-dispatch', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                             'result': {'design': changed_design(
                                                 draft, value='又改一处'),
                                                        'self_checked': True,
                                                        'resolutions': {'1': '再次修改'}},
                                             'delivery_channel': 'chat_final_reply'})
    assert conflict.value.code == 'ALREADY_RECEIVED'
    rejected = capture.of_kind('drama_dispatch.event')[-1]
    assert rejected['event'] == 'submit' and rejected['result'] == 'rejected'
    assert rejected['reason_code'] == 'superseded'
    stored = run_data(database, 'run-dispatch')
    assert '新动作甲' not in json.dumps(stored['dispatch_log'], ensure_ascii=False)
    assert all('backend_version' in item and 'plugin_version' in item
               for item in stored['dispatch_log'])
    engine.dispose()


def test_reassign_rebuilds_binding_with_reason_and_tool_delivery_not_misjudged():
    """显式改派重建绑定并保留原因历史；交法转为工具交稿后不因实际渠道不同误判。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture)
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-reassign2', release_run_data(issues=[release_issue()]))
    first = runs.claim('run-reassign2', 'chat', {'task_id': 'rel1', 'turn_id': 'turn-a'})
    assert first['submit_action']['action'] == 'chat_final_reply'
    with database.transaction() as db:
        sequence = db.get(Entity, 'run-reassign2').version
    second = runs.claim('run-reassign2', 'chat', {
        'task_id': 'rel1', 'reassign_to': 'author-2', 'reason': '接手自检',
        'expected_sequence': sequence, 'turn_id': 'turn-b'})
    assert second['submit_action']['mode'] == 'tool'
    assert second['submit_action']['switched_by_reassignment'] is True
    assert second['dispatch_binding']['author'] == 'author-2'
    assert second['dispatch_binding']['dispatch_generation'] == 2
    assert second['dispatch_binding']['turn_id'] == 'turn-b'
    history = run_data(database, 'run-reassign2')['tasks'][0]['dispatch_binding_history']
    events = [(item['event'], item['reason']) for item in history]
    assert ('cleared', 'reassigned') in events and ('established', 'reassigned') in events
    cleared = next(item for item in history
                   if item['event'] == 'cleared' and item['reason'] == 'reassigned')
    assert cleared['detail']['from'] == 'author-1' and cleared['detail']['to'] == 'author-2'
    assert second['binding_check']['consistent'] is True

    # 交法已是工具交稿，本次仍从聊天渠道到达：只记录渠道不一致，不收成错误。
    draft = run_data(database, 'run-reassign2')['draft']
    result = {'design': changed_design(draft, value='接手后的新动作'), 'self_checked': True,
              'resolutions': {'1': '已把旧动作改成接手后的新动作'}}
    receipt = runs.submit('run-reassign2', 'chat', {'task_id': 'rel1', 'agent': 'author-2',
                                                    'result': result,
                                                    'delivery_channel': 'chat_final_reply'})
    assert receipt['receipt_id'] and receipt['delivery'] == 'tool'
    assert receipt['delivery_channel'] == 'chat_final_reply'
    accepted = capture.of_kind('drama_dispatch.event')[-1]
    assert accepted['event'] == 'submit' and accepted['result'] == 'accepted'
    assert accepted['required_delivery'] == 'tool'
    assert accepted['delivery_channel'] == 'chat_final_reply'
    assert accepted['delivery_matches'] is False
    assert accepted['dispatch_generation'] == 2
    engine.dispose()


def test_recovery_checks_each_task_separately_and_logs_trigger_per_task():
    """同一会话可同时负责多个任务：恢复按任务分别核对归属、待收回合与场次，并逐次留痕。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture)
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[])
    data['tasks'].append({'id': 'rel2', 'phase': 'release', 'name': '原作者自检放行',
                          'outputs': ['design'], 'scope': {'start': 2, 'end': 2},
                          'agent': 'author-1', 'state': 'ready', 'order': 1})
    add_run(database, 'run-two', data)
    # 同一作者会话同时负责两场：两场各自已有领取记录与派工绑定，待收回合分开记。
    with runs.lock, database.transaction() as db:
        row = db.get(Entity, 'run-two')
        stored = deepcopy(row.data)
        for task_id, turn in (('rel1', 'turn-a'), ('rel2', 'turn-b')):
            item = next(task for task in stored['tasks'] if task['id'] == task_id)
            item.update(state='running', claimed_at=int(time.time()), claim_agent='author-1',
                        dispatch_turn=turn)
            runs._store_dispatch_binding(stored, item, db=db, row=row,
                                         reason='claimed', by='chat')
        database.change(row, stored)

    # 恢复动作记录本次恢复的轮次、任务、触发来源、派工代次与场次，而不是只记会话。
    first = runs.recover('run-two', 'chat', {'task_id': 'rel1', 'trigger': 'startup'})
    assert first['binding_check']['trigger'] == 'startup'
    assert first['binding_check']['local_binding_missing'] is True
    assert first['binding_check']['restored_from'] == 'platform_dispatch'
    assert first['dispatch_binding']['turn_id'] == 'turn-a'
    assert first['task']['scope'] is None
    assert first['binding_check']['claim_state'] == 'claimed'
    second = runs.recover('run-two', 'chat', {'task_id': 'rel2', 'trigger': 'reconnect'})
    assert second['dispatch_binding']['turn_id'] == 'turn-b'
    assert second['task']['scope'] == {'start': 2, 'end': 2}
    assert second['binding_check']['trigger'] == 'reconnect'
    events = [item for item in capture.of_kind('drama_dispatch.event')
              if item['event'] == 'recover']
    assert {item['task_id'] for item in events} == {'rel1', 'rel2'}
    assert {item['trigger'] for item in events} == {'startup', 'reconnect'}
    assert all(item['episode_id'] == 'episode' for item in events)
    assert all(item['run_id'] == 'run-two' for item in events)
    assert all(item['dispatch_generation'] == 1 for item in events)

    # 本地记录属于其他任务时不直接沿用：恢复视图列出差异，认领直接拒绝。
    stale = first['dispatch_binding']
    mismatch = runs.recover('run-two', 'chat', {'task_id': 'rel2',
                                                'dispatch_binding': stale,
                                                'trigger': 'reconnect'})
    codes = {item['code'] for item in mismatch['binding_check']['issues']}
    assert 'LOCAL_TASK_ID_MISMATCH' in codes and mismatch['binding_check']['consistent'] is False
    with pytest.raises(DramaError) as refused:
        runs.claim('run-two', 'chat', {'task_id': 'rel1',
                                       'dispatch_binding': second['dispatch_binding']})
    assert refused.value.code == 'TASK_NOT_IN_RUN'

    # 平台也没有认领记录时明确提示接手，不自动代领。
    add_run(database, 'run-unclaimed', release_run_data(issues=[], claim=False))
    unclaimed = runs.recover('run-unclaimed', 'chat', {'task_id': 'rel1'})
    check = unclaimed['binding_check']
    assert check['claim_required'] is True and check['claim_state'] == 'unclaimed'
    assert check['takeover_hint'] and '接管' in check['takeover_hint']
    assert '接管' in unclaimed['next_action'] or '接手' in unclaimed['next_action']
    assert run_data(database, 'run-unclaimed')['tasks'][0].get('claimed_at') is None
    engine.dispose()


def test_manual_interrupt_is_marked_separately_from_recoverable_pause():
    """人工中断单独标记：只有用户明确叫停标 manual，超时断线仍按可恢复暂停。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture)
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-manual', release_run_data(issues=[]))
    runs.claim('run-manual', 'chat', {'task_id': 'rel1'})
    runs.fail('run-manual', 'chat', {'task_id': 'rel1', 'error': '用户叫停本轮',
                                     'reason_kind': 'user_stop'})
    paused = run_data(database, 'run-manual')
    assert paused['pause']['manual_interrupt'] is True
    assert paused['pause']['interrupt_class'] == 'manual'
    view = runs.recover('run-manual', 'chat', {'task_id': 'rel1', 'trigger': 'state_change'})
    assert view['interrupt']['manual'] is True and view['interrupt']['class'] == 'manual'
    assert view['pause']['manual_interrupt'] is True
    pause_event = [item for item in capture.of_kind('drama_dispatch.event')
                   if item['event'] == 'pause'][-1]
    assert pause_event['manual_interrupt'] is True and pause_event['interrupt_class'] == 'manual'
    assert pause_event['reason_code'] == 'user_stop'

    add_run(database, 'run-timeout2', release_run_data(issues=[]))
    runs.claim('run-timeout2', 'chat', {'task_id': 'rel1'})
    runs.fail('run-timeout2', 'chat', {'task_id': 'rel1', 'error': '等待超时',
                                       'reason_kind': 'timeout'})
    timeout = run_data(database, 'run-timeout2')
    assert timeout['pause']['manual_interrupt'] is False
    assert timeout['pause']['interrupt_class'] == 'automatic'
    auto_view = runs.recover('run-timeout2', 'chat', {'task_id': 'rel1'})
    assert auto_view['interrupt']['manual'] is False
    assert auto_view['interrupt']['class'] == 'automatic'
    engine.dispose()


def test_output_limit_pause_is_automatic_and_recoverable_not_user_stop():
    """作者回合达到输出上限按“作者输出上限”暂停：非人工叫停、无 USER_STOPPED 阻塞、可续跑。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-limit', release_run_data(issues=[]))
    runs.claim('run-limit', 'chat', {'task_id': 'rel1'})
    message = ('作者回合达到单回合输出上限（max-tokens），正文未完整；'
               '失败步骤：作者回合结束；待补交范围：本任务全部未交内容')
    failed = runs.fail('run-limit', 'chat', {
        'task_id': 'rel1', 'error': message, 'reason_kind': 'output_limit'})

    # 暂停类型与标签：output_limit 是可恢复的自动暂停，不进入用户叫停集合。
    assert 'output_limit' in runs_module.PAUSE_KINDS
    assert runs_module.PAUSE_LABELS['output_limit'] == '作者输出上限'
    assert 'output_limit' not in runs_module.USER_STOP_KINDS
    stop = runs_module.user_stop_state({'pause': {'kind': 'output_limit'}})
    assert stop['stopped'] is False and stop['label'] == '作者输出上限'

    pause = run_data(database, 'run-limit')['pause']
    assert pause['kind'] == 'output_limit'
    assert pause['manual_interrupt'] is False and pause['interrupt_class'] == 'automatic'
    assert 'USER_STOPPED' not in pause['blocked_by'] and pause['blocked_by'] == []
    assert failed['status'] == 'paused'
    # 任务、领取记录、错误、失败步骤与待补交范围保留，不按叫停丢弃或改写。
    stored = run_data(database, 'run-limit')
    task = stored['tasks'][0]
    assert task['state'] == 'running' and task['claimed_at'] == 1
    assert task['error'] == message and stored['error'] == message
    assert task['error_history'][-1]['error'] == message

    # 暂停视图、恢复摘要与派工事件都不把它说成“用户明确叫停”。
    view = runs.recover('run-limit', 'chat', {'task_id': 'rel1'})
    assert view['status'] == 'interrupted'
    assert '可继续' in view['status_label'] and '作者输出上限' in view['status_label']
    assert view['user_stopped'] is False and view['stop'] is None
    assert view['pause']['kind'] == 'output_limit' and view['pause']['label'] == '作者输出上限'
    assert view['pause']['manual_interrupt'] is False
    assert view['interrupt']['manual'] is False and view['interrupt']['class'] == 'automatic'
    assert view['interrupt']['label'] == '作者输出上限'
    assert view['blocked_by'] == [] and view['recovery']['blocked_by'] == []
    assert view['auto_resume_allowed'] is True
    assert '可自动续跑' in view['recovery']['next_action']
    pause_event = [item for item in capture.of_kind('drama_dispatch.event')
                   if item['event'] == 'pause'][-1]
    assert pause_event['reason_code'] == 'output_limit'
    assert pause_event['manual_interrupt'] is False
    assert pause_event['interrupt_class'] == 'automatic'
    assert 'USER_STOPPED' not in (pause_event.get('blocked_by') or [])

    # 续跑可正常恢复运行，暂停归档为自动中断，旧错误保留待补交。
    resumed = runs.resume('run-limit', 'chat', {'scope': 'full'})
    assert resumed['status'] == 'running'
    assert run_status(database, 'run-limit') == 'running'
    after = run_data(database, 'run-limit')
    assert 'pause' not in after and 'error' in after
    archived = after['pause_history'][-1]
    assert archived['kind'] == 'output_limit' and archived['manual_interrupt'] is False
    assert after['tasks'][0]['state'] == 'ready' and after['tasks'][0]['error'] == message
    running_view = runs.recover('run-limit', 'chat', {'task_id': 'rel1'})
    assert running_view['status'] == 'running' and running_view['user_stopped'] is False
    assert running_view['pause'] is None

    # 防回归：宿主取消仍按原人工中断语义，归入用户叫停并阻塞自动续跑。
    add_run(database, 'run-cancel', release_run_data(issues=[]))
    runs.claim('run-cancel', 'chat', {'task_id': 'rel1'})
    runs.fail('run-cancel', 'chat', {'task_id': 'rel1', 'error': '用户取消本轮',
                                     'reason_kind': 'host_cancel'})
    cancel = run_data(database, 'run-cancel')
    assert cancel['pause']['kind'] == 'host_cancel'
    assert cancel['pause']['manual_interrupt'] is True
    assert cancel['pause']['interrupt_class'] == 'manual'
    assert 'USER_STOPPED' in cancel['pause']['blocked_by']
    cancel_view = runs.recover('run-cancel', 'chat', {'task_id': 'rel1'})
    assert cancel_view['user_stopped'] is True and cancel_view['status'] == 'manual_stop'
    assert '已叫停' in cancel_view['status_label'] and '宿主取消中断' in cancel_view['status_label']
    assert cancel_view['interrupt']['manual'] is True and cancel_view['interrupt']['class'] == 'manual'
    engine.dispose()

# ---------------------------------------------------------------- 段清单版本与段短编号（task-45 转传）
def test_dispatch_freezes_segment_list_version_and_assigns_short_codes():
    """开工下发段清单时同时写版本并按本轮分配段短编号，预检和正式提交沿用同版。"""
    engine, database = memory_database()
    runs = director(database)
    segments = [{'id': 'seg-1', 'no': 1, 'order': 1, 'duration': 5,
                 'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 5}]},
                {'id': 'seg-2', 'no': 2, 'order': 2, 'duration': 6,
                 'shot_coverage': [{'shot': 'S02', 'start': 0, 'end': 6}]}]
    for segment in segments:
        with database.transaction() as db:
            database.add(db, 'drama_segment', {key: value for key, value in segment.items()
                                               if key != 'id'}, id=segment['id'], parent='episode')
    inputs = {'segments': [dict(item) for item in segments]}
    with database.transaction() as db:
        runs._freeze_segment_list(db, inputs, 'run-seg')
    version = inputs['segment_list_version']
    assert version and len(version) == 12
    assert all(item.get('short_code') for item in inputs['segments'])
    # 同一轮同一清单重复下发时版本与短编号稳定；换清单则版本变化。
    again = {'segments': [dict(item) for item in segments]}
    with database.transaction() as db:
        runs._freeze_segment_list(db, again, 'run-seg')
    assert again['segment_list_version'] == version
    assert [item['short_code'] for item in again['segments']] == \
           [item['short_code'] for item in inputs['segments']]
    changed = {'segments': [dict(segments[0], duration=9)]}
    with database.transaction() as db:
        runs._freeze_segment_list(db, changed, 'run-seg')
    assert changed['segment_list_version'] != version
    engine.dispose()

def test_author_identity_recovery_also_checks_binding_and_logs_task_scope():
    """根会话按登记身份恢复作者视图时同样核对归属，并记录恢复的任务、场次与触发来源。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture)
    data = historical_run_data()
    data['tasks'][0].update(state='running', claimed_at=1, dispatch_turn='turn-7')
    add_run(database, 'run-root', data)
    view = runs.recover('run-root', 'root-main', {'task_id': 'rel1', 'author': 'author-1',
                                                  'trigger': 'reconnect'})
    assert view['scope'] == 'author'
    check = view['binding_check']
    assert check['trigger'] == 'reconnect' and check['claim_state'] == 'claimed'
    assert check['local_binding_missing'] is True
    assert check['restored_from'] == 'platform_dispatch'
    assert view['submit_action']['mode'] == 'document'
    assert view['turn_id'] == 'turn-7'
    events = [item for item in capture.of_kind('drama_dispatch.event')
              if item['event'] == 'recover']
    assert events and events[-1]['scope'] == 'author'
    assert events[-1]['task_id'] == 'rel1' and events[-1]['run_id'] == 'run-root'
    assert events[-1]['trigger'] == 'reconnect' and events[-1]['turn_id'] == 'turn-7'
    engine.dispose()


# ---------------------------------------------------------------- 轮次暂停自动续跑与三态区分（P0-1）
def _paused_release_run(database, run_id, *, pause=None, extra=None, task_extra=None,
                        tasks_extra=None):
    data = release_run_data(issues=[release_issue()])
    data['pause'] = pause or {'kind': 'timeout', 'message': '等待超时', 'task_id': 'rel1',
                              'at': 1}
    data['tasks'][0].update({'error': '等待超时', 'error_code': 'timeout'})
    data['tasks'][0].update(task_extra or {})
    if tasks_extra:
        data['tasks'].extend(tasks_extra)
    data.update(extra or {})
    add_run(database, run_id, data, status='paused')
    return data


def test_recoverable_pause_receipt_auto_resumes_and_keeps_three_facts_separate():
    """可恢复暂停在收稿后自动续跑；轮次已恢复、监督已建立、下一任务已领取各自独立。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    _paused_release_run(database, 'run-auto', tasks_extra=[
        {'id': 'rel2', 'phase': 'release', 'name': '续写第二场', 'outputs': ['design'],
         'scope': None, 'agent': 'author-1', 'state': 'ready', 'order': 1}])
    draft = run_data(database, 'run-auto')['draft']
    result = {'design': changed_design(draft, value='自动续跑稿'), 'self_checked': True,
              'resolutions': {'1': '已把旧动作改成自动续跑稿'}}

    # 暂停中的旧错误保留历史；收稿后当前错误清空，历史标记已解除但旧原因仍可追溯。
    receipt = runs.submit('run-auto', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                               'result': result})
    state = receipt['recovery_state']
    assert receipt['received'] is True and receipt['auto_resumed'] is True
    assert state['run_resumed'] is True and state['supervisor_established'] is False
    assert state['next_task_claimed'] is False
    assert receipt['blocked_by'] == []
    stored = run_data(database, 'run-auto')
    assert 'error' not in stored['tasks'][0] and 'error' not in stored
    assert stored['tasks'][0]['error_history'][0]['resolved_by'] == 'receipt'
    assert run_status(database, 'run-auto') == 'running'
    # 只记录一次“轮次已恢复”；不能把收稿重复发成多条恢复通知。
    notices = [item for item in stored['recovery_notices'] if item['event'] != 'run_paused']
    assert [item['event'] for item in notices].count('run_recovered') == 1
    assert all(item['recovery_state']['run_resumed'] for item in notices)
    cursor = stored['recovery_cursor']
    assert cursor and cursor != runs_module.RECOVERY_CURSOR_BASE

    # 新的监督登记与领取是另外两个事实：监督建立不冒充轮次已恢复，领取也不冒充监督已建立。
    watch = runs.watch('run-auto', 'sup-1', {'dispatcher': 'chat', 'supervisor_id': 'sup-1',
                                             'state': 'established'})
    assert watch['watch']['state'] == 'established'
    assert watch['recovery_state']['supervisor_established'] is True
    assert watch['recovery_state']['next_task_claimed'] is False
    claimed = runs.claim('run-auto', 'sup-1', {'task_id': 'rel2', 'dispatcher': 'chat',
                                               'supervisor_id': 'sup-1',
                                               'supervisor_generation':
                                                   watch['watch']['generation']})
    assert claimed['recovery_state']['next_task_claimed'] is True
    assert claimed['recovery_state']['supervisor_established'] is True
    assert claimed['dispatch_binding']['author'] == 'author-1'

    feed = runs._recovery_feed('chat', {'run_id': 'run-auto'}, None, with_snapshot=True)
    assert feed['reset'] is True and feed['snapshot']
    snapshot = feed['snapshot'][0]
    assert snapshot['recovery_state']['supervisor_established'] is True
    # 按游标只补发之后的通知；重复同一通知不重复记账。
    resumed = runs.resume('run-auto', 'chat', {'scope': 'full'})
    assert resumed['status'] == 'running'
    replay = runs._recovery_feed('chat', {'run_id': 'run-auto'}, cursor)
    assert replay['reset'] is False
    kinds = [item['event'] for item in replay['events']]
    assert 'run_resumed' in kinds
    assert kinds.count('run_resumed') == 1
    again = runs._recovery_feed('chat', {'run_id': 'run-auto'}, replay['cursor'])
    assert again['events'] == []
    engine.dispose()


def test_running_auto_resume_false_does_not_mean_blocked_and_recovery_events_carry_advance():
    """运行中 auto_resume_allowed 恒为 false 只表示“暂停后能否自动续跑”；无阻塞时仍可推进。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True)
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-running', data)

    recovered = runs.recover('run-running', 'chat', {'task_id': 'rel1'})
    assert recovered['paused'] is False
    assert recovered['state'] in ('ready', 'resumed', 'idle')
    assert recovered['blocked_by'] == [] and recovered['recovery']['blocked_by'] == []
    assert recovered['auto_resume_allowed'] is False
    assert recovered['recovery']['auto_resume_allowed'] is False
    assert recovered['eligibility']['advance']['allowed'] is True
    assert recovered['eligibility']['submit']['allowed'] is True

    claimed = runs.claim('run-running', 'chat', {'task_id': 'rel1', 'dispatcher': 'chat'})
    assert claimed['recovery_state']['next_task_claimed'] is False
    feed = runs._recovery_feed('chat', {'run_id': 'run-running'}, None, with_snapshot=True)
    snapshot = feed['snapshot'][0]
    assert snapshot['paused'] is False and snapshot['blocked_by'] == []
    assert snapshot['auto_resume_allowed'] is False
    assert snapshot['eligibility']['advance']['allowed'] is True
    event = next(item for item in feed['events'] if item['event'] == 'task_claimed')
    assert event['paused'] is False and event['blocked_by'] == []
    assert event['auto_resume_allowed'] is False
    assert event['state'] in ('ready', 'resumed', 'idle')
    assert event['eligibility']['advance']['allowed'] is True

    # 插件实际消费的 SSE 帧也保留这些字段：快照与事件都不能把它们过滤掉。
    async def frames():
        stream = runs.recovery_events('chat', {'run_id': 'run-running'})
        snapshot_frame = await anext(stream)
        event_frame = await anext(stream)
        await stream.aclose()
        return snapshot_frame, event_frame

    snapshot_raw, event_raw = asyncio.run(frames())
    snapshot_frame = json.loads(snapshot_raw[len('data: '):].strip())
    event_frame = json.loads(event_raw[len('data: '):].strip())
    assert snapshot_frame['runs'][0]['paused'] is False
    assert snapshot_frame['runs'][0]['blocked_by'] == []
    assert snapshot_frame['runs'][0]['auto_resume_allowed'] is False
    assert snapshot_frame['runs'][0]['eligibility']['advance']['allowed'] is True
    assert event_frame['event'] == 'task_claimed'
    assert event_frame['paused'] is False and event_frame['blocked_by'] == []
    assert event_frame['auto_resume_allowed'] is False
    assert event_frame['eligibility']['advance']['allowed'] is True
    engine.dispose()


def test_auto_resume_blocks_manual_stop_waiting_material_permission_retry_scope_and_others():
    """人工叫停、缺料、权限拒绝、反复失败、仅补交、放行即停与其他任务未解除都不自动续跑。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'

    def submit_after_pause(run_id):
        draft = run_data(database, run_id)['draft']
        result = {'design': changed_design(draft, value='阻塞校验稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成阻塞校验稿'}}
        return runs.submit(run_id, 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                            'result': result})

    cases = []
    _paused_release_run(database, 'run-wait', extra={
        'waiting_material': {'missing': ['世界资产清单'], 'task_id': 'rel1'}})
    cases.append(('run-wait', 'WAITING_MATERIAL'))
    _paused_release_run(database, 'run-perm', pause={
        'kind': 'rejected', 'message': '身份不符', 'task_id': 'rel1', 'at': 1,
        'permission_denied': True, 'source': 'permission', 'error_code': 'PERMISSION_DENIED'})
    cases.append(('run-perm', 'PERMISSION_DENIED'))
    _paused_release_run(database, 'run-retry', pause={
        'kind': 'timeout', 'message': '反复失败', 'task_id': 'rel1', 'at': 1,
        'retry_count': 3}, extra={'error_history': [
            {'at': 1, 'task_id': 'rel1', 'error_code': 'timeout', 'error': '失败',
             'resolved_at': None} for _ in range(3)]})
    cases.append(('run-retry', 'RETRY_LIMIT_REACHED'))
    _paused_release_run(database, 'run-resubmit', pause={
        'kind': 'timeout', 'message': '仅补交', 'task_id': 'rel1', 'at': 1,
        'recovery_scope': {'scope': 'resubmit_only'}})
    cases.append(('run-resubmit', 'RESUBMIT_ONLY'))
    _paused_release_run(database, 'run-release-stop', extra={
        'release_stop': {'task_id': 'rel1', 'requested_stop': True, 'at': 1}})
    cases.append(('run-release-stop', 'RELEASE_STOP'))
    _paused_release_run(database, 'run-node-only', pause={
        'kind': 'timeout', 'message': '只恢复当前场', 'task_id': 'rel1', 'at': 1,
        'recovery_scope': {'scope': 'current_node'}})
    cases.append(('run-node-only', 'RELEASE_STOP'))
    _paused_release_run(database, 'run-other', tasks_extra=[
        {'id': 'other', 'phase': 'release', 'name': '其他任务', 'outputs': ['design'],
         'agent': 'author-2', 'state': 'running', 'claimed_at': 1, 'order': 2,
         'error': '其他任务失败', 'error_code': 'timeout'}])
    cases.append(('run-other', 'OTHER_BLOCKERS'))

    for run_id, blocker in cases:
        receipt = submit_after_pause(run_id)
        assert receipt['received'] is True, run_id
        assert receipt['auto_resumed'] is False, run_id
        assert blocker in receipt['blocked_by'], (run_id, receipt['blocked_by'])
        assert receipt['recovery_state']['run_resumed'] is False, run_id
        assert run_status(database, run_id) == 'paused', run_id
        stored = run_data(database, run_id)
        assert stored['pause']['receipt_accepted'] is True
        assert stored['pause']['blocked_by'] == receipt['blocked_by']
        recovered = [item for item in stored['recovery_notices']
                     if item['event'] == 'run_recovered']
        assert recovered == [], run_id

    # 人工叫停：迟到稿只保存为待处理，不签发回执、不自动续跑。
    _paused_release_run(database, 'run-stop', pause={
        'kind': 'user_stop', 'message': '用户叫停', 'task_id': 'rel1', 'at': 1})
    draft = run_data(database, 'run-stop')['draft']
    held = runs.submit('run-stop', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': changed_design(draft, value='叫停期间稿'), 'self_checked': True,
                   'resolutions': {'1': '已把旧动作改成叫停期间稿'}}})
    assert held['held'] is True and held['received'] is False
    assert held['reason_code'] == 'USER_STOPPED' and held['recovery_state']['run_resumed'] is False
    engine.dispose()


def test_advance_eligibility_respects_original_scope_and_receipt_does_not_claim_next_scene():
    """只授权写第三场时，第三场收稿只收稿不自动领取第四场；明确恢复全流程后才允许继续。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    data['tasks'].extend([
        {'id': 'rel2', 'phase': 'release', 'name': '第四场', 'outputs': ['design'],
         'scope': None, 'agent': 'author-1', 'state': 'ready', 'order': 1},
        {'id': 'rel3', 'phase': 'release', 'name': '第五场', 'outputs': ['design'],
         'scope': None, 'agent': 'author-1', 'state': 'ready', 'order': 2}])
    data['resume_scope'] = {'scope': 'current_node', 'run_id': 'run-scene',
                            'task_id': 'rel1', 'downstream_started': False}
    add_run(database, 'run-scene', data)
    runs.claim('run-scene', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-scene')['draft']
    receipt = runs.submit('run-scene', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': changed_design(draft, value='第三场定稿'), 'self_checked': True,
                   'resolutions': {'1': '已把旧动作改成第三场定稿'}}})
    assert receipt['received'] is True and receipt['recovery_state']['next_task_claimed'] is False
    # 第三场收稿后第四、五场仍是待领取；没有越过“只恢复当前节点”的授权自动领取。
    stored = run_data(database, 'run-scene')
    assert stored['tasks'][1]['state'] == 'ready' and not stored['tasks'][1].get('claimed_at')
    assert stored['tasks'][2]['state'] == 'ready' and not stored['tasks'][2].get('claimed_at')
    assert receipt['recovery']['blocked_by'] == ['RELEASE_STOP']
    assert receipt['eligibility']['advance']['allowed'] is False
    assert receipt['eligibility']['advance']['reason_code'] == 'RELEASE_STOP'

    # 用户明确恢复全流程后解除限制；第四场须由调度者领取，领取是单独事实。
    resumed = runs.resume('run-scene', 'chat', {'scope': 'full'})
    assert resumed['resume_scope']['scope'] == 'full'
    assert 'release_stop' not in run_data(database, 'run-scene')
    assert runs.recover('run-scene', 'chat', {'task_id': 'rel2'})['eligibility']['advance'][
        'allowed'] is True
    claimed = runs.claim('run-scene', 'chat', {'task_id': 'rel2'})
    assert claimed['recovery_state']['next_task_claimed'] is True
    assert run_data(database, 'run-scene')['tasks'][1]['state'] == 'running'
    engine.dispose()


# ---------------------------------------------------------------- 有效候选与明确选择（P0-3）
def test_candidate_confirmation_version_mismatch_and_receipt_consumption():
    """多份候选须确认；确认可幂等复用，候选集变化、选稿不符或已收稿分开处理。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-cand', data)
    runs.claim('run-cand', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-cand')['draft']

    def result(value):
        return {'design': changed_design(draft, value=value), 'self_checked': True,
                'resolutions': {'1': '已把旧动作改成%s' % value}}

    first, second, third = result('候选甲'), result('候选乙'), result('候选丙')
    first_staged = runs.stage('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                   'result': first})
    second_staged = runs.stage('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                    'result': second})
    listing = runs.candidates('run-cand', 'chat', {'task_id': 'rel1'})
    assert listing['state'] == 'multiple' and len(listing['candidates']) == 2
    assert listing['content_policy']['stores_body'] is False
    first_code = next(item['candidate_code'] for item in listing['candidates']
                      if item['fingerprint'] == first_staged['staged']['fingerprint'])

    # 预检承认内容合法，但不代替作者确认；不写回执、不隔离。
    checked = runs.check('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                              'result': first})
    assert checked['valid'] is False and checked['needs_author_confirmation'] is True
    assert checked['state'] == 'multiple' and checked['reason_code'] == 'CANDIDATE_CONFIRMATION_REQUIRED'
    assert checked['candidate_set_version'] == listing['candidate_set_version']
    with pytest.raises(DramaError) as unconfirmed:
        runs.submit('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': first})
    assert unconfirmed.value.code == 'CANDIDATE_CONFIRMATION_REQUIRED'
    assert unconfirmed.value.extra['isolated'] is None
    assert unconfirmed.value.extra['needs_author_confirmation'] is True
    assert unconfirmed.value.extra['candidate_set_version'] == listing['candidate_set_version']
    current = runs.candidates('run-cand', 'chat', {'task_id': 'rel1'})
    assert current['state'] == 'multiple' and len(current['candidates']) == 2

    # 候选用旧版本确认被拒；同一选择重复确认仍有效，即使携带旧版本和旧序号。
    with pytest.raises(DramaError) as changed:
        runs.confirm_candidate('run-cand', 'chat', {
            'task_id': 'rel1', 'candidate_code': first_code,
            'candidate_set_version': 'stale-version'})
    assert changed.value.code == 'CANDIDATE_SET_CHANGED'
    chosen = runs.confirm_candidate('run-cand', 'chat', {
        'task_id': 'rel1', 'candidate_code': first_code,
        'candidate_set_version': current['candidate_set_version'],
        'expected_sequence': runs.snapshot('run-cand', 'chat')['sequence']})
    assert chosen['confirmed'] is True and chosen['reused'] is False
    assert chosen['selected_candidate_code'] == first_code
    assert chosen['selection_generation'] and chosen['candidate_set_version'] != current['candidate_set_version']
    repeated = runs.confirm_candidate('run-cand', 'chat', {
        'task_id': 'rel1', 'candidate_code': first_code,
        'candidate_set_version': current['candidate_set_version'],
        'expected_sequence': 0})
    assert repeated['confirmed'] is True and repeated['reused'] is True
    assert repeated['candidate_set_version'] == chosen['candidate_set_version']

    # 选稿后提交另一份：选稿不符，不算坏稿、不隔离、不改选择。
    with pytest.raises(DramaError) as mismatch:
        runs.submit('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': second})
    assert mismatch.value.code == 'CANDIDATE_SELECTION_MISMATCH'
    assert mismatch.value.extra['isolated'] is None
    still = runs.candidates('run-cand', 'chat', {'task_id': 'rel1'})
    assert still['state'] == 'selected' and still['selected_candidate_code'] == first_code
    assert 'candidate_selection' in run_data(database, 'run-cand')['tasks'][0]

    # 新候选进入后候选集变化：原确认失效，需重新确认，不能按旧选择收稿。
    third_staged = runs.stage('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                   'result': third})
    after_new = runs.candidates('run-cand', 'chat', {'task_id': 'rel1'})
    assert after_new['candidate_set_version'] != chosen['candidate_set_version']
    assert after_new['state'] == 'multiple'
    with pytest.raises(DramaError) as stale:
        runs.submit('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': first})
    assert stale.value.code == 'CANDIDATE_SET_CHANGED'
    third_code = next(item['candidate_code'] for item in after_new['candidates']
                      if item['fingerprint'] == third_staged['staged']['fingerprint'])
    reselected = runs.confirm_candidate('run-cand', 'chat', {
        'task_id': 'rel1', 'candidate_code': third_code,
        'candidate_set_version': after_new['candidate_set_version']})
    assert reselected['confirmed'] is True and reselected['reused'] is False
    assert reselected['set_changed'] is True
    history = run_data(database, 'run-cand')['tasks'][0]['candidate_selection_history']
    assert [item['candidate_code'] for item in history] == [first_code, third_code]
    receipt = runs.submit('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                               'result': third})
    assert receipt['receipt_id']
    assert receipt['selected_candidate_code'] == third_code
    assert receipt['selection_generation'] == reselected['selection_generation']
    stored = run_data(database, 'run-cand')['tasks'][0]
    assert 'candidate_selection' not in stored
    assert stored['candidate_selection_consumed']['candidate_code'] == third_code
    received = runs.candidates('run-cand', 'chat', {'task_id': 'rel1'})
    assert received['state'] == 'received' and received['receipt']['receipt_id'] == receipt['receipt_id']
    # 同稿重送只复用原回执；不同稿不能借用旧回执。
    duplicate = runs.submit('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                 'result': third})
    assert duplicate['receipt_id'] == receipt['receipt_id']
    with pytest.raises(DramaError) as different:
        runs.submit('run-cand', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': first})
    assert different.value.code == 'ALREADY_RECEIVED'
    engine.dispose()


def test_candidate_acknowledge_unavailable_and_exclusion_of_invalid_drafts():
    """不可读正文的确认只记录作者知情；确定性坏稿被排除，不进入有效候选。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-ack', data)
    runs.claim('run-ack', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-ack')['draft']

    def result(value):
        return {'design': changed_design(draft, value=value), 'self_checked': True,
                'resolutions': {'1': '已把旧动作改成%s' % value}}

    bad = runs.stage('run-ack', 'chat', {'task_id': 'rel1', 'agent': 'author-1', 'result': {}})
    assert bad['retryable'] is False and bad['isolated'] is not None
    runs.stage('run-ack', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                   'result': result('可读候选一')})
    runs.stage('run-ack', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                   'result': result('可读候选二')})
    listing = runs.candidates('run-ack', 'chat', {'task_id': 'rel1'})
    assert listing['state'] == 'multiple' and len(listing['candidates']) == 2
    assert len(listing['excluded']) >= 1
    assert all(item['selectable'] is True for item in listing['candidates'])
    code = listing['candidates'][0]['candidate_code']
    confirmed = runs.confirm_candidate('run-ack', 'chat', {
        'task_id': 'rel1', 'candidate_code': code,
        'candidate_set_version': listing['candidate_set_version'],
        'acknowledge_unavailable': True})
    assert confirmed['confirmed'] is True and confirmed['acknowledged_unavailable'] is True
    assert confirmed['next_action'] and '正文' in confirmed['next_action']
    stored = run_data(database, 'run-ack')['tasks'][0]
    selection = stored['candidate_selection']
    assert selection['acknowledged_unavailable'] is True
    assert selection['candidate_code'] == code
    assert stored['candidate_selection_history'][-1]['acknowledged_unavailable'] is True
    engine.dispose()


def test_candidate_exclusion_uses_fingerprint_relation_and_rechecks_uncertain_evidence():
    """同修订同校验版本的指纹关联才排除；修订或校验版本不同的旧退稿只提示重检、不判坏当前稿。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-evidence', data)
    runs.claim('run-evidence', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-evidence')['draft']

    def result(value):
        return {'design': changed_design(draft, value=value), 'self_checked': True,
                'resolutions': {'1': '已把旧动作改成%s' % value}}

    runs.stage('run-evidence', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                        'result': result('候选甲')})
    runs.stage('run-evidence', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                        'result': result('候选乙')})
    with database.transaction() as db:
        row = db.get(Entity, 'run-evidence')
        stored = deepcopy(row.data)
        task = stored['tasks'][0]
        revision = stored['adopted']['revision']
        check_version = runs._check_version(stored, {})
        first = task['staging'][0]
        stored['staging_isolation'] = [{
            'id': 'iso-1', 'at': 1, 'task_id': 'rel1', 'phase': 'release',
            'reason_code': 'validation_failed', 'reason': '字段校验失败：候选甲缺少必需字段',
            'first_error': '缺少必需字段', 'input_revision': revision,
            'check_version': check_version, 'author': 'author-1',
            'fingerprint': first['fingerprint'], 'retryable': False, 'superseded': False}]
        runs.database.change(row, stored)
    listing = runs.candidates('run-evidence', 'chat', {'task_id': 'rel1'})
    assert listing['state'] == 'single' and len(listing['candidates']) == 1
    assert listing['candidates'][0]['fingerprint'] == run_data(database, 'run-evidence')[
        'tasks'][0]['staging'][1]['fingerprint']
    assert listing['excluded_count'] == 1
    assert listing['excluded'][0]['reason_code'] == 'validation_failed'
    assert listing['excluded'][0]['fingerprint'] == first['fingerprint']
    assert listing['excluded'][0]['evidence_usable'] is True

    # 同一指纹、同一输入修订，但退稿发生在旧校验版本：不能直接排除，须重新预检并保留原候选。
    for run_id, field, value in (('run-old-rev', 'input_revision', revision - 1),
                                 ('run-old-check', 'check_version', 'old-check-version')):
        evidence_run = release_run_data(issues=[release_issue()])
        add_run(database, run_id, evidence_run)
        runs.claim(run_id, 'chat', {'task_id': 'rel1'})
        runs.stage(run_id, 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                    'result': result('待重检候选')})
        with database.transaction() as db:
            row = db.get(Entity, run_id)
            stored = deepcopy(row.data)
            task = stored['tasks'][0]
            entry = task['staging'][0]
            record = {'id': 'iso-' + run_id, 'at': 2, 'task_id': 'rel1', 'phase': 'release',
                      'reason_code': 'validation_failed', 'reason': '旧证据：字段校验失败',
                      'input_revision': stored['adopted']['revision'],
                      'check_version': runs._check_version(stored, {}),
                      'author': 'author-1', 'fingerprint': entry['fingerprint'],
                      'retryable': False, 'superseded': False}
            record[field] = value
            stored['staging_isolation'] = [record]
            runs.database.change(row, stored)
        uncertain = runs.candidates(run_id, 'chat', {'task_id': 'rel1'})
        assert uncertain['state'] == 'single' and len(uncertain['candidates']) == 1
        assert uncertain['candidates'][0]['needs_precheck'] is True
        assert '重新预检' in uncertain['candidates'][0]['precheck_reason']

    # 隔离记录未带任何指纹：无法关联到具体稿件，原文保留并标记需预检，不能因证据不足丢弃。
    unlinked_run = release_run_data(issues=[release_issue()])
    add_run(database, 'run-unlinked', unlinked_run)
    runs.claim('run-unlinked', 'chat', {'task_id': 'rel1'})
    runs.stage('run-unlinked', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                        'result': result('原文须保留')})
    with database.transaction() as db:
        row = db.get(Entity, 'run-unlinked')
        stored = deepcopy(row.data)
        task = stored['tasks'][0]
        task['staging'][0]['normalized_fingerprint'] = None
        stored['staging_isolation'] = [{
            'id': 'iso-unlinked', 'at': 3, 'task_id': 'rel1', 'phase': 'release',
            'reason_code': 'validation_failed', 'reason': '旧记录未留下指纹',
            'input_revision': stored['adopted']['revision'],
            'check_version': runs._check_version(stored, {}),
            'author': 'author-1', 'fingerprint': None, 'retryable': False, 'superseded': False}]
        runs.database.change(row, stored)
    unlinked = runs.candidates('run-unlinked', 'chat', {'task_id': 'rel1'})
    assert unlinked['state'] == 'single' and len(unlinked['candidates']) == 1
    assert unlinked['candidates'][0]['needs_precheck'] is True
    assert unlinked['candidates'][0]['fingerprint']
    engine.dispose()


def test_p1_failure_keeps_first_actionable_error_and_status_note_is_not_body():
    """工具退稿保留首个可修原因，聊天状态说明单独留档；状态说明不能当正文或被当成回执。"""
    engine, database = project_database()
    capture = CaptureDiagnostics()
    runs = director(database, project_lookup=True, diagnostics=capture)
    runs._advance = lambda db, row, data, phase: 'running'
    add_run(database, 'run-diag', release_run_data(issues=[release_issue()]))
    runs.claim('run-diag', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-diag')['draft']
    status_note = '正式提交已按定稿原样收下，7 处问题已退回，请修改后再交。'
    errors = [
        {'code': 'WORLD_SNAPSHOT_MISSING', 'field': 'world', 'message': '开工快照缺失',
         'reason': '开工快照缺失', 'fixable': False},
        {'code': 'SCENE_MISSING', 'field': 'resolutions[0]', 'message': '第1场缺少动作描述',
         'reason': '第1场缺少动作描述'},
        {'code': 'SCENE_EXTRA', 'field': 'resolutions[2]', 'message': '第3场多出未确认动作',
         'reason': '第3场多出未确认动作', 'fixable': False},
    ]
    failed = runs.fail('run-diag', 'chat', {
        'task_id': 'rel1', 'error': status_note, 'reason_kind': 'timeout',
        'error_code': 'validation_failed', 'errors': errors, 'status_note': status_note})
    pause = failed['pause']
    # 当前错误用首个可修项，不用排在前面的不可修项，更不用聊天状态说明覆盖。
    assert pause['message'] == '第1场缺少动作描述'
    assert pause['first_error']['field'] == 'resolutions[0]'
    assert pause['error_count'] == 3 and pause['fixable'] == ['resolutions[0]']
    assert pause['status_note'] == status_note
    assert pause['operator'] == 'chat'
    assert pause['dispatch_generation'] == 1 and pause['writer_generation'] == 0
    assert pause['resume_generation'] == 0 and pause['blocked_by'] == []
    stored = run_data(database, 'run-diag')
    task = stored['tasks'][0]
    assert task['error'] == '第1场缺少动作描述' and stored['error'] == '第1场缺少动作描述'
    failed_entry = stored['error_history'][-1]
    assert failed_entry['first_error']['field'] == 'resolutions[0]'
    assert failed_entry['fixable'] == ['resolutions[0]']
    assert failed_entry['error_count'] == 3 and failed_entry['status_note'] == status_note
    paused_event = [item for item in capture.of_kind('drama_dispatch.event')
                    if item.get('event') == 'pause'][-1]
    assert paused_event['first_error']['message'] == '第1场缺少动作描述'
    assert paused_event['status_note'] == status_note
    assert paused_event['recovery_trigger'] == 'failure'
    assert paused_event['operation'] == 'pause' and paused_event['entry'] == 'pause'
    assert paused_event['delivery_id']
    assert '第1场缺少动作描述' in json.dumps(stored['dispatch_log'], ensure_ascii=False)
    assert '本次正文原文' not in json.dumps(stored['dispatch_log'], ensure_ascii=False)

    # 补交正确正文后当前错误清空，但旧错误与状态说明仍留在历史里。
    receipt = runs.submit('run-diag', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': {'design': changed_design(draft, value='按退稿意见修正'), 'self_checked': True,
                   'resolutions': {'1': '已把旧动作改成按退稿意见修正'}}})
    assert receipt['received'] is True
    after = run_data(database, 'run-diag')
    assert after['tasks'][0].get('error') is None and after.get('error') is None
    resolved = [item for item in after['error_history'] if item.get('resolved_at')]
    assert resolved and resolved[-1]['first_error']['field'] == 'resolutions[0]'
    assert resolved[-1]['status_note'] == status_note

    # 工具交稿后的聊天摘要不能作为 result：预检/正式提交都按“不是正文”退回，不产生候选或回执。
    add_run(database, 'run-note', release_run_data(issues=[release_issue()]))
    runs.claim('run-note', 'chat', {'task_id': 'rel1'})
    with pytest.raises(DramaError) as stage_note:
        runs.stage('run-note', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                        'result': status_note})
    assert stage_note.value.code == 'STATUS_NOTE_NOT_BODY'
    assert stage_note.value.extra['status_note']
    with pytest.raises(DramaError) as submit_note:
        runs.submit('run-note', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': status_note})
    assert submit_note.value.code == 'STATUS_NOTE_NOT_BODY'
    note_run = run_data(database, 'run-note')
    assert not note_run['tasks'][0].get('receipt')
    assert not note_run['tasks'][0].get('staging')
    assert runs.candidates('run-note', 'chat', {'task_id': 'rel1'})['state'] == 'none'

    # 真实正文与状态说明分开：状态说明只进日志字段；同一交付的暂存与收稿归并到一条交付记录。
    note_draft = run_data(database, 'run-note')['draft']
    valid = {'design': changed_design(note_draft, value='状态说明之外的正文'),
             'self_checked': True, 'resolutions': {'1': '已把旧动作改成状态说明之外的正文'}}
    staged = runs.stage('run-note', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': valid,
        'status_note': status_note, 'delivery_id': 'dl-note-1'})
    assert staged['staged']['fingerprint'] and '正文' not in json.dumps(
        staged['staged'], ensure_ascii=False)
    accepted = runs.submit('run-note', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': valid,
        'status_note': status_note, 'delivery_id': 'dl-note-1'})
    assert accepted['receipt_id']
    final = run_data(database, 'run-note')
    ledger = final['delivery_log']['dl-note-1']
    assert ledger['delivery_id'] == 'dl-note-1'
    assert [item['event'] for item in ledger['events']] == ['stage', 'submit']
    assert len([item for item in final['dispatch_log']
                if item.get('delivery_id') == 'dl-note-1']) == 2
    assert ledger['first_seen_at'] and ledger['last_result'] == 'accepted'
    assert '状态说明之外的正文' not in json.dumps(final['dispatch_log'], ensure_ascii=False)
    assert '状态说明之外的正文' not in json.dumps(final['delivery_log'], ensure_ascii=False)
    engine.dispose()


# ---------------------------------------------------------------- 改派身份与待确认（P0-2）
def _reassign_ready_run(database, run_id):
    runs_data = release_run_data(issues=[release_issue()])
    runs_data['agents']['review'] = 'reviewer-1'
    add_run(database, run_id, runs_data)
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    runs.claim(run_id, 'chat', {'task_id': 'rel1'})
    return runs


def test_reassign_pending_alias_keeps_old_draft_and_wrong_target_does_not_invalidate():
    """展示名改派只进入待确认；错目标与审核员目标不改旧稿，旧作者收款后待确认失效。"""
    engine, database = project_database()
    runs = _reassign_ready_run(database, 'run-pending')
    draft = run_data(database, 'run-pending')['draft']
    old_result = {'design': changed_design(draft, value='旧作者稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成旧作者稿'}}
    runs.stage('run-pending', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                       'result': old_result})
    before = runs.candidates('run-pending', 'chat', {'task_id': 'rel1'})
    assert before['state'] == 'single'

    sequence = runs.snapshot('run-pending', 'chat')['sequence']
    pending_packet = runs.claim('run-pending', 'chat', {
        'task_id': 'rel1', 'reassign_to': '接手作者', 'reassign_display_name': '接手作者',
        'confirm_required': True, 'reason': '原会话删除', 'expected_sequence': sequence})
    assert pending_packet['pending'] is True
    pending = pending_packet['reassign_pending']
    assert pending['status'] == 'pending_target_confirm'
    assert pending_packet['dispatch_binding']['author'] == 'author-1'
    assert pending_packet['writer_change'] is None
    # 待确认期间旧稿、旧作者和旧绑定都保持有效，目标展示名不授予权限。
    still = runs.candidates('run-pending', 'chat', {'task_id': 'rel1'})
    assert still['state'] == 'single'
    assert still['candidate_set_version'] == before['candidate_set_version']
    with pytest.raises(DramaError) as target_early:
        runs.submit('run-pending', 'chat', {'task_id': 'rel1', 'agent': '接手作者',
                                            'result': old_result})
    assert target_early.value.code in ('SUBMITTER_NOT_AUTHORIZED', 'SCOPE_MISMATCH')
    # 审核员不能接手：错误目标不使待确认失效，旧稿仍有效。
    with pytest.raises(DramaError) as reviewer:
        runs.confirm_reassign('run-pending', 'reviewer-1', {
            'pending_id': pending['pending_id'], 'dispatcher': 'chat'})
    assert reviewer.value.code == 'SCOPE_MISMATCH'
    assert reviewer.value.extra['reason_code'] == 'TARGET_IS_REVIEWER'
    after_wrong = runs.candidates('run-pending', 'chat', {'task_id': 'rel1'})
    assert after_wrong['candidate_set_version'] == before['candidate_set_version']
    stored = run_data(database, 'run-pending')
    assert stored['tasks'][0]['agent'] == 'author-1'
    assert [item['status'] for item in stored['reassign_pending']] == ['pending_target_confirm']

    # 旧作者在确认前先交稿：正式收稿有效，待确认失效，迟到的确认不能再换人。
    receipt = runs.submit('run-pending', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                  'result': old_result})
    assert receipt['dispatch_binding']['author'] == 'author-1'
    stored = run_data(database, 'run-pending')
    assert stored['reassign_pending'][0]['status'] == 'superseded_by_receipt'
    with pytest.raises(DramaError) as late:
        runs.confirm_reassign('run-pending', 'author-2', {
            'pending_id': pending['pending_id'], 'dispatcher': 'chat'})
    assert late.value.code == 'CONFLICT'
    assert late.value.extra['reason_code'] == 'REASSIGN_PENDING_CLOSED'
    assert run_data(database, 'run-pending')['tasks'][0]['agent'] == 'author-1'
    engine.dispose()


def test_reassign_pending_real_target_rejects_wrong_confirmer_and_keeps_old_draft():
    """待确认目标已给出真实会话时，别的会话不能借待确认编号换人；旧作者与旧稿保持有效。"""
    engine, database = project_database()
    runs = _reassign_ready_run(database, 'run-pending-real')
    draft = run_data(database, 'run-pending-real')['draft']
    old_result = {'design': changed_design(draft, value='旧作者稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成旧作者稿'}}
    runs.stage('run-pending-real', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                            'result': old_result})
    before = runs.candidates('run-pending-real', 'chat', {'task_id': 'rel1'})
    pending_packet = runs.claim('run-pending-real', 'chat', {
        'task_id': 'rel1', 'reassign_to': 'author-2', 'confirm_required': True,
        'reason': '原会话待确认'})
    pending = pending_packet['reassign_pending']
    assert pending_packet['pending'] is True
    with pytest.raises(DramaError) as wrong:
        runs.confirm_reassign('run-pending-real', 'author-3', {
            'pending_id': pending['pending_id'], 'dispatcher': 'chat'})
    assert wrong.value.code == 'TARGET_NOT_VERIFIED'
    assert wrong.value.extra['reason_code'] == 'TARGET_NOT_VERIFIED'
    stored = run_data(database, 'run-pending-real')
    assert stored['tasks'][0]['agent'] == 'author-1'
    assert stored['reassign_pending'][0]['status'] == 'pending_target_confirm'
    assert runs.candidates('run-pending-real', 'chat', {
        'task_id': 'rel1'})['candidate_set_version'] == before['candidate_set_version']
    # 目标本人确认后才换人、登记成员并失效旧稿。
    confirmed = runs.confirm_reassign('run-pending-real', 'author-2', {
        'pending_id': pending['pending_id'], 'dispatcher': 'chat',
        'target_resolution': {'agent_id': 'author-2', 'verified': True}})
    assert confirmed['reassign_confirmed'] is True
    assert confirmed['dispatch_binding']['author'] == 'author-2'
    assert confirmed['member_registration']['agent'] == 'author-2'
    assert confirmed['writer_change']['to'] == 'author-2'
    stored = run_data(database, 'run-pending-real')
    assert stored['tasks'][0]['agent'] == 'author-2'
    assert stored['reassign_pending'][0]['status'] == 'confirmed'
    engine.dispose()


def test_reassign_target_confirmation_registers_member_and_blocks_old_author():
    """目标本人确认后才换作者、登记成员、失效旧稿；旧作者不能再按最新绑定提交。"""
    engine, database = project_database()
    runs = _reassign_ready_run(database, 'run-confirm')
    draft = run_data(database, 'run-confirm')['draft']
    old_result = {'design': changed_design(draft, value='旧稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成旧稿'}}
    runs.stage('run-confirm', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                       'result': old_result})
    old_binding = runs.recover('run-confirm', 'chat', {'task_id': 'rel1'})['dispatch_binding']
    pending = runs.claim('run-confirm', 'chat', {
        'task_id': 'rel1', 'reassign_to': '接手作者', 'reassign_display_name': '接手作者',
        'confirm_required': True, 'reason': '原会话删除',
        'expected_sequence': runs.snapshot('run-confirm', 'chat')['sequence']})
    pending_id = pending['reassign_pending']['pending_id']

    confirmed = runs.confirm_reassign('run-confirm', 'author-2', {
        'pending_id': pending_id, 'dispatcher': 'chat'})
    assert confirmed['reassign_confirmed'] is True
    assert confirmed['dispatch_binding']['author'] == 'author-2'
    assert confirmed['dispatch_binding']['dispatcher'] == 'chat'
    assert confirmed['dispatch_binding']['writer_generation'] == 1
    assert confirmed['writer_change']['from'] == 'author-1'
    assert confirmed['writer_change']['to'] == 'author-2'
    assert confirmed['target']['verified'] is True
    assert confirmed['target']['resolution_source'] == 'target_confirmation'
    assert confirmed['member_registration']['agent'] == 'author-2'
    assert confirmed['member_registration']['added'] is True
    stored = run_data(database, 'run-confirm')
    assert stored['tasks'][0]['agent'] == 'author-2'
    assert stored['tasks'][0]['original_agent'] == 'author-1'
    assert stored['reassign_pending'][0]['status'] == 'confirmed'
    assert all(item.get('superseded') for item in stored['tasks'][0]['staging'])
    assert any(item.get('agent') == 'author-2' for item in stored['members'])
    # 旧稿保留但已不作为当前候选；旧作者不能再按最新绑定交稿。
    after = runs.candidates('run-confirm', 'author-2', {'task_id': 'rel1', 'agent': 'author-2',
                                                         'dispatcher': 'chat'})
    assert after['state'] == 'none'
    with pytest.raises(DramaError) as old_author:
        runs.submit('run-confirm', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                            'dispatch_binding': old_binding,
                                            'result': old_result})
    assert old_author.value.code == 'SCOPE_MISMATCH'
    assert old_author.value.extra['reason_code'] == 'AUTHOR_MISMATCH'
    # 重复确认同一个待确认记录不能再改派；新作者按最新绑定交稿成功。
    with pytest.raises(DramaError) as again:
        runs.confirm_reassign('run-confirm', 'author-2', {'pending_id': pending_id,
                                                           'dispatcher': 'chat'})
    assert again.value.code == 'CONFLICT'
    new_result = {'design': changed_design(draft, value='新作者稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成新作者稿'}}
    receipt = runs.submit('run-confirm', 'author-2', {
        'task_id': 'rel1', 'agent': 'author-2', 'dispatcher': 'chat',
        'dispatch_binding': confirmed['dispatch_binding'], 'result': new_result})
    assert receipt['dispatch_binding']['author'] == 'author-2'
    assert receipt['writer_changes'][0]['to'] == 'author-2'
    engine.dispose()


def test_alias_target_is_not_granted_and_reconnect_same_identity_does_not_reassign():
    """别名不能直接换人赋权；真实会话确认后才登记成员；同一身份重连不重复改派。"""
    engine, database = project_database()
    runs = _reassign_ready_run(database, 'run-alias')
    draft = run_data(database, 'run-alias')['draft']
    alias = 'ep3-driver/prepare-2nd'
    actual = '9a832d07-actual-session'
    old_result = {'design': changed_design(draft, value='旧作者稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成旧作者稿'}}
    runs.stage('run-alias', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                     'result': old_result})
    before = runs.candidates('run-alias', 'chat', {'task_id': 'rel1'})
    old_binding = before['dispatch_binding']

    with pytest.raises(DramaError) as direct:
        runs.claim('run-alias', 'chat', {
            'task_id': 'rel1', 'reassign_to': alias, 'reason': '按名称改派',
            'expected_sequence': runs.snapshot('run-alias', 'chat')['sequence']})
    assert direct.value.code == 'CONFLICT'
    assert direct.value.extra['reason_code'] == 'TARGET_NOT_VERIFIED'
    stored = run_data(database, 'run-alias')
    assert stored['tasks'][0]['agent'] == 'author-1'
    assert runs.candidates('run-alias', 'chat', {'task_id': 'rel1'})[
        'candidate_set_version'] == before['candidate_set_version']

    pending_packet = runs.claim('run-alias', 'chat', {
        'task_id': 'rel1', 'reassign_to': alias, 'reassign_display_name': alias,
        'confirm_required': True, 'reason': '原执行名不是真实会话',
        'expected_sequence': runs.snapshot('run-alias', 'chat')['sequence']})
    pending = pending_packet['reassign_pending']
    # 待确认期间旧稿有效，别名和实际会话都没有获得提交权限。
    assert runs.candidates('run-alias', 'chat', {'task_id': 'rel1'})['state'] == 'single'
    for caller in (alias, actual):
        with pytest.raises(DramaError) as early:
            runs.submit('run-alias', caller, {'task_id': 'rel1', 'agent': caller,
                                              'result': old_result})
        assert early.value.code == 'SUBMITTER_NOT_AUTHORIZED'

    confirmed = runs.confirm_reassign('run-alias', actual, {
        'pending_id': pending['pending_id'], 'dispatcher': 'chat',
        'expected_sequence': runs.snapshot('run-alias', 'chat')['sequence']})
    assert confirmed['reassign_confirmed'] is True
    assert confirmed['dispatch_binding']['author'] == actual
    assert confirmed['member_registration']['agent'] == actual
    assert confirmed['member_registration']['added'] is True
    assert confirmed['writer_change']['from'] == 'author-1'
    assert confirmed['writer_change']['to'] == actual
    stored = run_data(database, 'run-alias')
    member_ids = [item.get('agent') for item in stored['members']]
    assert actual in member_ids and alias not in member_ids
    assert actual in runs._registered_identities(stored)
    assert alias not in runs._registered_identities(stored)
    assert stored['tasks'][0]['agent'] == actual
    assert stored['tasks'][0]['claim_agent'] == actual

    # 同一真实身份重连后再次“改派给自己”：不新增作者代次、不重复登记成员，只恢复领取。
    generations = len(stored['tasks'][0]['writer_changes'])
    members_before = len(stored['members'])
    reconnected = runs.claim('run-alias', 'chat', {
        'task_id': 'rel1', 'reassign_to': actual, 'reason': '同一身份重连',
        'target_resolution': {'agent_id': actual, 'verified': True},
        'expected_writer_generation': generations,
        'expected_sequence': runs.snapshot('run-alias', 'chat')['sequence']})
    assert reconnected['dispatch_binding']['author'] == actual
    assert 'member_registration' not in reconnected
    after_reconnect = run_data(database, 'run-alias')
    assert len(after_reconnect['tasks'][0]['writer_changes']) == generations
    assert len(after_reconnect['members']) == members_before

    # 别名仍不能提交；实际接手会话按最新绑定交稿成功。
    with pytest.raises(DramaError) as alias_after:
        runs.submit('run-alias', alias, {'task_id': 'rel1', 'agent': alias,
                                         'result': old_result})
    assert alias_after.value.code == 'SUBMITTER_NOT_AUTHORIZED'
    new_result = {'design': changed_design(draft, value='实际接手稿'), 'self_checked': True,
                  'resolutions': {'1': '已把旧动作改成实际接手稿'}}
    receipt = runs.submit('run-alias', actual, {
        'task_id': 'rel1', 'agent': actual, 'dispatcher': 'chat',
        'dispatch_binding': reconnected['dispatch_binding'], 'result': new_result})
    assert receipt['dispatch_binding']['author'] == actual
    engine.dispose()


def test_reassign_verified_target_reviewer_and_stale_writer_generation():
    """真实目标才可直接改派；审核员、未核实目标和旧作者代次都不得换人。"""
    engine, database = project_database()
    runs = _reassign_ready_run(database, 'run-reassign')
    sequence = runs.snapshot('run-reassign', 'chat')['sequence']

    with pytest.raises(DramaError) as reviewer:
        runs.claim('run-reassign', 'chat', {
            'task_id': 'rel1', 'reassign_to': 'reviewer-1', 'reason': '误选审核员',
            'target_resolution': {'agent_id': 'reviewer-1', 'verified': True},
            'expected_sequence': sequence})
    assert reviewer.value.code == 'SCOPE_MISMATCH'
    assert reviewer.value.extra['reason_code'] == 'TARGET_IS_REVIEWER'
    assert run_data(database, 'run-reassign')['tasks'][0]['agent'] == 'author-1'

    with pytest.raises(DramaError) as unverified:
        runs.claim('run-reassign', 'chat', {
            'task_id': 'rel1', 'reassign_to': 'author-2', 'reason': '未核实目标',
            'target_resolution': {'agent_id': 'author-2', 'verified': False},
            'expected_sequence': runs.snapshot('run-reassign', 'chat')['sequence']})
    assert unverified.value.code == 'CONFLICT'
    assert unverified.value.extra['reason_code'] == 'TARGET_NOT_VERIFIED'
    assert run_data(database, 'run-reassign')['tasks'][0]['agent'] == 'author-1'

    with pytest.raises(DramaError) as wrong_resolution:
        runs.claim('run-reassign', 'chat', {
            'task_id': 'rel1', 'reassign_to': 'author-2', 'reason': '解析不一致',
            'target_resolution': {'agent_id': 'author-3', 'verified': True},
            'expected_sequence': runs.snapshot('run-reassign', 'chat')['sequence']})
    assert wrong_resolution.value.code == 'CONFLICT'
    assert wrong_resolution.value.extra['reason_code'] == 'TARGET_NOT_VERIFIED'

    with pytest.raises(DramaError) as stale_writer:
        runs.claim('run-reassign', 'chat', {
            'task_id': 'rel1', 'reassign_to': 'author-2', 'reason': '旧作者代次',
            'target_resolution': {'agent_id': 'author-2', 'verified': True},
            'expected_writer_generation': 5,
            'expected_sequence': runs.snapshot('run-reassign', 'chat')['sequence']})
    assert stale_writer.value.code == 'VERSION_CONFLICT'
    assert stale_writer.value.extra['reason_code'] == 'WRITER_GENERATION_CHANGED'

    reassigned = runs.claim('run-reassign', 'chat', {
        'task_id': 'rel1', 'reassign_to': 'author-2', 'reason': '真实目标接手',
        'target_resolution': {'agent_id': 'author-2', 'verified': True},
        'expected_writer_generation': 0,
        'expected_sequence': runs.snapshot('run-reassign', 'chat')['sequence']})
    assert reassigned['dispatch_binding']['author'] == 'author-2'
    assert reassigned['writer_change']['to'] == 'author-2'
    assert reassigned['writer_change']['target_verified'] is True
    assert reassigned['target']['agent_id'] == 'author-2'
    assert any(item.get('agent') == 'author-2' for item in reassigned['members'])
    engine.dispose()


def test_watch_supersede_exit_and_supervisor_claim_limits():
    """同一派工代次只有一个监督；旧监督被取代或退出后不能继续领取，退出不改轮次状态。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    data = release_run_data(issues=[release_issue()])
    add_run(database, 'run-watch', data)
    first = runs.watch('run-watch', 'sup-1', {'dispatcher': 'chat', 'supervisor_id': 'sup-1',
                                               'state': 'watching'})
    generation = first['watch']['generation']
    assert first['watch']['active'] is True and generation == 1
    assert first['recovery_state']['supervisor_established'] is False

    superseded = runs.watch('run-watch', 'sup-2', {'dispatcher': 'chat', 'supervisor_id': 'sup-2',
                                                    'state': 'established'})
    assert superseded['watch']['supervisor_id'] == 'sup-2'
    assert superseded['watch']['superseded_previous'] == 'sup-1'
    assert superseded['watch']['generation'] == 2
    assert superseded['recovery_state']['supervisor_established'] is True
    # 被取代的监督不再有效：领取明确提示监督已失效。
    with pytest.raises(DramaError) as old_claim:
        runs.claim('run-watch', 'sup-1', {
            'task_id': 'rel1', 'dispatcher': 'chat', 'supervisor_id': 'sup-1',
            'supervisor_generation': generation})
    assert old_claim.value.code == 'VERSION_CONFLICT'
    assert old_claim.value.extra['reason_code'] == 'SUPERVISOR_SUPERSEDED'
    # 监督退出不改轮次状态，也不冒充满血复活；退出后旧代次不能领取。
    exited = runs.watch('run-watch', 'sup-2', {'dispatcher': 'chat', 'supervisor_id': 'sup-2',
                                               'state': 'exited',
                                               'supervisor_generation': 2})
    assert exited['watch']['active'] is False
    assert exited['status'] == 'running' and run_status(database, 'run-watch') == 'running'
    assert exited['recovery_state']['supervisor_established'] is False
    with pytest.raises(DramaError) as after_exit:
        runs.claim('run-watch', 'sup-2', {'task_id': 'rel1', 'dispatcher': 'chat',
                                          'supervisor_id': 'sup-2',
                                          'supervisor_generation': 2})
    assert after_exit.value.code == 'VERSION_CONFLICT'


def test_recovery_event_stream_first_frame_and_visibility_guard():
    """恢复通知走事件通道：先给快照和游标，非本轮可见会话不能建立订阅。"""
    engine, database = project_database()
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    add_run(database, 'run-sse', release_run_data(issues=[release_issue()]), status='paused')
    with pytest.raises(DramaError):
        runs._recovery_check('other-chat', {'run_id': 'run-sse'})
    assert runs._recovery_check('chat', {'run_id': 'run-sse'}) == {'ok': True}

    async def first_frame():
        stream = runs.recovery_events('chat', {'run_id': 'run-sse'})
        frame = await anext(stream)
        await stream.aclose()
        return frame

    frame = json.loads(asyncio.run(first_frame())[len('data: '):].strip())
    assert frame['event'] == 'recovery_snapshot'
    assert frame['cursor'] and frame['runs']
    assert frame['runs'][0]['run_id'] == 'run-sse'
    assert 'recovery_state' in frame['runs'][0] and 'recovery' in frame['runs'][0]
    engine.dispose()
    engine.dispose()
