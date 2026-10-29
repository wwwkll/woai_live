"""有界有向图规划；池回路与单片段回绕分开判断。"""
import random
import math
from collections import Counter, deque
from .selection import choose_grouped
from .video_groups import group_key


class PlanError(ValueError):
    pass


class SpeechCapacityError(PlanError):
    """存在可播放路径，但实际语音超过容量；保留用于返修的实际选片。"""

    def __init__(self, audio_seconds, capacity_seconds, reference_plan):
        super().__init__(f'语音过长：实际{audio_seconds:.3f}秒，所选视频可说话容量{capacity_seconds:.3f}秒')
        self.audio_seconds = audio_seconds
        self.capacity_seconds = capacity_seconds
        self.reference_plan = reference_plan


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


def media_ready(asset, speaking=None):
    """媒体已转码且发声素材已完成MuseTalk缓存；旧素材缺少状态时按兼容处理。"""
    if asset.get('media_state') not in (None, 'ready'):
        return False
    if (asset.get('allow_speech') if speaking is None else speaking):
        if asset.get('lip_cache_state') not in (None, 'ready', 'skipped'):
            return False
    return True


def usable(assets, speaking=False):
    return [a for a in assets if not a.get('chain_only') and a.get('enabled') and a['status'] not in ('failed', 'removed')
            and not str(a.get('error', '')).startswith('源文件缺失') and a.get('start') and a.get('end')
            and a.get('duration', 0) > 0 and a.get('frame_count', 0) > 0 and a.get('fps', 0) > 0
            and media_ready(a, speaking)
            and (not speaking or a.get('allow_speech'))]


def inspect_pools(assets, idle_ids, speaking_ids):
    all_edges = usable(assets)
    idle = [a for a in all_edges if a['id'] in idle_ids]
    talk = [a for a in usable(assets, True) if a['id'] in speaking_ids]
    # 仅衔接素材可补池间路径，不能偷偷把未入池互动当作可重复底片。
    transitions = [a for a in all_edges if a['purpose'] == 'transition']
    idle_graph = cycle_edges(idle + transitions)
    talk_graph = cycle_edges(talk + [a for a in transitions if a.get('allow_speech')])
    idle_core = [a for a in idle_graph if a['id'] in idle_ids]
    talk_core = [a for a in talk_graph if a['id'] in speaking_ids]
    errors, warnings = [], []
    if not idle_core:
        errors.append('无可持续待机回路')
    if not talk_core:
        errors.append('无允许说话的持续说话回路')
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
    for a in all_edges:
        if a['id'] not in set(idle_ids + speaking_ids):
            continue
        if not a.get('confirmed') or a['status'] != 'available':
            warnings.append({'asset_id': a['id'], 'reason': '素材未检查或首尾未确认，使用时可能失败'})
        if a['id'] in idle_ids and a['duration'] > 3:
            warnings.append({'asset_id': a['id'], 'reason': '待机片段超过3秒，可能增加回复切入等待'})
    for id in set(idle_ids + speaking_ids) - accepted:
        a = next((item for item in assets if item['id'] == id), None)
        if a and a.get('media_state') not in (None, 'ready'):
            reason = '媒体转码/缓存未完成，暂不可用'
        elif a and a.get('allow_speech') and a.get('lip_cache_state') not in (None, 'ready', 'skipped'):
            reason = '口型素材尚未完成缓存，暂不可用'
        else:
            reason = '源文件/媒体参数无效、未允许说话或不在可达往返回路，已排除'
        warnings.append({'asset_id': id, 'reason': reason})
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'entry': entry,
            'idle': [a['id'] for a in reachable_idle], 'speaking': [a['id'] for a in reachable_talk]}


def plan(assets, pools, start, end, duration, seed, asset_id=None, category=None, emotion=None, recent=(), minimize_tail=False,
         previous_asset_id=None, usage=(), fit_speed_max=1.3, group_id=None, scoring=None, return_to_end=True, chain_id=None, chains=()):
    if chain_id:
        from .video_chains import plan_chain, ChainPlanError
        chain = next((c for c in chains if c['id'] == chain_id), None)
        if chain is None:
            raise ChainPlanError('视频链不在任务快照中')
        try:
            return plan_chain(chain, assets, start, end, duration, seed, recent, usage, scoring, return_to_end)
        except SpeechCapacityError:
            raise
        except PlanError as exc:
            raise ChainPlanError(str(exc)) from exc
    if not 0 < duration <= 300:
        raise PlanError('目标时长必须在0～300秒内')

    def loop_interval(a):
        """已独立确认的内部循环区间；仅该区间可直接回绕，不能套用完整片段首尾。"""
        if not a.get('advanced_confirmed'):
            return None
        total = float(a.get('duration') or 0)
        first = max(0.0, float(a.get('loop_start') or 0))
        last = min(total, float(a.get('loop_end') or total))
        if first < last <= total + 1e-9 and (first > 1e-9 or last < total - 1e-9):
            return first, last
        return None

    def safe_end(a, need):
        """短语音只允许在人工标记的实际安全位置结束；未标记则保留完整片段。"""
        total = float(a.get('duration') or 0)
        if not a.get('advanced_confirmed'):
            return total
        points = sorted({min(total, float(x)) for x in a.get('safe_ends', [])
                         if 0 < float(x) <= total + 1e-9})
        for point in points:
            if point + 1e-9 >= need:
                return point
        return total

    all_edges = usable(assets)
    speech_edges = usable(assets, True)
    transitions = [a for a in all_edges if a['purpose'] == 'transition']
    pool = [a for a in speech_edges if a['id'] in pools['speaking']]
    loop_graph = cycle_edges(pool + [a for a in transitions if a in speech_edges])
    def bridge_path(start_node, end_node):
        # 优先使用用途为衔接的素材；没有时退回完整合法边，保持动作可执行。
        direct = path(transitions, start_node, end_node)
        return direct if direct is not None else path(all_edges, start_node, end_node)
    rng = random.Random(seed)
    counts = Counter(dict(usage)) if usage else Counter(recent)
    selection_recent = list(recent)
    choices = []
    route = []
    reasons = []
    cursor = start
    candidates = [a for a in speech_edges if a['purpose'] != 'transition']
    feasible = [a for a in candidates if bridge_path(start, a['start']) is not None
                and (a['duration'] / a.get('speed_min', .9) >= duration
                     or loop_interval(a) is not None
                     or any(path(speech_edges, a['end'], b['start']) is not None for b in loop_graph))
                and bridge_path(a['end'], end) is not None]
    feasible = [a for a in feasible if a['id'] != previous_asset_id or a.get('allow_self_loop') or a['start'] != start]
    # 普通说话是默认意图，不应据此把未入说话池的互动素材当作可重复底片。
    explicit_category = category if category and category != '普通说话' else None
    exact = ([a for a in feasible if a['id'] == asset_id] if asset_id else
             [a for a in feasible if group_key(a) == group_id] if group_id else [])
    category_matches = [a for a in feasible if explicit_category and a.get('category') == explicit_category]
    pool_feasible = [a for a in feasible if a['id'] in pools['speaking']]
    plain_pool = [a for a in pool_feasible if a.get('category') == '普通说话'] or pool_feasible
    if exact and asset_id:
        preferred = exact
    elif explicit_category:
        # 明确指定非默认类别时允许未入池互动素材执行一次，但必须能出口回说话回路。
        preferred = list({a['id']: a for a in category_matches + pool_feasible}.values()) or plain_pool
    else:
        # 没有明确动作或只给情绪时只在说话池内选择，情绪只作偏好。
        preferred = list({a['id']: a for a in exact + pool_feasible}.values())
    if asset_id and not exact:
        if not any(a['id'] == asset_id for a in assets):
            reasons.append('指定素材无效：' + asset_id)
        else:
            reasons.append('精确素材不可达，改用同类/说话池')
    if group_id and not exact:
        reasons.append('指定视频组无合法成员，改用同类/说话池')
    if explicit_category and not exact and not category_matches:
        reasons.append('动作类别“' + explicit_category + '”无可用素材，改用普通说话')
    if not preferred:
        # 短语音能执行同一意图才认定为容量问题；缺素材、不可达等不进入语义返修。
        if duration > .01:
            try:
                reference = plan(assets, pools, start, end, .01, seed, asset_id=asset_id,
                    category=category, emotion=emotion, recent=recent, previous_asset_id=previous_asset_id,
                    usage=usage, group_id=group_id, scoring=scoring, return_to_end=return_to_end)
            except PlanError:
                reference = None
            if reference:
                by_id = {a['id']: a for a in assets}
                capacity = sum(by_id[p['asset_id']]['duration'] / max(.9, by_id[p['asset_id']].get('speed_min', .9))
                               for p in reference['segments'] if p['mode'] == 'lip')
                if capacity + 1e-8 < duration:
                    raise SpeechCapacityError(duration, capacity, reference)
        raise PlanError('没有可达的说话主体')

    def bridge_cost(a):
        return (len(bridge_path(start, a['start']) or []) + len(bridge_path(a['end'], end) or []))

    def llm_score(a):
        if asset_id:
            return float(a['id'] == asset_id)
        if group_id:
            return float(group_key(a) == group_id)
        if explicit_category:
            return float(a.get('category') == explicit_category)
        return float(emotion in a.get('emotions', [])) if emotion else 1.0

    def choose(options, cost=None, target=None):
        selected, trace = choose_grouped(options, assets, counts, selection_recent, rng, cost,
            target=target or duration, llm_score=llm_score, scoring=scoring, prefer_stable=True)
        choices.append(trace)
        counts[selected['id']] += 1
        selection_recent.append(selected['id'])
        return selected

    primary_cost = bridge_cost
    if minimize_tail and not exact:
        # 只在同一业务意图的候选内优化；不截断素材或覆盖精确指定。
        # 语音范围内的口型保持原速，只按fit_speed_max压缩语音结束后的底片尾段。
        fitting = [a for a in preferred if a['duration'] / a.get('speed_min', .9) >= duration]
        if fitting:
            def cost(a):
                lead_path = path(all_edges, start, a['start'])
                tail_path = path(all_edges, a['end'], end)
                played = duration + max(0.0, a['duration'] - duration) / max(1.0, fit_speed_max)
                return sum(e['duration'] for e in lead_path + tail_path) + played
            primary_cost = lambda a: (0 if a in fitting else 1, cost(a), bridge_cost(a))
    primary = choose(preferred, cost=primary_cost)
    selection_recent.pop()  # 选择先确定，近期序列仍按实际的前导→主体播放顺序记录。
    lead = bridge_path(cursor, primary['start'])
    for a in lead:
        route.append((a, False, a['duration']))
        counts[a['id']] += 1
        selection_recent.append(a['id'])
    selection_recent.append(primary['id'])
    primary_seconds = primary['duration']
    if loop_interval(primary) and duration > primary_seconds:
        # 已确认的内部循环区间可覆盖长语音，不需要重复入口/出口不匹配的完整片段。
        primary_seconds = duration
    route.append((primary, True, primary_seconds))
    cursor = primary['end']
    covered = primary_seconds
    for _ in range(1500):
        available = sum(seconds/a.get('speed_min',0.9) for a,voice,seconds in route if voice)
        if available >= duration:
            break
        options = [a for a in loop_graph if a['start'] == cursor and bridge_path(a['end'], end) is not None]
        last = route[-1][0]
        if not last.get('allow_self_loop'):
            options = [a for a in options if a['id']!=last['id']]
        target = None
        if not options:
            connectors = [a for a in loop_graph if path(speech_edges, cursor, a['start']) is not None]
            if not last.get('allow_self_loop'):
                connectors = [a for a in connectors if a['id']!=last['id']]
            if not connectors:
                raise PlanError('连续语音无合法后续路径')
            target = choose(connectors, cost=lambda a: len(bridge_path(a['end'], end) or []),
                            target=max(.001, duration - covered))
            selection_recent.pop()
            bridge = path(speech_edges, cursor, target['start'])
            for a in bridge:
                route.append((a, True, a['duration']))
                counts[a['id']] += 1
                selection_recent.append(a['id'])
                covered += a['duration']
            cursor = target['start']
            selection_recent.append(target['id'])
            options = [target]
        a = target or choose(options, cost=lambda a: len(bridge_path(a['end'], end) or []),
                             target=max(.001, duration - covered))
        seconds = a['duration']
        if loop_interval(a) and duration - covered > seconds:
            seconds = duration - covered
        route.append((a, True, seconds))
        covered += seconds
        cursor = a['end']
    else:
        raise PlanError('路径搜索达到预算')
    tail = bridge_path(cursor, end) if return_to_end else []
    if tail is None:
        raise PlanError('没有合法收尾')
    route.extend((a, False, a['duration']) for a in tail)
    # 语音短于动作时只在人工标记的安全位置结束；未标记仍完整播放。
    voiced = [i for i, (a, voice, seconds) in enumerate(route) if voice]
    tail_index, tail_need = None, 0.0
    if voiced:
        last_index = voiced[-1]
        before = sum(seconds for a, voice, seconds in route[:last_index] if voice)
        need = duration - before
        a, _, seconds = route[last_index]
        if 0 < need < seconds - 1e-9:
            point = safe_end(a, need)
            if need - 1e-9 <= point < seconds - 1e-9:
                route[last_index] = (a, True, point)
                seconds = point
            # 口型段保持原速；MuseTalk只输出语音范围内的口型，语音后的底片可本地加速。
            if (minimize_tail and fit_speed_max > 1.0 + 1e-9
                    and loop_interval(a) is None and seconds <= a['duration'] + 1e-9):
                tail_index, tail_need = last_index, need
    # 合法全片边界；只收窄到素材许可速度。
    def rate_for(a,rate):
        return max(a.get('speed_min',0.9),min(a.get('speed_max',1.1),rate))
    if tail_index is not None:
        # 语音段和口型输入保持1.0；尾段在时间线里单独加速。
        speed = 1.0
    else:
        # 每条素材独立收窄，不能把互不相交的速度范围合成一个非法倍速。
        low,high=0.9,1.1
        for _ in range(60):
            middle=(low+high)/2
            coverage=sum(seconds/rate_for(a,middle) for a,voice,seconds in route if voice)
            if coverage>=duration:low=middle
            else:high=middle
        speed=low
        if duration < sum(seconds for a, voice, seconds in route if voice):
            # 不以加速口型动作来缩短收尾；语音长于动作时才使用慢速覆盖。
            speed = min(speed, 1.0)
        # 二分搜索会把精确1.0算成0.999999…，导致25fps素材源帧索引出现重复帧，
        # 既破坏原文件缓存复用，也让口型与底片错开一帧。
        if abs(speed - 1.0) < 1e-6:
            speed = 1.0
        else:
            # 量化到0.05并向下取整：更慢的播放一定仍能覆盖语音，同时让同一素材
            # 的速度变体数量有界，MuseTalk可复用稳定的变速代理缓存。
            speed = max(0.9, math.floor(speed * 20 + 1e-9) / 20)
    timeline, pts = [], 0
    lead_ticks = sum(math.ceil(a['duration']/rate_for(a,1.0)*48000) for a in lead)
    speech_end = lead_ticks + round(duration * 48000)
    tail_rate = max(1.0, math.floor(fit_speed_max * 20 + 1e-9) / 20)
    for index, (a, voice, seconds) in enumerate(route):
        source_start = a.get('trim_start', 0)
        last_source=min(a['frame_count']-1,math.ceil((source_start+a['duration'])*a['fps']-1e-8)-1)
        if index == tail_index:
            # 口型帧与语音严格对齐并保持原速；尾段只推进底片源帧，不再送MuseTalk。
            rate = rate_for(a, 1.0)
            lip_frames = max(1, math.ceil(tail_need * 25))
            tail_frames = max(0, math.ceil((seconds - tail_need) / tail_rate * 25))
            lip_indices = [min(last_source, int((source_start + n * rate / 25) * a['fps'] + 1e-9))
                           for n in range(lip_frames)]
            tail_begin = source_start + tail_need
            tail_indices = [min(last_source, int((tail_begin + n * tail_rate / 25) * a['fps'] + 1e-9))
                            for n in range(tail_frames)]
            if lip_indices and tail_indices and tail_indices[0] <= lip_indices[-1]:
                shift = (lip_indices[-1] + 1) / a['fps'] - tail_begin
                tail_indices = [min(last_source, int((tail_begin + shift + n * tail_rate / 25) * a['fps'] + 1e-9))
                                for n in range(tail_frames)]
            ticks = (lip_frames + tail_frames) * 1920
            timeline.append({'asset_id': a['id'], 'asset_version': a['version'], 'pts': pts,
                             'duration_ticks': ticks, 'start': a['start'], 'end': a['end'],
                             'speed': rate, 'source_indices': lip_indices + tail_indices,
                             'mode': 'lip', 'tail_speed': tail_rate, 'tail_frames': tail_frames})
            pts += ticks
            continue
        rate = rate_for(a,speed if voice else 1.0)
        ticks = math.ceil(seconds / rate * 48000)
        frames = max(1, (ticks + 1919) // 1920)
        interval = loop_interval(a) if voice else None
        if interval and seconds > a['duration'] + 1e-9:
            # 内部循环只回绕人工确认的区间；入口/出口各按该区间的实际帧。
            loop_start = source_start + interval[0]
            loop_end = min(source_start + a['duration'], source_start + interval[1])
            length = loop_end - loop_start
            first_frame = min(last_source, int(loop_start * a['fps'] + 1e-9))
            end_frame = min(last_source + 1, int(math.floor(loop_end * a['fps'] - 1e-9)) + 1)
            indices = [min(max(first_frame, end_frame - 1),
                           int((loop_start + ((n * rate / 25) % length)) * a['fps'] + 1e-9))
                       for n in range(frames)]
        else:
            # 浮点误差会让精确的29帧算成28.999…并留下重复源帧；加极小量再取整。
            indices = [min(last_source, int((source_start + n * rate / 25) * a['fps'] + 1e-9))
                       for n in range(frames)]
        timeline.append({'asset_id': a['id'], 'group_id': group_key(a), 'asset_version': a['version'], 'pts': pts, 'duration_ticks': ticks,
                         'start': a['start'], 'end': a['end'], 'speed': rate, 'source_indices': indices,
                         'mode': 'lip' if voice else 'silent'})
        pts += ticks
    return {'seed': seed, 'graph_version': [(a['id'], a['version']) for a in assets], 'choices': choices,
            'recent':list(recent),'usage':dict(usage),
            'excluded':[{'asset_id':a['id'],'reason':'入口/出口/说话续接不可达或硬约束不满足'}
                                             for a in assets if a not in feasible],
            'degraded': reasons, 'segments': timeline, 'speech_start': lead_ticks, 'speech_end': speech_end,
            'end_pts': pts, 'end': end if return_to_end else cursor, 'duration': pts / 48000}


FRAME_TICKS = 1920  # 25fps，一帧在48kHz时间基准下的tick数


def silent_prefix(assets, start, actions, previous_asset_id=None):
    """按模型顺序执行无声动作，自动补最短时长合法路径，不截断动作。"""
    import heapq
    from itertools import count
    edges = usable(assets)
    serial = count()

    def shortest(node, target, previous):
        queue = [(0.0, next(serial), node, previous, [])]
        visited = set()
        while queue:
            seconds, _, pose, last, route = heapq.heappop(queue)
            if pose == target:
                return route
            if (pose, last) in visited or len(route) >= 24:
                continue
            visited.add((pose, last))
            for a in edges:
                if a['start'] != pose or (a['id'] == last and not a.get('allow_self_loop')):
                    continue
                rate = max(a.get('speed_min', .9), min(a.get('speed_max', 1.1), 1.0))
                heapq.heappush(queue, (seconds + a['duration'] / rate, next(serial),
                                      a['end'], a['id'], route + [a]))
        return None

    route, cursor, previous = [], start, previous_asset_id
    for action in actions:
        candidates = [a for a in edges if
                      (group_key(a) == action['group_id'] if 'group_id' in action
                       else a.get('category') == action.get('category'))]
        options = []
        for a in candidates:
            lead = shortest(cursor, a['start'], previous)
            last = lead[-1]['id'] if lead else previous
            if lead is None or (last == a['id'] and not a.get('allow_self_loop')):
                continue
            selected = lead + [a]
            cost = sum(e['duration'] / max(e.get('speed_min', .9), min(e.get('speed_max', 1.1), 1.0))
                       for e in selected)
            options.append((cost, a['id'], selected))
        if not options:
            raise PlanError('插入动作没有合法可达成员：' + str(action))
        selected = min(options, key=lambda item: item[:2])[2]
        route.extend(selected)
        cursor, previous = selected[-1]['end'], selected[-1]['id']
    timeline, pts = [], 0
    for a in route:
        rate = max(a.get('speed_min', .9), min(a.get('speed_max', 1.1), 1.0))
        frames = math.ceil(a['duration'] / rate * 25)
        source_start = a.get('trim_start', 0)
        last = min(a['frame_count'] - 1, math.ceil((source_start + a['duration']) * a['fps'] - 1e-8) - 1)
        timeline.append({'asset_id': a['id'], 'group_id': group_key(a), 'asset_version': a['version'],
                         'pts': pts, 'duration_ticks': frames * FRAME_TICKS,
                         'start': a['start'], 'end': a['end'], 'speed': rate, 'mode': 'silent',
                         'source_indices': [min(last, int((source_start + n * rate / 25) * a['fps'] + 1e-9))
                                            for n in range(frames)]})
        pts += frames * FRAME_TICKS
    return timeline, cursor, previous


def split_speech(timeline, sample_counts):
    """按TTS句段样本数切分口型区间，保证帧数与音频严格对齐且不丢尾。

    帧按其起始tick归属到句段，因此各句帧数之和等于语音总帧数，不重复也不遗漏。
    返回的每句携带可按序取帧的 frames 列表，供逐句送口型与逐句缓冲使用。
    """
    if not sample_counts or any(type(n) is not int or n <= 0 for n in sample_counts):
        raise PlanError('句段采样数必须为正整数')
    total = sum(sample_counts)
    if timeline['speech_end'] - timeline['speech_start'] != total:
        raise PlanError('语音区间与句段样本数不一致')
    speech = [s for s in timeline['segments'] if s['mode'] == 'lip']
    if not speech or speech[0]['pts'] != timeline['speech_start']:
        raise PlanError('口型区间与语音起点不一致')

    frames = []
    for segment in speech:
        for index in segment['source_indices']:
            frames.append({'asset_id': segment['asset_id'], 'asset_version': segment['asset_version'],
                           'source_index': index, 'speed': segment['speed'], 'start': segment['start'],
                           'end': segment['end']})
    expected = (total + FRAME_TICKS - 1) // FRAME_TICKS
    if len(frames) < expected:
        raise PlanError('计划帧数不足以覆盖语音')
    # 逐片段向上取整可能多出至多一句的尾部帧，按语音总帧数截断。
    frames = frames[:expected]

    result, offset = [], 0
    for number, count in enumerate(sample_counts):
        end_offset = offset + count
        first = (offset + FRAME_TICKS - 1) // FRAME_TICKS
        last = (end_offset + FRAME_TICKS - 1) // FRAME_TICKS
        if last <= first:
            raise PlanError('句段过短，无法对齐视频帧')
        result.append({'index': number, 'sample_count': count,
                       'pts': timeline['speech_start'] + offset,
                       'end_pts': timeline['speech_start'] + end_offset,
                       'frame_count': last - first, 'frames': frames[first:last]})
        offset = end_offset
    return {'frame_ticks': FRAME_TICKS, 'speech_start': timeline['speech_start'],
            'speech_end': timeline['speech_end'], 'frame_count': expected, 'segments': result}
