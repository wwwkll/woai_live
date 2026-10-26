"""策划生成首尾参考的信任范围；不代表对生成画面做过视觉检测。"""
import copy
import math


def identity(data):
    return {key: data.get(key) for key in ('avatar_id', 'scene_id', 'start', 'end', 'trim_start', 'trim_end')} | {
        'object_key': (data.get('object') or {}).get('key')}


def stamp(data, origin):
    return {'source': 'planning_generation', 'identity': identity(data),
            'head': copy.deepcopy(data.get('head')), 'tail': copy.deepcopy(data.get('tail')),
            'origin': copy.deepcopy(origin)}


def trusted_updates(data, batch=None):
    """只信任原始有效范围及冻结端点；改图/裁剪/改规则后不能沿用旧通过。"""
    if data.get('endpoint_confirmation_invalidated'):
        return {}
    marker = data.get('endpoint_confirmation')
    if marker:
        if (marker.get('source') != 'planning_generation' or marker.get('identity') != identity(data)
                or marker.get('head') != data.get('head') or marker.get('tail') != data.get('tail')):
            return {}
    else:
        if (not batch or not batch.get('planning_card_id') or data.get('reverse_job')
                or data.get('endpoint_source') not in ('batch_pose', 'planning_generation')
                or data.get('manual_endpoint_sides') or {'start', 'end'} & set(data.get('overrides', []))):
            return {}
        defaults = batch.get('defaults', {})
        if any(data.get(k, '') != defaults.get(k, '') for k in ('start', 'end', 'scene_id')):
            return {}
        if data.get('avatar_id') != batch.get('avatar_id'):
            return {}
        original = data.get('original_duration', data.get('duration'))
        if (type(original) not in (int, float) or not math.isfinite(original) or original <= 0
                or data.get('trim_start', 0) != 0 or abs(data.get('trim_end', 0) - original) > 1e-6):
            return {}
        marker = stamp(data, {'planning_card_id': batch['planning_card_id'],
                             'script_revision': batch.get('planning_script_revision'),
                             'comfy_job_id': batch.get('comfy_job_id')})
    if not all(data.get(k) for k in ('start', 'end', 'head', 'tail', 'object')):
        return {}
    return {'confirmed': True, 'endpoint_source': 'planning_generation', 'endpoint_confirmation': marker,
            'endpoint_recognition': None, 'auto_pose_sides': [], 'auto_endpoint_sides': []}
