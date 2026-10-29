"""视频链持久化、结构检查及有界顺序编排；复用视频组和原媒体时间线。"""
import math
import random
from collections import Counter

from pydantic import Field
from .schemas import Strict
from .database import Entity, dump
from .video_groups import group_key
from .selection import choose_grouped
from .choreography import PlanError, SpeechCapacityError


class ChainPlanError(PlanError):
    """单条链不可匹配不代表整个默认待机／说话路径失效。"""


class ChainNode(Strict):
    name: str = Field(min_length=1, max_length=40)
    group_ids: list[str] = Field(default_factory=list, max_length=32)


class ChainEdit(Strict):
    avatar_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default='', max_length=800)
    nodes: list[ChainNode] = Field(default_factory=list, max_length=24)
    version: int | None = Field(default=None, ge=1)


def repeatable(a):
    return (a.get('allow_speech') and a.get('allow_self_loop') and a.get('natural_loop_confirmed')
            and a['start'] == a['end'] and 0 < a['duration'] < 3)


def chain_assets(assets):
    # 专用成员只在本函数内临时授权，不改变原对象或普通候选。
    from .choreography import usable, media_ready
    return [a for a in usable([{**a, 'chain_only': False} for a in assets])
            if media_ready(a, bool(a.get('allow_speech')))]


def inspect(chain, assets):
    available = chain_assets(assets)
    errors, layers = [], []
    if not chain.get('description', '').strip():
        errors.append({'node': None, 'message': '请填写供模型调用的视频链说明'})
    if not chain.get('nodes'):
        errors.append({'node': None, 'message': '请至少添加一个节点'})
    for index, node in enumerate(chain.get('nodes', [])):
        ids = node.get('group_ids', [])
        layer = [a for a in available if group_key(a) in ids]
        layers.append(layer)
        if not ids or not layer:
            errors.append({'node': index, 'message': '节点没有已启用且媒体就绪的候选组'})
        if len({bool(a.get('allow_speech')) for a in layer}) > 1:
            errors.append({'node': index, 'message': '同一节点请选择对口型资格一致的视频组'})
    reached = set()
    for index, layer in enumerate(layers):
        connected = layer if index == 0 else [a for a in layer if a['start'] in reached]
        if layer and not connected:
            errors.append({'node': index, 'message': '与前面节点没有合法首尾路径'})
        reached = {a['end'] for a in connected}
    modes = [bool(layer and layer[0].get('allow_speech')) for layer in layers]
    # 一条模型句段是一条连续PCM；不在不可说话动作中途切断句子。
    runs = sum(t and (i == 0 or not modes[i-1]) for i, t in enumerate(modes))
    if runs > 1:
        errors.append({'node': None, 'message': '说话节点应连续排列，不能让同一句台词跨越不可对口型动作'})
    return {'ok': not errors, 'errors': errors, 'node_count': len(layers),
            'speaking': runs > 0, 'speaking_nodes': [i for i, t in enumerate(modes) if t], 'loopable_nodes': [i for i, l in enumerate(layers) if any(repeatable(a) for a in l)]}


def listing(service, db, owner):
    scene = service.scene_id(db, owner)
    assets = service.assets(db, owner)
    return [{**dump(row), 'check': inspect(row.data, assets)}
            for row in service.db.list(db, 'video_chain') if row.status != 'removed'
            and row.data.get('avatar_id') == owner and row.data.get('scene_id', '') == scene]


def save(service, values, id=None):
    data = ChainEdit.model_validate(values).model_dump()
    with service.lock, service.db.transaction() as db:
        service.unlocked(db)
        owner = service.avatar(db, data['avatar_id']).id
        row = db.get(Entity, id) if id else None
        if id and (not row or row.kind != 'video_chain' or row.status == 'removed'
                   or row.data['avatar_id'] != owner or row.data.get('scene_id', '') != service.scene_id(db, owner)):
            raise ValueError('视频链不存在或不属于当前人物／场景')
        if row and data['version'] != row.version:
            raise ValueError('视频链已更新，请重新打开后保存')
        groups = {g['id'] for g in service.video_groups(db, owner)}
        for node in data['nodes']:
            if any(g not in groups for g in node['group_ids']) or len(set(node['group_ids'])) != len(node['group_ids']):
                raise ValueError('视频组不存在、重复或不属于当前人物／场景')
        data.pop('version')
        data['scene_id'] = service.scene_id(db, owner)
        if row:
            service.db.change(row, data)
        else:
            row = service.db.add(db, 'video_chain', data)
        service.db.event(db, 'video_chain.saved', {'chain_id': row.id, 'avatar_id': owner})
        return {**dump(row), 'check': inspect(data, service.assets(db, owner))}


def plan_chain(chain, assets, start, end, duration, seed, recent=(), usage=(), scoring=None, return_to_end=True):
    from .choreography import PlanError, path
    if not math.isfinite(duration) or not 0 < duration <= 300:
        raise PlanError('目标语音时长必须在0～300秒内')
    check = inspect(chain, assets)
    if not check['ok']:
        raise PlanError('视频链不可用：' + check['errors'][0]['message'])
    available = chain_assets(assets)
    layers = [[a for a in available if group_key(a) in n['group_ids']] for n in chain['nodes']]
    locked = chain.get('_locked_asset_ids')
    if locked is not None:
        if len(locked) != len(layers):
            raise PlanError('视频链锁定路径与节点不一致')
        layers = [[a for a in layer if a['id'] == locked[i]] for i, layer in enumerate(layers)]
        if not all(layers):
            raise PlanError('视频链锁定视频不再可用，不能通过返修改选')
    ordinary = [a for a in available if not next(x for x in assets if x['id'] == a['id']).get('chain_only')]
    # 链内不能插外部动作；只有最外层入口／收尾可使用普通合法衔接。
    reachable = set()
    eligible = [None] * len(layers)
    for i in reversed(range(len(layers))):
        eligible[i] = [a for a in layers[i] if (not return_to_end or path(ordinary, a['end'], end) is not None)
                       ] if i == len(layers)-1 else [a for a in layers[i] if a['end'] in reachable]
        reachable = {a['start'] for a in eligible[i]}
    from functools import lru_cache
    @lru_cache(None)
    def remaining(index, pose):
        if index == len(eligible):
            return 0.0
        values = []
        for a in eligible[index]:
            if a['start'] != pose:
                continue
            following = remaining(index+1, a['end'])
            if following < 0:
                continue
            own = (300.0 if repeatable(a) else a['duration']/a.get('speed_min', .9)) if a.get('allow_speech') else 0
            values.append(own+following)
        return max(values, default=-1.0)
    maximum = max((remaining(0, a['start']) for a in eligible[0]
                   if path(ordinary, start, a['start']) is not None), default=-1.0)
    if maximum < 0:
        raise PlanError('视频链没有合法入口或收尾路径')
    if 0 < maximum + 1e-8 < duration:
        reference = plan_chain(chain, assets, start, end, maximum, seed, recent, usage, scoring, return_to_end)
        raise SpeechCapacityError(duration, maximum, reference)
    rng, counts, history, choices = random.Random(seed), Counter(dict(usage)) if usage else Counter(recent), list(recent), []
    route, cursor = [], start
    for i, options in enumerate(eligible):
        options = [a for a in options if (path(ordinary, cursor, a['start']) is not None if i == 0 else a['start'] == cursor)]
        prior = sum(a['duration']/a.get('speed_min', .9) for a, v, _ in route if v)
        if not any(v and repeatable(a) for a, v, _ in route):
            options = [a for a in options if prior + remaining(i, a['start']) >= duration-1e-8
                       and (300 if repeatable(a) else a['duration']/a.get('speed_min', .9) if a.get('allow_speech') else 0)
                       + remaining(i+1, a['end']) + prior >= duration-1e-8]
        if not options:
            raise PlanError('视频链没有满足语音时长的合法路径')
        a, trace = choose_grouped(options, available, counts, history, rng, target=duration,
                                  llm_score=lambda a: 1.0, scoring=scoring)
        choices.append({**trace, 'chain_node': i})
        if i == 0:
            route.extend((g, False, None) for g in path(ordinary, cursor, a['start']))
        route.append((a, bool(a.get('allow_speech')), i))
        cursor = a['end']
        counts[a['id']] += 1
        history.append(a['id'])
    if return_to_end:
        tail = path(ordinary, cursor, end)
        if tail is None:
            raise PlanError('视频链没有合法外层收尾')
        route.extend((g, False, None) for g in tail)
    voices = [a for a, voice, _ in route if voice]
    if not voices:
        raise PlanError('此视频链没有可对口型节点，不能承载回复台词')
    def capacity(items):
        return sum(a['duration']/a.get('speed_min', .9) for a, v, _ in items if v)
    # 容量不够只重复节点自身；不依赖服务端隐式正反循环。
    for _ in range(1500):
        if capacity(route) + 1e-8 >= duration:
            break
        candidates = [(i, x) for i, x in enumerate(route) if x[1] and repeatable(x[0])]
        if not candidates:
            raise PlanError('视频链语音过长且节点不可循环')
        i, item = min(candidates, key=lambda x: counts[x[1][0]['id']])
        route.insert(i+1, item)
        counts[item[0]['id']] += 1
    else:
        raise PlanError('视频链循环达到预算')
    low, high = .9, 1.0
    for _ in range(50):
        mid = (low+high)/2
        covered = sum(a['duration']/max(a.get('speed_min', .9), min(a.get('speed_max', 1.1), mid))
                      for a, v, _ in route if v)
        if covered >= duration:
            low = mid
        else:
            high = mid
    speed = 1.0 if abs(low-1) < 1e-6 else max(.9, math.floor((low+1e-9)*20)/20)
    timeline, pts, first = [], 0, None
    for a, voice, node in route:
        rate = max(a.get('speed_min', .9), min(a.get('speed_max', 1.1), speed if voice else 1))
        frames = math.ceil(a['duration']/rate*25-1e-8)
        if voice and first is None:
            first = pts
        source = a.get('trim_start', 0)
        last = min(a['frame_count']-1, math.ceil((source+a['duration'])*a['fps']-1e-8)-1)
        timeline.append({'asset_id': a['id'], 'asset_version': a['version'], 'group_id': group_key(a),
                         'chain_node': node, 'pts': pts, 'duration_ticks': frames*1920,
                         'start': a['start'], 'end': a['end'], 'speed': rate,
                         'mode': 'lip' if voice else 'silent',
                         'source_indices': [min(last, int((source+n*rate/25)*a['fps']+1e-9)) for n in range(frames)]})
        pts += frames*1920
    return {'chain_id': chain['id'], 'chain_version': chain.get('version'), 'seed': seed,
            'graph_version': [(a['id'], a['version']) for a in assets], 'segments': timeline,
            'speech_start': first, 'speech_end': first+round(duration*48000), 'end_pts': pts,
            'duration': pts/48000, 'end': end if return_to_end else cursor, 'choices': choices,
            'recent': list(recent), 'usage': dict(usage), 'excluded': [],
            'degraded': [f'节点{node+1}为覆盖实际语音合法循环{count}次，保留完整起手和收尾'
                         for node, count in Counter(n for a, v, n in route if v).items() if count > 1]}
