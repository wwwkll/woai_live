# h3_validation.py - 校验策划文稿的镜头、字段与时长并生成模拟合法文稿

## 模拟文稿呼吸约束（2026-10-29）

mock_prompt在integrated_multimodal_description中加入slow shallow breathing with only slight chest movement，并排除deep breath、panting、exaggerated inhale/exhale；音景仅保留room tone与衣物声且No audible breathing。该文稿仍只用于模拟/开发替身与结构校验，errors不改判定，真实呼吸起伏和音轨仍待人工验收。

## 当前直播首尾帧适配（2026-10-25）

运行规范改为backend/skills/planning_rules/SKILL.md及同目录template.md，旧短剧原文只保留追溯。默认版本planning-06-live-fl2va；不传图片，所有底素材无对白/旁白/演唱，allow_speech仅控制后续直播对口型。首行明确Picture 1=0.00秒首帧、Picture 2=实际总时长尾帧，三个字段为integrated_multimodal_description、overall_soundscape、non_diegetic_music，不再要求分镜表/语速/六字段。校验顺序、时间一致、两个端点、单一Shot 1、锁定与无对白/禁乐标记，保留最多两次返修。旧脚本不自动改写；导出复核新格式，附generation_mode=FL2VA及frame_inputs两个角色槽位，同一姿态也保留首尾两个槽位。该说明覆盖下文旧原文注入/六字段约定。对应专项测试与前端构建验证，真实H3效果待人工验收。

代码路径：backend/h3_validation.py。适用v0.5素材策划。

errors(prompt, seconds=None)接受完整文稿与可选目标时长，返回中文错误数组；检查参考图顺序、分镜八列、有效镜头行、起止连续/单镜时差/总时长、六字段非空/唯一/顺序、必要人物锁定标记、summary与音景禁乐、diegetic、N/A和常见占位符。纯本地字符串/数值校验，不调用模型，不读图片/媒体，不修改数据。异常由调用方处理，正常不通过返回具体错误。

mock_prompt(seconds)提供标为模拟的合法结构文稿，只用于开发流程替身，不冒充真实H3效果。Planning.run将errors用于模型返修反馈，确认阶段复用；列表/详情用于展示错误。

依据：doc/版本/v0.5/业务需求/场景与策划上下文需求.md及对应方案。tests/test_planning_scene_h3.py覆盖缺字段、音乐、时长和有效模板；服装/位置语义、扣气口语速和实际无BGM尚不由本模块证明，须模型自检及人工验收。
