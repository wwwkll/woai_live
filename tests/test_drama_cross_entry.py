"""管线跨入口联合验收（后端侧）：把平台真实响应结构交给插件判定，核对同一份契约。

每条用例写清三件事：谁产生响应（平台真实入口）、谁消费（插件工具/判定）、断言什么。
运行结束把本次捕获的响应结构写到 temp/drama-cross-entry-contract.json，
由 tests/test_drama_cross_entry_harness.mjs 原样喂给插件做联合验收；
字段名或语义一旦变化，联合用例会失败提示两边一起改，而不是各自猜。

覆盖的风险（编号对应 doc/后续规划/待执行问题清单/管线跨入口隐患评估.md）：
P0-1 叫停后迟到交稿、P0-2 首次暂存、P0-3 同任务异稿、P0-4 短编号通知归属、
P0-5 单节点恢复、P1-1 开工复用、P1-2 图片审核轮次归属、P1-3 回执指纹。

全部使用隔离 SQLite 与离线路由，不连生产库、不依赖固定端口、不提交真实任务。
"""
import json

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.mcp_api import DramaMcp, create_router
from backend.drama.pipeline import load_pipeline
from backend.drama.pipeline_images import image_review_owners
from backend.drama.pipeline_runs import (
    PAUSE_KINDS, RECOVER_SCOPE_ALIASES, RUN_KIND, USER_STOP_KINDS, DirectorRuns, digest)
from backend.drama.service import DramaError
from test_drama_images_review_ownership import start_review
from test_drama_production_pipeline import image_pipeline  # noqa: F401  复用离线生图夹具
from test_drama_run_recovery import (
    add_run, director, project_database, release_issue, release_run_data, review_task,
    review_run_data, run_data)

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / 'temp' / 'drama-cross-entry-contract.json'
CAPTURE = {'generated_by': 'tests/test_drama_cross_entry.py', 'cases': {}}

# 导演流程 ideas 阶段的合法交付：与 tests/test_drama_parallel_dispatch.py 同一份样例。
PLAN = {
    'schema': 'artistic_creation_plan.v1',
    'project': {'name': '跨入口试验', 'episode': 1, 'script_version': 1, 'scope': '整集'},
    'overall_conception': '初版',
    'creation_plans': [{'creation_id': 'AC-001',
                        'location': {'scene': '场01', 'start_anchor': '开始', 'end_anchor': '结束'},
                        'basis': '采用剧本', 'conception': '道具交接', 'decision': 'primary'}],
    'combinations': [], 'conflicts': [], 'unresolved_conditions': [],
}


@pytest.fixture(scope='module', autouse=True)
def write_contract_file():
    """本模块跑完后落盘本次捕获的平台响应；插件联合用例读同一份文件。"""
    yield
    CONTRACT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTRACT_PATH.write_text(json.dumps(CAPTURE, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
                             encoding='utf-8')


def memory_database():
    engine = create_engine('sqlite://', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    return engine, database


def pick(data, *keys):
    """只保留插件实际消费的字段，字段名与嵌套结构保持平台原样。"""
    if not isinstance(data, dict):
        return data
    return {key: data[key] for key in keys if key in data}


def runs_count(database):
    with database.transaction() as db:
        return len(database.list(db, RUN_KIND, 'project'))


@pytest.fixture
def director_harness():
    """离线路由夹具：真实开工、领取、叫停、暂存、预检、提交与快照都走平台入口。"""
    engine, database = memory_database()
    script = (ROOT / 'doc/实测结果/2026-11-14_蒲公英女孩_平台项目/01/剧本.md').read_text(
        encoding='utf-8')
    definition = load_pipeline().export()
    director_part = definition['director']
    stage_ids = [director_part[key] for key in ('ideas', 'analysis', 'design', 'review')]
    stage_ids += [director_part['artistic'][key] for key in ('explore', 'text')]
    relevant = {step['id']: step for step in definition['steps'] if step['id'] in stage_ids}
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '跨入口试验', 'format': '横屏'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='episode', parent='project')
        database.add(db, 'drama_source_document', {'title': '试验原文', 'revision': 1,
                                                   'body': '上一行\n采用原句\n后文'},
                     id='source', parent='project')
        database.add(db, 'drama_document', {'episode_id': 'episode', 'project_id': 'project',
                                            'type': 'script', 'draft': script, 'revision': 1,
                                            'adopted_source': {'document_id': 'source', 'revision': 1,
                                                               'start': 2, 'end': 2}},
                     id='adopted', parent='episode')
        for step in relevant.values():
            for title in step['rules']:
                body = ('## 1 全局说明\n\n### 1.6 基础正确性\n查事实。\n'
                        '### 2.1 场景\n核对剧本拍法。\n### 2.2 台词\n核对原句。'
                        if step['role'] == '审核' else f'# {title}\n执行本项。')
                existing = [row for row in database.list(db, 'drama_knowledge_item')
                            if row.data.get('title') == title]
                if not existing:
                    database.add(db, 'drama_knowledge_item',
                                 {'kind': 'rule', 'title': title, 'body': body})
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    common = {'project_id': 'project', 'episode_id': 'episode', 'script_document_id': 'adopted',
              'conversation': 'parallel-chat', 'request_id': 'first'}
    with TestClient(app) as client:
        started = client.post('/api/drama-mcp/director-run/start', json=common).json()['data']

        def post(path, payload):
            reply = client.post('/api/drama-mcp/' + path, json=payload).json()
            return reply

        def data(path, payload):
            reply = post(path, payload)
            assert reply.get('ok'), reply
            return reply['data']

        yield SimpleNamespace(database=database, definition=definition, client=client,
                              common=common, started=started, post=post, data=data)
    engine.dispose()


def claim_first_task(harness):
    task = harness.started['active'][0]
    packet = harness.data(f"director-run/{harness.started['run_id']}/claim",
                          {**harness.common, 'task_id': task['task_id']})
    return task['task_id'], packet['agent']


def platform_check(harness, run_id, payload):
    """按生产 HTTP 入口的检查口径取平台响应：插件调用 /check 时经过 MCP 检查器包装。

    只读、不写回执、不推进；返回结构与插件实际收到的一致（state、state_label、
    received_receipt、content_verdict、user_stopped 等由这一层补齐）。
    """
    service = SimpleNamespace(db=harness.database, config={})
    checker = DramaMcp(service)
    checker.definition = harness.definition
    checker.stage_reviews = SimpleNamespace(
        harness_reviews=DirectorRuns(SimpleNamespace(db=harness.database), harness.definition))
    return checker.check_director_submission(run_id, payload)


# ---------------------------------------------------------------- P0-1 叫停后迟到交稿

def test_late_submission_after_user_stop_is_saved_pending_not_received(director_harness):
    """平台产生 held/待处理响应；插件消费后不得显示已收稿、不得重试，轮次保持叫停不推进。"""
    harness = director_harness
    run_id = harness.started['run_id']
    task_id, agent = claim_first_task(harness)
    base = {**harness.common, 'task_id': task_id, 'agent': agent}
    before = runs_count(harness.database)

    stopped = harness.data(f'director-run/{run_id}/fail',
                           {**base, 'error': '用户叫停本轮', 'reason_kind': 'user_stop'})
    assert stopped['status'] == 'paused' and stopped['pause']['kind'] == 'user_stop'
    snapshot = harness.data(f'director-run/{run_id}/snapshot', harness.common)
    assert snapshot['status'] == 'paused'
    assert snapshot['pause']['kind'] == 'user_stop'

    # 预检照常通过，但明确告知叫停期间只保存为待处理内容。
    checked = platform_check(harness, run_id, {**base, 'result': PLAN})
    assert checked['valid'] is False and checked['received'] is False
    assert checked['user_stopped'] is True and checked['reason_code'] == 'USER_STOPPED'
    assert checked['state'] == 'manual_stop' and checked['code'] == 'WORKFLOW_STOPPED'

    submitted = harness.post(f'director-run/{run_id}/submit', {**base, 'result': PLAN})
    assert submitted.get('ok'), submitted
    held = submitted['data']
    # 平台契约：没收到正文的正式回执，也没有推进；只登记待处理。
    assert held['received'] is False and held['held'] is True
    assert held['saved_pending'] is True and held['state'] == 'held_user_stop'
    assert held['receipt'] is None and held['reused'] is False
    assert held['retryable'] is False and held['auto_retry_allowed'] is False
    assert held['reason_code'] == 'USER_STOPPED'
    assert held['pending']['status'] == 'pending_user_stop'
    assert held['pending']['fingerprint'] == digest(PLAN)
    assert '未收稿' in held['reason'] and '未触发连写' in held['reason']

    after = harness.data(f'director-run/{run_id}/snapshot', harness.common)
    assert after['status'] == 'paused' and after['pause']['kind'] == 'user_stop'
    assert after['receipts'] == []
    assert [item for item in after['timeline'] if item['task_id'] == task_id][0]['state'] != 'received'
    assert after['held_submissions'][0]['fingerprint'] == digest(PLAN)
    # 不推进、不发布、不连写：没有新轮次，也没有放行后的下游启动记录。
    assert runs_count(harness.database) == before
    assert after.get('serial') is None and after.get('release_stop') is None

    # 同一份稿重复投递只保留一条待处理，不堆积、不报失败。
    again = harness.post(f'director-run/{run_id}/submit', {**base, 'result': PLAN})['data']
    assert again['held'] is True and again['held_count'] == 1 and again['pending']['id'] == held['pending']['id']

    CAPTURE['cases']['late_submission'] = {
        'producer': '/director-run/{run}/submit（runs._submit 叫停分支）',
        'consumer': 'woai_submit_director_task（正式交稿收尾与回执展示）',
        'stop_snapshot': pick(snapshot, 'run_id', 'status', 'pause', 'user_stopped', 'receipts'),
        'check': checked,
        'submit': held,
        'after_stop': pick(after, 'run_id', 'status', 'pause', 'receipts', 'held_submissions',
                           'held_pending'),
    }


# ---------------------------------------------------------------- P0-2 首次暂存只是登记

def test_first_staging_is_registration_only_and_plugin_can_continue_to_receipt(director_harness):
    """平台首暂存返回 received=false / 不自动重传 / 无隔离；插件据此继续预检与正式提交。"""
    harness = director_harness
    run_id = harness.started['run_id']
    task_id, agent = claim_first_task(harness)
    base = {**harness.common, 'task_id': task_id, 'agent': agent}

    first = harness.data(f'director-run/{run_id}/stage', {**base, 'result': PLAN})
    assert first['received'] is False and first['reused'] is False
    assert first['staged']['fingerprint'] == digest(PLAN)
    assert first['isolated'] is None
    assert first['retryable'] is False and first['auto_retry_allowed'] is False
    assert first['needs_author_confirmation'] is False
    assert '等待正式提交' in first['note']
    # 暂存不签回执、不改任务状态，插件不能把首次登记当隔离。
    assert 'receipt' not in first
    assert run_data(harness.database, run_id)['tasks'][0]['state'] == 'running'

    duplicate = harness.data(f'director-run/{run_id}/stage', {**base, 'result': PLAN})
    assert duplicate['reused'] is True and duplicate['received'] is False
    assert duplicate['staged']['fingerprint'] == digest(PLAN)

    other_plan = json.loads(json.dumps(PLAN))
    other_plan['overall_conception'] = '另一版'
    conflict = harness.data(f'director-run/{run_id}/stage', {**base, 'result': other_plan})
    assert conflict['needs_author_confirmation'] is True
    assert len(conflict['candidates']) == 2
    assert conflict['isolated'] is None

    checked = platform_check(harness, run_id, {**base, 'result': PLAN})
    # 已有两份不同候选时，预检必须明确提示先确认采用哪一份，不能把其中一份当作已确定稿。
    assert checked['valid'] is False and checked['received'] is False
    assert checked['state'] == 'multiple' and checked['needs_author_confirmation'] is True
    assert checked['reason_code'] == 'CANDIDATE_CONFIRMATION_REQUIRED'
    listed = harness.data(f'director-run/{run_id}/candidates', {**base})
    chosen_code = next(item['candidate_code'] for item in listed['candidates']
                       if item['fingerprint'] == digest(PLAN))
    confirmed = harness.data(f'director-run/{run_id}/confirm_candidate', {
        **base, 'candidate_code': chosen_code,
        'candidate_set_version': listed['candidate_set_version']})
    assert confirmed['confirmed'] is True
    checked = platform_check(harness, run_id, {**base, 'result': PLAN})
    assert checked['valid'] is True and checked['received'] is False
    assert checked['state'] == 'prechecked' and checked['check_only'] is True

    submitted = harness.data(f'director-run/{run_id}/submit', {**base, 'result': PLAN})
    assert submitted['receipt_id'] and submitted['fingerprint'] == digest(PLAN)
    assert submitted['task_id'] == task_id and submitted['phase'] == 'ideas'

    # 已收稿后再交不同内容：平台给 superseded 隔离，插件不得把旧回执当本次成功。
    superseded = harness.data(f'director-run/{run_id}/stage', {**base, 'result': other_plan})
    assert superseded['received'] is False and superseded['already_received'] is True
    assert superseded['isolated']['reason_code'] == 'superseded'
    assert superseded['needs_author_confirmation'] is True
    assert superseded['same_content'] is False

    CAPTURE['cases']['staging'] = {
        'producer': '/director-run/{run}/stage（runs.stage 暂存登记）',
        'consumer': 'woai_submit_director_task（stagedView 暂存判定）',
        'first': first,
        'duplicate': duplicate,
        'conflict': conflict,
        'check': checked,
        'receipt': submitted,
        'superseded': superseded,
    }


# ---------------------------------------------------------------- P0-3 同任务异稿

def test_received_task_same_content_reuses_receipt_and_different_content_is_rejected(director_harness):
    """平台对已收任务区分同稿/异稿；插件消费预检与提交错误时必须沿用/不得冒认回执。"""
    harness = director_harness
    run_id = harness.started['run_id']
    task_id, agent = claim_first_task(harness)
    base = {**harness.common, 'task_id': task_id, 'agent': agent}

    receipt = harness.data(f'director-run/{run_id}/submit', {**base, 'result': PLAN})
    assert receipt['receipt_id'] and receipt['fingerprint'] == digest(PLAN)

    same = platform_check(harness, run_id, {**base, 'result': PLAN})
    assert same['valid'] is True and same['received'] is True and same['same_content'] is True
    assert same['state'] == 'received' and same['checked_now'] is True
    assert same['receipt']['receipt_id'] == receipt['receipt_id']
    assert same['content_verdict']['submitted_fingerprint'] == digest(PLAN)
    assert same['content_verdict']['received_fingerprint'] == digest(PLAN)

    different_plan = json.loads(json.dumps(PLAN))
    different_plan['overall_conception'] = '完全不同的稿'
    different = platform_check(harness, run_id, {**base, 'result': different_plan})
    assert different['valid'] is False and different['received'] is False
    assert different['already_received'] is True and different['stale_receipt'] is True
    assert different['reason_code'] == 'CONTENT_MISMATCH'
    assert different['same_content'] is False
    assert different['content_verdict']['submitted_fingerprint'] == digest(different_plan)
    assert different['content_verdict']['received_fingerprint'] == digest(PLAN)
    assert different['received_receipt']['receipt_id'] == receipt['receipt_id']
    assert different['conflict']['code'] == 'ALREADY_RECEIVED'

    rejected = harness.post(f'director-run/{run_id}/submit', {**base, 'result': different_plan})
    assert rejected.get('isError') is True
    assert rejected['error']['code'] == 'ALREADY_RECEIVED'
    assert rejected['error']['receipt']['receipt_id'] == receipt['receipt_id']
    assert rejected['error']['same_content'] is False
    assert rejected['error']['content_match'] == 'different'
    assert rejected['error']['needs_author_confirmation'] is True
    assert rejected['error']['reason_code'] == 'superseded'

    stored = run_data(harness.database, run_id)
    assert stored['tasks'][0]['state'] == 'received'
    assert stored['tasks'][0]['receipt']['receipt_id'] == receipt['receipt_id']
    assert stored['tasks'][0]['fingerprint'] == digest(PLAN)

    CAPTURE['cases']['mismatch'] = {
        'producer': '/director-run/{run}/check|submit（同稿核对）',
        'consumer': 'woai_submit_director_task（contentVerdict / checkedView）',
        'receipt': receipt,
        'check_same': same,
        'check_different': different,
        'submit_different_error': rejected,
    }


# ---------------------------------------------------------------- P0-4 短编号通知归属

def test_run_and_task_short_codes_resolve_to_one_internal_run_before_notifying():
    """平台把轮次长号、轮次短码、任务短码都解析到同一内部轮次后只唤醒该轮次订阅者。"""
    engine, database = project_database()
    try:
        runs = director(database, project_lookup=True)
        runs._advance = lambda db, row, data, phase: 'running'
        data = release_run_data(issues=[])
        base_task = data['tasks'][0]
        tasks = []
        for order, task_id in enumerate(('n1', 'n2', 'n3')):
            task = json.loads(json.dumps(base_task))
            task.update(id=task_id, order=order, state='running')
            task['claimed_at'] = 1
            tasks.append(task)
        data['tasks'] = tasks
        add_run(database, 'run-notify', data)
        decoy = release_run_data(issues=[])
        decoy['tasks'][0].update(id='d1', state='running', claimed_at=1)
        add_run(database, 'run-decoy', decoy)
        with database.transaction() as db:
            row = db.get(Entity, 'run-notify')
            run_code = runs._run_code(db, row)
            task_codes = {task['id']: runs._task_code(db, row, task) for task in tasks}
        assert run_code and all(task_codes.values())

        class FakeLoop:
            def __init__(self):
                self.calls = 0

            def is_closed(self):
                return False

            def call_soon_threadsafe(self, callback):
                self.calls += 1
                callback()

        target_loop, decoy_loop = FakeLoop(), FakeLoop()
        target_wake, decoy_wake = threading.Event(), threading.Event()
        runs.subscribers['run-notify'].add((target_loop, target_wake))
        runs.subscribers['run-decoy'].add((decoy_loop, decoy_wake))

        # 三种写法都能定位同一内部轮次；唤醒只用解析后的内部编号。
        assert runs._event_key('run-notify', 'chat') == 'run-notify'
        assert runs._event_key(run_code, 'chat') == 'run-notify'
        assert runs._event_key(task_codes['n1'], 'chat') == 'run-notify'
        runs._notify(task_codes['n2'])
        assert not target_wake.is_set() and not decoy_wake.is_set()

        submissions = [
            runs.submit('run-notify', 'chat',
                        {'task_id': 'n1', 'agent': 'author-1', 'result': {}}),
            runs.submit(run_code, 'chat',
                        {'task_id': 'n2', 'agent': 'author-1', 'result': {}}),
            runs.submit(task_codes['n3'], 'chat',
                        {'task_id': task_codes['n3'], 'agent': 'author-1', 'result': {}}),
        ]
        assert all(item['receipt_id'] for item in submissions)
        assert target_wake.is_set() and target_loop.calls >= 3
        assert not decoy_wake.is_set() and decoy_loop.calls == 0
        assert len({item['task_id'] for item in submissions}) == 3

        CAPTURE['cases']['notifications'] = {
            'producer': 'DirectorRuns._locate_run / _event_key / _notify（短编号归属）',
            'consumer': '插件事件订阅按平台回传的内部轮次编号登记监督（不按用户输入登记）',
            'internal_run_id': 'run-notify',
            'run_code': run_code,
            'task_codes': task_codes,
            'resolved': {'long': runs._event_key('run-notify', 'chat'),
                         'run_code': runs._event_key(run_code, 'chat'),
                         'task_code': runs._event_key(task_codes['n1'], 'chat')},
            'target_wakes': target_loop.calls,
            'other_wakes': decoy_loop.calls,
            'wake_key': 'internal run id',
        }
    finally:
        engine.dispose()


# ---------------------------------------------------------------- P0-5 单节点恢复

def test_single_node_recovery_aliases_stop_downstream_and_keep_stop_marker():
    """三种“只恢复当前节点”写法等价：放行即停、不新建轮次、不自动续写；全流程恢复才解除。"""
    engine, database = project_database()
    try:
        aliases = list(RECOVER_SCOPE_ALIASES)
        app = FastAPI()
        app.include_router(create_router(SimpleNamespace(db=database, config={})))
        service = director(database, project_lookup=True)
        service._advance = lambda db, row, data, phase: 'running'
        captured = None
        for alias in aliases:
            run_id = 'run-scope-' + alias
            data = release_run_data(issues=[release_issue()])
            data['pause'] = {'kind': 'timeout', 'message': '等待超时', 'task_id': 'rel1', 'at': 1}
            data['release_stop'] = {'task_id': 'rel1', 'at': 1, 'requested_stop': True,
                                    'downstream_started': False}
            add_run(database, run_id, data, status='paused')
            before = runs_count(database)
            with TestClient(app) as client:
                reply = client.post(f'/api/drama-mcp/director-run/{run_id}/resume',
                                    json={'conversation': 'chat', alias: True}).json()
            assert reply.get('ok'), reply
            view = reply['data']
            assert view['status'] == 'running'
            assert view['resume_scope']['scope'] == 'current_node'
            assert view['resume_scope']['task_id'] == 'rel1'
            assert view['resume_scope']['downstream_started'] is False
            stored = run_data(database, run_id)
            assert stored['release_stop']['requested_stop'] is True
            assert stored['resume_scope']['scope'] == 'current_node'
            assert runs_count(database) == before      # 不新建轮次
            # 放行只记录未自动续写，不改连写目标、不开下一集。
            with service.lock, service.database.transaction() as db:
                row = db.get(Entity, run_id)
                service._maybe_continue_serial(db, row, row.data, 'released')
            skipped = run_data(database, run_id)['serial_skipped']
            assert skipped['resume_scope']['scope'] == 'current_node'
            assert '未自动续写' in skipped['reason']
            assert runs_count(database) == before
            if captured is None:
                captured = view
        # 明确恢复全流程：解除本次恢复的放行即停限制。
        data = release_run_data(issues=[release_issue()])
        data['pause'] = {'kind': 'timeout', 'message': '等待超时', 'task_id': 'rel1', 'at': 1}
        data['resume_scope'] = {'scope': 'current_node', 'run_id': 'run-scope-full',
                                'task_id': 'rel1', 'downstream_started': False}
        data['release_stop'] = {'task_id': 'rel1', 'at': 1, 'requested_stop': True,
                                'downstream_started': False}
        add_run(database, 'run-scope-full', data, status='paused')
        with TestClient(app) as client:
            reply = client.post('/api/drama-mcp/director-run/run-scope-full/resume',
                                json={'conversation': 'chat'}).json()
        assert reply.get('ok'), reply
        full = reply['data']
        assert full['resume_scope']['scope'] == 'full'
        assert 'release_stop' not in run_data(database, 'run-scope-full')

        CAPTURE['cases']['recovery_scope'] = {
            'producer': '/director-run/{run}/resume（runs.resume + _resume_scope_record）',
            'consumer': 'woai_run_director_workflow（恢复请求带 only_current，后续交稿带放行即停）',
            'aliases': aliases,
            'current_node': pick(captured, 'run_id', 'status', 'resume_scope', 'release_stop',
                                 'pause'),
            'full': pick(full, 'run_id', 'status', 'resume_scope', 'release_stop', 'pause'),
            'serial_skipped': skipped,
        }
    finally:
        engine.dispose()


# ---------------------------------------------------------------- P1-1 开工复用

def test_start_after_input_revision_change_reports_differences_and_same_request_still_reuses(
        director_harness):
    """改导演稿/采用稿后重开：平台返回差异等待视图；同请求幂等仍复用原轮次。"""
    harness = director_harness
    common = {key: harness.common[key] for key in
              ('project_id', 'episode_id', 'script_document_id', 'conversation')}
    original = harness.data('director-run/start', {**common, 'request_id': 'first'})
    assert original['reused'] is True and original['run_id'] == harness.started['run_id']

    with harness.database.transaction() as db:
        document = db.get(Entity, 'adopted')
        harness.database.change(document, {**document.data, 'revision': 2})
    before = runs_count(harness.database)
    changed = harness.data('director-run/start', {**common, 'request_id': 'sig-2'})
    assert changed['status'] == 'waiting'
    assert changed['reused'] is False and changed['input_changed'] is True
    assert changed['reason_code'] == 'INPUT_VERSION_CHANGED'
    assert changed['existing_round']['run_id'] == harness.started['run_id']
    assert changed['continue']['action'] == 'resume'
    fields = {item['field']: item for item in changed['blockers']}
    assert fields['script_document_id']['previous_revision'] == 1
    assert fields['script_document_id']['current_revision'] == 2
    assert changed['missing'] and '版本已变化' in changed['missing'][0]
    assert runs_count(harness.database) == before      # 不静默新建轮次

    CAPTURE['cases']['start_reuse'] = {
        'producer': '/director-run/start（runs.start -> _reuse_run）',
        'consumer': 'woai_run_director_workflow（预览/开工展示 waiting 与 reused）',
        'idempotent': pick(original, 'run_id', 'status', 'reused', 'stage'),
        'changed': changed,
    }


# ---------------------------------------------------------------- P1-2 图片审核轮次归属

def test_image_review_ownership_picks_valid_round_and_reuses_it_across_driver(image_pipeline):
    """废弃轮不占图片归属：有效轮被选中、同图重开复用、换司机按业务对象仍能查到。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01', 'S02'])
    first, second = prepared['documents']['image_requests']
    pipe.complete_image(first, 'first')
    pipe.complete_image(second, 'second')
    generation = {'image_preparation_run_id': prepared['run_id']}
    initial = pipe.start('image_review', 'initial-batch', **generation)
    abandoned = pipe.call('write', action='abandon_run', project_id='p', run_id=initial['run_id'],
                          conversation='native-chat', reason='改走另一条路线')
    assert abandoned['status'] == 'abandoned'

    fresh = start_review(pipe, prepared, 'after-abandon', image_request_id=first)['data']
    assert fresh['run_id'] != initial['run_id'] and fresh['status'] == 'running'
    same = start_review(pipe, prepared, 'after-abandon-again', image_request_id=first)['data']
    assert same['run_id'] == fresh['run_id']

    with pipe.db.transaction() as db:
        owners = image_review_owners(db, 'p', 'e')
        other_driver = pipe.runs._image_review_owners(db, 'p', 'e', 'delivery-driver-2')
    assert owners[first].id == fresh['run_id']
    assert other_driver[first].id == fresh['run_id']       # 换司机仍按业务对象查得到同一轮
    assert owners[first].data['conversation'] == 'native-chat'
    assert second not in owners                             # 废弃轮里另一张图不占归属

    # 换司机直接发审仍被授权范围拒绝，也不会泄露轮次资料或另建轮次。
    refused = start_review(pipe, prepared, 'stranger-start', image_request_id=first,
                           conversation='delivery-driver-2')
    assert refused.get('ok') is not True
    with pipe.db.transaction() as db:
        rows = pipe.runs.database.list(db, 'drama_pipeline_run', 'p')
    reviews = [row for row in rows if row.data.get('production_stage') == 'image_review']
    assert len(reviews) == 2        # 只有废弃轮和当前有效轮，拒绝不新建
    assert [row.id for row in reviews if row.status == 'running'] == [fresh['run_id']]

    CAPTURE['cases']['image_review'] = {
        'producer': '/director-run/start stage=image_review（pipeline_images.image_review_owners）',
        'consumer': 'woai_run_director_workflow（按平台返回的有效审核轮次继续，不自行另起）',
        'abandoned_run': initial['run_id'],
        'valid_round': pick(fresh, 'run_id', 'status', 'production_stage', 'stage'),
        'reused_round': pick(same, 'run_id', 'status', 'production_stage', 'stage'),
        'owner_run': owners[first].id,
        'owner_conversation': owners[first].data.get('conversation'),
        'owners': {request_id: row.id for request_id, row in owners.items()},
        'refused_error': refused.get('error', {}).get('code'),
    }


# ---------------------------------------------------------------- P1-3 回执指纹

def test_receipt_and_precheck_fingerprints_are_consistent_and_snapshot_readable(director_harness):
    """回执原始指纹 = 平台内容摘要；快照回执与预检结论用同一对指纹字段，插件可回读判同稿。"""
    harness = director_harness
    run_id = harness.started['run_id']
    task_id, agent = claim_first_task(harness)
    base = {**harness.common, 'task_id': task_id, 'agent': agent}
    receipt = harness.data(f'director-run/{run_id}/submit', {**base, 'result': PLAN})

    assert receipt['fingerprint'] == digest(PLAN)
    assert receipt['raw_fingerprint'] == digest(PLAN)
    assert receipt['normalized_fingerprint']
    snapshot = harness.data(f'director-run/{run_id}/snapshot', harness.common)
    stored_receipt = [item for item in snapshot['receipts']
                      if item['task_id'] == task_id][0]
    assert stored_receipt['fingerprint'] == receipt['fingerprint']
    assert stored_receipt['raw_fingerprint'] == receipt['raw_fingerprint']
    assert stored_receipt['normalized_fingerprint'] == receipt['normalized_fingerprint']

    same = platform_check(harness, run_id, {**base, 'result': PLAN})
    verdict = same['content_verdict']
    assert verdict['same_content'] is True and verdict['content_match'] == 'same'
    assert verdict['submitted_fingerprint'] == verdict['received_fingerprint'] == digest(PLAN)
    assert verdict['raw_fingerprint'] == receipt['raw_fingerprint']
    assert verdict['normalized_fingerprint'] == receipt['normalized_fingerprint']

    different_plan = json.loads(json.dumps(PLAN))
    different_plan['overall_conception'] = '换一版'
    different = platform_check(harness, run_id, {**base, 'result': different_plan})
    assert different['content_verdict']['submitted_fingerprint'] == digest(different_plan)
    assert different['content_verdict']['received_fingerprint'] == digest(PLAN)
    assert different['content_verdict']['submitted_fingerprint'] != \
        different['content_verdict']['received_fingerprint']

    # 历史回执缺内容指纹时，平台仍返回同稿判定（插件可按预检结论回退）。
    legacy = {key: value for key, value in stored_receipt.items()
              if key not in ('fingerprint', 'raw_fingerprint', 'normalized_fingerprint')}
    assert legacy['receipt_id'] == receipt['receipt_id']

    CAPTURE['backend'] = {
        'digest_algorithm': 'sha256(json.dumps(sort_keys=True, ensure_ascii=False, '
                            'separators=(",", ":")))',
        'sample_result': PLAN,
        'sample_fingerprint': digest(PLAN),
        'recover_scope_aliases': list(RECOVER_SCOPE_ALIASES),
        'user_stop_kinds': list(USER_STOP_KINDS),
        'pause_kinds': sorted(PAUSE_KINDS),
    }
    CAPTURE['cases']['receipt_fingerprint'] = {
        'producer': '/director-run/{run}/submit + snapshot（回执指纹与快照回执）',
        'consumer': 'woai_submit_director_task（平台原始指纹回读 / 预检结论回退）',
        'receipt': receipt,
        'snapshot_receipt': stored_receipt,
        'legacy_receipt': legacy,
        'check_same': same,
        'submitted_fingerprint': digest(PLAN),
        'received_fingerprint': digest(PLAN),
    }
