"""把现有短剧目录一次性导入短剧平台。

用法：
  python scripts/import_drama.py --source "C:/Users/j/Documents/ChatGPT/短剧" --dry-run
  python scripts/import_drama.py --source "C:/Users/j/Documents/ChatGPT/短剧" --apply

导入内容：项目、集、文档与历史稿、规则知识、参考库字幕、角色、图片与声音素材、
第一集30段分镜与提示词。工作流JSON只记录路径、哈希和对象存储key，不修改ComfyUI。

媒体文件走现有内容寻址存储；asset.data 同时保留 source_path、media_key、checksum 和
storage_driver，以后切换 S3 时不需要改变业务字段。
"""
import argparse
import hashlib
import json
import mimetypes
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import load
from backend.database import Database, Entity
from backend.drama.service import DramaError, DramaService, now_iso
from backend.storage import create_store

RULE_FILES = {
    '创作规范/编剧要求与创作技巧.md': {'tasks': ['script'], 'priority': 1},
    '创作规范/躺赢宗的修仙生活-对白与喜剧结构精读.md': {'tasks': ['script'], 'priority': 1},
    '创作规范/分镜要求与自然表演.md': {'tasks': ['storyboard'], 'priority': 1},
    '创作规范/分镜与ComfyUI工作流生成规范.md': {'tasks': ['storyboard', 'prompt', 'workflow'], 'priority': 1},
    '提示词/剧本转分镜提示词.md': {'tasks': ['storyboard'], 'priority': 2},
}

# 历史稿里的创作规范和研究分析属于参考资料，不再作为规则注入。
ARCHIVED_SUMMARY_TYPES = {
    '编剧要求与创作技巧': '写作技巧',
    '躺赢宗的修仙生活-前十集喜剧结构分析': '故事情节',
    '躺赢宗的修仙生活-对白与喜剧结构精读': '写作技巧',
}

IMAGE_ASSETS = [
    {'path': '图片/角色/陆不懂设计图.png', 'type': '人物参考', 'name': '陆不懂基础制服设计图',
     'owner': '陆不懂', 'cat1': '角色定妆', 'tag': 'Picture 1',
     'input_name': 'duanju_ep01_v3/P1_lu_uniform.png',
     'desc': '陆不懂身份、基础制服及多视图。第一集绑定为 Picture 1，只参考同一人物的脸、发型与服装，不复制多视图排版。',
     'use': '第一集 Picture 1'},
    {'path': '图片/角色/路不懂外包保洁.png', 'type': '人物参考', 'name': '陆不懂保洁围裙版',
     'owner': '陆不懂', 'cat1': '角色定妆', 'tag': 'Picture 2',
     'input_name': 'duanju_ep01_v3/P2_lu_cleaner.png',
     'desc': '围裙、外包胸牌、拖把及多视图；无披风，灰米围裙套在基础制服外。第一集绑定为 Picture 2。',
     'use': '第一集 Picture 2'},
    {'path': '图片/场景/办公室1-南朝北拍摄.png', 'type': '场景', 'name': '办事处南朝北空景',
     'owner': '', 'cat1': '办事处', 'tag': 'Picture 3',
     'input_name': 'duanju_ep01_v3/P3_office_south_to_north.png',
     'desc': '南朝北主方向空景：东窗在画面右、西侧通道在左、终端在桌面物理东端。第一集绑定为 Picture 3。',
     'use': '第一集 Picture 3'},
    {'path': '图片/场景/办公室1-北朝南拍摄.png', 'type': '场景', 'name': '办事处北朝南空景',
     'owner': '', 'cat1': '办事处', 'tag': 'Picture 4',
     'input_name': 'duanju_ep01_v3/P4_office_north_to_south.png',
     'desc': '北朝南反方向空景，窗在画面左侧，入口在画面右后方；与南朝北空景核对空间，不叠加桌椅。第一集绑定为 Picture 4。',
     'use': '第一集 Picture 4'},
    {'path': '图片/角色/米小满设定图.png', 'type': '人物参考', 'name': '米小满设定图',
     'owner': '米小满', 'cat1': '角色定妆', 'tag': '', 'input_name': '',
     'desc': '米小满角色设定图；已有文件，非第一集参考，确认状态待核实。',
     'use': '非第一集输入'},
    {'path': '图片/角色/米小满Q版设计图.png', 'type': '人物参考', 'name': '米小满Q版设计图',
     'owner': '米小满', 'cat1': '角色定妆', 'tag': '', 'input_name': '',
     'desc': '米小满Q版设定图；已有文件，非第一集参考，确认状态待核实。',
     'use': '非第一集输入'},
    {'path': '图片/角色/深色机能夹克青年三视图.png', 'type': '人物参考', 'name': '深色机能夹克青年三视图',
     'owner': '其他青年', 'cat1': '角色定妆', 'tag': '', 'input_name': '',
     'desc': '已有候选三视图，未作为第一集参考，不替代陆不懂设计图。',
     'use': '候选素材'},
]

AUDIO_ASSETS = [
    {'path': '音频/声音/陆不懂.wav', 'type': '声音', 'name': '陆不懂声线',
     'owner': '陆不懂', 'cat1': '角色声音', 'tag': 'Audio 1',
     'input_name': 'duanju_ep01_v3/A1_lu_voice.wav',
     'desc': '成年青年男性，普通话，日常说话、自然气息；约7.04秒干净人声，无BGM、混响或其他人声。只参考音色，不搬样本原文。',
     'use': '第一集 Audio 1'},
    {'path': '音频/声音/系统终端.wav', 'type': '声音', 'name': '魔法终端声线',
     'owner': '魔法终端', 'cat1': '角色声音', 'tag': 'Audio 2',
     'input_name': 'duanju_ep01_v3/A2_terminal_voice.wav',
     'desc': '平静清楚的中文系统播报；约6.56秒干净人声，无BGM、提示音乐或混响；与青年男性声线明确区分。',
     'use': '第一集 Audio 2；第06、08段本段Audio 1使用此声线'},
    {'path': '音频/声音/师傅.wav', 'type': '声音', 'name': '师父声线',
     'owner': '师父', 'cat1': '角色声音', 'tag': '', 'input_name': '',
     'desc': '师父参考声线，约6.32秒；非第一集输入。', 'use': '非第一集输入'},
    {'path': '音频/声音/女 米小满.wav', 'type': '声音', 'name': '米小满声线',
     'owner': '米小满', 'cat1': '角色声音', 'tag': '', 'input_name': '',
     'desc': '米小满参考声线，约5.60秒；非第一集输入。', 'use': '非第一集输入'},
    {'path': '音频/声音/xiao shishu.wav', 'type': '声音', 'name': '小师叔候选声线',
     'owner': '小师叔', 'cat1': '角色声音', 'tag': '', 'input_name': '',
     'desc': '小师叔候选声线，约7.28秒；非第一集输入。', 'use': '非第一集输入'},
]

ROLES = [
    {'name': '陆不懂', 'kind': 'lead', 'voice': '陆不懂.wav',
     'desc': '修炼三百年、法术很有本事，却总觉得事情应该没那么难的异界青年；现任异界驻人间办事处代理主任。自信有依据，但判断常快一步；冒失体现为先动手，机灵会换办法，也会图省事。会弄出麻烦，也会真的把事情办成。',
     'appearance': '男性，外观27岁、183厘米，修长挺拔；偏长六边形脸，深茶褐虹膜、略窄杏眼，深墨褐短发，额前角色左侧一撮米白发束；角色右眼下有朱红细线断环，左眉外侧有小缺口，左嘴角自然稍高。',
     'costume': '暗青蓝短制服，角色右侧暖橙宽翻领、左侧暗青短立领；暖灰白内搭、炭灰直筒裤、深色短靴。',
     'tags': ['主任', '主角', '同脸分身']},
    {'name': '师父', 'kind': 'supporting', 'voice': '师傅.wav',
     'desc': '本事很大的年长剑修，日子过得随意，容易少交代半句话；核心特点是宝贝随手送、破烂当个宝。关键时能替徒弟收场，也会有疏忽和尴尬，不是无所不知的幕后操盘手。',
     'appearance': '男性，外观约68岁，修长挺拔、肩背舒展；银白长发束成简洁高髻，修整短白须，神情安静温和，有真实成熟骨相和自然年龄纹理。',
     'costume': '深青灰考究东方长袍，米白交领内层，窄旧铜色腰封。',
     'tags': ['师父']},
    {'name': '米小满', 'kind': 'supporting', 'voice': '女 米小满.wav',
     'desc': '女性仓鼠精，办事处财务，成年萌妹方向；聪明、记忆好、会精细算账，自身没有可用法力。缺少保护自己的力量，所以格外在意手里有什么、还剩多少；有强烈囤积欲，胆小却常抱着危险东西不肯松手，遇事会搬救兵、谈条件。',
     'appearance': '成年女性外形，外观约24岁、155厘米，小巧但比例明确是成年人；柔和略圆脸颊，栗棕齐下巴短发，深棕色眼睛。她是仓鼠精，但日常是人类女性外形，不画鼠耳、兽鼻、门牙、尾巴、毛发或爪子。',
     'costume': '暖米白衬衣、深青绿色短款职员外套，衣襟或口袋边有一处克制麦金色细节；深炭灰直筒长裤、深色简洁皮鞋，可配深棕色通勤斜挎包。',
     'tags': ['仓鼠精', '财务', '米小满']},
    {'name': '小师叔', 'kind': 'supporting', 'voice': 'xiao shishu.wav',
     'desc': '第四集起“小师叔出山”规划角色，当前不写台本。',
     'tags': ['小师叔']},
    {'name': '魔法终端', 'kind': 'system', 'voice': '系统终端.wav',
     'desc': '办公室里派活的魔法终端，声线平静清楚；第一集 Audio 2，屏幕朝向会被主任转到墙。',
     'tags': ['终端', '系统']},
    {'name': '接待分身甲', 'kind': 'double', 'voice': '陆不懂.wav',
     'desc': '陆不懂的同脸分身，负责接待；同款基础制服，无围裙无胸牌。',
     'tags': ['分身']},
    {'name': '报告分身乙', 'kind': 'double', 'voice': '陆不懂.wav',
     'desc': '陆不懂的同脸分身，负责写报告；同款基础制服，无围裙无胸牌。',
     'tags': ['分身']},
    {'name': '分身丙', 'kind': 'double', 'voice': '陆不懂.wav',
     'desc': '陆不懂的同脸分身；同款基础制服，无围裙无胸牌。',
     'tags': ['分身']},
    {'name': '保洁分身', 'kind': 'double', 'voice': '陆不懂.wav',
     'desc': '第28段由主任偷偷打响指新增的保洁分身，系同款保洁围裙；第29段起负责谈保洁费。',
     'tags': ['分身', '保洁']},
    {'name': '其他青年', 'kind': 'supporting', 'voice': '',
     'desc': '候选青年角色，仅登记三视图素材，暂未进入台本。',
     'tags': ['候选']},
]

EPISODES = [
    {'no': 1, 'title': '我复制了自己去上班，结果他们把我裁了',
     'duration': '136秒', 'intro': '分身反客为主、外包与保洁谈价。', 'status': 'final'},
    {'no': 2, 'title': '人收回来了，账还在',
     'duration': '', 'intro': '美女小号讨薪、同脸借款、主任自称分身躲债。', 'status': 'final'},
    {'no': 3, 'title': '师父说，他在进修',
     'duration': '', 'intro': '到监狱接财务、分身后手与新闻回收。', 'status': 'final'},
]

# 每集只保留两份主文档：剧本和分镜稿。源目录里的草稿、试稿和历史稿
# 按时间顺序收进 versions，不再各建一条项目文档。
EPISODE_DOCS = [
    {'no': 1, 'type': 'script', 'title': '第01集 · 剧本', 'status': 'final',
     'source': '正文/第一集-定稿.md',
     'versions': ['历史稿/第一集-最初认可稿.md',
                  '草稿/第一集-优化试稿-v1.md',
                  '草稿/第一集-优化试稿-v2.md']},
    {'no': 1, 'type': 'storyboard', 'title': '第01集 · 分镜稿', 'status': 'active',
     'source': '草稿/第一集-分镜稿-v3.md',
     'versions': ['草稿/第一集-分镜稿-v1.md', '草稿/第一集-分镜稿-v2.md']},
    {'no': 2, 'type': 'script', 'title': '第02集 · 剧本', 'status': 'final',
     'source': '正文/第二集-定稿.md',
     'versions': ['草稿/第二集-优化试稿-v1.md',
                  '草稿/第二集-优化试稿-v2.md',
                  '草稿/第二集-重写试稿-v1.md',
                  '历史稿/第二集-定稿-开场冷笑话增补前-2026-10-30.md',
                  '草稿/第二集-开场女头像催款-修改稿-v1.md',
                  '历史稿/第二集-黑网贷讨薪-结尾修改前-2026-10-31.md',
                  '历史稿/第二集-黑网贷讨薪-定稿前试稿-v1.md',
                  '历史稿/第二集-旧定稿-你没给分身留后门-2026-10-31.md']},
    {'no': 3, 'type': 'script', 'title': '第03集 · 剧本', 'status': 'final',
     'source': '正文/第三集-定稿.md',
     'versions': ['历史稿/第三集-定稿前试稿.md',
                  '草稿/第三集-优化试稿-v1.md',
                  '草稿/第三集-优化试稿-v2.md',
                  '草稿/第三集-重写试稿-v1.md',
                  '草稿/第三集-衔接修改稿-v1.md',
                  '草稿/第三集-衔接修改稿-v2.md',
                  '草稿/第三集-衔接修改稿-v3.md']},
]

# 项目文档只收业务资料，不把索引、制作过程包和自动化工作目录塞进项目详情。
PROJECT_DOCS = [
    {'type': 'operations', 'title': '项目总览', 'source': 'README.md', 'versions': []},
    {'type': 'world', 'title': '主角人设与世界观', 'source': '设定/主角人设与世界观.md',
     'versions': ['历史稿/主角人设与世界观-陆不懂补全前.md']},
    {'type': 'setting', 'title': '师父与财务 · 配角人设', 'source': '设定/师父与财务-配角人设.md',
     'versions': []},
    {'type': 'character_visual', 'title': '陆不懂 · 角色视觉设定', 'source': '设定/陆不懂-角色视觉设定.md',
     'versions': []},
    {'type': 'plot_plan', 'title': '剧情 · 开篇三集', 'source': '剧情规划/剧情-开篇三集.md',
     'versions': ['历史稿/开篇规划-第一集定稿前.md']},
    {'type': 'plot_plan', 'title': '后续剧情规划', 'source': '剧情规划/后续剧情规划.md',
     'versions': ['历史稿/后续规划-办事处职责明确前.md', '历史稿/后续规划-师父登场前.md']},
    {'type': 'plot_plan', 'title': '第四至六集 · 小师叔出山规划',
     'source': '剧情规划/第四至六集-小师叔出山-规划-v1.md', 'versions': []},
    {'type': 'operations', 'title': '工作流制作执行方案', 'source': '运营/工作流制作执行方案.md',
     'versions': []},
    {'type': 'operations', 'title': '直播、生产与验证计划', 'source': '运营/直播、生产与验证计划.md',
     'versions': []},
    {'type': 'operations', 'title': '目录整理记录', 'source': '项目管理/目录整理记录-2026-10-25.md',
     'versions': []},
    {'type': 'research', 'title': '市场、竞品与资料来源', 'source': '调研/市场、竞品与资料来源.md',
     'versions': []},
    {'type': 'research', 'title': '项目可行性与运营方案', 'source': '调研/项目可行性与运营方案.md',
     'versions': []},
    {'type': 'decision', 'title': '项目决策记录与待办', 'source': '项目管理/项目决策记录与待办.md',
     'versions': []},
    {'type': 'decision', 'title': '第三集 · 衔接修改稿审稿',
     'source': '项目管理/第三集-衔接修改稿-v1-审稿.md', 'versions': []},
]

SKIP_DIRS = ('work', '__pycache__')
SKIP_SUFFIXES = ('.zip', '.pyc', '.py')


def read_text(path):
    return path.read_text(encoding='utf-8')


def srt_seconds(value):
    clock = value.replace(',', '.').split(':')
    return int(clock[0]) * 3600 + int(clock[1]) * 60 + float(clock[2])


def parse_srt(text):
    """把 SRT 解析成参考库需要的起止时间与文本行。"""
    rows = []
    for block in re.split(r'\r?\n\s*\r?\n', text.lstrip('\ufeff').strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        index = 0 if '-->' in lines[0] else 1
        if index >= len(lines) or '-->' not in lines[index]:
            continue
        match = re.match(r'(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*'
                         r'(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})', lines[index])
        if not match:
            continue
        body = '\n'.join(lines[index + 1:]).strip()
        if body:
            rows.append({'start': srt_seconds(match.group(1)),
                         'end': srt_seconds(match.group(2)), 'text': body})
    return rows


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def relpath(source, path):
    return path.relative_to(source).as_posix()


def first_heading(text, fallback):
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('# '):
            return line[2:].strip()
    return fallback


def file_time(path):
    from datetime import datetime
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec='seconds')


def planned_documents(source):
    """按需求只生成集主文档和项目文档；草稿、试稿、历史稿合并为版本。"""
    plans = []
    for item in EPISODE_DOCS:
        main = source / item['source']
        if not main.is_file():
            continue
        plans.append({
            'episode_no': item['no'], 'type': item['type'], 'title': item['title'],
            'status': item['status'], 'source': item['source'],
            'versions': [rel for rel in item['versions'] if (source / rel).is_file()],
            'missing_versions': [rel for rel in item['versions'] if not (source / rel).is_file()],
        })
    for item in PROJECT_DOCS:
        main = source / item['source']
        if not main.is_file():
            continue
        plans.append({
            'episode_no': None, 'type': item['type'], 'title': item['title'],
            'status': 'active', 'source': item['source'],
            'versions': [rel for rel in item['versions'] if (source / rel).is_file()],
            'missing_versions': [rel for rel in item['versions'] if not (source / rel).is_file()],
        })
    return plans


def is_archived_rule(rel, name):
    return rel.startswith('历史稿/') and ('编剧要求' in name or '躺赢宗' in name)


def parse_storyboard(path):
    rows = {}
    for line in read_text(path).splitlines():
        if not line.startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) < 7 or not re.fullmatch(r'\d{2}', cells[0]):
            continue
        rows[int(cells[0])] = {
            'timecode': cells[1], 'duration': int(re.sub(r'\D', '', cells[2]) or 0),
            'shot': cells[3], 'action': cells[4], 'dialogue': cells[5], 'budget': cells[6],
        }
    return rows


def parse_reference_table(path):
    rows = {}
    for line in read_text(path).splitlines():
        if not line.startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) < 5 or not re.fullmatch(r'\d{2}', cells[0]):
            continue
        refs = []
        for item in cells[4].split(','):
            item = item.strip()
            if '→' not in item:
                continue
            global_tag, local_tag = [part.strip() for part in item.split('→', 1)]
            refs.append({'global': global_tag, 'local': local_tag})
        rows[int(cells[0])] = {
            'scene_count': cells[1], 'visible': cells[2], 'outfit': cells[3], 'refs': refs,
        }
    return rows


def parse_h3_prompts(path):
    text = read_text(path)
    pattern = re.compile(r'^## 第(\d{2})段，(\d+)秒\s*$', re.MULTILINE)
    matches = list(pattern.finditer(text))
    rows = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end():end]
        fence = re.search(r'```text\s*\n(.*?)\n```', block, re.DOTALL)
        prompt = fence.group(1).strip() if fence else ''
        refs = []
        for line in block.splitlines():
            if not line.startswith('|'):
                continue
            cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
            if len(cells) != 4 or cells[0] in ('全局素材', '---'):
                continue
            refs.append({'global': cells[0], 'local': cells[1],
                         'slot': cells[2], 'file': cells[3]})
        rows[int(match.group(1))] = {'duration': int(match.group(2)),
                                     'prompt': prompt, 'refs': refs}
    return rows


def workflow_files(directory):
    rows = {}
    pattern = re.compile(r'第一集-(\d{2})-(\d+)秒-人物锁定-v4\.json$')
    for path in sorted(directory.glob('*.json')):
        match = pattern.search(path.name)
        if match:
            rows[int(match.group(1))] = path
    return rows


class Importer:
    def __init__(self, database, db, store, source):
        self.db = db
        self.store = store
        self.source = source
        self.drama = DramaService(SimpleNamespace(db=database))
        self.project_id = ''
        self.episodes = {}
        self.assets = {}
        self.roles = {}
        self.image_assets = {}
        self.voice_assets = {}
        self.rules = {}
        self.report = {'documents': 0, 'segments': 0, 'prompts': 0, 'assets': 0,
                       'roles': 0, 'rules': 0, 'references': 0, 'skills': 0,
                       'workflows': 0, 'profiles': 0, 'skipped': []}

    # ---------------------------------------------------------------- 基础
    def extend(self, row, values):
        Database.change(row, {**row.data, **values})

    def blob(self, path, limit):
        with path.open('rb') as handle:
            stored = self.store.put(handle, limit)
        return {'media_key': stored['key'], 'checksum': stored['checksum'], 'size': stored['size']}

    # ---------------------------------------------------------------- 项目
    def project(self):
        row = Database.add(self.db, 'drama_project', {
            'name': '异界驻人间办事处',
            'desc': '原创奇幻喜剧短剧：陆不懂，外观27岁、修炼三百年的代理主任，法力强却容易冒进。异界的人和东西来到人间产生各种生活麻烦，他负责帮忙，也被卷入其中。',
            'format': '横屏',
            'settings': {
                'import_source': str(self.source),
                'imported_at': now_iso(),
                'aspect': '16:9',
                'platform': '抖音',
                'genre': '原创奇幻喜剧',
                'episode_seconds': '120-180',
                'storage_driver': 'local',
                'storage_root': 'data/objects',
                'object_storage_ready': True,
            },
        }, status='producing')
        self.project_id = row.id
        return row

    def episodes_create(self):
        for item in EPISODES:
            row = self.drama.create_episode(self.db, self.project_id, item)
            self.episodes[item['no']] = row['id']
        episode = self.drama._row(self.db, self.episodes[1], 'drama_episode')
        self.extend(episode, {
            'storyboard_doc': '草稿/第一集-分镜稿-v3.md',
            'prompt_doc': '提示词/第一集-H3全能参考提示词-v4.md',
            'workflow_version': 'v4',
            'workflow_dir': '正文/第一集/逐段人物锁定-v4',
            'aspect': '16:9',
            'bgm': False,
            'total_seconds': 136,
            'segment_count': 30,
        })

    # ---------------------------------------------------------------- 素材与角色
    def roles_create(self):
        """先建角色身份，素材校验需要角色名；图片和声音在素材导入后回填。"""
        for item in ROLES:
            row = self.drama.create_role(self.db, self.project_id, {
                'name': item['name'], 'kind': item['kind'], 'voice': item['voice'],
                'desc': item['desc'], 'appearance': item.get('appearance', ''),
                'costume': item.get('costume', ''), 'tags': item['tags'],
            })
            self.roles[item['name']] = row['id']
            self.report['roles'] += 1

    def assets_create(self):
        limit = 512 * 1024 * 1024
        for category in sorted({item['cat1'] for item in IMAGE_ASSETS
                                if item['type'] == '场景' and item['cat1']}):
            self.drama.create_scene_category(self.db, self.project_id, {'name': category})
        for item in IMAGE_ASSETS + AUDIO_ASSETS:
            path = self.source / item['path']
            if not path.is_file():
                self.report['skipped'].append({'path': item['path'], 'reason': '文件不存在'})
                continue
            stored = self.blob(path, limit)
            row = self.drama.create_asset(self.db, self.project_id, {
                'type': item['type'], 'name': item['name'], 'owner': item['owner'],
                'cat1': item['cat1'], 'desc': item['desc'],
                'use': item['use'], 'media_id': '',
            })
            self.extend(self.drama._row(self.db, row['id'], 'drama_asset'), {
                **stored,
                'source_path': item['path'],
                'source_sha256': stored['checksum'],
                'input_name': item.get('input_name', ''),
                'reference_tag': item.get('tag', ''),
                'storage_driver': 'local',
                'mime': mimetypes.guess_type(path.name)[0] or '',
            })
            self.assets[item['path']] = row['id']
            if item.get('tag'):
                self.assets[item['tag']] = row['id']
            if item['type'] == '人物参考':
                self.image_assets.setdefault(item['owner'], []).append(row['id'])
            if item['type'] == '声音':
                self.voice_assets[item['owner']] = row['id']
            self.report['assets'] += 1

    def roles_link(self):
        """素材导入后把参考图和音色回填到角色，避免重复上传同一份文件。"""
        for item in ROLES:
            row = self.drama._row(self.db, self.roles[item['name']], 'drama_role')
            values = {}
            refs = self.image_assets.get(item['name']) or []
            if refs:
                values['ref_images'] = refs
            voice_id = self.voice_assets.get(item['name'])
            if voice_id:
                values['voice_id'] = voice_id
            if values:
                self.drama.update_role(self.db, row.id, {'version': row.version, **values})

    # ---------------------------------------------------------------- 规则与参考
    def rules_create(self):
        """现行规范导入规则库并绑定项目；历史稿导入参考资料总结文档，不作为规则注入。"""
        for rel, meta in RULE_FILES.items():
            path = self.source / rel
            if not path.is_file():
                self.report['skipped'].append({'path': rel, 'reason': '文件不存在'})
                continue
            body = read_text(path)
            row = self.drama.create_knowledge(self.db, {
                'kind': 'rule', 'title': first_heading(body, Path(rel).stem),
                'body': body, 'scope': [self.project_id], 'tasks': meta['tasks'],
                'timing': 'before_write', 'read': 'full', 'priority': meta['priority'],
            })
            self.extend(self.drama._row(self.db, row['id'], 'drama_knowledge_item'), {
                'source_path': rel, 'source_sha256': hashlib.sha256(body.encode('utf-8')).hexdigest(),
                'source_type': '创作规范',
            })
            self.drama.bind_knowledge(self.db, self.project_id, {'knowledge_id': row['id']})
            self.rules[rel] = row['id']
            self.report['rules'] += 1

        for path in sorted((self.source / '历史稿').glob('*.md')):
            rel = relpath(self.source, path)
            if not is_archived_rule(rel, path.name):
                continue
            body = read_text(path)
            row = self.drama.create_knowledge(self.db, {
                'kind': 'reference', 'title': '【历史】' + first_heading(body, path.stem),
                'body': body, 'scope': [], 'tasks': ['reference'], 'timing': '',
                'read': 'full', 'priority': 2,
            })
            self.extend(self.drama._row(self.db, row['id'], 'drama_knowledge_item'), {
                'type': ARCHIVED_SUMMARY_TYPES.get(path.stem, '内容'), 'is_summary': True,
                'source_refs': [], 'bound_projects': [],
                'source_path': rel, 'source_sha256': hashlib.sha256(body.encode('utf-8')).hexdigest(),
                'source_type': '历史稿',
            })
            self.report['references'] += 1

    def references_create(self):
        directory = self.source / '调研' / '躺赢宗的修仙生活'
        if not directory.is_dir():
            return
        limit = 128 * 1024 * 1024
        for path in sorted(directory.glob('*.json')):
            meta = json.loads(read_text(path))
            stem = path.stem
            txt = directory / (stem + '.txt')
            srt = directory / (stem + '.srt')
            if not txt.is_file():
                continue
            body = read_text(txt)
            row = self.drama.create_knowledge(self.db, {
                'kind': 'reference', 'title': '原始字幕｜' + stem,
                'body': body, 'scope': [], 'tasks': ['reference'], 'timing': '',
                'read': 'full', 'priority': 2,
            })
            segments = parse_srt(read_text(srt)) if srt.is_file() else []
            captured = {
                'txt': {'source_path': relpath(self.source, txt),
                        'sha256': hashlib.sha256(body.encode('utf-8')).hexdigest()},
                'json': {'source_path': relpath(self.source, path), **self.blob(path, limit)},
            }
            if srt.is_file():
                captured['srt'] = {'source_path': relpath(self.source, srt), **self.blob(srt, limit)}
            self.extend(self.drama._row(self.db, row['id'], 'drama_knowledge_item'), {
                'type': '内容', 'segments': segments, 'is_summary': False,
                'source': {
                    'platform': 'bilibili', 'bvid': meta.get('bvid', ''),
                    'cid': meta.get('cid', ''), 'title': meta.get('title', ''),
                    'url': 'https://www.bilibili.com/video/' + meta.get('bvid', ''),
                    'pubdate': meta.get('pubdate', 0), 'mid': meta.get('mid', ''),
                },
                'captured': captured,
                'bound_projects': [],
            })
            self.report['references'] += 1

    # ---------------------------------------------------------------- 文档
    def documents_create(self, plans):
        for plan in plans:
            main_path = self.source / plan['source']
            body = read_text(main_path)
            versions = []
            for rel in plan['versions']:
                path = self.source / rel
                versions.append({'v': len(versions) + 1, 'time': file_time(path),
                                 'body': read_text(path), 'note': '导入：' + rel,
                                 'source_path': rel})
            versions.append({'v': len(versions) + 1, 'time': now_iso(), 'body': body,
                             'note': '导入基线', 'source_path': plan['source']})
            payload = {
                'project_id': self.project_id,
                'episode_id': self.episodes.get(plan['episode_no'], '')
                if plan['episode_no'] else '',
                'type': plan['type'], 'title': plan['title'], 'draft': body,
            }
            row = self.drama.create_document(self.db, payload)
            self.extend(self.drama._row(self.db, row['id'], 'drama_document'), {
                'versions': versions,
                'version_no': len(versions),
                'source_path': plan['source'],
                'source_paths': [*plan['versions'], plan['source']],
                'source_sha256': hashlib.sha256(body.encode('utf-8')).hexdigest(),
                'imported': True,
            })
            Database.change(self.drama._row(self.db, row['id'], 'drama_document'),
                            status=plan['status'])
            self.report['documents'] += 1
            for rel in plan['missing_versions']:
                self.report['skipped'].append({'path': rel, 'reason': '历史版本文件不存在'})

    # ---------------------------------------------------------------- 第一集分镜
    def segments_create(self):
        storyboard_path = self.source / '草稿' / '第一集-分镜稿-v3.md'
        prompt_path = self.source / '提示词' / '第一集-H3全能参考提示词-v4.md'
        table_path = self.source / '正文' / '第一集' / '逐段人物锁定-v4' / '分段人物与参考表.md'
        workflow_dir = self.source / '正文' / '第一集' / '逐段人物锁定-v4'
        if not all(path.is_file() for path in (storyboard_path, prompt_path, table_path)):
            raise DramaError('NOT_FOUND', '第一集分镜、提示词或参考表缺失')
        storyboard = parse_storyboard(storyboard_path)
        prompts = parse_h3_prompts(prompt_path)
        table = parse_reference_table(table_path)
        workflows = workflow_files(workflow_dir)
        limit = 128 * 1024 * 1024

        for no in range(1, 31):
            scene = storyboard.get(no, {})
            prompt_row = prompts.get(no, {})
            refs_row = table.get(no, {})
            duration = scene.get('duration') or prompt_row.get('duration') or 5
            intro = scene.get('shot', '')
            if scene.get('action'):
                intro = (intro + '：' if intro else '') + scene['action']
            refs = []
            slots = {}
            ref_map = []
            for item in refs_row.get('refs', []):
                asset_id = self.assets.get(item['global'])
                if not asset_id:
                    continue
                if asset_id not in refs:
                    refs.append(asset_id)
                slot = next((row['slot'] for row in prompt_row.get('refs', [])
                             if row['global'] == item['global']), '')
                if slot:
                    slots[slot] = asset_id
                slots[item['local']] = asset_id
                ref_map.append({**item, 'slot': slot, 'asset_id': asset_id})

            segment = self.drama.create_segment(self.db, self.episodes[1], {
                'no': no, 'duration': duration, 'intro': intro, 'refs': refs,
            })
            segment_row = self.drama._row(self.db, segment['id'], 'drama_segment')
            workflow = {}
            workflow_path = workflows.get(no)
            if workflow_path:
                stored = self.blob(workflow_path, limit)
                workflow = {
                    'version': 'v4', 'source_path': relpath(self.source, workflow_path),
                    'checksum': stored['checksum'], 'size': stored['size'],
                    'media_key': stored['media_key'], 'storage_driver': 'local',
                    'duration': duration,
                }
                self.report['workflows'] += 1
            self.extend(segment_row, {
                'shot': scene.get('shot', ''),
                'action': scene.get('action', ''),
                'dialogue': scene.get('dialogue', ''),
                'budget': scene.get('budget', ''),
                'timecode': scene.get('timecode', ''),
                'scene_count': refs_row.get('scene_count', ''),
                'visible': refs_row.get('visible', ''),
                'outfit': refs_row.get('outfit', ''),
                'ref_map': ref_map,
                'workflow': workflow,
                'source_doc': '草稿/第一集-分镜稿-v3.md',
            })

            prompt = self.drama.create_prompt(self.db, segment['id'], {
                'pid': 'A', 'intro': intro, 'prompt': prompt_row.get('prompt', ''),
                'refs': refs, 'slots': slots,
            })
            prompt_row_data = self.drama._row(self.db, prompt['id'], 'drama_prompt')
            self.extend(prompt_row_data, {
                'ref_map': ref_map,
                'source_doc': '提示词/第一集-H3全能参考提示词-v4.md',
                'workflow_version': 'v4',
            })
            self.drama.select_prompt(self.db, segment['id'], {'pid': 'A'})
            self.report['segments'] += 1
            self.report['prompts'] += 1

        global_files = ['全局参考与分段清单.json', '原始模板.json', '参数修改清单.json']
        global_meta = {}
        for name in global_files:
            path = workflow_dir / name
            if not path.is_file():
                continue
            stored = self.blob(path, limit)
            global_meta[name] = {
                'source_path': relpath(self.source, path), 'checksum': stored['checksum'],
                'size': stored['size'], 'media_key': stored['media_key'],
                'storage_driver': 'local',
            }
        episode = self.drama._row(self.db, self.episodes[1], 'drama_episode')
        self.extend(episode, {
            'workflow_global': global_meta,
            'reference_table_doc': '正文/第一集/逐段人物锁定-v4/分段人物与参考表.md',
        })

    def workflow_profile_create(self):
        """初始化内置 MiniMax 一采二采档案，页面和队列有统一的阶段说明。"""
        self.drama.create_workflow_profile(self.db, {
            'name': 'MiniMax 一采二采', 'model': 'minimax_h3',
            'stages': [{'stage': 'pass1', 'name': '一采'},
                       {'stage': 'pass2', 'name': '二采'}],
            'notes': '初始化内置档案；当前队列仍读取分镜登记的 v4 画布。',
        })
        self.report['profiles'] += 1

    # ---------------------------------------------------------------- 技能
    def skills_import(self):
        source = self.source / '提示词' / 'short-drama-h3-prompt'
        main = source / 'SKILL.md'
        if not main.is_file():
            self.report['skipped'].append({'path': '提示词/short-drama-h3-prompt', 'reason': '技能缺失'})
            return
        body = read_text(main)
        files = [{'name': path.relative_to(source).as_posix(), 'content': read_text(path)}
                 for path in sorted(source.rglob('*.md')) if path != main]
        row = self.drama.create_knowledge(self.db, {
            'kind': 'rule', 'type': 'skill', 'skill_id': source.name,
            'title': first_heading(body, source.name), 'body': body,
            'scope': [self.project_id], 'tasks': ['storyboard', 'prompt', 'workflow'],
            'timing': '按需参考', 'read': 'full', 'priority': 1, 'files': files,
        })
        self.drama.bind_knowledge(self.db, self.project_id, {'knowledge_id': row['id']})
        self.report['skills'] += 1


def collect_skipped(source, report, imported):
    for path in sorted(source.rglob('*')):
        if not path.is_file():
            continue
        rel = relpath(source, path)
        parts = Path(rel).parts
        suffix = path.suffix.lower()
        if suffix == '.md':
            if rel in imported or rel == 'AGENTS.md':
                continue
            if rel.startswith('提示词/short-drama-h3-prompt/'):
                reason = '技能文件，已导入规则库的 skill 条目'
            elif rel.startswith('work/'):
                reason = '历史自动化工作目录'
            elif rel.endswith('README.md'):
                reason = '索引文件，不进入项目文档'
            elif rel.startswith(('正文/', '草稿/', '历史稿/')):
                reason = '已合并为集文档历史版本'
            else:
                reason = '未列入项目文档分类'
            report['skipped'].append({'path': rel, 'reason': reason})
            continue
        if parts and parts[0] in SKIP_DIRS:
            report['skipped'].append({'path': rel, 'reason': '历史自动化脚本或缓存'})
            continue
        if suffix in SKIP_SUFFIXES:
            report['skipped'].append({'path': rel, 'reason': '非业务内容'})
            continue
        if suffix == '.json' and not rel.startswith('调研/躺赢宗的修仙生活/'):
            report['skipped'].append({'path': rel, 'reason': '工作流或测试JSON，已保留源文件'})
        elif suffix in ('.srt', '.txt') and not rel.startswith('调研/躺赢宗的修仙生活/'):
            report['skipped'].append({'path': rel, 'reason': '未归类文本'})
        elif suffix in ('.png', '.wav') and not any(
                item['path'] == rel for item in IMAGE_ASSETS + AUDIO_ASSETS):
            report['skipped'].append({'path': rel, 'reason': '未登记素材'})


def run(args):
    source = Path(args.source).resolve()
    if not source.is_dir():
        raise SystemExit('迁移目录不存在：' + str(source))
    if not (source / 'README.md').is_file():
        raise SystemExit('迁移目录缺少 README.md，不能确认是短剧目录')

    config = load(args.config, args.simulation) if args.config else load(None, development=args.simulation)
    db = Database(config)
    plans = planned_documents(source)
    imported = set(RULE_FILES)
    for path in (source / '历史稿').glob('*.md'):
        rel = relpath(source, path)
        if is_archived_rule(rel, path.name):
            imported.add(rel)
    for plan in plans:
        imported.add(plan['source'])
        imported.update(plan['versions'])
    try:
        if not args.apply:
            counts = {'md': 0, 'images': 0, 'audio': 0, 'reference': 0}
            for path in source.rglob('*'):
                if path.is_file() and path.suffix.lower() == '.md':
                    counts['md'] += 1
                elif path.is_file() and path.suffix.lower() == '.png':
                    counts['images'] += 1
                elif path.is_file() and path.suffix.lower() == '.wav':
                    counts['audio'] += 1
            counts['reference'] = len(list((source / '调研' / '躺赢宗的修仙生活').glob('*.json')))
            print(json.dumps({
                'dry_run': True, 'source': str(source), 'counts': counts,
                'documents': len(plans),
                'document_plan': [{'type': item['type'], 'title': item['title'],
                                   'episode_no': item['episode_no'],
                                   'source': item['source'],
                                   'versions': len(item['versions']) + 1}
                                  for item in plans],
            }, ensure_ascii=False, indent=2))
            return

        store = create_store(config)
        with db.transaction() as session:
            existing = [row for row in db.list(session, 'drama_project')
                        if row.data.get('settings', {}).get('import_source') == str(source)]
            if existing and not args.reset:
                raise SystemExit('该目录已经导入；如需重导，请加 --reset（会清空全部 drama_* 数据）')
            if args.reset:
                from sqlalchemy import delete
                session.execute(delete(Entity).where(Entity.kind.like('drama_%')))
                session.flush()

            importer = Importer(db, session, store, source)
            importer.project()
            importer.episodes_create()
            importer.roles_create()
            importer.assets_create()
            importer.roles_link()
            importer.rules_create()
            importer.references_create()
            importer.documents_create(plans)
            importer.segments_create()
            importer.workflow_profile_create()
            importer.skills_import()
            collect_skipped(source, importer.report, imported)
            report = {'project_id': importer.project_id,
                      'episodes': importer.episodes, **importer.report}
            print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        db.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description='把现有短剧目录导入平台')
    parser.add_argument('--source', required=True, help='短剧目录绝对路径')
    parser.add_argument('--config', default='config/config.local.json', help='配置文件')
    parser.add_argument('--simulation', action='store_true', help='使用模拟数据库与本地存储')
    parser.add_argument('--apply', action='store_true', help='实际写入，缺省只做预览')
    parser.add_argument('--reset', action='store_true', help='先清空全部 drama_* 数据再导入')
    args = parser.parse_args()
    run(args)


if __name__ == '__main__':
    main()
