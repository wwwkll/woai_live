"""剪映草稿生成的结构校验；不打开剪映，不代替真机兼容性验收。"""
import json

from backend.drama import jianying


def clips():
    return [
        {'file': 'C:/export/clips/S01.mp4', 'in': 0, 'duration': 2.5,
         'source_duration': 5.0, 'width': 704, 'height': 1280, 'text': '第一句'},
        {'file': 'C:/export/clips/S02.mp4', 'in': 0, 'duration': 3.0,
         'source_duration': 3.0, 'width': 704, 'height': 1280, 'text': ''},
    ]


def test_build_draft_writes_video_and_subtitle_tracks():
    draft = jianying.build_draft(clips(), width=704, height=1280, fps=25)
    assert draft['duration'] == 5_500_000
    assert draft['fps'] == 25.0
    assert draft['canvas_config'] == {'height': 1280, 'ratio': 'original', 'width': 704}
    assert [track['type'] for track in draft['tracks']] == ['video', 'text']
    video = draft['tracks'][0]['segments']
    assert video[1]['target_timerange'] == {'start': 2_500_000, 'duration': 3_000_000}
    assert draft['materials']['videos'][0]['width'] == 704
    assert draft['materials']['videos'][0]['duration'] == 5_000_000
    assert draft['materials']['texts'][0]['type'] == 'subtitle'
    assert len(draft['tracks'][1]['segments']) == 1
    assert len(draft['materials']['speeds']) == len(video)


def test_write_draft_creates_files(tmp_path):
    info = jianying.write_draft(tmp_path / 'jianying', clips(), '第01集', 704, 1280, 25)
    content = json.loads((tmp_path / 'jianying' / 'draft_content.json').read_text('utf-8'))
    meta = json.loads((tmp_path / 'jianying' / 'draft_meta_info.json').read_text('utf-8'))
    assert info['clips'] == 2 and content['duration'] == 5_500_000
    assert meta['draft_name'] == '第01集' and meta['tm_duration'] == 5_500_000
