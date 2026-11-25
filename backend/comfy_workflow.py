"""将用户MiniMax二采画布转换为冻结的API执行图；不提交任务。"""
import copy
import hashlib
import json
import secrets
from pathlib import Path


def load_workflow(path):
    raw = Path(path).read_bytes()
    try:
        workflow = json.loads(raw.decode('utf-8-sig'))
    except UnicodeDecodeError:
        workflow = json.loads(raw.decode('gb18030'))
    return workflow, hashlib.sha256(raw).hexdigest()


def compile_workflow(workflow, info, require_combat=True):
    """仅适配本次MiniMax工作流，未知虚拟节点/映射失败时拒绝，避免猜参数。

    短剧 v4 画布没有素材策划的武打 LoRA 组，调用时传 require_combat=False；
    直播仍使用默认严格检查，不改变原有行为。
    """
    nodes = {str(n['id']): n for n in workflow['nodes']}
    links = {l[0]: l for l in workflow['links']}
    integration = [k for k, n in nodes.items() if n['type'] == 'MiniMaxH3IntegrationGH']
    if len(integration) != 1 or nodes.get('207', {}).get('type') != 'VHS_VideoCombine':
        raise ValueError('仅支持已核对的MiniMax二采工作流（集成输入及207成品节点）')
    # 整个“武打lora”组旁路；保留275去油LoRA以及组外用户参数。
    combat = {'267', '268', '269', '270'}
    expected = {'267': 'Motion_Repair_V2.safetensors', '268': 'H3_Combat_V2.safetensors',
                '269': 'H3_Fight_Flow_V1.safetensors', '270': 'motion_speed_slider_mmh3_v1.1.safetensors'}
    if require_combat:
        for k, name in expected.items():
            if nodes.get(k, {}).get('widgets_values_named', {}).get('lora_name') != name:
                raise ValueError('武打LoRA节点已变化，请重新核对映射')
    setters = {n.get('widgets_values_named', {}).get('Constant'): n for n in nodes.values()
               if n['type'] == 'SetNode'}
    graph, visiting = {}, set()

    def source(link_id):
        link = links[link_id]
        return resolve(str(link[1]), link[2])

    def resolve(id, slot=0):
        node = nodes[id]
        kind = node['type']
        if id in visiting:
            raise ValueError('工作流存在循环或虚拟连线冲突')
        if kind == 'GetNode':
            setter = setters.get(node.get('widgets_values_named', {}).get('Constant'))
            if not setter or not setter['inputs'][0].get('link'):
                raise ValueError('工作流Get/Set映射缺失')
            visiting.add(id)
            try:
                return source(setter['inputs'][0]['link'])
            finally:
                visiting.remove(id)
        if id in combat or node.get('mode') == 4:
            connected = [v for v in node.get('inputs', []) if v.get('link') is not None
                         and v.get('type') == node['outputs'][slot]['type']]
            if len(connected) != 1:
                raise ValueError('无法安全旁路节点：' + id)
            return source(connected[0]['link'])
        if kind == 'GoohaiUniversalSlider':
            return node['widgets_values_named']['值']
        if node.get('mode') == 2:
            raise ValueError('成品链路依赖已关闭节点：' + id)
        if id in graph:
            return [id, slot]
        schema = info.get(kind)
        if not schema:
            raise ValueError('ComfyUI缺少节点：' + kind)
        visiting.add(id)
        try:
            widgets = node.get('widgets_values_named', {})
            specs = {**schema['input'].get('required', {}), **schema['input'].get('optional', {})}
            inputs = {k: copy.deepcopy(v) for k, v in widgets.items() if k in specs or '.' in k}
            for value in node.get('inputs', []):
                if value.get('link') is not None:
                    inputs[value['name']] = source(value['link'])
            for key, spec in schema['input'].get('required', {}).items():
                if key not in inputs:
                    options = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                    if 'default' not in options:
                        raise ValueError(f'节点{id}缺少已确认参数：{key}')
                    inputs[key] = copy.deepcopy(options['default'])
            # VHS格式控件是动态参数，object_info不在一级required中列出。
            if kind == 'VHS_VideoCombine':
                inputs.update({k: widgets[k] for k in ('pix_fmt', 'crf', 'save_metadata', 'trim_to_audio')
                               if k in widgets})
            graph[id] = {'class_type': kind, 'inputs': inputs}
        finally:
            visiting.remove(id)
        return [id, slot]

    # 保留一采输出和二采输出；只回收207，避免把低清预览重复计为变体。
    resolve('12')
    resolve('207')
    entry = graph[integration[0]]['inputs']
    # DOM序列化状态会覆盖显式prompt/首尾图，绝不携带历史媒体或优化器缓存。
    entry['gh_state_json'] = ''
    entry['prompt'] = ''
    for key in list(entry):
        if key in ('first_frame', 'last_frame', 'hybrid_audio') or (
                key.startswith(('ref_image_', 'ref_video_', 'ref_audio_')) and key.rsplit('_', 1)[-1].isdigit()):
            entry[key] = ''
    if 'batch_size' in entry:
        raise ValueError('工作流批量接口已变化，须重新核对')
    return {'graph': graph, 'input_node': integration[0], 'output_node': '207',
            'batch_mode': 'serial_workflows', 'disabled_lora_nodes': sorted(combat)}


def render_workflow(template, script, first, last):
    duration = script['target_seconds']
    if int(duration) != duration or not 2 <= duration <= 30:
        raise ValueError('当前MiniMax工作流只接受2～30秒整数时长，请修改并重新确认剧本')
    graph = copy.deepcopy(template['graph'])
    # 队列只提供首尾帧，画布若保存为all_reference会忽略首尾图并因Picture标签报错。
    graph[template['input_node']]['inputs'].update(
        prompt=script['prompt'], duration_seconds=int(duration), first_frame=first, last_frame=last,
        gh_state_json='', main_mode='text_keyframes')
    # randomize是网页控件行为；API提交须显式生成随机种子，包括首个变体。
    for node in graph.values():
        if node['class_type'] == 'RandomNoise':
            node['inputs']['noise_seed'] = secrets.randbits(64)
    return graph
