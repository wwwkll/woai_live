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
