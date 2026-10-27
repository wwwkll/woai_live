"""多提示词来源、数量补齐、后台检查及修复复检的隔离验证。"""
import copy
import json
import time
import pytest

from backend.database import Entity
from backend.comfy_queue import Enqueue
from backend.planning_variants import fingerprint
from test_core import client, edge
from test_planning import confirmed, detail, wait
from test_comfyui import queue


def current(client, card):
    return client.get('/api/planning/cards', params={'avatar_id': 'avatar'}).json()['items'][0]


def add_prompt(client, card, content=None):
    card = current(client, card)
    response = client.post(f"/api/planning/cards/{card['id']}/prompts", json={
        'version': card['version'], 'content': content or card['script']['prompt'] + '\n'})
    assert response.status_code == 200, response.text
    return response.json()


def test_independent_edit_invalidates_check_preserves_common_fields_and_history(client):
    batch, card = confirmed(client)
    card = add_prompt(client, card)
    original = copy.deepcopy(card)
    prompt = card['prompts'][1]
    response = client.put(f"/api/planning/cards/{card['id']}/prompts/{prompt['id']}",
        json={'version': card['version'], 'content': prompt['content'] + ' A smaller wave.'})
    assert response.status_code == 200, response.text
    changed = response.json()
    assert changed['script'] == original['script']
    assert changed['prompts'][0] == original['prompts'][0]
    assert changed['prompts'][1]['revision'] == 2
    assert changed['prompt_check']['status'] == 'unchecked'
    stale = client.put(f"/api/planning/cards/{card['id']}/prompts/{prompt['id']}",
        json={'version': card['version'], 'content': 'stale'})
    assert stale.status_code == 409
    assert client.get(f"/api/planning/cards/{card['id']}/revisions").json()


def test_queue_separates_prompts_and_freezes_the_selected_text(queue, client):
    _, card = confirmed(client)
    card = add_prompt(client, card, current(client, card)['script']['prompt'].replace('subtle', 'gentle'))
    jobs = []
    for prompt in card['prompts']:
        jobs.append(queue.enqueue(card['id'], Enqueue(version=card['version'],
            prompt_version_id=prompt['id'], batch_size=2), prompt['id'])['job_id'])
    with client.service.db.transaction() as db:
        rows = [db.get(Entity, job) for job in jobs]
        assert [r.data['snapshot']['script']['prompt'] for r in rows] == [p['content'] for p in card['prompts']]
        assert all(r.data['batch_size'] == 2 for r in rows)
    assert len(queue.snapshot()['queued']) == 2


def test_generate_to_counts_each_prompt_excludes_removed_failed_reverse_and_is_idempotent(queue, client):
    _, card = confirmed(client)
    card = add_prompt(client, card)
    first, second = card['prompts']
    with client.service.db.transaction() as db:
        obj = db.get(Entity, 'a').data['object']
        for index, (pid, status, reverse) in enumerate([
                (first['id'], 'available', False), (first['id'], 'available', False),
                (first['id'], 'removed', False), (first['id'], 'failed', False),
                (first['id'], 'available', True)]):
            asset_id = f'variant-video-{index}'
            data = {k: v for k, v in edge(object=obj).items() if k not in ('id', 'version', 'status')}
            if reverse:
                data['reverse_job'] = 'reverse-task'
            client.service.db.add(db, 'asset', data, status, id=asset_id)
            client.service.db.add(db, 'planning_asset', {'asset_id': asset_id,
                'script_revision': card['script_revision'], 'prompt_version_id': pid}, 'review', card['id'])
    request = Enqueue(version=card['version'], prompt_version_id=first['id'], target_count=3)
    one = queue.enqueue(card['id'], request, 'top-up-one')
    assert one['batch_size'] == 1
    assert queue.enqueue(card['id'], request, 'top-up-one') == one
    two = queue.enqueue(card['id'], Enqueue(version=card['version'],
        prompt_version_id=second['id'], target_count=3), 'top-up-two')
    assert two['batch_size'] == 3


def test_generate_to_skips_at_target_and_import_freezes_prompt_origin(queue, client):
    _, card = confirmed(client)
    card = add_prompt(client, card)
    prompt = card['prompts'][1]
    planning = client.app.state.planning
    exported = planning.export(card['id'], prompt['id'])
    assert exported['prompt_version_id'] == prompt['id']
    assert exported['script']['prompt'] == prompt['content']
    imported = planning.import_batch(card['id'], 'manual-second', card['version'], prompt['id'])
    with client.service.db.transaction() as db:
        batch = db.get(Entity, imported['batch_id'])
        assert batch.data['prompt_version_id'] == prompt['id']
        assert batch.data['planning_script']['prompt'] == prompt['content']
        obj = db.get(Entity, 'a').data['object']
        client.service.db.add(db, 'asset', {'object': obj}, 'available', id='enough')
        client.service.db.add(db, 'planning_asset', {'asset_id': 'enough',
            'script_revision': card['script_revision'], 'prompt_version_id': prompt['id']}, 'review', card['id'])
    card = current(client, card)
    result = queue.enqueue(card['id'], Enqueue(version=card['version'],
        prompt_version_id=prompt['id'], target_count=1), 'already-enough')
    assert result == {'job_id': None, 'batch_size': 0, 'skipped': True}
    assert not queue.snapshot()['queued']


def configure_checker(client, monkeypatch, handler):
    client.service.simulation = False
    monkeypatch.setattr(client.service.vault, 'get', lambda _: 'test-only')
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'llm')
        client.service.db.change(row, {**row.data, 'provider': 'deepseek', 'endpoint': 'http://test.invalid', 'model': 'fake', 'key_ref': 'test'})
    monkeypatch.setattr('backend.adapters.DeepSeek.structured', handler)


def check(client, batch, card, repair=False):
    card = current(client, card)
    response = client.post(f"/api/planning/cards/{card['id']}/prompt-check",
        json={'version': card['version'], 'repair': repair})
    assert response.status_code == 200, response.text
    wait(client, batch['id'])
    return current(client, card)


def test_checker_repairs_failed_only_then_runs_independent_check(client, monkeypatch):
    batch, card = confirmed(client)
    card = add_prompt(client, card)
    before = copy.deepcopy(card)
    calls = []
    def model(self, system, context, budget):
        assert 'has_original_audio=false' in system
        assert '声音文字一致性' in system
        calls.append(copy.deepcopy(context))
        bad = context['prompts'][1]['id']
        checks = [{'id': p['id'], 'passed': len(calls) == 3 or p['id'] != bad,
                   'reason': '动作细节已区分' if len(calls) == 3 else '动作差异不足'} for p in context['prompts']]
        repairs = [{'id': bad, 'content': context['prompts'][1]['content'].replace('subtle', 'gentle') + '\n'}] if context['repair'] else []
        # 文稿主体结构保留，仅在动作字段内局部增加变体要求。
        if repairs:
            repairs[0]['content'] = repairs[0]['content'].replace('integrated_multimodal_description:',
                'integrated_multimodal_description: Use a slightly wider hand wave. ', 1)
        return {'checks': checks, 'repairs': repairs}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card, True)
    assert [c['repair'] for c in calls] == [False, True, False]
    assert checked['prompt_check']['status'] == 'passed'
    assert checked['prompts'][0] == before['prompts'][0]
    assert checked['prompts'][1]['revision'] == 2
    assert checked['script'] == before['script']


def test_check_failure_and_single_recheck(client, monkeypatch):
    batch, card = confirmed(client)
    calls = []
    def model(self, system, context, budget):
        calls.append(1)
        return {'checks': [{'id': p['id'], 'passed': True, 'reason': '符合共同策划'} for p in context['prompts']]}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card)
    assert checked['prompt_check']['status'] == 'passed'
    checked = check(client, batch, checked)
    assert len(calls) == 2
    def failure(*args):
        raise TimeoutError('test transport failure')
    monkeypatch.setattr('backend.adapters.DeepSeek.structured', failure)
    assert check(client, batch, checked)['prompt_check']['status'] == 'failed'


def test_bulk_skips_checked_including_issues_but_checks_modified_again(client, monkeypatch):
    batch, card = confirmed(client)
    calls = []
    def model(self, system, context, budget):
        calls.append(1)
        return {'checks': [{'id': p['id'], 'passed': False, 'reason': '动作差异不足'} for p in context['prompts']]}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card)
    response = client.post(f"/api/planning/batches/{batch['id']}/prompt-check", json={
        'items': [{'id': card['id'], 'version': checked['version']}]})
    assert response.status_code == 200, response.text
    assert response.json()['skipped'] == [card['id']]
    changed = add_prompt(client, card)
    response = client.post(f"/api/planning/batches/{batch['id']}/prompt-check", json={
        'items': [{'id': card['id'], 'version': changed['version']}]})
    assert response.status_code == 200, response.text
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = detail(client, batch['id'])['prompt_check_batches'][-1]
        if job['status'] != 'working':
            break
        time.sleep(.02)
    assert job['status'] == 'completed'
    assert len(calls) == 2


def test_legacy_migration_keeps_different_historical_source_and_is_idempotent(client):
    _, card = confirmed(client)
    planning = client.app.state.planning
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        data = {k: v for k, v in row.data.items() if k not in ('prompts', 'prompt_check')}
        client.service.db.change(row, data)
        client.service.db.add(db, 'planning_revision', {'script_revision': 99,
            'script': {**data['script'], 'prompt': 'Original historical text'}}, 'saved', row.id)
        client.service.db.add(db, 'planning_asset', {'asset_id': 'a', 'script_revision': 99}, 'review', row.id)
    migrated = current(client, card)
    prompt_id = migrated['assets'][0]['prompt_version_id']
    assert next(p for p in migrated['prompts'] if p['id'] == prompt_id)['content'] == 'Original historical text'
    assert current(client, card)['version'] == migrated['version']


def test_auto_context_omits_only_prompt_text_duplicated_by_script(client, monkeypatch):
    from test_planning import turn
    batch, card = confirmed(client)
    card = add_prompt(client, card)
    contexts = []
    def model(self, system, context, budget):
        contexts.append(context)
        return {'reply': '仅讨论，不修改。', 'cards': []}
    configure_checker(client, monkeypatch, model)
    turn(client, batch['id'], 'auto', text='讨论当前策略')
    target = next(c for c in contexts[0]['cards'] if c['id'] == card['id'])
    assert target['script']['prompt']
    first = target['prompts'][0]
    assert first['id'] == 'prompt-1' and 'content' not in first
    assert target['prompts'][1]['content']
    turn(client, batch['id'], 'discuss', text='讨论')
    target = next(c for c in contexts[1]['cards'] if c['id'] == card['id'])
    assert target['prompts'][0]['content'] == card['script']['prompt']


@pytest.mark.parametrize('mode', ['auto', 'edit_one'])
def test_model_sees_status_and_changes_only_target_prompt(client, monkeypatch, mode):
    from test_planning import turn
    batch, card = confirmed(client)
    card = add_prompt(client, card)
    before = copy.deepcopy(card)
    contexts = []
    def model(self, system, context, budget):
        contexts.append(context)
        target = context['cards'][0]
        return {'reply': '只修改第二条提示词，尚未复检。', 'updates': [{
            'card_id': card['id'], 'version': target['version'], 'script': target['script'],
            'prompt_updates': [{'id': target['prompts'][1]['id'], 'content':
                target['prompts'][1]['content'].replace('integrated_multimodal_description:',
                    'integrated_multimodal_description: Use a slightly wider hand wave. ', 1)}]}]}
    configure_checker(client, monkeypatch, model)
    result = turn(client, batch['id'], mode, card if mode == 'edit_one' else None, text='只调整提示词2的挥手幅度')
    assert result['job']['status'] == 'completed', result['batch'].get('error')
    after = current(client, card)
    assert contexts[0]['cards'][0]['prompt_check']['status'] == 'unchecked'
    assert after['script_revision'] == before['script_revision']
    assert after['script'] == before['script']
    assert after['prompts'][0] == before['prompts'][0]
    assert after['prompts'][1]['revision'] == 2


def test_program_rejects_model_pass_for_wrong_duration(client, monkeypatch):
    batch, card = confirmed(client)
    card = current(client, card)
    prompt = card['prompts'][0]
    response = client.put(f"/api/planning/cards/{card['id']}/prompts/{prompt['id']}",
        json={'version': card['version'], 'content': 'Missing endpoints and duration'})
    assert response.status_code == 200
    def model(self, system, context, budget):
        return {'checks': [{'id': p['id'], 'passed': True, 'reason': '模型认为没问题'} for p in context['prompts']]}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, response.json())
    assert checked['prompt_check']['status'] == 'issues'
    assert '程序结构/时长校验' in checked['prompt_check']['results'][0]['reason']


def test_visible_page_numbers_follow_supplied_order_and_reject_foreign_ids(client):
    import json
    batch, card = confirmed(client)
    with client.service.db.transaction() as db:
        second = client.service.db.add(db, 'planning_card', copy.deepcopy(card), 'draft', batch['id'])
        second_id = second.id
    response = client.post(f"/api/planning/batches/{batch['id']}/messages", json={
        'text': '讨论本页第1条', 'mode': 'discuss', 'visible_card_ids': [second_id, card['id']]},
        headers={'Idempotency-Key': 'visible-order'})
    assert response.status_code == 200, response.text
    result = wait(client, batch['id'])
    context = json.loads(result['job']['prompt_messages'][1]['content'])
    assert context['visible_rows'] == [{'row_index': 1, 'card_id': second_id}, {'row_index': 2, 'card_id': card['id']}]
    for ids in ([card['id'], card['id']], ['foreign-card']):
        response = client.post(f"/api/planning/batches/{batch['id']}/messages", json={
            'text': '讨论', 'mode': 'discuss', 'visible_card_ids': ids}, headers={'Idempotency-Key': 'invalid-'+str(ids)})
        assert response.status_code == 409


def test_legacy_message_receipt_without_page_mapping_is_compatible(client):
    from backend.database import Receipt
    from backend.planning import Turn
    batch, _ = confirmed(client)
    turn = Turn(text='旧版请求', mode='discuss')
    with client.service.db.transaction() as db:
        request = turn.model_dump(exclude={'visible_card_ids'})
        db.add(Receipt(scope='planning:'+batch['id'], key='old-message', result={'request': request, 'job_id': 'original-job'}))
    assert client.app.state.planning.launch(batch['id'], turn, 'old-message') == {'job_id': 'original-job'}


def test_audio_check_rules_invalidate_previous_fingerprint():
    import hashlib
    import json
    from types import SimpleNamespace
    from backend.planning_variants import fingerprint, valid_check
    card = SimpleNamespace(data={'script': {'has_original_audio': False},
        'prompts': [{'id': 'prompt-1', 'content': 'unchanged', 'revision': 1}]})
    old = hashlib.sha256(json.dumps({'script': card.data['script'], 'prompts': card.data['prompts']},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    card.data['prompt_check'] = {'status': 'passed', 'fingerprint': old}
    assert not valid_check(card)
    card.data['prompt_check']['fingerprint'] = fingerprint(card)
    assert valid_check(card)
