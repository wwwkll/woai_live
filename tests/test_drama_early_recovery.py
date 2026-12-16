"""剧本批次和导演证据冷恢复；通过正式 HTTP 入口，仅使用内存数据库。"""

import hashlib
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.database import Entity
from backend.drama.mcp_api import create_router
from backend.drama.pipeline import load_pipeline
from backend.drama.pipeline_runs import RUN_KIND
from test_drama_run_recovery import memory_database


def app_for(database):
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(db=database, config={})))
    return app


def post(client, path, **payload):
    response = client.post('/api/drama-mcp/' + path, json={'conversation': 'driver', **payload})
    assert response.status_code == 200
    return response.json()


def ok(reply):
    assert reply.get('ok'), reply
    return reply['data']


@pytest.fixture
def script_setup():
    engine, database = memory_database()
    definition = load_pipeline().export()
    plan = definition['production']['script']
    root = Path(__file__).resolve().parents[1] / 'doc/版本/v1.6.2/提示词/剧本'
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '合成剧本', 'format': '横屏'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, parent='project', id='episode')
        database.add(db, 'drama_source_document', {
            'title': '测试原文', 'revision': 1, 'line_count': 16, 'body': '\n'.join('甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳'),
        }, parent='project', id='source')
        for step in definition['steps']:
            if step['id'] in (plan['step'], plan['review']):
                for title in step['rules']:
                    database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                             'body': (root / (title + '.md')).read_text(encoding='utf8')})
    try:
        with TestClient(app_for(database)) as client:
            opened = ok(post(client, 'director-run/start', project_id='project', episode_id='episode',
                             source_document_id='source', start=1, end=16, stage='script',
                             request_id='script-early-stages'))
            run_id = opened['run_id']
            with database.transaction() as db:
                ids = [item['id'] for item in db.get(Entity, run_id).data['tasks']]
            yield database, client, run_id, ids
    finally:
        engine.dispose()


def script_batch(packet, written, *, complete=False):
    scope = packet['scope']
    return {'script': f'场{scope["start"]}\n△ {written}', 'start': scope['start'],
            'end': scope['end'] - 1 if complete else scope['end'], 'episode_complete': complete,
            'handoff': {'实际接续': written}}


def task_result(call, action, packet, result):
    return call(action, task_id=packet['task_id'], agent=packet['agent'], result=result)


def test_script_recovers_previous_receipt_and_frozen_context_across_reassignment(script_setup):
    database, client, run_id, ids = script_setup
    base = 'director-run/' + run_id + '/'
    call = lambda action, **payload: post(client, base + action, **payload)
    assert call('claim', task_id=ids[1])['error']['reason_code'] == 'PREVIOUS_SCRIPT_BATCH_PENDING'
    first = ok(call('claim', task_id=ids[0]))
    source = first['inputs']['source']
    assert source['lines'] == len(source['content'].split('\n')) == first['scope']['end']
    assert not source['at_end'] and source['next_start'] == source['end'] + 1
    assert source['sha256'] == hashlib.sha256(source['content'].encode('utf8')).hexdigest()
    a = script_batch(first, '书递到甲手上')
    receipt = ok(task_result(call, 'submit', first, a))
    assert ok(task_result(call, 'submit', first, a))['receipt_id'] == receipt['receipt_id']
    second = ok(call('claim', task_id=ids[1]))
    ok(call('fail', task_id=ids[1], agent=second['agent'], reason_kind='disconnect', error='合成断线'))
    with TestClient(app_for(database)) as cold_client:
        cold = lambda action, **payload: post(cold_client, base + action, **payload)
        assert ok(cold('resume', task_id=ids[1]))['status'] == 'running'
        full = ok(cold('claim', task_id=ids[1], full_context=True))
        assert full['inputs']['previous_handoff'] == a['handoff']
        invite = ok(cold('claim', task_id=ids[1], reassign_display_name='接续编剧',
                         confirm_required=True, reason='前一会话无法使用'))
        confirmation = ok(cold('confirm_reassign', conversation='new-script-author',
                               pending_id=invite['reassign_pending']['pending_id']))
        assigned = confirmation['task']
        assert assigned['agent'] == 'new-script-author'
        assert assigned['inputs']['previous_handoff'] == a['handoff']
        assert assigned['inputs']['previous_handoff_ref']['receipt_id'] == receipt['receipt_id']
        item = 'document:previous_script_handoff'
        assert item in {material['id'] for material in assigned['materials']}
        material = ok(cold('material', task_id=ids[1], agent=assigned['agent'], material_id=item))
        assert a['handoff']['实际接续'] in material['content']
        b = script_batch(assigned, '书由甲放进柜中', complete=True)
        assert task_result(cold, 'submit', second, b).get('isError')
        receipt_b = ok(task_result(cold, 'submit', assigned, b))

    groups = []
    while True:
        view = ok(call('snapshot'))
        work = ok(call('claim', task_id=view['active'][0]['task_id']))
        if work['phase'] == 'production_release':
            assert work['agent'] == assigned['agent']
            ok(task_result(call, 'submit', work, {'self_checked': True, 'resolutions': {}}))
            break
        assert work['phase'] == 'production_review'
        candidate = ok(call('material', task_id=work['task_id'], agent=work['agent'], material_id='candidate'))
        assert '书递到甲手上' in candidate['content'] and '书由甲放进柜中' in candidate['content']
        clause = work['clause']
        groups.append(clause['number'])
        result = {'clause': clause['number'], 'verdict': 'pass', 'reason': '已回读两批候选',
                  'issues': [], 'clauses': [{'number': number, 'verdict': 'pass', 'reason': '与冻结稿相符'}
                                             for number in clause['numbers']]}
        assert call('submit', task_id=work['task_id'], agent=assigned['agent'], result=result).get('isError')
        ok(task_result(call, 'submit', work, result))
        assert len(groups) <= 3
    finished = ok(call('snapshot'))
    assert set(groups) == {'A', 'B', 'C'} and finished['status'] == 'released'
    assert [item['receipt_id'] for item in finished['receipts'][:2]] == [receipt['receipt_id'], receipt_b['receipt_id']]
    with database.transaction() as db:
        stored = db.get(Entity, finished['documents']['script']['id'])
        assert stored.data['adopted_source']['end'] == b['end']
        assert stored.data['source_next_start'] == b['end'] + 1
        remaining = db.get(Entity, run_id).data['tasks'][2:]
        assert all(task['state'] == 'unused' for task in remaining if task['phase'] == 'production')


@pytest.mark.parametrize('change', ['original-source', 'old-accepted-batch'])
def test_script_conflict_is_readable_before_signing_and_does_not_change_receipts(script_setup, change):
    database, client, run_id, ids = script_setup
    path = 'director-run/' + run_id + '/'
    call = lambda action, **payload: post(client, path + action, **payload)
    first = ok(call('claim', task_id=ids[0]))
    first_body = script_batch(first, '已经收第一批')
    receipt = ok(task_result(call, 'submit', first, first_body))
    next_packet = ok(call('claim', task_id=ids[1]))
    with database.transaction() as db:
        if change == 'original-source':
            source = db.get(Entity, 'source')
            database.change(source, {**source.data, 'revision': 2, 'body': '新行\n' + source.data['body']})
            reason = 'SCRIPT_SOURCE_VERSION_CHANGED'
        else:
            run = db.get(Entity, run_id)
            data = deepcopy(run.data)
            data['tasks'][0]['result']['end'] += 1
            database.change(run, data)
            reason = 'RECEIVED_SCRIPT_CONFLICT'
    for action in ('check', 'stage', 'submit'):
        result = task_result(call, action, next_packet, script_batch(next_packet, '下一批'))
        assert result['isError'] and result['error']['reason_code'] == reason, result
    assert call('claim', task_id=ids[1], full_context=True)['error']['reason_code'] == reason
    if change == 'original-source':
        assert ok(task_result(call, 'check', first, first_body))['receipt']['receipt_id'] == receipt['receipt_id']
        assert ok(task_result(call, 'submit', first, first_body))['receipt_id'] == receipt['receipt_id']
    snapshot = ok(call('snapshot'))
    assert [item['receipt_id'] for item in snapshot['receipts']] == [receipt['receipt_id']]
    assert not snapshot['documents']


def test_cold_later_director_review_can_read_exact_frozen_material():
    engine, database = memory_database()
    data = {
        'conversation': 'director-driver', 'request': {'episode_id': 'episode'}, 'adopted': {'revision': 4},
        'script': '冻结采用剧本', 'fingerprint': 'test',
        'production_context': {},
        'artistic': {'settings': {}, 'analysis_ref': {'id': 'analysis', 'revision': 2},
                     'plan': {'id': 'used-plan'}, 'text': {'id': 'used-artwork'}},
        'analysis': {'稿件': '采用分析 r2'}, 'draft': [{'导出版': '实际待审稿'}],
        'project': {'name': '测试剧'}, 'agents': {'director': 'writer'},
        'steps': {'design': {'rules': [], 'outputs': ['导演设计']},
                  'review': {'rules': [], 'instructions': '核对完整实际稿件'}},
        'rules': {}, 'policy': {'reviewer_capacity': 1},
        'dispatch': {'write': 'per_scene', 'review': 'per_segment'}, 'document_delivery': [],
        'tasks': [
            {'id': 'A-review', 'phase': 'review', 'agent': 'reviewer', 'state': 'received', 'order': 0},
            {'id': 'B-review', 'phase': 'review', 'agent': 'reviewer', 'state': 'running', 'order': 1,
             'claimed_at': 1, 'outputs': ['clause'], 'scope': None, 'name': 'B包',
             'clause': {'id': 'B', 'number': 'B', 'numbers': ['4.1'], 'body': '核对导演稿'}},
        ],
    }
    try:
        with database.transaction() as db:
            database.add(db, 'drama_project', {'name': '测试剧'}, id='project')
            database.add(db, RUN_KIND, data, status='running', parent='project', id='director-recovery-case')
        path = 'director-run/director-recovery-case/material'
        with TestClient(app_for(database)) as client:
            body = {'conversation': 'director-driver', 'task_id': 'B-review', 'agent': 'reviewer'}
            for key, expected in [
                ('candidate', '实际待审稿'), ('document:director_analysis', '采用分析 r2'),
                ('document:artistic_plan', 'used-plan'), ('document:artistic_text', 'used-artwork'),
            ]:
                material = ok(post(client, path, **body, material_id=key))
                assert expected in material['content']
            assert post(client, path, **{**body, 'agent': 'stranger'}, material_id='candidate').get('isError')
    finally:
        engine.dispose()
