"""基础设施配置；默认开发模式只读写项目自身目录。"""
import json
import os
import math
from pathlib import Path
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[1]


def project_path(value):
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def load(path=None, development=False):
    config = json.loads(project_path(path or 'config/config.example.json').read_text('utf-8'))
    if development:
        config['app']['mode'] = 'simulation'
        config['database'] = {'driver': 'sqlite', 'path': './data/development.sqlite3'}
        config['storage']['driver'] = 'local'
        config['storage']['local_root'] = './data/simulation/objects'
        config['cache']['root'] = './data/simulation/cache'
    validate(config)
    return config


def validate(config):
    from .comfy_runtime import settings as comfy_settings
    comfy_settings(config)
    budget = config['models']['llm'].get('input_budget_bytes', 32000)
    if type(budget) is not int or not 8192 <= budget <= 4194304:
        raise ValueError('models.llm.input_budget_bytes须为8192～4194304的整数')
    if type(config['models']['llm'].get('planning_tools_enabled', True)) is not bool:
        raise ValueError('models.llm.planning_tools_enabled须为布尔值')
    index_limit = config['logging'].get('event_index_limit_mb', 128)
    if type(index_limit) is not int or not 8 <= index_limit <= 4096:
        raise ValueError('logging.event_index_limit_mb须为8～4096的整数')
    planning_timeout = config['models']['llm'].get('planning_timeout_seconds', 120)
    if type(planning_timeout) is not int or not 30 <= planning_timeout <= 600:
        raise ValueError('models.llm.planning_timeout_seconds须为30～600秒的整数')
    drama = config.setdefault('drama', {})
    source_limit = drama.setdefault('source_max_chars', 2000000)
    if type(source_limit) is not int or not 100000 <= source_limit <= 50000000:
        raise ValueError('drama.source_max_chars须为100000～50000000的整数')
    package_bytes = drama.setdefault('review_package_bytes', 1200000)
    if type(package_bytes) is not int or not 100000 <= package_bytes <= 20000000:
        raise ValueError('drama.review_package_bytes须为100000～20000000的整数')
    admin_password = drama.setdefault('admin_password', '123456')
    if not isinstance(admin_password, str) or not admin_password.strip():
        raise ValueError('drama.admin_password须为非空字符串')
    counts={'imports':('max_batch_files','concurrency'),'scheduler':('candidate_limit','prepare_slots','render_ahead'),
            'logging':('queue_capacity',),'app':('port',),
            'media':('width','height','video_slots','audio_slots','fps_num','fps_den','sample_rate','channels',
                     'stride_alignment','control_frame_max_bytes','audio_block_ms','startup_buffer_ms',
                     'low_watermark_ms','device_submit_window_ms','video_stall_ms')}
    for group,keys in counts.items():
        for key in keys:
            if type(config[group][key]) is not int or config[group][key]<=0:
                raise ValueError(f'{group}.{key}须为正整数，不能使用布尔值或小数')
    if config['app']['port']>65535:raise ValueError('端口必须在1～65535内')
    if config['storage']['driver'] not in ('local','s3'):raise ValueError('不支持的存储后端')
    for group,keys in {'imports':('max_batch_files','max_file_mb','concurrency'),
                       'cache':('disk_limit_gb','frame_memory_limit_mb'),
                       'logging':('rotate_mb','file_retention_days','file_total_limit_mb','business_retention_days','queue_capacity','spool_limit_mb'),
                       'scheduler':('candidate_limit','message_ttl_seconds')}.items():
        for key in keys:
            value=config[group][key]
            if type(value) not in (int,float) or not math.isfinite(value) or value<=0:raise ValueError(f'{group}.{key}须为正数')
    if config['logging']['rotate_mb']>config['logging']['file_total_limit_mb']:raise ValueError('日志单文件上限不能超过总预算')
    for key,value in config['timeouts'].items():
        if type(value) not in (int,float) or not math.isfinite(value) or value<=0:raise ValueError('超时须为有限正数：'+key)
    c=config['choreography']
    c.setdefault('fit_speed_max',1.3)
    for key in ('speed_min','speed_max','fit_speed_max'):
        if type(c[key]) not in (int,float) or not math.isfinite(c[key]):raise ValueError('编排速度须为有限数值')
    if not .9<=c['speed_min']<=c['speed_max']<=1.1:raise ValueError('编排速度范围必须位于0.9～1.1且起止有序')
    if not 1.0<=c['fit_speed_max']<=2.0:raise ValueError('编排加速上限必须位于1.0～2.0')
    if c['fit_speed_max']<c['speed_max']:raise ValueError('编排加速上限不能低于常规速度上限')
    m = config['media']
    if m['stride_alignment']!=64 or m['control_frame_max_bytes']!=1048576:raise ValueError('v1固定64字节stride对齐与1MiB控制帧上限')
    if m['protocol_version'] != '1.0' or (m['fps_num'], m['fps_den']) != (25, 1):
        raise ValueError('仅支持媒体协议 1.0、25fps')
    if (m['pixel_format'], m['audio_format'], m['sample_rate'], m['channels'], m['audio_block_ms']) != ('BGRA8', 'PCM_S16LE', 48000, 1, 20):
        raise ValueError('媒体格式不兼容')
    for key in ('width', 'height', 'video_slots', 'audio_slots', 'pixel_budget_mb'):
        if not isinstance(m[key], int) or m[key] <= 0:
            raise ValueError(f'media.{key} 必须为正整数')
    stride = ((m['width'] * 4 + 63) // 64) * 64
    # 主环、完整3秒静音预备、两个显示副本；下一任务不预占像素。
    needed = stride * m['height'] * (m['video_slots'] + 75 + 2)
    if needed > m['pixel_budget_mb'] * 1024**2:
        raise ValueError('像素预算不足以容纳主环、静音预备和显示副本')
    if not 0 < m['low_watermark_ms'] < m['startup_buffer_ms'] <= min(m['video_slots'] * 40, m['audio_slots'] * 20):
        raise ValueError('启动门槛与媒体容量不一致')
    if not 1 <= config['scheduler']['prepare_slots'] <= 5:
        raise ValueError('准备位数量必须在1～5之间')
    if not 1 <= config['scheduler']['render_ahead'] <= 8:
        raise ValueError('渲染预取深度必须在1～8之间')
    db = config['database']
    if db['driver'] == 'sqlite':
        target = project_path(db['path'])
        if not target.is_relative_to(ROOT / 'data'):
            raise ValueError('开发数据库必须位于本项目 data 目录')
        if config['app']['mode'] != 'simulation':
            raise ValueError('SQLite 仅供明确的模拟模式')
    elif db['driver'] != 'mysql+pymysql' or db['database'] != 'woai_live':
        raise ValueError('只允许本项目独立 MySQL 数据库 woai_live')
    if config['app']['host'] not in ('127.0.0.1', 'localhost'):
        raise ValueError('MVP 控制服务只能绑定本机')
    return config


def env(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f'缺少环境变量 {name}')
    return value


def database_url(config):
    db = config['database']
    if db['driver'] == 'sqlite':
        path = project_path(db['path'])
        path.parent.mkdir(parents=True, exist_ok=True)
        return URL.create('sqlite', database=str(path))
    return URL.create(db['driver'], username=env(db['username_env']), password=env(db['password_env']),
                      host=db['host'], port=db['port'], database='woai_live', query={'charset': db['charset']})
