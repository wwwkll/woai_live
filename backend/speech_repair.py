"""实际TTS超长的有界语义返修；一条任务共享额度，视频链固定选片。"""
import copy
import time

from .adapters import decision_messages, validate_decision, ContextBudgetError


class SpeechRepairError(ValueError):
    """时长返修无法完成；不能误报为默认素材库故障。"""


class SpeechDurationRepair:
    limit = 2

    def __init__(self, model, text, snapshot, memory, segments, cancelled=lambda: False,
                 audit=lambda *args: None, total_seconds=120):
        self.model, self.text = model, text
        self.snapshot, self.memory = copy.deepcopy(snapshot), copy.deepcopy(memory)
        self.segments = copy.deepcopy(segments)
        self.cancelled, self.audit = cancelled, audit
        self.total_seconds, self.deadline, self.attempts = total_seconds, None, 0
        self.pending = {}

    def check(self):
        if self.cancelled():
            raise InterruptedError('语音时长返修已取消')
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise SpeechRepairError('语音超长返修超过准备总期限')

    def __call__(self, segment, error, assets):
        self.check()
        if segment['id'] in self.pending:
            self.audit('rejected', {'segment_id': segment['id'], 'attempt': self.pending[segment['id']],
                                   'actual_audio_seconds': error.audio_seconds, 'error': str(error)})
        if self.attempts >= self.limit:
            self.audit('failed', {'segment_id': segment['id'], 'attempt': self.attempts,
                                 'error': str(error), 'actual_audio_seconds': error.audio_seconds})
            raise SpeechRepairError(f'语音超长，{self.limit}次调整后仍无法匹配视频容量')
        if self.deadline is None:
            self.deadline = time.monotonic() + self.total_seconds
        self.attempts += 1
        chain = bool(segment['action'].get('chain_id'))
        by_id = {a['id']: a for a in assets}
        selected = [{'asset_id': p['asset_id'], 'group_id': p.get('group_id'),
                     'chain_node': p.get('chain_node'), 'mode': p['mode'],
                     'video_seconds': by_id[p['asset_id']]['duration']}
                    for p in error.reference_plan['segments']]
        feedback = {'reason': '实际生成语音超过所选视频路径的可说话容量',
            'mode': 'video_chain' if chain else 'video_group', 'attempt': self.attempts,
            'attempt_limit': self.limit, 'original_question': self.text,
            'segment_id': segment['id'], 'current_segment': copy.deepcopy(segment),
            'reply_segments': copy.deepcopy(self.segments), 'selected_videos': selected,
            'video_total_seconds': sum(p['video_seconds'] for p in selected),
            'audio_seconds': error.audio_seconds, 'capacity_seconds': error.capacity_seconds,
            'target_seconds': round(error.capacity_seconds * .9, 6),
            'allowed_changes': ['text'] if chain else ['text', 'action'],
            'locked_chain_id': segment['action'].get('chain_id')}
        snapshot = copy.deepcopy(self.snapshot)
        snapshot['speech_duration_feedback'] = feedback
        # 本次只改当前未发布句段；原正文、原问题与完整动作目录按既有预算保留。
        try:
            messages = decision_messages(self.text, snapshot, self.memory,
                                         enforce_budget=not snapshot.get('speech_repair_simulation', False))
        except ContextBudgetError as exc:
            self.audit('failed', {'segment_id': segment['id'], 'attempt': self.attempts,
                                 'error': '语音超长返修上下文超过输入预算，未截断目录或调用模型'})
            raise SpeechRepairError('语音超长返修上下文超过输入预算，未截断目录或调用模型') from exc
        record = {'segment_id': segment['id'], 'attempt': self.attempts,
                  'feedback': feedback, 'prompt_messages': messages}
        self.pending[segment['id']] = self.attempts
        self.audit('started', record)
        started = time.monotonic()
        try:
            self.check()
            model = copy.copy(self.model)
            if hasattr(model, 'request_timeout'):
                model.request_timeout = max(.01, min(model.request_timeout, self.deadline - time.monotonic()))
            result = model.decide(self.text, snapshot, self.memory)
            self.check()
            result = validate_decision(result,
                snapshot.get('actions', []) if snapshot.get('action_catalog_version') == 2 else None,
                chains=snapshot.get('video_chains', []))
            if result['decision'] != 'reply' or len(result['segments']) != 1:
                raise SpeechRepairError('时长返修必须只返回目标句段')
            revised = copy.deepcopy(result['segments'][0])
            for key in ('before', 'tts_instruct'):
                if key not in revised and key in segment:
                    revised[key] = copy.deepcopy(segment[key])
            if (revised['id'] != segment['id'] or revised['emotion'] != segment['emotion']
                    or revised.get('before', []) != segment.get('before', [])
                    or revised.get('tts_instruct') != segment.get('tts_instruct')):
                raise SpeechRepairError('时长返修改变了段号、情绪、语气或前置动作')
            if chain and revised['action'] != segment['action']:
                raise SpeechRepairError('视频链时长返修禁止换链或改选视频')
            if not chain:
                action = revised['action']
                if len(action) != 1 or not set(action) <= {'group_id', 'category'}:
                    raise SpeechRepairError('视频组时长返修只能选择组或分类')
                matches = [g for g in snapshot.get('actions', []) if
                    (g['id'] == action['group_id'] if 'group_id' in action else g['category'] == action['category'])]
                if snapshot.get('action_catalog_version') == 2 and not any(g.get('reply_selectable') for g in matches):
                    raise SpeechRepairError('时长返修选择的组或分类不可用于回复')
            quoted = '弹幕说：' + self.text
            if quoted in segment['text'] and quoted not in revised['text']:
                raise SpeechRepairError('时长返修不能缩写或删除正在朗读的弹幕原文')
            if revised['text'] == segment['text'] and revised['action'] == segment['action']:
                raise SpeechRepairError('时长返修未调整台词或选组，不能盲目重合成相同语音')
            all_segments = [revised if s['id'] == segment['id'] else s for s in self.segments]
            validate_decision({'decision': 'reply', 'segments': all_segments},
                snapshot.get('actions', []) if snapshot.get('action_catalog_version') == 2 else None,
                chains=snapshot.get('video_chains', []))
            self.audit('proposed', {**record, 'result_segment': revised,
                                   'duration_ms': round((time.monotonic() - started) * 1000, 3)})
            self.segments = copy.deepcopy(all_segments)
            return revised
        except Exception as exc:
            self.audit('failed', {'segment_id': segment['id'], 'attempt': self.attempts,
                                 'error': '时长返修取消、超时或模型结果不可用',
                                 'error_type': type(exc).__name__})
            if isinstance(exc, (InterruptedError, SpeechRepairError)):
                raise
            raise SpeechRepairError('语音超长返修的模型请求或结果不可用；未自动重发') from exc

    def accepted(self, segment, samples, plan):
        attempt = self.pending.get(segment['id'])
        if attempt is not None:
            self.check()
            self.pending.pop(segment['id'])
            self.audit('completed', {'segment_id': segment['id'], 'attempt': attempt,
                'result_segment': copy.deepcopy(segment), 'actual_audio_seconds': samples / 48000,
                'selected_asset_ids': [p['asset_id'] for p in plan['segments']]})
