"""FLUX 生图工作流展开、注入与 API 图编译的离线测试。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.drama.image_workflow import (IMAGE_ASPECT, IMAGE_MEGAPIXELS,
                                          compile_image, expand_workflow, inject,
                                          randomize_seeds)
from backend.drama.audio_workflow import (compile_audio, extract_system_prompt,
                                          inject_audio)
from backend.drama.queue import DramaQueue

WORKFLOWS = {
    't2i': Path(r'c:\models\minimax\flux3_klein_base_bf16_t2i.json'),
    'i2i': Path(r'c:\models\minimax\flux3_klein_base_bf16_i2i.json'),
    'reference': Path(r'd:\ComfyUI-aki-v1.5\my_workflows\flux3_klein_reverse_shot.json'),
}


def test_image_seed_matches_for_segment_and_asset_requests_in_same_scene():
    segment = SimpleNamespace(data={'scene_id': 'scene-a'})
    frame_request = SimpleNamespace(id='frame', data={})
    asset_request = SimpleNamespace(id='asset', data={'scene_id': 'scene-a'})
    other_request = SimpleNamespace(id='other', data={'scene_id': 'scene-b'})

    seed = DramaQueue._image_seed(frame_request, segment)
    assert DramaQueue._image_seed(asset_request, None) == seed
    assert DramaQueue._image_seed(other_request, None) != seed
    graph = randomize_seeds({
        '1': {'class_type': 'KSampler'},
        '2': {'class_type': 'RandomNoise'},
    }, seed=seed)
    assert graph['1']['inputs']['seed'] == seed
    assert graph['2']['inputs']['noise_seed'] == seed


def fake_info(flat):
    """按画布节点输入生成最小 object_info，只用于验证连线和注入。"""
    info = {}
    for node in flat['nodes'].values():
        linked = [item.get('name') for item in node.get('inputs') or []
                  if item.get('link') is not None]
        widgets = list((node.get('widgets_values_named') or {}).keys())
        names = {item.get('name') for item in node.get('inputs') or []}
        required = {name: ['STRING', {}] for name in set(linked + widgets) if name}
        optional = {name: ['STRING', {}] for name in names if name and name not in required}
        info[node['type']] = {'input': {'required': required, 'optional': optional}}
    if 'ComfyMathExpression' in info:
        info['ComfyMathExpression'] = {'input': {
            'required': {'expression': ['STRING', {}], 'values.a': ['FLOAT', {}]},
            'optional': {'values.b': ['FLOAT', {}]}}}
    return info


def load(name):
    if not WORKFLOWS[name].is_file():
        pytest.skip('本机没有生图工作流文件：%s' % WORKFLOWS[name])
    return json.loads(WORKFLOWS[name].read_text(encoding='utf-8-sig'))


def test_explicit_reference_order_maps_every_image_to_a_connected_node():
    workflow = {'nodes': [
        {'id': 1, 'type': 'PrimitiveStringMultiline', 'title': 'Prompt',
         'widgets_values': ['old']},
        {'id': 2, 'type': 'LoadImage', 'widgets_values': ['old-a.png'],
         'outputs': [{'links': [10]}]},
        {'id': 3, 'type': 'LoadImage', 'widgets_values': ['old-b.png'],
         'outputs': [{'links': [11]}]},
    ]}
    result = inject(workflow, 'new', reference_files={'3': 'first.png', '2': 'second.png'})
    assert result['nodes'][1]['widgets_values'][0] == 'second.png'
    assert result['nodes'][2]['widgets_values'][0] == 'first.png'
    with pytest.raises(ValueError, match='99'):
        inject(workflow, 'new', reference_files={'99': 'missing.png'})


def test_synthetic_subgraph_pass_through():
    workflow = {
        'nodes': [
            {'id': 1, 'type': 'PrimitiveStringMultiline', 'title': 'Prompt',
             'inputs': [], 'outputs': [{'name': 'STRING', 'type': 'STRING', 'links': [5]}],
             'widgets_values_named': {'value': 'short'}},
            {'id': 2, 'type': 'sg-diffusion', 'title': 'Diffusion',
             'inputs': [{'name': 'prompt', 'type': 'STRING', 'link': 5},
                        {'name': 'width', 'type': 'INT', 'link': None},
                        {'name': 'height', 'type': 'INT', 'link': None}],
             'outputs': [{'name': 'IMAGE', 'type': 'IMAGE', 'links': []}],
             'widgets_values_named': {'width': 1024, 'height': 1024}},
        ],
        'links': [[5, 1, 0, 2, 0, 'STRING']],
        'definitions': {'subgraphs': [{
            'id': 'sg-diffusion', 'name': 'Diffusion',
            'inputs': [{'name': 'prompt'}, {'name': 'width'}, {'name': 'height'}],
            'outputs': [{'name': 'IMAGE'}],
            'nodes': [
                {'id': 10, 'type': 'FakeImageNode',
                 'inputs': [{'name': 'prompt', 'type': 'STRING', 'link': 20},
                            {'name': 'width', 'type': 'INT', 'link': 21},
                            {'name': 'height', 'type': 'INT', 'link': 22}],
                 'outputs': [{'name': 'IMAGE', 'type': 'IMAGE', 'links': [23]}],
                 'widgets_values_named': {}},
                {'id': 11, 'type': 'SaveImage',
                 'inputs': [{'name': 'images', 'type': 'IMAGE', 'link': 23}],
                 'outputs': [], 'widgets_values_named': {'filename_prefix': 'x'}},
            ],
            'links': [
                {'id': 20, 'origin_id': -10, 'origin_slot': 0, 'target_id': 10,
                 'target_slot': 0, 'type': 'STRING'},
                {'id': 21, 'origin_id': -10, 'origin_slot': 1, 'target_id': 10,
                 'target_slot': 1, 'type': 'INT'},
                {'id': 22, 'origin_id': -10, 'origin_slot': 2, 'target_id': 10,
                 'target_slot': 2, 'type': 'INT'},
                {'id': 23, 'origin_id': 10, 'origin_slot': 0, 'target_id': 11,
                 'target_slot': 0, 'type': 'IMAGE'},
                {'id': 24, 'origin_id': 11, 'origin_slot': 0, 'target_id': -20,
                 'target_slot': 0, 'type': 'IMAGE'},
            ],
        }]},
    }
    flat = expand_workflow(workflow)
    assert '2:10' in flat['nodes'] and '2:11' in flat['nodes']
    graph = compile_image(workflow, fake_info(flat))['graph']
    prompt_node = graph['2:10']['inputs']
    assert prompt_node['prompt'] == ['1', 0]
    assert prompt_node['width'] == 1024 and prompt_node['height'] == 1024


def test_model_overrides_replaces_missing_combo():
    workflow = {
        'nodes': [
            {'id': 1, 'type': 'FakeLoader', 'inputs': [],
             'outputs': [{'name': 'IMAGE', 'type': 'IMAGE', 'links': [5]}],
             'widgets_values_named': {'model': 'missing.safetensors'}},
            {'id': 2, 'type': 'SaveImage',
             'inputs': [{'name': 'images', 'type': 'IMAGE', 'link': 5}],
             'outputs': [], 'widgets_values_named': {'filename_prefix': 'x'}},
        ],
        'links': [[5, 1, 0, 2, 0, 'IMAGE']],
    }
    info = {
        'FakeLoader': {'input': {'required': {'model': [['installed.safetensors'], {}]}}},
        'SaveImage': {'input': {'required': {
            'images': ['IMAGE'], 'filename_prefix': ['STRING', {'default': 'x'}]}}},
    }
    with pytest.raises(Exception) as failure:
        compile_image(workflow, info)
    assert '未安装' in str(failure.value)
    graph = compile_image(workflow, info, {'FakeLoader': {
        'model': 'installed.safetensors'}})['graph']
    assert graph['1']['inputs']['model'] == 'installed.safetensors'


def test_dynamic_combo_nested_input_is_compiled():
    workflow = {
        'nodes': [
            {'id': 1, 'type': 'FakeDynamic', 'inputs': [],
             'outputs': [{'name': 'IMAGE', 'type': 'IMAGE', 'links': [5]}],
             'widgets_values': ['resize', 1.5]},
            {'id': 2, 'type': 'SaveImage',
             'inputs': [{'name': 'images', 'type': 'IMAGE', 'link': 5}],
             'outputs': [], 'widgets_values_named': {'filename_prefix': 'x'}},
        ],
        'links': [[5, 1, 0, 2, 0, 'IMAGE']],
    }
    info = {
        'FakeDynamic': {'input': {'required': {
            'resolution': ['COMFY_DYNAMICCOMBO_V3', {'options': [
                {'key': 'keep resolution', 'inputs': {'required': {}}},
                {'key': 'resize', 'inputs': {'required': {'megapixels': [
                    'FLOAT', {'default': 1.0, 'min': 0.01, 'max': 16.0}]}}},
            ]}]}}},
        'SaveImage': {'input': {'required': {
            'images': ['IMAGE'], 'filename_prefix': ['STRING', {'default': 'x'}]}}},
    }
    inputs = compile_image(workflow, info)['graph']['1']['inputs']
    assert inputs['resolution'] == 'resize'
    assert inputs['resolution.megapixels'] == 1.5
    # 画布只存下拉值、没有子控件值时，按 schema 默认值补齐，不能漏传。
    workflow['nodes'][0]['widgets_values'] = ['resize']
    inputs = compile_image(workflow, info)['graph']['1']['inputs']
    assert inputs['resolution.megapixels'] == 1.0


def test_upsampler_is_bypassed():
    workflow = {
        'nodes': [
            {'id': 1, 'type': 'PrimitiveStringMultiline', 'title': 'Prompt',
             'inputs': [], 'outputs': [{'name': 'STRING', 'type': 'STRING', 'links': [5]}],
             'widgets_values_named': {'value': 'short'}},
            {'id': 2, 'type': 'sg-up', 'title': 'Prompt Upsampler',
             'inputs': [{'name': 'prompt', 'type': 'STRING', 'link': 5},
                        {'name': 'enable', 'type': 'BOOLEAN', 'link': None}],
             'outputs': [{'name': 'prompt', 'type': 'STRING', 'links': [6]}],
             'widgets_values_named': {'enable': True}},
            {'id': 3, 'type': 'sg-diffusion', 'title': 'Diffusion',
             'inputs': [{'name': 'prompt', 'type': 'STRING', 'link': 6}],
             'outputs': [{'name': 'IMAGE', 'type': 'IMAGE', 'links': []}],
             'widgets_values_named': {}},
        ],
        'links': [[5, 1, 0, 2, 0, 'STRING'], [6, 2, 0, 3, 0, 'STRING']],
        'definitions': {'subgraphs': [
            {'id': 'sg-up', 'name': 'Prompt Upsampler',
             'inputs': [{'name': 'prompt'}, {'name': 'enable'}],
             'outputs': [{'name': 'prompt'}],
             'nodes': [{'id': 111, 'type': 'TextGenerate', 'inputs': [],
                        'outputs': [{'name': 'STRING', 'type': 'STRING', 'links': []}],
                        'widgets_values_named': {}}],
             'links': [{'id': 30, 'origin_id': 111, 'origin_slot': 0,
                        'target_id': -20, 'target_slot': 0, 'type': 'STRING'}]},
            {'id': 'sg-diffusion', 'name': 'Diffusion',
             'inputs': [{'name': 'prompt'}], 'outputs': [{'name': 'IMAGE'}],
             'nodes': [{'id': 10, 'type': 'FakeImageNode',
                        'inputs': [{'name': 'prompt', 'type': 'STRING', 'link': 20}],
                        'outputs': [{'name': 'IMAGE', 'type': 'IMAGE', 'links': [23]}],
                        'widgets_values_named': {}},
                       {'id': 11, 'type': 'SaveImage',
                        'inputs': [{'name': 'images', 'type': 'IMAGE', 'link': 23}],
                        'outputs': [], 'widgets_values_named': {'filename_prefix': 'x'}}],
             'links': [{'id': 20, 'origin_id': -10, 'origin_slot': 0, 'target_id': 10,
                        'target_slot': 0, 'type': 'STRING'},
                       {'id': 23, 'origin_id': 10, 'origin_slot': 0, 'target_id': 11,
                        'target_slot': 0, 'type': 'IMAGE'},
                       {'id': 24, 'origin_id': 11, 'origin_slot': 0, 'target_id': -20,
                        'target_slot': 0, 'type': 'IMAGE'}]},
        ]},
    }
    flat = expand_workflow(workflow)
    assert not any(node.get('type') == 'TextGenerate' for node in flat['nodes'].values())
    graph = compile_image(workflow, fake_info(flat))['graph']
    assert graph['3:10']['inputs']['prompt'] == ['1', 0]


@pytest.mark.parametrize('name,reference', [('t2i', ''), ('i2i', 'ref.png'),
                                           ('reference', 'ref.png')])
def test_real_workflows_expand_and_inject(name, reference):
    workflow = load(name)
    injected = inject(workflow, 'TEST PROMPT', 'NEGATIVE TEST', reference)
    flat = expand_workflow(injected)
    assert not any(node.get('type') == 'TextGenerate' for node in flat['nodes'].values())
    prompts = [node for node in flat['nodes'].values()
               if node.get('type') == 'PrimitiveStringMultiline']
    values = [node['widgets_values_named'].get('value') for node in prompts]
    assert 'TEST PROMPT' in values
    if name == 'reference':
        assert 'NEGATIVE TEST' in values
    sizes = [node.get('widgets_values_named') or {} for node in flat['nodes'].values()
             if node.get('type') == 'ResolutionSelector']
    if name == 't2i':
        assert sizes and all(item.get('aspect_ratio') == IMAGE_ASPECT for item in sizes)
        assert all(float(item.get('megapixels')) == IMAGE_MEGAPIXELS for item in sizes)
    else:
        assert flat['constants'][('145:141', 0)] == IMAGE_ASPECT
        assert flat['constants'][('145:141', 1)] == IMAGE_MEGAPIXELS
    graph = compile_image(injected, fake_info(flat))['graph']
    assert any(node.get('class_type') == 'KSampler' for node in graph.values())
    assert any(node.get('class_type') == 'SaveImage' for node in graph.values())
    assert graph['128:131']['inputs']['expression'] == 'log(a)'

AUDIO_WORKFLOW = {
    'nodes': [
        {'id': 1, 'type': 'PrimitiveStringMultiline', 'title': '系统提示词',
         'inputs': [], 'outputs': [],
         'widgets_values_named': {'value': '音乐系统提示词原文'}},
        {'id': 2, 'type': 'CLIPTextEncode',
         'inputs': [{'name': 'text', 'type': 'STRING', 'link': 10}],
         'outputs': [], 'widgets_values_named': {'text': 'TrackType: Music'}},
        {'id': 3, 'type': 'EmptyLatentAudio', 'inputs': [], 'outputs': [],
         'widgets_values_named': {'seconds': 60}},
        {'id': 4, 'type': 'SaveAudioAdvanced',
         'inputs': [{'name': 'audio', 'type': 'AUDIO', 'link': None}],
         'outputs': [], 'widgets_values_named': {'filename_prefix': 'audio/woai'}},
    ],
    'links': [[10, 1, 0, 2, 0, 'STRING']],
}


def test_audio_prompt_injection_and_compile():
    assert extract_system_prompt(AUDIO_WORKFLOW) == '音乐系统提示词原文'
    injected = inject_audio(AUDIO_WORKFLOW, 'TrackType: Music. Warm piano.', 12.5)
    assert injected['_woai_audio_seconds'] == 12.5
    text_node = next(node for node in injected['nodes']
                     if node['type'] == 'CLIPTextEncode')
    assert text_node['widgets_values_named']['text'] == 'TrackType: Music. Warm piano.'
    assert text_node['inputs'][0]['link'] is None and injected['links'] == []
    size_node = next(node for node in injected['nodes']
                     if node['type'] == 'EmptyLatentAudio')
    assert size_node['widgets_values_named']['seconds'] == 12.5
    assert inject_audio(AUDIO_WORKFLOW, 'x', 999)['_woai_audio_seconds'] == 150.0

    template = compile_audio(injected, fake_info(expand_workflow(injected)))
    assert template['output_node'] == '4'
    assert template['seconds'] == 12.5
    assert template['graph']['4']['class_type'] == 'SaveAudioAdvanced'
    assert template['graph']['4']['inputs']['filename_prefix'] == 'audio/woai'
