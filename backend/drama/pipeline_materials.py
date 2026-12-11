"""Catalog and read the adopted material visible to one workflow task."""

import json

from ..database import Entity
from . import rules as rule_scope
from .service import DramaError, skill_summary

DOCUMENTS = {'script': '采用剧本', 'director': '采用导演稿', 'world': '物理世界记录',
             'storyboard': '采用分镜稿', 'image_plan': '本集素材规划表'}


def adopted_source(script):
    value = script.data.get('adopted_source') if script else None
    if (isinstance(value, dict) and isinstance(value.get('document_id'), str)
            and all(type(value.get(key)) is int for key in ('start', 'end', 'revision'))):
        return {key: value[key] for key in ('document_id', 'start', 'end', 'revision')}
    return None


def skill_refs(database, db, project, stage):
    return [{'id': f'skill:{row.id}', 'kind': 'Skill', **skill_summary(row),
             'revision': row.data.get('revision') or 1, 'version': row.version}
            for row in rule_scope.visible_skill_rows(database, db, project=project, stage=stage)]


def skill_at_adopted_version(db, ref):
    row = db.get(Entity, ref['id'].split(':', 1)[1])
    if (row and row.kind == 'drama_knowledge_item' and row.status != 'deleted'
            and row.data.get('kind') == 'rule' and row.data.get('type') == 'skill'
            and rule_scope.skill_status(row) == 'enabled' and row.version == ref['version']):
        return row
    return None


def fill_legacy_skill_metadata(db, refs):
    """Add metadata to an already dispatched catalog without selecting newer Skill versions."""
    for ref in refs:
        if 'description' in ref:
            continue
        row = skill_at_adopted_version(db, ref)
        ref.update(skill_summary(row) if row is not None else {'description': ''})


def catalog(data, task, packet, refs, *, include_project_assets=False):
    inputs = data.get('inputs', {})
    result = {}
    artistic = data.get('artistic')
    phase = task['phase']
    director_rules = data['steps']['design']['rules'] if artistic and phase in ('review', 'release') else ()
    relevant_rules = set(data['steps']['production']['rules']) if task['phase'] == 'production_evidence_review' else set()
    for rule in data['rules'].values():
        if artistic and rule['title'] not in director_rules and rule['title'] not in (
                data['steps'].get(phase, {}).get('rules') or []):
            continue
        if (task.get('clause') and task['clause']['rule'] != rule['title']
                and rule['title'] not in relevant_rules and rule['title'] not in director_rules):
            continue
        key = f"rule:{rule['knowledge_id']}"
        result[key] = {'id': key, 'kind': '规则', 'name': rule['title'], 'revision': rule['revision'],
                       'content': rule['body']}
    for item in data.get('skill_refs', []):
        result[item['id']] = dict(item)
    for name, title in DOCUMENTS.items():
        body = inputs.get(name, data.get(name))
        if isinstance(body, str) and body:
            key = f'document:{name}'
            result[key] = {'id': key, 'kind': '文稿', 'name': title, 'content': body}
    for item in inputs.get('required_documents', []):
        if not isinstance(item.get('content'), str) or not item['content']:
            continue
        key = 'document:required:%s' % item['id']
        result[key] = {'id': key, 'kind': '文稿', 'name': '%s（必读）' % (item.get('title') or key),
                       'revision': item.get('revision'), 'doc_type': item.get('doc_type'),
                       'scope': item.get('scope'), 'content': item['content']}
    if inputs.get('scene_profiles'):
        key = 'document:scene_profiles'
        result[key] = {'id': key, 'kind': '文稿', 'name': '场地档案',
                       'content': json.dumps(inputs['scene_profiles'], ensure_ascii=False, indent=2)}
    source = inputs.get('source')
    if artistic and phase == 'review' and data.get('source_excerpt'):
        excerpt = data['source_excerpt']
        result['source'] = {'id': 'source', 'kind': '原文', 'name': '采用原文',
                            **{key: excerpt[key] for key in ('document_id', 'revision', 'start', 'end', 'content')}}
    elif not artistic and (source or data.get('source_adopted') or inputs.get('source_adopted')):
        adopted = (inputs['adopted'] if source else data.get('source_adopted') or inputs['source_adopted'])
        result['source'] = {'id': 'source', 'kind': '原文', 'name': '采用原文', **adopted}
        if source:
            result['source']['content'] = source['content']

    available = {item['id']: item for item in inputs.get('available_assets', [])}
    assets = dict(available) if include_project_assets else {}
    for ref in refs:
        key = ref['asset_id']
        assets[key] = {**available.get(key, {}), **ref}
    for key, item in assets.items():
        if not (item.get('mime') or '').startswith('image/'):
            continue
        material_id = f'asset:{key}'
        result[material_id] = {'id': material_id, 'kind': '图片', 'name': item.get('name') or key,
                               'asset_id': key, 'media_key': item['media_key'],
                               'version': item.get('asset_version', item.get('version'))}

    evidence = packet.get('inputs', {}).get('white_model_captures', [])
    for capture in evidence:
        scene_id = capture.get('scene_id') or next((segment.get('scene_id') for segment in inputs.get('segments', [])
                                                    if segment['id'] == capture['segment_id']), None)
        if not scene_id:
            continue
        for model in capture['source_chain']:
            key = f"model:{model['id']}"
            result[key] = {'id': key, 'kind': '白模与摆位', 'name': model['model_id'],
                           'version': model['model_version'], 'scene_id': scene_id}
    return result


def public_materials(items):
    fields = ('id', 'kind', 'name', 'description', 'stage_scope', 'skill_id', 'revision', 'version', 'start', 'end')
    return [{key: item[key] for key in fields if key in item} for item in items.values()]


def lines(content, payload, first=1):
    body = content.split('\n')
    last = first + len(body) - 1
    start = payload.get('start', first)
    end = payload.get('end', min(start + 399, last) if type(start) is int else last)
    if type(start) is not int or type(end) is not int or not first <= start <= end <= last or end - start >= 400:
        raise DramaError('INVALID_ARGUMENT', '请在资料允许的行段内分次领取，每次最多 400 行')
    content = '\n'.join(body[start - first:end - first + 1])
    if len(content.encode('utf-8')) > 512 * 1024:
        raise DramaError('INVALID_ARGUMENT', '资料行段过大，请缩小领取范围')
    return {'content': content, 'start': start, 'end': end, 'first_line': first, 'last_line': last}


def model_chain(mcp, db, item):
    if item['kind'] != '白模与摆位':
        raise DramaError('INVALID_ARGUMENT', '请选择本任务已登记的白模或摆位')
    models = {model['id']: model for model in mcp.drama.white_model_library(db, item['scene_id'])['models']}
    model = models.get(item['id'].split(':', 1)[1])
    if not model or model['model_version'] != item['version']:
        raise DramaError('CONFLICT', '采用白模或摆位已无法读取', 409)
    chain, seen = [], set()
    while model:
        if model['id'] in seen or (model['source_id'] and model['source_id'] not in models):
            raise DramaError('CONFLICT', '采用白模的来源链无法读取，请核对登记版本', 409)
        seen.add(model['id'])
        chain.append(model['model'])
        model = models.get(model['source_id'])
    if len(json.dumps(chain, ensure_ascii=False).encode('utf-8')) > 2 * 1024 * 1024:
        raise DramaError('INVALID_ARGUMENT', '采用白模超出补拍上限，请读取已登记的截图')
    return list(reversed(chain))


def read_text(mcp, db, item, payload):
    kind = item['kind']
    if kind == 'Skill':
        row = skill_at_adopted_version(db, item)
        if row is None:
            raise DramaError('CONFLICT', '采用的 Skill 已改版或停用，请核对任务资料', 409)
        files = {'SKILL.md': row.data.get('body') or '', **{entry['name']: entry.get('content') or ''
                 for entry in (row.data.get('files') or []) if entry.get('name') and entry['name'] != 'SKILL.md'}}
        name = payload.get('file', 'SKILL.md')
        if not isinstance(name, str) or name not in files:
            raise DramaError('NOT_FOUND', 'Skill 中没有该文件', 404)
        return {**lines(files[name], payload), 'files': list(files), 'file': name}
    if kind == '白模与摆位':
        models = mcp.drama.white_model_library(db, item['scene_id'])['models']
        model = next((model for model in models if model['id'] == item['id'].split(':', 1)[1]), None)
        if not model or model['model_version'] != item['version']:
            raise DramaError('CONFLICT', '采用白模或摆位已无法读取', 409)
        return lines(json.dumps(model, ensure_ascii=False, indent=2), payload)
    if kind == '原文' and 'content' not in item:
        start = payload.get('start', item['start'])
        end = payload.get('end', min(start + 399, item['end']) if type(start) is int else item['end'])
        if type(start) is not int or type(end) is not int or not item['start'] <= start <= end <= item['end'] or end - start >= 400:
            raise DramaError('INVALID_ARGUMENT', '请求的原文行段超出采用范围或一次领取上限')
        result = mcp.sources.read_range(db, item['document_id'], start, end, item['revision'])
        return {**lines(result['content'], {}, start), 'first_line': item['start'], 'last_line': item['end']}
    return lines(item['content'], payload, item.get('start', 1))
