"""管线异常路径：只用内存轮次和平台真实序列化，不接宿主、外部模型或生产库。"""
import asyncio
import json
from types import SimpleNamespace

import pytest

import test_drama_run_recovery as fixtures
from backend.drama.pipeline_director import validate_design
from backend.drama.pipeline_production import merge_storyboard
from backend.drama.pipeline_runs import check_result
from backend.drama.service import DramaError


@pytest.fixture
def run():
    engine, db = fixtures.project_database()
    runs = fixtures.director(db, reviewers=2, project_lookup=True, diagnostics=fixtures.CaptureDiagnostics())

    def add(tasks=None, **extra):
        data = fixtures.review_run_data(tasks=tasks)
        data.update(skill_refs=[], revision_batch_size=1, **extra)
        fixtures.add_run(db, 'audit', data)
        return runs, db
    try:
        yield add
    finally:
        engine.dispose()


def scene(group='G01', shot='S01', ref='单元01', number='场01'):
    return {'首部': {}, '场': [{'场号': number, '组': [
        {'组号': group, '镜': [{'镜号': shot, '采用秒数': 2, '导演场段或单元原编号': ref,
                              '画面摄影': '固定', '镜内过程': '抬头'}]}]}], '二_制作交接': []}


def batch(no, result=None):
    task = {'id': f'b{no}', 'order': no - 1, 'phase': 'production', 'name': '按段交稿',
            'state': 'running', 'agent': 'author-1', 'claimed_at': 1,
            'scope': {'batch': no - 1, 'units': ['单元01']}}
    if result:
        task.update(result=result, state='received', receipt={'receipt_id': f'r{no}', 'task_id': task['id']})
    return task


def test_display_only_requests_confirmation_not_implicit_claim_or_self_assignment(run):
    runs, db = run(**fixtures.release_run_data(issues=[fixtures.release_issue()]))
    invite = {'task_id': 'rel1', 'reassign_display_name': 'driver/prepare-worker',
              'reason': '原会话结束'}
    with pytest.raises(DramaError, match='confirm_required'):
        runs.claim('audit', 'chat', invite)
    packet = runs.claim('audit', 'chat', dict(invite, confirm_required=True))
    pending = packet['reassign_pending']
    assert packet['pending'] and packet['agent'] == 'author-1' and not packet['writer_change']
    assert pending['target_id'] is None and pending['target_label'] == invite['reassign_display_name']
    repeat = runs.claim('audit', 'chat', dict(invite, reassign_to=None, confirm_required=True))
    assert repeat['reused'] and repeat['reassign_pending']['pending_id'] == pending['pending_id']
    assert len(fixtures.run_data(db, 'audit')['reassign_pending']) == 1
    for caller, dispatcher in [('chat', 'chat'), ('child', 'retired')]:
        with pytest.raises(DramaError, match='目标本人确认'):
            runs.confirm_reassign('audit', caller, {'pending_id': pending['pending_id'],
                                                   'dispatcher': dispatcher})
    assert fixtures.run_data(db, 'audit')['tasks'][0]['agent'] == 'author-1'
    confirmed = runs.confirm_reassign('audit', 'child', {'pending_id': pending['pending_id']})
    assert confirmed['dispatch_binding']['author'] == 'child'


def test_mcp_missing_reassign_target_never_downgrades_to_normal_claim(run):
    from backend.drama.mcp_api import DramaMcp
    runs, db = run(**fixtures.release_run_data(claim=False))
    api = SimpleNamespace(_has_short_code=lambda *_: False,
                          director_task_action=lambda _, body: runs.claim('audit', 'chat', body))
    command = {'action': 'reassign_director_task', 'task_id': 'rel1', 'reason': '更换会话'}
    with pytest.raises(DramaError, match='接手会话'):
        DramaMcp.managed(api, command)
    assert not fixtures.run_data(db, 'audit')['tasks'][0].get('claimed_at')
    result = DramaMcp.managed(api, dict(command, reassign_display_name='editor',
                                        confirm_required=True))
    assert result['pending'] and not result['reassign_pending']['target_id']


def test_reassignments_are_task_scoped_even_with_more_than_five_pending(run):
    runs, db = run([batch(i) for i in range(1, 7)])
    def invite(i, target):
        return runs.claim('audit', 'chat', {'task_id': f'b{i}', 'reassign_to': target,
                          'target_resolution': {'verified': True, 'agent_id': target},
                          'confirm_required': True, 'reason': '目标本人确认'})

    ids = {invite(i, f'child-{i}')['reassign_pending']['pending_id'] for i in range(1, 7)}
    records = fixtures.run_data(db, 'audit')['reassign_pending']
    assert len(ids) == 6 and {r['pending_id'] for r in records} == ids
    invite(2, 'replacement')
    records = fixtures.run_data(db, 'audit')['reassign_pending']
    active = [item for item in records if item['status'] == 'pending_target_confirm']
    assert len(active) == 6
    assert {item['task_id']: item['target_id'] for item in active} == {
        f'b{i}': 'replacement' if i == 2 else f'child-{i}' for i in range(1, 7)}


def test_script_cannot_close_over_gap_or_end_incomplete():
    tasks = [batch(1), batch(2)]
    for i, task in enumerate(tasks, 1):
        task['scope'] = {'start': i, 'end': i}
    data = {'production_stage': 'script', 'tasks': tasks}
    part = {'start': 2, 'end': 2, 'script': '本集', 'episode_complete': True, 'handoff': {}}
    with pytest.raises(DramaError) as error:
        check_result(tasks[1], part, data)
    assert error.value.extra['reason_code'] == 'PREVIOUS_SCRIPT_BATCH_PENDING'
    tasks[0]['state'] = 'received'
    assert check_result(tasks[1], part, data) == part
    with pytest.raises(DramaError, match='最后一批'):
        check_result(tasks[1], dict(part, episode_complete=False), data)
    with pytest.raises(DramaError, match='正文消耗'):
        check_result(tasks[0], dict(part, start=True, end=1), data)


def test_script_early_end_does_not_wait_for_a_previously_claimed_future_batch(run):
    result = {'start': 1, 'end': 1, 'script': '正文', 'episode_complete': True, 'handoff': {}}
    first = batch(1, result)
    second = batch(2)
    second.update(scope={'start': 2, 'end': 2}, dispatch_binding={'task_id': 'b2'},
                  staging=[{'history': 1}])
    runs, _ = run([first, second])
    data = fixtures.review_run_data(tasks=[first, second])
    with pytest.raises(DramaError) as error:
        check_result(second, dict(result, start=2, end=2), data)
    assert error.value.extra['reason_code'] == 'SCRIPT_ALREADY_COMPLETE'
    runs._advance(None, SimpleNamespace(status='running'), data, 'production')
    assert second['state'] == 'unused' and second['staging'] == [{'history': 1}]
    assert 'claimed_at' not in second and 'dispatch_binding' not in second
    assert data['production_draft'] == [result]
    assert data['tasks'][-1]['phase'] == 'production_review'


def test_script_later_receipt_blocks_early_close_and_future_range_cannot_be_claimed(run):
    first, second = batch(1), batch(2)
    first['scope'] = {'start': 1, 'end': 1}
    second.update(scope={'start': 2, 'end': 2}, state='ready')
    second.pop('claimed_at')
    runs, db = run([first, second])
    with pytest.raises(DramaError) as error:
        runs.claim('audit', 'chat', {'task_id': 'b2'})
    assert error.value.extra['reason_code'] == 'PREVIOUS_SCRIPT_BATCH_PENDING'
    assert not fixtures.run_data(db, 'audit')['tasks'][1].get('claimed_at')
    second.update(state='received', receipt={'receipt_id': 'r2'})
    with pytest.raises(DramaError) as error:
        check_result(first, {'start': 1, 'end': 1, 'script': '正文', 'episode_complete': True, 'handoff': {}},
                     fixtures.review_run_data(tasks=[first, second]))
    assert error.value.extra['reason_code'] == 'SCRIPT_LATER_BATCH_RECEIVED'


def test_director_reused_unit_labels_need_scope_not_global_unique_names():
    def segment(name):
        return {'场段': name, '设计单元': [{'单元编号': '单元01'}]}
    segments = [segment('场01-段01'), segment('场01-段02')]
    design = {'结构版本': '导演设计v1', '首部': {}, '二_制作交接与未决事项': {}, '一_逐段连续拍法': segments}
    validate_design(design)
    with pytest.raises(DramaError, match='编号重复'):
        validate_design({**design, '一_逐段连续拍法': [segments[0], segments[0]]})
    first = batch(1, scene(ref='场01-段01-单元01'))
    second = batch(2)
    data = {'production_stage': 'storyboard', 'tasks': [first, second],
            'inputs': {'director': json.dumps(design, ensure_ascii=False)}}
    with pytest.raises(DramaError, match='段02'):
        check_result(second, scene('G02', 'S02', '场01-段01-单元01，承单元01末态'), data)
    check_result(second, scene('G02', 'S02', '场01-段02-单元01'), data)


@pytest.mark.parametrize('prior,submitted,reason', [
    (scene(), scene('G01 ', 'S02'), '同场组号重复'),
    (scene(), scene('G02', 'S01'), '镜号须全稿唯一'),
    (scene('G01', 'S05'), scene('G02', 'S02'), '镜号须全稿唯一')])
def test_storyboard_rejects_local_collision_before_last_batch(prior, submitted, reason):
    current = batch(2)
    data = {'production_stage': 'storyboard', 'tasks': [batch(1, prior), current, batch(3)]}
    with pytest.raises(DramaError, match=reason):
        check_result(current, submitted, data)
    assert current['state'] == 'running'
    check_result(current, scene('G02', 'S06'), data)


def test_storyboard_groups_within_first_scene_and_later_scene():
    draft = scene()
    draft['场'][0]['组'].extend(scene('G01', 'S02')['场'][0]['组'])
    with pytest.raises(DramaError, match='同场组号重复'):
        merge_storyboard([draft])
    assert len(merge_storyboard([scene(), scene('G01', 'S02', number='场02')])['场']) == 2


@pytest.mark.parametrize('method', ['check', 'stage', 'submit'])
def test_conflicting_signed_history_is_not_an_invalid_new_draft(run, method):
    runs, db = run([batch(1, scene()), batch(2, scene('G01', 'S02')), batch(3)],
                   production_stage='storyboard', inputs={'units': ['单元01']})
    payload = {'task_id': 'b3', 'agent': 'author-1', 'result': scene('G20', 'S20')}
    with pytest.raises(DramaError) as error:
        getattr(runs, method)('audit', 'chat', payload)
    assert error.value.extra['reason_code'] == 'RECEIVED_STORYBOARD_CONFLICT'
    assert '第1批' in error.value.message and '第2批' in error.value.message
    data = fixtures.run_data(db, 'audit')
    assert not data.get('staging_isolation')
    assert [t['state'] for t in data['tasks']] == ['received', 'received', 'running']
    snapshot = runs.snapshot('audit', 'chat')
    assert 'RECEIVED_STORYBOARD_CONFLICT' in snapshot['recovery']['blocked_by']
    assert '第1批' in snapshot['recovery']['next_action']
    assert '第2批' in snapshot['recovery']['next_action']
    with pytest.raises(DramaError) as blocked:
        runs.claim('audit', 'chat', {'task_id': 'b3'})
    assert blocked.value.extra['reason_code'] == 'RECEIVED_STORYBOARD_CONFLICT'


def test_single_task_view_and_console_never_borrow_another_receipt(run):
    runs, db = run([fixtures.review_task('a', state='received', receipt={'receipt_id': 'ra'}),
                    fixtures.review_task('b', state='ready', order=1)])
    with db.transaction() as s:
        panel = runs.console_overview(s, 'project', 'chat')[0]
    assert panel['current_task']['task_id'] == 'b'
    assert not panel['current_task']['claimed']
    assert panel['status'] == '待领取' and panel['waiting_on'] is None
    assert '尚未领取' in panel['current_task']['situation_label']
    assert panel['queue']['reserved_reviewers'] == 1
    assert panel['queue']['started_reviewers'] == panel['queue']['claimed_reviewers'] == 0
    data = fixtures.run_data(db, 'audit')
    view = runs._situation_view(data, SimpleNamespace(id='audit', status='running'), data['tasks'][1])
    assert view['code'] != 'receipt_signed'
    assert not view['receipt']['known']


def test_parallel_tasks_and_stale_dispatch_use_independent_evidence(run):
    runs, db = run([fixtures.review_task('a', agent='r1'), fixtures.review_task('b', agent='r2', order=1)])
    row = SimpleNamespace(status='running', id='audit')
    data = fixtures.run_data(db, 'audit')
    data['dispatch_watch'] = {'state': 'established', 'supervisor_id': 'sup', 'generation': 1,
                              'author_started_at': 33, 'author_started': True, 'author_session': 'r1'}
    a, b = data['tasks']
    b['dispatch_binding'] = {'dispatch_generation': 2}
    data['dispatch_delivery_history'] = [{'task_id': 'b', 'state': 'delivered',
                                          'dispatch_generation': 1, 'author_session': 'r2'}]
    assert not runs._situation_view(data, row, b)['author_started']['known']
    assert runs._dispatch_delivery_view(data, b)['state'] == 'unknown'
    a.update(state='received', receipt={'receipt_id': 'ra'})
    data['tasks'].append(fixtures.review_task('c', agent='r3', state='received', order=2,
                                              receipt={'receipt_id': 'rc'}))
    assert runs._recovery_flags(data, row)['next_task']['id'] == 'b'


def test_provider_error_survives_real_stream_and_ack_out_of_order(run):
    runs, db = run([fixtures.review_task('b', state='ready')])
    binding = runs.claim('audit', 'chat', {'task_id': 'b'})['dispatch_binding']
    failure = {'task_id': 'b', 'conversation': 'chat', 'dispatcher': 'chat', 'reason_kind': 'provider_error',
               'error': 'offline', 'failure_report_id': 'fixture-failure', 'dispatch_binding': binding}
    assert runs.fail('audit', 'chat', failure)['interruption']['state'] == 'retry_wait'
    assert runs.fail('audit', 'chat', failure)['idempotent']

    async def stream_frames():
        stream = runs.recovery_events('chat', {})
        try:
            snapshot = json.loads((await asyncio.wait_for(anext(stream), 5)).removeprefix('data: '))
            return [json.loads((await asyncio.wait_for(anext(stream), 5)).removeprefix('data: '))
                    for _ in range(snapshot['replay_count'])]
        finally:
            await stream.aclose()

    frames = asyncio.run(stream_frames())
    interrupted = next(frame for frame in frames if frame['event'] == 'task_interrupted')
    assert interrupted['interruption']['report_id'] == 'fixture-failure'
    assert interrupted['snapshot_replay'] and interrupted['interruption_current']
    assert interrupted['recipient'] == 'chat'
    assert sum(frame['event'] == 'task_interrupted' for frame in frames) == 1
    # 本机写完断开，确认回包没到：重连第一帧补未确认通知，不能被本地已写游标吃掉。
    feed = runs._recovery_feed('chat', {'replay_unacked': True}, frames[-1]['cursor'], with_snapshot=True)
    assert any(item['notice_id'] == interrupted['notice_id'] for item in feed['events'])
    for frame in reversed(frames):
        runs.ack_notices('audit', 'chat', {'notice_ids': [frame['notice_id']]})
    assert fixtures.run_data(db, 'audit')['recovery_ack']['cursor'] == frames[-1]['cursor']
    assert not runs._recovery_feed('chat', {}, frames[0]['cursor'], with_snapshot=True)['events']
    feed = runs._recovery_feed('chat', {'replay_unacked': True}, frames[-1]['cursor'], with_snapshot=True)
    assert not feed['events']
    runs.resume('audit', 'chat', {})
    assert fixtures.run_data(db, 'audit')['tasks'][0]['interruption']['state'] == 'retry_wait'


def test_review_correction_is_active_not_received_even_after_driver_switch(run):
    review = fixtures.review_task('r', receipt={'receipt_id': 'old', 'task_id': 'r'})
    review['correction_pending'] = 'fix-r'
    runs, db = run([review])
    assert runs.snapshot('audit', 'chat')['receipts'] == []
    fixtures.take_over(runs, 'audit', 'chat', 'new-driver')
    changed = fixtures.run_data(db, 'audit')['tasks'][0]
    assert changed['agent'] and changed['agent'] != review['agent']
    assert not changed.get('claimed_at') and changed['state'] == 'ready'
    assert changed['correction_pending'] == 'fix-r'
    assert changed['receipt']['receipt_id'] == 'old'


@pytest.mark.parametrize('identity', ['chat', 'author-1'])
def test_dispatcher_and_author_can_coordinate_but_cannot_submit_independent_review(run, identity):
    runs, db = run()
    with pytest.raises(DramaError) as error:
        runs.check('audit', 'chat', {'task_id': 'rv1', 'agent': identity,
                                     'result': fixtures.review_submission(['1.1'])})
    assert error.value.extra['reason_code'] == 'REVIEWER_REQUIRED'
    assert not fixtures.run_data(db, 'audit')['tasks'][0].get('receipt')


def test_review_claim_rechecks_global_capacity_and_releases_once(run):
    runs, db = run([fixtures.review_task('queue-case', agent=None, state='ready')])
    busy = [fixtures.review_task('r1', agent='busy-1'), fixtures.review_task('r2', agent='busy-2')]
    fixtures.add_run(db, 'other', fixtures.review_run_data(tasks=busy))
    with pytest.raises(DramaError) as error:
        runs.claim('audit', 'chat', {'task_id': 'queue-case'})
    assert error.value.extra['reason_code'] == 'REVIEW_QUEUE_WAIT'
    data = fixtures.run_data(db, 'audit')
    assert not data['tasks'][0].get('claimed_at')
    state = runs._situation_view(data, SimpleNamespace(id='audit', status='running'), data['tasks'][0])
    assert state['code'] == 'review_queued' and not state['can_claim']
    with db.transaction() as session:
        other = session.get(fixtures.Entity, 'other')
        db.change(other, {**other.data, 'tasks': busy[1:]})
    receipt = runs.claim('audit', 'chat', {'task_id': 'queue-case'})
    assert receipt['agent'] and receipt['dispatch_binding']['claimed']
    assert receipt['agent'] not in ('chat', 'author-1', 'busy-2')
    assert runs.claim('audit', 'chat', {'task_id': 'queue-case'})['agent'] == receipt['agent']


def test_same_reviewer_cannot_claim_second_job_during_first(run):
    first = fixtures.review_task('first', state='ready')
    second = fixtures.review_task('second-case', state='ready', order=1)
    runs, db = run([first, second], policy={'reviewer_capacity': 2})
    for i in range(2):
        if i:
            assert runs.claim('audit', 'chat', {'task_id': 'first'})['agent'] == 'reviewer-1'
        with pytest.raises(DramaError) as error:
            runs.claim('audit', 'chat', {'task_id': 'second-case'})
        assert error.value.extra['reason_code'] == 'REVIEW_QUEUE_WAIT'
    assert not fixtures.run_data(db, 'audit')['tasks'][1].get('claimed_at')


def test_review_cannot_use_creator_even_if_legacy_record_gave_them_the_slot(run):
    runs, db = run([fixtures.review_task('r', agent='author-1')])
    with pytest.raises(DramaError) as error:
        runs.check('audit', 'chat', {'task_id': 'r', 'agent': 'author-1',
                                     'result': fixtures.review_submission(['1.1'])})
    assert error.value.extra['reason_code'] == 'REVIEWER_REQUIRED'
    assert not fixtures.run_data(db, 'audit')['tasks'][0].get('receipt')
