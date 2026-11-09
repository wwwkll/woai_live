"""声音需求转音频提示词：读取音频工作流系统提示词，调用平台语言模型生成 JSON。"""
import copy
import json

from ..database import Entity
from ..llm_services import LLMError
from . import sound as sound_plan
from .audio_workflow import extract_system_prompt, load_audio_workflow
from .service import DramaError, now_iso

GENERATABLE = ('配乐', '环境底声', '后配音效')
SFX_CATEGORIES = ('环境底声', '后配音效')


class SoundPromptService:
    def __init__(self, service, llm_services):
        self.service = service
        self.llm = llm_services
        self.sound = sound_plan.SoundService(service)

    def _workflow(self, db):
        rows = [row for row in self.service.db.list(db, 'drama_audio_workflow')
                if row.status != 'deleted']
        if not rows:
            raise DramaError('AUDIO_WORKFLOW_MISSING',
                             '没有启用的音频工作流，请先在资源生成类型里登记纯音乐工作流', 409)
        row = rows[0]
        meta = row.data.get('workflow') or {}
        workflow, digest = load_audio_workflow(meta, self.service.store)
        return row, workflow, digest

    def generate(self, db, episode_id, clip_id):
        plan = self.sound.get_plan(db, episode_id)
        clip = next((item for item in plan.get('clips') or []
                     if item.get('id') == clip_id), None)
        if clip is None:
            raise DramaError('NOT_FOUND', '声音片段不存在', 404)
        category = clip.get('category') or ''
        if category not in GENERATABLE:
            raise DramaError('SOUND_CATEGORY_UNSUPPORTED',
                             '该声音类别不走当前音频工作流；后配对白、旁白请用独立配音流程',
                             field='category', allowed_values=list(GENERATABLE))
        workflow_row, workflow, digest = self._workflow(db)
        system = self._system_prompt(workflow, category)
        user = self._user_prompt(plan, clip)
        if self.llm is None:
            raise DramaError('SOUND_PROMPT_MODEL_MISSING', '语言模型服务未初始化', 409)
        resolved = self.llm.resolve(db, 'sound_prompt') or self.llm.resolve(db, 'review')
        if resolved is None:
            raise DramaError('SOUND_PROMPT_MODEL_MISSING',
                             '请先在语言模型场景中绑定“声音提示词”或“审核”模型', 409)
        client = self.llm.client_for(resolved)
        try:
            result = client.chat(system, user, temperature=0.7, response_format=True)
        except LLMError as exc:
            raise DramaError('SOUND_PROMPT_FAILED', '声音提示词生成失败：' + exc.message,
                             exc.status) from None
        payload = self._parse_json(result.get('content') or '')
        prompt = str(payload.get('stable_audio_prompt') or '').strip()
        if not prompt:
            prompt = str(result.get('content') or '').strip()
            payload = {'stable_audio_prompt': prompt}
        seconds = max(1.0, min(float(clip.get('target_duration_ms') or 0) / 1000, 150.0))
        if 'Length:' not in prompt:
            prompt = prompt.rstrip() + ' Length: %g seconds.' % seconds
        if category == '配乐' and 'BPM:' not in prompt:
            bpm = str(payload.get('bpm') or '').strip()
            if bpm:
                prompt = prompt.replace('Length:', 'BPM: %s. Length:' % bpm, 1)
        payload['stable_audio_prompt'] = prompt
        row = db.get(Entity, sound_plan.plan_id(episode_id))
        if row is None:
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        data = copy.deepcopy(row.data)
        target = next((item for item in data.get('clips') or []
                       if item.get('id') == clip_id), None)
        if target is None:
            raise DramaError('NOT_FOUND', '声音片段不存在', 404)
        target['audio_prompt'] = prompt
        target['audio_prompt_json'] = payload
        target['audio_prompt_at'] = now_iso()
        target['audio_prompt_model'] = resolved.get('model')
        target['audio_prompt_workflow'] = digest
        target['generation_status'] = 'planned'
        target['generation_error'] = ''
        self.service.db.change(row, data, 'active')
        return {'clip': target, 'workflow_id': workflow_row.id,
                'workflow_checksum': digest, 'model': resolved.get('model')}

    @staticmethod
    def _system_prompt(workflow, category):
        base = extract_system_prompt(workflow)
        if category not in SFX_CATEGORIES:
            return base
        return (
            'The following workflow instruction is written for instrumental music. '
            'For this request, generate a sound-effect or ambience prompt instead of music. '
            'Do not add melody, instruments, BPM, key, or musical structure. '
            'The stable_audio_prompt must start with "TrackType: SoundEffect, VocalType: None." '
            'and describe the sound sources, perspective, distance, space, texture, intensity, '
            'and how the sound evolves across the requested duration. '
            'Return the same strict JSON object with the six keys; ace_caption and ace_lyrics '
            'may describe the same sound scene without music.\n\n' + base
        )

    @staticmethod
    def _user_prompt(plan, clip):
        start = float(clip.get('start_ms') or 0) / 1000
        end = float(clip.get('end_ms') or 0) / 1000
        duration = max(0.1, float(clip.get('target_duration_ms') or 0) / 1000)
        return (
            'USER_MUSIC_IDEA:\n'
            '声音类别：%s\n名称：%s\n用途：%s\n剧情作用：%s\n'
            '时间位置：%.2f—%.2f 秒\n目标时长：%.2f 秒\n原始需求：%s\n\n'
            '请严格按系统提示词输出 JSON；stable_audio_prompt 必须完整描述整段声音，'
            '并以 "BPM: X. Length: Y seconds." 结束（音效可省略 BPM，但必须写 Length）。'
            % (clip.get('category') or '', clip.get('name') or '',
               clip.get('purpose') or '', clip.get('story_function') or '',
               start, end, duration, clip.get('prompt') or '')
        )

    @staticmethod
    def _parse_json(content):
        text = content.strip()
        if text.startswith('```'):
            text = text.strip('`')
            if text.lower().startswith('json'):
                text = text[4:]
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            return {}
        try:
            value = json.loads(text[start:end + 1])
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}
