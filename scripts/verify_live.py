"""显式调用真实服务验证工作台短回复；独占测试会话，默认使用真实音频设备。"""
import argparse
import json
import sys
import time
import uuid
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from backend.config import ROOT
from workbench.__main__ import Bridge, Frames
from workbench.ownership import PlayerOwner, PlayerBusy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=180)
    parser.add_argument('--software-clock', action='store_true')
    parser.add_argument('--text', default='你好，请只用一句简短的中文打个招呼。')
    parser.add_argument('--min-chunks', type=int, choices=range(1, 9), default=1)
    parser.add_argument('--settle-seconds', type=int, choices=range(0, 61), default=0)
    args = parser.parse_args()
    try:
        with PlayerOwner(ROOT / 'data/workbench.lock'):
            return run(args)
    except PlayerBusy as exc:
        print(str(exc), file=sys.stderr)
        return 1


def run(args):
    base = 'http://127.0.0.1:8765/api'
    boot = json.load(urllib.request.urlopen(base + '/bootstrap', timeout=5))
    headers = {'x-control-token': boot['token'], 'Content-Type': 'application/json',
               'Idempotency-Key': uuid.uuid4().hex}

    def call(path, method='GET', data=None):
        request = urllib.request.Request(base + path, headers=headers, method=method,
            data=None if data is None else json.dumps(data).encode())
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    if call('/sessions/current').get('session'):
        raise RuntimeError('请先结束已有会话，不替换其他正在运行的任务')
    if boot['simulation']:
        raise RuntimeError('该脚本仅验证明确配置的真实服务')
    session = call('/sessions/start', 'POST')
    app = QGuiApplication([])
    frames = Frames()
    bridge = Bridge(frames, args.software_clock)
    started, last, sent, idle_saved, speech_saved = time.monotonic(), None, False, False, False
    result = {'completed': False, 'clock_quality': 'simulation' if args.software_clock else 'estimated'}
    completed_at = None

    def progress(pts, quality):
        nonlocal speech_saved
        if bridge.task_id and pts > 4800 and not speech_saved:
            frames.image.save(str(ROOT / 'data/real-speech-frame.png'))
            speech_saved = True
            print('ACTUAL_FRAME', quality, 'pts', pts, flush=True)
    bridge.player.progress.connect(progress)

    def check():
        nonlocal last, sent, idle_saved, completed_at
        try:
            state = call('/sessions/current')
            if bridge.error:
                result['completed'] = False
                result['error'] = bridge.error
                print('PLAYER_ERROR', bridge.error, flush=True)
                app.quit()
                return
            if bridge.video.last is not None and not idle_saved and not bridge.task_id:
                frames.image.save(str(ROOT / 'data/real-idle-frame.png'))
                idle_saved = True
                print('IDLE_FRAME_OK', flush=True)
            if bridge.connection and idle_saved and not sent:
                call('/messages', 'POST', {'text': args.text})
                sent = True
                print('REAL_MESSAGE_SENT', flush=True)
            stages = (state['session']['status'] if state.get('session') else None,
                      state['current']['status'] if state.get('current') else None,
                      state['next']['status'] if state.get('next') else None)
            if stages != last:
                print('STAGE', round(time.monotonic() - started, 1), stages, flush=True)
                last = stages
            if sent:
                tasks = call('/records?kind=task&parent=' + session['id'])['items']
                if tasks and tasks[0]['status'] in ('completed', 'failed', 'skipped', 'cancelled'):
                    task = tasks[0]
                    result.update({k: task.get(k) for k in ('status', 'error', 'video', 'played_pts', 'clock_quality')})
                    result['media_chunks'] = len(task.get('media_chunks', []))
                    result['end_pts'] = task.get('plan', {}).get('end_pts')
                    result['completed'] = (task['status'] == 'completed' and speech_saved
                                           and result['media_chunks'] >= args.min_chunks)
                    if not result['completed']:
                        result['error'] = result.get('error') or '未完成播放或句段数未达到验证要求'
                        app.quit()
                    else:
                        if completed_at is None:
                            completed_at = time.monotonic()
                        if time.monotonic() - completed_at >= args.settle_seconds:
                            result['settled_seconds'] = args.settle_seconds
                            app.quit()
            if time.monotonic() - started > args.seconds:
                result['completed'] = False
                result['error'] = '验证超时：' + (bridge.error or '未完成真实播放')
                app.quit()
        except Exception as exc:
            result['completed'] = False
            result['error'] = str(exc)[:200]
            app.quit()

    timer = QTimer()
    timer.setInterval(500)
    timer.timeout.connect(check)
    timer.start()
    try:
        app.exec()
    finally:
        try:
            bridge.close()
        finally:
            current = call('/sessions/current').get('session')
            if current and current['id'] == session['id']:
                call('/sessions/end', 'POST')
    result['elapsed_seconds'] = round(time.monotonic() - started, 2)
    (ROOT / 'data/real-bridge-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print('RESULT', json.dumps(result, ensure_ascii=True), flush=True)
    return 0 if result['completed'] else 1


if __name__ == '__main__':
    sys.exit(main())
