"""策划下独立提示词、历史来源映射及文字差异检查；不判断真实视频效果。"""
import copy
import hashlib
import json
import threading
import time

from pydantic import Field

from .database import Entity, dump, uid
from .schemas import Strict
from .h3_validation import errors as h3_errors


class PromptEdit(Strict):
    model_config = {'extra': 'forbid', 'str_strip_whitespace': False}
    version: int = Field(ge=1, strict=True)
    content: str = Field(max_length=20000)


class PromptCheck(Strict):
    version: int = Field(ge=1, strict=True)
    repair: bool = False


class BulkItem(Strict):
    id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)


class BulkCheck(Strict):
    items: list[BulkItem] = Field(min_length=1, max_length=100)


def valid_check(card):
    check = card.data.get('prompt_check', {})
    return check.get('status') in ('passed', 'issues') and check.get('fingerprint') == fingerprint(card)


def start_bulk(planning, batch_id, value):
    with planning.service.lock, planning.service.db.transaction() as db:
        planning.service.unlocked(db)
        batch = planning.batch(db, batch_id, True)
        planning.same_scene(db, batch)
        if len({item.id for item in value.items}) != len(value.items):
            raise ValueError('批量检查不能重复选择同一策划')
        if any(r.status == 'working' for r in planning.service.db.list(db, 'planning_check_batch')):
            raise ValueError('已有批量检查正在处理，请等待完成')
        items, skipped = [], []
        for item in value.items:
            card = planning.entity(db, item.id, 'planning_card')
            if card.parent != batch_id or card.version != item.version or card.status == 'discarded':
                raise ValueError('选择范围或版本已变化，请刷新')
            ensure(planning, db, card)
            if valid_check(card):
                skipped.append(card.id)
            else:
                items.append({'id': card.id, 'version': card.version})
        row = planning.service.db.add(db, 'planning_check_batch', {
            'items': items, 'skipped': skipped, 'results': []}, 'working' if items else 'completed', batch_id)
        result = dump(row)
        if not items:
            return result
        worker = threading.Thread(target=run_bulk, args=(planning, row.id), daemon=True)
        planning.workers.add(worker)
    worker.start()
    return result


def run_bulk(planning, batch_job_id):
    try:
        with planning.service.db.transaction() as db:
            items = copy.deepcopy(db.get(Entity, batch_job_id).data['items'])
        for item in items:
            if planning.closed:
                return
            try:
                with planning.service.db.transaction() as db:
                    card = planning.entity(db, item['id'], 'planning_card')
                    if valid_check(card):
                        result = {'id': card.id, 'status': 'skipped'}
                    else:
                        result = None
                if result is None:
                    job = start_check(planning, item['id'], PromptCheck(version=item['version']))
                    while not planning.closed:
                        with planning.service.db.transaction() as db:
                            row = db.get(Entity, job['job_id'])
                            if row.status != 'working':
                                result = {'id': item['id'], 'status': row.status, 'error': row.data.get('error')}
                                break
                        threading.Event().wait(.1)
                if planning.closed:
                    return
            except ValueError as exc:
                result = {'id': item['id'], 'status': 'failed', 'error': str(exc)}
            with planning.service.lock, planning.service.db.transaction() as db:
                row = db.get(Entity, batch_job_id)
                planning.service.db.change(row, {**row.data, 'results': [*row.data['results'], result]})
        with planning.service.lock, planning.service.db.transaction() as db:
            row = db.get(Entity, batch_job_id)
            planning.service.db.change(row, status='completed')
    finally:
        with planning.service.lock:
            planning.workers.discard(threading.current_thread())


class Variant(Strict):
    model_config = {'extra': 'forbid', 'str_strip_whitespace': False}
    id: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=20000)


class Verdict(Strict):
    id: str = Field(min_length=1, max_length=64)
    passed: bool = Field(strict=True)
    reason: str = Field(min_length=1, max_length=2000)


class CheckResult(Strict):
    checks: list[Verdict] = Field(min_length=1, max_length=100)
    repairs: list[Variant] = Field(default_factory=list, max_length=100)


def ensure(planning, db, card):
    """幂等按原文迁移；当前稿为提示词1，不同旧稿按真实成品来源保留。"""
    if 'prompts' in card.data:
        return card.data['prompts']
    current = card.data.get('script', {})
    prompts = [{'id': 'prompt-1', 'name': '提示词1', 'content': current.get('prompt', ''),
                'revision': 1, 'source_revisions': [card.data.get('script_revision', 1)]}]
    sources = {r.data.get('script_revision'): r.data.get('script', {}).get('prompt', '')
               for r in planning.service.db.list(db, 'planning_revision', card.id)}
    # 启动时也保留尚在队列的旧稿来源，避免将旧任务当成当前稿。
    for job in planning.service.db.list(db, 'comfy_job', card.id):
        sources[job.data.get('script_revision')] = job.data.get('snapshot', {}).get('script', {}).get('prompt', '')
    used = {r.data.get('script_revision') for r in planning.service.db.list(db, 'planning_asset', card.id)}
    used.update(r.data.get('script_revision') for r in planning.service.db.list(db, 'comfy_job', card.id))
    for revision in sorted(x for x in used if x is not None):
        if revision == card.data.get('script_revision', 1):
            continue
        content = sources.get(revision)
        existing = next((p for p in prompts if content is not None and p['content'] == content), None)
        if existing:
            existing['source_revisions'].append(revision)
        else:
            prompts.append({'id': f'history-{revision}', 'name': f'历史提示词{len(prompts)+1}',
                            'content': content or '', 'revision': 1, 'source_revisions': [revision],
                            'source_missing': content is None})
    planning.service.db.change(card, {**card.data, 'prompts': prompts,
                                     'prompt_check': {'status': 'unchecked'}})
    return prompts


def selected(planning, db, card, prompt_id=None):
    prompts = ensure(planning, db, card)
    prompt = next((p for p in prompts if p['id'] == (prompt_id or prompts[0]['id'])), None)
    if prompt is None:
        raise ValueError('提示词不存在，请刷新')
    return prompt


def link_prompt(planning, db, card, link):
    prompts = ensure(planning, db, card)
    return link.data.get('prompt_version_id') or next((p['id'] for p in prompts
        if link.data.get('script_revision') in p.get('source_revisions', [])), prompts[0]['id'])


def fingerprint(card):
    # 公共字段及所有提示词共同决定差异检查结论，状态及视频数量不影响。
    return hashlib.sha256(json.dumps({'check_rules': 'audio-consistency-v1', 'script': card.data['script'], 'prompts': [
        {k: p[k] for k in ('id', 'content', 'revision')} for p in card.data['prompts']]},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def linked_videos(planning, db, card, prompt_id):
    """按生产同一解析规则统计该提示词仍关联、未移除的视频数量。"""
    count = 0
    for link in planning.service.db.list(db, 'planning_asset', card.id):
        asset = db.get(Entity, link.data.get('asset_id'))
        if asset is None or asset.status == 'removed':
            continue
        if link_prompt(planning, db, card, link) == prompt_id:
            count += 1
    return count


def remove(planning, card_id, version, prompt_id):
    """删除没有关联视频的提示词，并保留其余提示词及首条同步关系。"""
    from .comfy_queue import assert_card_editable
    with planning.service.lock, planning.service.db.transaction() as db:
        planning.service.unlocked(db)
        card = planning.entity(db, card_id, 'planning_card')
        batch = planning.batch(db, card.parent, True)
        planning.same_scene(db, batch)
        if card.version != version or card.status == 'discarded':
            raise ValueError('策划已变化或已废弃，请刷新')
        assert_card_editable(db, card.id)
        prompts = ensure(planning, db, card)
        if not any(p['id'] == prompt_id for p in prompts):
            raise ValueError('提示词不存在，请刷新')
        if len(prompts) <= 1:
            raise ValueError('每份策划至少保留一条提示词；仅有一条时请直接编辑')
        if linked_videos(planning, db, card, prompt_id):
            raise ValueError('该提示词仍有关联视频，不能删除；请先删除这些视频')
        remaining = [p for p in prompts if p['id'] != prompt_id]
        planning.service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
        planning.service.db.change(card, {**card.data, 'prompts': remaining,
            'script': {**card.data['script'], 'prompt': remaining[0]['content']},
            'prompt_check': {'status': 'unchecked'}}, 'draft')
        return dump(card)


def edit(planning, card_id, value, prompt_id=None):
    from .comfy_queue import assert_card_editable
    with planning.service.lock, planning.service.db.transaction() as db:
        planning.service.unlocked(db)
        card = planning.entity(db, card_id, 'planning_card')
        batch = planning.batch(db, card.parent, True)
        planning.same_scene(db, batch)
        if card.version != value.version or card.status == 'discarded':
            raise ValueError('策划已变化或已废弃，请刷新')
        assert_card_editable(db, card.id)
        ensure(planning, db, card)
        planning.service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
        prompts = copy.deepcopy(card.data['prompts'])
        if prompt_id:
            prompt = next((p for p in prompts if p['id'] == prompt_id), None)
            if prompt is None:
                raise ValueError('提示词不存在')
            prompt.update(content=value.content, revision=prompt['revision'] + 1)
        else:
            if len(prompts) >= 100:
                raise ValueError('每份策划最多100条提示词')
            prompts.append({'id': uid(), 'name': f'提示词{len(prompts)+1}', 'content': value.content,
                            'revision': 1, 'source_revisions': []})
        script = {**card.data['script'], 'prompt': prompts[0]['content']}
        planning.service.db.change(card, {**card.data, 'script': script, 'prompts': prompts,
                                         'prompt_check': {'status': 'unchecked'}}, 'draft')
        return dump(card)


CHECK_INSTRUCTION = '''【本次提示词差异检查执行协议】
本次只执行文字检查，以下返回结构覆盖普通策划JSON外包装，不生成视频、不改公共策划字段。
检查同一策划全部prompts是否符合共同名称、用途、说明、情绪、首尾姿态和时长；整体动作相近，但各提示词须有可辨别、克制且适合该策划的动作差异，例如挥手幅度、节奏或次数差异。只换措辞、随机种子或无实际动作变化不算差异；不可为了不同而改变首尾、长度、人物、场景、主动作或稳定/禁乐/无对白规则。只有一条时检查其符合策划即可。
同时检查声音文字一致性：has_original_audio=false时，逐条核对overall_soundscape及动作段，不得要求可听见的人物、环境、接触或特效声；须明确全时段静音。常规、待机、衔接及对口型底素材不得暗含可听见的呼吸、叹气、喘息、哼声等人物发声。确需人物反应例外必须与用途、person类型及声音描述一致。无声回应分类不等于无原声，“仅静音”不等于无原声；只写No dialogue或No background music也不等于静音。发现冲突passed=false并指出具体声音词及字段，修复仅改冲突局部，不擅改公共字段或其他条目；不得把文字通过说成实际声音已试听。
逐条返回checks，每个id恰好一次：{"checks":[{"id":"原提示词id","passed":true,"reason":"中文具体判断，说明差异或问题"}],"repairs":[]}。
repair=false时repairs必须为空。repair=true时仅允许在repairs中返回此前checks明确未通过的id和完整content；保留其他提示词原文，只局部修正问题部分，不重写无关规则。修复后程序另发一次纯检查，不能以自修复代替检查。
不得声称已看视频或实际动作效果已经验收；这是文字意图检查。无法判断时passed=false并说明。
'''

# 只补充本次三阶段的执行边界，不重写既有检查规则或用户模板。
CHECK_INSTRUCTION += "\n阶段补充：check_phase=initial_check为首次检查，repair为仅修复此前失败条目，independent_recheck为针对当前完整正文的独立纯检查。独立复检不沿用前次判定，不以旧failed_ids或previous_checks代替重新判断。script.prompt与prompts第一条是同一份当前正文；修复后两处同步，公共字段保持原样。只按checks/repairs协议交付，不调用普通策划或生成工具。"


def start_check(planning, card_id, value):
    from .prompts import current
    with planning.service.lock, planning.service.db.transaction() as db:
        planning.service.unlocked(db)
        card = planning.entity(db, card_id, 'planning_card')
        batch = planning.batch(db, card.parent, True)
        planning.same_scene(db, batch)
        if card.version != value.version or card.status == 'discarded':
            raise ValueError('策划已变化或已废弃，请刷新')
        from .comfy_queue import assert_card_editable
        assert_card_editable(db, card.id)
        ensure(planning, db, card)
        if any(b.status == 'working' for b in planning.service.db.list(db, 'planning_batch')):
            raise ValueError('已有策划模型请求正在处理，请稍后重试')
        info = planning.entity(db, 'llm', 'service')
        if not planning.service.simulation and not all(info.data.get(k) for k in ('endpoint', 'model', 'key_ref')):
            raise ValueError('请先配置策划大模型')
        template = current(db, 'planning')
        snapshot = copy.deepcopy(card.data)
        avatar = planning.service.avatar(db, batch.data['avatar_id'])
        scene_id = batch.data.get('scene_id', '')
        scene = db.get(Entity, scene_id).data if scene_id else avatar.data.get('legacy_scene', {})
        context = {'brief': batch.data['brief'], 'persona': avatar.data.get('persona', ''),
                   'avatar': {'id': avatar.id, 'name': avatar.data.get('name', ''), 'persona': avatar.data.get('persona', '')},
                   'scene': {k: scene.get(k, '') for k in ('name', 'appearance', 'background')},
                   'poses': [{'id': p.id, 'name': p.data.get('name', ''), 'description': batch.data['brief'].get('pose_notes', {}).get(p.id) or p.data.get('description', '')}
                             for p in planning.service.db.list(db, 'pose')
                             if p.id in (card.data['script']['start'], card.data['script']['end'])]}
        job = planning.service.db.add(db, 'planning_job', {'mode': 'prompt_check', 'card_id': card.id,
            'prompt_content': template['content'] + '\n\n' + CHECK_INSTRUCTION,
            'prompt_version': template['prompt_version'], 'snapshot': snapshot,
            'context': context, 'prompt_simulation': planning.service.simulation,
            'provider': info.data.get('provider'), 'model': info.data.get('model'),
            'repair': value.repair, 'simulation': planning.service.simulation,
            'request_timeout_seconds': planning.service.config['models']['llm'].get('planning_timeout_seconds', 120)},
            'working', batch.id)
        planning.service.db.change(card, {**card.data, 'prompt_check': {
            'status': 'checking', 'job_id': job.id, 'fingerprint': fingerprint(card)}})
        planning.service.db.change(batch, {**batch.data, 'error': ''}, 'working')
        worker = threading.Thread(target=run_check, args=(planning, card.id, batch.id, job.id,
            copy.deepcopy(info.data)), daemon=True)
        planning.workers.add(worker)
    worker.start()
    return {'job_id': job.id}


def run_check(planning, card_id, batch_id, job_id, config):
    from .adapters import DeepSeek, ModelRequestError, ContextBudgetError
    attempts = []
    try:
        with planning.service.db.transaction() as db:
            job = copy.deepcopy(db.get(Entity, job_id).data)
        snapshot = job['snapshot']
        context = {**job.get('context', {}), 'script': snapshot['script'], 'prompts': snapshot['prompts'], 'repair': False}
        deadline = time.monotonic() + job['request_timeout_seconds']
        # 检查 -> 按失败结果修复 -> 独立复检；网络失败不重试。
        for phase in range(3 if job['repair'] else 1):
            if planning.closed:
                return
            context['check_phase'] = ('initial_check', 'repair', 'independent_recheck')[phase]
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                raise ModelRequestError('LLM_REQUEST_TIMEOUT', '文字检查/修复/复检总等待超时，未自动重试')
            messages = [{'role': 'system', 'content': job['prompt_content']},
                        {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}]
            with planning.service.lock, planning.service.db.transaction() as db:
                row = db.get(Entity, job_id)
                planning.service.db.change(row, {**row.data, 'prompt_messages': messages, 'attempts': attempts})
            if planning.service.simulation:
                result = CheckResult(checks=[Verdict(id=p['id'], passed=False,
                    reason='模拟模式不判断真实语义，请使用真实策划模型检查') for p in context['prompts']])
            else:
                raw = DeepSeek(config['endpoint'], config['model'], planning.service.vault.get(config['key_ref']),
                    request_timeout=remaining).structured(job['prompt_content'], context,
                    planning.service.config['models']['llm'].get('input_budget_bytes', 32000))
                result = CheckResult.model_validate(raw)
            ids = {p['id'] for p in context['prompts']}
            if {c.id for c in result.checks} != ids or len(result.checks) != len(ids):
                raise ValueError('检查结果必须逐一覆盖全部提示词，且不能重复')
            for verdict in result.checks:
                content = next(p['content'] for p in context['prompts'] if p['id'] == verdict.id)
                issues = h3_errors(content, snapshot['script']['target_seconds'])
                if issues:
                    verdict.passed = False
                    verdict.reason = '程序结构/时长校验未通过：' + '；'.join(issues[:4])
            failed = {c.id for c in result.checks if not c.passed}
            if result.repairs and not context['repair']:
                raise ValueError('纯检查不得修改提示词')
            seen = set()
            for fix in result.repairs:
                if fix.id not in context.get('failed_ids', []) or fix.id in seen:
                    raise ValueError('只能修复上一轮检查失败的提示词，且不能重复')
                seen.add(fix.id)
                issues = h3_errors(fix.content, snapshot['script']['target_seconds'])
                if issues:
                    raise ValueError('修复提示词结构或时长校验失败：' + '；'.join(issues[:4]))
                next(p for p in context['prompts'] if p['id'] == fix.id)['content'] = fix.content
            attempts.append({'phase': phase, 'result': result.model_dump()})
            if phase == 0 and failed and job['repair'] and not planning.service.simulation:
                context.update(repair=True, failed_ids=list(failed), previous_checks=[c.model_dump() for c in result.checks])
                continue
            if phase == 1:
                context['repair'] = False
                context['script'] = {**context['script'], 'prompt': context['prompts'][0]['content']}
                context.pop('previous_checks', None)
                context.pop('failed_ids', None)
                continue
            break
        with planning.service.lock, planning.service.db.transaction() as db:
            if planning.closed:
                return
            card = planning.entity(db, card_id, 'planning_card')
            batch = planning.entity(db, batch_id, 'planning_batch')
            if fingerprint(card) != card.data['prompt_check']['fingerprint']:
                raise ValueError('检查期间提示词已变化，结果已丢弃')
            prompts = copy.deepcopy(card.data['prompts'])
            changed = False
            for prompt in prompts:
                content = next(p['content'] for p in context['prompts'] if p['id'] == prompt['id'])
                if content != prompt['content']:
                    prompt.update(content=content, revision=prompt['revision'] + 1)
                    changed = True
            if changed:
                planning.service.db.add(db, 'planning_revision', copy.deepcopy(card.data), 'saved', card.id)
            data = {**card.data, 'prompts': prompts,
                    'script': {**card.data['script'], 'prompt': prompts[0]['content']}}
            planning.service.db.change(card, data)
            planning.service.db.change(card, {**card.data, 'prompt_check': {
                'status': 'passed' if not failed else 'issues', 'results': [c.model_dump() for c in result.checks],
                'fingerprint': fingerprint(card), 'checked_at': time.time(), 'job_id': job_id,
                'simulation': planning.service.simulation}})
            planning.service.db.change(batch, {**batch.data, 'error': ''}, 'open')
            row = db.get(Entity, job_id)
            planning.service.db.change(row, {**row.data, 'attempts': attempts}, 'completed')
    except Exception as exc:
        if not planning.closed:
            with planning.service.lock, planning.service.db.transaction() as db:
                card, batch, row = db.get(Entity, card_id), db.get(Entity, batch_id), db.get(Entity, job_id)
                reason = str(exc)[:500] if type(exc) is ValueError or isinstance(exc, (ModelRequestError, ContextBudgetError)) else '文字检查请求失败，请检查模型连接或返回格式；未自动重试'
                if card:
                    planning.service.db.change(card, {**card.data, 'prompt_check': {'status': 'failed', 'error': reason, 'job_id': job_id}})
                if batch:
                    planning.service.db.change(batch, {**batch.data, 'error': reason}, 'open')
                if row:
                    planning.service.db.change(row, {**row.data, 'error': reason, 'attempts': attempts,
                        'error_code': ('CONTEXT_BUDGET_EXCEEDED' if isinstance(exc, ContextBudgetError)
                                       else getattr(exc, 'code', 'CHECK_RESULT_INVALID'))}, 'failed')
    finally:
        with planning.service.lock:
            planning.workers.discard(threading.current_thread())
