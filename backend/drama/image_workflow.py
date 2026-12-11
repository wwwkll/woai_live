"""FLUX 生图工作流编译：展开子图、注入生图参数并生成 ComfyUI API 图。

只处理文生图、图生图、参考生图三种已核对画布；不修改用户源工作流文件。
"""
import copy
import hashlib
import json
import secrets
from pathlib import Path

IMAGE_ASPECT = '16:9 (Widescreen)'
IMAGE_MEGAPIXELS = 2.0
H3_LATENT_STRIDE = 16
_MISSING = object()


class ImageWorkflowError(ValueError):
    """生图工作流缺失、结构变化或参数不合法。"""


def load_workflow(meta, store, source_root=''):
    """读取生图画布 JSON，返回工作流和校验和。"""
    meta = meta or {}
    key = meta.get('media_key')
    if key:
        try:
            raw = store.path(key).read_bytes()
        except Exception as exc:
            raise ImageWorkflowError('生图工作流对象不可读：' + str(exc)) from None
    else:
        source = meta.get('source_path') or ''
        if not source:
            raise ImageWorkflowError('生图工作流没有登记可读的 JSON')
        path = Path(source) if Path(source).is_absolute() else Path(source_root) / source
        if not path.is_file():
            raise ImageWorkflowError('生图工作流文件不存在：' + source)
        raw = path.read_bytes()
    try:
        try:
            workflow = json.loads(raw.decode('utf-8-sig'))
        except UnicodeDecodeError:
            workflow = json.loads(raw.decode('gb18030'))
    except ValueError:
        raise ImageWorkflowError('生图工作流不是合法 JSON') from None
    return workflow, hashlib.sha256(raw).hexdigest()


def h3_image_node_types(workflow, has_references, *, width=None, height=None):
    graph = workflow.get('prompt', workflow)
    types = {node.get('class_type') for node in graph.values() if isinstance(node, dict)}
    if has_references:
        types.add('LoadImage')
    if any(size and size % H3_LATENT_STRIDE for size in (width, height)):
        types.add('ImageCrop')
    if None in types or not all(isinstance(kind, str) and kind.isidentifier() for kind in types):
        raise ImageWorkflowError('H3 API 图包含无效的节点类型')
    return sorted(types)


def h3_api_image(workflow, info, prompt, filenames, *, width=None, height=None, overrides=None):
    """将文档中的 H3 API 图填上实际模型输入，原样保留上传文件的子目录。"""
    graph = copy.deepcopy(workflow.get('prompt', workflow))
    condition = [key for key, node in graph.items() if isinstance(node, dict)
                 and node.get('class_type') == 'MiniMaxH3ImageConditioning']
    outputs = [key for key, node in graph.items() if isinstance(node, dict)
               and node.get('class_type') == 'SaveImage']
    if len(condition) != 1 or len(outputs) != 1:
        raise ImageWorkflowError('H3 工作流须包含一个图像条件节点和一个保存图片节点')
    if any(not isinstance(node, dict) or node.get('class_type') not in info
           or not isinstance(node.get('inputs'), dict) for node in graph.values()):
        raise ImageWorkflowError('目标 ComfyUI 缺少 H3 工作流使用的节点，或 API 图格式无效')
    for node in graph.values():
        for key, value in (overrides or {}).get(node['class_type'], {}).items():
            if key in node['inputs']:
                node['inputs'][key] = value
    inputs = graph[condition[0]]['inputs']
    for key in list(inputs):
        if key.startswith('images.image_'):
            del inputs[key]
    inputs['prompt'] = prompt
    crop = None
    if width is not None or height is not None:
        if any(type(size) is not int or size < 1 for size in (width, height)):
            raise ImageWorkflowError('H3 输出宽高须一起指定为正整数')
        aligned_width = (width + H3_LATENT_STRIDE - 1) // H3_LATENT_STRIDE * H3_LATENT_STRIDE
        aligned_height = (height + H3_LATENT_STRIDE - 1) // H3_LATENT_STRIDE * H3_LATENT_STRIDE
        inputs.update(width=aligned_width, height=aligned_height)
        if (aligned_width, aligned_height) != (width, height):
            crop = {'width': width, 'height': height, 'x': (aligned_width - width) // 2,
                    'y': (aligned_height - height) // 2}
    # 接入所选实际图片，去掉模板中残留的占位图片。
    used = {value[0] for node in graph.values() for value in node['inputs'].values()
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)}
    graph = {key: node for key, node in graph.items()
             if node['class_type'] != 'LoadImage' or key in used}
    if filenames and 'LoadImage' not in info:
        raise ImageWorkflowError('目标 ComfyUI 缺少 LoadImage 节点')
    first_id = max((int(key) for key in graph if key.isdigit()), default=0) + 1
    for index, filename in enumerate(filenames):
        key = str(first_id + index)
        graph[key] = {'class_type': 'LoadImage', 'inputs': {'image': filename}}
        inputs[f'images.image_{index}'] = [key, 0]
    if crop:
        output = graph[outputs[0]]['inputs']
        source = output.get('images')
        if 'ImageCrop' not in info or not isinstance(source, list) or len(source) != 2:
            raise ImageWorkflowError('H3 工作流缺少成品裁边节点或可裁切的图像输出')
        key = str(first_id + len(filenames))
        graph[key] = {'class_type': 'ImageCrop', 'inputs': {**crop, 'image': source}}
        output['images'] = [key, 0]
    return {'graph': graph, 'output_node': outputs[0]}


def _instance_value(node, index):
    """读取子图实例某个输入的控件值；没有控件值时返回 _MISSING。"""
    inputs = node.get('inputs') or []
    if index >= len(inputs):
        return _MISSING
    item = inputs[index] or {}
    name = item.get('widget', {}).get('name') or item.get('name')
    named = node.get('widgets_values_named') or {}
    if name in named:
        return named[name]
    return _MISSING


def _top_links(workflow):
    return {str(item[0]): item for item in workflow.get('links') or []}


def _is_upsampler(node, subgraph):
    title = (node.get('title') or '') + ' ' + (subgraph.get('name') or '')
    return 'prompt upsampler' in title.lower()


def expand_workflow(workflow):
    """把顶层子图展开成扁平节点，边界连线和常量分开保存。"""
    subgraphs = {item.get('id'): item for item in
                 (workflow.get('definitions') or {}).get('subgraphs') or []}
    top = {str(item['id']): item for item in workflow.get('nodes') or []}
    links = _top_links(workflow)
    nodes, incoming, constants, output_map = {}, {}, {}, {}

    for node_id, node in top.items():
        if node.get('type') not in subgraphs:
            nodes[node_id] = copy.deepcopy(node)

    def resolve_top(origin, slot):
        origin = str(origin)
        if origin in top and top[origin].get('type') in subgraphs:
            return output_map.get((origin, slot), (origin, slot))
        return origin, slot

    def input_source(node, index):
        inputs = node.get('inputs') or []
        if index >= len(inputs):
            return _MISSING
        link_id = inputs[index].get('link')
        if link_id is None:
            return _instance_value(node, index)
        link = links.get(str(link_id))
        if link is None:
            return _MISSING
        return resolve_top(link[1], link[2])

    for node_id, node in top.items():
        subgraph = subgraphs.get(node.get('type'))
        if not subgraph:
            continue
        if _is_upsampler(node, subgraph):
            # 本地 Prompt Upsampler 整体旁路：输出直接取 prompt 输入。
            output_map[(node_id, 0)] = input_source(node, 0)
            continue
        prefix = node_id + ':'
        for local in subgraph.get('nodes') or []:
            nodes[prefix + str(local['id'])] = copy.deepcopy(local)
        for link in subgraph.get('links') or []:
            origin, origin_slot, target, target_slot = (
                str(link['origin_id']), link['origin_slot'],
                str(link['target_id']), link['target_slot'])
            if origin == '-10':
                source = input_source(node, origin_slot)
                if source is _MISSING:
                    continue
                if isinstance(source, tuple):
                    incoming[(prefix + target, target_slot)] = source
                else:
                    constants[(prefix + target, target_slot)] = source
            elif target == '-20':
                output_map[(node_id, target_slot)] = (prefix + origin, origin_slot)
            else:
                incoming[(prefix + target, target_slot)] = (prefix + origin, origin_slot)
        # 实例上没有外部连线的控件输入，作为子图内部常量。
        for index, item in enumerate(node.get('inputs') or []):
            if item.get('link') is not None:
                continue
            value = _instance_value(node, index)
            if value is _MISSING:
                continue
            boundary = next((link for link in subgraph.get('links') or []
                             if link['origin_id'] == -10 and link['origin_slot'] == index), None)
            if boundary is not None:
                constants[(prefix + str(boundary['target_id']), boundary['target_slot'])] = value

    for link in workflow.get('links') or []:
        origin, origin_slot, target, target_slot = (
            str(link[1]), link[2], str(link[3]), link[4])
        target_node = top.get(target)
        if target_node is not None and target_node.get('type') in subgraphs:
            subgraph = subgraphs[target_node['type']]
            if _is_upsampler(target_node, subgraph):
                continue
            boundary = next((item for item in subgraph.get('links') or []
                             if item['origin_id'] == -10 and item['origin_slot'] == target_slot),
                            None)
            if boundary is None:
                continue
            key = (target + ':' + str(boundary['target_id']), boundary['target_slot'])
            source = resolve_top(origin, origin_slot)
            if isinstance(source, tuple):
                incoming[key] = source
            else:
                constants[key] = source
        else:
            source = resolve_top(origin, origin_slot)
            if isinstance(source, tuple):
                incoming[(target, target_slot)] = source
            else:
                constants[(target, target_slot)] = source
    return {'nodes': nodes, 'incoming': incoming, 'constants': constants}


_CONNECTION_TYPES = {
    'MODEL', 'CLIP', 'VAE', 'CONDITIONING', 'LATENT', 'IMAGE', 'MASK', 'AUDIO',
    'VIDEO', 'CLIP_VISION', 'CONTROL_NET', 'STYLE_MODEL', 'SIGMAS', 'NOISE',
    'GUIDER', 'SAMPLER', 'UPSCALE_MODEL', 'IMAGE_ENCODER', 'TEXT_ENCODER',
}
# 只用于界面预览、不占 widgets_values 位置的虚拟控件。
_NO_VALUE_TYPES = {'RESOLUTION_PREVIEW'}


def _dynamic_inputs(spec, selected, required_only=False):
    """返回动态下拉选中项下的嵌套控件规格，按画布保存顺序。"""
    options = (spec[1] if isinstance(spec, list) and len(spec) > 1
               and isinstance(spec[1], dict) else {}).get('options') or []
    option = next((item for item in options if item.get('key') == selected), None)
    if option is None:
        return []
    inputs = option.get('inputs') or {}
    items = list(inputs.get('required', {}).items())
    if not required_only:
        items += list(inputs.get('optional', {}).items())
    return items


def _node_widgets(node, schema, incoming, node_id):
    """优先使用命名控件值；旧画布只有 widgets_values 时按 schema 顺序回填。"""
    named = node.get('widgets_values_named') or {}
    if named:
        return named
    values = node.get('widgets_values')
    if not isinstance(values, list) or not values:
        return {}
    specs = {**schema.get('input', {}).get('required', {}),
             **schema.get('input', {}).get('optional', {})}
    linked = {item.get('name') for index, item in enumerate(node.get('inputs') or [])
              if (node_id, index) in incoming}
    result, cursor = {}, 0
    for key, spec in specs.items():
        if '.' in key:
            continue
        kind = spec[0] if isinstance(spec, list) and spec else None
        if isinstance(kind, str) and kind.startswith('COMFY_AUTOGROW'):
            continue
        if isinstance(kind, str) and kind in _NO_VALUE_TYPES:
            continue
        is_connection = isinstance(kind, str) and kind in _CONNECTION_TYPES
        if isinstance(kind, list) and kind and all(item in _CONNECTION_TYPES for item in kind):
            is_connection = True
        if is_connection:
            continue
        if cursor >= len(values):
            break
        # 已连线控件在画布上仍保存旧值；占住位置但不写入，保证后续控件对齐。
        if key not in linked:
            result[key] = values[cursor]
        cursor += 1
        # ComfyUI 在带 control_after_generate 的控件后额外保存一个控制值（如 randomize）。
        options = spec[1] if isinstance(spec, list) and len(spec) > 1 \
            and isinstance(spec[1], dict) else {}
        if options.get('control_after_generate') and cursor < len(values) \
                and values[cursor] in ('fixed', 'randomize', 'increment', 'decrement'):
            cursor += 1
        # 动态下拉选中项下的嵌套控件紧跟下拉值保存，API 图用“下拉名.子控件名”承接。
        if kind == 'COMFY_DYNAMICCOMBO_V3':
            for sub_key, sub_spec in _dynamic_inputs(spec, result.get(key)):
                sub_kind = sub_spec[0] if isinstance(sub_spec, list) and sub_spec else None
                if isinstance(sub_kind, str) and (
                        sub_kind in _CONNECTION_TYPES
                        or sub_kind.startswith('COMFY_AUTOGROW')
                        or sub_kind in _NO_VALUE_TYPES):
                    continue
                if cursor >= len(values):
                    break
                result['%s.%s' % (key, sub_key)] = values[cursor]
                cursor += 1
    return result


def compile_image(workflow, info, overrides=None, output_types=('SaveImage',)):
    """把展开后的画布编译成 API 图；只保留成品链路可达节点。

    overrides 按节点类型覆盖控件值，用于同一画布在不同机器上替换模型文件名。
    output_types 指定成品节点类型，图片用 SaveImage，音频用 SaveAudioAdvanced。
    """
    flat = expand_workflow(workflow)
    nodes, incoming, constants = flat['nodes'], flat['incoming'], flat['constants']
    outputs = [node_id for node_id, node in nodes.items()
               if node.get('type') in output_types]
    if not outputs:
        raise ImageWorkflowError('工作流缺少成品节点：' + '、'.join(output_types))
    graph, visiting = {}, set()

    def resolve(node_id, slot=0):
        node = nodes.get(node_id)
        if node is None:
            raise ImageWorkflowError('生图工作流连线指向不存在节点：' + str(node_id))
        if node_id in visiting:
            raise ImageWorkflowError('生图工作流存在循环连线')
        kind = node.get('type')
        if node.get('mode') == 4:
            output_type = ((node.get('outputs') or [{}])[slot] or {}).get('type')
            for index, item in enumerate(node.get('inputs') or []):
                source = incoming.get((node_id, index))
                if source and item.get('type') == output_type:
                    return resolve(*source)
            raise ImageWorkflowError('无法安全旁路节点：' + str(node_id))
        if node.get('mode') == 2:
            raise ImageWorkflowError('成品链路依赖已关闭节点：' + str(node_id))
        if node_id in graph:
            return [node_id, slot]
        schema = info.get(kind)
        if not schema:
            raise ImageWorkflowError('ComfyUI缺少节点：' + str(kind))
        visiting.add(node_id)
        try:
            widgets = _node_widgets(node, schema, incoming, node_id)
            specs = {**schema.get('input', {}).get('required', {}),
                     **schema.get('input', {}).get('optional', {})}
            inputs = {key: copy.deepcopy(value) for key, value in widgets.items()
                      if key in specs or '.' in key}
            for index, item in enumerate(node.get('inputs') or []):
                if (node_id, index) in incoming:
                    inputs[item['name']] = resolve(*incoming[(node_id, index)])
                elif (node_id, index) in constants:
                    inputs[item['name']] = copy.deepcopy(constants[(node_id, index)])
            for key, value in (overrides or {}).get(kind, {}).items():
                if key in specs:
                    inputs[key] = copy.deepcopy(value)
            for key, spec in schema.get('input', {}).get('required', {}).items():
                if key in inputs:
                    continue
                input_type = spec[0] if isinstance(spec, list) and spec else None
                if isinstance(input_type, str) and input_type.startswith('COMFY_AUTOGROW'):
                    # 动态展开输入由 values.a/values.b 这类点号键承接，不单独填 values。
                    continue
                options = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                if 'default' not in options:
                    raise ImageWorkflowError('节点%s缺少已确认参数：%s' % (node_id, key))
                inputs[key] = copy.deepcopy(options['default'])
            # 动态下拉选中“resize”等分支时，分支内的必填控件不能漏，否则 ComfyUI 拒收。
            for key, spec in specs.items():
                input_type = spec[0] if isinstance(spec, list) and spec else None
                if input_type != 'COMFY_DYNAMICCOMBO_V3' or key not in inputs:
                    continue
                for sub_key, sub_spec in _dynamic_inputs(spec, inputs[key], required_only=True):
                    name = key + '.' + sub_key
                    if name in inputs:
                        continue
                    sub_type = sub_spec[0] if isinstance(sub_spec, list) and sub_spec else None
                    if isinstance(sub_type, str) and (
                            sub_type in _CONNECTION_TYPES
                            or sub_type.startswith('COMFY_AUTOGROW')
                            or sub_type in _NO_VALUE_TYPES):
                        continue
                    sub_options = sub_spec[1] if len(sub_spec) > 1 \
                        and isinstance(sub_spec[1], dict) else {}
                    if 'default' not in sub_options:
                        raise ImageWorkflowError('节点%s缺少已确认参数：%s' % (node_id, name))
                    inputs[name] = copy.deepcopy(sub_options['default'])
            for key, value in inputs.items():
                spec = specs.get(key)
                if not spec or not isinstance(value, str):
                    continue
                choices = spec[0] if isinstance(spec[0], list) else None
                if choices is None and isinstance(spec[1], dict):
                    choices = spec[1].get('options')
                if choices:
                    keys = [item.get('key') if isinstance(item, dict) else item
                            for item in choices]
                    if value not in keys:
                        raise ImageWorkflowError(
                            '节点%s的%s未安装：%s；可用：%s' % (
                                node_id, key, value, '、'.join(map(str, keys))))
            graph[node_id] = {'class_type': kind, 'inputs': inputs}
        finally:
            visiting.remove(node_id)
        return [node_id, slot]

    for node_id in outputs:
        resolve(node_id)
    return {'graph': graph, 'output_node': outputs[0]}


def _set_widget(node, name, value, index=None):
    named = node.setdefault('widgets_values_named', {})
    named[name] = value
    values = node.get('widgets_values')
    if isinstance(values, list) and index is not None and index < len(values):
        values[index] = value


def inject(workflow, prompt_text, negative_prompt='', reference_name='',
           megapixels=IMAGE_MEGAPIXELS, aspect=IMAGE_ASPECT, reference_files=None):
    """在 UI 画布注入提示词与参考图。多图以配置的 LoadImage 编号定位。"""
    workflow = copy.deepcopy(workflow)
    subgraphs = {item.get('id'): item for item in
                 (workflow.get('definitions') or {}).get('subgraphs') or []}
    prompt_node = negative_node = image_node = size_node = None
    # 文生图和图生图的负面节点在子图画布内，需按标题识别子图定义里的编码节点。
    subgraph_negatives = []
    for subgraph in subgraphs.values():
        for node in subgraph.get('nodes') or []:
            if node.get('type') == 'CLIPTextEncode' \
                    and 'negative' in (node.get('title') or '').lower():
                subgraph_negatives.append(node)
    for node in workflow.get('nodes') or []:
        title = (node.get('title') or '').strip()
        lower = title.lower()
        if node.get('type') == 'PrimitiveStringMultiline':
            if 'negative' in lower:
                negative_node = node
            elif lower.startswith('prompt') or 'full caption' in lower:
                prompt_node = node
        elif node.get('type') == 'LoadImage':
            image_node = node
        elif node.get('type') == 'ResolutionSelector':
            size_node = node
    if prompt_node is None:
        raise ImageWorkflowError('生图工作流缺少 Prompt 节点')
    _set_widget(prompt_node, 'value', prompt_text, 0)
    if negative_node is not None:
        _set_widget(negative_node, 'value', negative_prompt, 0)
    for node in subgraph_negatives:
        _set_widget(node, 'text', negative_prompt, 0)
    if reference_name:
        if image_node is None:
            raise ImageWorkflowError('生图工作流缺少参考图节点')
        _set_widget(image_node, 'image', reference_name, 0)
    if reference_files:
        nodes = {str(node.get('id')): node for node in workflow.get('nodes') or []
                 if node.get('type') == 'LoadImage'
                 and any(output.get('links') for output in node.get('outputs') or [])}
        for node_id, filename in reference_files.items():
            if node_id not in nodes:
                raise ImageWorkflowError(f'工作流缺少已接线的参考图节点 {node_id}')
            _set_widget(nodes[node_id], 'image', filename, 0)
    if size_node is not None:
        _set_widget(size_node, 'aspect_ratio', aspect, 0)
        _set_widget(size_node, 'megapixels', megapixels, 1)
    for node in workflow.get('nodes') or []:
        subgraph = subgraphs.get(node.get('type'))
        if subgraph is None or not _is_upsampler(node, subgraph):
            continue
        for index, item in enumerate(node.get('inputs') or []):
            name = item.get('widget', {}).get('name') or item.get('name')
            if name == 'enable':
                _set_widget(node, 'enable', False, index)
        _set_widget(node, 'enable', False)
    for node in workflow.get('nodes') or []:
        subgraph = subgraphs.get(node.get('type'))
        if subgraph is None or (subgraph.get('name') or '').strip() != 'Output size':
            continue
        _set_widget(node, 'match_input_image', False, 0)
        _set_widget(node, 'aspect_ratio', aspect, 1)
        _set_widget(node, 'megapixels', megapixels, 2)
    return workflow


def randomize_seeds(graph, seed=None):
    for node in graph.values():
        if node.get('class_type') == 'KSampler':
            node.setdefault('inputs', {})['seed'] = secrets.randbits(63) if seed is None else seed
        elif node.get('class_type') == 'RandomNoise':
            node.setdefault('inputs', {})['noise_seed'] = secrets.randbits(63) if seed is None else seed
    return graph
