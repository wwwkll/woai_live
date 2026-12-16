"""短剧工作流编译参数的最小回归。"""
import pytest

from backend.drama.queue import _first_pass_params, default_params, video_render_params
from backend.drama.workflow import chunk_count, render, validate


def template():
    return {'input_node': '185', 'output_node': '207', 'graph': {
        '185': {'class_type': 'MiniMaxH3IntegrationGH', 'inputs': {
            'aspect': '16:9', 'prompt': '', 'duration_seconds': 5,
            'main_mode': 'all_reference', 'gh_state_json': 'old',
            'ref_image_1': 'old.png', 'ref_audio_1': 'old.wav', 'ref_image_size': 'match'}},
        '210': {'class_type': 'GoohaiMinimaxH3TiledSampler',
                'inputs': {'n_tiles': 2, 'refine_seams': True}},
        '244': {'class_type': 'GoohaiMinimaxH3LatentUpscalerGH',
                'inputs': {'mode.scale': 2, 'av_latent': ['10', 1]}},
        '127': {'class_type': 'MiniMaxH3AVDecodeT8GH', 'inputs': {}},
        '12': {'class_type': 'VHS_VideoCombine', 'inputs': {}},
        '207': {'class_type': 'VHS_VideoCombine', 'inputs': {}},
        '9': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': 1}},
    }}


def test_chunk_rule():
    assert [chunk_count(value) for value in (5, 6, 7, 8, 10)] == [1, 2, 2, 3, 3]


def test_video_duration_checks_share_selected_workflow_limit():
    with pytest.raises(ValueError, match='10'):
        validate(template(), '提示词', 15, [])
    validate(template(), '提示词', 15, [], max_seconds=15)
    graph = render(template(), '提示词', 15, [], 'test', max_seconds=15)
    assert graph['185']['inputs']['duration_seconds'] == 15
    with pytest.raises(ValueError, match='15'):
        render(template(), '提示词', 16, [], 'test', max_seconds=15)


def test_render_injects_prompt_refs_and_oom_params():
    graph = render(template(), '第一行\n第二行', 7,
                   [{'slot': 'ref_image_1', 'input_name': 'new.png'}],
                   'drama/p/ep01/seg01/A', n_tiles=2, scale=1.5)
    entry = graph['185']['inputs']
    assert entry['prompt'] == '第一行\n第二行'
    assert entry['duration_seconds'] == 7
    assert entry['ref_image_1'] == 'new.png'
    assert entry['ref_audio_1'] == ''
    # 引用尺寸是控件参数，不能被槽位清空逻辑误清，否则 ComfyUI 拒绝整张图。
    assert entry['ref_image_size'] == 'match'
    assert entry['gh_state_json'] == ''
    assert graph['210']['inputs']['enable_tiling'] is True
    assert graph['210']['inputs']['n_tiles'] == 2
    assert graph['210']['inputs']['refine_seams'] is True
    assert graph['244']['inputs']['mode.scale'] == 1.5
    assert graph['12']['inputs']['filename_prefix'].endswith('/一采')
    assert graph['207']['inputs']['filename_prefix'].endswith('/二采')


def test_pass1_only_outputs_pass1_and_saves_latents():
    graph = render(template(), '提示词', 7, [], 'drama/p/ep01/seg01/A', stage='pass1')
    assert '207' not in graph
    assert graph['276']['class_type'] == 'SaveLatent'
    assert graph['276']['inputs']['samples'] == ['127', 2]
    assert graph['277']['inputs']['samples'] == ['127', 3]


def test_pass2_loads_latents_and_skips_pass1():
    graph = render(template(), '提示词', 7, [], 'drama/p/ep01/seg01/A', stage='pass2',
                   latents={'video': 'v.latent', 'audio': 'a.latent'})
    assert '12' not in graph
    assert graph['276'] == {'class_type': 'LoadLatent', 'inputs': {'latent': 'v.latent'}}
    assert graph['278']['class_type'] == 'LTXVConcatAVLatent'
    assert graph['244']['inputs']['av_latent'] == ['278', 0]


def test_pass2_requires_pass1_latents():
    try:
        render(template(), '提示词', 7, [], 'drama/p/ep01/seg01/A', stage='pass2')
    except ValueError as exc:
        assert 'latent' in str(exc)
    else:
        raise AssertionError('缺少一采 latent 时二采应被拒绝')


def test_legacy_one_pass_keeps_queued_pixel_budget():
    # 一采固定 0.4 百万像素，画布里更高的档位不生效；分块只用于二采。
    params = default_params(7)
    assert params['megapixels'] == 0.4
    assert params['n_tiles'] == chunk_count(7) == 2
    assert params['scale'] == 2.0
    graph = render(template(), '提示词', 7, [], 'drama/p/ep01/seg01/A', **params)
    assert graph['185']['inputs']['megapixels'] == 0.4


def test_validate_rejects_closed_refine_seams():
    value = template()
    value['graph']['210']['inputs']['refine_seams'] = False
    try:
        validate(value, '提示词', 5, [])
    except ValueError as exc:
        assert 'refine_seams' in str(exc)
    else:
        raise AssertionError('关闭 refine_seams 应被拒绝')


def test_new_video_respects_workflow_defaults_and_keeps_explicit_preview_override():
    custom = template()
    custom['graph']['185']['inputs'].update({'aspect': '9:16', 'megapixels': 0.62})
    custom['graph']['244']['inputs']['mode.scale'] = 1.5
    new = {'duration': 7, 'video_uses_workflow_defaults': True}
    computed = video_render_params(new)
    assert computed == {'n_tiles': chunk_count(7)}
    graph = render(custom, '提示词', 7, [], 'test', **computed)
    assert graph['185']['inputs']['megapixels'] == 0.62
    assert graph['185']['inputs']['aspect'] == '9:16'
    assert graph['244']['inputs']['mode.scale'] == 1.5

    override = video_render_params({**new, 'params': _first_pass_params(0.25)})
    preview = render(custom, '提示词', 7, [], 'test', **override)
    assert preview['185']['inputs']['megapixels'] == 0.25
    assert preview['244']['inputs']['mode.scale'] == 1.5
    legacy = render(custom, '提示词', 7, [], 'test', **video_render_params({'duration': 7}))
    assert legacy['185']['inputs']['megapixels'] == 0.4
    assert legacy['244']['inputs']['mode.scale'] == 2.0
