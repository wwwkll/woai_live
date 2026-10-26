# test_planning_scene_h3.py

2026-10-25错误兼容修正：新增顶层type=json_object兼容和原始审计保留测试；type=delete、instruction、tool_calls与嵌套type继续拒绝；管理模式新增明确错误且列表不变。

本轮原始清单复核补齐：新增旧reason中文且prompt/group_description为空的迁移测试，断言中文说明补齐、prompt仍空，重复初始化只保留一份原版本。

## 当前直播首尾帧适配（2026-10-25）

运行规范改为doc/公共/提示词规范/直播素材首尾帧策划技能.md及配套模板，旧短剧原文只保留追溯。默认版本planning-06-live-fl2va；不传图片，所有底素材无对白/旁白/演唱，allow_speech仅控制后续直播对口型。首行明确Picture 1=0.00秒首帧、Picture 2=实际总时长尾帧，三个字段为integrated_multimodal_description、overall_soundscape、non_diegetic_music，不再要求分镜表/语速/六字段。校验顺序、时间一致、两个端点、单一Shot 1、锁定与无对白/禁乐标记，保留最多两次返修。旧脚本不自动改写；导出复核新格式，附generation_mode=FL2VA及frame_inputs两个角色槽位，同一姿态也保留首尾两个槽位。该说明覆盖下文旧原文注入/六字段约定。对应专项测试与前端构建验证，真实H3效果待人工验收。

代码路径：tests/test_planning_scene_h3.py。适用v0.5场景与素材策划增量。

使用test_core.client临时SQLite和模拟存储、test_planning的批次/对话助手；真实模式仅使用DeepSeek.structured替身，测试密钥为临时值，不调用供应商。验证场景说明/长度/版本、历史说明、场景待机往返、全量姿态文字与许可范围、H3字段/禁乐/时长、一次错误后正确返修、三次上限、非JSON输出进入结构返修、删除保留历史和原素材、单条目标隔离及旧中文提示词无损幂等迁移。

输入为临时API请求与人工构造模型结果，断言卡片/任务/历史/输入快照与原素材状态；数据库和线程清理由既有fixture完成。依据场景与策划上下文需求/方案。不能证明真实模型语义、H3成片或目标机性能。


## 安静稳定素材规则

新增跨批次目录、关联组去重、成品版本计数及不传剧本文稿验证，使用替身文件元数据，不验证真实音视频。

验证：相关策划、提示词、动作目录回归；真实模型与目标机效果待验收。
