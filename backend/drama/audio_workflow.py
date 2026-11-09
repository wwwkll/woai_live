"""纯音乐/声音工作流编译：读取系统提示词、注入音频提示词与时长、生成 API 图。"""
import copy
import hashlib
import json

from .image_workflow import ImageWorkflowError, compile_image, load_workflow, randomize_seeds

AUDIO_OUTPUT_TYPES = ('SaveAudioAdvanced',)
AUDIO_MAX_SECONDS = 150.0


def load_audio_workflow(meta, store, source_root=''):
    """读取音频画布 JSON，返回工作流和校验和。"""
    return load_workflow(meta, store, source_root)


def _node_text(node, index=0):
    """读取节点的单个文本控件；兼容命名控件和只有 widgets_values 的画布。"""
    named = node.get('widgets_values_named') or {}
    if named:
        for key in ('value', 'text'):
            if key in named:
                return str(named[key] or '')
    values = node.get('widgets_values')
    if isinstance(values, list) and index < len(values) and isinstance(values[index], str):
        return values[index]
    return ''


def _prompt_from_json(value):
    """部分画布把多个类别的系统提示词塞进一个 JSON 字符串。"""
    try:
        payload = json.loads(value)
    except ValueError:
        return ''
    if not isinstance(payload, dict):
        return ''
    for key in ('Music', 'music', 'stable_audio_prompt', 'SFX'):
        if isinstance(payload.get(key), str) and payload[key].strip():
            return payload[key].strip()
    return ''


def extract_system_prompt(workflow):
    """从画布中读取外部 LLM 提示词原文，供平台内部转换层使用。"""
    nodes = workflow.get('nodes') or []
    for node in nodes:
        if node.get('type') != 'PrimitiveStringMultiline':
            continue
        title = (node.get('title') or '') + ' ' + (node.get('name') or '')
        value = _node_text(node)
        if ('系统提示词' in title or 'music' in title.lower()
                or '音乐规划' in title) and value.strip():
            return value
    texts = []
    for node in nodes:
        named = node.get('widgets_values_named') or {}
        values = list(named.values()) if named else (node.get('widgets_values') or [])
        for value in values:
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())
    for value in texts:
        if 'stable_audio_prompt' in value or 'TrackType:' in value:
            return value
    for value in texts:
        if value.startswith('{'):
            prompt = _prompt_from_json(value)
            if prompt:
                return prompt
    return max((value for value in texts if len(value) >= 100), key=len, default='').strip()


def _set_widget(node, name, value, index=None):
    named = node.setdefault('widgets_values_named', {})
    named[name] = value
    values = node.get('widgets_values')
    if isinstance(values, list) and index is not None and index < len(values):
        values[index] = value


def _unlink_input(workflow, node, name):
    """断开指定输入，让编译时使用控件值而不是外部 JSON 提取支路。"""
    for item in node.get('inputs') or []:
        if item.get('name') != name:
            continue
        link_id = item.get('link')
        item['link'] = None
        if link_id is not None:
            workflow['links'] = [link for link in workflow.get('links') or []
                                 if str(link[0]) != str(link_id)]
        return


def inject_audio(workflow, prompt_text, duration_seconds, negative_prompt='',
                 filename_prefix='audio/woai'):
    """在音频画布上注入最终提示词、目标时长和输出前缀。"""
    workflow = copy.deepcopy(workflow)
    positive = negative = size_node = None
    output_node = _choose_output(workflow)
    candidates = []
    for node in workflow.get('nodes') or []:
        kind = node.get('type')
        if kind == 'CLIPTextEncode':
            text = _node_text(node)
            if text.startswith('TrackType:') or 'Music' in text:
                positive = node
            else:
                candidates.append(node)
            if negative is None and not text.startswith('TrackType:'):
                negative = node
        elif kind == 'EmptyLatentAudio':
            size_node = node
    if positive is None:
        # 没有带类别标记的画布：优先选文本输入未连线的节点，直接覆盖其提示词。
        positive = next((node for node in candidates
                         if not any(item.get('name') == 'text' and item.get('link') is not None
                                    for item in node.get('inputs') or [])), None)
    if positive is None:
        raise ImageWorkflowError('音频工作流缺少可直接注入的提示词节点')
    if negative is positive:
        negative = None
    _unlink_input(workflow, positive, 'text')
    _set_widget(positive, 'text', prompt_text.strip(), 0)
    if negative is not None:
        _unlink_input(workflow, negative, 'text')
        _set_widget(negative, 'text', negative_prompt.strip(), 0)
    if size_node is None:
        raise ImageWorkflowError('音频工作流缺少时长节点')
    seconds = max(1.0, min(float(duration_seconds or 60), AUDIO_MAX_SECONDS))
    # 画布常把时长接到表达式或浮点节点；先断开，确保平台目标时长生效。
    _unlink_input(workflow, size_node, 'seconds')
    _set_widget(size_node, 'seconds', seconds, 0)
    if output_node is not None:
        _set_widget(output_node, 'filename_prefix', filename_prefix, 0)
        _set_widget(output_node, 'format', 'flac', 1)
        workflow['_woai_audio_output_id'] = str(output_node.get('id'))
    workflow['_woai_audio_seconds'] = seconds
    return workflow


def _output_prefix(node):
    named = node.get('widgets_values_named') or {}
    if named.get('filename_prefix'):
        return str(named['filename_prefix'])
    values = node.get('widgets_values')
    if isinstance(values, list) and values and isinstance(values[0], str):
        return values[0]
    return ''


def _audio_outputs(workflow):
    nodes = list(workflow.get('nodes') or [])
    for subgraph in (workflow.get('definitions') or {}).get('subgraphs') or []:
        nodes.extend(subgraph.get('nodes') or [])
    return [node for node in nodes if node.get('type') == 'SaveAudioAdvanced']


def _choose_output(workflow):
    """优先 Stable Audio 成品节点；没有标记时取第一个。"""
    outputs = _audio_outputs(workflow)
    preferred = [node for node in outputs
                 if 'stable' in (_output_prefix(node) + ' ' + (node.get('title') or '')).lower()]
    return (preferred or outputs or [None])[0]


def _prefer_stable_output(workflow):
    """画布可能同时带 Stable Audio 和 ACE-Step 两条成品分支，默认只用 Stable Audio。

    ACE-Step 分支的模型未安装时会让整张图编译失败；未被选中的成品节点改类型后
    不再作为成品入口，也不会被其它成品链路引用。
    """
    outputs = _audio_outputs(workflow)
    if len(outputs) <= 1:
        return workflow
    keep_id = str(workflow.get('_woai_audio_output_id') or '')
    keep = next((node for node in outputs if str(node.get('id')) == keep_id), None)
    if keep is None:
        keep = _choose_output(workflow)
    keep_ids = {id(keep)}
    for node in outputs:
        if id(node) not in keep_ids:
            node['type'] = 'SaveAudioAdvancedDisabled'
    return workflow


def compile_audio(workflow, info, overrides=None):
    """编译音频工作流，返回 API 图、成品节点和实际时长。"""
    workflow = _prefer_stable_output(workflow)
    template = compile_image(workflow, info, overrides, output_types=AUDIO_OUTPUT_TYPES)
    template['graph'] = randomize_seeds(template['graph'])
    template['seconds'] = float(workflow.get('_woai_audio_seconds') or 60)
    return template


def workflow_checksum(workflow):
    return hashlib.sha256(json.dumps(workflow, ensure_ascii=False, sort_keys=True)
                          .encode('utf-8')).hexdigest()
