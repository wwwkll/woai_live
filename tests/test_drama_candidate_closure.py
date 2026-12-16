"""后台监督与候选交稿闭环（task-60）：版本依据、完整候选失败信息与派工投递事实。

全部使用隔离 SQLite 与本地服务对象，不连生产库、不重启后端、不轮询数据库。
覆盖：
1. 插件不带校验版本时沿用任务已记录的交付校验版本；显式不同版本仍排除旧稿并提示重新预检；
2. 候选查询、确认与回读共用同一版本依据，回执记录本次校验版本；
3. 确认/提交失败返回完整有效候选、短码、排除原因、当前选择、集合版本与下一步；
4. watch 保存派工投递事实（未发/已发/已送达/失败/未知），恢复、等待与生命周期视图可回读；
5. 作者开始只来自插件上报；领取、发出、送达都不冒充作者已开始；
6. 平台已签回执与下一批尚未领取/已领取分开说明。
"""
import time
from copy import deepcopy

import pytest

from backend.database import Entity
from backend.drama.pipeline_runs import DirectorRuns
from backend.drama.service import DramaError
from test_drama_run_recovery import (
    add_run, changed_design, director, project_database, release_issue, release_run_data,
    run_data)

CHECK_VERSION = '1.6.2-p0-1'
NOW = 1700000000


def runs_for(database):
    """隔离轮次服务：真实推进逻辑替换为保持运行，便于分步核对平台事实。"""
    runs = director(database, project_lookup=True,
                    definition={'review': {'concurrent_reviewers': 1},
                                'production': {'script': {'revision_batch_size': 1}}})
    runs._advance = lambda db, row, data, phase: 'running'
    return runs


def release_data(*, tasks_extra=None, episode_id='episode'):
    """初始任务保持就绪且未领取，由 claim 建立平台受理记录。"""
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


def result_for(draft, value):
    return {'design': changed_design(draft, value=value), 'self_checked': True,
            'resolutions': {'1': '已把旧动作改成%s' % value}}


def stored_task(database, run_id, task_id='rel1'):
    return next(item for item in run_data(database, run_id)['tasks'] if item['id'] == task_id)


def assert_candidate_failure_extras(extra, *, expected_state, expected_version):
    """确认/提交失败必须返回与候选查询同一组字段，插件无需二次拼装。"""
    for key in ('candidate_set_version', 'candidate_set_version_basis', 'state',
                'candidates', 'candidate_count', 'selected', 'selected_candidate_code',
                'selection', 'selection_consumed', 'selection_history', 'selection_stale', 'excluded',
                'excluded_count', 'excluded_rule', 'needs_author_confirmation',
                'pending_candidate', 'content_policy', 'input_revision', 'raw_staging',
                'raw_staging_count', 'receipt', 'writer_generation', 'dispatch_generation',
                'check_version', 'check_version_source', 'next_action'):
        assert key in extra, '缺少字段 %s' % key
    assert extra['candidate_set_version'] == expected_version
    assert extra['state'] == expected_state
    assert isinstance(extra['candidates'], list)
    assert isinstance(extra['excluded'], list)
    assert extra['candidate_count'] == len(extra['candidates'])
    assert extra['excluded_count'] == len(extra['excluded'])
    assert extra['check_version'] == CHECK_VERSION
    assert extra['check_version_source'] == 'task_recorded'
    for item in extra['candidates']:
        assert item['candidate_code'] and item.get('short_code') == item['candidate_code']
    for item in extra['excluded']:
        assert isinstance(item.get('needs_precheck'), bool)
        assert item.get('requires_precheck') == item.get('needs_precheck')
        assert item.get('candidate_code') and item.get('short_code') == item['candidate_code']
    assert extra['next_action']


def test_recorded_check_version_drives_query_confirm_readback_and_receipt():
    """插件只暂存带版本、查询确认不带版本时用任务记录；显式不同版本仍排除旧稿。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-ver', release_data())
    runs.claim('run-ver', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-ver')['draft']
    first = result_for(draft, '候选甲')
    second = result_for(draft, '候选乙')

    staged_first = runs.stage('run-ver', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'check_version': CHECK_VERSION,
        'result': first})
    staged_second = runs.stage('run-ver', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1', 'check_version': CHECK_VERSION,
        'result': second})
    assert staged_first['isolated'] is None and staged_first['retryable'] is False
    assert staged_second['isolated'] is None and staged_second['retryable'] is False
    stored = stored_task(database, 'run-ver')
    assert stored['delivery_check_version'] == CHECK_VERSION
    assert [item['check_version'] for item in stored['staging']] == [CHECK_VERSION, CHECK_VERSION]

    # 旧数据没有记录的交付校验版本，且轮次工作流版本与插件校验版本不同：
    # 查询仍从该任务暂存回溯出真实版本，不把全部暂存稿误判为旧版本。
    with database.transaction() as db:
        row = db.get(Entity, 'run-ver')
        data = deepcopy(row.data)
        task = next(item for item in data['tasks'] if item['id'] == 'rel1')
        task.pop('delivery_check_version', None)
        data['request']['workflow_version'] = '1.6.2'
        database.change(row, data)

    listing = runs.candidates('run-ver', 'chat', {'task_id': 'rel1'})
    assert listing['check_version'] == CHECK_VERSION
    assert listing['check_version_source'] == 'task_recorded'
    assert listing['state'] == 'multiple' and len(listing['candidates']) == 2
    assert listing['excluded'] == []
    assert listing['raw_staging_count'] == 2
    assert {item['fingerprint'] for item in listing['candidates']} == \
        {staged_first['staged']['fingerprint'], staged_second['staged']['fingerprint']}
    assert listing['candidate_count'] == 2 and listing['receipt_issued'] is False
    assert listing['selection'] is None and listing['selection_history'] == []
    first_code = next(item['candidate_code'] for item in listing['candidates']
                      if item['fingerprint'] == staged_first['staged']['fingerprint'])

    # 显式上报不同版本：旧版本暂存全部进入排除项并标记需重新预检，不混入可选列表。
    old = runs.candidates('run-ver', 'chat', {'task_id': 'rel1',
                                              'check_version': '1.6.2-p0-0'})
    assert old['state'] == 'none' and old['candidates'] == []
    assert old['check_version'] == '1.6.2-p0-0' and old['check_version_source'] == 'payload'
    assert len(old['excluded']) == 2
    for item in old['excluded']:
        assert item['reason_code'] == 'CHECK_VERSION_CHANGED'
        assert item['needs_precheck'] is True and item['requires_precheck'] is True
        assert item['candidate_code'] and item['short_code'] == item['candidate_code']
    # 同一份稿在不同校验版本下保持同一短码，方便插件按短码指出被旧版本排除的是哪一份。
    assert {item['candidate_code'] for item in old['excluded']} == \
        {item['candidate_code'] for item in listing['candidates']}
    assert first_code in {item['candidate_code'] for item in old['excluded']}
    assert '旧校验版本' in old['next_action'] and '重新预检' in old['next_action']
    assert '旧校验版本' in old['excluded'][0]['reason']

    # 同一份暂存换回当前显式版本即可再次成为候选；集合版本与无版本查询一致。
    restored = runs.candidates('run-ver', 'chat', {'task_id': 'rel1',
                                                   'check_version': CHECK_VERSION})
    assert restored['state'] == 'multiple' and len(restored['candidates']) == 2
    assert restored['check_version_source'] == 'payload'
    assert restored['candidate_set_version'] == listing['candidate_set_version']

    # 预检不带版本也按任务记录版本判断：多份候选仍要求先确认，且不写回执、不改轮次。
    before_check = run_data(database, 'run-ver')
    checked = runs.check('run-ver', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                             'result': first})
    assert checked['valid'] is False
    assert checked['reason_code'] == 'CANDIDATE_CONFIRMATION_REQUIRED'
    assert checked['candidate_set_version'] == listing['candidate_set_version']
    assert checked['state'] == 'multiple' and len(checked['candidates']) == 2
    assert checked['needs_author_confirmation'] is True
    assert {item['candidate_code'] for item in checked['candidates']} == \
        {item['candidate_code'] for item in listing['candidates']}
    assert run_data(database, 'run-ver') == before_check

    # 确认不带版本：沿任务记录版本，只登记选择，不签发回执。
    confirmed = runs.confirm_candidate('run-ver', 'chat', {
        'task_id': 'rel1', 'candidate_code': first_code,
        'candidate_set_version': listing['candidate_set_version']})
    assert confirmed['confirmed'] is True and confirmed['receipt_issued'] is False
    assert confirmed['received'] is False and confirmed['receipt'] is None
    assert confirmed['check_version'] == CHECK_VERSION
    assert confirmed['check_version_source'] == 'task_recorded'
    assert confirmed['selected_candidate_code'] == first_code
    assert stored_task(database, 'run-ver')['candidate_selection']['candidate_code'] == first_code
    assert 'receipt' not in stored_task(database, 'run-ver')

    # 再次模拟旧数据没有任务级记录版本；正式提交仍应从暂存/选择/回执记录识别当前版本。
    with database.transaction() as db:
        row = db.get(Entity, 'run-ver')
        data = deepcopy(row.data)
        task = next(item for item in data['tasks'] if item['id'] == 'rel1')
        task.pop('delivery_check_version', None)
        database.change(row, data)

    # 正式提交不带版本：仍按暂存/回执记录识别为当前版本，签发唯一回执并记录版本。
    receipt = runs.submit('run-ver', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                             'result': first})
    assert receipt['receipt_id'] and receipt['check_version'] == CHECK_VERSION
    stored = stored_task(database, 'run-ver')
    assert stored['delivery_check_version'] == CHECK_VERSION
    assert stored['receipt']['check_version'] == CHECK_VERSION
    consumed = stored['candidate_selection_consumed']
    assert consumed['candidate_code'] == first_code
    assert consumed['check_version'] == CHECK_VERSION
    assert consumed['receipt_id'] == receipt['receipt_id']
    assert 'candidate_selection' not in stored
    assert stored['candidate_selection_history'][-1]['candidate_code'] == first_code

    readback = runs.candidates('run-ver', 'chat', {'task_id': 'rel1'})
    assert readback['state'] == 'received' and readback['received'] is True
    assert readback['receipt_issued'] is True
    assert readback['check_version'] == CHECK_VERSION
    assert readback['check_version_source'] == 'task_recorded'
    assert readback['receipt']['check_version'] == CHECK_VERSION
    # 选择随正式回执消费并留痕；已收稿后不再有“当前选择”，历史选择仍可回读。
    assert readback['selection'] is None and readback['selected'] is None
    assert readback['selected_candidate_code'] is None
    assert readback['selection_consumed']['candidate_code'] == first_code
    assert readback['selection_consumed']['receipt_id'] == receipt['receipt_id']
    assert readback['selection_history'][-1]['candidate_code'] == first_code
    assert readback['selection_history'][-1]['check_version'] == CHECK_VERSION

    recovered = runs.recover('run-ver', 'chat', {'task_id': 'rel1'})
    assert recovered['candidate_summary']['check_version'] == CHECK_VERSION
    assert recovered['candidate_summary']['check_version_source'] == 'task_recorded'
    assert recovered['candidate_summary']['candidate_set_version'] == \
        readback['candidate_set_version']
    assert recovered['delivery_candidates'] and all(
        item['check_version'] == CHECK_VERSION for item in recovered['delivery_candidates'])
    assert recovered['receipt']['check_version'] == CHECK_VERSION
    engine.dispose()


def test_check_version_resolution_prefers_payload_then_task_then_unique_run_record():
    """版本来源显式优先：任务记录、本轮唯一记录、旧工作流回退；任务记录不一致不猜。"""
    runs = DirectorRuns.__new__(DirectorRuns)
    runs.definition = {'version': 'definition-ver'}
    mixed = {'request': {'workflow_version': 'wf-fallback'},
             'tasks': [{'id': 't1', 'staging': [{'check_version': 'v1', 'at': 10}]},
                       {'id': 't2', 'staging': [{'check_version': 'v2', 'at': 20}]}]}
    assert runs._check_version_detail(mixed, {}, task=mixed['tasks'][0]) == \
        ('v1', 'task_recorded')
    assert runs._check_version_detail(mixed, {}, task=mixed['tasks'][1]) == \
        ('v2', 'task_recorded')
    # 本轮两个任务记录不同且未指明任务：不猜唯一值，按旧规则回退到轮次工作流版本。
    assert runs._check_version_detail(mixed, {}) == ('wf-fallback', 'request_workflow_version')
    assert runs._check_version(mixed, {}) == 'wf-fallback'
    assert runs._check_version_detail(mixed, {'check_version': 'v3'}, task=mixed['tasks'][0]) == \
        ('v3', 'payload')

    single = {'tasks': [{'id': 't1', 'staging': [{'check_version': 'v1', 'at': 1}]}]}
    assert runs._check_version_detail(single, {}) == ('v1', 'run_recorded')

    # 显式记录的交付版本优先于暂存；旧版本重试不会把已记录版本改回旧值。
    recorded = {'tasks': [{'id': 't1', 'delivery_check_version': 'rec',
                           'staging': [{'check_version': 'old', 'at': 9},
                                       {'check_version': 'rec', 'at': 10}]}]}
    # 未指明任务时从本轮唯一任务记录读取；指明任务时来源记为任务记录。
    assert runs._check_version_detail(recorded, {}) == ('rec', 'run_recorded')
    assert runs._check_version_detail(recorded, {}, task=recorded['tasks'][0]) == \
        ('rec', 'task_recorded')

    # 同一任务暂存了多个版本（旧数据补检）：取最新记录；隔离的失败尝试不钉住版本。
    mixed_task = {'tasks': [{'id': 't1', 'staging': [
        {'check_version': 'old', 'at': 1}, {'check_version': 'new', 'at': 2}]}]}
    assert runs._check_version_detail(mixed_task, {}) == ('new', 'run_recorded')
    assert runs._check_version_detail(mixed_task, {}, task=mixed_task['tasks'][0]) == \
        ('new', 'task_recorded')
    isolated = {'request': {'workflow_version': 'wf-fallback'},
                'tasks': [{'id': 't1', 'staging_isolation': [
                    {'task_id': 't1', 'check_version': 'old', 'at': 99}]}]}
    assert runs._check_version_detail(isolated, {}) == \
        ('wf-fallback', 'request_workflow_version')

    # 无任何任务记录时保持旧回退顺序：请求工作流 -> 轮次工作流 -> 定义版本 -> 指纹。
    assert runs._check_version_detail({'request': {'workflow_version': 'req'}}, {}) == \
        ('req', 'request_workflow_version')
    assert runs._check_version_detail({'workflow_version': 'run-wf'}, {}) == \
        ('run-wf', 'run_workflow_version')
    assert runs._check_version_detail({}, {}) == ('definition-ver', 'definition_version')
    no_definition = DirectorRuns.__new__(DirectorRuns)
    no_definition.definition = {}
    assert no_definition._check_version_detail({'fingerprint': 'fp'}, {}) == \
        ('fp', 'fingerprint')


def test_candidate_failure_responses_carry_full_set_codes_exclusions_and_no_receipt():
    """确认/提交失败返回最新集合与完整字段；无法取回正文时确认不签发回执。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-fail', release_data())
    runs.claim('run-fail', 'chat', {'task_id': 'rel1'})
    draft = run_data(database, 'run-fail')['draft']
    first, second = result_for(draft, '有效候选甲'), result_for(draft, '有效候选乙')

    bad = runs.stage('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                          'check_version': CHECK_VERSION, 'result': {}})
    assert bad['isolated'] is not None and bad['retryable'] is False
    staged_first = runs.stage('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                   'check_version': CHECK_VERSION, 'result': first})
    runs.stage('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                    'check_version': CHECK_VERSION, 'result': second})
    listing = runs.candidates('run-fail', 'chat', {'task_id': 'rel1'})
    assert listing['state'] == 'multiple' and len(listing['candidates']) == 2
    good_codes = {item['candidate_code'] for item in listing['candidates']}
    assert len(good_codes) == 2
    assert len(listing['excluded']) >= 1
    excluded = next(item for item in listing['excluded']
                    if item['source'] == 'isolation')
    excluded_code = excluded['candidate_code']
    assert excluded_code and excluded['short_code'] == excluded_code
    assert excluded_code not in good_codes
    assert isinstance(excluded['needs_precheck'], bool)
    assert excluded['requires_precheck'] is excluded['needs_precheck']
    # 时间精度为秒，两个候选可能同一时间暂存，不能按返回顺序猜正文归属。
    first_code = next(item['candidate_code'] for item in listing['candidates']
                      if item['fingerprint'] == staged_first['staged']['fingerprint'])
    version = listing['candidate_set_version']

    # 提交未确认的新稿：要求确认，失败响应仍带完整有效候选、短码、排除项与集合版本。
    with pytest.raises(DramaError) as required:
        runs.submit('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': first})
    assert required.value.code == 'CANDIDATE_CONFIRMATION_REQUIRED'
    extra = required.value.extra
    assert_candidate_failure_extras(extra, expected_state='multiple', expected_version=version)
    assert extra['isolated'] is None and extra['needs_author_confirmation'] is True
    assert {item['candidate_code'] for item in extra['candidates']} == good_codes
    assert excluded_code in {item['candidate_code'] for item in extra['excluded']}
    assert extra['selected'] is None and extra['selection'] is None
    assert extra['raw_staging_count'] == 2

    # 过期集合版本：返回最新集合与变化项，不写选择、不发回执。
    before = run_data(database, 'run-fail')
    with pytest.raises(DramaError) as changed:
        runs.confirm_candidate('run-fail', 'chat', {
            'task_id': 'rel1', 'candidate_code': first_code,
            'candidate_set_version': 'stale-version'})
    assert changed.value.code == 'CANDIDATE_SET_CHANGED'
    extra = changed.value.extra
    assert_candidate_failure_extras(extra, expected_state='multiple', expected_version=version)
    assert extra['latest_candidate_set_version'] == version
    assert extra['supplied_candidate_set_version'] == 'stale-version'
    assert extra['requested_candidate_code'] == first_code
    assert extra['selected'] is None and extra['receipt'] is None
    assert run_data(database, 'run-fail') == before

    # 轮次序号过期：同样带完整候选信息，不登记选择。
    sequence = runs.snapshot('run-fail', 'chat')['sequence']
    with pytest.raises(DramaError) as conflict:
        runs.confirm_candidate('run-fail', 'chat', {
            'task_id': 'rel1', 'candidate_code': first_code,
            'candidate_set_version': version, 'expected_sequence': sequence + 5})
    assert conflict.value.code == 'VERSION_CONFLICT'
    extra = conflict.value.extra
    assert_candidate_failure_extras(extra, expected_state='multiple', expected_version=version)
    assert extra['current_sequence'] == sequence
    assert extra['candidate_count'] == 2 and extra['excluded_count'] >= 1
    assert run_data(database, 'run-fail') == before

    # 指到不存在短码与指到已排除短码分开说明，且都返回当前完整候选与排除项。
    with pytest.raises(DramaError) as missing:
        runs.confirm_candidate('run-fail', 'chat', {
            'task_id': 'rel1', 'candidate_code': 'ZZZZZZ',
            'candidate_set_version': version})
    assert missing.value.code == 'CANDIDATE_NOT_FOUND'
    extra = missing.value.extra
    assert_candidate_failure_extras(extra, expected_state='multiple', expected_version=version)
    assert extra['candidate_status'] == 'missing'
    assert extra['requested_candidate_code'] == 'ZZZZZZ'
    assert extra['candidate_excluded'] is None
    assert {item['candidate_code'] for item in extra['candidates']} == good_codes

    with pytest.raises(DramaError) as excluded_attempt:
        runs.confirm_candidate('run-fail', 'chat', {
            'task_id': 'rel1', 'candidate_code': excluded_code,
            'candidate_set_version': version})
    assert excluded_attempt.value.code == 'CANDIDATE_NOT_FOUND'
    extra = excluded_attempt.value.extra
    assert_candidate_failure_extras(extra, expected_state='multiple', expected_version=version)
    assert extra['candidate_status'] == 'excluded'
    assert extra['candidate_excluded']['candidate_code'] == excluded_code
    assert extra['candidate_excluded']['reason_code'] == excluded['reason_code']
    assert extra['candidate_excluded']['needs_precheck'] == excluded['needs_precheck']
    assert extra['candidate_excluded']['requires_precheck'] == excluded['needs_precheck']
    assert {item['candidate_code'] for item in extra['candidates']} == good_codes
    assert run_data(database, 'run-fail') == before

    # 获准登记选择但正文不可读：不签发回执；重复确认仍只记录选择。
    confirmed = runs.confirm_candidate('run-fail', 'chat', {
        'task_id': 'rel1', 'candidate_code': first_code,
        'candidate_set_version': version, 'acknowledge_unavailable': True})
    assert confirmed['confirmed'] is True and confirmed['acknowledged_unavailable'] is True
    assert confirmed['receipt'] is None and confirmed['receipt_issued'] is False
    assert confirmed['received'] is False
    assert confirmed['check_version'] == CHECK_VERSION
    assert confirmed['selection']['acknowledged_unavailable'] is True
    assert 'receipt' not in stored_task(database, 'run-fail')
    readback = runs.candidates('run-fail', 'chat', {'task_id': 'rel1'})
    assert readback['state'] == 'selected' and readback['receipt'] is None
    assert readback['receipt_issued'] is False and readback['received'] is False
    assert readback['selected_candidate_code'] == first_code
    assert readback['selection']['candidate_code'] == first_code
    recovered = runs.recover('run-fail', 'chat', {'task_id': 'rel1'})
    assert recovered['received'] is False and recovered['receipt'] is None
    assert recovered['candidate_summary']['state'] == 'selected'

    reused = runs.confirm_candidate('run-fail', 'chat', {
        'task_id': 'rel1', 'candidate_code': first_code,
        'candidate_set_version': readback['candidate_set_version']})
    assert reused['confirmed'] is True and reused['reused'] is True
    assert reused['receipt'] is None and reused['receipt_issued'] is False
    assert reused['received'] is False

    # 选择后提交另一份正文：选择不符，仍返回完整集合、排除项与当前选择。
    other_code = next(iter(good_codes - {first_code}))
    with pytest.raises(DramaError) as mismatch:
        runs.submit('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                         'result': second})
    assert mismatch.value.code == 'CANDIDATE_SELECTION_MISMATCH'
    extra = mismatch.value.extra
    assert_candidate_failure_extras(extra, expected_state='selected',
                                    expected_version=readback['candidate_set_version'])
    assert extra['selected_candidate_code'] == first_code
    assert extra['selection']['candidate_code'] == first_code
    assert extra['submitted_normalized_fingerprint'] != extra['selected'][
        'normalized_fingerprint']
    assert extra['receipt'] is None
    assert 'receipt' not in stored_task(database, 'run-fail')

    # 按已确认候选正式提交：唯一回执；同稿重送只读复用，异稿确认走旧回执纠正。
    receipt = runs.submit('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                              'result': first})
    assert receipt['receipt_id'] and receipt['check_version'] == CHECK_VERSION
    duplicate = runs.submit('run-fail', 'chat', {'task_id': 'rel1', 'agent': 'author-1',
                                                'result': first})
    assert duplicate['receipt_id'] == receipt['receipt_id']
    assert len([item for item in run_data(database, 'run-fail')['tasks']
                if item.get('receipt')]) == 1
    stored = stored_task(database, 'run-fail')
    assert stored['receipt']['receipt_id'] == receipt['receipt_id']

    # 已收稿后确认：返回 ALREADY_RECEIVED 与完整候选/回执信息，不改选择、不重发回执。
    after = runs.candidates('run-fail', 'chat', {'task_id': 'rel1'})
    with pytest.raises(DramaError) as received:
        runs.confirm_candidate('run-fail', 'chat', {
            'task_id': 'rel1', 'candidate_code': other_code,
            'candidate_set_version': after['candidate_set_version']})
    assert received.value.code == 'ALREADY_RECEIVED'
    extra = received.value.extra
    assert_candidate_failure_extras(extra, expected_state='received',
                                    expected_version=after['candidate_set_version'])
    assert extra['already_received'] is True
    assert extra['receipt_id'] == receipt['receipt_id']
    assert extra['receipt']['receipt_id'] == receipt['receipt_id']
    # 已收稿后当前选择已随回执消费：失败响应给出消费记录与历史，不把旧选择冒充当前选择。
    assert extra['selected_candidate_code'] is None and extra['selected'] is None
    assert extra['selection_consumed']['candidate_code'] == first_code
    assert extra['selection_consumed']['receipt_id'] == receipt['receipt_id']
    assert extra['selection_history'][-1]['candidate_code'] == first_code
    assert stored_task(database, 'run-fail')['receipt']['receipt_id'] == receipt['receipt_id']
    engine.dispose()


def test_dispatch_delivery_watch_persists_history_and_recovery_facts():
    """watch 保存派工投递；已发/送达/作者开始/回执分开；恢复与等待视图沿用同一事实。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-d', release_data())
    watched = establish(runs, 'run-d', state='established')
    generation = watched['watch']['generation']
    claimed = claim_task(runs, 'run-d', generation=generation)
    assert claimed['lifecycle']['author_started']['known'] is False
    assert claimed['dispatch_delivery']['recorded'] is False
    assert claimed['dispatch_delivery']['state'] == 'unknown'
    assert claimed['recovery_situation']['code'] == 'claimed_delivery_unrecorded'
    assert claimed['recovery_situation']['facts']['platform_accepted'] is True
    assert claimed['recovery_situation']['facts']['author_started'] is False

    def report(state, **extra):
        delivery = {'task_id': 'rel1', 'state': state, 'at': extra.pop('at', NOW),
                    'step': extra.pop('step', 'deliver'), 'source': 'plugin',
                    'author_session': 'author-1', 'supervisor_id': 'sup-1',
                    'supervisor_generation': generation, 'dispatch_generation': 1,
                    'turn_id': 'turn-9', **extra}
        return establish(runs, 'run-d', supervisor_generation=generation,
                         dispatch_delivery=delivery), delivery

    sent, payload = report('not_sent', step='claim')
    assert sent['dispatch_delivery']['state'] == 'not_sent'
    assert sent['dispatch_delivery']['state_label'] == '派工尚未发出'
    assert sent['dispatch_delivery']['known'] is True and sent['dispatch_delivery']['recorded'] is True
    assert sent['dispatch_delivery']['at'] == NOW and sent['dispatch_delivery']['step'] == 'claim'
    assert sent['dispatch_delivery']['source'] == 'plugin'
    assert sent['dispatch_delivery']['task_id'] == 'rel1'
    assert sent['dispatch_delivery']['task_code']
    assert sent['dispatch_delivery']['dispatch_generation'] == 1
    assert sent['dispatch_delivery']['supervisor_generation'] == generation
    assert sent['dispatch_delivery']['supervisor_id'] == 'sup-1'
    assert sent['dispatch_delivery']['turn_id'] == 'turn-9'
    assert sent['dispatch_delivery']['author_session'] == 'author-1'
    assert isinstance(sent['dispatch_delivery']['recorded_at'], int)
    assert sent['watch']['dispatch_delivery']['state'] == 'not_sent'
    assert sent['lifecycle']['dispatch_delivery']['state'] == 'not_sent'
    assert sent['waiting']['dispatch_delivery']['state'] == 'not_sent'
    assert sent['recovery_situation']['code'] == 'claimed_not_sent'
    assert sent['recovery_situation']['facts']['dispatch_state'] == 'not_sent'
    assert sent['lifecycle']['author_started']['known'] is False
    assert not sent['watch']['author_started']
    stored = run_data(database, 'run-d')
    assert stored['dispatch_delivery']['state'] == 'not_sent'
    assert [item['state'] for item in stored['dispatch_delivery_history']] == ['not_sent']
    task = next(item for item in stored['tasks'] if item['id'] == 'rel1')
    assert task['dispatch_delivery']['state'] == 'not_sent'
    assert stored['dispatch_watch']['dispatch_delivery']['state'] == 'not_sent'
    assert any(event.get('event') == 'watch' for event in stored['dispatch_log'])

    # 已发出尚未确认送达：仍不能推断作者已开始。
    sent_resp, _ = report('sent', at=NOW + 1, step='sendMessage')
    assert sent_resp['recovery_situation']['code'] == 'dispatch_sent_unconfirmed'
    assert sent_resp['lifecycle']['author_started']['known'] is False
    assert not sent_resp['watch']['author_started']

    # 已送达只表示宿主接受派工，不等于作者开始。
    delivered, _ = report('delivered', at=NOW + 2, step='sendMessage', turn_id='turn-9')
    assert delivered['recovery_situation']['code'] == 'delivered_awaiting_start'
    assert delivered['recovery_situation']['facts']['dispatch_delivery_known'] is True
    assert delivered['recovery_situation']['facts']['author_started'] is False
    assert delivered['lifecycle']['author_started']['known'] is False
    assert delivered['dispatch_delivery']['state'] == 'delivered'
    assert delivered['dispatch_delivery']['state_label'] == '派工已送达'
    assert [item['state'] for item in run_data(database, 'run-d')['dispatch_delivery_history']] == \
        ['not_sent', 'sent', 'delivered']

    # 同一状态/步骤/失败原因/来源的重复上报只更新最近一次，不堆历史。
    duplicate, _ = report('delivered', at=NOW + 3, step='sendMessage')
    assert duplicate['dispatch_delivery']['at'] == NOW + 3
    history = run_data(database, 'run-d')['dispatch_delivery_history']
    assert [item['state'] for item in history] == ['not_sent', 'sent', 'delivered']
    assert history[-1]['at'] == NOW + 3

    # 作者开始只来自插件上报；上报后生命周期与现状同步显示，且不签发回执。
    started = establish(runs, 'run-d', supervisor_generation=generation,
                        author_started=True, author_started_at=NOW + 10,
                        author_session='author-1',
                        dispatch_delivery={'task_id': 'rel1', 'state': 'delivered',
                                           'at': NOW + 10, 'step': 'observe',
                                           'source': 'plugin', 'supervisor_generation': generation})
    assert started['lifecycle']['author_started']['known'] is True
    assert started['lifecycle']['author_started']['at'] == NOW + 10
    assert started['lifecycle']['author_started']['session'] == 'author-1'
    assert started['lifecycle']['author_started']['source'] == 'plugin_report'
    assert started['watch']['author_started'] is True
    assert started['watch']['author_started_source'] == 'plugin_report'
    assert started['recovery_situation']['code'] == 'author_started_waiting_receipt'
    assert started['recovery_situation']['author_started']['known'] is True
    assert started['recovery_situation']['author_started']['at'] == NOW + 10
    assert started['recovery_situation']['author_started']['source'] == 'plugin_report'
    assert started['lifecycle']['receipt_received']['known'] is False
    assert 'receipt' not in stored_task(database, 'run-d')

    # 恢复回读（调度者与作者）与 watch/waiting/lifecycle 看到同一份投递与开始事实。
    recovered = runs.recover('run-d', 'chat', {'task_id': 'rel1'})
    assert recovered['dispatch_delivery']['state'] == 'delivered'
    assert recovered['lifecycle']['dispatch_delivery']['state'] == 'delivered'
    assert recovered['waiting']['dispatch_delivery']['state'] == 'delivered'
    assert recovered['recovery']['dispatch_delivery']['state'] == 'delivered'
    assert recovered['recovery_situation']['code'] == 'author_started_waiting_receipt'
    assert recovered['lifecycle']['author_started']['known'] is True
    assert recovered['watch']['dispatch_delivery']['state'] == 'delivered'
    author_view = runs.recover('run-d', 'author-1', {'task_id': 'rel1'})
    assert author_view['dispatch_delivery']['state'] == 'delivered'
    assert author_view['lifecycle']['dispatch_delivery']['state'] == 'delivered'
    assert author_view['recovery_situation']['code'] == 'author_started_waiting_receipt'
    assert author_view['lifecycle']['author_started']['known'] is True

    # 监督退出后补报未知：退出本身不改变轮次状态；作者已开始仍保留来自上报的事实。
    exited = establish(runs, 'run-d', state='exited', supervisor_generation=generation,
                       exit_reason='owner_released',
                       dispatch_delivery={'task_id': 'rel1', 'state': 'unknown',
                                          'at': NOW + 20, 'step': 'exit',
                                          'error': '宿主回合结束前未收到回执',
                                          'source': 'plugin',
                                          'supervisor_generation': generation})
    assert exited['watch']['active'] is False
    assert exited['dispatch_delivery']['state'] == 'unknown'
    assert exited['dispatch_delivery']['recorded'] is True
    assert exited['dispatch_delivery']['known'] is False
    assert exited['dispatch_delivery']['state_label'] == '派工投递结果未知'
    assert exited['dispatch_delivery']['error'] == '宿主回合结束前未收到回执'
    assert exited['recovery_situation']['code'] == 'author_started_supervisor_lost'
    assert exited['lifecycle']['author_started']['known'] is True
    assert exited['lifecycle']['dispatch_delivery']['state'] == 'unknown'
    history = run_data(database, 'run-d')['dispatch_delivery_history']
    assert [item['state'] for item in history] == \
        ['not_sent', 'sent', 'delivered', 'delivered', 'unknown']
    after_exit = runs.recover('run-d', 'chat', {'task_id': 'rel1'})
    assert after_exit['dispatch_delivery']['state'] == 'unknown'
    assert after_exit['dispatch_delivery']['recorded'] is True
    assert after_exit['recovery_situation']['code'] == 'author_started_supervisor_lost'
    assert after_exit['lifecycle']['dispatch_delivery']['state'] == 'unknown'
    assert after_exit['lifecycle']['author_started']['known'] is True
    assert run_data(database, 'run-d')['dispatch_watch']['state'] == 'exited'
    engine.dispose()


def test_dispatch_delivery_validation_and_legacy_payload_compatibility():
    """旧载荷未带投递字段按未知保留；错误状态、过期代次、任务不明或越权上报不落库。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-v', release_data(tasks_extra=[next_task()]))
    watched = establish(runs, 'run-v', state='established')
    generation = watched['watch']['generation']
    claim_task(runs, 'run-v', generation=generation)
    stored = run_data(database, 'run-v')
    assert 'dispatch_delivery' not in stored and 'dispatch_delivery_history' not in stored
    # 旧载荷/未上报：明确返回“没有上报”，不推断已发、已送达或失败。
    legacy = runs.recover('run-v', 'chat', {'task_id': 'rel1'})
    delivery = legacy['dispatch_delivery']
    assert delivery['known'] is False and delivery['recorded'] is False
    assert delivery['state'] == 'unknown'
    assert delivery['state_label'] == '派工投递情况尚未上报'
    assert delivery['task_id'] == 'rel1' and delivery['task_code']
    assert legacy['recovery_situation']['code'] == 'claimed_delivery_unrecorded'
    assert legacy['recovery_situation']['facts']['dispatch_delivery_recorded'] is False
    assert legacy['lifecycle']['author_started']['known'] is False
    assert not legacy['watch'].get('dispatch_delivery')

    before = run_data(database, 'run-v')

    # 非法状态：拒绝且不改轮次。
    with pytest.raises(DramaError) as invalid:
        establish(runs, 'run-v', supervisor_generation=generation,
                  dispatch_delivery={'task_id': 'rel1', 'state': 'done'})
    assert invalid.value.code == 'INVALID_ARGUMENT'
    assert invalid.value.extra['reason_code'] == 'DISPATCH_DELIVERY_STATE_INVALID'
    assert run_data(database, 'run-v') == before

    # 数组不接收：一次只上报一条。
    with pytest.raises(DramaError) as array_error:
        establish(runs, 'run-v', supervisor_generation=generation,
                  dispatch_delivery=[{'task_id': 'rel1', 'state': 'sent'}])
    assert array_error.value.code == 'INVALID_ARGUMENT'
    assert array_error.value.extra['reason_code'] == 'DISPATCH_DELIVERY_SINGLE_REQUIRED'
    assert run_data(database, 'run-v') == before

    # 过期监督代次：拒绝且不保存投递事实。
    with pytest.raises(DramaError) as stale:
        establish(runs, 'run-v', supervisor_generation=generation - 1,
                  dispatch_delivery={'task_id': 'rel1', 'state': 'sent',
                                     'supervisor_generation': generation - 1})
    assert stale.value.code == 'VERSION_CONFLICT'
    assert run_data(database, 'run-v') == before

    # 本轮有两个活动任务却不指明任务：拒绝，不猜任务归属。
    with pytest.raises(DramaError) as ambiguous:
        establish(runs, 'run-v', supervisor_generation=generation,
                  dispatch_delivery={'state': 'sent', 'at': NOW})
    assert ambiguous.value.code == 'INVALID_ARGUMENT'
    assert ambiguous.value.extra['reason_code'] == 'DISPATCH_TASK_REQUIRED'
    assert {item['task_id'] for item in ambiguous.value.extra['active_tasks']} == {'rel1', 'rel2'}
    assert run_data(database, 'run-v') == before

    # 任务不属于本轮：拒绝，说明上报编号，不落到其他任务。
    with pytest.raises(DramaError) as wrong_task:
        establish(runs, 'run-v', supervisor_generation=generation,
                  dispatch_delivery={'task_id': 'rel1-does-not-exist', 'state': 'sent'})
    assert wrong_task.value.extra['reason_code'] == 'DISPATCH_TASK_NOT_IN_RUN'
    assert wrong_task.value.extra['reported_task_id'] == 'rel1-does-not-exist'
    assert run_data(database, 'run-v') == before

    # 误传毫秒时间：归一为纪元秒；非法时间回落为平台收到时间，不写错年份。
    normalized = establish(runs, 'run-v', supervisor_generation=generation,
                           dispatch_delivery={'task_id': 'rel1', 'state': 'sent',
                                              'at_ms': NOW * 1000 + 123,
                                              'step': 'sendMessage',
                                              'supervisor_generation': generation})
    assert normalized['dispatch_delivery']['state'] == 'sent'
    assert normalized['dispatch_delivery']['at'] == NOW
    assert normalized['recovery_situation']['code'] == 'dispatch_sent_unconfirmed'
    iso = establish(runs, 'run-v', supervisor_generation=generation,
                    dispatch_delivery={'task_id': 'rel1', 'state': 'failed',
                                       'at': '2024-01-01T00:00:00Z',
                                       'error': '宿主拒绝本次派工',
                                       'supervisor_generation': generation})
    assert iso['dispatch_delivery']['at'] == 1704067200
    assert iso['dispatch_delivery']['error'] == '宿主拒绝本次派工'
    assert iso['recovery_situation']['code'] == 'dispatch_failed'
    # 状态别名（中文“失败”）与英文状态归一为同一事实，不重复堆历史。
    alias = establish(runs, 'run-v', supervisor_generation=generation,
                      dispatch_delivery={'task_id': 'rel1', 'state': '失败',
                                         'at': '2024-01-01T00:00:00Z',
                                         'error': '宿主拒绝本次派工',
                                         'supervisor_generation': generation})
    assert alias['dispatch_delivery']['state'] == 'failed'
    history = run_data(database, 'run-v')['dispatch_delivery_history']
    assert [item['state'] for item in history] == ['sent', 'failed']

    # 多任务并行：上报回包确认本次任务，不拿当前焦点任务的旧记录覆盖插件刚保存的事实。
    second = establish(runs, 'run-v', supervisor_generation=generation,
                       dispatch_delivery={'task_id': 'rel2', 'state': 'sent',
                                          'at': NOW + 10, 'step': 'sendMessage',
                                          'supervisor_generation': generation})
    assert second['dispatch_delivery']['task_id'] == 'rel2'
    assert second['dispatch_delivery']['state'] == 'sent'
    assert second['dispatch_delivery']['known'] is True
    assert second['recovery_situation']['task_id'] == 'rel1'
    assert second['recovery_situation']['dispatch_delivery']['state'] == 'failed'
    assert [item['state'] for item in second['dispatch_delivery']['history']] == ['sent']
    assert [item['state'] for item in
            run_data(database, 'run-v')['dispatch_delivery_history']] == ['sent', 'failed', 'sent']
    engine.dispose()


def test_receipt_signed_situation_and_next_batch_claimed_or_not():
    """平台已签回执与下一批领取分开显示；已收批次回读稳定，下一批领取后现状切到新任务。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-next', release_data(tasks_extra=[next_task()]))
    watched = establish(runs, 'run-next', state='established')
    generation = watched['watch']['generation']
    claim_task(runs, 'run-next', generation=generation)
    draft = run_data(database, 'run-next')['draft']
    receipt = runs.submit('run-next', 'chat', {
        'task_id': 'rel1', 'agent': 'author-1',
        'result': result_for(draft, '第一批稿')})
    assert receipt['receipt_id']

    # 不带任务提示恢复：本批已签回执、下一批尚未领取分开说明；等待目标是下一批。
    recovered = runs.recover('run-next', 'chat')
    situation = recovered['recovery_situation']
    assert situation['code'] == 'receipt_signed'
    assert situation['label'] == '平台已签正式回执，本批已收'
    assert situation['task_id'] == 'rel1'
    assert situation['focus'] == 'receipt'
    assert situation['can_readback_receipt'] is True
    assert situation['receipt']['known'] is True
    assert situation['receipt']['receipt_id'] == receipt['receipt_id']
    assert situation['next_task']['task_id'] == 'rel2'
    assert situation['next_task']['claimed'] is False
    assert situation['facts']['receipt_received'] is True
    assert situation['facts']['next_task_claimed'] is False
    assert '下一批尚未领取' in situation['next_action']
    assert '回读' in situation['next_action']
    assert recovered['task']['task_id'] == 'rel2'
    assert recovered['waiting']['recovery_situation']['code'] == 'receipt_signed'
    assert recovered['lifecycle']['recovery_situation']['code'] == 'receipt_signed'
    assert recovered['lifecycle']['next_task_claimed']['known'] is False
    # 等待诊断的 target 是下一批；投递字段针对该批，现状字段针对已收批次，两者分列不混用。
    assert recovered['waiting']['task_id'] == 'rel2'
    assert recovered['waiting']['dispatch_delivery']['task_id'] == 'rel2'
    assert recovered['waiting']['dispatch_delivery']['recorded'] is False
    assert recovered['dispatch_delivery']['task_id'] == 'rel2'
    assert recovered['recovery_situation']['dispatch_delivery']['task_id'] == 'rel1'

    # 明确查已收批次：现状仍为已签回执，但提示下一批未领取；等待诊断落在本批。
    explicit = runs.recover('run-next', 'chat', {'task_id': 'rel1'})
    assert explicit['task']['task_id'] == 'rel1'
    assert explicit['recovery_situation']['code'] == 'receipt_signed'
    assert explicit['recovery_situation']['focus'] == 'task'
    assert explicit['recovery_situation']['next_task']['task_id'] == 'rel2'
    assert explicit['recovery_situation']['next_task']['claimed'] is False
    assert '下一批尚未领取' in explicit['recovery_situation']['next_action']
    assert explicit['waiting']['task_id'] == 'rel1'
    assert explicit['dispatch_delivery']['task_id'] == 'rel1'
    assert explicit['candidate_summary']['state'] == 'received'

    # 下一批被领取后：不带任务提示恢复聚焦新任务，已收批次回执仍可回读。
    claim_task(runs, 'run-next', task_id='rel2', generation=generation,
               dispatcher='chat', conversation='sup-1')
    after_claim = runs.recover('run-next', 'chat')
    situation = after_claim['recovery_situation']
    assert situation['code'] == 'claimed_delivery_unrecorded'
    assert situation['task_id'] == 'rel2' and situation['focus'] == 'task'
    assert situation['facts']['receipt_received'] is True
    assert situation['facts']['next_task_claimed'] is True
    assert situation['next_task']['task_id'] == 'rel2'
    assert situation['next_task']['claimed'] is True
    assert '下一批尚未领取' not in situation['next_action']
    assert after_claim['lifecycle']['next_task_claimed']['known'] is True
    assert after_claim['dispatch_delivery']['task_id'] == 'rel2'
    assert after_claim['dispatch_delivery']['recorded'] is False
    assert after_claim['waiting']['dispatch_delivery']['task_id'] == 'rel2'
    assert after_claim['waiting']['recovery_situation']['code'] == 'claimed_delivery_unrecorded'
    # 新任务领取后，本批回执仍可从现状与回执对象回读，不因聚焦下一批而丢失。
    assert after_claim['recovery_situation']['receipt']['receipt_id'] == receipt['receipt_id']
    assert after_claim['recovery_situation']['can_readback_receipt'] is True
    # 明确查已收批次时，下一批领取事实同步给出，但已收批次结论不被覆盖。
    explicit_after = runs.recover('run-next', 'chat', {'task_id': 'rel1'})
    assert explicit_after['recovery_situation']['code'] == 'receipt_signed'
    assert explicit_after['recovery_situation']['next_task']['claimed'] is True
    assert explicit_after['recovery_situation']['facts']['next_task_claimed'] is True
    assert '下一批尚未领取' not in explicit_after['recovery_situation']['next_action']
    assert explicit_after['candidate_summary']['state'] == 'received'
    assert explicit_after['receipt']['receipt_id'] == receipt['receipt_id']
    assert explicit_after['receipt']['check_version'] == \
        runs._check_version(run_data(database, 'run-next'), {})
    engine.dispose()


def test_unclaimed_states_unknown_delivery_and_author_started_correction():
    """未领取三态（未建立/已建立/已退出）、未知投递与作者开始纠正都按平台可验证事实显示。"""
    engine, database = project_database()
    runs = runs_for(database)
    add_run(database, 'run-u', release_data())

    # 未建立监督、任务尚未领取：不误报已派工，也不阻止当前调度者领取。
    initial = runs.recover('run-u', 'chat')
    situation = initial['recovery_situation']
    assert situation['code'] == 'supervisor_not_established_task_not_claimed'
    assert situation['task_id'] == 'rel1' and situation['focus'] == 'task'
    assert situation['responsible'] == 'dispatcher'
    assert situation['can_claim'] is True
    assert situation['facts']['platform_accepted'] is False
    assert situation['facts']['supervisor_established'] is False
    assert situation['facts']['supervisor_active'] is False
    assert situation['facts']['dispatch_delivery_recorded'] is False
    assert situation['facts']['author_started'] is False
    assert situation['facts']['receipt_received'] is False
    assert initial['dispatch_delivery']['recorded'] is False
    assert initial['lifecycle']['author_started']['known'] is False

    # 观察中（尚未建立）不能显示成“监督已建立”，也不能把监督活跃当作平台已领取。
    watching = establish(runs, 'run-u', state='watching')
    assert watching['watch']['state'] == 'watching'
    assert watching['lifecycle']['supervisor_established']['known'] is False
    waiting_watch = runs.recover('run-u', 'chat')
    situation = waiting_watch['recovery_situation']
    assert situation['code'] == 'supervisor_not_established_task_not_claimed'
    assert situation['facts']['supervisor_established'] is False
    assert situation['facts']['supervisor_active'] is True
    assert situation['facts']['platform_accepted'] is False

    # 监督已建立但尚未领取：只报“已建立、未领取”，不冒充已领取或已派工。
    watched = establish(runs, 'run-u', state='established')
    generation = watched['watch']['generation']
    waiting_claim = runs.recover('run-u', 'chat')
    situation = waiting_claim['recovery_situation']
    assert situation['code'] == 'supervisor_established_task_not_claimed'
    assert situation['facts']['supervisor_established'] is True
    assert situation['facts']['supervisor_active'] is True
    assert situation['facts']['platform_accepted'] is False
    assert situation['can_claim'] is True

    claimed = claim_task(runs, 'run-u', generation=generation)
    assert claimed['recovery_situation']['code'] == 'claimed_delivery_unrecorded'
    assert claimed['dispatch_delivery']['recorded'] is False

    # 未发 -> 已送达 -> 作者开始 -> 明确纠正为尚未开始：只认插件上报，纠正后不残留旧上报。
    establish(runs, 'run-u', supervisor_generation=generation,
              dispatch_delivery={'task_id': 'rel1', 'state': 'not_sent', 'at': NOW,
                                 'step': 'claim', 'source': 'plugin',
                                 'supervisor_generation': generation})
    establish(runs, 'run-u', supervisor_generation=generation,
              dispatch_delivery={'task_id': 'rel1', 'state': 'delivered', 'at': NOW + 1,
                                 'step': 'sendMessage', 'source': 'plugin',
                                 'supervisor_generation': generation})
    started = establish(runs, 'run-u', supervisor_generation=generation,
                        author_started=True, author_started_at=NOW + 2,
                        author_session='author-1')
    assert started['recovery_situation']['code'] == 'author_started_waiting_receipt'
    assert started['lifecycle']['author_started']['known'] is True
    corrected = establish(runs, 'run-u', supervisor_generation=generation,
                          author_started=False,
                          dispatch_delivery={'task_id': 'rel1', 'state': 'delivered',
                                             'at': NOW + 3, 'step': 'observe',
                                             'source': 'plugin',
                                             'supervisor_generation': generation})
    assert corrected['lifecycle']['author_started']['known'] is False
    assert corrected['lifecycle']['author_started']['at'] is None
    assert corrected['lifecycle']['author_started']['source'] == 'unknown'
    assert corrected['watch']['author_started'] is False
    assert corrected['watch'].get('author_started_at') is None
    assert corrected['watch'].get('author_started_source') is None
    assert corrected['watch'].get('author_session') is None
    assert corrected['recovery_situation']['code'] == 'delivered_awaiting_start'
    assert corrected['recovery_situation']['author_started']['known'] is False

    # 上报结果未知：明确保留领取记录，不当作已发/失败，也不并发再派。
    unknown = establish(runs, 'run-u', supervisor_generation=generation,
                        dispatch_delivery={'task_id': 'rel1', 'state': 'unknown',
                                           'at': NOW + 4, 'step': 'awaitReceipt',
                                           'error': '等待宿主回执超时，未确认是否送达',
                                           'source': 'plugin',
                                           'supervisor_generation': generation})
    assert unknown['dispatch_delivery']['state'] == 'unknown'
    assert unknown['dispatch_delivery']['recorded'] is True
    assert unknown['dispatch_delivery']['known'] is False
    assert unknown['dispatch_delivery']['state_label'] == '派工投递结果未知'
    assert unknown['recovery_situation']['code'] == 'dispatch_unknown'
    assert unknown['recovery_situation']['facts']['dispatch_state'] == 'unknown'
    assert unknown['recovery_situation']['facts']['dispatch_delivery_recorded'] is True
    assert unknown['recovery_situation']['facts']['dispatch_delivery_known'] is False
    assert unknown['recovery_situation']['facts']['author_started'] is False
    assert '不要并发再派一人' in unknown['recovery_situation']['next_action']
    stored = run_data(database, 'run-u')
    assert stored['tasks'][0]['state'] == 'running'
    assert stored['tasks'][0]['claimed_at']
    assert 'receipt' not in stored['tasks'][0]
    assert [item['state'] for item in stored['dispatch_delivery_history']] == \
        ['not_sent', 'delivered', 'delivered', 'unknown']

    # 监督未领取就退出：任务仍就绪可领取，但明确“监督已退出”，不自动领取。
    add_run(database, 'run-lost', release_data())
    watched2 = establish(runs, 'run-lost', state='established')
    exited = establish(runs, 'run-lost', state='exited',
                       supervisor_generation=watched2['watch']['generation'],
                       exit_reason='owner_released')
    assert exited['watch']['active'] is False
    lost = runs.recover('run-lost', 'chat')
    situation = lost['recovery_situation']
    assert situation['code'] == 'supervisor_lost_task_not_claimed'
    assert situation['can_claim'] is True
    assert situation['facts']['supervisor_exited'] is True
    assert situation['facts']['supervisor_active'] is False
    assert situation['facts']['platform_accepted'] is False
    assert '不自动领取' in situation['next_action']
    assert run_data(database, 'run-lost')['tasks'][0]['state'] == 'ready'
    assert not run_data(database, 'run-lost')['tasks'][0].get('claimed_at')
    engine.dispose()
