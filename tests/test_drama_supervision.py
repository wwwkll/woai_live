"""监督持续性与等待诊断联合验收（平台侧）：把真实响应结构交给插件判定。

对应任务 task-56，依据：
- doc/后续规划/待执行问题清单/分集负责人空等与后台监督退出评估.md
- doc/后续规划/待执行问题清单/分集负责人空等与后台监督技术方案.md

每条用例写清三件事：谁产生响应（平台真实入口/隔离服务）、谁消费（插件或平台恢复通道）、
断言什么。运行结束把本次捕获的响应结构写到 temp/drama-supervision-contract.json，
由 tests/test_drama_supervision_harness.mjs 原样喂给插件做联合验收。

覆盖任务六类场景：
1. 负责人正常结束（宿主释放监督）后监督可追踪退出、下一批按监督登记领取、只有一份正式回执、
   结束后的迟到交稿仍收；
2. 监督失效/宿主释放写不出退出记录时，平台以“活动监督 + 未完任务 + 代次/静默”识别等待宿主；
   人工叫停不自动解锁；旧监督迟到不重复派工；
3. 回执与监督分离：正文保留、不重写、不重复签发；独立审核与返修自检不受影响（全量既有用例回归）；
4. 通知可恢复与归属：无订阅者时待领保留、按游标追平不重复消费、接管后只投当前调度者、
   其他集/其他轮次零通知；
5. 等待决策与诊断：无作者/无监督给等待判定信息；平台不伪造宿主等待证据；责任人与下一步明确；
6. 后台结束但平台未完成/宿主重启：按真实责任人恢复，作业结束不等于业务完成。

全部使用隔离 SQLite 与离线路由，不连生产库、不重启服务、不提交真实任务、不调用外部模型。
真实 DSH 宿主未重启验证项单列在验收报告中，模拟宿主不能冒充真实验收。
"""
import asyncio
import json
import time
from copy import deepcopy
from pathlib import Path

import pytest

from backend.database import Entity
from backend.drama.pipeline_runs import (
    RECOVERY_CURSOR_BASE, SUPERVISOR_STALE_SECONDS, DirectorRuns)
from backend.drama.service import DramaError
from test_drama_run_recovery import (
    _paused_release_run, add_run, changed_design, director, post, project_database,
    reachable, recovery_http, release_issue, release_run_data, run_data, run_status, take_over)

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / 'temp' / 'drama-supervision-contract.json'
CAPTURE = {'generated_by': 'tests/test_drama_supervision.py', 'cases': {}}


@pytest.fixture(scope='module', autouse=True)
def write_contract_file():
    """本模块跑完后落盘本次捕获的平台响应；插件联合用例读同一份文件。"""
    yield
    CONTRACT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTRACT_PATH.write_text(json.dumps(CAPTURE, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
                             encoding='utf-8')


def runs_for(database):
    """隔离轮次服务：沿用现有恢复测试夹具，真实推进逻辑替换为保持运行以便分步核对。"""
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    return runs


def release_data(*, tasks_extra=None, episode_id='episode'):
    # 初始任务保持“就绪且未领取”，由 claim 真正建立平台受理；否则 claimed_at 缺失会把
    # “任务已运行”误当“平台已受理”，后续迟到收稿也因未领取被拒。
    data = release_run_data(issues=[release_issue()], claim=False, state='ready')
    data['request']['episode_id'] = episode_id
    if tasks_extra:
        data['tasks'].extend(tasks_extra)
    return data


def next_task(task_id='rel2', *, name='下一批稿'):
    return {'id': task_id, 'phase': 'release', 'name': name, 'outputs': ['design'],
            'scope': None, 'agent': 'author-1', 'state': 'ready', 'order': 1}


def establish(runs, run_id, *, conversation='sup-1', dispatcher='chat',
              supervisor_id='sup-1', state='established', **extra):
    return runs.watch(run_id, conversation, {
        'dispatcher': dispatcher, 'supervisor_id': supervisor_id, 'state': state, **extra})


def claim_task(runs, run_id, *, task_id='rel1', supervisor_id='sup-1', generation,
               dispatcher='chat', conversation='sup-1', **extra):
    return runs.claim(run_id, conversation, {
        'task_id': task_id, 'dispatcher': dispatcher, 'supervisor_id': supervisor_id,
        'supervisor_generation': generation, **extra})


def release_result(draft, value='监督退出后的迟到稿'):
    return {'design': changed_design(draft, value=value), 'self_checked': True,
            'resolutions': {'1': '已把旧动作改成' + value}}


def feed(runs, conversation, *, run_id=None, since=None):
    payload = {'run_id': run_id} if run_id else {}
    return runs._recovery_feed(conversation, payload, since, with_snapshot=True)


def _lifecycle(response):
    if isinstance(response.get('data'), dict):
        response = response['data']
    assert 'lifecycle' in response, response
    return response['lifecycle']


def _waiting(response):
    if isinstance(response.get('data'), dict):
        response = response['data']
    assert 'waiting' in response, response
    return response['waiting']


def _notice_ids(feed_result):
    return [item.get('notice_id') or item.get('cursor') for item in feed_result.get('events') or []]


def test_task56_lifecycle_layers_stay_separate_and_exited_supervisor_is_traceable():
    """六项事实分层：平台受理、监督建立、作者启动、正式收稿、下一任务领取、监督退出互不冒充。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-life', release_data())

    # 1) 第一次领取：平台受理已成立；监督尚未建立、作者尚未启动、未收稿、未领下一批、未退出。
    claimed = claim_task(runs, 'run-life', generation=0, conversation='chat',
                         supervisor_id=None)
    life = _lifecycle(claimed)
    assert life['platform_accepted']['known'] is True
    assert life['platform_accepted']['task_id'] == 'rel1'
    assert life['platform_accepted']['at']
    assert life['platform_accepted']['dispatcher'] == 'chat'
    assert life['supervisor_established']['known'] is False
    assert life['author_started']['known'] is False
    assert life['receipt_received']['known'] is False
    # 首个任务被受理不等于“下一批已领取”；下一批在收稿后的 rel2 上才会被记为已领取。
    assert life['next_task_claimed']['known'] is False
    assert life['supervisor_exited']['known'] is False
    CAPTURE['cases']['claim_before_supervision'] = {
        'lifecycle': life, 'waiting': _waiting(claimed),
        'recovery_state': claimed.get('recovery_state')}

    # 2) 登记监督：监督建立只代表监督存在，不冒充作者已启动或已收稿。
    watched = establish(runs, 'run-life', state='established')
    generation = watched['watch']['generation']
    assert generation >= 1
    life = _lifecycle(watched)
    assert life['platform_accepted']['known'] is True
    assert life['supervisor_established']['known'] is True
    assert life['supervisor_established']['supervisor_id'] == 'sup-1'
    assert life['supervisor_established']['generation'] == generation
    assert life['author_started']['known'] is False
    assert life['receipt_received']['known'] is False
    assert life['next_task_claimed']['known'] is False
    assert life['supervisor_exited']['known'] is False
    watching = _waiting(watched)
    assert watching['state'] == 'waiting_author'
    assert watching['supervisor_valid'] is True
    assert watching['responsible']['author'] == 'author-1'
    assert watching['host_wait_known'] is False

    # 3) 插件上报作者已启动：只有插件上报才算已知，平台不凭领取推断。
    started_at = int(time.time())
    started = establish(runs, 'run-life', state='established',
                        author_started=True, author_started_at=started_at,
                        author_session='author-1')
    life = _lifecycle(started)
    assert life['author_started']['known'] is True
    assert life['author_started']['at'] == started_at
    assert life['author_started']['session'] == 'author-1'
    assert life['author_started']['source'] == 'plugin_report'
    assert life['receipt_received']['known'] is False

    # 4) 正式收稿后：只新增“已收正式回执”，监督与上一批受理事实保持。
    draft = run_data(database, 'run-life')['draft']
    received = runs.submit('run-life', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': release_result(draft)})
    # 收件与监督分开：成功回执把“已收”放在 supervision，回执本身仍保留原字段。
    assert received['supervision']['received'] is True
    assert received['receipt_id'] and received['supervision']['receipt_preserved'] is True
    life = _lifecycle(received)
    assert life['platform_accepted']['known'] is True
    assert life['supervisor_established']['known'] is True
    assert life['author_started']['known'] is True
    assert life['receipt_received']['known'] is True
    assert life['receipt_received']['receipt_id'] == received['receipt_id']
    assert life['next_task_claimed']['known'] is False
    assert life['supervisor_exited']['known'] is False
    after_receipt = feed(runs, 'chat', run_id='run-life')
    assert len(after_receipt['snapshot']) == 1
    assert after_receipt['snapshot'][0]['lifecycle']['receipt_received']['known'] is True
    CAPTURE['cases']['after_receipt'] = {
        'lifecycle': life, 'waiting': _waiting(received),
        'tasks': [{'id': t['id'], 'state': t['state'],
                   'has_receipt': bool(t.get('receipt'))}
                  for t in run_data(database, 'run-life')['tasks']]}

    # 5) 监督正常退出：退出事实可追踪，不改轮次状态、不改任务/回执状态、不自动领取。
    last_sequence = watched['sequence']
    exited = establish(runs, 'run-life', state='exited', supervisor_id='sup-2',
                       supervisor_generation=generation + 1,
                       exit_reason='normal', last_confirmed_sequence=last_sequence)
    watch_exit = exited['watch']
    assert watch_exit['active'] is False
    assert watch_exit['state'] == 'exited'
    assert watch_exit['exit_reason'] == 'normal'
    assert watch_exit['exit_reason_label'] == '正常结束'
    assert watch_exit['interrupted'] is False
    assert watch_exit['last_confirmed_sequence'] == last_sequence
    assert exited['supervisor']['state'] == 'exited'
    assert exited['supervisor']['active'] is False
    assert exited['supervisor']['exit_reason'] == 'normal'
    assert exited['supervisor']['exited_at']
    life = _lifecycle(exited)
    assert life['supervisor_exited']['known'] is True
    assert life['supervisor_exited']['reason'] == 'normal'
    assert life['supervisor_exited']['reason_label'] == '正常结束'
    assert life['supervisor_exited']['interrupted'] is False
    assert life['supervisor_exited']['last_confirmed_sequence'] == last_sequence
    assert life['receipt_received']['known'] is True
    assert run_status(database, 'run-life') == 'running'
    stored = run_data(database, 'run-life')
    assert stored['tasks'][0]['state'] == 'received'
    assert 'receipt' in stored['tasks'][0]
    assert [item.get('state') for item in stored['tasks']].count('running') == 0
    waiting = _waiting(exited)
    assert waiting['supervisor_valid'] is False
    assert waiting['waiting_host'] is False
    CAPTURE['cases']['watch_exit'] = {
        'watch': watch_exit, 'supervisor': exited['supervisor'], 'lifecycle': life,
        'waiting': waiting, 'status': exited['status'],
        'recovery_state': exited['recovery_state']}
    engine.dispose()


def test_task56_next_batch_claimed_after_owner_release_with_single_formal_receipt():
    """负责人正常结束（owner_released）后监督可移交；下一批由新监督领取，全程只有一份正式回执。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-next', release_data(tasks_extra=[next_task()]))

    watched = establish(runs, 'run-next', state='watching')
    generation = watched['watch']['generation']
    snapshot_before_claim = runs.snapshot('run-next', 'chat')
    claimed = claim_task(runs, 'run-next', generation=generation)
    assert claimed['lifecycle']['platform_accepted']['known'] is True
    draft = run_data(database, 'run-next')['draft']
    first = runs.submit('run-next', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': release_result(draft, '第一批稿')})
    assert first['supervision']['received'] is True and first['receipt_id']
    first_receipt = first['receipt_id']
    snapshot_after_receipt = runs.snapshot('run-next', 'chat')

    # 负责人正常结束：宿主释放监督作业，平台登记退出原因与最后确认序号。
    exited = establish(runs, 'run-next', state='exited', supervisor_id='sup-1',
                       supervisor_generation=generation, exit_reason='owner_released',
                       last_confirmed_sequence=watched['sequence'])
    assert exited['watch']['active'] is False
    assert exited['watch']['exit_reason'] == 'owner_released'
    assert exited['watch']['exit_reason_label'] == '负责人释放'
    assert exited['watch']['interrupted'] is True
    waiting = _waiting(exited)
    # 平台据此识别“监督中断 + 未完任务（下一批未领）”，给出等待宿主的诊断，但不自动领取。
    assert waiting['state'] == 'waiting_host'
    assert waiting['waiting_host'] is True
    assert waiting['supervisor_valid'] is False
    assert waiting['task_id'] == 'rel2'
    assert waiting['reason_code'] in ('HOST_SESSION_NOT_READY', 'SUPERVISOR_INTERRUPTED')
    assert waiting['expected_reply_from']['role'] == 'host'
    assert waiting['next_action']
    assert '不自动领取' in waiting['next_action']
    assert run_status(database, 'run-next') == 'running'
    assert exited['recovery_state']['next_task_claimed'] is False

    snapshot_after_exit = runs.snapshot('run-next', 'chat')
    recover_after_exit = runs.recover('run-next', 'chat', {'dispatcher': 'chat', 'task_id': 'rel2'})
    # 移交：新监督重新登记（新代次）；旧监督的退出事实仍在历史里。
    reestablished = establish(runs, 'run-next', conversation='sup-2', supervisor_id='sup-2',
                              state='established')
    assert reestablished['watch']['active'] is True
    new_generation = reestablished['watch']['generation']
    assert new_generation > generation
    assert run_status(database, 'run-next') == 'running'
    snapshot_after_reestablish = runs.snapshot('run-next', 'chat')
    second = claim_task(runs, 'run-next', task_id='rel2', supervisor_id='sup-2',
                        generation=new_generation, conversation='sup-2',
                        expected_sequence=reestablished['sequence'])
    life = _lifecycle(second)
    assert life['next_task_claimed']['known'] is True
    assert life['next_task_claimed']['task_id'] == 'rel2'
    assert life['next_task_claimed']['by'] == 'sup-2'
    assert life['platform_accepted']['task_id'] == 'rel2'
    assert life['receipt_received']['receipt_id'] == first_receipt
    stored = run_data(database, 'run-next')
    completed = [item for item in stored['tasks'] if item.get('receipt')]
    assert len(completed) == 1 and completed[0]['id'] == 'rel1'
    assert stored['tasks'][1]['id'] == 'rel2' and stored['tasks'][1]['state'] == 'running'
    assert 'receipt' not in stored['tasks'][1]
    snapshot = runs._recovery_feed('chat', {'run_id': 'run-next'}, None, with_snapshot=True)
    assert snapshot['snapshot'][0]['lifecycle']['next_task_claimed']['known'] is True
    notices = [item for item in stored.get('recovery_notices') or []
               if item.get('event') == 'receipt_received']
    assert len(notices) <= 1
    recover_after_reclaim = runs.recover('run-next', 'sup-2', {'dispatcher': 'chat'})
    assert recover_after_reclaim['task_id'] == 'rel2'
    assert recover_after_reclaim['recovery']['last_receipt']['receipt_id'] == first_receipt
    snapshot_after_reclaim = runs.snapshot('run-next', 'chat')
    CAPTURE['cases']['next_batch'] = {
        'exited_lifecycle': exited['lifecycle'], 'exited_waiting': waiting,
        'reestablished_watch': reestablished['watch'],
        'reestablished_response': reestablished,
        'recover_after_exit': recover_after_exit,
        'recover_after_reclaim': recover_after_reclaim,
        'snapshot_before_claim': snapshot_before_claim,
        'snapshot_after_receipt': snapshot_after_receipt,
        'snapshot_after_exit': snapshot_after_exit,
        'snapshot_after_reestablish': snapshot_after_reestablish,
        'snapshot_after_reclaim': snapshot_after_reclaim,
        'claim_packet': second,
        'claim_lifecycle': life, 'claim_waiting': _waiting(second),
        'tasks': [{'id': t['id'], 'state': t['state'], 'has_receipt': bool(t.get('receipt'))}
                  for t in stored['tasks']]}
    engine.dispose()


def test_task56_stale_supervisor_detected_on_reconnect_as_waiting_host_without_auto_claim():
    """活动监督 + 未完任务 + 静默超时：恢复通道重连补记中断，给等待宿主诊断，不自动领取/收稿。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-stale', release_data(tasks_extra=[next_task()]))
    watched = establish(runs, 'run-stale', state='established')
    generation = watched['watch']['generation']
    claimed = claim_task(runs, 'run-stale', generation=generation)
    assert claimed['recovery_state']['next_task_claimed'] is False
    before = run_data(database, 'run-stale')
    old = int(time.time()) - SUPERVISOR_STALE_SECONDS - 180
    # 宿主释放后写不出退出记录：平台看到的仍是“活动监督”，但已超过静默时限。
    with runs.lock, database.transaction() as db:
        row = db.get(Entity, 'run-stale')
        data = deepcopy(row.data)
        data['dispatch_watch']['last_seen_at'] = old
        data['dispatch_watch']['at'] = old
        data['recovery_runtime']['at'] = old
        database.change(row, data)

    feed_result = feed(runs, 'chat', run_id='run-stale')
    assert feed_result['reset'] is True
    assert len(feed_result['snapshot']) == 1
    snapshot = feed_result['snapshot'][0]
    waiting = snapshot['waiting']
    assert waiting['state'] == 'waiting_host'
    assert waiting['waiting_host'] is True
    assert waiting['supervisor_valid'] is False
    assert waiting['reason_code'] in ('HOST_SESSION_NOT_READY', 'SUPERVISOR_INTERRUPTED')
    assert waiting['task_id'] == 'rel1'
    assert waiting['expected_reply_from']['role'] == 'host'
    assert waiting['responsible']['dispatcher'] == 'chat'
    assert waiting['responsible']['author'] == 'author-1'
    assert waiting['responsible']['host_sender'] is not None
    assert waiting['next_action'] and '不自动领取' in waiting['next_action']
    assert waiting['last_confirmed_sequence'] is not None
    assert waiting['host_wait_known'] is False
    assert waiting['source'] == 'platform'
    assert waiting['since']
    life = snapshot['lifecycle']
    assert life['supervisor_exited']['known'] is True
    assert life['supervisor_exited']['reason'] == 'unknown'
    assert life['supervisor_exited']['interrupted'] is True
    assert life['supervisor_exited']['reported_by'] == 'platform'
    assert str(life['supervisor_exited'].get('source', '')).startswith('detected:')
    assert life['supervisor_exited']['last_confirmed_sequence'] == waiting['last_confirmed_sequence']
    assert life['receipt_received']['known'] is False
    # 中断后没有新的下一批领取；rel2 仍就绪未领（下面核对存储与通知无新回执）。
    assert life['next_task_claimed']['known'] is False
    assert snapshot['supervisor']['state'] == 'exited'
    assert snapshot['supervisor']['interrupted'] is True

    # 事件通道补发监督中断通知；只补记事实，不产生回执、不改领取/任务状态。
    events = feed_result['events']
    assert events, '监督中断应写入可恢复通知'
    interrupted = [item for item in events if item.get('event') == 'supervisor_exit']
    assert interrupted, [item.get('event') for item in events]
    notice = interrupted[0]
    assert notice['run_id'] == 'run-stale'
    assert notice['audience']['agent_id'] == 'chat'
    assert notice['recipient'] == 'chat'
    assert notice['is_target'] is True
    assert notice['notice_id'] == notice['cursor']
    assert notice['dedupe_key']
    assert notice['lifecycle']['supervisor_exited']['known'] is True
    assert notice['waiting']['state'] == 'waiting_host'
    assert notice['supervisor']['state'] == 'exited'
    assert notice['delivery']['state'] != 'superseded'
    assert feed_result['pending_count'] >= 1
    stored = run_data(database, 'run-stale')
    assert run_status(database, 'run-stale') == 'running'
    assert stored['tasks'][0]['state'] == 'running'
    assert 'receipt' not in stored['tasks'][0]
    assert stored['tasks'][1]['state'] == 'ready' and 'claimed_at' not in stored['tasks'][1]
    assert len(stored.get('supervisor_exits') or []) == 1
    exit_record = stored['supervisor_exits'][0]
    assert exit_record['exit_reason'] == 'unknown'
    assert exit_record['interrupted'] is True
    assert exit_record['source'] == 'detected:reconnect'
    assert exit_record['last_confirmed_sequence'] == waiting['last_confirmed_sequence']
    # 再次连接不重复检测：同一退出事实、同一通知不重复生成。
    again = feed(runs, 'chat', run_id='run-stale')
    assert len(run_data(database, 'run-stale').get('supervisor_exits') or []) == 1
    assert [item.get('event') for item in again['events']].count('supervisor_exit') <= 1
    recover_view = runs.recover('run-stale', 'chat',
                                {'dispatcher': 'chat', 'author': 'author-1', 'task_id': 'rel1'})
    assert recover_view['waiting']['state'] == 'waiting_host'
    # 新监督重新登记后接管当前轮次；旧代次监督迟到尝试领取下一批会被平台以 409 拒绝。
    new_watch = runs.watch('run-stale', 'sup-2', {
        'dispatcher': 'chat', 'supervisor_id': 'sup-2', 'state': 'established'})
    new_generation = new_watch['watch']['generation']
    assert new_generation > 1
    old_claim_rejection = None
    try:
        runs.claim('run-stale', 'sup-1', {
            'task_id': 'rel2', 'dispatcher': 'chat', 'supervisor_id': 'sup-1',
            'supervisor_generation': generation})
    except DramaError as error:
        old_claim_rejection = {'status': error.status, 'code': error.code,
                               'message': error.message, 'extra': error.extra}
    assert old_claim_rejection and old_claim_rejection['code'] == 'VERSION_CONFLICT'
    assert old_claim_rejection['extra'].get('reason_code') == 'SUPERVISOR_SUPERSEDED'
    assert run_status(database, 'run-stale') == 'running'
    stored_after_watch = run_data(database, 'run-stale')
    assert stored_after_watch['tasks'][0]['state'] == 'running'
    assert stored_after_watch['tasks'][1]['state'] == 'ready'
    CAPTURE['cases']['stale_detected'] = {
        'snapshot': snapshot, 'event': notice, 'recover_view': recover_view,
        'director_snapshot': runs.snapshot('run-stale', 'chat'),
        'director_snapshot_after_watch': runs.snapshot('run-stale', 'chat'),
        'new_watch': new_watch, 'old_claim_rejection': old_claim_rejection,
        'events': [{'event': i.get('event'), 'notice_id': i.get('notice_id'),
                    'audience': i.get('audience'), 'delivery': i.get('delivery')}
                   for i in events],
        'supervisor_exits': stored['supervisor_exits']}
    engine.dispose()


def test_task56_takeover_keeps_current_supervisor_only_and_rejects_old_late_writer():
    """接管后只有当前调度者/当前监督可用；旧监督迟到领取、登记退出不生效，也不产生第二份回执。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-late', release_data())
    watched = establish(runs, 'run-late', state='established')
    old_generation = watched['watch']['generation']
    taken = take_over(runs, 'run-late', 'chat', 'sub-1')
    assert taken['dispatcher'] == 'sub-1' and taken['takeovers'] == 1
    after_takeover = run_data(database, 'run-late')
    assert after_takeover['dispatch_owner']['agent_id'] == 'sub-1'
    old_watch = after_takeover.get('dispatch_watch') or {}
    assert old_watch.get('active') is False or old_watch.get('state') == 'exited'

    # 旧调度者迟到领取/登记：不能推进。
    with pytest.raises(DramaError) as old_dispatcher_claim:
        runs.claim('run-late', 'chat', {
            'task_id': 'rel1', 'dispatcher': 'chat', 'supervisor_id': 'sup-1',
            'supervisor_generation': old_generation})
    assert old_dispatcher_claim.value.status == 409
    # 旧监督迟到领取：即使声明当前调度者，也因监督代次已失效被拒。
    with pytest.raises(DramaError) as old_claim:
        runs.claim('run-late', 'sup-1', {
            'task_id': 'rel1', 'dispatcher': 'sub-1', 'supervisor_id': 'sup-1',
            'supervisor_generation': old_generation})
    assert old_claim.value.code == 'VERSION_CONFLICT'
    assert old_claim.value.extra['reason_code'] == 'SUPERVISOR_SUPERSEDED'
    # 旧监督迟到登记退出：不能把当前监督或轮次状态改回去。
    with pytest.raises(DramaError) as old_exit:
        runs.watch('run-late', 'sup-1', {
            'dispatcher': 'sub-1', 'supervisor_id': 'sup-1',
            'supervisor_generation': old_generation, 'state': 'exited',
            'exit_reason': 'normal'})
    assert old_exit.value.code == 'VERSION_CONFLICT'
    assert old_exit.value.extra['reason_code'] == 'SUPERVISOR_SUPERSEDED'
    unchanged = run_data(database, 'run-late')
    assert unchanged['tasks'][0]['state'] == 'ready'
    assert 'receipt' not in unchanged['tasks'][0]
    assert unchanged['tasks'][0].get('claimed_at') is None

    # 新监督登记并领取：只有一次派工、只有一份正式回执。
    established = establish(runs, 'run-late', conversation='sup-2', supervisor_id='sup-2',
                            state='established', dispatcher='sub-1')
    new_generation = established['watch']['generation']
    assert new_generation > old_generation
    claimed = claim_task(runs, 'run-late', task_id='rel1', supervisor_id='sup-2',
                         generation=new_generation, dispatcher='sub-1', conversation='sup-2')
    assert claimed['lifecycle']['platform_accepted']['task_id'] == 'rel1'
    draft = run_data(database, 'run-late')['draft']
    with pytest.raises(DramaError) as retired_author:
        runs.submit('run-late', 'chat', {
            'task_id': 'rel1', 'agent': 'author-1', 'result': release_result(draft, '接管后稿')})
    assert retired_author.value.extra['reason_code'] == 'AUTHORIZATION_EXPIRED'
    first = runs.submit('run-late', 'chat', {
        'task_id': 'rel1', 'agent': claimed['agent'], 'result': release_result(draft, '接管后稿')})
    assert first['supervision']['received'] is True and first['receipt_id']
    stored = run_data(database, 'run-late')
    assert [item['id'] for item in stored['tasks'] if item.get('receipt')] == ['rel1']
    assert stored['dispatch_owner']['agent_id'] == 'sub-1'
    # 旧监督再交稿不会再产生第二份回执；稿件与回执保持第一次结果。
    with pytest.raises(DramaError) as again:
        runs.submit('run-late', 'chat', {
            'task_id': 'rel1', 'agent': 'author-1',
            'result': release_result(draft, '旧监督迟到重交稿')})
    assert again.value.status in (409, 403)
    assert run_data(database, 'run-late')['tasks'][0]['receipt']['receipt_id'] == first['receipt_id']
    CAPTURE['cases']['takeover_late'] = {
        'takeover': {'run_id': taken['run_id'], 'dispatcher': taken['dispatcher'],
                     'takeovers': taken['takeovers'], 'rebuilt_bindings': taken.get('rebuilt_bindings')},
        'old_supervisor_rejection': {'status': old_claim.value.status,
                                      'code': old_claim.value.code,
                                      'extra': old_claim.value.extra},
        'new_watch': established['watch'], 'claim_lifecycle': claimed['lifecycle'],
        'receipts': [{'task_id': item['id'], 'receipt_id': item['receipt']['receipt_id']}
                     for item in stored['tasks'] if item.get('receipt')]}
    engine.dispose()


def test_task56_notifications_catch_up_ack_once_and_stay_targeted_per_run_and_episode(recovery_http):
    """待领通知无订阅者仍保留；按游标追平只补新事件；确认幂等；其他集/轮次零通知。"""
    harness = recovery_http
    database = harness.database
    runs = runs_for(database)
    with database.transaction() as db:
        database.add(db, 'drama_episode', {'no': 2}, id='episode-2', parent='project')
    add_run(database, 'run-a', release_data(tasks_extra=[next_task()], episode_id='episode'))
    other = release_run_data(issues=[release_issue()], claim=False, state='ready')
    other['request']['episode_id'] = 'episode-2'
    other['conversation'] = 'other-chat'
    add_run(database, 'run-b', other)

    # 两个轮次各自领取：只登记，不建立 SSE 订阅，通知应保留为待领。
    claimed_a = claim_task(runs, 'run-a', generation=None, conversation='chat',
                           dispatcher='chat', supervisor_id=None)
    claimed_b = claim_task(runs, 'run-b', generation=None, conversation='other-chat',
                           dispatcher='other-chat', supervisor_id=None)
    assert claimed_a['lifecycle']['platform_accepted']['known'] is True
    assert claimed_b['lifecycle']['platform_accepted']['known'] is True

    first = feed(runs, 'chat', run_id='run-a')
    assert first['reset'] is True
    assert [item['run_id'] for item in first['snapshot']] == ['run-a']
    assert [item['run_id'] for item in first['events']] == ['run-a']
    assert first['snapshot'][0]['episode_id'] == 'episode'
    assert first['snapshot'][0]['recipient'] == 'chat'
    assert first['snapshot'][0]['is_target'] is True
    assert first['pending_count'] == len(first['events']) >= 1
    notice = next(item for item in first['events'] if item.get('event') == 'task_claimed')
    assert notice['run_id'] == 'run-a' and notice['episode_id'] == 'episode'
    assert notice['recipient'] == 'chat'
    assert notice['is_target'] is True
    assert notice['audience']['agent_id'] == 'chat'
    assert notice['task_id'] == 'rel1'
    assert notice['notice_id'] == notice['cursor']
    assert notice['dedupe_key']
    assert notice['delivery']['state'] in ('pending', 'notified', 'recorded')
    assert not notice['delivery'].get('delivered_at') or notice['delivery']['state'] != 'pending'
    assert notice['notices'] if 'notices' in notice else True
    # 其他集/其他对话的通知不得进入本通道。
    assert all(item['run_id'] == 'run-a' for item in first['events'])
    assert all('run-b' not in json.dumps(item, ensure_ascii=False) for item in first['events'])
    other_feed = feed(runs, 'other-chat', run_id='run-b')
    assert [item['run_id'] for item in other_feed['snapshot']] == ['run-b']
    assert all(item['run_id'] == 'run-b' for item in other_feed['events'])
    assert all('run-a' not in json.dumps(item, ensure_ascii=False) for item in other_feed['events'])

    # 确认第一条通知：只有当前调度者能确认；重复确认幂等，不重复消费。
    n1 = notice['notice_id']
    ack = post(harness, 'run-a', 'ack_notices', {
        'conversation': 'chat', 'dispatcher': 'chat', 'notice_ids': [n1]})
    reachable(ack)
    data = ack['data']
    assert data.get('acked') == 1
    assert data.get('consumed') is True
    assert n1 in (data.get('acked_notice_ids') or [])
    assert data.get('pending_count') == 0
    acked_cursor = data.get('acked_cursor')
    assert acked_cursor
    assert data.get('recipient') == 'chat'
    assert data.get('target', {}).get('run_id') == 'run-a'
    stored = run_data(database, 'run-a')
    saved = next(item for item in stored['recovery_notices'] if item['notice_id'] == n1)
    assert saved['acked_at'] and saved['acked_by'] == 'chat'
    assert saved['consumed']['at'] and saved['consumed']['by'] == 'chat'
    repeat = post(harness, 'run-a', 'ack_notices', {
        'conversation': 'chat', 'dispatcher': 'chat', 'notice_ids': [n1]})
    assert repeat.get('ok') is True
    repeat_data = repeat['data']
    assert repeat_data.get('pending_count') == 0
    assert repeat_data.get('acked') == 0
    assert repeat_data.get('acked_notice_ids') == []
    assert repeat_data.get('consumed') is False
    # 已知游标只补之后的事件；已确认的通知不再次补发。
    after_ack = feed(runs, 'chat', run_id='run-a', since=acked_cursor)
    assert after_ack['reset'] is False
    assert after_ack['events'] == []
    assert n1 not in _notice_ids(after_ack)

    # 收稿后下一批真实领取产生新通知：从已确认游标追平只收到新事件，不重复 N1。
    draft_a = run_data(database, 'run-a')['draft']
    received_a = runs.submit('run-a', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': release_result(draft_a, '通知追平稿')})
    assert received_a['supervision']['received'] is True
    claimed_next = claim_task(runs, 'run-a', task_id='rel2', supervisor_id=None,
                              generation=None, conversation='chat', dispatcher='chat')
    assert claimed_next['lifecycle']['next_task_claimed']['known'] is True
    assert claimed_next['lifecycle']['next_task_claimed']['task_id'] == 'rel2'
    caught_up = feed(runs, 'chat', run_id='run-a', since=acked_cursor)
    assert caught_up['reset'] is False
    ids = _notice_ids(caught_up)
    assert ids and n1 not in ids
    assert any(item.get('event') == 'task_claimed' and item.get('task_id') == 'rel2'
               for item in caught_up['events'])
    assert any(item.get('event') == 'receipt_received' for item in caught_up['events'])
    assert all(item['run_id'] == 'run-a' for item in caught_up['events'])
    # 再次用同一游标追平也不会重复消费同一通知。
    replay = feed(runs, 'chat', run_id='run-a', since=acked_cursor)
    assert _notice_ids(replay) == ids
    # 其他集/其他对话不能确认或读取本轮通知。
    foreign_ack = post(harness, 'run-a', 'ack_notices', {
        'conversation': 'other-chat', 'dispatcher': 'other-chat',
        'notice_ids': ids})
    assert foreign_ack.get('isError') is True
    assert foreign_ack['error']['code'] != 'INTERNAL_ERROR'
    assert run_data(database, 'run-b')['tasks'][0]['state'] == 'running'
    CAPTURE['cases']['notifications'] = {
        'first_feed': {'reset': first['reset'], 'pending_count': first['pending_count'],
                       'acked_cursor': first['acked_cursor'], 'cursor': first['cursor'],
                       'target': first['target'],
                       'snapshot': [{'run_id': i['run_id'], 'episode_id': i['episode_id'],
                                     'recipient': i['recipient'], 'is_target': i['is_target'],
                                     'waiting': i['waiting'], 'lifecycle': i['lifecycle']}
                                    for i in first['snapshot']],
                       'events': [{key: item.get(key) for key in (
                           'event', 'notice_id', 'cursor', 'run_id', 'task_id', 'audience',
                           'recipient', 'target', 'is_target', 'lifecycle', 'waiting',
                           'dedupe_key', 'delivery', 'consumed', 'acked_at', 'acked_by',
                           'task_code', 'episode_id')} for item in first['events']]},
        'ack': data, 'caught_up': {'events': [{'event': item.get('event'),
                                               'notice_id': item.get('notice_id'),
                                               'task_id': item.get('task_id')}
                                              for item in caught_up['events']],
                                   'pending_count': caught_up['pending_count'],
                                   'acked_cursor': caught_up['acked_cursor']}}
    engine = None  # recovery_http 夹具负责释放
    del engine


def test_task56_takeover_retires_old_pending_notices_and_targets_current_dispatcher(recovery_http):
    """接管后旧父会话不可见、旧待领通知不再投递；新调度者以当前收件人收到快照与新通知。"""
    harness = recovery_http
    database = harness.database
    runs = runs_for(database)
    add_run(database, 'run-take', release_data(tasks_extra=[next_task()]))
    watched = establish(runs, 'run-take', state='established')
    generation = watched['watch']['generation']
    claim_task(runs, 'run-take', generation=generation)
    before = feed(runs, 'chat', run_id='run-take')
    old_notice = next(item for item in before['events'] if item.get('event') == 'task_claimed')
    old_id = old_notice['notice_id']

    taken = take_over(runs, 'run-take', 'chat', 'sub-1')
    assert taken['dispatcher'] == 'sub-1' and taken['takeovers'] == 1
    # 旧父会话不能再订阅/读取本轮事件（连接前校验失败），直接取也看不到任何事件或快照。
    with pytest.raises(DramaError):
        runs._recovery_check('chat', {'run_id': 'run-take'})
    old_view = feed(runs, 'chat', run_id='run-take')
    assert old_view['events'] == []
    assert old_view['snapshot'] == []
    assert old_view['pending_count'] == 0
    # 旧父会话迟到的确认/领取被拒。
    stale_ack = post(harness, 'run-take', 'ack_notices', {
        'conversation': 'chat', 'dispatcher': 'chat', 'notice_ids': [old_id]})
    assert stale_ack.get('isError') is True
    assert stale_ack['error']['code'] != 'INTERNAL_ERROR'
    with pytest.raises(DramaError) as old_claim:
        runs.claim('run-take', 'chat', {
            'task_id': 'rel1', 'dispatcher': 'chat', 'supervisor_id': 'sup-1',
            'supervisor_generation': generation})
    assert old_claim.value.status == 409

    # 旧待领通知标记为被取代；新调度者收到快照，但不会再收到旧收件人的待领通知。
    stored = run_data(database, 'run-take')
    retired = next(item for item in stored['recovery_notices'] if item['notice_id'] == old_id)
    assert retired['delivery']['state'] == 'superseded'
    new_view = feed(runs, 'sub-1', run_id='run-take')
    assert new_view['reset'] is True
    assert [item['run_id'] for item in new_view['snapshot']] == ['run-take']
    assert new_view['snapshot'][0]['dispatcher'] == 'sub-1'
    assert new_view['snapshot'][0]['recipient'] == 'sub-1'
    assert new_view['snapshot'][0]['is_target'] is True
    assert old_id not in _notice_ids(new_view)
    assert all(item.get('recipient') == 'sub-1' for item in new_view['events'])
    assert all(item.get('audience', {}).get('agent_id') == 'sub-1'
               for item in new_view['events'])
    assert not any(item.get('event') == 'task_claimed' for item in new_view['events'])
    # 新调度者自己可以订阅；旧父会话与旧监督仍不能。
    assert runs._recovery_check('sub-1', {'run_id': 'run-take'}) == {'ok': True}
    with pytest.raises(DramaError):
        runs._recovery_check('sup-1', {'run_id': 'run-take'})
    # 新调度者迟到的确认请求：只能处理自己的待领；旧通知仍保持被取代，不会归到新收件人。
    if new_view['events']:
        ids = _notice_ids(new_view)
        ack = post(harness, 'run-take', 'ack_notices', {
            'conversation': 'sub-1', 'dispatcher': 'sub-1', 'notice_ids': ids})
        reachable(ack)
        assert set(ids) <= set(ack['data'].get('acked_notice_ids') or [])
        assert ack['data'].get('recipient') == 'sub-1'
        assert ack['data'].get('target', {}).get('run_id') == 'run-take'
    else:
        empty_ack = post(harness, 'run-take', 'ack_notices', {
            'conversation': 'sub-1', 'dispatcher': 'sub-1', 'notice_ids': [old_id]})
        reachable(empty_ack)
        assert old_id not in (empty_ack['data'].get('acked_notice_ids') or [])
    # 接管后新领取也不会回到旧调度者。
    with pytest.raises(DramaError) as stale_after:
        runs.claim('run-take', 'sup-1', {
            'task_id': 'rel2', 'dispatcher': 'chat', 'supervisor_id': 'sup-1',
            'supervisor_generation': generation})
    assert stale_after.value.status == 409
    CAPTURE['cases']['takeover_notifications'] = {
        'old_view': {'events': old_view['events'], 'snapshot': old_view['snapshot'],
                     'pending_count': old_view['pending_count']},
        'retired_notice': {key: retired.get(key) for key in (
            'event', 'notice_id', 'audience', 'recipient', 'delivery', 'consumed',
            'acked_at', 'acked_by')},
        'new_view': {'pending_count': new_view['pending_count'],
                     'recipient': new_view['recipient'], 'target': new_view['target'],
                     'snapshot': [{'run_id': i['run_id'], 'dispatcher': i['dispatcher'],
                                   'recipient': i['recipient'], 'is_target': i['is_target'],
                                   'waiting': i['waiting']} for i in new_view['snapshot']],
                     'events': [{key: item.get(key) for key in (
                         'event', 'notice_id', 'audience', 'recipient', 'target',
                         'is_target', 'task_id', 'dedupe_key', 'delivery')}
                         for item in new_view['events']]}}
    engine = None
    del engine


def test_task56_late_author_delivery_after_supervisor_exit_is_received_once_without_rewrite():
    """监督已退出但平台未完成：作者迟到交稿由当前责任人收下并保留正文；不重写、不重复签发回执。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-late-delivery', release_data())
    watched = establish(runs, 'run-late-delivery', state='established')
    generation = watched['watch']['generation']
    claim_task(runs, 'run-late-delivery', generation=generation)
    # 宿主释放监督，退出记录写不出（或只留下中断事实）；任务是未完的，平台不应把作业结束当业务完成。
    exited = establish(runs, 'run-late-delivery', state='exited', supervisor_id='sup-1',
                       supervisor_generation=generation, exit_reason='host_restart',
                       last_confirmed_sequence=watched['sequence'])
    assert exited['watch']['interrupted'] is True
    waiting = _waiting(exited)
    assert waiting['state'] == 'waiting_host'
    assert waiting['waiting_host'] is True
    assert waiting['last_business_change']['event'] in ('claim', 'supervisor_exit', 'notice')
    assert run_data(database, 'run-late-delivery')['tasks'][0]['state'] == 'running'

    # 作者迟到交稿：当前调度者/作者仍可收稿；正文按原文保留，平台不重写内容。
    before_late = run_data(database, 'run-late-delivery')
    before_review = deepcopy(before_late.get('review'))
    before_task_ids = [item['id'] for item in before_late['tasks']]
    draft = before_late['draft']
    result = release_result(draft, '监督退出后作者补交稿')
    received = runs.submit('run-late-delivery', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': result})
    assert received['supervision']['received'] is True and received['receipt_id']
    assert 'received' not in received, '收件事实不得再放回顶层，避免与回执/监督混为一层'
    assert received.get('held') is not True
    stored = run_data(database, 'run-late-delivery')
    assert stored['tasks'][0]['state'] == 'received'
    # 正文按提交原样留在任务结果与正式回执里；原设计草稿未被重写（审阅与发布以收件正文为准）。
    assert stored['tasks'][0]['result']['design'] == result['design']
    assert stored['tasks'][0]['result']['design'][0]['design']['一_逐段连续拍法'][0]['设计单元'][0]['交接'] == '监督退出后作者补交稿'
    assert '已把旧动作改成监督退出后作者补交稿' in (
        stored['tasks'][0]['result'].get('resolutions') or {}).values()
    # 返修自检随正文原样收下，不因监督退出被跳过或改写。
    assert stored['tasks'][0]['result'].get('self_checked') is True
    assert stored['draft'] == draft
    assert stored['tasks'][0]['receipt']['receipt_id'] == received['receipt_id']
    life = _lifecycle(received)
    assert life['receipt_received']['known'] is True
    assert life['receipt_received']['receipt_id'] == received['receipt_id']
    # 监督退出不因收稿被抹掉；回执与监督是两个事实，收稿不改写退出原因。
    assert life['supervisor_exited']['known'] is True
    assert life['supervisor_exited']['reason'] == 'host_restart'
    assert run_data(database, 'run-late-delivery')['dispatch_watch']['state'] == 'exited'

    # 重复/迟到重交不产生第二份回执，也不改写已收正文。
    with pytest.raises(DramaError) as duplicate:
        runs.submit('run-late-delivery', 'chat', {
            'task_id': 'rel1', 'agent': 'author-1',
            'result': release_result(draft, '重复重交的另一稿')})
    assert duplicate.value.status in (409, 403)
    final = run_data(database, 'run-late-delivery')
    assert final['tasks'][0]['state'] == 'received'
    assert final['tasks'][0]['receipt']['receipt_id'] == received['receipt_id']
    assert final['tasks'][0]['result']['design'] == result['design']
    assert final['draft'] == draft
    receipts = [item for item in final['tasks'] if item.get('receipt')]
    assert len(receipts) == 1
    # 独立审核一轮与返修自检不受监督退出/迟到收稿影响：不新增审核任务、不改写既有审核轮次，
    # 迟到正文里的自检与逐处修订仍按提交原文保留（独立审核的一轮完整流程由既有审核用例回归）。
    assert [item['id'] for item in final['tasks']] == before_task_ids, '迟到收稿不得新增任务或审核轮次'
    assert [item.get('phase') for item in final['tasks']] == ['release']
    assert final.get('review') == before_review, '迟到收稿不得新开或改写独立审核轮次'
    recover_after_receipt = runs.recover('run-late-delivery', 'chat',
                                         {'dispatcher': 'chat', 'author': 'author-1'})
    # 负责人离线时由新监督重新登记：平台只登记监督，不改已收稿/回执，也不产生新的待办。
    late_watch = runs.watch('run-late-delivery', 'sup-late', {
        'dispatcher': 'chat', 'supervisor_id': 'sup-late', 'state': 'established'})
    assert late_watch['watch']['active'] is True
    CAPTURE['cases']['late_delivery'] = {
        'waiting': waiting, 'lifecycle_after_receipt': life,
        'recover_after_receipt': recover_after_receipt,
        'late_watch': late_watch,
        'snapshot_after_receipt': runs.snapshot('run-late-delivery', 'chat'),
        'receipt': {'receipt_id': received['receipt_id'], 'task_id': 'rel1',
                    'received': received['supervision']['received'],
                    'supervision_separate': received['supervision']['separate'],
                    'watch': received['supervision']['watch']},
        'tasks': [{'id': t['id'], 'state': t['state'], 'has_receipt': bool(t.get('receipt'))}
                  for t in final['tasks']]}
    engine.dispose()


def test_task56_user_stop_is_not_auto_unlocked_and_manual_stop_only_ends_supervision():
    """人工叫停保持锁定，等待诊断不自动解锁；手动停止监督只结束监督，不改轮次状态或冒充叫停。"""
    engine, database = project_database()
    runs = runs_for(database)
    # 人工叫停：即使监督超时/重连，也不转成等待宿主自动继续，不补记监督退出。
    _paused_release_run(database, 'run-stop', pause={
        'kind': 'user_stop', 'message': '用户明确叫停', 'task_id': 'rel1', 'at': 1})
    before = run_data(database, 'run-stop')
    recovered = runs.recover('run-stop', 'chat')
    assert recovered['user_stopped'] is True
    assert recovered['auto_dispatch_allowed'] is False
    view = feed(runs, 'chat', run_id='run-stop')
    waiting = view['snapshot'][0]['waiting']
    assert waiting['state'] == 'user_stopped'
    assert waiting['supervisor_valid'] is False
    assert waiting['host_wait_known'] is False
    assert waiting['next_action'] and '不自动解锁' in waiting['next_action']
    assert view['snapshot'][0]['lifecycle']['supervisor_exited']['known'] is False
    stored = run_data(database, 'run-stop')
    assert stored['pause']['kind'] == 'user_stop'
    assert 'supervisor_exits' not in stored
    assert run_status(database, 'run-stop') == 'paused'
    # 叫停期间不能领取（未领取的下一任务也不能被领取成“已受理”）；迟到交稿仍只暂存、不签发回执、不自动恢复。
    stop_ready = release_run_data(issues=[release_issue()], claim=False, state='ready')
    stop_ready['pause'] = {'kind': 'user_stop', 'message': '用户明确叫停', 'task_id': 'rel1', 'at': 1}
    add_run(database, 'run-stop-ready', stop_ready, status='paused')
    with pytest.raises(DramaError) as held_claim:
        runs.claim('run-stop-ready', 'chat', {'task_id': 'rel1'})
    assert held_claim.value.status == 409
    assert held_claim.value.code == 'USER_STOPPED'
    assert held_claim.value.extra.get('reason_code') == 'USER_STOPPED'
    stop_ready_after = run_data(database, 'run-stop-ready')
    assert stop_ready_after['tasks'][0]['state'] == 'ready'
    assert stop_ready_after['tasks'][0].get('claimed_at') is None
    assert 'platform_acceptance' not in stop_ready_after['tasks'][0]
    draft = run_data(database, 'run-stop')['draft']
    held = runs.submit('run-stop', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'result': release_result(draft, '叫停期间迟到稿')})
    assert held['received'] is False and held['held'] is True
    assert held['reason_code'] == 'USER_STOPPED' and held.get('receipt') is None
    after = run_data(database, 'run-stop')
    assert after['pause']['kind'] == 'user_stop' and run_status(database, 'run-stop') == 'paused'
    assert 'receipt' not in after['tasks'][0]

    # 手动停止监督（manual_stop）：只结束监督；不改变轮次状态，不制造人工叫停，不自动领取下一批。
    add_run(database, 'run-manual', release_data(tasks_extra=[next_task()]))
    watched = establish(runs, 'run-manual', state='established')
    manual = establish(runs, 'run-manual', state='exited', supervisor_id='sup-1',
                       supervisor_generation=watched['watch']['generation'],
                       exit_reason='manual_stop', last_confirmed_sequence=watched['sequence'])
    assert manual['watch']['active'] is False
    assert manual['watch']['exit_reason'] == 'manual_stop'
    assert manual['watch']['exit_reason_label'] == '手动停止监督'
    assert manual['watch']['interrupted'] is False
    assert run_status(database, 'run-manual') == 'running'
    manual_data = run_data(database, 'run-manual')
    assert 'pause' not in manual_data or manual_data['pause'].get('kind') != 'user_stop'
    assert manual_data['tasks'][0]['state'] == 'ready'
    assert 'receipt' not in manual_data['tasks'][0]
    manual_waiting = _waiting(manual)
    assert manual_waiting['state'] == 'no_executor'
    assert manual_waiting['waiting_host'] is False
    assert manual_waiting['supervisor_valid'] is False
    assert manual_waiting['task_id'] == 'rel1'
    assert manual_waiting['responsible']['dispatcher'] == 'chat'
    assert manual_waiting['next_action'] and '不自动领取' in manual_waiting['next_action']
    # 没有任何前台提交时，下一批仍未被领取。
    assert manual['lifecycle']['next_task_claimed']['known'] is False
    user_stop_recover = runs.recover('run-stop', 'chat')
    user_stop_snapshot = runs.snapshot('run-stop', 'chat')
    CAPTURE['cases']['user_stop_and_manual_stop'] = {
        'user_stop_recover': user_stop_recover,
        'user_stop_snapshot': user_stop_snapshot,
        'user_stop_waiting': waiting,
        'user_stop_held': {key: held.get(key) for key in (
            'received', 'held', 'saved_pending', 'reason_code', 'status', 'receipt')},
        'manual_exit': {'watch': manual['watch'], 'supervisor': manual['supervisor'],
                        'lifecycle': manual['lifecycle'], 'waiting': manual_waiting,
                        'status': manual['status']}}
    engine.dispose()
