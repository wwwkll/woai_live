"""声音中间结果与二采音轨归属的回归。"""
import copy
import io
import struct
import wave
from types import SimpleNamespace

import pytest

from backend.drama.h3_audio import POLICY_KEY, configure_graph, short_reference
from backend.drama.workflow import render
from backend.drama.queue import DramaQueue


def audio_template():
    graph = {
        '185': {'class_type': 'MiniMaxH3IntegrationGH', 'inputs': {
            'aspect': '16:9', 'ref_audio_1': '', 'audio_mode': 'native'}},
        '124': {'class_type': 'Adapter', 'inputs': {'integration': ['185', 0]}},
        '264': {'class_type': 'BaseModel', 'inputs': {}},
        '126': {'class_type': 'VideoSampler', 'inputs': {'steps': 8}},
        '9': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': 1}},
        '10': {'class_type': 'SamplerCustomAdvanced', 'inputs': {
            'model': ['126', 0], 'latent': ['124', 1], 'noise': ['9', 0]}},
        '127': {'class_type': 'MiniMaxH3AVDecodeT8GH', 'inputs': {
            'av_latent': ['10', 1], 'video_vae': ['124', 2], 'audio_vae': ['124', 3]}},
        '244': {'class_type': 'GoohaiMinimaxH3LatentUpscalerGH', 'inputs': {
            'av_latent': ['10', 1]}},
        '210': {'class_type': 'SecondSampler', 'inputs': {'latent': ['244', 0]}},
        '208': {'class_type': 'SecondDecode', 'inputs': {'latent': ['210', 0]}},
        '12': {'class_type': 'VHS_VideoCombine', 'inputs': {'images': ['127', 0]}},
        '207': {'class_type': 'VHS_VideoCombine', 'inputs': {'images': ['208', 0]}},
    }
    return {'input_node': '185', 'graph': configure_graph(graph),
            POLICY_KEY: {'version': 1, 'reference_seconds': 0.5, 'audio_steps': 20}}


def test_first_pass_saves_refined_audio_and_preserves_video_sampler():
    template = audio_template()
    original = copy.deepcopy(template)
    graph = render(template, 'dialogue', 10, [], 'test', stage='pass1')
    assert graph['127']['inputs']['av_latent'] == ['951', 0]
    assert graph['277']['inputs']['samples'] == ['127', 3]
    assert graph['951']['inputs']['steps'] == 20
    assert graph['951']['inputs']['seed'] == graph['9']['inputs']['noise_seed']
    assert graph['126']['inputs']['steps'] == 8
    assert graph['185']['inputs']['audio_mode'] == 'reference_only'
    assert '207' not in graph and '244' not in graph
    assert template == original


def test_second_pass_audio_uses_saved_latent_without_first_pass_sampling():
    graph = render(audio_template(), 'dialogue', 10, [], 'test', stage='pass2',
                   latents={'video': 'one_video.latent', 'audio': 'one_audio.latent'})
    assert graph['207']['inputs']['audio'] == ['279', 0]
    assert graph['279']['inputs']['samples'] == ['277', 0]
    assert graph['277']['inputs']['latent'] == 'one_audio.latent'
    assert graph['244']['inputs']['av_latent'] == ['278', 0]
    assert not {'10', '951', '950', '127', '12'} & graph.keys()


def test_short_reference_does_not_mutate_source():
    source = io.BytesIO()
    with wave.open(source, 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b'\x10\x00' * 16000)
    original = source.getvalue()
    source.seek(0)
    with short_reference(source, 0.5) as result:
        raw = result.read()
        chunks = {}
        offset = 12
        while offset + 8 <= len(raw):
            name, size = struct.unpack_from('<4sI', raw, offset)
            chunks[name] = raw[offset + 8:offset + 8 + size]
            offset += 8 + size + size % 2
        _, channels, rate, _, _, bits = struct.unpack_from('<HHIIHH', chunks[b'fmt '])
        assert len(chunks[b'data']) / (rate * channels * bits / 8) == 0.5
    assert source.getvalue() == original


def test_queue_only_shortens_audio_and_records_uploaded_names():
    source = io.BytesIO()
    with wave.open(source, 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b'\x10\x00' * 16000)
    content = {'voice': source.getvalue(), 'image': b'original image bytes'}
    uploaded = {}

    def upload(stream, name):
        uploaded[name] = stream.read()
        return name + '_returned'

    queue = SimpleNamespace(service=SimpleNamespace(store=SimpleNamespace(
        get=lambda key: io.BytesIO(content[key]))), remote=SimpleNamespace(upload=upload))
    assets = {key: SimpleNamespace(data={'media_key': key, 'checksum': key * 16})
              for key in content}
    refs = [{'slot': 'ref_audio_1', 'asset_id': 'voice', 'input_name': 'source.mp3'},
            {'slot': 'ref_image_1', 'asset_id': 'image', 'input_name': 'image.png'}]
    result = DramaQueue.upload_refs(queue, refs, assets, reference_seconds=0.5)
    assert result[0]['reference_seconds'] == 0.5
    assert result[0]['input_name'].endswith('_h3ref05.wav_returned')
    assert result[1]['input_name'].endswith('.png_returned')
    assert any(value == content['image'] for value in uploaded.values())
    assert all(value != content['voice'] for value in uploaded.values())


def test_short_reference_failure_is_explicit():
    with pytest.raises(ValueError, match='短参考副本生成失败'):
        with short_reference(io.BytesIO(b'not an audio file'), 0.5):
            raise AssertionError('Invalid reference must not be uploaded.')
