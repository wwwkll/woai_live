"""Durable director execution and event-driven delivery to a bound Harness chat."""

import asyncio
import base64
from copy import deepcopy
import hashlib
import json
import re
import threading
import time
from collections import Counter, defaultdict
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from ..database import Entity
from . import pipeline_director as director_work
from . import pipeline_materials as materials
from .pipeline_images import image_batch_delivery
from .pipeline_production import (confirm_media, confirmed_inputs, director_parts, image_review_candidates, merge_storyboard, prepared_requests, production_batch, production_inputs,
                                  publish_production, scene_profile_inputs, seconds, source_script, storyboard_edits,
                                  storyboard_locations, storyboard_shots, structured, validate_image_preparation,
                                  asset_inputs, document_body, save_stage_document, white_capture_inputs)
from .pipeline_world import current_document, nonempty_text, normalize_world, publish_world, validate_world, world_assets
from .service import ASSET_PROFILE_KIND, DramaError, alive, doc_scope

RUN_KIND = 'drama_pipeline_run'
ACTIVE_TASKS = {'ready', 'running'}
REVIEW_REQUEST_KIND = 'drama_harness_review_request'
SERIAL_PLAN_KIND = 'drama_serial_plan'
REVIEW_TARGET_TYPES = {'写剧本': 'script', '导演设计': 'director_design', '转分镜': 'storyboard', '写提示词': 'prompt'}
ACTIVE_IMAGE_JOBS = {'queued', 'preparing', 'submitting', 'running', 'unknown', 'collecting'}
MAX_RESULT_BYTES = 512 * 1024
CLAUSE = re.compile(r'^#{2,6}\s+(\d+\.\d+)(?=\s|[、.：:])', re.M)
TABLE_CLAUSE = re.compile(r'^\|\s*(\d+\.\d+)\s*\|[^\n]+$', re.M)
REVIEW_PHASES = {'review', 'world_review', 'production_review', 'production_evidence_review'}
STEP_PHASE = {'release': 'design', 'world_revision': 'world', 'world_release': 'world',
              'production_revision': 'production', 'production_release': 'production',
              'production_evidence_release': 'production'}


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def script_ranges(body, count):
    lines = body.splitlines()
    start, end = 1, len(lines) + 1
    for index, line in enumerate(lines, 1):
        heading = re.match(r'^\s*(#{1,6})\s+.*剧本正文\s*$', line)
        if not heading:
            continue
        level = len(heading[1])
        start = index + 1
        end = next((i for i in range(start, end) if re.match(r'^\s*#{1,%d}\s+' % level, lines[i - 1])), end)
        break
    if not any(line.strip() for line in lines[start - 1:end - 1]):
        raise DramaError('INVALID_ARGUMENT', '采用剧本没有可分派的正文')
    boundaries = [i for i in range(start, end)
                  if re.match(r'^\s*(?:#{2,6}\s*)?场(?:景)?[一二三四五六七八九十百\d]+(?=\s|[：:、｜|])', lines[i - 1])]
    if len(boundaries) > 1:
        cuts = [boundaries[i * len(boundaries) // count] for i in range(1, count)
                if 0 < i * len(boundaries) // count < len(boundaries)]
    else:
        blanks = [i for i in range(start + 1, end) if not lines[i - 2].strip() and lines[i - 1].strip()]
        cuts = []
        for i in range(1, count):
            target = start + i * (end - start) // count
            near = min(blanks, key=lambda line: abs(line - target), default=target)
            cuts.append(near if abs(near - target) <= max(2, (end - start) // (count * 3)) else target)
    limits = sorted({start, end, *cuts})
    return [{'start': start, 'end': stop - 1} for start, stop in zip(limits, limits[1:])]


def review_clauses(rules, *, table_based=False, sections=None):
    clauses = []
    for rule in rules:
        body = rule['body']
        table = list(TABLE_CLAUSE.finditer(body)) if table_based else []
        if table and sections is None:
            first_heading = re.search(r'^##\s+2\s', body, re.M)
            shared = body[:first_heading.start() if first_heading else table[0].start()].strip()
            clauses.extend({'id': f"{rule['knowledge_id']}:{match[1]}", 'number': match[1],
                            'rule': rule['title'], 'revision': rule['revision'],
                            'body': match[0], 'shared': shared} for match in table)
            continue
        matches = list(CLAUSE.finditer(body))
        shared = body[:next((m.start() for m in matches if not m[1].startswith('1.')), len(body))]
        for index, match in enumerate(matches):
            number = match[1]
            if (number not in sections if sections is not None else number.startswith('1.') and number != '1.6'):
                continue
            end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
            clauses.append({'id': f"{rule['knowledge_id']}:{number}", 'number': number,
                            'rule': rule['title'], 'revision': rule['revision'],
                            'body': body[match.start():end].strip(), 'shared': shared.strip()})
    if not clauses or len({clause['id'] for clause in clauses}) != len(clauses):
        raise DramaError('INVALID_ARGUMENT', '审核规则缺少可识别的条款或条款编号重复')
    if sections is not None and set(sections) != {clause['number'] for clause in clauses}:
        raise DramaError('INVALID_ARGUMENT', '主白模审核规则缺少工作流配置的检查章节')
    return clauses


def complete_outputs(result, fields):
    return (isinstance(result, dict) and set(result) == set(fields) and bool(result[fields[0]])
            and all(isinstance(result[field], (dict, list)) for field in fields))


def normalize_design(result, fields):
    if complete_outputs(result, fields):
        return result
    # The director template nests its production handoff in the design document.
    main = fields[0]
    if not isinstance(result.get(main), dict):
        return result
    design = dict(result[main])
    for key, value in result.items():
        if key not in fields:
            if key in design and design[key] != value:
                raise DramaError('INVALID_ARGUMENT', f'正式导演设计重复提交且不一致的字段：{key}')
            design[key] = value
    return {main: design, **{field: result.get(field, design.get(field)) for field in fields[1:]}}


def repaired_design(result, draft):
    if 'design' in result:
        if 'changes' in result:
            raise DramaError('INVALID_ARGUMENT', '请提交最终稿或逐处修订之一')
        return result['design']
    changes = result.get('changes')
    if not isinstance(changes, list):
        raise DramaError('INVALID_ARGUMENT', '请提交最终稿或逐处修订清单')
    final = deepcopy(draft)
    for change in changes:
        batch, path = None, None
        try:
            batch, path = change['batch'], change['path']
            if type(batch) is not int or not 1 <= batch <= len(final) or not isinstance(path, list) or not path:
                raise KeyError
            parent, key = repair_target(final, batch, path)
            if isinstance(parent, list) and key == len(parent):
                parent.append(change['value'])
            else:
                parent[key] = change['value']
        except (KeyError, TypeError, IndexError) as exc:
            raise DramaError('INVALID_ARGUMENT', f'返修位置不在原稿中，请核对第 {batch} 批的字段路径 {path}') from exc
    return final


def repair_target(parts, batch, path):
    try:
        return design_location(parts[batch - 1], path)
    except (KeyError, TypeError, IndexError):
        if not any(isinstance(key, dict) for key in path):
            raise
        # A scene or unit identifier can locate a different batch when the path has only one match.
        matches = []
        for part in parts:
            try:
                matches.append(design_location(part, path))
            except (KeyError, TypeError, IndexError):
                continue
        if len(matches) != 1:
            raise
        return matches[0]


def design_location(parent, path):
    ancestors = []
    for key in path[:-1]:
        if isinstance(parent, list):
            key = design_index(parent, key)
        elif key not in parent and ancestors and isinstance(ancestors[-1], dict) and key in ancestors[-1]:
            # A production-handoff field may be a sibling of the section in the original draft.
            parent = ancestors[-1]
        ancestors.append(parent)
        parent = parent[key]
    key = path[-1]
    if isinstance(parent, list):
        key = design_index(parent, key)
        if key > len(parent):
            raise IndexError
    elif not isinstance(parent, dict):
        raise TypeError
    return parent, key


def design_index(items, value):
    if isinstance(value, dict) and value:
        indices = [i for i, item in enumerate(items) if isinstance(item, dict)
                   and all(key in item and item[key] == match for key, match in value.items())]
        if len(indices) != 1:
            raise KeyError
        return indices[0]
    if isinstance(value, str) and re.fullmatch(r'0|[1-9][0-9]{0,6}', value):
        value = int(value)
    if type(value) is not int or value < 0:
        raise KeyError
    return value


def scene_locations(draft, main_field):
    locations = []
    for part in draft:
        design = part[main_field]
        scenes = design.get('一_逐段连续拍法') if isinstance(design, dict) else None
        batch = []
        locations.append(batch)
        if not isinstance(scenes, list):
            continue
        for scene in scenes:
            if not isinstance(scene, dict) or not scene.get('场段'):
                continue
            units = scene.get('设计单元')
            numbers = ([unit['单元编号'] for unit in units if isinstance(unit, dict) and '单元编号' in unit]
                       if isinstance(units, list) else [])
            batch.append({'场段': scene['场段'], '设计单元': numbers})
    return locations


def check_result(task, result, data):
    if not isinstance(result, dict) or len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > MAX_RESULT_BYTES:
        raise DramaError('INVALID_ARGUMENT', '任务产物必须是大小合规的 JSON 对象')
    phase = task['phase']
    artistic = data.get('artistic')
    if artistic and phase in director_work.ART_PHASES:
        if phase == 'artistic_text':
            return director_work.validate_artwork(result, artistic['plan'])
        director_work.validate_plan(result, artistic.get('initial_plan') if phase == 'artistic_explore' else None)
        return
    if artistic and phase == 'analysis':
        director_work.validate_analysis(result)
        return
    if artistic and phase == 'design':
        director_work.validate_design(result.get(task['outputs'][0]))
        return
    if phase in {'ideas', 'analysis', 'design'}:
        if not complete_outputs(result, task['outputs']):
            raise DramaError('INVALID_ARGUMENT', '任务产物需与派发要求的交付项一致')
        return
    if phase == 'world':
        validate_world(result, task['outputs'])
        return
    if phase == 'production':
        return production_batch(data['production_stage'], result, task['scope'])
    if phase in REVIEW_PHASES:
        verdict, issues = result.get('verdict'), result.get('issues')
        if result.get('clause') not in (task['clause']['number'], task['clause']['id']) or verdict not in (
                'pass', 'issues', 'not_applicable'):
            raise DramaError('INVALID_ARGUMENT', '请提交实际派发条款的通过、问题或不适用结论')
        if not isinstance(issues, list) or bool(issues) != (verdict == 'issues'):
            raise DramaError('INVALID_ARGUMENT', '审核结论须与问题清单一致')
        if not isinstance(result.get('reason'), str) or not result['reason'].strip():
            raise DramaError('INVALID_ARGUMENT', '请填写审核依据')
        for issue in issues:
            if not isinstance(issue, dict) or not all(isinstance(issue.get(key), str) and issue[key].strip()
                                                      for key in ('location', 'evidence', 'change')):
                raise DramaError('INVALID_ARGUMENT', '每条问题需有定位、证据和最小修复要求')
        return
    if phase in ('world_revision', 'world_release'):
        candidate, checks = result.get('world'), result.get('checks')
        if phase == 'world_release' and data.get('world_resolutions') and candidate is None and 'changes' not in result:
            candidate = data['world_draft']
        if 'changes' in result and 'world' not in result:
            changes = deepcopy(result.get('changes'))
            if isinstance(changes, list):
                locations = {f'outputs[{index}]': field for index, field in enumerate(task['outputs'])}
                for change in changes:
                    path = change.get('path') if isinstance(change, dict) else None
                    if isinstance(path, list) and path and isinstance(path[0], str):
                        path[0] = locations.get(path[0], path[0])
            candidate = repaired_design({'changes': changes}, [data['world_draft']])[0]
        if not isinstance(candidate, dict):
            raise DramaError('INVALID_ARGUMENT', '请交自检后的完整物理世界整理记录')
        candidate = normalize_world(candidate, task['outputs'])
        records, handoff = validate_world(candidate, task['outputs'])
        if phase == 'world_revision':
            validate_resolutions(result, {'issues': issue_scope(data, task)})
            return candidate
        blocked = [item['location'] for item in handoff['pending'] if item['blocking']]
        if blocked:
            locations = '、'.join(blocked)
            raise DramaError('INVALID_ARGUMENT', f'以下位置仍有待确认项，分镜暂不能开工：{locations}')
        validate_resolutions(result, data)
        if result.get('self_checked') is not True or not isinstance(checks, dict):
            raise DramaError('INVALID_ARGUMENT', '请交原作者的第 9 节逐项自检结论与依据')
        return {'candidate': candidate, 'records': records, 'checks': checks}
    if phase in ('production_revision', 'production_release', 'production_evidence_release'):
        validate_resolutions(result, {'issues': issue_scope(data, task)})
        if phase in ('production_release', 'production_evidence_release') and result.get('self_checked') is not True:
            raise DramaError('INVALID_ARGUMENT', '须由原作者自检最终交付')
        final = result.get('candidate')
        if data['production_stage'] == 'storyboard' and 'edits' in result and not result.get('changes') and final is None:
            draft = data['production_draft']
            final = repaired_design({'changes': storyboard_edits(draft, result['edits'])}, [draft])[0]
        if final is None and (data.get('production_resolutions') or phase == 'production_evidence_release') and 'changes' not in result:
            final = data['production_draft']
        if 'changes' in result and final is None:
            draft = data['production_draft']
            draft = repaired_design({'changes': result['changes']}, draft if isinstance(draft, list) else [draft])
            final = draft if data['production_stage'] == 'script' else draft[0]
        stage = data['production_stage']
        if stage == 'script':
            source_script(final, data['inputs']['ranges'])
        else:
            if not isinstance(final, dict):
                raise DramaError('INVALID_ARGUMENT', '请交完整最终稿')
            scope = {'units': data['inputs']['units']} if stage == 'storyboard' else None
            production_batch(stage, final, scope)
        return final
    resolutions, final = result.get('resolutions'), repaired_design(result, data['draft'])

    validate_resolutions(result, data)
    if (result.get('self_checked') is not True or not isinstance(final, list) or
            len(final) != len(data['draft']) or any(not complete_outputs(part, task['outputs']) for part in final)):
        raise DramaError('INVALID_ARGUMENT', '原导演须提交完整正式稿并逐条自检全部审核问题')
    analysis = result.get('analysis', data.get('analysis')) if artistic else data.get('analysis')
    if artistic:
        director_work.validate_analysis(analysis)
        analysis = {**analysis, '编号': data['analysis']['编号'], '修订': data['analysis']['修订']}
        director_work.validate_design(final[0][task['outputs'][0]])
    if resolutions and digest(final) == digest(data['draft']) and analysis == data.get('analysis'):
        raise DramaError('INVALID_ARGUMENT', '原导演须提交处理审核问题后的实际修订稿')
    return final


def validate_resolutions(result, data):
    resolutions = result.get('resolutions')
    issue_ids = {item['id'] for item in data['issues']}
    if (not isinstance(resolutions, dict) or set(resolutions) != issue_ids or
            not all(nonempty_text(value) for value in resolutions.values())):
        raise DramaError('INVALID_ARGUMENT', f'自检说明只填写下发的 {len(issue_ids)} 个审核问题，交稿退回原因不列为审核问题')


def expand_resolutions(result, issues):
    groups = result.get('resolution_groups')
    if groups is None:
        return result
    if not isinstance(groups, list) or 'resolutions' in result:
        raise DramaError('INVALID_ARGUMENT', '请选择逐条自检说明或按编号合并填写')
    resolved = {}
    for group in groups:
        numbers = group.get('numbers') if isinstance(group, dict) else None
        if not isinstance(numbers, list) or not numbers or not nonempty_text(group.get('note')):
            raise DramaError('INVALID_ARGUMENT', '合并说明需要问题序号和实际处理结果')
        for number in numbers:
            if type(number) is not int or not 1 <= number <= len(issues) or number in resolved:
                raise DramaError('INVALID_ARGUMENT', '问题序号必须对应本轮意见且只能归入一项')
            resolved[number] = group['note']
    return {**result, 'resolutions': {issues[number - 1]['id']: note for number, note in resolved.items()}}


def issue_scope(data, task):
    if task['phase'] == 'production_evidence_release':
        return data['evidence_issues']
    if task['phase'] in ('world_revision', 'production_revision'):
        start, end = task['scope']['start'], task['scope']['end']
        return data['issues'][start:end]
    return data['issues']


def ensure_evidence_scope(previous, current, *, replacing=False):
    for number, item in current.items():
        saved = previous.get(number)
        if (saved is None or any(saved[key] != item[key] for key in ('segment_id', 'shot', 'frame'))
                or bool(saved['captures']) != bool(item['captures'])
                or (not replacing and saved['captures'] != item['captures'])):
            raise DramaError('CONFLICT', '返修须保持原审核的镜头和帧序。新增需求或更换已放行的白模截图，请重新按范围开工', 409)


class DirectorRuns:
    def __init__(self, mcp, definition):
        self.mcp = mcp
        self.database = mcp.db
        self.definition = definition
        self.lock = threading.RLock()
        self.subscribers = defaultdict(set)

    def _run(self, db, run_id, conversation, *, write=False):
        query = select(Entity).where(Entity.id == run_id, Entity.kind == RUN_KIND)
        row = db.scalar(query.with_for_update() if write else query)
        if row is None or row.data['conversation'] != conversation:
            raise DramaError('NOT_FOUND', '该工作流不属于当前 Harness 对话', 404)
        return row

    def _notify(self, run_id):
        for loop, wake in tuple(self.subscribers.get(run_id, ())):
            if not loop.is_closed():
                loop.call_soon_threadsafe(wake.set)

    def _view(self, row):
        data = row.data
        documents = data.get('documents')
        if row.status == 'released' and data.get('production_stage') == 'image_prepare' and documents is not None:
            if 'batch_delivery' not in documents:
                delivery = image_batch_delivery(row, data, documents['image_requests'], documents.get('waiting', []))
                documents = {**documents, 'batch_delivery': delivery}
        pending = [task for task in data['tasks'] if task['state'] in ACTIVE_TASKS]
        first_by_agent = {}
        for task in pending:
            if task['agent'] is not None:
                first_by_agent.setdefault(task['agent'], {'task_id': task['id'], 'agent': task['agent']})
        view = {'run_id': row.id, 'sequence': row.version, 'status': row.status,
                'stage': data.get('production_stage') or ('world' if 'world_review' in data['steps'] else 'director'),
                'project_id': row.parent, 'episode_id': data['request']['episode_id'], 'adopted': data['adopted'],
                'workflow': data['fingerprint'], 'active': list(first_by_agent.values()),
                'completed': sum(task['state'] == 'received' for task in data['tasks']),
                'receipts': [task['receipt'] for task in data['tasks'] if 'receipt' in task],
                'documents': documents, 'error': data.get('error')}
        draw = data.get('artistic', {}).get('draw')
        if draw:
            view['inspiration'] = {**{key: draw[key] for key in ('version', 'sha256', 'seed')},
                                   'modules': [{key: item[key] for key in ('id', 'name')} for item in draw['modules']]}
        return view

    def start(self, payload):
        conversation = str(payload.get('conversation') or '').strip()
        if payload.get('stage') == 'adopted_review':
            if not conversation or len(conversation) > 128:
                raise DramaError('INVALID_ARGUMENT', '开工须绑定 Harness 对话')
            return self.start_adopted_review(payload, conversation)
        request_id = str(payload.get('request_id') or '').strip()
        if not conversation or not request_id or len(conversation) > 128 or len(request_id) > 128:
            raise DramaError('INVALID_ARGUMENT', '开工须绑定 Harness 对话并提供有效的提交编号')
        request = {key: payload.get(key) for key in ('project_id', 'episode_id', 'script_document_id', 'revision')}
        if payload.get('stage'):
            request.update({key: payload[key] for key in ('stage', 'start', 'end', 'source_document_id',
                'storyboard_document_id', 'image_plan_document_id', 'workflow_profile_id', 'segment_id',
                'image_preparation_run_id', 'image_request_id')
                            if payload.get(key) is not None})
        if payload.get('director_document_id'):
            request['director_document_id'] = payload['director_document_id']
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{conversation}:{request_id}").hex}'
        with self.lock, self.database.transaction() as db:
            if request.get('stage') in ('image_review', 'video_prompt'):
                # Serialize ownership before opening the read snapshot.
                db.scalar(select(Entity.id).where(Entity.id == request['episode_id'],
                                                  Entity.kind == 'drama_episode').with_for_update())
            if request.get('stage') == 'video_prompt':
                return self._start_production(db, run_id, conversation, request)
            existing = db.get(Entity, run_id)
            if existing is not None:
                if existing.data['request'] != request:
                    raise DramaError('CONFLICT', '开工编号已用于不同的资料', 409)
                return self._view(existing)
            if 'director_document_id' in request:
                return self._start_world(db, run_id, conversation, request)
            if 'stage' in request:
                return self._start_production(db, run_id, conversation, request)
            if not request['script_document_id']:
                raise DramaError('INVALID_ARGUMENT', '导演工作流需要选定本集采用剧本')
            return self._start_director_run(db, run_id, conversation, request)

    def _start_director_run(self, db, run_id, conversation, request):
        """从采用剧本起导演管线：开工检查通过后建轮并派首批任务。"""
        starting = self.mcp.prepare_workflow(db, request, self.definition)
        if starting['missing']:
            return {'status': 'waiting', 'missing': starting['missing']}
        script = self.mcp.drama._production_document(db, request['episode_id'], request['script_document_id'], 'script')
        steps = {item['id']: item for item in self.definition['steps']}
        config = self.definition['director']
        selected = {key: steps[config[key]] for key in ('ideas', 'analysis', 'design', 'review')}
        artistic = config.get('artistic')
        if artistic:
            selected.update(artistic_explore=steps[artistic['explore']], artistic_text=steps[artistic['text']])
        project = self.mcp._project(db, request['project_id'])
        if artistic:
            resolved = starting['rules']
        else:
            titles = list(dict.fromkeys(title for step in selected.values() for title in step['rules']))
            resolved, missing = self.mcp._workflow_entry_rules(db, project, titles)
            if missing:
                return {'status': 'waiting', 'missing': missing}
        frozen = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']}
                  for rule in resolved}
        episode = self.mcp._episode(db, request['episode_id'])
        world = []
        for asset in alive(self.database.list(db, ASSET_PROFILE_KIND, project.id)):
            if asset.status == 'active':
                detail = self.mcp.drama.asset_profile_detail(db, asset, episode)
                fields = ('id', 'version', 'name', 'type', 'description', 'adopted_state')
                world.append({key: detail.get(key) for key in (*fields, 'relations') if artistic or key in fields})
        data = {'conversation': conversation, 'request': request, 'adopted': starting['adopted'],
                'fingerprint': self.definition['fingerprint'], 'script': script.data['draft'],
                'world': world, 'project': {'name': project.data.get('name'), 'format': project.data.get('format')},
                'rules': frozen, 'steps': selected, 'policy': self.definition['review'],
                'reasoning_effort': config['reasoning_effort'],
                'document_delivery': config['document_delivery'],
                'clauses': review_clauses([frozen[title] for title in selected['review']['rules']]),
                'ranges': [] if artistic else script_ranges(script.data['draft'], config['batches']), 'tasks': [],
                'agents': {role: str(uuid4()) for role in ('creative', 'director')}}
        data['source_adopted'] = materials.adopted_source(script)
        if artistic:
            try:
                library_hash, _ = director_work.inspiration_library(artistic)
            except DramaError as error:
                return {'status': 'waiting', 'missing': [error.message]}
            data['artistic'] = {'settings': artistic, 'library_hash': library_hash}
            data['project'].update({key: project.data.get(key) for key in ('intro', 'style', 'image_style', 'target_duration')})
            data['production_context'] = {'assets': [
                {key: item[key] for key in ('id', 'name', 'type', 'version') if key in item}
                for item in asset_inputs(self.mcp.drama, db, project.id)],
                'episode': {'id': episode.id, 'number': episode.data.get('no'), 'title': episode.data.get('title')},
                'sound_plan': self.mcp.sound.get_plan(db, episode.id)}
            if data['source_adopted']:
                adoption = data['source_adopted']
                source = db.get(Entity, adoption['document_id'])
                if source and source.parent == project.id:
                    try:
                        excerpt = self.mcp.sources.read_range(db, adoption['document_id'], adoption['start'],
                                                              adoption['end'], adoption['revision'])
                        if not excerpt['truncated']:
                            data['source_excerpt'] = excerpt
                    except DramaError:
                        pass
        self._enqueue(data, 'ideas', 'creative', [None] if artistic else data['ranges'])
        row = self.database.add(db, RUN_KIND, data, status='running', parent=project.id, id=run_id)
        return self._view(row)

    def serial_plan_id(self, project_id):
        return 'drama-serial-%s' % project_id

    def serial_plan(self, db, project_id):
        return db.get(Entity, self.serial_plan_id(project_id))

    def serial_plan_view(self, row):
        data = row.data
        return {'project_id': row.parent, 'script_target': data.get('script_target'),
                'downstream_target': data.get('downstream_target'),
                'status': row.status, 'current_episode': data.get('current_episode'),
                'reason': data.get('reason', ''),
                'skipped_downstream': list(data.get('skipped_downstream') or [])}

    def set_serial_plan(self, db, project_id, payload):
        """登记或调整多集连写目标：剧本写到第几集、下游做到第几集；stop 停掉。"""
        project = self.mcp._project(db, project_id)
        conversation = str(payload.get('conversation') or '').strip()
        if not conversation or len(conversation) > 128:
            raise DramaError('INVALID_ARGUMENT', '请在 Harness 对话中设置连写目标')
        if payload.get('stop'):
            row = self.serial_plan(db, project.id)
            if row is not None:
                self.database.change(row, {**row.data, 'reason': '用户叫停'}, 'done')
            return {'serial': self.serial_plan_view(row) if row is not None else None, 'started': []}
        try:
            script_target = int(payload.get('script_target') or 0)
            downstream_target = int(payload.get('downstream_target') or 0)
        except (TypeError, ValueError):
            raise DramaError('INVALID_ARGUMENT', '请给出剧本写到第几集（数字）')
        if script_target < 1:
            raise DramaError('INVALID_ARGUMENT', '请给出剧本写到第几集')
        if downstream_target < 0 or downstream_target > script_target:
            raise DramaError('INVALID_ARGUMENT', '下游集数不能超过剧本集数')
        row = self.serial_plan(db, project.id)
        data = {'script_target': script_target, 'downstream_target': downstream_target,
                'conversation': conversation, 'reason': '',
                'skipped_downstream': list((row.data.get('skipped_downstream') or [])
                                           if row is not None else [])}
        if row is None:
            row = self.database.add(db, SERIAL_PLAN_KIND, data, status='active',
                                    parent=project.id, id=self.serial_plan_id(project.id))
        else:
            self.database.change(row, {**row.data, **data}, 'active')
        started = self._serial_catch_up(db, project, row)
        return {'serial': self.serial_plan_view(row), 'started': started}

    def _serial_episodes(self, db, project_id):
        rows = [row for row in self.database.list(db, 'drama_episode', project_id)
                if row.status != 'deleted' and isinstance(row.data.get('no'), int)]
        return sorted(rows, key=lambda row: row.data['no'])

    def _serial_milestones(self, db, project):
        """已完成的剧本：采用评审已放行，或生产轮已放行；按集号返回最新一条。"""
        buckets = {}
        for row in self.database.list(db, RUN_KIND, project.id):
            data = row.data or {}
            if row.status != 'released':
                continue
            if data.get('production_stage') == 'adopted_review':
                if (data.get('inputs') or {}).get('review_stage') != '写剧本':
                    continue
            elif data.get('production_stage') != 'script':
                continue
            episode = db.get(Entity, (data.get('request') or {}).get('episode_id'))
            if episode is None or episode.status == 'deleted':
                continue
            no = episode.data.get('no')
            if isinstance(no, int):
                buckets.setdefault(no, []).append(row)
        return {no: max(rows, key=lambda item: (item.created, item.id))
                for no, rows in buckets.items()}

    def _serial_script_origin(self, db, row):
        """下一集的来源与作者：生产轮用发布产物记的实际消费断点，采用轮读采用稿的出处。"""
        data = row.data or {}
        if data.get('production_stage') == 'script':
            adopted = data.get('adopted') or {}
            if not adopted.get('document_id'):
                return None, None
            published = (data.get('documents') or {}).get('script') or {}
            script = db.get(Entity, published.get('id')) if published.get('id') else None
            if script is None or script.status == 'deleted':
                return None, None
            source = dict(adopted)
            nxt = script.data.get('source_next_start')
            if isinstance(nxt, int) and nxt > 0:
                source['end'] = nxt - 1
            return source, (data.get('agents') or {}).get('production')
        adopted = data.get('adopted') or {}
        script = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
        if script is None or script.status == 'deleted':
            return None, None
        source = materials.adopted_source(script)
        if not source:
            return None, None
        return source, (data.get('agents') or {}).get('production')

    def _serial_script_identity(self, db, row):
        """本集采用剧本的编号与修订：生产轮用发布产物，采用轮用采用稿当前版本。"""
        data = row.data or {}
        if data.get('production_stage') == 'script':
            published = (data.get('documents') or {}).get('script') or {}
            script = db.get(Entity, published.get('id')) if published.get('id') else None
            if script is None or script.status == 'deleted':
                return None, None
            return script.id, script.data.get('revision') or 1
        adopted = data.get('adopted') or {}
        script = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
        if script is None or script.status == 'deleted':
            return None, None
        return script.id, script.data.get('revision') or 1

    def _serial_catch_up(self, db, project, plan):
        """按当前进度补齐该开的轮次：下一集剧本、未覆盖的下游。返回新建轮次摘要。"""
        data = plan.data
        adopted = self._serial_milestones(db, project)
        if not adopted:
            return []
        latest = max(adopted)
        self.database.change(plan, {**data, 'current_episode': latest,
                                    'conversation': data.get('conversation')}, 'active')
        started = []
        if latest < data['script_target']:
            result = self._serial_start_script(db, project, plan, adopted[latest], latest + 1)
            if result:
                started.append(result)
        for no in sorted(adopted):
            if no <= data['downstream_target'] and no not in (data.get('skipped_downstream') or []):
                result = self._serial_start_director(db, project, plan, adopted[no], no)
                if result:
                    started.append(result)
        if latest >= data['script_target'] and all(
                no > data['downstream_target'] or no in (data.get('skipped_downstream') or [])
                or self._serial_downstream_covered(db, project, adopted[no])
                for no in adopted):
            self.database.change(plan, {**plan.data, 'current_episode': latest}, 'done')
        return started

    def _serial_script_run_exists(self, db, project_id, episode_id):
        for row in self.database.list(db, RUN_KIND, project_id):
            data = row.data or {}
            if (data.get('production_stage') == 'script'
                    and (data.get('request') or {}).get('episode_id') == episode_id
                    and row.status in ('running', 'paused', 'released')):
                return True
        return False

    def _serial_downstream_covered(self, db, project, adopted_row):
        """该集导演已起轮或剧本已不可用时，不再重复覆盖。"""
        identity = self._serial_script_identity(db, adopted_row)
        if identity is None:
            return True
        return self._serial_director_exists(db, project, identity[0])

    def _serial_director_exists(self, db, project, script_id):
        for row in self.database.list(db, RUN_KIND, project.id):
            data = row.data or {}
            request = data.get('request') or {}
            if (data.get('production_stage') not in ('adopted_review',)
                    and 'script_document_id' in request
                    and request.get('script_document_id') == script_id
                    and row.status in ('running', 'paused', 'released')):
                return True
        return False

    def _serial_start_script(self, db, project, plan, adopted_row, next_no):
        """用同一写手开下一集剧本：沿用来源与下一段起点，缺出处时暂停计划并报缺。"""
        data = plan.data
        source, author = self._serial_script_origin(db, adopted_row)
        if not source:
            self.database.change(plan, {**data,
                'reason': '第%s集剧本无原文出处，无法自动开下一集；请补充后重新设置连写目标' % (next_no - 1)}, 'paused')
            return None
        episodes = {row.data['no']: row for row in self._serial_episodes(db, project.id)}
        episode = episodes.get(next_no)
        if episode is None:
            episode = self.database.add(db, 'drama_episode', {'no': next_no, 'title': '第%02d集' % next_no},
                                        'active', parent=project.id)
        if self._serial_script_run_exists(db, project.id, episode.id):
            return None
        start = int(source['end']) + 1
        request_id = 'serial-script-%s-%s-%s-%s-%s' % (
            project.id, next_no, source['document_id'], source['revision'], start)
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, "%s:%s" % (data["conversation"], request_id)).hex}'
        if db.get(Entity, run_id) is not None:
            return None
        request = {'project_id': project.id, 'episode_id': episode.id, 'stage': 'script',
                   'source_document_id': source['document_id'], 'start': start}
        try:
            view = self._start_production(db, run_id, data['conversation'], request, author=author)
        except DramaError as error:
            self.database.change(plan, {**plan.data, 'reason': '第%s集开工失败：%s' % (next_no, error.message)},
                                 'paused')
            return None
        if isinstance(view, dict) and view.get('status') == 'waiting':
            self.database.change(plan, {**plan.data,
                'reason': '第%s集开工缺料：%s' % (next_no, '；'.join(view.get('missing') or []))}, 'paused')
            return None
        return {'kind': 'script', 'episode_no': next_no, 'run_id': run_id}

    def _serial_start_director(self, db, project, plan, adopted_row, no):
        """该集剧本采用后按正常流程进导演：目标集内未起轮即起一轮。"""
        data = plan.data
        identity = self._serial_script_identity(db, adopted_row)
        if identity is None:
            return None
        script_id, revision = identity
        if self._serial_director_exists(db, project, script_id):
            return None
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, "%s:serial-director-%s-%s-%s-%s" % (data["conversation"], project.id, no, script_id, revision)).hex}'
        request = {'project_id': project.id,
                   'episode_id': (adopted_row.data.get('request') or {}).get('episode_id'),
                   'script_document_id': script_id, 'revision': revision}
        existing = db.get(Entity, run_id)
        if existing is not None:
            return None
        try:
            self._start_director_run(db, run_id, data['conversation'], request)
        except DramaError as error:
            self.database.change(plan, {**plan.data, 'reason': '第%s集导演开工失败：%s' % (no, error.message)},
                                 'paused')
            return None
        return {'kind': 'director', 'episode_no': no, 'run_id': run_id}

    def _maybe_continue_serial(self, db, row, data, status):
        """轮次放行后的连写衔接：剧本生产放行或采用评审放行写剧本，即按计划续下一集与下游。失败只暂停计划，不影响本次交稿。"""
        try:
            if status != 'released':
                return
            stage = data.get('production_stage')
            if stage == 'script':
                pass
            elif stage == 'adopted_review' and (data.get('inputs') or {}).get('review_stage') == '写剧本':
                pass
            else:
                return
            plan = self.serial_plan(db, row.parent)
            if plan is None or plan.status != 'active':
                return
            self.database.change(plan, {**plan.data, 'conversation': data.get('conversation')}, 'active')
            self._serial_catch_up(db, self.mcp._project(db, row.parent), plan)
        except Exception as error:
            plan = self.serial_plan(db, row.parent)
            if plan is not None and plan.status == 'active':
                reason = getattr(error, 'message', str(error)) or '自动续写失败'
                self.database.change(plan, {**plan.data, 'reason': '连写暂停：%s' % reason}, 'paused')

    # ------------------------------------------------------------ 运行主控台
    CONSOLE_STAGE_NAMES = {'写剧本': 'script', '导演设计': 'director', '转分镜': 'storyboard', '写提示词': 'video_prompt',
                           'script': 'script', 'director': 'director', 'storyboard': 'storyboard',
                           'video_prompt': 'video_prompt'}
    CONSOLE_STAGE_ORDER = {'script': 0, 'director': 1, 'storyboard': 2, 'video_prompt': 3}
    CONSOLE_STAGE_LABELS = {'script': '写剧本', 'director': '导演设计', 'storyboard': '转分镜', 'video_prompt': '写提示词'}
    CONSOLE_STATUS_LABELS = {'running': '进行中', 'paused': '暂停', 'released': '已放行', 'abandoned': '已废弃'}

    class _ConsoleWaiting(Exception):
        """主控台缺料：不建轮，只报缺什么。"""

        def __init__(self, missing):
            super().__init__('；'.join(missing))
            self.missing = list(missing)

    @classmethod
    def _console_stage_of(cls, data):
        """轮次归属的四个正向阶段；生图、世界整理等其他阶段返回 None，不参与主控台排序与联动。"""
        data = data or {}
        stage = data.get('production_stage')
        if stage in cls.CONSOLE_STAGE_ORDER:
            return stage
        if stage == 'adopted_review':
            return cls.CONSOLE_STAGE_NAMES.get((data.get('inputs') or {}).get('review_stage'))
        if stage is None and 'world_review' not in (data.get('steps') or {}):
            return 'director'
        return None

    def _console_runs(self, db, project_id, conversation=None):
        rows = []
        for row in self.database.list(db, RUN_KIND, project_id):
            if row.status == 'deleted':
                continue
            if conversation and (row.data.get('conversation') or '') != conversation:
                continue
            rows.append(row)
        return rows

    @staticmethod
    def _console_task_summary(data):
        for task in (data or {}).get('tasks') or []:
            if task.get('state') in ACTIVE_TASKS:
                return {'phase': task.get('phase'), 'agent': task.get('agent')}
        return None

    @staticmethod
    def _console_adopted(data):
        adopted = (data or {}).get('adopted')
        if isinstance(adopted, dict) and adopted.get('document_id'):
            return adopted.get('document_id'), adopted.get('revision') or 0
        return None, None

    def _console_latest_adopted_revision(self, db, project_id, document_id):
        """该稿件最新采用修订：已放行采用评审里的最大修订；没有则返回 None。"""
        latest = None
        for row in self.database.list(db, RUN_KIND, project_id):
            data = row.data or {}
            if row.status != 'released' or data.get('production_stage') != 'adopted_review':
                continue
            adopted = data.get('adopted') or {}
            if adopted.get('document_id') == document_id:
                revision = adopted.get('revision') or 0
                latest = revision if latest is None else max(latest, revision)
        return latest

    def _console_episode_no(self, db, row):
        episode = db.get(Entity, ((row.data or {}).get('request') or {}).get('episode_id'))
        if episode is None or episode.kind != 'drama_episode':
            return None
        return episode.data.get('no')

    def _console_wait_text(self, db, row):
        data = row.data or {}
        waiting = data.get('waiting_on') or {}
        if not waiting:
            return None
        target = db.get(Entity, waiting.get('run_id')) if waiting.get('run_id') else None
        state = '（已暂停）' if target is not None and target.status == 'paused' else ''
        return '等第%s集%s%s' % (waiting.get('episode_no'), waiting.get('stage_label') or '上游', state)

    def console_overview(self, db, project_id, conversation=None):
        """运行一览：本项目本对话的全部轮次，含状态、当前任务、缺料、采用稿版本与过时标注。"""
        project = self.mcp._project(db, project_id)
        items = []
        for row in self._console_runs(db, project.id, conversation):
            data = row.data or {}
            stage = self._console_stage_of(data)
            episode_no = self._console_episode_no(db, row)
            status = row.status
            display = self.CONSOLE_STATUS_LABELS.get(status, status)
            active = self._console_task_summary(data)
            adopted_id, adopted_rev = self._console_adopted(data)
            stale = False
            if adopted_id:
                latest = self._console_latest_adopted_revision(db, project.id, adopted_id)
                stale = latest is not None and adopted_rev < latest
            wait_text = self._console_wait_text(db, row)
            if status == 'running' and active is None:
                display = '等待'
                wait_text = wait_text or '等任务派发'
            abandoned = data.get('abandoned') or {}
            items.append({'run_id': row.id, 'episode_no': episode_no,
                          'stage': self.CONSOLE_STAGE_LABELS.get(stage, data.get('production_stage') or ''),
                          'status': display, 'raw_status': status,
                          'current_task': active, 'adopted_document_id': adopted_id,
                          'adopted_revision': adopted_rev if adopted_id else None,
                          'stale': stale, 'waiting_on': wait_text,
                          'supersedes': (data.get('supersedes') or {}).get('run_id'),
                          'superseded_by': (data.get('superseded_by') or {}).get('run_id'),
                          'abandoned': {'by': abandoned.get('by'), 'at': abandoned.get('at'),
                                        'reason': abandoned.get('reason')} if abandoned else None,
                          'conversation': data.get('conversation')})
        items.sort(key=lambda item: (item['episode_no'] if isinstance(item['episode_no'], int) else 10 ** 9,
                                     item['run_id']))
        return items

    def _console_resolve_episode(self, db, project, payload):
        if payload.get('episode_id'):
            episode = self.mcp._episode(db, payload['episode_id'])
            if episode.parent != project.id:
                raise DramaError('SCOPE_MISMATCH', '本集不属于指定项目')
            return episode
        try:
            no = int(payload.get('episode_no') or 0)
        except (TypeError, ValueError):
            no = 0
        if no < 1:
            raise DramaError('INVALID_ARGUMENT', '请指定要操作的集号')
        for row in self.database.list(db, 'drama_episode', project.id):
            if row.status != 'deleted' and row.data.get('no') == no:
                return row
        raise DramaError('NOT_FOUND', '第%s集不存在' % no, 404)

    def _console_downstream(self, db, project, conversation, episode_id, stage):
        """同集更靠后阶段、还在跑的轮次：重跑或废弃时需要联动的对象。"""
        order = self.CONSOLE_STAGE_ORDER[stage]
        found = []
        for row in self._console_runs(db, project.id, conversation):
            if row.status not in ('running', 'paused'):
                continue
            if (row.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            other = self._console_stage_of(row.data)
            if other is None or self.CONSOLE_STAGE_ORDER[other] <= order:
                continue
            found.append(row)
        return found

    def _console_impact(self, db, project, conversation, row, stage, episode_no):
        downstream = [{'run_id': item.id, 'episode_no': episode_no,
                       'stage': self.CONSOLE_STAGE_LABELS.get(self._console_stage_of(item.data), ''),
                       'status': self.CONSOLE_STATUS_LABELS.get(item.status, item.status)}
                      for item in self._console_downstream(
                          db, project, conversation, (row.data.get('request') or {}).get('episode_id'), stage)]
        effect = None
        plan = self.serial_plan(db, project.id)
        if (plan is not None and plan.status == 'active' and stage == 'director'
                and isinstance(episode_no, int) and episode_no <= int(plan.data.get('downstream_target') or 0)):
            effect = '第%s集下游在连写计划内，废弃后计划将跳过自动重建' % episode_no
        return {'downstream_runs': downstream, 'serial_plan_effect': effect}

    @staticmethod
    def _console_conversation(payload):
        conversation = str(payload.get('conversation') or '').strip()
        if not conversation or len(conversation) > 128:
            raise DramaError('INVALID_ARGUMENT', '主控台操作须绑定 Harness 对话')
        return conversation

    def abandon_run(self, db, project_id, payload):
        """叫停整轮：预览先给影响，确认后废弃留痕；连写覆盖的下游记跳过，不再自动重建。"""
        project = self.mcp._project(db, project_id)
        conversation = self._console_conversation(payload)
        run_id = str(payload.get('run_id') or '').strip()
        if not run_id:
            raise DramaError('INVALID_ARGUMENT', '请指定要叫停的轮次')
        row = db.get(Entity, run_id)
        if row is None or row.kind != RUN_KIND or row.parent != project.id or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '轮次不存在', 404)
        if (row.data.get('conversation') or '') != conversation:
            raise DramaError('NOT_FOUND', '该轮次不属于当前 Harness 对话', 404)
        if row.status == 'released':
            raise DramaError('INVALID_ARGUMENT', '已放行的轮次不能叫停，只能重跑')
        stage = self._console_stage_of(row.data)
        episode_no = self._console_episode_no(db, row)
        impact = self._console_impact(db, project, conversation, row, stage, episode_no) if stage else {
            'downstream_runs': [], 'serial_plan_effect': None}
        if row.status == 'abandoned':
            return {'run_id': row.id, 'status': 'abandoned', 'impact': impact,
                    'abandoned': row.data.get('abandoned')}
        if payload.get('preview_only'):
            return {'run_id': row.id, 'status': row.status, 'impact': impact, 'preview': True}
        reason = str(payload.get('reason') or '').strip()
        if not reason:
            raise DramaError('INVALID_ARGUMENT', '请说明叫停原因，用于留痕')
        data = deepcopy(row.data)
        data['abandoned'] = {'by': conversation, 'at': int(time.time()), 'reason': reason}
        self.database.change(row, data, 'abandoned')
        skipped = None
        plan = self.serial_plan(db, project.id)
        if (plan is not None and plan.status == 'active' and stage == 'director'
                and isinstance(episode_no, int) and episode_no <= int(plan.data.get('downstream_target') or 0)):
            skipped = sorted(set((plan.data.get('skipped_downstream') or []) + [episode_no]))
            self.database.change(plan, {**plan.data, 'skipped_downstream': skipped})
        return {'run_id': row.id, 'status': 'abandoned', 'impact': impact,
                'abandoned': data['abandoned'], 'skipped_downstream': skipped}

    def _console_superseded(self, db, project, conversation, episode_id, stage):
        """重跑基准：同集同阶段最新已放行的轮次；剧本以采用评审为准。"""
        candidates = []
        for row in self._console_runs(db, project.id, conversation):
            if row.status != 'released':
                continue
            if (row.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            if stage == 'script':
                if (row.data.get('production_stage') == 'adopted_review'
                        and (row.data.get('inputs') or {}).get('review_stage') == '写剧本'):
                    candidates.append(row)
            elif self._console_stage_of(row.data) == stage and row.data.get('production_stage') != 'adopted_review':
                candidates.append(row)
        candidates.sort(key=lambda row: (row.created, row.id))
        if candidates:
            return candidates[-1]
        for row in self._console_runs(db, project.id, conversation):
            if row.status not in ('running', 'paused'):
                continue
            if (row.data.get('request') or {}).get('episode_id') != episode_id:
                continue
            if self._console_stage_of(row.data) == stage:
                raise DramaError('INVALID_ARGUMENT', '该轮还在跑，请先叫停再重跑')
        raise DramaError('NOT_FOUND', '该集该阶段还没有可重跑的轮次', 404)

    def _console_latest_adopted_script(self, db, project, conversation, episode_id):
        """该集最新采用剧本：同对话已放行采用评审指向的剧本稿。"""
        best = None
        for row in self._console_runs(db, project.id, conversation):
            data = row.data or {}
            if (row.status != 'released' or data.get('production_stage') != 'adopted_review'
                    or (data.get('inputs') or {}).get('review_stage') != '写剧本'):
                continue
            if (data.get('request') or {}).get('episode_id') != episode_id:
                continue
            adopted = data.get('adopted') or {}
            script = db.get(Entity, adopted.get('document_id')) if adopted.get('document_id') else None
            if script is None or script.status == 'deleted':
                continue
            if best is None or script.data.get('revision', 0) > best.data.get('revision', 0):
                best = script
        return best

    def rerun_stage(self, db, project_id, payload):
        """从指定集与阶段重跑：新编号、与被替代轮次留链；下游必须二选一；缺料不建轮。"""
        project = self.mcp._project(db, project_id)
        conversation = self._console_conversation(payload)
        raw_stage = str(payload.get('stage') or '').strip()
        stage = self.CONSOLE_STAGE_NAMES.get(raw_stage)
        if stage is None:
            raise DramaError('INVALID_ARGUMENT', '重跑只支持写剧本、导演设计、转分镜、写提示词')
        downstream = payload.get('downstream')
        if downstream not in ('wait_new', 'keep_old'):
            raise DramaError('INVALID_ARGUMENT', '请明确下游怎么办：等新版还是继续旧版')
        reason = str(payload.get('reason') or '').strip()
        if not reason:
            raise DramaError('INVALID_ARGUMENT', '请说明重跑原因，用于留链')
        episode = self._console_resolve_episode(db, project, payload)
        episode_no = episode.data.get('no')
        base = self._console_superseded(db, project, conversation, episode.id, stage)
        try:
            request = self._console_rerun_request(db, project, episode, stage, base, payload)
        except self._ConsoleWaiting as waiting:
            return {'episode_no': episode_no, 'stage': stage, 'status': 'waiting',
                    'missing': waiting.missing}
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, "rerun:%s:%s:%s" % (conversation, base.id, digest(request))).hex}'
        existing = db.get(Entity, run_id)
        downstream_rows = self._console_downstream(db, project, conversation, episode.id, stage)
        impact = self._console_impact(db, project, conversation, base, stage, episode_no)
        if payload.get('preview_only'):
            return {'run_id': run_id, 'episode_no': episode_no, 'stage': stage, 'impact': impact,
                    'preview': True, 'exists': existing is not None}
        if existing is not None:
            return {**self._view(existing), 'note': '沿用已重跑的轮次'}
        if stage == 'director':
            view = self._start_director_run(db, run_id, conversation, request)
        else:
            view = self._start_production(db, run_id, conversation, request)
        if isinstance(view, dict) and view.get('status') == 'waiting':
            return {'run_id': run_id, 'episode_no': episode_no, 'stage': stage,
                    'status': 'waiting', 'missing': view.get('missing') or []}
        data = deepcopy(db.get(Entity, run_id).data)
        data['supersedes'] = {'run_id': base.id, 'reason': reason, 'at': int(time.time()), 'by': conversation}
        self.database.change(db.get(Entity, run_id), data)
        base_data = deepcopy(base.data)
        base_data['superseded_by'] = {'run_id': run_id, 'reason': reason,
                                      'at': int(time.time()), 'by': conversation}
        self.database.change(base, base_data)
        handled = []
        for item in downstream_rows:
            item_data = deepcopy(item.data)
            if downstream == 'wait_new':
                item_data['waiting_on'] = {'run_id': run_id, 'episode_no': episode_no,
                                           'stage': stage,
                                           'stage_label': self.CONSOLE_STAGE_LABELS[stage]}
                self.database.change(item, item_data, 'paused')
            else:
                adopted_id, adopted_rev = self._console_adopted(item_data)
                item_data['pinned_to'] = {'document_id': adopted_id, 'revision': adopted_rev,
                                          'note': '钉死旧修订，等新版请重跑本阶段'}
                self.database.change(item, item_data)
            handled.append({'run_id': item.id,
                            'stage': self.CONSOLE_STAGE_LABELS.get(self._console_stage_of(item.data), ''),
                            'action': 'paused_wait_new' if downstream == 'wait_new' else 'pinned_keep_old'})
        plan_note = self._console_rerun_plan(db, project, conversation, stage, episode_no, reason)
        return {'run_id': run_id, 'episode_no': episode_no, 'stage': stage,
                'supersedes': base.id, 'downstream': handled, 'impact': impact, 'plan': plan_note}

    def _console_rerun_request(self, db, project, episode, stage, base, payload):
        override = payload.get('adopted_revision')
        if override is not None:
            try:
                override = int(override)
            except (TypeError, ValueError):
                raise DramaError('INVALID_ARGUMENT', '采用修订须是数字')
            if override < 1:
                raise DramaError('INVALID_ARGUMENT', '采用修订须是数字')
        if stage == 'script':
            script = self._console_latest_adopted_script(
                db, project, (base.data.get('conversation') or ''), episode.id)
            if script is None:
                raise self._ConsoleWaiting(['该集没有可用的采用剧本'])
            source = materials.adopted_source(script)
            if not source:
                raise self._ConsoleWaiting(['采用剧本无原文出处，重跑前请先补充'])
            source_doc = db.get(Entity, source['document_id'])
            if source_doc is None or source_doc.status == 'deleted':
                raise self._ConsoleWaiting(['原文已移除，重跑前请先补料'])
            revision = override if override is not None else (source_doc.data.get('revision') or 1)
            request = {'project_id': project.id, 'episode_id': episode.id, 'stage': 'script',
                       'source_document_id': source['document_id'], 'start': source['start']}
            if source.get('end'):
                request['end'] = source['end']
            if override is not None:
                request['revision'] = revision
            return request
        if stage == 'director':
            script = self._console_latest_adopted_script(
                db, project, (base.data.get('conversation') or ''), episode.id)
            if script is None:
                raise self._ConsoleWaiting(['该集没有可用的采用剧本'])
            revision = override if override is not None else (script.data.get('revision') or 1)
            return {'project_id': project.id, 'episode_id': episode.id,
                    'script_document_id': script.id, 'revision': revision}
        if stage in ('storyboard', 'video_prompt'):
            if override is not None:
                raise DramaError('INVALID_ARGUMENT', '该阶段采用稿自动取最新，暂不支持指定旧版')
            return dict((base.data.get('request') or {}))
        raise DramaError('INVALID_ARGUMENT', '重跑只支持写剧本、导演设计、转分镜、写提示词')

    def _console_rerun_plan(self, db, project, conversation, stage, episode_no, reason):
        """剧本重跑导致集号倒退时暂停连写计划，等用户确认方向；其他情况不动计划。"""
        plan = self.serial_plan(db, project.id)
        if plan is None or plan.status != 'active' or stage != 'script':
            return None
        if not isinstance(episode_no, int) or episode_no > int(plan.data.get('current_episode') or 0):
            return None
        note = '第%s集剧本重跑导致集号倒退，计划暂停：%s；请确认继续按原计划走还是改目标' % (episode_no, reason)
        self.database.change(plan, {**plan.data, 'reason': note}, 'paused')
        return note

    def review_target(self, db, payload):
        stage = payload.get('stage')
        kind = REVIEW_TARGET_TYPES.get(stage)
        episode = self.mcp._episode(db, payload.get('episode_id'))
        project_id = payload.get('project_id') or episode.parent
        if kind is None or episode.status == 'deleted' or episode.parent != project_id:
            raise DramaError('INVALID_ARGUMENT', '请选择本集可审核的实际版本')
        if kind == 'prompt':
            target = self.mcp.drama._row(db, payload.get('prompt_id'), 'drama_prompt')
            segment = self.mcp.drama._row(db, target.parent, 'drama_segment')
            if target.status == 'deleted' or segment.status == 'deleted' or segment.parent != episode.id:
                raise DramaError('SCOPE_MISMATCH', '提示词不属于本集或已删除', 409)
        else:
            target = self.mcp.drama._production_document(db, episode.id, payload.get('document_id'), kind)
            if doc_scope(target.data) != 'episode':
                raise DramaError('INVALID_ARGUMENT', '项目级文档不能作为本集创作作品')
        return target, project_id, episode.id

    def existing_review(self, db, target):
        run = db.get(Entity, target.data.get('pipeline_run_id')) if target.data.get('pipeline_run_id') else None
        return (run if run and run.status == 'released' and any(
            isinstance(document, dict) and document.get('id') == target.id
            and document.get('revision') == target.data.get('revision')
            for document in (run.data.get('documents') or {}).values()) else None)

    def _target_scope(self, db, payload):
        """只传稿件编号时反推所属集（兼容旧调用：凭证只带项目时按稿件找集）。"""
        if payload.get('document_id'):
            row = self.mcp.drama._row(db, payload['document_id'], 'drama_document')
            episode_id = row.data.get('episode_id') or row.parent
            return {'episode_id': episode_id}
        if payload.get('prompt_id'):
            prompt = self.mcp.drama._row(db, payload['prompt_id'], 'drama_prompt')
            segment = self.mcp.drama._row(db, prompt.parent, 'drama_segment')
            return {'episode_id': segment.parent}
        return {}

    def handoff_review(self, db, payload, *, submit=False):
        payload = dict(payload)
        if not payload.get('episode_id'):
            payload.update(self._target_scope(db, payload))
        target, project_id, episode_id = self.review_target(db, payload)
        result = {'provider': 'deepseek_harness', 'stage': payload['stage'], 'rounds': 1,
                  'project_id': project_id, 'episode_id': episode_id, 'target_id': target.id,
                  'revision': target.data.get('revision')}
        if run := self.existing_review(db, target):
            return {**result, 'status': 'released', 'run_id': run.id, 'reason': '已由原作者自检放行，沿用原审核记录。'}
        request_id = f'drama-harness-review-{uuid5(NAMESPACE_URL, target.id).hex}'
        previous = db.get(Entity, request_id)
        if previous and previous.data.get('run_id'):
            run = db.get(Entity, previous.data['run_id'])
            return {**result, 'status': 'waiting' if run.status == 'released' else run.status,
                    'run_id': run.id, 'review_request_id': request_id,
                    'reason': '请在原 DeepSeek Harness 对话继续本轮审核或原作者自检。'}
        if target.data.get('pipeline_run_id'):
            return {**result, 'status': 'waiting', 'reason': '稿件已在 Harness 工作流中交付。请回原作者会话处理当前修订。'}
        if submit:
            db.scalar(select(Entity.id).where(Entity.id == target.id).with_for_update())
            previous = db.get(Entity, request_id)
            if previous is None:
                self.database.add(db, REVIEW_REQUEST_KIND, result, status='queued', parent=project_id, id=request_id)
            elif not previous.data.get('run_id') and previous.data['revision'] != result['revision']:
                self.database.change(previous, result)
        return {**result, 'status': 'awaiting_harness' if submit or previous else 'ready', 'review_request_id': request_id,
                'reason': '请在原 DeepSeek Harness 对话交接此审核。独立审核一轮，返修由原作者自检。'}

    def start_adopted_review(self, payload, conversation):
        review_id, author = payload.get('review_request_id'), payload.get('author_session_id')
        if not nonempty_text(review_id) or not nonempty_text(author) or len(author) > 128 or author == conversation:
            raise DramaError('INVALID_ARGUMENT', '请提供审核交接编号和原作者子会话')
        with self.lock, self.database.transaction() as db:
            handoff = db.scalar(select(Entity).where(Entity.id == review_id, Entity.kind == REVIEW_REQUEST_KIND).with_for_update())
            if not handoff:
                raise DramaError('NOT_FOUND', '审核交接未登记', 404)
            request = handoff.data
            if request.get('run_id'):
                return self._view(self._run(db, request['run_id'], conversation))
            key = 'prompt_id' if request['stage'] == '写提示词' else 'document_id'
            target, project_id, _ = self.review_target(db, {**request, key: request['target_id']})
            if request['revision'] != target.data.get('revision'):
                raise DramaError('CONFLICT', '交接后文稿版本有变化，请按当时的采用稿交接', 409)
            config = self.definition
            options = {'写剧本': config['production']['script']['review'], '导演设计': config['director']['review'],
                       '转分镜': config['production']['storyboard']['review'], '写提示词': config['production']['video_prompt']['review']}
            step = next(step for step in config['steps'] if step['id'] == options[request['stage']])
            project = self.mcp._project(db, project_id)
            resolved, missing = self.mcp._workflow_entry_rules(db, project, step['rules'])
            if missing:
                return {'status': 'waiting', 'missing': missing}
            rules = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']} for rule in resolved}
            clauses = review_clauses(list(rules.values()))
            body_field = 'prompt' if key == 'prompt_id' else 'draft'
            if not clauses or not nonempty_text(target.data.get(body_field)):
                raise DramaError('INVALID_ARGUMENT', '审核规则缺条款或稿件为空')
            run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, review_id).hex}'
            adopted = {'document_id': target.id, 'revision': request['revision']}
            inputs = {'adopted': adopted, 'review_stage': request['stage'], 'body_field': body_field,
                      'original_body': target.data[body_field]}
            package = self.mcp.stage_reviews.build(db, {**request, key: target.id})['package'] if self.mcp.stage_reviews else {}
            if package.get('stale_sources'):
                return {'status': 'waiting', 'missing': ['审核采用的原文行段已变化，请先核对采用版本']}
            inputs.update({field: package[field] for field in ('upstream', 'attachments', 'source_decisions', 'missing_note')
                           if package.get(field)})
            required_docs = [item for item in package.get('required', [])
                             if item.get('kind') == 'document' and item.get('role') == 'required']
            if required_docs:
                inputs['required_documents'] = [
                    {key: item.get(key) for key in ('id', 'title', 'doc_type', 'revision', 'content', 'scope')}
                    for item in required_docs]
            if body_field == 'prompt':
                storyboard = target.data.get('adopted_storyboard')
                if not storyboard:
                    docs = [doc for doc in self.database.list(db, 'drama_document', request['episode_id'])
                            if doc.status != 'deleted' and doc.data.get('type') == 'storyboard'
                            and nonempty_text(doc.data.get('draft')) and not doc.data.get('archived')]
                    if len(docs) != 1:
                        return {'status': 'waiting', 'missing': ['请确定本段采用的分镜稿及关键帧版本']}
                    storyboard = {'document_id': docs[0].id, 'revision': docs[0].data.get('revision') or 1}
                frames = confirmed_inputs(self.mcp.drama, db, request['episode_id'], project_id, target.parent, storyboard)
                if not frames:
                    return {'status': 'waiting', 'missing': ['请先交付并确认本段段首成品和其他当前关键帧']}
                inputs.update(adopted_storyboard=storyboard, confirmed_keyframes=frames, first_picture=frames[0]['image']['asset_id'])
            data = {'conversation': conversation, 'request': request, 'adopted': adopted, 'production_stage': 'adopted_review',
                    'inputs': inputs,
                    'fingerprint': config['fingerprint'], 'policy': config['review'], 'rules': rules,
                    'steps': {'production': {**step, 'outputs': ['body']}, 'production_review': step},
                    'project': {'name': project.data.get('name')}, 'reasoning_effort': 'off', 'document_delivery': [],
                    'clauses': clauses, 'tasks': [], 'agents': {'production': author},
                    'production_draft': {'body': target.data[body_field]}}
            self._enqueue_production_review(data)
            row = self.database.add(db, RUN_KIND, data, status='running', parent=project_id, id=run_id)
            self.database.change(handoff, {**request, 'run_id': run_id}, 'claimed')
            self._review_queue(db)
            return self._view(row)

    def _start_world(self, db, run_id, conversation, request):
        config = self.definition.get('world')
        if not config:
            raise DramaError('INVALID_ARGUMENT', '当前工作流未配置物理世界整理')
        starting = self.mcp.prepare_workflow(db, request, self.definition)
        if starting['missing']:
            return {**starting, 'status': 'waiting'}
        project = self.mcp._project(db, request['project_id'])
        episode = self.mcp._episode(db, request['episode_id'])
        drama = self.mcp.drama
        director = db.get(Entity, starting['adopted']['document_id'])
        script = db.get(Entity, starting['adopted_script']['document_id'])
        steps = {item['id']: item for item in self.definition['steps']}
        selected = {'world': steps[config['organize']], 'world_review': steps[config['review']]}
        frozen = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']}
                  for rule in starting['rules']}
        data = {'conversation': conversation, 'request': request, 'adopted': starting['adopted'],
                'adopted_script': starting['adopted_script'], 'fingerprint': self.definition['fingerprint'],
                'source_adopted': materials.adopted_source(script),
                'director': director.data['draft'], 'script': script.data['draft'],
                'world': world_assets(drama, db, project, episode),
                'project': {'name': project.data.get('name'), 'format': project.data.get('format'),
                            'episode_no': episode.data.get('no')},
                'prior_adoption': episode.data.get('physical_world_started'),
                'prior_check': episode.data.get('physical_world_check'),
                'steps': selected, 'rules': frozen, 'policy': self.definition['review'],
                'reasoning_effort': config['reasoning_effort'], 'document_delivery': config['document_delivery'],
                'revision_batch_size': config['revision_batch_size'],
                'clauses': review_clauses([frozen[title] for title in selected['world_review']['rules']], table_based=True),
                'tasks': [], 'agents': {'world': str(uuid4())}}
        self._enqueue(data, 'world', 'world', [None])
        row = self.database.add(db, RUN_KIND, data, status='running', parent=project.id, id=run_id)
        return self._view(row)

    def _start_production(self, db, run_id, conversation, request, *, prepared_inputs=None, author=None):
        stage = request['stage']
        plan = self.definition['production'].get(stage)
        if not plan:
            raise DramaError('INVALID_ARGUMENT', '此工序尚未配置自动派工')
        project = self.mcp._project(db, request['project_id'])
        episode = self.mcp._episode(db, request['episode_id'])
        if project.status == 'deleted' or episode.status == 'deleted' or episode.parent != project.id:
            raise DramaError('SCOPE_MISMATCH', '本集不属于指定项目或已移除')
        try:
            inputs = prepared_inputs or production_inputs(self.mcp, db, project, episode, stage, request,
                                                          self.definition, plan, conversation)
        except DramaError as error:
            if error.code != 'PHYSICAL_WORLD_NOT_READY':
                raise
            return {'status': 'waiting', 'missing': [error.message]}
        if inputs.get('missing'):
            return {'status': 'waiting', 'missing': inputs['missing']}
        if stage == 'video_prompt':
            segment = inputs['segment']
            fields = ('id', 'duration', 'shot_coverage', 'storyboard', 'dialogue', 'workflow_profile_id')
            comparable = {key: segment.get(key) for key in fields}
            previous = db.scalars(select(Entity).where(
                Entity.kind == RUN_KIND, Entity.parent == project.id,
                Entity.status.in_(('running', 'paused', 'released')),
                Entity.data['production_stage'].as_string() == 'video_prompt',
                Entity.data['conversation'].as_string() == conversation,
                Entity.data['request']['segment_id'].as_string() == segment['id'],
            ).order_by(Entity.created.desc(), Entity.id))
            for row in previous:
                used = row.data['inputs']
                if (used['adopted'] == inputs['adopted']
                        and {key: used['segment'].get(key) for key in fields} == comparable
                        and confirm_media(used['confirmed_keyframes'], inputs['confirmed_keyframes'])):
                    return self._view(row)
            images = [{key: frame[key] for key in ('id', 'shot', 'frame', 'image', 'grid') if key in frame}
                      for frame in inputs['confirmed_keyframes']]
            version = digest([project.id, episode.id, inputs['adopted'], comparable, images])
            run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{conversation}:video:{version}").hex}'
        reviews = []
        if stage == 'image_review':
            if not inputs['images'] and inputs.get('reused_keyframes'):
                return {'run_id': inputs['image_preparation_run_id'], 'status': 'released', 'stage': 'image_review',
                        'project_id': project.id, 'episode_id': episode.id, 'adopted': inputs['adopted'],
                        'documents': {'keyframes': inputs['reused_keyframes'], 'waiting': inputs['batch_waiting']}}
            owners = self._image_review_owners(db, project.id, episode.id, conversation)
            previous = {owners[item['request_id']].id: owners[item['request_id']]
                        for item in inputs['images'] if item['request_id'] in owners}
            reviews = [self._view(row) for row in previous.values()]
            fresh = [item for item in inputs['images'] if item['request_id'] not in owners]
            if not fresh:
                return {**self._image_review_view(reviews), 'batch_waiting': inputs['batch_waiting']}
            inputs['comparison_images'] = [item for item in inputs['images'] if item['request_id'] in owners]
            inputs['images'] = fresh
            target = digest(sorted(item['request_id'] for item in fresh))
            run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{conversation}:image-review:{target}").hex}'
        steps = {item['id']: item for item in self.definition['steps']}
        selected = {'production': steps[plan['step']]}
        if plan.get('review'):
            selected['production_review'] = steps[plan['review']]
        evidence_step = steps.get(plan.get('evidence_review'))
        if evidence_step:
            selected['production_evidence_review'] = evidence_step
        titles = list(dict.fromkeys(title for name, step in selected.items() if name != 'production_evidence_review'
                                    for title in step['rules']))
        resolved, missing = self.mcp._workflow_entry_rules(db, project, titles)
        if missing:
            return {'status': 'waiting', 'missing': missing}
        frozen = {rule['title']: {**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']} for rule in resolved}
        clauses = (review_clauses([frozen[title] for title in selected['production_review']['rules']],
                                  table_based=stage in ('image_prepare', 'image_review')) if plan.get('review') else [])
        data = {'conversation': conversation, 'request': request, 'adopted': inputs['adopted'],
                'production_stage': stage, 'inputs': inputs, 'steps': selected, 'rules': frozen,
                'project': {'name': project.data.get('name'), 'format': project.data.get('format'),
                            'episode_no': episode.data.get('no')},
                'policy': self.definition['review'], 'fingerprint': self.definition['fingerprint'],
                'reasoning_effort': plan['reasoning_effort'], 'document_delivery': ['production', 'production_release'],
                'model': plan.get('model'), 'max_output_tokens': plan['max_output_tokens'],
                'revision_batch_size': plan['revision_batch_size'],
                'clauses': clauses, 'tasks': [], 'agents': {'production': author or str(uuid4())}}
        if evidence_step:
            data['evidence_model_sections'] = plan['evidence_model_sections']
            data['evidence_comparison_sections'] = plan['evidence_comparison_sections']
            data['document_delivery'].append('production_evidence_release')
        if stage == 'image_review':
            data['production_draft'] = {'images': inputs['images']}
            data['agents']['production'] = inputs['image_author']
            self._enqueue(data, 'production_review', None, [None] * len(clauses), clauses)
        else:
            self._enqueue(data, 'production', 'production', inputs['ranges'])
        row = self.database.add(db, RUN_KIND, data, status='running', parent=project.id, id=run_id)
        if stage == 'image_review':
            self._review_queue(db)
        view = self._view(row)
        if reviews:
            view = self._image_review_view([view, *reviews])
        return {**view, 'batch_waiting': inputs['batch_waiting']} if stage == 'image_review' else view

    @staticmethod
    def _image_review_owners(db, project_id, episode_id, conversation):
        rows = db.scalars(select(Entity).where(
            Entity.kind == RUN_KIND, Entity.parent == project_id,
            Entity.data['production_stage'].as_string() == 'image_review',
            Entity.data['conversation'].as_string() == conversation,
            Entity.data['request']['episode_id'].as_string() == episode_id,
        ).order_by(Entity.created, Entity.id))
        owners = {}
        for row in rows:
            for item in row.data['inputs']['images']:
                owners.setdefault(item['request_id'], row)
        return owners

    @staticmethod
    def _image_review_view(reviews):
        if len(reviews) == 1:
            return reviews[0]
        return {**reviews[0], 'review_runs': reviews}

    def _enqueue(self, data, phase, agent, ranges, clauses=None):
        step = data['steps'][STEP_PHASE.get(phase, phase)]
        name = {'release': '原导演自检', 'world_release': '物理世界整理自检',
                'production_evidence_release': '白模与摆位自检'}.get(phase, step['name'])
        for index, scope in enumerate(ranges):
            task = {'id': uuid4().hex, 'phase': phase,
                    'name': name, 'outputs': step['outputs'],
                    'scope': scope, 'agent': data['agents'].get(agent), 'state': 'ready', 'order': index}
            if clauses is not None:
                task['clause'] = clauses[index]
            data['tasks'].append(task)

    def _review_queue(self, db):
        db.flush()
        ids = list(db.scalars(select(Entity.id).where(Entity.kind == RUN_KIND, Entity.status == 'running')
                              .order_by(Entity.created, Entity.id)))
        if not ids:
            return
        candidates = {row.id: row for row in db.scalars(select(Entity).where(Entity.id.in_(ids)))}
        pending = []
        loads = Counter()
        for run_id in ids:
            row = candidates[run_id]
            data = deepcopy(row.data)
            tasks = [task for task in data['tasks'] if task['phase'] in REVIEW_PHASES and task['state'] in ACTIVE_TASKS]
            if tasks:
                pending.append((row, data, tasks))
                loads.update(task['agent'] for task in tasks if task['state'] == 'running' and task['agent'])
        limit = self.definition['review']['concurrent_reviewers']
        for row, data, tasks in pending:
            reviewers = [agent for role, agent in data['agents'].items() if role.startswith('review_')]
            capacity = data['policy']['reviewer_capacity']
            for task in (item for item in tasks if item['state'] == 'ready'):
                reserved = task['agent']
                available = (reserved if reserved and loads[reserved] < capacity
                             and (reserved in loads or len(loads) < limit) else None)
                if available is None:
                    available = next((agent for agent in reviewers if 0 < loads[agent] < capacity), None)
                if available is None and len(loads) < limit:
                    available = next((agent for agent in reviewers if not loads[agent]), None)
                    if available is None:
                        available = str(uuid4())
                        data['agents'][f'review_{len(reviewers) + 1}'] = available
                        reviewers.append(available)
                task['agent'] = available
                if available:
                    loads[available] += 1
            if data != row.data:
                self.database.change(row, data)
                # Readers take the same lock, so they only see committed assignments.
                self._notify(row.id)

    def _revision_batches(self, data, author, batch_size):
        total = len(data['issues'])
        if total <= batch_size:
            return False
        phase = f'{author}_revision'
        if phase not in data['document_delivery']:
            data['document_delivery'].append(phase)
        self._enqueue(data, phase, author, [{'start': start, 'end': min(start + batch_size, total)}
                                          for start in range(0, total, batch_size)])
        return True

    def _enqueue_production_review(self, data):
        self._enqueue(data, 'production_review', None, [None] * len(data['clauses']), data['clauses'])

    def _enqueue_evidence_review(self, db, row, data, checked):
        capture_ids = {key for item in checked.values() for key in item['captures']}
        if not capture_ids:
            data['white_evidence'] = checked
            return False
        step = data['steps'].get('production_evidence_review')
        if not step:
            raise DramaError('INVALID_ARGUMENT', '当前工作流未配置白模与摆位审核')
        project = self.mcp._project(db, row.parent)
        rules, missing = self.mcp._workflow_entry_rules(db, project, step['rules'])
        if missing:
            raise DramaError('INVALID_ARGUMENT', '；'.join(missing))
        rules = [{**rule, 'body': db.get(Entity, rule['knowledge_id']).data['body']} for rule in rules]
        data['rules'].update({rule['title']: rule for rule in rules})
        model_clauses = review_clauses(rules[:1], sections=data['evidence_model_sections'])
        capture_clauses = review_clauses(rules[1:], table_based=True)
        comparison = set(data.get('evidence_comparison_sections', []))
        compare_clauses = [clause for clause in capture_clauses if clause['number'] in comparison]
        if {clause['number'] for clause in compare_clauses} != comparison:
            raise DramaError('INVALID_ARGUMENT', '摆位审核规则缺少工作流配置的跨帧或机位检查章节')
        capture_clauses = [clause for clause in capture_clauses if clause['number'] not in comparison]
        models, scenes = defaultdict(list), defaultdict(list)
        for capture in data['inputs']['white_model_captures']:
            if capture['id'] not in capture_ids:
                continue
            models[capture['source_chain'][-1]['id']].append(capture['id'])
            scenes[capture['scene_id']].append(capture['id'])
            scope = {'kind': 'capture', 'capture_ids': [capture['id']]}
            self._enqueue(data, 'production_evidence_review', None, [scope] * len(capture_clauses), capture_clauses)
        for model_id, captures in models.items():
            scope = {'kind': 'model', 'model_id': model_id, 'capture_ids': captures}
            self._enqueue(data, 'production_evidence_review', None, [scope] * len(model_clauses), model_clauses)
        for scene_id, captures in scenes.items():
            scope = {'kind': 'scene', 'scene_id': scene_id, 'capture_ids': captures}
            self._enqueue(data, 'production_evidence_review', None, [scope] * len(compare_clauses), compare_clauses)
        data['white_evidence'] = checked
        return True

    def _advance(self, db, row, data, phase):
        tasks = [task for task in data['tasks'] if task['phase'] == phase]
        if phase == 'production' and data['production_stage'] == 'script':
            if any(task['state'] == 'received' and task['result']['episode_complete'] for task in tasks):
                for task in tasks:
                    if task['state'] == 'ready':
                        task['state'] = 'unused'
        if any(task['state'] in ACTIVE_TASKS for task in tasks):
            return row.status
        result = [task['result'] for task in tasks if task['state'] == 'received']
        artistic = data.get('artistic')
        if artistic and phase == 'ideas':
            artistic['initial_plan'] = result[0]
            self._enqueue(data, 'artistic_explore', 'creative', [None])
        elif phase == 'artistic_explore':
            artistic['plan'] = result[0]
            self._enqueue(data, 'artistic_text', 'creative', [None])
        elif phase == 'artistic_text':
            artistic.update(plan=result[0]['plan'], text=result[0]['text'])
            self._enqueue(data, 'analysis', 'director', [None])
        elif phase == 'ideas':
            data['ideas'] = result
            self._enqueue(data, 'analysis', 'director', [None])
        elif phase == 'analysis':
            data['analysis'] = result[0]
            if artistic:
                artistic['analysis_ref'], data['analysis'] = self._save_director_document(
                    db, row, '导演分析稿', 'director_analysis', result[0], {'adopted_script': data['adopted']})
            self._enqueue(data, 'design', 'director', [None] if artistic else data['ranges'])
        elif phase == 'design':
            data['draft'] = result
            self._enqueue(data, 'review', None, [None] * len(data['clauses']), data['clauses'])
        elif phase == 'world':
            data['world_draft'] = result[0]
            self._enqueue(data, 'world_review', None, [None] * len(data['clauses']), data['clauses'])
        elif phase == 'production':
            stage = data['production_stage']
            final = result if stage == 'script' else merge_storyboard(result) if stage == 'storyboard' else result[0]
            if stage == 'image_prepare' and final['requests']:
                checked = validate_image_preparation(self.mcp, db, data, final)
                data['production_draft'] = final
                if self._enqueue_evidence_review(db, row, data, checked):
                    return 'running'
            if not data['clauses'] or (stage == 'image_prepare' and not final['requests']):
                data['documents'] = publish_production(self.mcp, db, row, data, final)
                return 'released'
            data['production_draft'] = final
            self._enqueue_production_review(data)
        elif phase == 'production_evidence_review':
            data['evidence_issues'] = [{**issue, 'id': f"{task['id']}:{index + 1}", 'clause': task['clause']['number'],
                                        'scope': task['scope']}
                                       for task in tasks for index, issue in enumerate(task['result']['issues'])]
            self._enqueue(data, 'production_evidence_release', 'production', [None])
        elif phase == 'production_evidence_release':
            final = data['production_draft']
            if not final['requests']:
                data['documents'] = publish_production(self.mcp, db, row, data, final)
                return 'released'
            self._enqueue_production_review(data)
        elif phase in REVIEW_PHASES:
            data['issues'] = [{**issue, 'id': f"{task['id']}:{index + 1}", 'clause': task['clause']['number']}
                              for task in tasks for index, issue in enumerate(task['result']['issues'])]
            release, author = ('world_release', 'world') if phase == 'world_review' else ('release', 'director')
            if phase == 'production_review':
                release, author = 'production_release', 'production'
            if author in ('world', 'production') and data.get('production_stage') != 'image_review' and self._revision_batches(
                    data, author, data.get('revision_batch_size', 12)):
                return 'running'
            self._enqueue(data, release, author, [None])
        elif phase == 'world_revision':
            self._enqueue(data, 'world_release', 'world', [None])
        elif phase == 'production_revision':
            self._enqueue(data, 'production_release', 'production', [None])
        elif phase == 'world_release':
            data['documents'] = result[0]['documents']
            return 'released'
        elif phase == 'production_release':
            documents = result[-1]['documents']
            if data['production_stage'] == 'image_review':
                documents = {**documents, 'keyframes': [*data.get('documents', {}).get('keyframes', []),
                                                         *documents['keyframes']]}
                remaining = documents['remaining_requests']
                data['image_remaining'] = remaining
                if remaining:
                    data['documents'] = documents
                    data['error'] = '剩余成品需返修，原作者可复核实际新图'
                    self._enqueue(data, 'production_release', 'production', [None])
                    return 'paused'
            data['documents'] = documents
            return 'released'
        else:
            data['documents'] = self._publish(db, row, data, result[0]['design'])
            return 'released'
        return 'running'

    def _save_director_document(self, db, row, title, kind, result, references):
        document = save_stage_document(self.mcp.drama, db, row, title, kind, document_body(title, result), references)
        body = {**result, '编号': document['id'], '修订': document['revision']}
        record = db.get(Entity, document['id'])
        self.database.change(record, {**record.data, 'draft': document_body(title, body)})
        return document, body

    def _publish(self, db, row, data, final):
        if data.get('artistic'):
            episode_id = data['request']['episode_id']
            drama = self.mcp.drama
            current_document(drama, db, episode_id, data['adopted'], 'script')
            analysis = data['artistic']['analysis_ref']
            record = current_document(drama, db, episode_id,
                                      {'document_id': analysis['id'], 'revision': analysis['revision']}, 'director_analysis')
            if data['final_analysis'] != data['analysis']:
                revised = {**data['final_analysis'], '编号': record.id, '修订': analysis['revision'] + 1}
                drama.upload_document(db, record.id, {'version': record.version, 'revision': analysis['revision']},
                                      document_body('导演分析稿', revised))
                analysis = {'id': record.id, 'revision': record.data['revision']}
            design = deepcopy(final[0][data['steps']['design']['outputs'][0]])
            design['首部']['关联分析稿'] = f"{analysis['id']}（修订 {analysis['revision']}）"
            adopted = {'adopted_script': data['adopted'],
                       'adopted_analysis': {'document_id': analysis['id'], 'revision': analysis['revision']}}
            document, _ = self._save_director_document(db, row, '导演设计', 'director_design', design, adopted)
            return {'director_analysis': analysis, 'director_design': document}
        published = {}
        for field, title, result in [('director_analysis', '导演分析稿', data['analysis']),
                                     ('director_design', '导演设计', final)]:
            content = json.dumps(result, ensure_ascii=False, indent=2)
            document = self.mcp.drama.create_document(db, {'project_id': row.parent,
                'episode_id': data['request']['episode_id'], 'type': field, 'title': title,
                'draft': f'# {title}\n\n```json\n{content}\n```\n'})
            record = db.get(Entity, document['id'])
            self.database.change(record, {**record.data, 'pipeline_run_id': row.id,
                                 'adopted_script': data['adopted']})
            published[field] = {'id': record.id, 'revision': record.data['revision']}
        return published

    def _packet(self, data, task, full_context=False):
        phase = task['phase']
        step = data['steps'][STEP_PHASE.get(phase, phase)]
        scope = task['scope']
        previous = [item for item in data['tasks'] if item['agent'] == task['agent'] and item['state'] == 'received']
        initial = full_context or not previous
        if phase == 'production_review':
            initial = full_context or not any(item['phase'] == phase for item in previous)
        packet = {'task_id': task['id'], 'agent': task['agent'], 'phase': phase, 'name': task['name'],
                  'instruction': step['instructions'], 'outputs': task['outputs'], 'scope': scope,
                  'adopted': data['adopted'],
                  'reasoning_effort': data['reasoning_effort'],
                  'delivery': 'document' if phase in data.get('document_delivery',
                                      self.definition['director']['document_delivery']) else 'tool'}
        if initial:
            packet['project'] = data['project']
            if 'world' in data:
                packet['world'] = data['world']
        if data.get('artistic'):
            return self._artistic_packet(data, task, packet, initial)
        if phase.startswith('production'):
            return self._production_packet(data, task, packet, previous, initial)
        if phase in REVIEW_PHASES:
            clause = dict(task['clause'])
            if initial and phase == 'review':
                packet.update(script=data['script'], analysis=data['analysis'], design=data['draft'])
            elif initial:
                packet.update(script=data['script'], director=data['director'], adopted_script=data['adopted_script'],
                              candidate=data['world_draft'], rules=list(data['rules'].values()))
            elif any(item.get('clause', {}).get('rule') == clause['rule'] for item in previous):
                clause.pop('shared', None)
            return {**packet, 'outputs': ['clause', 'verdict', 'reason', 'issues'], 'clause': clause}
        if phase == 'release':
            return {**packet, 'design': data['draft'], 'issues': data['issues'], 'delivery_error': task.get('error'),
                    'scene_locations_by_batch': scene_locations(data['draft'], task['outputs'][0])}
        if phase in {'world', 'world_revision', 'world_release'}:
            packet.update(adopted_script=data['adopted_script'], delivery_error=task.get('error'))
            if phase == 'world' or initial:
                packet.update(script=data['script'], director=data['director'],
                              rules=[data['rules'][title] for title in step['rules']])
            if phase in {'world_revision', 'world_release'}:
                packet.update(candidate=data['world_draft'], issues=[{**item, 'no': i}
                              for i, item in enumerate(issue_scope(data, task), 1)],
                              check_numbers=self.mcp.drama.PHYSICAL_CHECKS,
                              revisions_complete=phase == 'world_release' and bool(data.get('world_resolutions')))
            return packet
        known = {title for item in previous for title in data['steps'][item['phase']]['rules']} if not initial else set()
        packet['rules'] = [data['rules'][title] for title in step['rules'] if title not in known]
        packet['script'] = ('\n'.join(data['script'].splitlines()[scope['start'] - 1:scope['end']])
                            if scope else data['script'])
        if phase == 'analysis' or (phase == 'design' and initial):
            packet['ideas'] = data['ideas']
        if phase == 'design' and initial:
            packet['analysis'] = data['analysis']
        return packet

    def _artistic_packet(self, data, task, packet, initial):
        phase, artistic = task['phase'], data['artistic']
        packet['artistic_flow'] = True
        packet['max_output_tokens'] = artistic['settings'].get('max_output_tokens', 32768)
        packet['delivery_error'] = task.get('error')
        if initial:
            packet.update(script=data['script'], production_context=data['production_context'])
        if phase in director_work.ART_PHASES:
            if initial:
                packet['rules'] = [data['rules'][title] for title in data['steps'][phase]['rules']]
            if phase == 'artistic_explore':
                packet.update(initial_plan=artistic['initial_plan'], inspiration_modules=artistic['draw']['modules'])
            if phase == 'artistic_text':
                packet['plan'] = artistic['plan']
                if initial:
                    packet['inspiration_modules'] = artistic['draw']['modules']
            return packet
        if phase == 'review':
            clause = dict(task['clause'])
            if initial:
                packet.update(analysis=data['analysis'], analysis_ref=artistic['analysis_ref'], design=data['draft'],
                              plan=artistic['plan'], artwork=artistic['text'],
                              rules=[data['rules'][title] for title in data['steps']['design']['rules']])
                if data.get('source_excerpt'):
                    packet['source_excerpt'] = data['source_excerpt']
                else:
                    packet['missing_evidence'] = ['未取得与本次采用剧本对应的确定原文范围']
            else:
                clause.pop('shared', None)
            return {**packet, 'outputs': ['clause', 'verdict', 'reason', 'issues'], 'clause': clause}
        if phase == 'release':
            packet.update(analysis=data['analysis'], analysis_ref=artistic['analysis_ref'], design=data['draft'],
                          issues=data['issues'], scene_locations_by_batch=scene_locations(data['draft'], task['outputs'][0]))
        elif phase == 'analysis' or initial:
            packet.update(plan=artistic['plan'], artwork=artistic['text'],
                          rules=[data['rules'][title] for title in data['steps'][phase]['rules']])
        if phase == 'design':
            packet.update(analysis=data['analysis'], analysis_ref=artistic['analysis_ref'])
        return packet

    def _production_packet(self, data, task, packet, previous, initial):
        phase, stage, scope = task['phase'], data['production_stage'], task['scope']
        inputs = {key: value for key, value in data['inputs'].items() if key not in ('ranges', 'units', 'original_body')}
        packet.update(production_stage=stage, delivery_error=task.get('error'), model=data.get('model'),
                      max_output_tokens=data.get('max_output_tokens'))
        if phase == 'production_evidence_review':
            captures = [item for item in inputs['white_model_captures'] if item['id'] in scope['capture_ids']]
            allowed = set(scope['capture_ids'])
            requests = [item for item in data['production_draft']['requests'] if allowed.intersection(
                        data['white_evidence'][item['image_no'].strip()]['captures'])]
            evidence = {'white_model_captures': captures}
            if initial:
                evidence.update({key: inputs.get(key) for key in ('storyboard', 'world', 'director', 'image_plan', 'scene_profiles')})
            return {**packet, 'inputs': evidence, 'candidate': {'requests': requests}, 'clause': task['clause'],
                    'media_count': len(self._automatic_media(data, task)),
                    'outputs': ['clause', 'verdict', 'reason', 'issues']}
        if phase == 'production_review':
            clause = dict(task['clause'])
            if initial:
                packet.update(inputs=inputs, candidate=data['production_draft'], rules=list(data['rules'].values()))
                packet['media_count'] = len(self._automatic_media(data, task))
            else:
                clause.pop('shared', None)
            return {**packet, 'outputs': ['clause', 'verdict', 'reason', 'issues'], 'clause': clause}
        if phase in ('production_revision', 'production_release', 'production_evidence_release'):
            if not initial:
                inputs = {key: value for key, value in inputs.items() if key not in ('source', 'director', 'world', 'storyboard')}
            complete = phase == 'production_release' and bool(data.get('production_resolutions'))
            packet.update(inputs=inputs, candidate=data['production_draft'], revisions_complete=complete,
                          issues=[{**item, 'no': i} for i, item in enumerate(issue_scope(data, task), 1)] if not complete else [],
                          required_units=data['inputs'].get('units', []))
            if stage == 'image_review' and 'image_remaining' in data:
                packet['remaining_image_requests'] = data['image_remaining']
            if initial or stage in ('image_prepare', 'image_review'):
                packet['media_count'] = len(self._automatic_media(data, task))
            if stage == 'storyboard':
                packet['storyboard_locations'] = storyboard_locations(data['production_draft'])
                packet['handoff_locations'] = [[index, item['类别'], item['事项或实际编号']]
                    for index, item in enumerate(data['production_draft']['二_制作交接'])]
            return packet
        step = data['steps']['production']
        if initial:
            packet['rules'] = [data['rules'][title] for title in step['rules']]
            packet['media_count'] = len(self._automatic_media(data, task))
        if stage == 'script':
            source = dict(inputs['source'])
            first = scope['start'] - source['start']
            source['content'] = '\n'.join(source['content'].split('\n')[first:first + scope['end'] - scope['start'] + 1])
            source['start'], source['end'] = scope['start'], scope['end']
            inputs['source'] = source
            if previous and not initial:
                inputs = {'source': source, 'previous_handoff': previous[-1]['result']['handoff']}
        elif stage == 'storyboard' and scope:
            director = director_parts(inputs['director'])
            inputs['director'] = director[scope['batch']]
            if previous:
                batches = [item['result'] for item in previous]
                inputs['previous_storyboard_tail'] = batches[-1]['场'][-1]['组'][-1]
                if not initial:
                    inputs.pop('world', None)
        elif stage == 'image_plan':
            inputs['shot_manifest'] = [
                {'scene': scene, 'shot': shot['镜号'], 'source_duration': seconds(shot['采用秒数'])}
                for scene, shot in storyboard_shots(structured(inputs['storyboard']))
            ]
        return {**packet, 'inputs': inputs}

    @staticmethod
    def _media_refs(data, task, *, include_comparison=True):
        stage, phase = data.get('production_stage'), task['phase']
        inputs = data.get('inputs') or {}
        if stage == 'image_review':
            images = inputs.get('replacement_images', inputs['images']) if phase == 'production_release' else inputs['images']
            if phase == 'production_review' and include_comparison:
                images = [*images, *inputs.get('comparison_images', [])]
            return list({(ref['asset_id'], ref['media_key']): ref for item in images
                         for ref in (item['image'], *item['references']) if ref.get('asset_id') and ref.get('media_key')}.values())
        if stage == 'video_prompt' or (stage == 'adopted_review' and inputs.get('confirmed_keyframes')):
            return [frame['image'] for frame in inputs['confirmed_keyframes']]
        if stage == 'image_prepare' and phase in ('production', 'production_evidence_review', 'production_evidence_release'):
            only = set(task['scope']['capture_ids']) if phase == 'production_evidence_review' else None
            images = [item['image'] for item in inputs.get('white_model_captures', []) if only is None or item['id'] in only]
            return list({(image['asset_id'], image['media_key']): image for image in images}.values())
        if stage == 'image_prepare' and phase in REVIEW_PHASES | {'production_release'}:
            refs = [item for request in (data.get('white_evidence') or {}).values() for item in request['bindings']]
            return list({(item['asset_id'], item['media_key']): item for item in refs}.values())
        return []

    def evidence(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation)
            task = self._task(row.data, payload.get('task_id'))
            if row.status != 'running' or task['state'] != 'running':
                raise DramaError('CONFLICT', '只有执行中的任务可领取采用图片', 409)
            files = [self._material_file(db, row, ref) for ref in self._automatic_media(row.data, task)]
        return self._read_images(files)

    def _automatic_media(self, data, task):
        refs = self._media_refs(data, task, include_comparison=False)
        return refs[:2] if data.get('production_stage') == 'image_prepare' else refs

    @staticmethod
    def _material_file(db, row, ref):
        asset = db.get(Entity, ref['asset_id'])
        version = ref.get('version', ref.get('asset_version'))
        if (not asset or asset.kind != 'drama_asset' or asset.parent != row.parent or asset.status != 'active'
                or asset.data.get('media_key') != ref['media_key']
                or (version is not None and version != asset.version)):
            raise DramaError('CONFLICT', '采用图片版本已变化', 409)
        return asset.id, ref['media_key'], asset.data.get('mime')

    def _read_images(self, files):
        store = getattr(self.mcp.service, 'store', None)
        limit, blocks = 32 * 1024 * 1024, []
        for asset_id, key, mime in files:
            if not store or mime not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}:
                raise DramaError('INVALID_ARGUMENT', '采用图片无法读取或格式不受支持')
            try:
                with store.get(key) as source:
                    raw = source.read(limit + 1)
            except OSError as exc:
                raise DramaError('NOT_FOUND', '采用图片文件缺失', 404) from exc
            if not raw or len(raw) > limit:
                raise DramaError('INVALID_ARGUMENT', '当前任务的图片资料为空或超过读取上限，请按图拆分')
            limit -= len(raw)
            blocks.append({'type': 'image', 'name': asset_id, 'mediaType': mime,
                           'data': base64.b64encode(raw).decode('ascii')})
        return blocks

    def _materials(self, data, task, packet):
        return materials.catalog(data, task, packet, self._media_refs(data, task),
                                 include_project_assets=task['phase'] not in REVIEW_PHASES)

    def read_material(self, run_id, conversation, payload):
        key = payload.get('material_id')
        if not isinstance(key, str) or not key:
            raise DramaError('INVALID_ARGUMENT', '请选择已派发的资料编号')
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation)
            task = self._task(row.data, payload.get('task_id'))
            if not task['agent'] or task['agent'] != payload.get('agent'):
                raise DramaError('SCOPE_MISMATCH', '只能由本任务的子 Agent 领取资料', 403)
            if row.status != 'running' or task['state'] != 'running':
                raise DramaError('CONFLICT', '只有执行中的任务可领取资料', 409)
            item = self._materials(row.data, task, self._packet(row.data, task)).get(key)
            if not item:
                raise DramaError('NOT_FOUND', '资料不在本任务的领取范围内', 404)
            public = materials.public_materials({key: item})[0]
            if payload.get('view_model') is True:
                return {**public, 'model_chain': materials.model_chain(self.mcp, db, item)}
            if item['kind'] != '图片':
                return {**public, **materials.read_text(self.mcp, db, item, payload)}
            file = self._material_file(db, row, item)
        return {**public, 'media': self._read_images([file])}

    def submit_images(self, payload):
        queue = self.mcp.queue
        with self.lock, self.database.transaction() as db:
            run, rows = prepared_requests(db, payload.get('image_preparation_run_id'), payload.get('conversation'),
                                          payload.get('project_id'), payload.get('episode_id'))
            if 'expected_request_ids' in payload and (payload['expected_request_ids'] != [row.id for row in rows]
                                                      or run.data.get('continued_in')):
                raise DramaError('CONFLICT', '生图批次已变化，请使用原对话最新批次的执行脚本', 409)
            ids = [row.id for row in rows if row.status not in ('uploaded', 'applied') and
                   not row.data.get('pipeline_route_recheck') and not row.data.get('pipeline_reused') and
                   row.data.get('generation_status') not in ACTIVE_IMAGE_JOBS | {'failed', 'oom', 'cancelled'}]
        if ids and (queue is None or not queue.config['enabled']):
            status = self.image_status(payload)
            return {**status, 'status': 'waiting', 'missing': ['生图执行队列当前未启用', *status['missing']]}
        response = queue.submit_images(request_ids=ids) if ids else {'submitted': [], 'skipped': []}
        status = self.image_status(payload)
        if status['status'] == 'waiting' and response.get('skipped'):
            status['missing'] = list(dict.fromkeys([*status['missing'], *(item['reason'] for item in response['skipped'])]))
        return {**response, **status}

    def image_status(self, payload):
        with self.lock, self.database.transaction() as db:
            run, rows = prepared_requests(db, payload.get('image_preparation_run_id'), payload.get('conversation'),
                                          payload.get('project_id'), payload.get('episode_id'))
            active, reviewable = [], []
            reused = run.data['documents'].get('reused_keyframes', [])
            missing = [f"{item.get('scope', '')}：{item.get('reason') or item.get('need', '')}"
                       if isinstance(item, dict) else str(item) for item in run.data['documents'].get('waiting', [])]
            if not rows and not missing and not reused:
                missing = ['当前没有可出图的生图需求']
            for row in rows:
                state = row.data.get('generation_status')
                if row.data.get('pipeline_reused'):
                    continue
                if row.status in ('uploaded', 'applied'):
                    if row.data.get('shot') or row.data.get('frame') is not None or row.data.get('pipeline_camera'):
                        reviewable.append(row.id)
                    continue
                if state in ACTIVE_IMAGE_JOBS:
                    active.append(row.id)
                elif row.data.get('pipeline_route_recheck'):
                    missing.append(f"{row.data.get('image_no') or row.id}：参考资料已更新，待回判路线")
                else:
                    reason = row.data.get('generation_error') or '尚未获得可用于出图的资料'
                    missing.append(f"{row.data.get('image_no') or row.id}：{reason}")
        if active and getattr(self.mcp.queue, 'paused', False):
            return {'status': 'waiting', 'pending': active, 'missing': ['生图执行队列已暂停', *missing],
                    'reviewable': reviewable, 'reused_keyframes': reused}
        return {'status': 'generating' if active else 'waiting' if missing else 'ready',
                'pending': active, 'missing': missing, 'reviewable': reviewable, 'reused_keyframes': reused}

    async def image_events(self, payload):
        loop, wake = asyncio.get_running_loop(), asyncio.Event()
        queue = self.mcp.queue

        def notify():
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

        queue.image_result_hooks.add(notify)
        try:
            while True:
                wake.clear()
                view = await asyncio.to_thread(self.image_status, payload)
                yield f'data: {json.dumps(view, ensure_ascii=False)}\n\n'
                if view['status'] != 'generating':
                    return
                await wake.wait()
        finally:
            queue.image_result_hooks.discard(notify)

    def _task(self, data, task_id):
        task = next((item for item in data['tasks'] if item['id'] == task_id), None)
        if task is None:
            raise DramaError('NOT_FOUND', '导演任务不存在', 404)
        return task

    def _refresh_white_evidence(self, db, project_id, data):
        inputs = data['inputs']
        assets = asset_inputs(self.mcp.drama, db, project_id)
        captures = white_capture_inputs(self.mcp.drama, db, inputs['segments'], inputs['adopted'], assets)
        if captures == inputs.get('white_model_captures') and assets == inputs['available_assets']:
            return False
        inputs.update(white_model_captures=captures, available_assets=assets)
        return True

    def claim(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True)
            data = deepcopy(row.data)
            task = self._task(data, payload.get('task_id'))
            if task['state'] == 'received':
                return {'receipt': task['receipt']}
            if row.status != 'running' or task['id'] not in {item['task_id'] for item in self._view(row)['active']}:
                raise DramaError('CONFLICT', '当前任务尚不能领取', 409)
            changed = False
            if task['phase'] == 'artistic_explore' and 'draw' not in data['artistic']:
                artistic = data['artistic']
                artistic['draw'] = director_work.draw_inspiration(artistic['settings'], artistic['library_hash'])
                changed = True
            if data.get('production_stage') == 'image_plan' and 'scene_profiles' not in data['inputs']:
                data['inputs']['scene_profiles'] = scene_profile_inputs(self.mcp.drama, db, row.parent)
                changed = True
            if 'skill_refs' not in data:
                project = self.mcp._project(db, row.parent)
                stage = data['inputs']['review_stage'] if data.get('production_stage') == 'adopted_review' else self._view(row)['stage']
                data['skill_refs'] = materials.skill_refs(self.database, db, project, stage)
                changed = True
            elif any('description' not in ref for ref in data['skill_refs']):
                materials.fill_legacy_skill_metadata(db, data['skill_refs'])
                changed = True
            if task['state'] == 'ready':
                task['state'] = 'running'
                changed = True
            if task['phase'] == 'production_release' and data.get('production_stage') == 'image_review':
                actual, waiting = image_review_candidates(db, data, row.parent)
                if not waiting and actual and actual != data['inputs'].get('replacement_images', data['inputs']['images']):
                    data['inputs']['replacement_images'] = actual
                    changed = True
            if task['phase'] == 'production_evidence_release' and self._refresh_white_evidence(db, row.parent, data):
                changed = True
            if changed:
                self.database.change(row, data)
            packet = self._packet(data, task, full_context=payload.get('full_context') is True)
            packet['materials'] = materials.public_materials(self._materials(data, task, packet))
            return packet

    def submit(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True)
            data = deepcopy(row.data)
            task = self._task(data, payload.get('task_id'))
            if task['agent'] != payload.get('agent'):
                raise DramaError('SCOPE_MISMATCH', '该交稿须由原任务指定的子 Agent 提交', 403)
            result = payload.get('result')
            fingerprint = digest(result)
            if task['state'] == 'received':
                if task['fingerprint'] != fingerprint:
                    raise DramaError('ALREADY_RECEIVED', '该任务已有不同交稿，将保留原回执', 409,
                                     extra={'receipt': task['receipt']})
                return task['receipt']
            if row.status != 'running' or task['state'] != 'running':
                raise DramaError('CONFLICT', '任务尚未领取或工作流已暂停', 409)
            if task['phase'] == 'design' and isinstance(result, dict):
                if data.get('artistic') and result.get('结构版本') == '导演设计v1':
                    result = {task['outputs'][0]: result}
                elif not data.get('artistic'):
                    result = normalize_design(result, task['outputs'])
            if task['phase'] == 'world' and isinstance(result, dict):
                result = normalize_world(result, task['outputs'])
            if task['phase'] in ('world_revision', 'world_release') and isinstance(result, dict):
                if task['phase'] == 'world_release' and data.get('world_resolutions'):
                    result = {**result, 'resolutions': data['world_resolutions']}
                else:
                    result = expand_resolutions(result, issue_scope(data, task))
            if task['phase'] in ('production_revision', 'production_release', 'production_evidence_release') and isinstance(result, dict):
                if task['phase'] == 'production_release' and data.get('production_resolutions'):
                    result = {**result, 'resolutions': data['production_resolutions']}
                else:
                    result = expand_resolutions(result, issue_scope(data, task))
            final = check_result(task, result, data)
            if data.get('production_stage') == 'image_prepare' and task['phase'] in (
                    'production_evidence_release', 'production_revision', 'production_release'):
                replacing = task['phase'] == 'production_evidence_release'
                if replacing:
                    self._refresh_white_evidence(db, row.parent, data)
                prepared = validate_image_preparation(self.mcp, db, data, final)
                previous = data.get('white_evidence')
                if previous is None and prepared:
                    raise DramaError('CONFLICT', '本轮备图按旧交付口径开工，请补齐资料后重新开工', 409)
                ensure_evidence_scope(previous or {}, prepared, replacing=replacing)
                data['white_evidence'] = prepared
                if replacing:
                    data['production_draft'] = final
            if task['phase'] == 'release':
                result = {**result, 'design': final}
                if data.get('artistic'):
                    analysis = data['analysis']
                    data['final_analysis'] = {**result.get('analysis', analysis),
                                              '编号': analysis['编号'], '修订': analysis['修订']}
            elif task['phase'] == 'artistic_text':
                result = {'plan': final[0], 'text': final[1]}
            elif task['phase'] == 'world_release':
                result = {**result, 'documents': publish_world(self.mcp.drama, db, row, data, final)}
            elif task['phase'] == 'world_revision':
                data['world_draft'] = final
                data.setdefault('world_resolutions', {}).update(result['resolutions'])
            elif task['phase'] == 'production_release':
                result = {**result, 'documents': publish_production(self.mcp, db, row, data, final)}
            elif task['phase'] == 'production_revision':
                data['production_draft'] = final
                data.setdefault('production_resolutions', {}).update(result['resolutions'])
            elif task['phase'] in REVIEW_PHASES:
                result = {**result, 'clause': task['clause']['number']}
            receipt = {'run_id': row.id, 'task_id': task['id'], 'agent': task['agent'],
                       'phase': task['phase'], 'receipt_id': uuid4().hex, 'fingerprint': fingerprint}
            task.update(state='received', result=result, receipt=receipt, fingerprint=fingerprint)
            status = self._advance(db, row, data, task['phase'])
            self.database.change(row, data, status=status)
            self._review_queue(db)
            self._maybe_continue_serial(db, row, data, status)
        with self.lock:
            self._notify(run_id)
        return receipt

    def fail(self, run_id, conversation, payload):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True)
            if row.status == 'abandoned':
                raise DramaError('CONFLICT', '该轮已废弃，只能重跑', 409)
            task = self._task(row.data, payload.get('task_id'))
            if row.status == 'running' and task['state'] == 'running':
                data = deepcopy(row.data)
                data['error'] = str(payload.get('error') or '子 Agent 尚未成功交稿')[:500]
                self._task(data, task['id'])['error'] = data['error']
                self.database.change(row, data, status='paused')
                self._review_queue(db)
        with self.lock:
            self._notify(run_id)
        return {'run_id': run_id}

    def resume(self, run_id, conversation):
        with self.lock, self.database.transaction() as db:
            row = self._run(db, run_id, conversation, write=True)
            if row.status == 'abandoned':
                raise DramaError('CONFLICT', '该轮已废弃，只能重跑', 409)
            while next_id := row.data.get('continued_in'):
                row = self._run(db, next_id, conversation, write=True)
            data = deepcopy(row.data)
            if row.status == 'released' and data.get('production_stage') == 'image_prepare':
                restarted = self._resume_image_preparation(db, row, data, conversation)
                if restarted is not None:
                    return restarted
            migrate = row.status == 'paused' or (row.status == 'running' and 'revision_batch_size' not in data)
            migrated = migrate and self._batch_pending_revision(data)
            if row.status == 'paused' or migrated:
                if row.status == 'paused' and not migrated:
                    self._split_failed_revision(data)
                data.pop('error', None)
                for task in data['tasks']:
                    if row.status == 'paused' and task['phase'] in REVIEW_PHASES and task['state'] == 'running':
                        task['state'] = 'ready'
                self.database.change(row, data, status='running')
            self._review_queue(db)
            view = self._view(row)
        with self.lock:
            self._notify(view['run_id'])
        return view

    def _resume_image_preparation(self, db, row, data, conversation):
        request, previous = data['request'], data['inputs']
        waiting = list(data['documents'].get('waiting', []))
        registered = [db.get(Entity, key) for key in data['documents']['image_requests']]
        pending = [item for item in registered if item is not None and item.status == 'pending'
                   and item.data.get('pipeline_route_recheck') and item.data.get('generation_status') not in ACTIVE_IMAGE_JOBS]
        if not waiting and not pending:
            return None
        recheck = {item.data['image_no']: {'id': item.id, 'change': item.data['pipeline_route_recheck']} for item in pending}
        for item in pending:
            old = item.data
            waiting.append({'segment_id': old['segment_ids'][0], 'shot': old.get('shot') or '',
                            'frame': (old.get('frame') or 1) if old.get('shot') else old.get('frame'),
                            'image_no': old['image_no'], 'scope': old['image_no'], 'reason': '参考资料已更新，待回判路线'})
        project = self.mcp._project(db, row.parent)
        episode = self.mcp._episode(db, request['episode_id'])
        plan = self.definition['production'].get('image_prepare')
        if not plan:
            return {**self._view(row), 'status': 'waiting', 'missing': ['当前工作流未配置生图备图']}
        try:
            inputs = production_inputs(self.mcp, db, project, episode, 'image_prepare', request, self.definition,
                                       plan, conversation)
        except DramaError as error:
            if error.code != 'PHYSICAL_WORLD_NOT_READY':
                raise
            inputs = {'missing': [error.message]}
        if missing := inputs.get('missing'):
            return {**self._view(row), 'status': 'waiting', 'missing': missing}
        if any(inputs[key] != previous[key] for key in ('adopted', 'world_adopted', 'image_plan_adopted')):
            return {**self._view(row), 'status': 'waiting', 'missing': ['采用资料已改版，请按当前版本开工']}

        permitted = {segment['id'] for segment in inputs['segments']}
        if all(isinstance(item, dict) and isinstance(item.get('segment_id'), str)
               and item['segment_id'] in permitted for item in waiting):
            pending_segments = {item['segment_id'] for item in waiting}
            inputs['segments'] = [segment for segment in inputs['segments'] if segment['id'] in pending_segments]
            inputs['white_model_captures'] = [capture for capture in inputs['white_model_captures']
                                              if capture['segment_id'] in pending_segments]

        def versions(snapshot):
            assets = {item['id']: (item.get('version'), item.get('media_key'))
                      for item in snapshot.get('available_assets', [])}
            captures = {item['id']: item['image']['media_key'] for item in snapshot.get('white_model_captures', [])}
            return {'assets': assets, 'captures': captures}

        current, old = versions(inputs), versions(previous)
        if (not any(current[kind].items() - old[kind].items() for kind in current)
                and (not recheck or recheck == previous.get('recheck_requests'))):
            return None
        version = digest({'materials': current, 'recheck': recheck})
        run_id = f'drama-pipeline-{uuid5(NAMESPACE_URL, f"{row.id}:materials:{version}").hex}'
        existing = db.get(Entity, run_id)
        if existing:
            self.database.change(row, {**data, 'continued_in': run_id})
            return self._view(existing)
        _, registered = prepared_requests(db, row.id, conversation, row.parent, episode.id)
        inputs.update(preparation_ancestors=[*previous.get('preparation_ancestors', []), row.id],
                      prior_image_requests=[item.id for item in registered], pending_preparation=waiting,
                      prior_reused_keyframes=data['documents'].get('reused_keyframes', []), recheck_requests=recheck,
                      registered_images=[{'image_no': item.data['image_no'], 'shot': item.data.get('shot') or '',
                                          'frame': (item.data.get('frame') or 1) if item.data.get('shot') else item.data.get('frame'),
                                          'segment_id': (item.data.get('segment_ids') or [None])[0]}
                                         for item in registered if item.id not in {entry['id'] for entry in recheck.values()}])
        resumed = self._start_production(db, run_id, conversation, request, prepared_inputs=inputs,
                                         author=data['agents']['production'])
        if resumed.get('run_id') == run_id:
            self.database.change(row, {**data, 'continued_in': run_id})
        return resumed

    def _split_failed_revision(self, data):
        current = next((task for task in data['tasks'] if task['state'] == 'running' and task.get('error')
                        and task['phase'] == 'production_revision'), None)
        if current is None or data.get('production_stage') != 'storyboard':
            return
        start, end = current['scope']['start'], current['scope']['end']
        if end - start <= 2:
            return
        middle = (start + end) // 2
        insertion = data['tasks'].index(current) + 1
        previous_length = len(data['tasks'])
        current['state'] = 'unused'
        self._enqueue(data, 'production_revision', 'production', [{'start': start, 'end': middle},
                                                                  {'start': middle, 'end': end}])
        queued = data['tasks'][previous_length:]
        del data['tasks'][previous_length:]
        data['tasks'][insertion:insertion] = queued

    def _batch_pending_revision(self, data):
        stage = data.get('production_stage')
        if 'world_review' in data['steps'] and self.definition.get('world'):
            author, size = 'world', self.definition['world']['revision_batch_size']
        elif stage in ('script', 'storyboard', 'image_prepare', 'video_prompt'):
            author, size = 'production', self.definition['production'][stage]['revision_batch_size']
        else:
            return False
        if any(task['phase'] == f'{author}_revision' for task in data['tasks']):
            return False
        current = next((task for task in data['tasks'] if task['phase'] == f'{author}_release'
                        and task['state'] in ACTIVE_TASKS), None)
        if current is None or not self._revision_batches(data, author, size):
            return False
        current['state'] = 'unused'
        data['revision_batch_size'] = size
        return True

    def snapshot(self, run_id, conversation):
        with self.lock, self.database.transaction() as db:
            return self._view(self._run(db, run_id, conversation))

    async def events(self, run_id, conversation):
        wake = asyncio.Event()
        listener = (asyncio.get_running_loop(), wake)
        with self.lock:
            self.subscribers[run_id].add(listener)
        try:
            while True:
                wake.clear()
                # Read on the initial connection and on committed workflow events only.
                view = await asyncio.to_thread(self.snapshot, run_id, conversation)
                yield f'data: {json.dumps(view, ensure_ascii=False)}\n\n'
                if view['status'] != 'running':
                    return
                await wake.wait()
        finally:
            with self.lock:
                self.subscribers[run_id].discard(listener)
                if not self.subscribers[run_id]:
                    del self.subscribers[run_id]


def install_director_routes(api, mcp, definition, respond):
    runs = DirectorRuns(mcp, definition)
    if mcp.stage_reviews is not None:
        mcp.stage_reviews.harness_reviews = runs
    if mcp.reviews is not None:
        mcp.reviews.harness_reviews = runs

    @api.post('/director-run/start')
    def start(payload: dict):
        return respond(runs.start, payload)

    @api.post('/director-image-jobs')
    def images(payload: dict):
        return respond(runs.submit_images, payload)

    @api.post('/director-image-events')
    async def image_events(payload: dict):
        if mcp.queue is None or not mcp.queue.config['enabled']:
            return {'ok': True, 'data': {'status': 'waiting', 'missing': ['生图执行队列当前未启用']}}
        valid = await asyncio.to_thread(respond, runs.image_status, payload)
        if not valid.get('ok'):
            return valid
        return StreamingResponse(runs.image_events(payload), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store'})

    @api.post('/director-run/{run_id}/{action}')
    def change(run_id: str, action: str, payload: dict):
        def apply(value):
            conversation = value.get('conversation')
            if action == 'material':
                return runs.read_material(run_id, conversation, value)
            if action in ('claim', 'submit', 'fail', 'evidence'):
                return getattr(runs, action)(run_id, conversation, value)
            if action in ('snapshot', 'resume'):
                return getattr(runs, action)(run_id, conversation)
            raise DramaError('INVALID_ARGUMENT', '未知的导演工作流动作')
        return respond(apply, payload)

    @api.post('/director-events/{run_id}')
    async def events(run_id: str, request: Request, payload: dict):
        conversation = payload.get('conversation')
        valid = await asyncio.to_thread(respond, lambda _: runs.snapshot(run_id, conversation), None)
        if not valid.get('ok'):
            return valid
        return StreamingResponse(runs.events(run_id, conversation), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store'})
