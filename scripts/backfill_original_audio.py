"""停播后按精确生成版本补齐原声推断；默认只预览，--apply写入并备份。"""
import argparse
import json
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import load, project_path
from backend.database import Database
from backend.original_audio import FIELDS
from backend.planning import Planning
from backend.storage import create_store


def run(config, apply=False, avatar_id=None, scene_id=None):
    database = Database(config)
    service = SimpleNamespace(db=database, store=create_store(config), lock=threading.RLock())
    try:
        with database.factory.begin() as db:
            if any(s.status in ('running', 'paused', 'pausing', 'ending', 'faulted')
                   for s in database.list(db, 'session')):
                raise ValueError('请结束会话后再补齐原声资料')
            rows = [a for a in database.list(db, 'asset') if a.status not in ('removed', 'failed') and a.data.get('object')
                    and (avatar_id is None or a.data.get('avatar_id') == avatar_id)
                    and (scene_id is None or a.data.get('scene_id', '') == scene_id)]
            before = [{'id': a.id, 'version': a.version,
                       'metadata': {k: a.data[k] for k in (*FIELDS, 'original_audio_evidence') if k in a.data}}
                      for a in rows]
            backup = None
            if apply:
                backup = project_path('data/backups') / ('原声补齐-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.json')
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_text(json.dumps({'before': before}, ensure_ascii=False, indent=2), encoding='utf-8')
            counts = Planning(service).backfill_audio(db, avatar_id, scene_id)
            after = [{'id': a.id, 'name': a.data.get('name', ''),
                      'metadata': {k: a.data.get(k) for k in FIELDS}} for a in rows]
            if backup:
                backup.write_text(json.dumps({'before': before, 'after': after, 'counts': counts},
                                            ensure_ascii=False, indent=2), encoding='utf-8')
            else:
                db.rollback()
        return {'applied': apply, 'counts': counts, 'backup': str(backup) if backup else None, 'items': after}
    finally:
        database.engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='config/config.local.json')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--avatar-id')
    parser.add_argument('--scene-id')
    args = parser.parse_args()
    result = run(load(args.config), args.apply, args.avatar_id, args.scene_id)
    # 仅报告计数和备份位置，不打印数据库连接信息或视频路径。
    print(json.dumps({k: result[k] for k in ('applied', 'counts', 'backup')}, ensure_ascii=False))
