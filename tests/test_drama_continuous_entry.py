"""连续派工与乱序收稿联合验收（后端侧）：连续场景的真实响应结构，交给插件判定。

本文件对应《分镜回执串稿与备图段号技术方案》第 5 节六行验收场景，只补“连续任务
之间不串”这一层，不重复单环节结论。每条用例写清：谁产生响应（平台哪个真实入口）、
谁消费（插件哪个判定/工具）、断言什么。

运行结束把本次捕获的真实响应结构写到 temp/drama-continuous-entry-contract.json，
由 tests/test_drama_continuous_entry_harness.mjs 原样喂给插件做联合验收；后端字段
一旦改名或改语义，插件侧用例会失败提示两端一起改，而不是各自猜。

全部使用隔离 SQLite、真实 DirectorRuns/HTTP 路由与离线备图夹具，不连生产库、
不依赖固定端口、不提交真实任务、不调外部模型。
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))

from backend.database import Entity
from backend.drama.mcp_api import DramaMcp, create_router, error_response
from backend.drama.pipeline import load_pipeline
from backend.drama.pipeline_runs import DirectorRuns
from backend.drama.service import DramaError
from test_drama_image_handoff import (  # noqa: F401  复用离线备图夹具
    LONG_SEG_11, LONG_SEG_12, LONG_SEG_13, add_segment, env, frozen_delivery_run,
    long_segment_env, precheck, precheck_report, register, request_payload, segment_error)
from test_drama_run_recovery import (
    add_run, changed_design, director, memory_database, project_database, release_issue,
    release_run_data, review_run_data, run_data, run_status, take_over)
from test_drama_image_handoff import entity_count  # noqa: F401

CONTRACT_PATH = ROOT / 'temp' / 'drama-continuous-entry-contract.json'
CAPTURE = {'generated_by': 'tests/test_drama_continuous_entry.py', 'cases': {}}

STORYBOARD_UNITS = ['场%02d' % no for no in range(1, 6)]


@pytest.fixture(scope='module', autouse=True)
def write_contract_file():
    """本模块跑完后落盘本次捕获的平台响应；插件联合用例读同一份文件。"""
    yield
    CONTRACT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTRACT_PATH.write_text(
        json.dumps(CAPTURE, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        encoding='utf-8')


# ---------------------------------------------------------------- 构造连续五场

def storyboard_body(no):
    """分镜稿合法正文：首部、场、二_制作交接三段齐全，镜号连续。"""
    return {
        '首部': {'采用分镜': {'document_id': 'storyboard', 'revision': 1},
                 '执行条件': '按导演稿逐镜承接'},
        '场': [{'场号': '场%02d' % no,
                '组': [{'组号': 'G%02d' % no, '镜': [{
                    '镜号': 'S%02d' % no, '采用秒数': 5,
                    '导演场段或单元原编号': '场%02d 单元01' % no,
                    '画面摄影': '中景，人物入画', '镜内过程': '人物推门进入'}]}]}],
        '二_制作交接': [{'类别': '素材', '事项或实际编号': '场%02d 场景图' % no,
                         '状态': '待生成', '影响场镜组及受限步骤': '场%02d' % no,
                         '下一步及验收证据': '生成后核对机位'}],
    }


def build_storyboard_run(task_count=5):
    """手工构造一个连续多场转分镜轮次：任务、阶段、步骤均为真实引擎读取的结构。"""
    engine, database = memory_database()
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '连续场景试验'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, parent='project', id='episode')
    data = review_run_data()
    data['production_stage'] = 'storyboard'
    data['conversation'] = 'dispatcher-chat'
    data['agents'] = {'production': 'author-1'}
    data['steps']['production'] = {'id': 'production', 'name': '转分镜',
                                   'outputs': ['storyboard'], 'rules': [],
                                   'instructions': '执行本项'}
    data['document_delivery'] = ['production']       # 文稿交稿：交回聊天最终回答
    data['inputs'] = {'segments': [], 'units': STORYBOARD_UNITS[:task_count]}
    tasks = []
    for no in range(1, task_count + 1):
        tasks.append({'id': 'scene%02d' % no, 'phase': 'production',
                      'name': '写第%d场' % no, 'outputs': ['storyboard'],
                      'scope': {'units': ['场%02d' % no], 'batch': 0,
                                'whole_episode': True},
                      'agent': 'author-1', 'state': 'running', 'order': no,
                      'claimed_at': 1})
    data['tasks'] = tasks
    add_run(database, 'run-continuous', data)
    runs = DirectorRuns(DramaMcp(SimpleNamespace(db=database, config={})),
                        load_pipeline().export())
    return SimpleNamespace(engine=engine, database=database, runs=runs,
                           run_id='run-continuous', data=data)


@pytest.fixture
def storyboard_run():
    harness = build_storyboard_run()
    yield harness
    harness.engine.dispose()


def submit_body(harness, task_id, body, **extra):
    return harness.runs.submit(harness.run_id, 'dispatcher-chat', {
        'task_id': task_id, 'agent': 'author-1', 'result': body,
        'delivery_channel': 'chat_final_reply', **extra})


def isolation_records(harness, task_id=None):
    records = run_data(harness.database, harness.run_id).get('staging_isolation') or []
    return [item for item in records if task_id is None or item.get('task_id') == task_id]


def receipt_view(receipt):
    """只保留插件实际消费的回执字段，嵌套结构保持平台原样。"""
    keys = ('run_id', 'run_code', 'task_id', 'task_code', 'code', 'phase', 'receipt_id',
            'fingerprint', 'raw_fingerprint', 'normalized_fingerprint', 'input_revision',
            'delivery', 'delivery_required', 'delivery_channel', 'reused', 'prechecked',
            'submitted_by', 'original_agent', 'writer_generation')
    return {key: receipt[key] for key in keys if key in receipt}


def error_envelope(error):
    """平台路由返回给插件的真实错误外壳（与 mcp_api 的 error_response 同一出口）。"""
    return error_response(error.code, error.message, details=error)


# ------------------------------------------------- 场景 1：同一作者连续五场
# 谁产生：平台 DirectorRuns.submit（逐场正式收稿；错误正文走隔离留痕）。
# 谁消费：插件聊天收件判定（是否登记正文/是否标记跨任务回执）。
# 断言：错误回执进入正文登记零次，第二场拿到自己的唯一回执，五场互不覆盖。

def test_five_scenes_same_author_shares_one_session_without_cross_receipts(storyboard_run):
    harness = storyboard_run
    # 真实领取包：文稿交稿（document）派工，含本任务范围与唯一交稿动作。
    claim_packet = harness.runs.claim(harness.run_id, 'dispatcher-chat',
                                      {'task_id': 'scene01'})
    assert claim_packet['delivery'] == 'document'
    assert claim_packet['submit_action']['action'] == 'chat_final_reply'
    receipts = []
    cross_error = None
    for no in range(1, 6):
        if no == 2:
            # 第二场先收到第一场的真实回执原文：平台必须按“缺分镜首部”拒收并隔离留痕。
            with pytest.raises(DramaError) as cross:
                submit_body(harness, 'scene02', receipts[0])
            cross_error = cross.value
            assert cross_error.code == 'INVALID_ARGUMENT'
            assert '分镜首部' in cross_error.message
            isolated = (cross_error.extra or {}).get('isolated') or {}
            assert isolated.get('reason_code') == 'validation_failed'
            assert isolated.get('task_id') == 'scene02'
            assert receipts[0]['receipt_id'] not in json.dumps(isolated, ensure_ascii=False)
            # 错误回执没有进入正文登记：第二场仍无回执，本轮也没有把回执文字存成正文。
            scene2 = [item for item in run_data(harness.database, harness.run_id)['tasks']
                      if item['id'] == 'scene02'][0]
            assert 'receipt' not in scene2 and scene2['state'] == 'running'
            assert len(isolation_records(harness, 'scene02')) == 1
        receipt = submit_body(harness, 'scene%02d' % no, storyboard_body(no))
        receipts.append(receipt)

    assert len({item['receipt_id'] for item in receipts}) == 5
    stored = run_data(harness.database, harness.run_id)
    by_id = {item['id']: item for item in stored['tasks']}
    for no, receipt in enumerate(receipts, 1):
        task = by_id['scene%02d' % no]
        assert task['receipt']['receipt_id'] == receipt['receipt_id']
        assert task['receipt']['task_id'] == 'scene%02d' % no
        # 各场回执只对应自己的正文指纹，互不覆盖。
        assert task['receipt']['fingerprint'] == task['fingerprint']
    # 错误回执只留隔离记录，没有作为任何一场的正文结果出现。
    assert len(isolation_records(harness)) == 1
    assert all(task.get('result') != receipts[0] for task in stored['tasks'])

    CAPTURE['cases']['scenes'] = {
        'producer': 'DirectorRuns.submit（连续五场正式收稿 + 错误正文隔离）',
        'consumer': '插件聊天收件判定（登记正文 / 标记跨任务回执）',
        'run_id': harness.run_id,
        'task_ids': ['scene%02d' % no for no in range(1, 6)],
        'receipts': [receipt_view(item) for item in receipts],
        'cross_task_error': {
            'code': cross_error.code,
            'message': cross_error.message,
            'http': error_envelope(cross_error),
            'extra': {key: value for key, value in (cross_error.extra or {}).items()
                      if key in ('reason_code', 'reason_label', 'retryable',
                                 'needs_author_confirmation', 'next_action', 'isolated')},
        },
        'isolation': isolation_records(harness, 'scene02')[0],
        'submitted_bodies': [storyboard_body(no) for no in range(1, 6)],
        'claim_packet': claim_packet,
    }


# ------------------------------------------------- 场景 2：迟到回执、片段、双入口乱序
# 谁产生：平台 submit/check（同一校验器；已收稿同稿复用回执，上一场合格正文按范围拒收）。
# 谁消费：插件收件判定（只收本回合完整正文；无法归属时说明原因）。
# 断言：只收当前场完整正文；平台给出可解释的原因与下一步；预检不签回执。

def test_late_receipt_fragment_and_previous_scene_body_are_refused_with_reason(storyboard_run):
    harness = storyboard_run
    first = submit_body(harness, 'scene01', storyboard_body(1))
    # 双入口乱序：同一份正文再从工具入口到达，平台沿用原回执，不产生第二份。
    duplicate = submit_body(harness, 'scene01', storyboard_body(1))
    assert duplicate['receipt_id'] == first['receipt_id']
    scene1 = [item for item in run_data(harness.database, harness.run_id)['tasks']
              if item['id'] == 'scene01'][0]
    assert scene1['receipt']['receipt_id'] == first['receipt_id']
    assert scene1['state'] == 'received'

    # 迟到回执：上一场的真实回执原文当成本场正文 → 拒收并说明缺什么。
    with pytest.raises(DramaError) as late:
        submit_body(harness, 'scene02', first)
    late_error = late.value
    assert late_error.code == 'INVALID_ARGUMENT' and '分镜首部' in late_error.message
    assert (late_error.extra or {}).get('isolated', {}).get('reason_code') == 'validation_failed'

    # 上一场合格正文交到本场：按本场派工范围拒收，并点明缺哪个单元。
    with pytest.raises(DramaError) as previous:
        submit_body(harness, 'scene03', storyboard_body(1))
    previous_error = previous.value
    assert previous_error.code == 'INVALID_ARGUMENT'
    assert '尚未覆盖导演设计单元' in previous_error.message
    assert '场03' in previous_error.message

    # 回答片段：既不完整也不覆盖本场 → 被同一校验器拒收，给出下一步。
    fragment = {'正文': '人物推门', '场号': '场04'}
    with pytest.raises(DramaError) as partial:
        submit_body(harness, 'scene04', fragment)
    fragment_error = partial.value
    assert fragment_error.code == 'INVALID_ARGUMENT'
    assert (fragment_error.extra or {}).get('isolated', {}).get('next_action')

    # 只检查（预检）与正式提交同一口径：用合法本场正文验证预检放行但不收稿。
    checked = harness.runs._check_impl(harness.run_id, 'dispatcher-chat', {
        'task_id': 'scene05', 'agent': 'author-1', 'result': storyboard_body(5)})
    assert checked['valid'] is True and checked['precheck'] is True
    assert checked['received'] is False and 'receipt' not in checked
    assert [item for item in run_data(harness.database, harness.run_id)['tasks']
            if item['id'] == 'scene05'][0]['state'] == 'running'

    CAPTURE['cases']['late_order'] = {
        'producer': 'DirectorRuns.submit / _check_impl（同一校验器）',
        'consumer': '插件收件判定与交稿错误展示（只收本回合完整正文）',
        'first_receipt': receipt_view(first),
        'duplicate_receipt': receipt_view(duplicate),
        'late_receipt_error': {
            'code': late_error.code, 'message': late_error.message,
            'http': error_envelope(late_error),
            'isolated': (late_error.extra or {}).get('isolated')},
        'previous_scene_error': {
            'code': previous_error.code, 'message': previous_error.message,
            'http': error_envelope(previous_error),
            'isolated': (previous_error.extra or {}).get('isolated')},
        'fragment_error': {
            'code': fragment_error.code, 'message': fragment_error.message,
            'http': error_envelope(fragment_error),
            'isolated': (fragment_error.extra or {}).get('isolated')},
        'precheck_only': {key: checked[key] for key in
                          ('valid', 'precheck', 'received', 'note') if key in checked},
        'previous_scene_body': storyboard_body(1),
    }


# ------------------------------------------------- 场景 3：同一坏稿恢复三次后改正
# 谁产生：平台 check/submit（确定性退稿并留失败记录）。
# 谁消费：插件收件判定（同版本同内容命中失败记录，不再占用平台校验）。
# 断言：相同条件退稿可复现、只留隔离记录；改稿立即可交；平台不保存正文。

def test_same_bad_draft_is_deterministic_and_fixed_draft_immediately_accepted(storyboard_run):
    harness = storyboard_run
    bad = {'正文': '第一版坏稿'}
    errors = []
    for _ in range(3):
        with pytest.raises(DramaError) as caught:
            submit_body(harness, 'scene01', bad)
        errors.append(caught.value)
    assert {item.code for item in errors} == {'INVALID_ARGUMENT'}
    assert len({item.message for item in errors}) == 1        # 相同条件退稿结论稳定
    records = isolation_records(harness, 'scene01')
    assert len(records) == 3                                  # 平台逐次留痕，插件应只请求一次
    assert all(item['reason_code'] == 'validation_failed' for item in records)
    assert all(item.get('fingerprint') for item in records)
    assert '第一版坏稿' not in json.dumps(records, ensure_ascii=False)  # 不留正文
    task = [item for item in run_data(harness.database, harness.run_id)['tasks']
            if item['id'] == 'scene01'][0]
    assert 'receipt' not in task and task['state'] == 'running'

    fixed = submit_body(harness, 'scene01', storyboard_body(1))
    assert fixed['receipt_id']
    assert len(isolation_records(harness, 'scene01')) == 3    # 改正后不再新增隔离

    CAPTURE['cases']['rejection'] = {
        'producer': 'DirectorRuns.submit（确定性退稿 + 隔离留痕）',
        'consumer': '插件交稿判定（命中此前失败记录，改稿才重新校验）',
        'error': {'code': errors[0].code, 'message': errors[0].message,
                  'http': error_envelope(errors[0]),
                  'isolated': (errors[0].extra or {}).get('isolated'),
                  'reason_code': (errors[0].extra or {}).get('reason_code'),
                  'next_action': (errors[0].extra or {}).get('next_action')},
        'isolation': records,
        'fixed_receipt': receipt_view(fixed),
        'fixed_body': storyboard_body(1),
    }


# ------------------------------------------------- 场景 4：断线、响应丢失、接手、人工暂停
# 谁产生：平台 fail/submit/recover/takeover/resume（叫停、held 待处理、恢复视图与接管）。
# 谁消费：插件恢复与交稿判定（核对责任人和下一步，不自动唤醒人工暂停）。
# 断言：无重复回执、无越权提交、人工暂停不被自动唤醒。

def test_stop_disconnect_takeover_and_recovery_keep_owner_and_pause():
    engine, database = project_database()
    captured = {}
    try:
        runs = director(database, project_lookup=True,
                        definition=load_pipeline().export())
        runs._advance = lambda db, row, data, phase: 'running'
        add_run(database, 'run-manual', release_run_data(issues=[]))
        binding = runs.claim('run-manual', 'chat', {'task_id': 'rel1'})['dispatch_binding']
        stopped = runs.fail('run-manual', 'chat', {
            'task_id': 'rel1', 'error': '用户叫停本轮', 'reason_kind': 'user_stop'})
        assert stopped['status'] == 'paused' and stopped['pause']['kind'] == 'user_stop'

        # 人工暂停期间迟到的正式交稿：只保存为待处理，不签回执、不推进。
        draft = run_data(database, 'run-manual')['draft']
        held = runs.submit('run-manual', 'chat', {
            'task_id': 'rel1', 'agent': 'author-1',
            'result': {'design': changed_design(draft, value='停机期间迟到稿'),
                       'self_checked': True,
                       'resolutions': {'1': '已把旧动作改成停机期间迟到稿'}},
            'delivery_channel': 'tool_submit'})
        assert held['received'] is False and held['held'] is True
        assert held['receipt'] is None and held['auto_retry_allowed'] is False
        assert held['pending']['status'] == 'pending_user_stop'
        # 再交同一份待处理稿：沿用同一条待处理记录，不产生重复回执。
        again = runs.submit('run-manual', 'chat', {
            'task_id': 'rel1', 'agent': 'author-1',
            'result': {'design': changed_design(draft, value='停机期间迟到稿'),
                       'self_checked': True,
                       'resolutions': {'1': '已把旧动作改成停机期间迟到稿'}},
            'delivery_channel': 'tool_submit'})
        assert again['held'] is True and again['held_count'] == 1
        assert again['pending']['id'] == held['pending']['id']
        data = run_data(database, 'run-manual')
        assert run_status(database, 'run-manual') == 'paused'
        assert data['pause']['kind'] == 'user_stop'            # 人工暂停没有被自动唤醒

        # 恢复视图：责任人和下一步可核对，明确叫停与可恢复暂停分开。
        recovered = runs.recover('run-manual', 'chat', {'task_id': 'rel1',
                                                        'trigger': 'reconnect'})
        assert recovered['status'] == 'manual_stop' and recovered['user_stopped'] is True
        assert recovered['auto_dispatch_allowed'] is False
        assert recovered['dispatch_binding']['author'] == 'author-1'
        assert '明确继续' in recovered['next_action']

        # 多人接手：未完任务换执行绑定，但人工暂停与已保存待处理稿保持。
        taken = take_over(runs, 'run-manual', 'chat', 'sub-1')
        assert taken['dispatcher'] == 'sub-1'
        current = runs.recover('run-manual', 'sub-1', {'task_id': 'rel1'})
        assert current['takeover_generation'] == taken['takeovers']
        assert current['dispatch_binding']['author'] != 'author-1'
        assert current['dispatch_binding']['claimed'] is False
        assert current['status'] == 'manual_stop'
        with pytest.raises(DramaError) as stranger:
            runs.submit('run-manual', 'stranger-chat', {
                'task_id': 'rel1', 'agent': 'other-agent',
                'result': {'design': draft, 'self_checked': True, 'resolutions': {}}})
        assert stranger.value.code in ('RUN_NOT_FOUND', 'DISPATCH_SESSION_MISMATCH',
                                       'AUTHOR_MISMATCH', 'SUBMITTER_NOT_AUTHORIZED')
        after = run_data(database, 'run-manual')
        assert all(not (task.get('receipt')) for task in after['tasks'])
        assert all(item.get('task_id') != 'rel1' or item.get('reason_code') != 'validation_failed'
                   for item in after.get('staging_isolation') or [])

        # 明确继续后恢复为可推进状态，不重复签回执；下一步仍指向当前任务。
        resumed = runs.resume('run-manual', 'sub-1')
        assert resumed['status'] == 'running'
        assert resumed['receipts'] == []
        assert [item for item in run_data(database, 'run-manual')['tasks']
                if item['id'] == 'rel1'][0]['state'] in ('ready', 'running')

        captured['held'] = {key: held[key] for key in
                            ('received', 'held', 'saved_pending', 'state', 'reason_code',
                             'reason', 'retryable', 'auto_retry_allowed', 'pending',
                             'next_action') if key in held}
        captured['held_pending'] = held['pending']
        captured['recover_view'] = {key: recovered[key] for key in
                                    ('run_id', 'status', 'status_label', 'user_stopped',
                                     'auto_dispatch_allowed', 'next_action', 'dispatch_binding',
                                     'interrupt', 'pause') if key in recovered}
        captured['takeover_view'] = {key: taken[key] for key in
                                     ('run_id', 'dispatcher', 'takeovers', 'reused',
                                      'author_session_id') if key in taken}
        captured['stranger_error'] = {'code': stranger.value.code,
                                      'message': stranger.value.message,
                                      'http': error_envelope(stranger.value),
                                      'extra': stranger.value.extra}
    finally:
        engine.dispose()
    CAPTURE['cases']['recovery'] = {
        'producer': 'DirectorRuns.fail/submit/recover/takeover/resume',
        'consumer': '插件恢复与交稿判定（核对责任人和下一步，不自动唤醒人工暂停）',
        **captured,
    }


# ------------------------------------------------- 场景 5：段号往返、两种派工与 MCP
# 谁产生：平台备图预检（插件 /check 入口与 MCP precheck 共用同一校验器）。
# 谁消费：插件派工消息与错误展示（完整编号原样往返、异常一次列全）。
# 断言：正确值往返一致、异常一次列全、预检不占用正式交稿机会。

def test_segment_numbers_round_trip_and_mcp_entry_matches_plugin_entry(env):
    long_segment_env(env)
    # 正确完整编号：原样收下，不做前缀或镜号推断。
    accepted = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_11, 'shot': 'S15', 'reason': '缺本镜白模截图'}]})
    assert accepted['ok'] is True
    assert accepted['normalized']['waiting'][0]['segment_id'] == LONG_SEG_11
    assert accepted['received'] is False

    # 缺末位（31 位 vs 32 位）：插件 /check 入口与 MCP precheck 入口一次报全同样字段。
    truncated = {'waiting': [{'segment_id': LONG_SEG_11[:-1], 'shot': 'S15',
                              'scope': 'S15握手', 'reason': '待S10暂停S15'}]}
    plugin_report = precheck_report(env, truncated)
    plugin_error = segment_error(plugin_report)
    assert plugin_error['input_length'] == 31
    assert plugin_error['first_difference'] == {'position': 32, 'kind': 'missing',
                                                'received': '', 'expected': '3'}
    assert '收到 31 位' in plugin_error['reason'] and '第 32 位缺失' in plugin_error['reason']
    assert plugin_error['candidates'][0]['segment_id'] == LONG_SEG_11

    # MCP 入口同一份错值：按 errors 一次列全，并给出同样的长度与首个差异位置。
    bad_request = request_payload('pic-a', segment_id=LONG_SEG_11[:-1], shot='S15')
    bad_request.pop('路线记录')
    request_payloads = {'requests': [bad_request]}
    mcp_report = precheck(env, request_payloads)
    mcp_segment_error = next(item for item in mcp_report['errors']
                             if item['code'] == 'SEGMENT_NOT_FOUND')
    plugin_request_error = next(item for item in precheck_report(env, request_payloads)['errors']
                                if item['code'] == 'SEGMENT_NOT_FOUND')
    for error in (mcp_segment_error, plugin_request_error):
        assert error['detail']['problem'] == 'truncated'
        assert error['input_length'] == 31
        assert '第 32 位缺失' in error['reason']
        assert error['candidates'][0]['segment_id'] == LONG_SEG_11
    assert ((mcp_segment_error['code'], mcp_segment_error['input_length'],
             mcp_segment_error['first_difference']) ==
            (plugin_request_error['code'], plugin_request_error['input_length'],
             plugin_request_error['first_difference']))
    assert mcp_report['valid'] is False and mcp_report['received'] is False

    # 异常一次列全：18 条等待里只有第 16 条段号少一位，一次预检只报这一条并给候选。
    with env.db.transaction() as db:
        segments = env.drama.list_segments(db, 'episode')
    waiting = []
    for index, segment in enumerate(segments):
        shot = (segment.get('shot_coverage') or [{}])[0].get('shot') or f'S{index + 1:02d}'
        waiting.append({'segment_id': segment['id'], 'shot': shot, 'frame': 1,
                        'reason': f'缺 {shot} 白模截图'})
    while len(waiting) < 18:
        segment = segments[len(waiting) % len(segments)]
        shot = (segment.get('shot_coverage') or [{}])[0].get('shot') or 'S01'
        waiting.append({'segment_id': segment['id'], 'shot': shot, 'frame': 2,
                        'reason': f'缺 {shot} 第 2 帧参考'})
    waiting[15] = {'segment_id': LONG_SEG_11[:-1], 'shot': 'S15', 'scope': 'S15握手',
                   'reason': '待S10暂停S15'}
    all_at_once = precheck_report(env, {'waiting': waiting})
    assert len(all_at_once['errors']) == 1
    assert all_at_once['errors'][0]['location'].startswith('第 16 条')
    assert len(all_at_once['normalized']['waiting']) == 18

    # 跨集：点明所属集，不当作本集缺位。
    with env.db.transaction() as db:
        env.db.add(db, 'drama_episode', {'no': 2}, parent='project', id='episode-2')
    add_segment(env, 'other-seg', 1, ['S01'], parent='episode-2')
    cross = precheck_report(env, {'waiting': [
        {'segment_id': 'other-seg', 'shot': 'S01', 'reason': '缺料'}]})
    cross_error = segment_error(cross)
    assert cross_error['detail']['problem'] == 'cross_episode'
    assert cross_error['detail']['segment_episode']['no'] == 2

    # 预检不占用正式交稿机会：不写需求、不签回执；正式登记成功后只产生一条需求。
    ok_payload = {'requests': [request_payload('pic-a', segment_id=LONG_SEG_11,
                                               shot='S15')]}
    before = entity_count(env, 'drama_asset_request')
    again = precheck(env, ok_payload)
    assert again['valid'] is True and again['errors'] == []
    assert again['received'] is False and again['receipt'] is None
    assert entity_count(env, 'drama_asset_request') == before
    first_registration = register(env, {'submission': 'image_prepare',
                                        **ok_payload})
    receipt = first_registration['receipt']
    assert receipt['registered'][0]['segment_id'] == LONG_SEG_11
    assert entity_count(env, 'drama_asset_request') == before + 1
    repeated_registration = register(env, {'submission': 'image_prepare',
                                           **ok_payload})
    assert repeated_registration['receipt']['registered'] == []
    assert repeated_registration['receipt']['resumed'][0]['request_id'] == \
        receipt['registered'][0]['request_id']
    assert entity_count(env, 'drama_asset_request') == before + 1

    # 过期：短编号按旧清单版本登记时拒绝，并带出它实际所属的版本。
    run, version = frozen_delivery_run(env)
    with env.db.transaction() as db:
        expired_code = env.mcp.short_ids.code_for_segment(
            db, run.id, 'old-version-01', LONG_SEG_11)
    expired = precheck_report(env, {'waiting': [
        {'segment_code': expired_code, 'shot': 'S15', 'reason': '缺料'}]}, run)
    expired_error = segment_error(expired)
    assert expired_error['detail']['problem'] == 'short_expired'
    assert expired_error['detail']['code_segment_list_version'] == 'old-version-01'

    # 同镜多段：同一镜号跨多个段时列出各段覆盖范围，可区分前后两半。
    shared = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_12, 'shot': 'S16', 'reason': '缺料'}]})
    assert shared['ok'] is True
    rows = shared['segment_list']['shared_shots']['S16']
    assert {row['segment_id'] for row in rows} == {LONG_SEG_12, LONG_SEG_13}
    assert {(row['start'], row['end']) for row in rows} == {(0, 2000), (2000, 4000)}

    CAPTURE['cases']['segments'] = {
        'producer': 'image_handoff.validate_submission（插件 /check 与 MCP precheck 共用）',
        'consumer': '插件派工消息与交稿错误展示（完整编号原样往返、异常一次列全）',
        'full_segment_id': LONG_SEG_11,
        'accepted': {key: accepted[key] for key in
                     ('ok', 'received', 'segment_list_version') if key in accepted},
        'accepted_waiting': accepted['normalized']['waiting'][0],
        'truncated': {'plugin_entry': plugin_error, 'mcp_entry': mcp_segment_error,
                      'plugin_request_entry': plugin_request_error},
        'all_at_once': {'errors': all_at_once['errors'],
                        'waiting_count': len(all_at_once['normalized']['waiting'])},
        'cross_episode': cross_error,
        'expired': expired_error,
        'shared_shot': rows,
        'precheck_only': {'valid': again.get('valid'), 'received': again.get('received'),
                          'receipt': again.get('receipt'), 'errors': again.get('errors')},
        'registration_receipt': receipt,
        'registration_resumed': repeated_registration['receipt']['resumed'],
        'segment_list_version': version,
    }


# ------------------------------------------------- 场景 6：分镜 → 备图连跑与重启可追溯
# 谁产生：平台转分镜收稿、备图预检与正式交稿（两个阶段各留派工与回执）。
# 谁消费：插件宿主连续派工与收件、重启后恢复（每次派工到回执可追溯）。
# 断言：每次派工到回执都能对上，日志可解释重送原因（另一半在插件侧用例）。

def test_storyboard_then_image_prepare_each_dispatch_maps_to_one_receipt(storyboard_run):
    harness = storyboard_run
    dispatches = []
    for no in range(1, 6):
        receipt = submit_body(harness, 'scene%02d' % no, storyboard_body(no),
                              plugin_version='1.6.2', check_version='v1')
        dispatches.append(receipt)
    stored = run_data(harness.database, harness.run_id)
    log = stored.get('dispatch_log') or []
    accepted = [item for item in log if item.get('event') == 'submit'
                and item.get('result') == 'accepted']
    assert len(accepted) == 5
    for receipt in dispatches:
        entry = [item for item in accepted if item.get('task_id') == receipt['task_id']]
        assert len(entry) == 1
        assert entry[0]['receipt_id'] == receipt['receipt_id']
        assert entry[0]['delivery_channel'] == 'chat_final_reply'
        assert entry[0]['required_delivery'] == 'document'
        assert entry[0]['delivery_matches'] is True
        assert entry[0]['plugin_version'] == '1.6.2'
        assert entry[0]['run_id'] == harness.run_id

    # 备图阶段：同一平台入口的预检与正式交稿，各留一条可追溯记录。
    env = _image_env_for_storyboard()
    try:
        long_segment_env(env)
        run, version = _prepare_image_run(env)
        image_runs = DirectorRuns(env.mcp, load_pipeline().export())
        # 两种派工各取一份真实领取包：同一份段清单，交法不同（文稿交聊天 / 工具交稿）。
        tool_packet = image_runs.claim('run-seg', 'driver-9', {'task_id': 'task-1x'})
        assert tool_packet['delivery'] == 'tool'
        assert tool_packet['submit_action']['action'] == 'submit_document'
        assert LONG_SEG_11 in [item['id'] for item in tool_packet['inputs']['segments']]
        result = {'candidate': {'requests': [], 'reused': [],
                                'waiting': [{'segment_id': LONG_SEG_11, 'shot': 'S15',
                                             'reason': '缺本镜白模截图'}],
                                'segment_list_version': version},
                  'self_checked': True, 'resolution_groups': []}
        check = image_runs._check_impl('run-seg', 'driver-9', {
            'task_id': 'task-1x', 'agent': 'author-1', 'result': result})
        assert check['valid'] is True and check['received'] is False
        image_receipt = image_runs.submit('run-seg', 'driver-9', {
            'task_id': 'task-1x', 'agent': 'author-1', 'result': result,
            'precheck_token': 'T', 'delivery_channel': 'tool_submit',
            'plugin_version': '1.6.2', 'check_version': 'v1'})
        assert image_receipt['receipt_id']
        image_data = run_data(env.db, 'run-seg')
        image_log = [item for item in image_data.get('dispatch_log') or []
                     if item.get('event') == 'submit' and item.get('result') == 'accepted']
        assert image_log and image_log[-1]['receipt_id'] == image_receipt['receipt_id']
        assert image_log[-1]['delivery_channel'] == 'tool_submit'
        assert image_log[-1]['plugin_version'] == '1.6.2'
        CAPTURE['cases']['stages'] = {
            'producer': 'DirectorRuns.submit（转分镜收稿 → 备图预检与收稿）',
            'consumer': '插件宿主连续派工与收件、重启后恢复（派工到回执可追溯）',
            'storyboard': {
                'run_id': harness.run_id,
                'task_ids': ['scene%02d' % no for no in range(1, 6)],
                'receipts': [receipt_view(item) for item in dispatches],
                'dispatch_log': accepted,
                'bodies': {('scene%02d' % no): storyboard_body(no)
                           for no in range(1, 6)},
            },
            'image_prepare': {
                'run_id': 'run-seg',
                'task_id': 'task-1x',
                'receipt': receipt_view(image_receipt),
                'check': {key: check[key] for key in
                          ('valid', 'precheck', 'received', 'note') if key in check},
                'dispatch_log': image_log[-3:],
                'segment_list_version': version,
                'segments': (image_data.get('inputs') or {}).get('segments'),
                'body': result,
                'claims': {'tool': tool_packet},
            },
        }
    finally:
        env.engine.dispose()


def _image_env_for_storyboard():
    """离线备图环境（复用 test_drama_image_handoff 的构造器，不建新夹具目录）。"""
    import tempfile
    from test_drama_image_handoff import build_env
    return build_env(Path(tempfile.mkdtemp(prefix='continuous-image-')))


def _prepare_image_run(env):
    """把冻结备图轮次补齐为可通过插件 /check 入口的真实轮次。"""
    run, version = frozen_delivery_run(env)
    with env.db.transaction() as db:
        env.db.add(db, 'drama_document', {
            'project_id': 'project', 'episode_id': 'episode', 'type': 'director_design',
            'revision': 1, 'draft': '{"一_逐段连续拍法": []}'},
            id='director', parent='episode')
        env.db.add(db, 'drama_document', {
            'project_id': 'project', 'episode_id': 'episode', 'type': 'world',
            'revision': 1, 'draft': '{"assets": [], "relations": []}'},
            id='world', parent='episode')
        episode = db.get(Entity, 'episode')
        episode_data = dict(episode.data)
        episode_data['physical_world_check'] = {
            'released': True, 'missing': [], 'failed': [],
            'director_id': 'director', 'director_revision': 1,
            'world_id': 'world', 'world_revision': 1}
        env.db.change(episode, episode_data)
        row = db.get(Entity, 'run-seg')
        data = dict(row.data)
        data['conversation'] = 'driver-9'
        data['steps'] = {
            'production': {'id': 'production', 'name': '生图备图',
                           'outputs': ['requests', 'waiting'], 'rules': [],
                           'instructions': '执行本项'},
            'production_evidence_release': {
                'id': 'production_evidence_release', 'name': '原作者自检',
                'outputs': ['requests', 'waiting'], 'rules': [],
                'instructions': '执行本项'}}
        data['rules'] = {}
        data['fingerprint'] = 'fp'
        data['project'] = {'name': '测试项目'}
        data['adopted'] = data['inputs']['adopted']
        data['inputs']['world_adopted'] = {'document_id': 'world', 'revision': 1}
        data['document_delivery'] = ['production']
        data['production_draft'] = {'requests': [], 'waiting': [], 'reused': []}
        data['evidence_issues'] = []
        data['clauses'] = []
        data['tasks'][0].update(id='task-1x', claimed_at=1, agent='author-1',
                                scope={'units': ['S15']},
                                outputs=['requests', 'waiting'], name='生图备图')
        env.db.change(row, data)
    return run, version
