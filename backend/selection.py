"""可扩展评分维度；合法候选先选视频组，再选组内视频。"""
from collections import Counter
import math
from .video_groups import group_key

DEFAULT_WEIGHTS = {'group': {'llm': 60.0, 'freshness': 25.0, 'duration': 15.0},
                   'video': {'llm': 60.0, 'freshness': 25.0, 'duration': 15.0}}
# 待机呼吸本来就是高频插播片段：近期惩罚更轻、累计次数衰减更慢，允许连续选中。
BREATH_FRESHNESS = {'recent_last': .9, 'recent_near': .97, 'count_factor': .25}


def duration_fit(asset, target):
    if not target or target <= 0:
        return 1.0
    duration = float(asset['duration'])
    low = duration / float(asset.get('speed_max') or 1.1)
    high = duration / float(asset.get('speed_min') or .9)
    distance = max(low - target, target - high, 0)
    return 1.0 / (1.0 + distance / target)


def weighted_scores(metrics, weights):
    total = sum(weights.values())
    if total <= 0 or any(not math.isfinite(value) or value < 0 for value in weights.values()) or set(weights) != set(metrics):
        raise ValueError('评分维度或权重非法')
    normalized = {key: value / total for key, value in weights.items()}
    return {'dimensions': metrics, 'weights': normalized,
            'total': sum(metrics[key] * normalized[key] for key in metrics)}


def freshness(id, count, recent, purpose=None):
    if purpose == 'idle_breath':
        penalty = (BREATH_FRESHNESS['recent_last'] if recent and id == recent[-1]
                   else BREATH_FRESHNESS['recent_near'] if id in recent[-3:] else 1.0)
        return penalty / (1 + BREATH_FRESHNESS['count_factor'] * count)
    penalty = .5 if recent and id == recent[-1] else .85 if id in recent[-3:] else 1.0
    return penalty / (1 + count)


def choose_grouped(options, assets, usage, recent, rng, cost=None, *, target=None, llm_score=None, scoring=None,
                   prefer_stable=False, prefer_quiet=False):
    if not options:
        raise ValueError('没有合法视频候选')
    preferred_options = options
    if prefer_stable:
        # 明确动作/组/情绪的匹配度先于稳定偏好；不越过调用方的可达性和自循环检查。
        best_intent = max(llm_score(a) if llm_score else 1.0 for a in preferred_options)
        stable = [a for a in preferred_options if a.get('start') and a['start'] == a.get('end')
                  and (llm_score(a) if llm_score else 1.0) == best_intent]
        if stable:
            preferred_options = stable
    if prefer_quiet:
        quiet = [a for a in preferred_options if a.get('has_original_audio') is False
                 and a.get('original_audio_source') in ('manual', 'no_track')]
        if quiet:
            preferred_options = quiet
    preferred_ids = {a['id'] for a in preferred_options}
    weights = scoring or DEFAULT_WEIGHTS
    counts = Counter(usage) if usage else Counter(recent)
    identities = {a['id']: group_key(a) for a in assets}
    group_counts = Counter()
    for id, count in counts.items():
        group_counts[identities.get(id, id)] += count
    recent_groups = [identities.get(id, id) for id in recent]
    groups = {}
    for asset in options:
        groups.setdefault(group_key(asset), []).append(asset)
    # 后续增加维度时，在此提供同为0～1的指标并扩展配置校验/UI；所有指标进入同一加权入口。
    group_scores = {}
    for id, values in groups.items():
        purpose = next((a.get('purpose') for a in values if a.get('purpose')), None)
        metrics = {'llm': max(llm_score(a) if llm_score else 1.0 for a in values),
                   'freshness': freshness(id, group_counts[id], recent_groups, purpose),
                   'duration': max(duration_fit(a, target) for a in values)}
        group_scores[id] = weighted_scores(metrics, weights['group'])
    eligible_groups = [id for id in groups if any(a['id'] in preferred_ids for a in groups[id])]
    best = max(group_scores[id]['total'] for id in eligible_groups)
    group_ids = sorted(id for id in eligible_groups if abs(group_scores[id]['total'] - best) < 1e-9)
    if cost and len(group_ids) > 1:
        costs = {id: min(cost(a) for a in groups[id]) for id in group_ids}
        best_cost = min(costs.values())
        group_ids = [id for id in group_ids if costs[id] == best_cost]
    selected_group = rng.choice(group_ids)
    video_scores = {}
    for asset in groups[selected_group]:
        metrics = {'llm': llm_score(asset) if llm_score else 1.0,
                   'freshness': freshness(asset['id'], counts[asset['id']], recent, asset.get('purpose')),
                   'duration': duration_fit(asset, target)}
        video_scores[asset['id']] = weighted_scores(metrics, weights['video'])
    eligible = [a for a in groups[selected_group] if a['id'] in preferred_ids]
    best = max(video_scores[a['id']]['total'] for a in eligible)
    candidates = sorted((a for a in eligible if abs(video_scores[a['id']]['total'] - best) < 1e-9),
                        key=lambda a: a['id'])
    if cost and len(candidates) > 1:
        best_cost = min(cost(a) for a in candidates)
        candidates = [a for a in candidates if cost(a) == best_cost]
    selected = rng.choice(candidates)
    return selected, {'candidates': [a['id'] for a in options], 'selected': selected['id'],
        'stable_candidates': [a['id'] for a in preferred_options] if prefer_stable else [],
        'group_candidates': sorted(groups), 'selected_group': selected_group,
        'group_scores': group_scores, 'video_scores': video_scores, 'target_duration': target,
        'group_usage': {id: group_counts[id] for id in sorted(groups)},
        'member_usage': {a['id']: counts[a['id']] for a in groups[selected_group]},
        'repeat_reason': '按配置综合评分选中已用组/指定动作/合法路径限制' if group_counts[selected_group] else None}
