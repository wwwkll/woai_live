"""直播无对白FL2VA交付检查；视觉及实际音轨仍需人工验收。"""
import re

FIELDS = ('integrated_multimodal_description', 'overall_soundscape', 'non_diegetic_music')


def errors(prompt, seconds=None):
    text = prompt.strip()
    issues = []
    lines = text.splitlines()
    alignment = re.fullmatch(r'First-last-frame alignment: Picture 1 is the first frame at 0\.00 seconds; Picture 2 is the last frame at (\d+\.\d{2}) seconds\.', lines[0] if lines else '')
    if not alignment:
        issues.append('首行须按首尾帧模板明确Picture 1=0.00秒首帧、Picture 2=实际结束秒数尾帧（两位小数）')
    elif float(alignment[1]) <= 0 or (seconds is not None and abs(float(alignment[1])-seconds) > .005):
        issues.append('首尾帧时间与target_seconds总时长不一致')
    if re.search(r'(?i)Picture\s*(?:[3-9]\d*|[12]\d+)', text):
        issues.append('首尾帧模式只允许Picture 1和Picture 2，不使用角色/场景多参考图')
    found = list(re.finditer(r'(?mi)^\s*([a-z_]+)\s*:', text))
    sections = {}
    for n, match in enumerate(found):
        key = match[1].lower()
        if key in sections:
            issues.append(f'{key}重复')
        sections[key] = text[match.end():found[n+1].start() if n+1<len(found) else len(text)].strip(' \r\n`')
    if [m[1].lower() for m in found] != list(FIELDS):
        issues.append('FL2VA只使用三个有序字段：'+', '.join(FIELDS)+'，不再使用Ref2VA六字段或分镜表')
    for key in FIELDS:
        if not sections.get(key):
            issues.append('缺少或为空：'+key)
    body = sections.get('integrated_multimodal_description', '')
    if not re.search(r'\[Shot 1\]', body, re.I) or re.search(r'\[Shot (?!1\])\d+\]', body, re.I):
        issues.append('直播首尾帧素材须为一个连续[Shot 1]，不得用多镜头跳切衔接')
    for marker in ('OUTFIT LOCKED', 'POSITION LOCKED', 'NO DIALOGUE', 'NO NARRATION', 'NO SINGING', 'NO BACKGROUND MUSIC'):
        if marker not in body.upper():
            issues.append('主体描述缺少：'+marker)
    if not all(re.search(r'(?i)Picture\s*'+str(n), body) for n in (1,2)):
        issues.append('主体动作路径须连接Picture 1与Picture 2并在尾帧停稳')
    if re.search(r'<d>|<Subject|\[reference generation\]', text, re.I):
        issues.append('不得输出对白标签、角色参考标签或参考生成前缀')
    if re.search(r'\b(?:says|speaks|sings|narrates|whispers|shouts)\s*[:"“]', body, re.I):
        issues.append('直播底素材不得包含说话、演唱或旁白内容')
    sound = sections.get('overall_soundscape', '').upper()
    for marker in ('NO BACKGROUND MUSIC','NO MUSICAL SCORE','NO INSTRUMENTAL AUDIO','DIEGETIC','NO DIALOGUE','NO NARRATION','NO SINGING'):
        if marker not in sound:
            issues.append('overall_soundscape缺少：'+marker)
    if sections.get('non_diegetic_music','').strip() != 'N/A':
        issues.append('non_diegetic_music必须单独为N/A')
    if re.search(r'\[(?:人物|具体|时长|动作|X\]|Y\])',text):
        issues.append('存在未替换的模板占位符')
    return issues


def mock_prompt(seconds):
    return f'''First-last-frame alignment: Picture 1 is the first frame at 0.00 seconds; Picture 2 is the last frame at {seconds:.2f} seconds.

integrated_multimodal_description:
[Shot 1] Live-action simulation only, a single continuous static medium shot. Start in Picture 1. OUTFIT LOCKED and POSITION LOCKED in the established scene while allowing the small head movement. Keep identity, hair, clothing, background, lighting and framing unchanged. The person breathes slowly and shallowly with only slight chest movement; no deep breath, no panting and no exaggerated inhale or exhale. The person will gently nod with small amplitude, then gradually settle into the target pose and framing in Picture 2 at {seconds:.2f} seconds. No cuts or teleportation. No dialogue. No narration. No singing. No speaking mouth movements. No background music throughout.

overall_soundscape:
NO BACKGROUND MUSIC. NO MUSICAL SCORE. NO INSTRUMENTAL AUDIO. No rhythmic beats or melodies throughout 0.00-{seconds:.2f} seconds. Only natural diegetic room tone and quiet clothing movement synchronized with actions. No audible breathing. No dialogue. No narration. No singing.

non_diegetic_music:
N/A'''
