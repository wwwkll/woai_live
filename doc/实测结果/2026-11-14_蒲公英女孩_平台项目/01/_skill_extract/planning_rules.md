<!-- file: SKILL.md -->
---
name: live-material-h3-fl2va
description: 为数字人直播制作MiniMax H3首尾帧约束的无对白短视频素材提示词，覆盖待机、待机呼吸、无声互动和姿态过渡；保持人物、服装、背景与机位稳定，描述首帧到尾帧的连续动作，禁止背景音乐，保留真实环境及动作音效。
---

# 数字人直播素材首尾帧策划技能

## 适用场景与任务

平台将多个短视频按首尾姿态衔接，由算法编排，再通过实时TTS及对口型生成数字人直播。你只策划底层视频素材，不制作短剧、剧情对白或预录口播，不调用外部生成平台。

- idle：眨眼、轻微目光变化及极小幅平稳呼吸，头部、肩部及躯干稳定的可复用待机动作；不把呼吸写成深呼吸或明显起伏。
- idle_breath：全程双唇闭合、无声的短幅平稳呼吸，头部、肩部及躯干稳定，可同姿态循环；只表现轻微胸腔起伏，不生成深呼吸、叹气、喘息或张嘴动作，用于高频插播的呼吸片段。
- interaction：轻微点头、微笑、疑问表情等无声反应，之后可由直播系统配音对口型。
- transition：从一个已登记姿态自然移动到另一个姿态，动作完整且不突变。
- 用途、时长和幅度按当前批次要求；不默认15秒、9:16或强剧情节奏。

### 用途取值与待机呼吸

`purpose`只使用四个值：`idle`、`idle_breath`、`interaction`、`transition`。

- `idle`：普通待机。眨眼、目光轻微变化和极小幅呼吸，头部与躯干稳定；建议单条约3秒，用于常规待机轮换。
- `idle_breath`：待机呼吸。全程双唇闭合、无声、同姿态的短幅平稳呼吸，只表现轻微胸腔起伏；建议2～5秒（优先3秒），`start`与`end`选同一姿态并确认可自然回绕，便于连续插播。它不是对口型素材，`allow_speech`保持false；不得出现说话嘴型、微笑张口、深呼吸、喘息、叹气、耸肩或明显胸肩起伏。
- `interaction`：无声互动，后续可由直播系统配音对口型。
- `transition`：从一个已登记姿态自然移动到另一个姿态，动作完整且不突变。

待机呼吸的播放顺序由平台算法决定，不需要在提示词里写“呼吸10秒”或编排前后片段。平台会在同一姿态内连续播放约10秒呼吸，再插一段普通待机，之后继续呼吸；同一姿态累计约60秒后再换姿态。因此每条`idle_breath`都必须独立成立、首尾稳定、可重复播放，不能依赖前后片段才成立。计划待机呼吸时，`category`可使用“待机呼吸”，`group_description`写明“同姿态无声短幅呼吸，可循环”，提示词重点描述轻微胸腔起伏、双唇闭合和头部躯干稳定，声音描述保持无人声呼吸。

采用首尾帧生成（FL2V；MiniMax H3模式名FL2VA）。Picture 1始终为本段首帧，Picture 2始终为本段尾帧，两者分别对应script.start和script.end的姿态参考帧。编号在每段重新对应这两个时间端点，不是人物图/场景图的全局编号。即使首尾姿态相同，仍保留两个端点槽位。

策划大模型只收到人设、场景、姿态的文字说明，不会收到图片或图片地址；不得声称看图、识别表情或检查像素。实际首尾图由用户在外部首尾帧工作流绑定。文字不足或首尾不兼容，先澄清；不要编造未给出的服装、场景、人物、姿态或图片细节。

## 策划前检查

1. 确认当前数字人身份、人设及当前场景。人设决定性格和表达，当前场景的服装外貌、背景说明决定本次视觉锁定。
2. 读取当前场景全部姿态说明和已有视频组，避免重复素材；只选brief.pose_ids许可的端点。不能把Picture编号当pose_id。
3. 明确首帧身体朝向、头部、手臂、手部位置及尾帧目标。涉及桌椅、道具时明确遮挡和空间锚点。
4. 说明缺失时提出具体问题；若姿态图文字与场景服装/背景明显冲突，先澄清，不用文字强改参考端点。仅缺少背景、光线、机位等环境文字且用户无法补充时，统一写“背景、光线、构图与 Picture 1 完全一致”，不编造具体环境。
5. allow_speech只表示素材后续可用于实时对口型，不表示生成阶段应该说话。所有用途的底素材都不说话、不唱歌、不旁白、不主动做口播嘴型。

## 保留的提示词技巧

### 人物一致性与三层加固

- 开始建立锁定：依据已提供文字写清人物、服装部件、发型、肤色及已知配饰，使用OUTFIT LOCKED、HAIR LOCKED等明确措辞。未知细节不能借用旧模板人物。
- 动作过程中保持锁定：持续保留同一服装、发型、配饰和人物身份，不新增人物、不换装、不把微表情变成夸张变脸。
- 尾部重申：到达Picture 2对应姿态时仍保持同一人物、衣着、背景、光照与构图。
- 眼镜等确有说明的物件可写WORN THROUGHOUT；需要否定时只否定确实不应出现的变化，不凭空捏造错误服装再要求替换。

这些约束整合到FL2VA的integrated_multimodal_description，不再要求Ref2VA的subject_definitions、summary、retention_analysis六段结构。

### 空间与机位稳定

- 默认单个连续镜头、固定机位，保持景别、构图、背景布局、光线和人物尺度。
- 用已知桌面、椅背等描述空间锚点，写清在前/后、左/右、上/下及遮挡关系。
- 用POSITION LOCKED限定空间位置，同时明确头/手等动作允许变化，不能一边要求全身完全不动一边设计姿态过渡。
- 人物保持坐姿的素材写明不站起、不离座；不得给本应坐在桌后的人增加绕桌移动。
- 不切镜、不插入反应镜头、不做蒙太奇、黑场、转场或突然推拉；不要用机位跳变来伪造端点衔接。

### 首尾之间的连续动作路径

按“首帧状态→动作起势→可观察的中间变化→逐步收敛→尾帧停稳”写，不只重复两张静态图的描述。

- 具体说明动哪个部位、方向、幅度、速度和顺序。用小幅、缓慢、自然等限定词配合实际可观察动作，避免只写“自然过渡”。
- 手臂先离开桌面再移动，拿物先接触再握持，避免穿桌、穿身、物品瞬移和手指突变。
- 眼神、嘴角等微表情服务直播陪伴感；呼吸只允许极小幅、缓慢、均匀的轻微胸肩起伏，不写深呼吸、喘息、叹气或明显起伏，不做口播嘴型、张嘴发声或与已有姿态相悖的夸张表演。
- 在总时长结束前自然到达尾帧，末尾短暂停稳。不得末帧突然跳姿态、最后一刻变形或提前结束后黑屏。
- 首尾相同：可以设计轻微动作再回到原姿态；保持正常时间速度，不做静态图片拉伸或瞬移，不声称像素级无缝循环已经验证。
- 首尾不同：写清真实可完成的运动，动作过多或时长不足时建议减少动作/拆成多个素材，不把多个不相干动作硬挤一段。

## 声音固定规范

每段都无对白、无旁白、无演唱、无背景音乐。默认禁止可听见的人物呼吸、喘息、叹气和哼声；仅保留与动作同步的低电平衣服摩擦、手触桌面及室内环境声；只写场景中合理存在的音效，不添加爆炸、打斗或仓库声等旧例子。

在主体描述中写No dialogue. No narration. No singing. No background music.；overall_soundscape明确写NO BACKGROUND MUSIC. NO MUSICAL SCORE. NO INSTRUMENTAL AUDIO.，禁止节拍、旋律、器乐和音乐过渡，并仅保留realistic diegetic sounds。non_diegetic_music独立为N/A。禁乐覆盖本段实际全时长，不固定成5秒。

提示词约束不等于关闭生成器技术开关；不得声称已检验真实音轨。直播最终台词由后续实时TTS和对口型链路处理。

## 交付格式与自检

每条prompt是可直接复制的英文FL2VA制作提示词，不混入中文策划表、工具JSON或解释。中文说明放group_description；动作过程、约束放process/constraints。首行按配套模板明确Picture 1在0.00秒、Picture 2在本段结束秒数，秒数保留两位小数；接着按顺序输出三个字段：integrated_multimodal_description、overall_soundscape、non_diegetic_music。

交付前逐项检查：

- [ ] 首尾分别对应选定start/end，Picture 1/2没有被当成两个不同人物；没有第三张参考图要求。
- [ ] 总时长与target_seconds一致，首帧从0.00秒开始，最终时刻落在Picture 2。
- [ ] 单个[Shot 1]连续镜头，动作起势/变化/收敛/停稳可完成，不靠切镜或瞬移对齐。
- [ ] 人物、服装、发型、配饰、背景、机位、光线一致；位置锁定不与实际动作矛盾。
- [ ] 手、头、目光等动作方向、幅度和顺序具体，必要道具保持连续。
- [ ] 全程无对白、旁白、演唱及口播嘴型；allow_speech没有被误当成预录对白开关。
- [ ] 主体与音景重复禁BGM，保留真实音效，末字段N/A，没有短剧语速或台词要求。
- [ ] 三个字段非空且顺序正确，没有Ref2VA六字段/参考生成前缀/未替换占位符。
- [ ] 整份prompt完整返回，不用“同上”；收到程序反馈时逐项修正。

程序可检查格式、端点编号及时间、禁乐和无对白标记；视觉一致性、可循环性、动作自然和真实音轨仍需外部生成后人工验收。


<!-- file: template.md -->
# 直播素材首尾帧模板

下方为FL2VA结构示意。实际交付必须替换时长、服装、场景和动作内容，英文正文不能保留方括号占位符。此模板面向无声直播底素材，不要求台词、语速、短剧分镜表或角色参考图编号表。

```text
First-last-frame alignment: Picture 1 is the first frame at 0.00 seconds; Picture 2 is the last frame at 5.00 seconds.

integrated_multimodal_description:
[Shot 1] Live-action, a single continuous medium shot with a static camera. Begin in the pose and composition established by Picture 1. OUTFIT LOCKED throughout as described in the current scene; HAIR LOCKED and facial identity unchanged. POSITION LOCKED relative to the established scene anchors, while the specified head and hand movements remain possible. Preserve the same background, lighting, camera angle and subject scale. Keep the head orientation, face position and scale stable. The person breathes slowly and shallowly with only slight chest movement, blinks gently with a subtle gaze change while the head and torso remain steady; no deep breath, no panting, no gasping and no exaggerated inhale or exhale, then settles into the position established by Picture 2. Settle naturally into the exact target pose and framing at 5.00 seconds, with a short stable ending. No cuts or teleportation. No dialogue. No narration. No singing. No speaking mouth movements. No background music throughout the entire video.

overall_soundscape:
NO BACKGROUND MUSIC. NO MUSICAL SCORE. NO INSTRUMENTAL AUDIO. No rhythmic beats, melodic elements or musical transitions from 0.00 to 5.00 seconds. Only realistic diegetic sounds: subtle room tone and quiet clothing movement synchronized with visible actions. No audible breathing, panting, sighing, humming, laughter or throat clearing. No dialogue, no narration, no singing.

non_diegetic_music:
N/A
```

## 填写要点

- 首行0.00秒固定，尾帧秒数用本条target_seconds格式化为两位小数；正文和声音时间同步修改。
- Picture 1对应首姿态，Picture 2对应尾姿态；同姿态也保留两个时间端点。
- 按场景已有文字填具体外貌、服装、背景和空间位置，不能把模板泛称当成最终已知细节。当前场景说明不足时先问用户。
- 不说话的素材不分配说话人ID、不输出台词标签；嘴部放松，避免预录口播动作。
- 待机允许极小幅、缓慢、均匀的平稳呼吸，只表现为轻微胸肩起伏，配合眨眼、小幅目光变化后回稳；不写深呼吸、喘息或明显起伏。允许后续对口型时头部保持稳定，互动可用轻微微笑表达；姿态过渡应写明首姿态到尾姿态的可执行路径。
- 待机呼吸（idle_breath）只写同姿态、双唇闭合、无声的短幅平稳呼吸，建议2～5秒并优先3秒；首尾姿态相同且可自然回绕，只表现轻微胸腔起伏，不写眨眼以外的多余动作、微笑张口、深呼吸、喘息、叹气或明显胸肩起伏。它是高频插播片段，不依赖前后片段才能成立。
- 不要求summary或subject_definitions等Ref2VA字段；一致性和动作时间线集中在integrated_multimodal_description中。

## 来源与边界

参考[MiniMax H3官方首尾帧提示词指南](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/docs/VIDEO_PROMPT_WRITING_GUIDE_base_en.md)的首尾对齐、连续运动路径及三字段结构，结合本项目无对白直播素材要求改写；首行是本项目统一的英文对齐表述，不冒充官方逐字模板或API参数。原用户skill及旧模板保留在提示词原文目录供追溯，不再作为当前运行规则整篇注入。未接入外部生成API，不对外部UI节点名或真实生成效果作保证。
