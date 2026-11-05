这个提示词通过 三层约束 来尽量确保 MiniMax H3 生成的视频全程没有 BGM（背景音乐），同时保留真实打斗音效。

### 第一层：`overall_soundscape` 明确禁止音乐

这是最重要的一层，直接规定整个视频的声音构成：
```objectivec
NO BACKGROUND MUSIC.
NO MUSICAL SCORE.
NO INSTRUMENTAL AUDIO.

Only natural diegetic sound effects.
```

这几句话分别限制：

- `NO BACKGROUND MUSIC`：禁止背景音乐。
- `NO MUSICAL SCORE`：禁止电影配乐，包括紧张、悬疑、战斗配乐。
- `NO INSTRUMENTAL AUDIO`：禁止纯器乐音乐。
- `Only natural diegetic sound effects`：只允许场景内真实存在的声音。

最后一句尤其重要，因为我们不是想生成静音视频，而是无BGM、有真实环境音和动作音效。

### 第二层：`non_diegetic_music: N/A`
```
non_diegetic_music:
N/A
```

这是 H3 六段式中专门控制非场景内音乐的字段。

`N/A` 表示不指定任何非叙事性音乐，包括背景配乐。

但要注意，单独写 N/A 并不能保证模型绝对不生成音乐，所以需要第一层配合。

### 第三层：`summary` 再次强调
```yaml
No dialogue. No background music.
```

在整体视频摘要中再次声明没有背景音乐，让模型在理解视频全局时就建立这一约束。

## 我建议进一步强化

如果你的目的是测试 H3 的无BGM能力，可以把声音部分改成以下更严格的版本：

&#x20;复制强化版

overall_soundscape:

STRICT AUDIO RULE: ABSOLUTELY NO BACKGROUND MUSIC THROUGHOUT THE ENTIRE VIDEO, FROM 00:00.000 TO 00:05.000. NO CINEMATIC SCORE, NO ACTION MUSIC, NO DRAMATIC MUSIC, NO RHYTHMIC BEATS, NO MELODIC ELEMENTS, NO INSTRUMENTAL TRACKS, NO MUSICAL TRANSITIONS.

ONLY REALISTIC DIEGETIC SOUNDS: fist impacts, forearm blocks, shoe friction on concrete, clothing movement, breathing, and subtle warehouse room tone. All sounds must be naturally synchronized with visible physical actions. No dialogue, no narration. The entire five-second video must remain completely music-free.

non_diegetic_music:

N/A

还有一个关键区别：提示词约束不等于技术层面的硬性关闭。

如果 MiniMax H3 的生成界面或 API 提供独立的背景音乐开关，关闭该开关会比仅靠文字提示更可靠。如果没有，就使用上述三层约束。

对于你后续的短剧生产，我建议将 `overall_soundscape` 严格禁乐 + `non_diegetic_music: N/A` 作为每段提示词的固定规范，而不是只在第一段声明。
