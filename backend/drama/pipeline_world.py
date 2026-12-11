"""Validate physical world handoffs and write the existing project records atomically."""

import json

from sqlalchemy import select

from ..database import Entity
from .service import ASSET_PROFILE_KIND, DramaError, alive


def revision(document):
    return {'document_id': document.id, 'revision': document.data.get('revision') or 1}


def world_assets(drama, db, project, episode):
    return [drama.asset_profile_detail(db, row, episode)
            for row in alive(drama.db.list(db, ASSET_PROFILE_KIND, project.id)) if row.status == 'active']


def nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def normalize_world(result, outputs):
    if set(result) == {'assets', 'relations', 'scenes', 'pending'}:
        return {outputs[0]: {key: result[key] for key in ('assets', 'relations')},
                outputs[1]: {key: result[key] for key in ('scenes', 'pending')}}
    return result


def validate_world(result, outputs):
    result = normalize_world(result, outputs)
    records, handoff = (result.get(key) for key in outputs)
    if not isinstance(records, dict) or not isinstance(handoff, dict):
        raise DramaError('INVALID_ARGUMENT', '请交资产记录及本集变化与待确认项')
    assets, relations = records.get('assets'), records.get('relations')
    scenes, pending = handoff.get('scenes'), handoff.get('pending')
    if not all(isinstance(items, list) and all(isinstance(item, dict) for item in items)
               for items in (assets, relations, scenes, pending)) or not scenes:
        raise DramaError('INVALID_ARGUMENT', '请列出资产、关联、逐场交接与待确认项，空项用空列表')
    if any(set(item) - {'name', 'type', 'profile_id', 'description', 'initial_state', 'episode_end_state', 'abstract'}
           or not nonempty_text(item.get('name')) or not nonempty_text(item.get('type'))
           or (not item.get('profile_id') and not all(nonempty_text(item.get(key))
                                                      for key in ('description', 'initial_state')))
           or any(key in item and not nonempty_text(item[key]) for key in
                  ('profile_id', 'description', 'initial_state', 'episode_end_state'))
           or ('abstract' in item and type(item['abstract']) is not bool) for item in assets):
        raise DramaError('INVALID_ARGUMENT', '新资产须有名称、类型、说明和初始状态，沿用时须填写档案编号')
    asset_names = [item['name'].strip() for item in assets]
    if len(set(asset_names)) != len(asset_names):
        raise DramaError('INVALID_ARGUMENT', '同一资产只能登记一次')
    for item in relations:
        if (not all(nonempty_text(item.get(key)) for key in ('from', 'to', 'label', 'description'))
                or item['from'].strip() not in asset_names or item['to'].strip() not in asset_names
                or item['from'].strip() == item['to'].strip()):
            raise DramaError('INVALID_ARGUMENT', f"关联‘{item.get('from')} → {item.get('to')}’须连接已登记的不同资产，且提供标签和说明")
    if any(not nonempty_text(item.get('scene')) or not nonempty_text(item.get('handoff')) for item in scenes):
        raise DramaError('INVALID_ARGUMENT', '逐场交接须填写采用导演稿中的场段及采用记录依据')
    if any(type(item.get('blocking')) is not bool or not all(nonempty_text(item.get(key)) for key in
                                                           ('location', 'evidence', 'next_step')) for item in pending):
        raise DramaError('INVALID_ARGUMENT', '待确认项须有位置、依据、下一步和是否影响分镜')
    return records, handoff


def current_document(drama, db, episode_id, adoption, doc_type):
    document = db.scalar(select(Entity).where(Entity.id == adoption['document_id']).with_for_update())
    if document is None:
        raise DramaError('NOT_FOUND', '采用文档已移除', 404)
    document = drama._production_document(db, episode_id, document.id, doc_type)
    if revision(document) != adoption:
        raise DramaError('CONFLICT', '采用导演稿或剧本已更新，请按新版本重新开工', 409)
    return document


def publish_world(drama, db, row, data, final):
    project_id, episode_id = row.parent, data['request']['episode_id']
    episode = db.scalar(select(Entity).where(Entity.id == episode_id).with_for_update())
    current_document(drama, db, episode_id, data['adopted'], 'director_design')
    current_document(drama, db, episode_id, data['adopted_script'], 'script')
    if episode is None or episode.status == 'deleted' or episode.parent != project_id:
        raise DramaError('NOT_FOUND', '本集已移除', 404)
    if episode.data.get('physical_world_check') != data['prior_check'] or (
            episode.data.get('physical_world_started') != data['prior_adoption']):
        raise DramaError('CONFLICT', '本集已由另一项任务更新，请核对当前采用的整理结果', 409)
    profiles = save_world_assets(drama, db, project_id, episode_id, data['world'], final['records'])
    result = {**final['candidate'], '采用资产档案': profiles}
    content = json.dumps(result, ensure_ascii=False, indent=2)
    document = drama.create_document(db, {'project_id': project_id, 'episode_id': episode_id,
                                           'type': 'world', 'title': '物理世界整理',
                                           'draft': f'# 物理世界整理\n\n```json\n{content}\n```\n'})
    adopted = data['adopted']
    world = db.get(Entity, document['id'])
    drama.db.change(world, {**world.data, 'pipeline_run_id': row.id,
                            'adopted_director': adopted, 'adopted_script': data['adopted_script']})
    drama.db.change(episode, {**episode.data, 'physical_world_started':
                              {'id': adopted['document_id'], 'revision': adopted['revision']}})
    check = drama.save_physical_world_check(db, episode_id, {'director_id': adopted['document_id'],
                                                              'world_id': document['id'], 'checks': final['checks']})
    if not check['released']:
        raise DramaError('INVALID_ARGUMENT', '本集物理世界整理尚有未通过的必做检查')
    return {'world': {'id': document['id'], 'revision': check['world_revision'], 'profiles': profiles}}


def save_world_assets(drama, db, project_id, episode_id, previous, records):
    snapshot = {item['id']: item for item in previous}
    existing = {item.id: item for item in db.scalars(select(Entity).where(
        Entity.parent == project_id, Entity.kind == ASSET_PROFILE_KIND).with_for_update()) if item.status == 'active'}
    names = {name.casefold() for item in existing.values()
             for name in [item.data['name'], *(item.data.get('aliases') or [])]}
    by_name, used_profiles = {}, set()
    for asset in records['assets']:
        name = asset['name'].strip()
        profile_id = asset.get('profile_id')
        prior_state = None
        if profile_id:
            old, profile = snapshot.get(profile_id), existing.get(profile_id)
            if not old or not profile or old['version'] != profile.version:
                raise DramaError('CONFLICT', f'资产档案《{name}》已变化，请重新读取记录', 409)
            if profile_id in used_profiles or profile.data['type'] != asset['type']:
                raise DramaError('INVALID_ARGUMENT', f'资产《{name}》与采用的档案重复或类型不一致')
            if asset.get('description', profile.data['description']) != profile.data['description'] or 'initial_state' in asset:
                raise DramaError('INVALID_ARGUMENT', f'已有资产《{name}》沿用公用说明与初始状态，本集变化写入本集末态')
            used_profiles.add(profile_id)
            prior_state = old.get('adopted_state')
        else:
            if name.casefold() in names:
                raise DramaError('CONFLICT', f'已有《{name}》档案，请填写档案编号沿用', 409)
            profile = drama.save_asset_profile(db, project_id, {**asset, 'name': name})
            profile_id = profile['id']
            prior_state = drama.save_asset_state(db, project_id, {'profile_id': profile_id,
                                                                  'description': asset['initial_state']})
            names.add(name.casefold())
        if asset.get('episode_end_state'):
            drama.save_asset_state(db, project_id, {'profile_id': profile_id, 'episode_id': episode_id,
                                                    'description': asset['episode_end_state']})
        profile = db.get(Entity, profile_id)
        end_state = profile.data.get('states', {}).get(episode_id)
        by_name[name] = {'id': profile_id, 'version': profile.version,
                         'state_ids': [state['id'] for state in (prior_state, end_state) if state]}
    for relation in records['relations']:
        drama.save_asset_relation(db, project_id, {'from_id': by_name[relation['from'].strip()]['id'],
                                                   'to_id': by_name[relation['to'].strip()]['id'],
                                                   'label': relation['label'], 'description': relation['description']})
    return by_name
