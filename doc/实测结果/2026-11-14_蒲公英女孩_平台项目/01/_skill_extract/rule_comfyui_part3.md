案例：

- 错误写法：35字台词塞进5秒，再补写“他说得很快”。实际朗读约需8—10秒。
- 可用写法：按两句分到两个镜头，或拆成两组；组内标明每句所在秒数，气口处标pause。
- 判断依据：挤词会让口型、停顿和表演一起变形；字数除以可用说话时间才是可执行预算。

### 24.6 声音分层与无BGM

1. 分三层写：本组对白与合法非语言发声；必须与画面同步的事件音效；后期统一铺设的连续底声与配乐。
2. 生成提示词只写前两层。配乐、海声、蝉鸣、车流、城市人声、人员嘈杂、机器运行声、雨底声、环境白噪音只进后期声音计划，不写成模型本组应生成的声音。
3. 无BGM执行三层约束：`overall_soundscape`写明NO BACKGROUND MUSIC、NO MUSICAL SCORE、NO INSTRUMENTAL AUDIO及禁止区间；`non_diegetic_music`只写`N/A`；`summary`再次声明本段无背景音乐。纯环境段按 B 方案改用官方语气的显式静音请求：`Complete silence throughout; no ambient bed is generated in this pass.`；三层否定表述不再作为纯环境段的唯一写法。
4. 同一连续同步事件必须收在同一生成组内：汽车发动到驶离、魔法、打雷、碰撞、落水、开门等；不得A组发动、B组驶离。组内可切镜，声音连续。
5. 超过单段上限时先重排分镜与镜头，把事件并进一次生成；仍无法闭合时才在声音自然断点拆，并写明连续音源与接点。重排后的镜头、生成组和段块按新顺序重新编号，不沿用原编号，未重排的段保持原号。
6. 事件音效按完整事件设计声画时间，起点、接触峰值与衰减与动作同步；不跨组重演同一次碰撞或启动。
7. 纯环境声组按第19节执行：不写正在说、刚说完、准备开口等正向发声语义。

案例：

- 错误写法：`overall_soundscape: cicadas, wind, leaves, soft music.`既让模型生成后期底声，又引入了音乐。
- 可用写法：`Synchronised diegetic sound: the turn of a page in Shot 1. NO BACKGROUND MUSIC... Cicadas and wind are added later in post.`
- 判断依据：底声与配乐由后期连续铺设，生成段只负责对白与同步事件声；文字约束不是硬关闭，出片仍要听。

### 24.7 参考图只接本组实际需要

1. 只接本组实际入画的人物、当前机位可用的环境、本组实际使用的声音或视频。未入画人物、其他机位空景、全片素材一律不接。
2. 用户或项目已确认无图方案时，如实写`No face reference picture is bound`或`No background reference picture is bound`，用文字写清外观与环境；素材缺项时留空并建需求，不得用无参考图默认放行，也不得伪造`<Picture N>`。
3. 提示词中每个`<Picture N>`/`<Audio N>`必须与`ref_image_N`/`ref_audio_N`实际指向一一对应。只改文字不改槽位不算完成。
4. 参考图与当前取景方向冲突时换用同源且适配的图；没有适配图时移除冲突参考，完整写出本镜实际可见环境。

案例：

- 错误写法：`<Subject 1> in <Picture 1>`，但本组只传入两张人物图，环境图未上传，仍按Picture 3引用。
- 可用写法（项目已确认无图）：`No background reference picture is bound; the visible background is a shaded path receding among smaller trees.`
- 判断依据：引用未绑定素材会让模型猜测画面；只有确认无图才可用文字条件，缺项先留空并建需求。

### 24.8 动作与道具为内容服务

1. 每个动作和道具回答它改变了什么信息、关系、权力、风险或情绪。删掉不影响内容，就不写。
2. 只从人物当前任务、场景已有物件、作品已建立的细节中选择。不得随机塞茶杯、橘子、钥匙、药瓶、协议这类通用道具。
3. 道具状态写清由谁、哪只手持有，或已放在何处；不得为保持连续而在本组重演递接。
4. 环境细节只在承担信息、反差、纵深或气氛时保留；不按清单补齐前景中景远景。

案例：

- 错误写法：`他拿起桌上的橘子剥开，说“我可没空”。`原稿没有橘子，剥橘子也不改变这场的信息。
- 可用写法：`他把书往自己这边压了半寸，视线从她脸上移回书页。`拒绝时身体没有走，信息落在“嘴硬、人不走”。
- 判断依据：道具和动作要承担内容；装饰性动作会把注意力从台词和关系上带走。

### 24.9 交付前检查

1. 遮住前后文，只读本组提示词，能否说出地点、光向、天气、人物参考相位、干湿、持物、动作、台词、声音、内部切点、起止状态。
2. 全片检索“见”“同上”“延续”“保持一致”“参照”“照旧”，凡指向别处的一律改写。
3. 台词与剧本逐句对照，字数、语速、气口可算；镜头时长相加等于组时长。
4. 声音三层分开；无BGM三层齐全；纯环境声组没有正向发声暗示。
5. 确认无图方案才写“无参考图”；素材缺项留空并建需求，参考标签与实际槽位一一对应。
6. 每个动作、道具能说出用途；组首接住前组组末，没有重演。

### 24.10 完整案例：盛夏2 第01集场一 G02

素材清单（示例中素材均未响应）：

| 所需素材 | 用途 | 实际槽位 | 真实标签 | 状态 |
|---|---|---|---|---|
| 夏海人物图（常服相位） | 身份与参考相位 | 空 | — | missing（需建素材需求） |
| 未晴人物图（白裙相位） | 身份与参考相位 | 空 | — | missing（需建素材需求） |
| 树林内部空景（当前机位） | 环境参考 | 空 | — | missing（需建素材需求） |
| 夏海声线 | 音色参考 | 空 | — | missing（需建素材需求） |
| 未晴声线 | 音色参考 | 空 | — | missing（需建素材需求） |

组卡（Prompt C 十六项）：

| 字段 | G02 |
|---|---|
| 生成组 ID | G02；包含 S04、S05；10 秒 |
| 关联分镜 ID | 场一 S04（0—5 秒）、S05（5—10 秒） |
| 目标时长 | 10 秒整数；建议 5 秒以内，本组因两镜连续问答放宽到 10 秒 |
| 输入参考素材 | 见上方素材清单：全部 missing，槽位留空并建需求；提示词暂按文字条件示例 |
| 场景空间约束 | 树林内部，午后；落叶与短草；画左粗树，背景小路向右延伸；光从右上方叶隙落下；空气湿热，微风；两人出画方向向右 |
| 起始画面 | 他坐树旁低位，书在膝上，右手压书页，视线在书上；她站画右两步，正面略侧对他 |
| 人物初始姿态 | 他坐、背靠树干、面向画右；她站、身体正对他；两人相距两步 |
| 人物动作顺序 | 她问→他抬头愣一下→反问；她弯眼笑→前倾半寸→说完；他保持坐姿，手不离书页 |
| 表演与情绪变化 | 她主动、兴奋；他被打断、戒备；到组末仍未放松，视线回到书 |
| 环境运动 | 叶隙光斑轻微移动；微风轻动她的发梢和裙摆；不写蝉鸣、风底声 |
| 摄影机运动 | 固定；S04 过肩中近景，S05 双人近景；5 秒处切 |
| 台词与音频策略 | 她：“你就是夏海吗？”；他：“你是谁？”；她：“你妈妈给了我地址，让我来找你一起玩。”；现场对白＋翻页、衣料声；蝉鸣、风、叶响后期 |
| 结束画面 | 他仍坐，手压书页，视线回到书；她站定，身体前倾半寸 |
| 结束姿态 | 他坐姿未变；她站姿前倾 |
| 下一组衔接方式 | G02→G03：反应切＋声音连续；G03 组首接他仍未答应、手在书页 |
| 剪辑建议 | 5 秒处从过肩中近景切双人近景；组内不切空镜；台词不跨切点截断 |

声音清单（G02）：

| 声音 ID／Audio 标签 | 用途 | 起止秒 | 与对白重叠段 | 优先级 | 生成提示词 | 能否后期补 |
|---|---|---|---|---|---|---|
| SND1／— | 对白 | 00:00.000—00:09.500 | — | P0 | 两句中文台词，按台词字段逐字生成 | 不能（口型同步） |
| SND2／— | 同步事件声 | 00:00.000—00:09.500 | 与 SND1 在 1.8—3.0 秒、6.0—9.0 秒重叠 | P1 | 翻页、衣料轻响 | 能，有条件 |
| SND3／— | 后期环境底声 | 00:00.000—00:10.000 | 无 | P2 | 后期，不进模型 | 能 |

段块（本场基线与 G02 增量合并后的完整段块；仅作展开示例）：

```text
组号：G02
包含镜：S04、S05
总时长：10 秒
环境：树林内部，午后；地面是落叶与短草；画面左一棵粗树，背景是向右延伸的林间小路；光从画面右上方叶隙落下，斑光落在书页和他侧脸；空气湿热，微风。
人物：夏海（C1）——灰褐连帽外套、米白 ringer T、深灰工装裤；干燥；坐树旁低位，书在膝上，右手压书页；未晴（C2）——白吊带长裙、栗红棕长卷发、右侧两片金色扇形发夹、金币吊坠；干燥；站画面右两步，正面略侧对他。
动作：0—5 秒 S04，她问“你就是夏海吗？”，他抬头愣一下，反问“你是谁？”；5—10 秒 S05，她弯起眼睛笑，说“你妈妈给了我地址，让我来找你一起玩。”，身体前倾半寸；他保持坐姿，手不离书页。
声音：对白现场；翻页声随画面；蝉鸣、风、叶响后期铺。
内部切点：5 秒处，从过肩中近景切到双人近景。
组首状态：他坐，手压书页，视线在书上；她站画右。
组末状态：他仍坐，手压书页，视线回到书；她站定，身体前倾半寸。
不要：不要加第三人；不要加她歪头卖萌；不要加他叹气；不要用慢动作；不要切到空镜。
```

对应提示词（本组素材尚未响应：素材表缺项留空并建需求；以下只作文字条件示例，不提交生成）：

```text
subject_definitions:
<Subject 1> is Xia Hai — face reference pending; text-defined for this draft. Short neat black hair, clean eyebrows, guarded eyes, lean build. POSITION LOCKED: seated on the ground at the base of the thick tree at frame left, back against the trunk, a book resting on his knees, his right hand pressing the open page. He does not stand or leave the tree in this segment. Voice: clear young male voice, low and reluctant. (S1)
<Subject 2> is Wei Qing — face reference pending; text-defined for this draft. Chestnut-brown long wavy hair, two gold fan-shaped clips on the right side, a small coin pendant at her collarbone. POSITION LOCKED: standing two steps to frame right, body facing him at a slight three-quarter angle, not facing the camera. Voice: bright young female voice, quick and unguarded. (S2)
<Subject 3> is the woodland interior in the afternoon — background reference pending; text-defined for this draft. Dry leaf litter and short grass on the ground; one thick tree at frame left; a narrow path receding to frame right behind the girl; dappled light from the upper right falling onto the book and his cheek; humid air with a light breeze; warm late-afternoon colour temperature.

summary:
[reference generation] 10s. Two people in a sunlit wood. S1 Xia Hai: seated at the thick tree at frame left, book on his knees, right hand on the page. S2 Wei Qing: standing two steps to frame right, facing him. The thick tree stays at frame left; the path stays behind her at frame right. 0–5s: she asks whether he is Xia Hai; he looks up, pauses, asks who she is. 5–10s: she smiles and explains that his mother gave her the address; she leans forward half a step; he stays seated with his hand on the page. No background music throughout.

retention_analysis:
<Subject 1> (Shot 1–2): text-defined; visible attributes from the bound reference preserved; seated position at the tree preserved; book on knees and right hand on page preserved; new actions: looking up, answering, returning his gaze to the page.
<Subject 2> (Shot 1–2): text-defined; visible attributes from the bound reference preserved; standing position at frame right preserved; new actions: asking, smiling, leaning forward half a step.
<Subject 3>: woodland layout, thick tree at frame left, path at frame right, dappled light from the upper right preserved in both shots.
All reference pictures are pending; this segment is text-defined until the asset requests are active.

detailed_description:
The target video is a naturalistic summer woodland scene, horizontal 16:9, warm late-afternoon daylight, soft dappled highlights, real skin texture, gentle film grain, no stylised grade.
All visible attributes of S1 and S2 strictly from their bound Picture references. The thick tree remains at frame left; the path remains behind her at frame right.
[Shot 1] At 00:00.000, duration 5 seconds. Medium close over-the-shoulder from behind Xia Hai's left shoulder: his shoulder is a soft-focus foreground at frame left, his face turned up toward her; Wei Qing stands at frame right, one clear face. She asks at 3.3 characters per second: <d>[Chinese]你就是夏海吗？</d> He looks up, pauses briefly, then answers at 3 characters per second: <d>[Chinese]你是谁？</d> His right hand stays on the open page.
[Shot 2] At 00:05.000, duration 5 seconds. Tighter two-shot from the same side of the axis: Xia Hai still seated at the base of the tree at frame left, position and book unchanged, right hand still on the page; Wei Qing at frame right. She smiles with her eyes and says at 4.2 characters per second: <d>[Chinese]你妈妈给了我地址，让我来找你一起玩。</d> She leans forward half a step as she speaks. He keeps his seat, does not lift his hand from the page, and his gaze returns to the book at the end. The dappled light from the upper right stays on the page and his cheek.

overall_soundscape:
The only spoken content is the two Chinese dialogue fields above, in order, both delivered on camera. Synchronised diegetic sound: the soft turn of a page under his fingers in Shot 1; fabric movement as she leans forward in Shot 2. NO BACKGROUND MUSIC, NO MUSICAL SCORE, NO INSTRUMENTAL AUDIO from 00:00.000 to 00:10.000. Continuous cicadas, wind and leaf rustle are not generated in this segment; they are added later in post.

non_diegetic_music:
N/A
```

判断依据：

- 组内两镜写在一条提示词内，时间映射为0—5秒、5—10秒，与分镜一致。
- 地点、光向、天气、两人参考相位、干湿、书与手的状态、动作、台词、声音、内部切点和起止状态均可从本组读出，不依赖G01或场头。
- 台词逐字保留。6字用约1.8秒、3字用约1秒、17字用约4秒，均在3—5字/秒内，没有为凑时长加动作。
- 蝉鸣、风、叶响只写进后期计划；本组只生成对白与翻页、衣料声；无BGM三层齐全。
- 素材表缺项留空并标 missing；提示词不伪造 Picture 编号，待素材 active 后绑定标签再提交。
- 每个动作都服务内容：她前倾半寸是追问，他不离书页是嘴硬、人不走；没有额外道具。
- 组间接点按分镜：G01→G02为视线匹配＋景别变化，本组组首直接沿用他抬头看向画右的进度，不重演抬头。

## 25. 每组素材与声音清单（2026-11-05）

本节适用于每个生成组的交付。先填清单，再写提示词；清单与提示词一起交付。

### 25.1 素材清单：所需素材→实际槽位→真实标签

1. 每组提示词前必须先列素材表，逐项写：所需素材、用途、实际槽位、真实标签、状态。所需素材写人物、场景、道具、声线或视频；实际槽位写 `ref_image_N`、`ref_audio_N` 或“空”；真实标签写节点重排后的 `<Picture N>`、`<Audio N>` 或“—”；状态写 active、pending 或 missing。
2. 缺项留空，并在平台建素材需求。不得用“无参考图”或“—”默认放行，不得伪造标签，也不得拿占位素材、旧文件或其他项目的素材顶替。
3. 只有用户或项目已明确确认无图方案时，才可写“无参考图”，并注明依据；确认无图不属于缺项。
4. 节点会重排媒体时，按筛选后的实际标签写，不得沿用筛选前的编号。
5. 提示词中的每个标签必须与本表实际槽位一一对应；只改文字不改槽位不算完成。

案例：

- 错误写法：本组需要女主近景人物图，素材表写“无参考图”，提示词直接写 `No face reference picture is bound`，没有建需求。
- 可用写法：素材表写“所需=女主近景人物图｜用途=身份锁定｜实际槽位=空｜真实标签=—｜状态=missing（已建素材需求）”；提示词暂不写 Picture 标签，待素材 active 后再绑定。
- 判断依据：缺项不是无图方案；留空并建需求，才能避免身份漂移。项目已确认无图时，写明“项目已确认无图”并给完整文字条件。

### 25.2 声音清单：七项必写

每组组卡的声音部分按列写：声音 ID／Audio 标签、用途、起止秒、与对白重叠段、优先级、生成提示词、能否后期补。

1. 声音 ID／Audio 标签：声音 ID 用 SND1、SND2 顺排；Audio 标签写节点重排后的实际 `<Audio N>`，没有则写“—”。
2. 用途：对白、同步事件声、画外音或后期环境底声；只列本组实际使用的。
3. 起止秒：写组内起止，如 `00:00.000—00:07.000`，与组内镜头时间映射一致。
4. 与对白重叠段：写清与哪句台词重叠的秒段；不重叠写“无”。
5. 优先级：P0 必须生成、不能缺；P1 可由后期替代；P2 只进后期计划。
6. 生成提示词：写实际送入模型的声音描述；后期声写“后期，不进模型”。
7. 能否后期补：写能、不能或有条件；不能后期补的必须在同一次生成内完成，跨组按 G10 的声音分工执行。
8. `overall_soundscape` 只汇总本表 P0、P1 中实际由模型生成的声音；后期底声和配乐不写入。
9. 同一连续同步事件只建一个声音 ID，不跨组拆分；事件跨镜时在组内切点标注。
10. 声音清单与对白、镜头时间、组首组末状态一起核对；对不上即返工。

案例：

- 错误写法：只写“汽车发动声”，没有 Audio 标签、起止秒、重叠段、优先级和能否后期补。
- 可用写法：`SND1｜Audio 1｜同步事件声｜00:00.000—00:07.000｜与对白无重叠｜P0｜engine cranks, catches, settles into idle, then fades as the car pulls away｜不能后期补`。
- 判断依据：没有起止和重叠，剪辑对不上点；没有优先级和能否后期补，声音分工不清。

### 25.3 缺项建需求

1. 缺人物、场景、道具或声线：建素材需求，写类型、一级分类、所属、用途、外观或声音说明、生成提示词；每条素材需求（含声音）必须带本图编号（不超过20字符，同分镜段唯一；声音只登记编号、不设依赖），按模板生成的图片变体写依赖编号和关系，参考只填主参考（一张，不能是本图或声音编号）；人物三视图、场景空景、声线按现有素材需求规则执行。服装相位并入人物参考；道具只在模型做不出来且必须一致时建需求。
2. 缺角色声线或配音：建素材需求；后期底声、配乐和可在声音设计中生成的音效：写入本集声音设计；画内同步事件声：在视频提示词里随画面生成，不建素材需求。声音设计只写用途、覆盖镜头、预计入出点、来源、是否与对白重叠，不写模型专用提示词。
3. pending 只是占位，不是已确认。pending 不写入最终槽位，不作为已绑定素材，不据此声称已看图或已听音。
4. active 才代表有文件；上传后回填槽位、升提示词版本，再回读标签。
5. 需求未响应时，提示词如实留空并标缺项；交付时列出未响应需求及其影响，不能把计划写成已有。

案例：

- 错误写法：缺女主声线，先在提示词写 `<Audio 2>`，把 pending 当作已确认。
- 可用写法：建声线需求；素材表 Audio 2 留空，状态 pending；提示词暂不引用，待 active 后绑定。
- 判断依据：pending 没有文件，不能当已确认；先绑定再写标签。

