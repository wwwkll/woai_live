"""Catalog and read the adopted material visible to one workflow task."""

import io
import json

from ..database import Entity, uid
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


def candidate_document(data):
    """Render the draft under review as a readable material; reviewers read candidates here."""
    draft = data.get('production_draft')
    if draft is None:
        return None
    if isinstance(draft, list):
        parts = []
        for index, batch in enumerate(draft):
            handoff = batch.get('handoff')
            if isinstance(handoff, dict):
                handoff_text = '; '.join('%s：%s' % item for item in handoff.items())
            else:
                handoff_text = str(handoff or '')
            parts.append('【候选 第%d批 原文%d-%d行】\n%s\n【本批交接】%s'
                         % (index + 1, batch.get('start'), batch.get('end'),
                            batch.get('script') or json.dumps(batch, ensure_ascii=False), handoff_text))
        return '待审候选（剧本）', '\n\n'.join(parts)
    return '待审候选', json.dumps(draft, ensure_ascii=False, indent=2)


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
    if artistic and phase == 'review':
        # 复用审核会话时领取包可缩短；实际冻结稿必须仍能按本任务资料编号读回。
        for key, name, body, revision in (
                ('candidate', '待审正式导演设计', data.get('draft'), None),
                ('document:director_analysis', '采用导演分析稿', data.get('analysis'),
                 (artistic.get('analysis_ref') or {}).get('revision')),
                ('document:artistic_plan', '采用艺术创作规划', artistic.get('plan'), None),
                ('document:artistic_text', '采用艺术创作正文', artistic.get('text'), None)):
            if body is not None:
                result[key] = {'id': key, 'kind': '文稿', 'name': name,
                               'content': json.dumps(body, ensure_ascii=False, indent=2)}
                if revision is not None:
                    result[key]['revision'] = revision
    handoff = (packet.get('inputs') or {}).get('previous_handoff')
    if data.get('production_stage') == 'script' and phase == 'production' and handoff is not None:
        key = 'document:previous_script_handoff'
        result[key] = {'id': key, 'kind': '文稿', 'name': '上一批已收剧本交接',
                       'content': handoff if isinstance(handoff, str) else
                       json.dumps(handoff, ensure_ascii=False, indent=2)}
    if task['phase'] in ('production_review', 'production_revision', 'production_release'):
        candidate = candidate_document(data)
        if candidate:
            name, content = candidate
            result['candidate'] = {'id': 'candidate', 'kind': '文稿', 'name': name, 'content': content}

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


# ---------------------------------------------------------------- 短剧素材库三维模型
MODEL_ASSET_TYPE = '模型'
MODEL_CATEGORY = '三维模型'
MODEL_UPLOAD_LIMIT = 256 * 1024 ** 2
MODEL_FORMATS = {
    '.glb': ('glb', 'model/gltf-binary'),
    '.gltf': ('gltf', 'model/gltf+json'),
    '.fbx': ('fbx', 'application/octet-stream'),
    '.obj': ('obj', 'text/plain'),
    '.stl': ('stl', 'model/stl'),
    '.ply': ('ply', 'application/octet-stream'),
}
MODEL_TEXTURE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.ktx2')
MODEL_BUFFER_SUFFIXES = ('.bin', '.mtl')
IMAGE_MIMES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
               '.webp': 'image/webp', '.ktx2': 'image/ktx2'}
MODEL_ERROR_CODES = ('PERMISSION_DENIED', 'MODEL_FILE_MISSING', 'MODEL_TEXTURE_MISSING',
                     'MODEL_FORMAT_UNSUPPORTED', 'MODEL_VERSION_CHANGED', 'ASSET_NOT_MODEL')


def _suffix(name):
    position = name.rfind('.')
    return name[position:].lower() if position >= 0 else ''


def _basename(name):
    value = str(name or '模型').replace('\\', '/').rsplit('/', 1)[-1][:255]
    return value or '模型'


def _model_label(value, limit=200):
    text = str(value or '').strip()
    return text[:limit]


def _inspect_model_file(name, stream):
    """按扩展名和文件头识别模型格式；无法完整解析时明确拒绝。"""
    suffix = _suffix(name)
    format_name, mime = MODEL_FORMATS.get(suffix, (None, None))
    if format_name is None:
        raise DramaError('MODEL_FORMAT_UNSUPPORTED', '暂不支持该模型格式：' + (suffix or '无扩展名'),
                         415, field='file', reason='模型格式不支持',
                         allowed_values=list(MODEL_FORMATS))
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    if not 0 < size <= MODEL_UPLOAD_LIMIT:
        raise DramaError('INVALID_ARGUMENT', '模型文件不能为空且不能超过 256MB')
    head = stream.read(4096)
    stream.seek(0)
    external = []
    if format_name == 'glb':
        if not head.startswith(b'glTF'):
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'GLB 文件头无法识别，文件可能已损坏', 415,
                             field='file', reason='格式无法解析')
    elif format_name == 'gltf':
        try:
            document = json.loads(head.decode('utf-8-sig', 'ignore'))
        except ValueError:
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'GLTF 不是有效的 JSON 文档', 415,
                             field='file', reason='格式无法解析') from None
        if not isinstance(document, dict) or not isinstance(document.get('asset'), dict):
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'GLTF 缺少 asset 版本信息，无法解析', 415,
                             field='file', reason='格式无法解析')
        for image in document.get('images') or []:
            uri = (image or {}).get('uri') if isinstance(image, dict) else None
            if isinstance(uri, str) and uri and not uri.startswith('data:'):
                external.append((_basename(uri), 'texture'))
        for buffer in document.get('buffers') or []:
            uri = (buffer or {}).get('uri') if isinstance(buffer, dict) else None
            if isinstance(uri, str) and uri and not uri.startswith('data:'):
                external.append((_basename(uri), 'buffer'))
    elif format_name == 'fbx':
        if not (head.startswith(b'Kaydara FBX Binary') or head[:3] == b'FBX'):
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'FBX 文件头无法识别', 415,
                             field='file', reason='格式无法解析')
    elif format_name == 'obj':
        if b'\nv ' not in head and not head.startswith(b'v '):
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'OBJ 文件没有可解析的顶点数据', 415,
                             field='file', reason='格式无法解析')
    elif format_name == 'ply' and not head.startswith(b'ply'):
        raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'PLY 文件头无法识别', 415,
                         field='file', reason='格式无法解析')
    elif format_name == 'stl' and not (head.lstrip()[:5] == b'solid' or size >= 84):
        raise DramaError('MODEL_FORMAT_UNSUPPORTED', 'STL 文件无法解析', 415,
                         field='file', reason='格式无法解析')
    return {'format': format_name, 'mime': mime, 'size': size, 'external': external}


def store_model_file(service, file, *, related=False):
    """保存上传的模型或关联文件，返回可读取的素材引用；文件本身沿用素材库存储。"""
    name = _basename(getattr(file, 'filename', ''))
    suffix = _suffix(name)
    stream = file.file
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    if not 0 < size <= MODEL_UPLOAD_LIMIT:
        raise DramaError('INVALID_ARGUMENT', '文件不能为空且不能超过 256MB')
    if related:
        if suffix in MODEL_TEXTURE_SUFFIXES:
            mime, role = IMAGE_MIMES[suffix], 'texture'
        elif suffix in MODEL_BUFFER_SUFFIXES:
            mime, role = 'application/octet-stream', 'buffer'
        else:
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', '关联文件只能是贴图、.bin 或 .mtl', 415,
                             field='file', reason='关联文件格式不支持',
                             allowed_values=[*MODEL_TEXTURE_SUFFIXES, *MODEL_BUFFER_SUFFIXES])
        head = stream.read(32)
        stream.seek(0)
        if role == 'texture':
            if mime == 'image/png' and not head.startswith(b'\x89PNG\r\n\x1a\n'):
                raise DramaError('MODEL_FORMAT_UNSUPPORTED', '贴图 PNG 无法识别', 415,
                                 field='file', reason='格式无法解析')
            if mime == 'image/jpeg' and not head.startswith(b'\xff\xd8\xff'):
                raise DramaError('MODEL_FORMAT_UNSUPPORTED', '贴图 JPEG 无法识别', 415,
                                 field='file', reason='格式无法解析')
        meta = {'format': suffix.lstrip('.'), 'mime': mime, 'size': size, 'external': [], 'role': role}
    else:
        meta = _inspect_model_file(name, stream)
        meta['role'] = 'model'
    stream.seek(0)
    obj = service.store.put(stream, MODEL_UPLOAD_LIMIT)
    return {'obj': obj, 'name': name, 'mime': meta['mime'], 'format': meta['format'],
            'size': obj['size'], 'role': meta['role'], 'external': meta['external']}


def _model_files(row):
    """模型素材保存的模型文件与关联文件清单；旧记录按 media_key 补一条模型文件。"""
    data = row.data
    files = [dict(item) for item in (data.get('model_files') or []) if isinstance(item, dict)]
    if not files and data.get('media_key'):
        files.append({'id': data.get('model_file_id') or ('model-%s' % row.id),
                      'name': data.get('input_name') or ('%s.%s' % (data.get('name') or '模型',
                                                                   data.get('model_format') or 'glb')),
                      'role': 'model', 'mime': data.get('mime') or '',
                      'media_key': data['media_key'], 'size': data.get('model_size')})
    return files


def model_asset_summary(row):
    files = _model_files(row)
    prefix = '/api/drama/assets/%s/model-files/' % row.id
    listed = [{'file_id': item.get('id') or '',
               'name': item.get('name') or '',
               'role': item.get('role') or 'model',
               'mime': item.get('mime') or '',
               'size': item.get('size'),
               'media_key': item.get('media_key') or '',
               'url': prefix + (item.get('id') or '')} for item in files]
    model = next((item for item in listed if item['role'] == 'model'), None)
    return {'asset_id': row.id, 'name': row.data.get('name') or '',
            'format': row.data.get('model_format') or '',
            'version': row.data.get('model_version') or 1,
            'preview_url': '/api/drama/assets/%s/model-preview' % row.id,
            'files': listed, 'model': model,
            'textures': [item for item in listed if item['role'] == 'texture'],
            'related': [item for item in listed if item['role'] != 'model'],
            'readable': True}


def create_model_asset(drama, db, project_id, main, related, *, name='', desc=''):
    """新建模型素材：保存可读取的模型引用、贴图等关联文件和素材版本。"""
    drama._require_project(db, project_id)
    if not main:
        raise DramaError('INVALID_ARGUMENT', '请上传要预览的模型文件',
                         field='file', reason='不能为空', allowed_values=[])
    external = main.get('external') or []
    available = {item.get('name'): item for item in related}
    for filename, role in external:
        item = available.get(filename)
        if item is None:
            if role == 'texture':
                raise DramaError('MODEL_TEXTURE_MISSING', '模型引用的贴图没有随文件上传：' + filename, 404,
                                 field='related_files', reason='缺少关联贴图')
            raise DramaError('MODEL_FILE_MISSING', '模型引用的数据文件没有随文件上传：' + filename, 404,
                             field='related_files', reason='缺少关联文件')
    for filename, role in external:
        item = available[filename]
        expected = 'texture' if role == 'texture' else 'buffer'
        if item.get('role') != expected:
            raise DramaError('MODEL_FORMAT_UNSUPPORTED', '关联文件用途与模型引用不一致：' + filename, 415,
                             field='related_files', reason='关联文件用途不匹配')
    files = [{'id': uid(), 'name': main['name'], 'role': 'model', 'mime': main['mime'],
              'media_key': main['obj']['key'], 'checksum': main['obj']['checksum'],
              'size': main['obj']['size']}]
    files.extend({'id': uid(), 'name': item['name'], 'role': item['role'], 'mime': item['mime'],
                  'media_key': item['obj']['key'], 'checksum': item['obj']['checksum'],
                  'size': item['obj']['size']} for item in related)
    display = _model_label(name) or main['name'].rsplit('.', 1)[0]
    row = drama.db.add(db, 'drama_asset', {
        'type': MODEL_ASSET_TYPE, 'name': display, 'owner': '', 'cat1': MODEL_CATEGORY,
        'desc': _model_label(desc) or display, 'use': '',
        'media_id': '', 'media_key': main['obj']['key'], 'input_name': main['name'],
        'mime': main['mime'], 'checksum': main['obj']['checksum'],
        'model_format': main['format'], 'model_version': 1,
        'model_size': main['obj']['size'],
        'model_file_id': files[0]['id'], 'model_files': files,
        'model_external': [{'name': filename, 'role': role} for filename, role in external],
    }, 'active', parent=project_id)
    return model_asset_summary(row)


def _model_row(db, asset_id):
    row = db.get(Entity, asset_id)
    if row is None or row.kind != 'drama_asset':
        raise DramaError('NOT_FOUND', '素材不存在或已移除', 404)
    return row


def _check_model_access(row, project_id):
    if row.status == 'deleted':
        raise DramaError('PERMISSION_DENIED', '素材已删除，无权预览', 403,
                         reason='素材不可访问')
    if project_id and row.parent != project_id:
        raise DramaError('PERMISSION_DENIED', '素材不属于当前项目，无权预览', 403,
                         reason='跨项目访问被拒绝')
    if row.data.get('type') != MODEL_ASSET_TYPE:
        raise DramaError('ASSET_NOT_MODEL', '该素材不是三维模型，不能预览', 409,
                         reason='素材类型不是模型')


def model_preview(service, drama, db, asset_id, *, project_id=None, version=None):
    """按素材标识和版本返回受权模型文件与关联贴图；缺文件、缺贴图分别说明。"""
    row = _model_row(db, asset_id)
    _check_model_access(row, project_id)
    current = row.data.get('model_version') or 1
    if version is not None:
        if type(version) is not int:
            raise DramaError('INVALID_ARGUMENT', '模型版本须为正整数', field='version')
        if version != current:
            raise DramaError('MODEL_VERSION_CHANGED', '模型素材已更新到新版本，请重新读取',
                             409, extra={'current_version': current, 'submitted_version': version})
    files = _model_files(row)
    model = next((item for item in files if item.get('role') == 'model'), None)
    if model is None or not model.get('media_key'):
        raise DramaError('MODEL_FILE_MISSING', '模型素材没有可读取的模型文件', 404,
                         reason='模型文件缺失')
    supported = set(item[0] for item in MODEL_FORMATS.values())
    if (row.data.get('model_format') or '') not in supported:
        raise DramaError('MODEL_FORMAT_UNSUPPORTED', '模型格式无法解析：' +
                         (row.data.get('model_format') or '未知'), 415, reason='格式无法解析')
    for entry in row.data.get('model_external') or []:
        filename = entry.get('name')
        match = next((item for item in files if item.get('name') == filename), None)
        if match is None or not match.get('media_key'):
            code = 'MODEL_TEXTURE_MISSING' if entry.get('role') == 'texture' else 'MODEL_FILE_MISSING'
            message = ('模型贴图没有随素材保存：' if code == 'MODEL_TEXTURE_MISSING'
                       else '模型数据文件没有随素材保存：') + str(filename)
            raise DramaError(code, message, 404, reason='缺少关联文件')
    for item in files:
        key = item.get('media_key')
        try:
            with service.store.get(key) as stream:
                if not stream.read(1):
                    raise OSError('empty file')
        except (OSError, ValueError):
            if item.get('role') == 'texture':
                raise DramaError('MODEL_TEXTURE_MISSING', '模型贴图文件缺失：' + str(item.get('name')), 404,
                                 reason='贴图文件不可读') from None
            raise DramaError('MODEL_FILE_MISSING', '模型文件缺失：' + str(item.get('name')), 404,
                             reason='模型文件不可读') from None
    return model_asset_summary(row)


def model_file(service, drama, db, asset_id, file_id, *, project_id=None):
    """按素材标识和文件标识读取受权模型文件或贴图。"""
    row = _model_row(db, asset_id)
    _check_model_access(row, project_id)
    files = _model_files(row)
    item = next((entry for entry in files if entry.get('id') == file_id), None)
    if item is None or not item.get('media_key'):
        raise DramaError('MODEL_FILE_MISSING', '模型素材没有该文件：' + str(file_id), 404,
                         reason='模型文件缺失')
    try:
        path = service.store.path(item['media_key'])
        if not path.is_file() or path.stat().st_size == 0:
            raise OSError('empty file')
    except (OSError, ValueError):
        if item.get('role') == 'texture':
            raise DramaError('MODEL_TEXTURE_MISSING', '模型贴图文件缺失或为空', 404,
                             reason='贴图文件不可读') from None
        raise DramaError('MODEL_FILE_MISSING', '模型文件缺失或为空', 404,
                         reason='模型文件不可读') from None
    return {'path': path, 'mime': item.get('mime') or 'application/octet-stream',
            'name': item.get('name') or file_id}
