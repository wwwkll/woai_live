"""本机低内存联调TTS：轻量HTTP前台，每条请求单独加载/退出模型子进程。"""
import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import uuid
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]


def worker(args):
    os.environ.setdefault('HF_DEACTIVATE_ASYNC_LOAD', '1')
    from qwen_tts import Qwen3TTSModel
    original = Qwen3TTSModel.from_pretrained
    def load(cls, *values, **options):
        options['disable_mmap'] = True
        return original(*values, **options)
    Qwen3TTSModel.from_pretrained = classmethod(load)
    sys.path.insert(0, str(args.service.parent))
    namespace = runpy.run_path(str(args.service), run_name='woai_tts_worker')
    request = namespace['TTSRequest'](**json.loads(args.request.read_text(encoding='utf-8')))
    engine = namespace['FastTTSEngine'](str(args.model), max_seq_len=1024)
    wav, rate, meta = engine.generate(request)
    args.output.write_bytes(namespace['wav_bytes'](wav, rate))
    args.meta.write_text(json.dumps(meta), encoding='utf-8')


def serve(args):
    import httpx
    import uvicorn
    from fastapi import FastAPI, HTTPException, Body, Request
    from fastapi.responses import Response
    app = FastAPI(title='Woai low-memory TTS test bridge')
    lock = threading.Lock()
    session = uuid.uuid4().hex
    cache = ROOT / 'data/cache/serial-tts'
    cache.mkdir(parents=True, exist_ok=True)

    def manager(path, values):
        with httpx.Client(trust_env=False, timeout=90) as client:
            response = client.post(args.gpu_manager + path, json=values)
            response.raise_for_status()
            return response.json()
    manager('/v1/gpu/handshake', {'owner': 'tts', 'session': session})

    @app.get('/health')
    def health():
        return {'status': 'ok', 'backend': 'serial_low_memory', 'sample_rate': 24000,
                'model_path': str(args.model), 'model_state': 'busy' if lock.locked() else 'unloaded'}

    @app.post('/v1/gpu/evict')
    def evict():
        if lock.locked():
            raise HTTPException(409, 'TTS子进程仍在生成')
        return {'ok': True, 'state': 'unloaded'}

    @app.post('/v1/tts')
    def tts(request: Request, values: dict = Body(...)):
        api_key = os.environ.get('TTS_API_KEY')
        if api_key and request.headers.get('authorization') != 'Bearer ' + api_key:
            raise HTTPException(401, '本地TTS鉴权失败')
        if not isinstance(values.get('text'), str) or not 1 <= len(values['text']) <= 1000:
            raise HTTPException(400, '文本长度须为1至1000字符')
        if values.get('response_format', 'wav') != 'wav':
            raise HTTPException(400, '低内存测试桥仅支持WAV')
        if not lock.acquire(blocking=False):
            raise HTTPException(429, '已有语音请求')
        leased = False
        try:
            lease = manager('/v1/gpu/acquire', {'owner': 'tts', 'session': session, 'wait_s': 60})
            if not lease.get('ok'):
                raise HTTPException(503, '未取得显存租约')
            leased = True
            with tempfile.TemporaryDirectory(prefix='tts-', dir=cache) as directory:
                root = Path(directory)
                payload, output, meta = root / 'request.json', root / 'speech.wav', root / 'meta.json'
                payload.write_text(json.dumps(values), encoding='utf-8')
                with (ROOT / 'data/tts-worker.log').open('ab') as log:
                    result = subprocess.run([str(args.python), str(Path(__file__).resolve()), '--worker',
                        '--service', str(args.service), '--model', str(args.model),
                        '--request', str(payload), '--output', str(output), '--meta', str(meta)],
                        stdout=log, stderr=log, timeout=110,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if result.returncode or not output.exists():
                    raise HTTPException(500, '语音子进程失败，见data/tts-worker.log，退出码' + str(result.returncode))
                info = json.loads(meta.read_text(encoding='utf-8'))
                headers = {'X-Voice': str(info['voice']), 'X-Audio-Seconds': str(info['audio_seconds']),
                           'X-RTF': str(info['rtf']), 'X-Backend': 'serial_low_memory'}
                for key in ('seed', 'voice_gender', 'voice_age', 'voice_accent'):
                    if info.get(key) is not None:
                        headers['X-' + key.replace('_', '-')] = quote(str(info[key]))
                return Response(output.read_bytes(), media_type='audio/wav', headers=headers)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, '语音子进程超过110秒')
        finally:
            try:
                if leased:
                    manager('/v1/gpu/release', {'owner': 'tts', 'session': session})
            finally:
                lock.release()
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--service', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--python', type=Path)
    parser.add_argument('--port', type=int, default=8771)
    parser.add_argument('--gpu-manager', default='http://127.0.0.1:8772')
    for name in ('request', 'output', 'meta'):
        parser.add_argument('--' + name, type=Path)
    args = parser.parse_args()
    args.service = args.service.resolve(strict=True)
    args.model = args.model.resolve(strict=True)
    if args.worker:
        worker(args)
    else:
        if not args.python:
            parser.error('前台模式须提供--python专用模型环境路径')
        args.python = args.python.resolve(strict=True)
        serve(args)


if __name__ == '__main__':
    main()
