"""全局核心提示词版本管理；默认模板仍由代码提供，任务接纳时冻结。"""
import json
from typing import Literal
from pydantic import Field
from sqlalchemy import select
from .schemas import Strict
from .database import Entity, dump
from .adapters import SYSTEM as LIVE_SYSTEM, PROMPT_VERSION, VOICE_INSTRUCTS, TTS_INSTRUCT_RULE, SOURCE_AUDIO_RULE, decision_messages
from .action_catalog import build_catalog

PromptId = Literal['live', 'planning']


class PromptEdit(Strict):
    version: int = Field(ge=0, strict=True)
    content: str = Field(min_length=1, max_length=40000)
    note: str = Field(default='', max_length=300)


class PromptPreview(Strict):
    avatar_id: str | None = None
    text: str = Field(default='你好，今天有什么有趣的事情？', min_length=1, max_length=1000)
    content: str | None = Field(default=None, min_length=1, max_length=40000)


def defaults(id):
    if id == 'live':
        return '直播回复与动作编排', LIVE_SYSTEM, PROMPT_VERSION
    if id == 'planning':
        from .planning import SYSTEM
        return '素材策划助手', SYSTEM, 'v0.5-planning-15-idle-breathing'
    raise ValueError('提示词模块不存在')


def current(db, id):
    name, content, base = defaults(id)
    row = db.get(Entity, 'prompt:' + id)
    active_content = row.data['content'] if row else content
    if id == 'planning':
        from .planning_prompt import (STABILITY_PROTOCOL, IDLE_BREATHING_PROTOCOL, EMOTION_PROTOCOL,
                                      VARIANT_PROTOCOL, PAGE_INDEX_PROTOCOL, SILENT_AUDIO_PROTOCOL,
                                      PROMPT_CONTEXT_PROTOCOL)
        for protocol in (STABILITY_PROTOCOL, IDLE_BREATHING_PROTOCOL, EMOTION_PROTOCOL, VARIANT_PROTOCOL,
                         PAGE_INDEX_PROTOCOL, SILENT_AUDIO_PROTOCOL, PROMPT_CONTEXT_PROTOCOL):
            if protocol.strip() not in active_content:
                active_content += '\n\n' + protocol
    return {'id': id, 'name': name, 'version': row.version if row else 0,
            'content': active_content, 'default_content': content,
            'prompt_version': f'{base}/r{row.version}' if row else base,
            'note': row.data.get('note', '') if row else '', 'updated': row.updated if row else None,
            'scope': '全局，所有数字人共用；保存仅影响后续接纳的任务'}


def save(service, id, value):
    if not value.content.strip():
        raise ValueError('提示词不能为空白')
    with service.lock, service.db.transaction() as db:
        old = current(db, id)
        if old['version'] != value.version:
            raise ValueError('提示词已被修改，请刷新后重新编辑')
        row = db.get(Entity, 'prompt:' + id)
        if row is None:
            service.db.add(db, 'prompt_revision', {'revision': 0, 'content': old['content'],
                           'note': '内置默认版本'}, 'saved', id, id='prompt-rev:' + id + ':0')
            row = service.db.add(db, 'system_prompt', {'content': value.content, 'note': value.note},
                                 'active', id='prompt:' + id)
        else:
            service.db.change(row, {'content': value.content, 'note': value.note})
        service.db.add(db, 'prompt_revision', {'revision': row.version, 'content': value.content,
                       'note': value.note}, 'saved', id, id=f'prompt-rev:{id}:{row.version}')
        service.db.event(db, 'prompt.updated', {'module': id, 'revision': row.version})
        return current(db, id)


def history(service, id):
    defaults(id)
    with service.db.transaction() as db:
        rows = db.scalars(select(Entity).where(Entity.kind == 'prompt_revision', Entity.parent == id)
                          .order_by(Entity.created.desc(), Entity.id.desc()).limit(50))
        return [dump(row) for row in rows]


def auxiliary():
    from model_workers.qwen import INSTRUCTIONS
    from .adapters import CHAIN_RULE
    return [
        {'name': '视频链调用协议', 'source': '仅有可用视频链时在直播运行时追加', 'content': CHAIN_RULE},
        {'name': '数字人人设', 'source': '数字人设置 → 人设介绍',
         'content': '按数字人保存；直播时追加到system，策划时放入用户上下文。请在数字人设置编辑。'},
        {'name': '正式语音指令拼接', 'source': '语音合成模块',
         'content': '保存的语气/风格 + 模型逐段tts_instruct；旧句段缺省时使用“用{当前句情绪}的语气说”。模型参考台词及视频组情绪/介绍生成语气，人物声音设置优先。MiMo文字设计音色还会附加音色描述。直播核心模板后追加以下辅助协议：\n\n' + TTS_INSTRUCT_RULE},
        {'name': '音色抽卡预设（8条）', 'source': '本地TTS音色抽卡', 'content': '\n'.join(VOICE_INSTRUCTS)},
        {'name': '本地Qwen封装情绪指令（5条）', 'source': '独立模型封装；不代表当前会话正在使用',
         'content': '\n'.join(f'{key}：{value}' for key, value in INSTRUCTIONS.items())},
        {'name': '视频生成提示词', 'source': '素材策划 → 每份剧本',
         'content': '这是策划输出，按剧本维护，已经可以在素材策划中查看、编辑、复制。'},
        {'name': '动态上下文', 'source': '每次请求运行时组装',
         'content': '视频目录、姿态说明、当前弹幕和历史对话作为数据传入；原声资料随视频传入，以下播放约束追加到直播请求：\n\n' + SOURCE_AUDIO_RULE}]


def preview(service, id, value):
    with service.db.transaction() as db:
        native_tools, request_body = [], None
        template = current(db, id)
        content = value.content if value.content is not None else template['content']
        if not content.strip():
            raise ValueError('提示词不能为空白')
        avatar = service.avatar(db, value.avatar_id)
        if id == 'live':
            active = service.active(db)
            memory = active.data.get('memory', []) if active and active.data.get('avatar_id') == avatar.id else []
            snapshot = {**avatar.data, 'actions': build_catalog(service.assets(db, avatar.id)),
                        **service.live_context(db, avatar),
                        'llm_system_prompt': content,
                        'llm_input_budget_bytes': service.config['models']['llm'].get('input_budget_bytes', 32000)}
            from .video_chains import listing
            snapshot['video_chains'] = [c for c in listing(service, db, avatar.id) if c['check']['ok'] and c['check']['speaking']]
            messages = decision_messages(value.text, snapshot, memory)
            explanation = '当前数字人身份、人设、场景服装外貌/背景、全部姿态文字和素材目录；同人物活动会话的近期记忆。与真实接纳任务共用资料组装，playing与正式调用一样为空；不传图片。'
        else:
            scene_id = service.scene_id(db, avatar.id)
            from .planning import Planning
            inventory = Planning(service).inventory(db, avatar.id, scene_id)
            scene = db.get(Entity, scene_id).data if scene_id else avatar.data.get('legacy_scene', {})
            poses = [{'id': p.id, 'name': p.data.get('name', ''), 'description': p.data.get('description', ''),
                      'has_reference': bool(p.data.get('reference'))} for p in service.db.list(db, 'pose')
                     if service.owner_id(db, p.data) == avatar.id and p.data.get('scene_id', '') == scene_id]
            context = {'persona': avatar.data.get('persona', ''), 'inventory': inventory,
                       'avatar': {'id': avatar.id, 'name': avatar.data.get('name', ''), 'persona': avatar.data.get('persona', '')},
                       'scene': {'id': scene_id, 'name': scene.get('name', '历史待整理'),
                                 'appearance': scene.get('appearance', ''), 'background': scene.get('background', '')},
                       'tools': {'generate_materials': {'output': 'cards', 'max': '按批次max_candidates'},
                                 'manage_materials': {'outputs': ['updates', 'deletes'],
                                     'scope': 'current conversation', 'version_required': True, 'max_total_actions': 10}},
                       'mode': 'discuss', 'text': value.text, 'poses': poses, 'history': [], 'cards': [],
                       'target_card': None, 'brief': None}
            messages = [{'role': 'system', 'content': content},
                        {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}]
            explanation = '策划示例：当前人设、场景与全部姿态文字说明；不发送图片。未选择批次，brief、历史与卡片为空。实际完整上下文及返修记录请查看请求快照。'
            if service.config['models']['llm'].get('planning_tools_enabled', True):
                from .planning_tools import POLICY, PlanningReader, turn_request
                context['reference_catalog'] = PlanningReader.catalog_for(Planning(service), db, avatar.id, scene_id)
                messages = [{'role': 'system', 'content': content+'\n\n'+POLICY},
                            {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)},
                            {'role': 'system', 'content': ''}]
                llm = db.get(Entity, 'llm')
                request_body, _ = turn_request(messages, context, llm.data.get('model', '') if llm else '',
                    service.config['models']['llm'].get('input_budget_bytes', 32000),
                    {'rounds': 0, 'calls': 0}, service.config['models']['llm'].get('planning_timeout_seconds', 120), 65536)
                native_tools = request_body.get('tools', [])
                explanation += '已按正式封包附加只读工具协议、可读目录与首轮状态；仍是无批次示例，不发起工具或模型请求。'

        size = len(json.dumps(request_body or messages, ensure_ascii=False).encode('utf-8')) + 4096
        budget = service.config['models']['llm'].get('input_budget_bytes', 32000)
        return {'messages': messages, 'native_tools': native_tools, 'bytes_with_reserve': size, 'budget_bytes': budget,
                'over_budget': size > budget, 'explanation': explanation,
                'prompt_version': template['prompt_version'], 'draft': value.content is not None,
                'persona': avatar.data.get('persona', ''), 'avatar_name': avatar.data.get('name', ''),
                'voice_params': {k: v for k, v in avatar.data.get('voice_params', {}).items() if k in ('description', 'instruct')},
                'notice': '仅本地拼接，不调用模型；草稿未保存不会生效。'}


def traces(service, record_id=None):
    with service.db.transaction() as db:
        if record_id:
            row = db.get(Entity, record_id)
            if not row or row.kind not in ('task', 'planning_job') or not row.data.get('prompt_messages'):
                raise ValueError('请求快照不存在；旧记录没有保存完整提示词')
            return {'id': row.id, 'messages': row.data['prompt_messages'],
                    'validation_attempts': row.data.get('validation_attempts', []),
                    'check_attempts': row.data.get('attempts', []), 'tool_turns': row.data.get('tool_turns', []),
                    'prompt_version': row.data.get('prompt_version'), 'simulation': row.data.get('prompt_simulation', False),
                    'notice': '接纳时冻结的文字上下文；返修记录保留逐次结果与错误。不向模型发送图片。不代表供应商已收到或调用成功。'}
        rows = db.scalars(select(Entity).where(Entity.kind.in_(['task', 'planning_job']))
                          .order_by(Entity.created.desc()).limit(100))
        return [{'id': row.id, 'module': 'live' if row.kind == 'task' else 'planning',
                 'created': row.created, 'status': row.status, 'prompt_version': row.data.get('prompt_version'),
                 'simulation': row.data.get('prompt_simulation', False)} for row in rows if row.data.get('prompt_messages')]
