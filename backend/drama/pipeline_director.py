"""Validate the V5 director handoffs and select a reproducible set of inspiration modules."""

import hashlib
import random
import re
from uuid import uuid4

from ..config import project_path
from .service import DramaError

PLAN_SCHEMA = 'artistic_creation_plan.v1'
TEXT_SCHEMA = 'artistic_creation_text.v1'
ART_PHASES = {'ideas', 'artistic_explore', 'artistic_text'}
MODULE_MARKER = re.compile(r'^<!-- MODULE:(M\d{2,}):(BEGIN|END) -->[ \t]*$', re.M)


def invalid(message):
    raise DramaError('INVALID_ARGUMENT', message)


def inspiration_library(settings):
    root = project_path('.').resolve()
    path = project_path(settings['library_path']).resolve()
    if not path.is_relative_to(root):
        invalid('导演启发库必须位于项目内')
    try:
        content = path.read_bytes()
        body = content.decode('utf-8-sig').replace('\r\n', '\n')
    except (OSError, UnicodeError) as error:
        raise DramaError('NOT_FOUND', f"无法读取导演启发库 {settings['library_version']}", 404) from error
    modules = []
    markers = list(MODULE_MARKER.finditer(body))
    ids = set()
    if len(markers) % 2 or len(markers) != len(re.findall(r'^<!-- MODULE:', body, re.M)):
        invalid('导演启发库模块边界未成对')
    for start, end in zip(markers[::2], markers[1::2]):
        key = start[1]
        if start[2] != 'BEGIN' or end[2] != 'END' or key != end[1] or key in ids:
            invalid('导演启发库模块编号重复或边界不完整')
        module = body[start.end():end.start()].strip()
        heading = re.match(r'^#\s+模块\d+\s+(.+)$', module.split('\n', 1)[0])
        if not heading:
            invalid(f'导演启发库 {key} 缺少模块标题')
        ids.add(key)
        modules.append({'id': key, 'name': heading[1].strip(), 'body': module})
    if len(modules) < settings['draw_count']:
        invalid('导演启发库完整模块少于配置抽取数量')
    return hashlib.sha256(content).hexdigest(), modules


def draw_inspiration(settings, expected_hash):
    library_hash, modules = inspiration_library(settings)
    if library_hash != expected_hash:
        raise DramaError('CONFLICT', '启发库开工后已改版，请恢复采用版本后继续', 409)
    seed = uuid4().hex
    selected = random.Random(seed).sample(modules, settings['draw_count'])
    return {'version': settings['library_version'], 'sha256': library_hash, 'seed': seed, 'modules': selected}


def creation_index(document, schema, collection, required):
    project = document.get('project')
    entries = document.get(collection)
    if (document.get('schema') != schema or not isinstance(project, dict)
            or not {'name', 'episode', 'script_version', 'scope'} <= project.keys()
            or not isinstance(entries, list)):
        invalid(f'请提交 {schema} 的完整 JSON，含项目范围和 {collection}')
    indexed = {}
    for entry in entries:
        if not isinstance(entry, dict) or not required <= entry.keys():
            invalid(f'{collection} 条目缺少约定字段')
        key = entry['creation_id']
        location = entry['location']
        if (not isinstance(key, str) or not key.strip() or key in indexed or not isinstance(location, dict)
                or not {'scene', 'start_anchor', 'end_anchor'} <= location.keys()):
            invalid(f'{collection} 须有唯一的创作编号及可定位的场次和起止锚点')
        indexed[key] = entry
    return indexed


def validate_plan(plan, previous=None):
    if not isinstance(plan, dict):
        invalid('请提交独立的艺术创作规划 JSON')
    indexed = creation_index(plan, PLAN_SCHEMA, 'creation_plans',
                             {'creation_id', 'location', 'basis', 'conception', 'decision'})
    if ('overall_conception' not in plan
            or any(not isinstance(plan.get(key), list) for key in ('combinations', 'conflicts', 'unresolved_conditions'))
            or any(item['decision'] not in ('primary', 'alternative') for item in indexed.values())):
        invalid('艺术创作规划须包含整体构想、采用决定、组合、冲突与未决条件')
    if previous is not None and plan['project'] != previous['project']:
        invalid('两轮艺术创作须沿用同一项目、集、采用剧本版本及工作范围')
    return indexed


def validate_artwork(result, plan):
    if set(result) == {'plan', 'text'}:
        text, plan_update = result['text'], result['plan']
        entries = validate_plan(plan_update, plan)
        plan = plan_update
    else:
        text, entries = result, validate_plan(plan)
    if not isinstance(text, dict):
        invalid('请提交独立的艺术创作正文 JSON')
    written = creation_index(text, TEXT_SCHEMA, 'creations',
                             {'creation_id', 'location', 'domains', 'status', 'operation', 'creation_text',
                              'artistic_core', 'conditions_and_continuity'})
    if text['project'] != plan['project'] or written.keys() != entries.keys():
        invalid('艺术正文须覆盖最终规划的全部创作编号，且版本与范围一致')
    for key, item in written.items():
        if (item['status'] != entries[key]['decision'] or item['location'] != entries[key]['location']
                or not isinstance(item['creation_text'], str) or not item['creation_text'].strip()
                or not isinstance(item['domains'], list) or not isinstance(item['operation'], list)):
            invalid(f'{key} 的正文、位置、采用状态或创作类别未与最终规划对应')
    return plan, text


def validate_analysis(result):
    if (not isinstance(result, dict) or result.get('结构版本') != '导演分析稿v1'
            or not isinstance(result.get('一_任务与采用依据'), dict)
            or not isinstance(result.get('二_逐段分析'), list) or not result['二_逐段分析']):
        invalid('请交独立 JSON 导演分析稿v1，包含任务依据与逐段分析')


def validate_design(result):
    if (not isinstance(result, dict) or result.get('结构版本') != '导演设计v1'
            or not isinstance(result.get('首部'), dict)
            or not isinstance(result.get('二_制作交接与未决事项'), dict)):
        invalid('请交独立 JSON 导演设计v1，包含首部、连续拍法及制作交接与未决事项')
    scenes = result.get('一_逐段连续拍法')
    if (not isinstance(scenes, list) or not scenes or any(not isinstance(scene, dict)
            or not isinstance(scene.get('场段'), str) or not scene['场段'].strip()
            or not isinstance(scene.get('设计单元'), list) or not scene['设计单元']
            or any(not isinstance(unit, dict) or not isinstance(unit.get('单元编号'), str)
                   or not unit['单元编号'].strip() for unit in scene['设计单元']) for scene in scenes)):
        invalid('正式导演稿须交可定位的场段和设计单元')
    seen = set()
    for scene in scenes:
        for unit in scene['设计单元']:
            ref = (scene['场段'].strip(), unit['单元编号'].strip())
            if ref in seen:
                invalid(f'导演稿同一场段内的单元编号重复：{ref[0]} / {ref[1]}，请按实际单元定位')
            seen.add(ref)
