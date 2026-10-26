"""使用虚构资料显式调用真实LLM验收；只读模型配置和通用模板，不触发TTS/视频。"""
import argparse
import copy
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.adapters import DeepSeek, decision_messages
from backend.config import ROOT, load
from backend.database import Base, Entity, VideoGroup
from backend.planning import Brief, Planning, Turn
from backend.prompts import current
from backend.service import Service
from backend.schemas import Avatar


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default='config/config.local.json')
    parser.add_argument('--output', required=True)
    parser.add_argument('--synthetic', action='store_true', required=True, help='使用虚构验收资料，不读取正式人物、场景或素材目录')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if not output.is_relative_to(ROOT / 'data') or output.exists():
        raise ValueError('验收目录必须是data下尚不存在的新目录')
    output.mkdir(parents=True)
    source = Service(load(args.config))
    private = None
    planner = None
    records = []
    report = {'started_at': time.time(), 'scope': '真实模型；正式库只读；不启动直播/TTS/视频生成', 'results': []}
    original_request = DeepSeek.request_json
    label = 'live'

    def tracked_request(model, payload, response_limit=65536):
        if len(records) >= 10:
            raise ValueError('验收请求达到10次安全上限')
        entry = {'module': label, 'started_at': time.time(), 'request': payload}
        records.append(entry)
        try:
            result = original_request(model, payload, response_limit)
            entry['result'] = result
            return result
        except Exception as exc:
            entry['error_type'] = type(exc).__name__
            raise
        finally:
            entry['seconds'] = round(time.time() - entry['started_at'], 3)
            (output / 'requests.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')

    def save():
        report['call_count'] = len(records)
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    def step(name, action):
        try:
            value = action()
            report['results'].append({'name': name, 'passed': True, 'detail': value})
            print(name + ': PASS', flush=True)
            return value
        except Exception as exc:
            report['results'].append({'name': name, 'passed': False, 'error': str(exc) if isinstance(exc, ValueError) else type(exc).__name__})
            print(name + ': FAIL ' + type(exc).__name__, flush=True)
        finally:
            save()

    try:
        with source.db.transaction() as db:
            info = db.get(Entity, 'llm')
            if info.data.get('provider') != 'deepseek' or not info.data.get('key_ref'):
                raise ValueError('当前真实LLM未配置')
            config = copy.deepcopy(info.data)
            live_prompt = current(db, 'live')
            planning_prompt = current(db, 'planning')
            if args.synthetic:
                owner, scene_id = 'acceptance-avatar', ''
                avatar = Entity(id=owner, kind='avatar', parent=None, status='new', version=1,
                    created=time.time(), updated=time.time(), data=Avatar(name='虚构验收主持人',
                        persona='你是一位温和、清晰、善于倾听的中文直播主持人，回答简短实用，不虚构观众经历。').model_dump())
                selected = [Entity(id='acceptance-pose-A', kind='pose', parent=None, status='new', version=1,
                    created=time.time(), updated=time.time(), data={'avatar_id': owner, 'scene_id': '',
                        'name': '验收正面姿态', 'description': '',
                        'reference': {'key': 'sha256/'+'0'*64, 'checksum': '0'*64, 'size': 0}})]
                groups = []
                entities = [avatar, *selected, copy.deepcopy(info)]
                for prompt_id in ('prompt:live', 'prompt:planning'):
                    row = db.get(Entity, prompt_id)
                    if row:
                        entities.append(copy.deepcopy(row))
                catalog = [{'id': 'acceptance-speaking', 'name': '虚构说话待机', 'category': '普通说话',
                    'purpose': 'idle', 'emotions': ['平静', '安慰'], 'description': '正面小幅呼吸，供实时对口型。',
                    'start': selected[0].id, 'end': selected[0].id, 'reply_selectable': True,
                    'silent_selectable': True, 'videos': [{'id': 'acceptance-video', 'name': '虚构验收素材',
                        'duration': 3, 'speed_min': .9, 'speed_max': 1.1, 'enabled': True, 'status': 'available',
                        'allow_speech': True, 'reply_selectable': True, 'silent_selectable': True}]}]
                snapshot = {**copy.deepcopy(avatar.data),
                    'avatar_context': {'id': owner, 'name': avatar.data['name']},
                    'scene_context': {'id': '', 'name': '虚构验收房间', 'appearance': '灰色针织衫',
                        'background': '浅色墙面和木桌，固定机位'},
                    'pose_context': [{'id': selected[0].id, 'name': '验收正面姿态', 'description': '正面坐姿，双手放在桌面'}],
                    'actions': catalog}
                report['data_scope'] = '完全虚构验收数据；未读取或发送正式人物、人设、场景、素材目录；使用当前配置模型及通用系统规则。'
            snapshot.update(action_catalog_version=2, llm_system_prompt=live_prompt['content'],
                llm_input_budget_bytes=source.config['models']['llm'].get('input_budget_bytes', 32000))
            report.update(avatar_id=owner, avatar_name=avatar.data['name'], model=config['model'],
                live_prompt_version=live_prompt['prompt_version'], planning_prompt_version=planning_prompt['prompt_version'])
        DeepSeek.request_json = tracked_request
        model = DeepSeek(config['endpoint'], config['model'], source.vault.get(config['key_ref']))

        def live():
            text = '今天工作很累，心情有点低落。请先用一句话安慰我，再用一句话给一个今晚能做到的小建议，分成两段回复。'
            result = model.decide(text, snapshot, [])
            if result['decision'] != 'reply' or len(result['segments']) != 2:
                raise ValueError('真实直播回复没有按要求生成两段台词')
            return {'decision': result, 'text_only': True,
                    'context': json.loads(decision_messages(text, snapshot, [])[1]['content'])}
        step('直播真实回复与动作选择', live)

        private_config = copy.deepcopy(source.config)
        private_config['database'] = {'driver': 'sqlite', 'path': str(output / 'isolated.sqlite3')}
        private_config['storage'] = {'driver': 'local', 'local_root': str(output / 'objects')}
        private_config['cache']['root'] = str(output / 'cache')
        private = Service(private_config)
        private.simulation = False
        Base.metadata.create_all(private.db.engine)  # 仅新建的隔离验收库，不对正式库执行DDL。
        with private.db.transaction() as db:
            for g in groups:
                db.add(VideoGroup(**{k: copy.deepcopy(getattr(g, k)) for k in ('id', 'avatar_id', 'name', 'version', 'created', 'updated', 'data')}))
            db.flush()
            for r in entities:
                db.add(Entity(**{k: copy.deepcopy(getattr(r, k)) for k in ('id', 'kind', 'parent', 'status', 'version', 'created', 'updated', 'data', 'group_id')}))
        planner = Planning(private)
        pose_id = selected[0].id
        brief = Brief(avatar_id=owner, title='真实模型隔离验收', requirements='仅验收一个轻微点头的无对白直播底素材，不修改正式资料。',
                      pose_ids=[pose_id], purposes=['idle'], max_candidates=1, duration_min=5, duration_max=5)
        batch = planner.create(brief)

        def run_turn(mode, text, card_id=None):
            nonlocal label
            label = 'planning:' + mode
            planner.launch(batch['id'], Turn(text=text, mode=mode, card_id=card_id), 'verify-' + mode + '-' + str(time.time_ns()))
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                detail = planner.detail(batch['id'])
                if detail['batch']['status'] != 'working':
                    (output / ('planning-' + mode + '.json')).write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding='utf-8')
                    if detail['job']['status'] != 'completed':
                        raise ValueError(detail['job'].get('error', '策划失败'))
                    return detail
                time.sleep(.1)
            raise ValueError('隔离验收等待超时，未重发请求')

        step('策划读取当前资料并澄清缺项', lambda: run_turn('discuss', '先检查当前人设、场景与姿态文字，说明还缺什么；只讨论，不新增或修改条目。'))
        # 正式场景资料尚空；以下仅在隔离库使用明确的验收文字，不声称这些是实际画面。
        with private.db.transaction() as db:
            avatar = private.avatar(db, owner)
            fixture = {'appearance': '验收临时设定：奶油白针织上衣，深栗色中长发，保持人物身份与配饰不变。',
                       'background': '验收临时设定：室内浅色墙面、木桌，稳定柔和光照，固定正面中景机位。'}
            if scene_id:
                scene = db.get(Entity, scene_id)
                private.db.change(scene, {**scene.data, **fixture})
            else:
                private.db.change(avatar, {**avatar.data, 'legacy_scene': {**avatar.data.get('legacy_scene', {}), **fixture}})
            pose = db.get(Entity, pose_id)
            private.db.change(pose, {**pose.data, 'description': '验收临时定义：正面坐姿、双手自然放在桌面、目视镜头、嘴部放松闭合。'})
        report['planning_fixture'] = '仅隔离库补充明确的测试服装/场景/姿态文字；正式资料未改，未发送参考图片。'
        generated = step('策划真实生成与FL2VA校验', lambda: run_turn('recommend',
            '仅生成一条5秒轻微点头后回稳的待机素材。隔离验收场景与姿态文字已经明确，请返回完整首尾帧英文提示词及中文说明，无对白、无旁白、无演唱、无BGM。'))
        if generated and generated['cards']:
            card = generated['cards'][0]
            def edit():
                result = run_turn('edit_one', '只修改这一条：中文说明末尾加入“验收：小幅点头后停稳”；将英文动作幅度进一步减小，其余人物、场景、端点与时长不变。', card['id'])
                current_card = next(c for c in result['cards'] if c['id'] == card['id'])
                if (len(result['cards']) != len(generated['cards']) or current_card['script_revision'] <= card['script_revision']
                        or '验收：小幅点头后停稳' not in current_card['script']['group_description']):
                    raise ValueError('单条修改没有正确落实或产生重复条目')
                return result
            step('策划真实单条修改与历史保留', edit)
    finally:
        if planner:
            planner.shutdown()
        if private:
            private.shutdown()
            private.db.engine.dispose()
        source.shutdown()
        source.db.engine.dispose()
        DeepSeek.request_json = original_request
        report['finished_at'] = time.time()
        save()
    print('REPORT ' + str(output / 'report.json'), flush=True)


if __name__ == '__main__':
    main()
