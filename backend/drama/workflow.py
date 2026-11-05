"""短剧工作流编译：把 v4 H3 画布转成 ComfyUI API 图并注入提示词与参考。

只负责短剧业务字段（提示词、时长、参考图/声音、分块和缩放），不修改节点图结构。
ComfyUI 本身仍由用户管理；平台只提交已经核对过的画布。
"""
import copy
import hashlib
import json
import re
import secrets
from pathlib import Path

from ..comfy_workflow import compile_workflow
from .service import SLOT_PATTERN, normalize_slot


class WorkflowError(ValueError):
    """工作流缺失、结构变化或参数不合法。"""


# 引用槽位键；ref_image_size 这类同前缀的控件参数不是槽位，不能一并清空。
SLOT_KEY = re.compile(r'^ref_(image|audio|video)_\d+$')
# 一采像素档位按业务需求固定 0.4 百万像素；画布里更高的档位不生效，避免二采放大时爆显存。
FIRST_PASS_MEGAPIXELS = 0.4
# 一采保存视频/音频 latent，二采从这两份 latent 还原后再放大精修。
LATENT_VIDEO_NODE = '276'
LATENT_AUDIO_NODE = '277'
LATENT_CONCAT_NODE = '278'
DECODE_NODE = '127'
UPSCALE_NODE = '244'
PASS1_OUTPUT = '12'
PASS2_OUTPUT = '207'


def chunk_count(duration):
    """按用户确认的分块规则返回二采块数。"""
    duration = int(duration)
    if duration <= 5:
        return 1
    if duration <= 7:
        return 2
    if duration <= 10:
        return 3
    raise WorkflowError('单段时长不能超过10秒')


def profile_for(segment, profiles):
    """选出分镜段使用的工作流档案；未单独绑定时使用唯一的启用档案。"""
    profile_id = ((segment.data or {}).get('workflow_profile_id') or '').strip()
    active = [row for row in profiles if row.status != 'deleted']
    if profile_id:
        for row in active:
            if row.id == profile_id:
                return row
        raise WorkflowError('分镜段绑定的工作流档案不存在或已删除')
    return active[0] if len(active) == 1 else None


def load_workflow(segment, store, source_root='', profile=None):
    """读取分镜段或工作流档案登记的工作流 JSON；优先对象存储，其次导入源目录。"""
    meta = (segment.data or {}).get('workflow') or {}
    if not meta and profile is not None:
        # 本机当前只维护一套一采二采画布：分镜段未逐段登记时使用档案里的模板。
        meta = (profile.data or {}).get('workflow') or {}
    key = meta.get('media_key')
    if key:
        try:
            raw = store.path(key).read_bytes()
        except Exception as exc:
            raise WorkflowError('工作流对象不可读：' + str(exc)) from None
    else:
        source = meta.get('source_path') or ''
        if not source:
            raise WorkflowError('分镜段和工作流档案都没有登记可读的工作流 JSON')
        path = Path(source) if Path(source).is_absolute() else Path(source_root) / source
        if not path.is_file():
            raise WorkflowError('分镜段和工作流档案都没有登记可读的工作流 JSON')
        raw = path.read_bytes()
    try:
        workflow = json.loads(raw.decode('utf-8-sig'))
    except ValueError:
        raise WorkflowError('工作流不是合法 JSON') from None
    return workflow, hashlib.sha256(raw).hexdigest()


def compile_template(workflow, client):
    """短剧画布不需要武打 LoRA 组，其余节点仍按直播同一套结构检查。"""
    info = client.request('GET', '/object_info')
    try:
        return compile_workflow(workflow, info, require_combat=False)
    except ValueError as exc:
        raise WorkflowError(str(exc)) from None


def reference_inputs(prompt, assets):
    """把提示词槽位整理成 ComfyUI 的 ref_image_N/ref_audio_N 输入。"""
    slots = (prompt.data or {}).get('slots') or {}
    chosen = {}
    for raw_slot, asset_id in slots.items():
        slot = normalize_slot(raw_slot)
        if not SLOT_PATTERN.fullmatch(slot):
            continue
        if slot not in chosen or str(raw_slot).strip() == slot:
            chosen[slot] = asset_id
    result, used = [], set()
    for slot, asset_id in chosen.items():
        asset = assets.get(asset_id)
        if asset is None:
            raise WorkflowError('提示词引用的素材不存在：' + str(asset_id))
        input_name = (asset.data or {}).get('input_name') or ''
        if not input_name:
            raise WorkflowError('素材没有登记 ComfyUI 输入文件名：' + (asset.data or {}).get('name', asset_id))
        key = (slot, input_name)
        if key in used:
            continue
        used.add(key)
        result.append({'slot': slot, 'asset_id': asset_id, 'input_name': input_name,
                       'name': (asset.data or {}).get('name', '')})
    return result


def apply_stage(graph, stage, output_prefix, latents=None):
    """按阶段裁剪执行图。

    一采只出一采成片，并额外保存视频/音频 latent 供二采使用；
    二采从这两份 latent 还原，只出二采成片，不重新跑一采采样。
    """
    if stage == 'pass1':
        graph.pop(PASS2_OUTPUT, None)
        for node_id, slot, name in ((LATENT_VIDEO_NODE, 2, 'video'),
                                    (LATENT_AUDIO_NODE, 3, 'audio')):
            graph[node_id] = {'class_type': 'SaveLatent', 'inputs': {
                'samples': [DECODE_NODE, slot],
                'filename_prefix': output_prefix + '/latent_' + name}}
        return graph
    if stage == 'pass2':
        latents = latents or {}
        if not latents.get('video') or not latents.get('audio'):
            raise WorkflowError('二采缺少一采保存的 latent，请重新生成一采')
        graph.pop(PASS1_OUTPUT, None)
        for node_id, name in ((LATENT_VIDEO_NODE, 'video'), (LATENT_AUDIO_NODE, 'audio')):
            graph[node_id] = {'class_type': 'LoadLatent', 'inputs': {'latent': latents[name]}}
        graph[LATENT_CONCAT_NODE] = {'class_type': 'LTXVConcatAVLatent', 'inputs': {
            'video_latent': [LATENT_VIDEO_NODE, 0],
            'audio_latent': [LATENT_AUDIO_NODE, 0]}}
        upscaler = graph.get(UPSCALE_NODE)
        if not upscaler:
            raise WorkflowError('工作流缺少二采放大节点')
        upscaler['inputs']['av_latent'] = [LATENT_CONCAT_NODE, 0]
        return graph
    return graph


def render(template, prompt_text, duration, refs, output_prefix, megapixels=None,
           n_tiles=None, scale=None, stage='full', latents=None):
    """生成 API 图；refine_seams 始终保留，不做关闭尝试。"""
    duration = int(duration)
    if not 1 <= duration <= 10:
        raise WorkflowError('单段时长必须在1～10秒')
    if not prompt_text.strip():
        raise WorkflowError('提示词为空')
    graph = copy.deepcopy(template['graph'])
    node = graph.get(template['input_node'])
    if not node:
        raise WorkflowError('工作流缺少集成输入节点')
    entry = node['inputs']
    if not entry.get('aspect'):
        raise WorkflowError('工作流缺少画幅参数')
    entry.update({
        'prompt': prompt_text,
        'duration_seconds': duration,
        'main_mode': 'all_reference',
        'gh_state_json': '',
        'first_frame': '',
        'last_frame': '',
        'hybrid_audio': '',
    })
    for key in list(entry):
        # 只清空引用槽位本身；ref_image_size 这类控件参数必须保留，否则 ComfyUI 会拒绝整张图。
        if SLOT_KEY.fullmatch(key):
            entry[key] = ''
    for ref in refs:
        if ref['slot'] not in entry:
            raise WorkflowError('工作流没有参考槽位：' + ref['slot'])
        entry[ref['slot']] = ref['input_name']
    if megapixels is not None:
        entry['megapixels'] = float(megapixels)
    if n_tiles is not None:
        for value in graph.values():
            if value['class_type'] == 'GoohaiMinimaxH3TiledSampler':
                # 分块开关必须显式打开；画布里默认关闭时，只改块数等于整幅申请显存，会直接 OOM。
                value['inputs']['enable_tiling'] = True
                value['inputs']['n_tiles'] = int(n_tiles)
                value['inputs']['refine_seams'] = True
    if scale is not None:
        for value in graph.values():
            if value['class_type'] == 'GoohaiMinimaxH3LatentUpscalerGH':
                value['inputs']['mode.scale'] = float(scale)
    for node_id in ('12', '207'):
        if node_id in graph:
            graph[node_id]['inputs']['filename_prefix'] = output_prefix + (
                '/一采' if node_id == '12' else '/二采')
    for value in graph.values():
        if value['class_type'] == 'RandomNoise':
            value['inputs']['noise_seed'] = secrets.randbits(64)
    return apply_stage(graph, stage, output_prefix, latents)


def validate(template, prompt_text, duration, refs):
    """提交前静态检查；失败不写队列。"""
    if int(duration) != duration or not 1 <= duration <= 10:
        raise WorkflowError('时长必须是1～10秒整数')
    if not prompt_text.strip():
        raise WorkflowError('提示词为空')
    node = template['graph'].get(template['input_node'], {})
    inputs = node.get('inputs', {})
    for ref in refs:
        if ref['slot'] not in inputs:
            raise WorkflowError('工作流没有参考槽位：' + ref['slot'])
    for value in template['graph'].values():
        if value['class_type'] == 'GoohaiMinimaxH3TiledSampler' and value['inputs'].get('refine_seams') is False:
            raise WorkflowError('工作流关闭了 refine_seams，拒绝提交')
    return True
