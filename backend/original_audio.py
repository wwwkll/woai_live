"""原声元数据、提示词推断及唯一播放端的样本时钟冷却规则。"""
import re

import numpy as np

FIELDS = ('has_original_audio', 'original_audio_types', 'original_audio_description', 'original_audio_source')
COOLDOWN_SAMPLES = 30 * 48000
AUDIO_LAYOUT = 'tts-source-stereo-v1'


def metadata(data):
    return {'has_original_audio': data.get('has_original_audio'),
            'original_audio_types': data.get('original_audio_types', []),
            'original_audio_description': data.get('original_audio_description', ''),
            'original_audio_source': data.get('original_audio_source', 'unknown')}


def infer_prompt(prompt):
    """只推断生成意图；否定描述不算存在，推断永远不自动成为试听确认。"""
    match = re.search(r'overall_soundscape\s*:\s*(.*?)(?:non_diegetic_music\s*:|$)', prompt, re.I | re.S)
    if not match:
        return metadata({})
    raw = match.group(1).strip()
    positive = re.sub(r'\b(?:no|without|avoid|never)\b[^.;\n]*(?:[.;\n]|$)', ' ', raw, flags=re.I)
    kinds = []
    for kind, pattern in (
        ('person', r'\b(?:breath\w*|sigh\w*|pant\w*|hum\w*|laugh\w*|chuckl\w*|gasp\w*|vocal\w*|throat\w*)\b'),
        ('environment', r'\b(?:room tone|ambient|ambience|wind|rain|birds?|environment\w*|clothing|rustl\w*|footsteps?|contact|friction)\b'),
        ('effect', r'\b(?:sound effects?|whoosh\w*|chime\w*|ding|electronic beep\w*|explosion\w*)\b')):
        if re.search(pattern, positive, re.I):
            kinds.append(kind)
    absent = bool(re.search(r'\b(?:no (?:audio|sound)|silent audio|complete silence)\b', raw, re.I)) and not kinds
    labels = {'person': '人物发声', 'environment': '环境/动作音', 'effect': '特效音'}
    return {'has_original_audio': True if kinds else False if absent else None,
            'original_audio_types': kinds,
            'original_audio_description': ('提示词预期：' + '、'.join(labels[k] for k in kinds)
                                           if kinds else '提示词未提供可确认的原声类型')[:500],
            'original_audio_source': 'prompt', 'original_audio_evidence': raw[:1000]}


def infer_script(script):
    if script.get('has_original_audio') is not None:
        return {**metadata(script), 'original_audio_source': 'prompt'}
    return infer_prompt(script.get('prompt', ''))


def permission(asset, overlaps_tts):
    info = metadata(asset)
    if info['has_original_audio'] is not True:
        return False, '无原声或未确认'
    if info['original_audio_source'] != 'manual':
        return False, '声音仅为推断，尚未确认'
    if asset.get('purpose') in ('idle', 'idle_breath', 'transition'):
        return False, '待机/待机呼吸/衔接默认关闭原声'
    kinds = set(info['original_audio_types'])
    if not kinds or 'other' in kinds:
        return False, '声音类型未明确'
    if overlaps_tts and 'person' in kinds:
        return False, '人物原声与TTS互斥'
    return True, '允许播放，仍须检查30秒冷却'


class OriginalAudioGate:
    """设备全局样本时钟；预加载不更新状态，仅已消费的非零原声更新冷却。"""
    def __init__(self):
        self.last_end = None
        self.pending = []

    def observe(self, consumed):
        for begin, end in self.pending:
            if consumed > begin:
                heard_end = min(consumed, end)
                self.last_end = max(self.last_end or 0, heard_end)

    def mix(self, stereo, regions, base, consumed, submitted=None):
        # 已写入设备的旧尾部无法撤回；换片时也要计入即将听见的尾部。
        self.observe(max(consumed, submitted if submitted is not None else consumed))
        self.pending = []
        channels = np.frombuffer(stereo, dtype='<i2').reshape(-1, 2)
        output = channels[:, 0].astype(np.int32)
        last_end = self.last_end
        decisions = []
        for region in regions:
            begin, end = int(region['start']), int(region['end'])
            if begin < 0 or end <= begin or end > len(channels):
                raise ValueError('原声音频区间非法')
            # 整段零原声不占冷却；段内实际可听部分以非零采样界定，避免预留静音尾部。
            audible = np.flatnonzero(channels[begin:end, 1])
            allowed = bool(audible.size)
            first = begin + int(audible[0]) if allowed else begin
            tail = begin + int(audible[-1]) + 1 if allowed else end
            if allowed and last_end is not None and base + first < last_end + COOLDOWN_SAMPLES:
                allowed = False
            decisions.append({**region, 'played_original_audio': allowed,
                              'reason': '允许原声' if allowed else '冷却中或原声为空'})
            if allowed:
                output[begin:end] += channels[begin:end, 1].astype(np.int32)
                self.pending.append((base + first, base + tail))
                last_end = base + tail
        return np.clip(output, -32768, 32767).astype('<i2').tobytes(), decisions
