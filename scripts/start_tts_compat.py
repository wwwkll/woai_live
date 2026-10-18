"""用禁用权重mmap的方式启动已有Qwen3-TTS服务，不改第三方安装文件。"""
import argparse
import gc
import os
import runpy
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release-on-evict', action='store_true', help='切换口型模型时释放TTS，不保留CPU权重')
    parser.add_argument('service', type=Path, help='已有tts_service_fast.py的绝对路径')
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    service = args.service.resolve(strict=True)
    os.environ.setdefault('HF_DEACTIVATE_ASYNC_LOAD', '1')
    from qwen_tts import Qwen3TTSModel
    original = Qwen3TTSModel.from_pretrained

    def load(cls, *values, **options):
        options['disable_mmap'] = True
        return original(*values, **options)
    Qwen3TTSModel.from_pretrained = classmethod(load)
    sys.path.insert(0, str(service.parent))
    sys.argv = [str(service), *args.arguments]
    namespace = runpy.run_path(str(service), run_name='woai_tts_service')
    if args.release_on_evict:
        def evict(engine):
            with engine.lock:
                engine._release_all()
                gc.collect()
                namespace['torch'].cuda.empty_cache()
                return {'ok': True, 'state': engine.state, 'released': True}
        namespace['FastTTSEngine'].evict = evict
    namespace['main']()


if __name__ == '__main__':
    main()
