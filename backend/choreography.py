"""有界有向图规划；池回路与单片段回绕分开判断。"""
import random
import math
from collections import Counter, deque


class PlanError(ValueError):
    pass


def path(edges, start, end, max_edges=24):
    if start == end:
        return []
    queue = deque([(start, [])])
    visited = {start}
    while queue:
        node, route = queue.popleft()
        if len(route) >= max_edges:
            continue
        for e in edges:
            if e['start'] != node:
                continue
            result = route + [e]
            if e['end'] == end:
                return result
            if e['end'] not in visited:
                visited.add(e['end'])
                queue.append((e['end'], result))
    return None


def cycle_edges(edges):
    def repeatable(e):
        if e['start'] != e['end'] or e.get('allow_self_loop'):
            return path(edges, e['end'], e['start']) is not None
        # 禁止a直接接a；仍允许a→b→…→a这样的跨素材回路。
        others=[other for other in edges if other['id']!=e['id']]
        return any(other['start']==e['end'] and path(others,other['end'],e['start']) is not None for other in others)
    return [e for e in edges if repeatable(e)]


def usable(assets, speaking=False):
    return [a for a in assets if a.get('enabled') and a['status'] == 'available' and a.get('confirmed')
            and (not speaking or (a.get('allow_speech') and a.get('lip_ready')))]


def inspect_pools(assets, idle_ids, speaking_ids):
    all_edges = usable(assets)
    idle = [a for a in all_edges if a['id'] in idle_ids and a['duration'] <= 3]
    talk = [a for a in usable(assets, True) if a['id'] in speaking_ids]
    # 仅衔接素材可补池间路径，不能偷偷把未入池互动当作可重复底片。
    transitions = [a for a in all_edges if a['purpose'] == 'transition']
    idle_graph = cycle_edges(idle + transitions)
    talk_graph = cycle_edges(talk + [a for a in transitions if a.get('allow_speech') and a.get('lip_ready')])
    idle_core = [a for a in idle_graph if a['id'] in idle_ids]
    talk_core = [a for a in talk_graph if a['id'] in speaking_ids]
    errors, warnings = [], []
    if not idle_core:
        errors.append('无可持续待机回路（源时长须≤3秒）')
    if not talk_core:
        errors.append('无口型就绪的持续说话回路')
    entry = None
    joint = idle + talk + transitions
    for i in idle_core:
        for t in talk_core:
            if path(joint, i['start'], t['start']) is not None and path(joint, t['end'], i['start']) is not None:
                entry = i['start']
                break
        if entry:
            break
    if idle_core and talk_core and not entry:
        errors.append('待机与说话回路不能双向转换')
    reachable_idle = [a for a in idle_core if entry and path(idle_graph, entry, a['start']) is not None
                      and path(idle_graph, a['end'], entry) is not None]
    reachable_talk = [a for a in talk_core if entry and path(joint, entry, a['start']) is not None
                      and path(joint, a['end'], entry) is not None]
    accepted = {a['id'] for a in reachable_idle + reachable_talk}
    for id in set(idle_ids + speaking_ids) - accepted:
        warnings.append({'asset_id': id, 'reason': '未就绪、超长或不在可达往返回路，已排除'})
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'entry': entry,
            'idle': [a['id'] for a in reachable_idle], 'speaking': [a['id'] for a in reachable_talk]}


def plan(assets, pools, start, end, duration, seed, asset_id=None, category=None, emotion=None, recent=()):
    if not 0 < duration <= 300:
        raise PlanError('目标时长必须在0～300秒内')
    all_edges = usable(assets)
    speech_edges = usable(assets, True)
    transitions = [a for a in all_edges if a['purpose'] == 'transition']
    pool = [a for a in speech_edges if a['id'] in pools['speaking']]
    loop_graph = cycle_edges(pool + [a for a in transitions if a in speech_edges])
    if not loop_graph:
        raise PlanError('没有持续说话回路')
    rng = random.Random(seed)
    counts = Counter(recent)
    used = set()
    choices = []
    route = []
    reasons = []
    cursor = start
    candidates = [a for a in speech_edges if a['purpose'] != 'transition']
    feasible = [a for a in candidates if path(all_edges, start, a['start']) is not None
                and any(path(speech_edges, a['end'], b['start']) is not None for b in loop_graph)
                and path(all_edges, a['end'], end) is not None]
    exact = [a for a in feasible if a['id'] == asset_id]
    matching = [a for a in feasible if (category and a.get('category') == category)
                or (emotion and emotion in a.get('emotions', []))]
    preferred = exact or matching
    if asset_id and not exact:
        reasons.append('精确素材不可用或不可达，改用同类/说话池')
    if not preferred:
        preferred = [a for a in loop_graph if a['id'] in pools['speaking'] and a in feasible]
    if not preferred:
        raise PlanError('没有可达的说话主体')

    def choose(options):
        fresh = [a for a in options if a['id'] not in used and a['id'] not in recent[-3:]]
        options2 = fresh or [a for a in options if a['id'] not in used] or options
        low = min(counts[a['id']] for a in options2)
        finalists = sorted([a for a in options2 if counts[a['id']] == low], key=lambda a: a['id'])
        selected = rng.choice(finalists)
        choices.append({'candidates': [a['id'] for a in options], 'selected': selected['id'],
                        'repeat_reason': '唯一合法路径/长语音覆盖' if selected['id'] in used else None})
        counts[selected['id']] += 1
        used.add(selected['id'])
        return selected

    primary = choose(preferred)
    lead = path(all_edges, cursor, primary['start'])
    for a in lead:
        route.append((a, False))
    route.append((primary, True))
    cursor = primary['end']
    covered = primary['duration']
    for _ in range(1500):
        available = sum(a['duration']/a.get('speed_min',0.9) for a,voice in route if voice)
        if available >= duration:
            break
        options = [a for a in loop_graph if a['start'] == cursor and path(all_edges, a['end'], end) is not None]
        last = route[-1][0]
        if not last.get('allow_self_loop'):
            options = [a for a in options if a['id']!=last['id']]
        if not options:
            connectors = [a for a in loop_graph if path(speech_edges, cursor, a['start']) is not None]
            if not last.get('allow_self_loop'):
                connectors = [a for a in connectors if a['id']!=last['id']]
            if not connectors:
                raise PlanError('连续语音无合法后续路径')
            target = choose(connectors)
            bridge = path(speech_edges, cursor, target['start'])
            for a in bridge:
                route.append((a, True))
                covered += a['duration']
            cursor = target['start']
            options = [target]
        a = choose(options)
        route.append((a, True))
        covered += a['duration']
        cursor = a['end']
    else:
        raise PlanError('路径搜索达到预算')
    tail = path(all_edges, cursor, end)
    if tail is None:
        raise PlanError('没有合法收尾')
    route.extend((a, False) for a in tail)
    # 合法全片边界；只收窄到素材许可速度，短语音剩余部分明确记无声收尾。
    def rate_for(a,rate):
        return max(a.get('speed_min',0.9),min(a.get('speed_max',1.1),rate))
    # 每条素材独立收窄，不能把互不相交的速度范围合成一个非法倍速。
    low,high=0.9,1.1
    for _ in range(60):
        middle=(low+high)/2
        coverage=sum(a['duration']/rate_for(a,middle) for a,voice in route if voice)
        if coverage>=duration:low=middle
        else:high=middle
    speed=low
    timeline, pts = [], 0
    lead_ticks = sum(math.ceil(a['duration']/rate_for(a,1.0)*48000) for a in lead)
    speech_end = lead_ticks + round(duration * 48000)
    for a, voice in route:
        rate = rate_for(a,speed if voice else 1.0)
        ticks = math.ceil(a['duration'] / rate * 48000)
        source_start = a.get('trim_start', 0)
        last_source=min(a['frame_count']-1,math.ceil((source_start+a['duration'])*a['fps']-1e-8)-1)
        indices = [min(last_source, int((source_start + n * rate / 25) * a['fps']))
                   for n in range(max(1, (ticks + 1919) // 1920))]
        timeline.append({'asset_id': a['id'], 'asset_version': a['version'], 'pts': pts, 'duration_ticks': ticks,
                         'start': a['start'], 'end': a['end'], 'speed': rate, 'source_indices': indices,
                         'mode': 'lip' if voice else 'silent'})
        pts += ticks
    return {'seed': seed, 'graph_version': [(a['id'], a['version']) for a in assets], 'choices': choices,
            'recent':list(recent),'excluded':[{'asset_id':a['id'],'reason':'入口/出口/说话续接不可达或硬约束不满足'}
                                             for a in assets if a not in feasible],
            'degraded': reasons, 'segments': timeline, 'speech_start': lead_ticks, 'speech_end': speech_end,
            'end_pts': pts, 'end': end, 'duration': pts / 48000}
