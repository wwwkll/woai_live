"""P0探针：测量本地口型服务输出侧流式的吞吐、首包与缓冲欠载。

用法（项目根，使用业务项目.venv）：
    .venv/Scripts/python.exe scripts/lipsync_probe.py `
        --video C:\\models\\musetalk\\MuseTalk\\data\\video\\yongen.mp4 `
        --audio C:\\models\\musetalk\\MuseTalk\\data\\audio\\yongen.wav
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path

import av
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.lipsync import SegmentBuffer, FRAME_TICKS, BufferFull

FRAME_SECONDS = FRAME_TICKS / 48000.0


def read_stream(url, key, samples, errors):
    """后台读取/stream，记录累计字节与到达时间，不解析内容。"""
    headers = {'Authorization': 'Bearer ' + key} if key else {}
    start = time.monotonic()
    try:
        with httpx.Client(timeout=httpx.Timeout(30, connect=5)) as client:
            with client.stream('GET', url, headers=headers) as response:
                if response.status_code != 200:
                    errors.append(f'stream HTTP {response.status_code}')
                    return
                total = 0
                for chunk in response.iter_bytes(65536):
                    total += len(chunk)
                    samples.append((time.monotonic() - start, total))
    except Exception as exc:  # 探针只记录，不影响主流程判定
        errors.append('stream 读取失败：' + repr(exc))


def frame_count(path):
    with av.open(str(path)) as container:
        return sum(1 for _ in container.decode(video=0))


def simulate(frame_times, frames, startup_ms, capacity_ms):
    """按帧到达时间模拟启动门槛与容量，统计欠载与最大积压。"""
    if not frame_times:
        return {'underruns': 0, 'stall_seconds': 0.0, 'max_buffer_ms': 0}
    # 用SegmentBuffer判定启动门槛与容量；容量满时按背压处理，不丢帧。
    buffer = SegmentBuffer(startup_ms, capacity_ms)
    start = frames - 1
    for index in range(frames):
        try:
            buffer.push(FRAME_TICKS)
        except BufferFull:
            # 缓冲已满，生产者暂停拉流：该帧在消费后才会被读入，不影响播放判定。
            pass
        if buffer.ready:
            start = index
            break

    shift, underruns, total_stall, play_times = 0.0, 0, 0.0, []
    base = frame_times[start]
    for index in range(start, frames):
        due = base + (index - start) * FRAME_SECONDS + shift
        if frame_times[index] > due:
            stall = frame_times[index] - due
            underruns += 1
            total_stall += stall
            shift += stall
            due = frame_times[index]
        play_times.append(due)

    max_buffer = 0
    for offset, played_at in enumerate(play_times):
        arrived = sum(1 for value in frame_times[:start + offset + 1] if value <= played_at)
        max_buffer = max(max_buffer, arrived - offset)
    return {'underruns': underruns, 'stall_seconds': round(total_stall, 3),
            'max_buffer_frames': max_buffer, 'max_buffer_ms': max_buffer * 40,
            'started_at_s': round(base, 3), 'capacity_ms': capacity_ms}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--endpoint', default='http://127.0.0.1:8770')
    parser.add_argument('--video', required=True)
    parser.add_argument('--audio', required=True)
    parser.add_argument('--gfpgan', action='store_true')
    parser.add_argument('--api-key', default='')
    parser.add_argument('--startup-ms', type=int, default=1000)
    parser.add_argument('--capacity-ms', type=int, default=2000)
    parser.add_argument('--output', default=str(ROOT / 'data' / 'lipsync_probe.mp4'))
    args = parser.parse_args()

    endpoint = args.endpoint.rstrip('/')
    headers = {'Authorization': 'Bearer ' + args.api_key} if args.api_key else {}
    options = {'stream': True, 'gfpgan': args.gfpgan}
    begin = time.monotonic()
    with httpx.Client(timeout=httpx.Timeout(30, connect=5)) as client:
        response = client.post(endpoint + '/v1/jobs', headers=headers,
                               json={'video_path': args.video, 'audio_path': args.audio, 'options': options})
        if response.status_code != 202:
            raise SystemExit('提交失败：HTTP %s %s' % (response.status_code, response.text[:200]))
        job_id = response.json()['job_id']
        print('job', job_id, flush=True)

        samples, errors = [], []
        thread = threading.Thread(target=read_stream,
                                  args=(f'{endpoint}/v1/jobs/{job_id}/stream', args.api_key, samples, errors),
                                  daemon=True)
        thread.start()

        progress, state = [], None
        while True:
            state = client.get(f'{endpoint}/v1/jobs/{job_id}', headers=headers).json()
            progress.append((time.monotonic() - begin, state.get('progress'), state.get('status')))
            if state.get('status') in ('succeeded', 'failed', 'cancelled'):
                break
            time.sleep(0.5)
        if state.get('status') != 'succeeded':
            raise SystemExit('任务未成功：%s %s' % (state.get('status'), state.get('error')))
        thread.join(timeout=10)
        result = client.get(f'{endpoint}/v1/jobs/{job_id}/result', headers=headers)
        Path(args.output).write_bytes(result.content)
        metrics = state.get('metrics') or {}

    frames = frame_count(args.output)
    total = time.monotonic() - begin
    # 进度≈已渲染帧百分比，用采样点把每帧换算成到达时间。
    frame_times = []
    for index in range(frames):
        target = (index + 1) * 100.0 / max(1, frames)
        frame_times.append(next((t for t, value, _ in progress
                                 if value is not None and value >= target), total))

    summary = {
        'job_id': job_id,
        'status': state.get('status'),
        'total_seconds': round(total, 2),
        'frames': frames,
        'metrics_fps': metrics.get('fps'),
        'metrics_elapsed': metrics.get('elapsed'),
        'stream_ttfb_s': round(samples[0][0], 3) if samples else None,
        'stream_bytes': samples[-1][1] if samples else 0,
        'stream_seconds': round(samples[-1][0], 2) if samples else None,
        'simulate': simulate(frame_times, frames, args.startup_ms, args.capacity_ms),
        'stream_errors': errors,
        'output': args.output,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
