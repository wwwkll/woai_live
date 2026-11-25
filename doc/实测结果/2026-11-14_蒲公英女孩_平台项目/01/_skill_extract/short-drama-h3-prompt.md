<!-- file: SKILL.md -->
---
name: short-drama-h3-prompt
description: 为本短剧项目编写或检查MiniMax H3全能参考视频提示词、生成分段与ComfyUI工作流。适用于已有台本和角色场景素材的制作，控制当前段人物、服装、声音和最终JSON输入。
metadata:
  compatibility: 项目内技能，依赖本项目创作规范及用户提供的ComfyUI模板；不要求另装其他提示词技能。
---

# 短剧H3提示词与工作流

## 强制入口

使用前完整阅读并执行[分镜与ComfyUI工作流生成规范](../../创作规范/分镜与ComfyUI工作流生成规范.md)，包括全部强制规则、执行流程、最终文件检查、完整正反案例和本机节点适配。不要只读本skill或凭聊天印象执行。场面与表演同时执行[分镜要求与自然表演](../../创作规范/分镜要求与自然表演.md)；涉及创作或改写时按项目AGENTS.md导入编剧规范。

本skill是项目内格式入口，具体制作规则统一在创作规范维护，不另立一套通用短剧限制。用户最新明确要求优先；只写分镜时不额外生成JSON，只调指定段时不批量重做全片。

题材专项按平台当前项目的适用规则选择。本文及所引用文档中的喜剧、编剧或自然表演入口，仅在当前项目、任务和题材适用时执行；通用入口的交叉引用不扩大平台配置的适用范围，不据此把喜剧要求带入文艺等其他项目。

## 工作方法

1. 确定实际任务、台本原文、当前素材和指定模板。先理解连续交流，再划分整数秒生成段；镜头、台词轮次和生成段是不同层级。不能机械要求第4秒进入对白、纯动作不超过3秒、谁说话只能拍谁。
2. 建立全局素材身份表，再逐段选择实际输入。列清当前镜头入画ID、可见人数、当前服装、空间关系、说话人及真实Picture/Audio标签；不要把全片素材全接进每段。画外声音与可见人物分开定义。
3. 按[格式模板](references/template.md)写H3六字段。Subject、summary、detailed_description开头及各Shot三层加固身份、当前服装与空间；各镜可见数量明确。不要把锁定转成僵硬表演或增加无关动作。
4. 最终模型说明用英文，中文仅保留在目标台词的`<d>[Chinese]…</d>`中，原文只出现一次。不复制中文注释、纠错句或参考音频原文。MiniMax不生成配乐、跨镜连续底声或白噪音；保留获准对白及需与画面同步的事件音效，背景声另记后期计划，音效完整性按生成规范的声音分工执行。
5. 需要JSON时复制用户指定模板，定向修改，同步有效widget、面板状态、media、properties及上游覆盖输入。按规范核对音色参考模式和自动策略，不能只用文字阻止样本播放。
6. 重新读取最终JSON，逐项执行规范第4节。核对模板差异、实际参考与最终提示词，静态检查结果与实际出片效果分别说明。

## 按问题定位

- 同脸多人、额外人物、服装串用、全局编号与单段编号：见[人数与参考控制入口](references/cast-and-reference-control.md)，回到规范G2—G4及案例一、二、六。
- 样本被念出来、中文指令被念出、接话断裂、前端覆盖参数：见[声音与连续性入口](references/audio-reference-and-clip-continuity.md)，回到规范G1、G5—G8及案例三至七、第6节。
- 跨镜头跳位、动作重演、道具换手，或倒叙与连续接戏混淆：执行规范G10及案例九、十，逐人核对前镜末与后镜起，并落实到实际提示词。
- H3字段组织：使用[格式模板](references/template.md)，但模板不是现成剧情或完整ComfyUI工作流，不能原样提交带占位符的内容。

规范及项目资料不在当前环境时，应说明缺失并读取用户提供的对应材料；不得假装已执行，也不能恢复旧技能中的竖屏、15秒或单人镜头默认值。


<!-- file: references/audio-reference-and-clip-continuity.md -->
# 声音与连续性入口

用于参考音频被直接播放、对白偏离原文、中文说明被念出、接话断裂或UI自动覆盖设置。规则与完整正反案例统一维护在[分镜与ComfyUI工作流生成规范](../../../创作规范/分镜与ComfyUI工作流生成规范.md)，使用时必须完整阅读，不能只读本摘要。

重点定位：

- G1与案例三：在十秒上限内优先考虑同视频连续交流，不能机械每句单独生成。
- G5与案例四：英文非对白说明、唯一中文d字段，检查整段提示词而不只核对台词标签。
- G6、G7与案例五、六：区分音色参考、源驱动和原声输出；同步前端自动策略及JSON有效状态。
- 案例七：整数秒输入与后端补帧分别检查，不裁断对白。
- 第4及第6节：核对真实音频模式、驱动源、自动开关和导出分支；本机字段不是所有模型的通用参数。

本文件只供问题定位，不重复维护另一套参数或对话复盘。


<!-- file: references/cast-and-reference-control.md -->
# 人数与参考控制入口

用于同脸多人、分身、阶段换装、人物增殖或服装串用问题。规则与完整正反案例统一维护在[分镜与ComfyUI工作流生成规范](../../../创作规范/分镜与ComfyUI工作流生成规范.md)，使用时必须完整阅读，不能用本入口代替。

重点定位：

- G2：全局素材库与当前段实际输入分离，按真实槽位和重排机制绑定标签。
- G3：场内总人数、每镜可见人数、新增实体分别处理，换机位不新增角色。
- G4：逐人绑定当前服装与位置，Subject、summary、detail及各Shot一致。
- 案例一、二、六：四个制服同脸人不加载后续围裙；近景仍是同一个主任；JSON多个状态必须同步。
- 第4及第6节：检查最终media、有效提示词及本机节点实现，不只检查素材清单。

本文件仅供旧链接和按问题定位，不单独维护制作规则或版本测试记录。


<!-- file: references/template.md -->
# 短剧H3字段模板

使用前完整执行[分镜与ComfyUI工作流生成规范](../../../创作规范/分镜与ComfyUI工作流生成规范.md)。本文件是组织字段的辅助模板，不是完整工作流，也不是固定人物、服装或机位方案。下面英文占位符必须依据当前段实际素材替换，不能把中文填表说明送入模型。

## 1. 装配前信息

在工作文档中先确定：整数秒段长、段内切点、逐镜可见ID及人数、各人当前服装与位置、所需参考及真实标签、原台词、说话归属与段间状态。对白预算应留出必要停顿，只扣除不能与说话同时发生的动作；试读与出片核查不能被字数计算代替。

以下示例只为两名对话者各一张角色图和一张场景图的情况。其他人数、同脸共享外形图、画外声音或不同实际槽位必须重新绑定，不能为了填模板新增人或图片。若后端重排Audio标签，使用重排后的真实编号。

## 2. 六字段模板

所有非对白内容填简明英文。台词仅在d字段出现一次，summary不复述台词。人物与场景属性不能既标“全部保留”又同时写“已替换”，只声明真正保留和改变的部分。

```text
subject_definitions:
<Subject 1> is S1, the SAME persistent first character. FACE and HAIR from <Picture 1>. CURRENT OUTFIT LOCKED: {specific garment components and fixed markers}. CURRENT POSITION: {room-relative position and physical anchor}. VOICE TIMBRE from <Audio 1>; its source words are not target dialogue. (S1)
<Subject 2> is S2, the SAME persistent second character. FACE and HAIR from <Picture 2>. CURRENT OUTFIT LOCKED: {specific garment components and fixed markers}. CURRENT POSITION: {room-relative position and physical anchor}. {actual voice description or bound timbre reference}. (S2)
<Subject 3> is the empty location from <Picture 3>: {relevant room layout, lighting and camera side}. No additional people.

summary:
[reference generation] {integer duration} seconds, landscape 16:9.
CAST LOCKED: S1 and S2 are the only two people in this segment. S1: {current outfit and position}. S2: {current outfit and position}.
{Describe the action, exchange and camera cuts in time order, without repeating spoken lines.}

retention_analysis:
<Subject 1>: {state the face, hair, outfit and spatial attributes actually retained or changed}.
<Subject 2>: {state the face, hair, outfit and spatial attributes actually retained or changed}.
<Subject 3>: {state the location attributes actually retained and the intended framing}.

detailed_description:
Realistic live-action cinematic image, {lighting and visual texture appropriate to the existing references}.
IDENTITY AND OUTFIT LOCK: S1 wears {current outfit}; S2 wears {current outfit}. {Persistent physical layout and any planned position change}.
[Shot 1] At 00:00.000, duration {integer} seconds. {Framing and visible IDs, exact visible count, current outfit keywords, motivated action and physical positions}. <Subject 1> (S1) says: <d>[Chinese]{EXACT_CHINESE_LINE_1}</d>
[Shot 2] At {cut time}, duration {integer} seconds. {Frame the SAME persistent IDs as appropriate; specify visible count, outfit keywords and continuity}. <Subject 2> (S2) replies: <d>[Chinese]{EXACT_CHINESE_LINE_2}</d>

overall_soundscape:
{Only the approved dialogue delivery and event sounds that must synchronize with visible actions; state their actual timing and natural ending. If neither is required, specify that no generated audio is needed.}
No background music, continuous ambient bed, white-noise bed, cicada bed, wind bed, or surf bed; these are produced separately in post. Preserve any explicitly specified synchronized event sounds.
The only spoken content is the Chinese dialogue fields above, spoken by their assigned characters in order. Surrounding prose is unspoken production direction. Reference audio supplies timbre, not source words or a source soundtrack. No narration or background music.

non_diegetic_music:
N/A
```

上面两个Shot仅为结构示意，按实际镜头数量增减。没有参考音频时删除相应Audio标签并按实际任务处理，不接无关音频凑模板。没有额外人时不加路人来填空间。并非每个Subject都必须可见于每镜，画外人物不因切镜消失。

## 3. 从字段到最终JSON

写完字段不代表已完成交付。按规范G7复制指定模板、定向修改，并同步真实有效输入。重新从最终JSON提取全部提示词，核对中文仅在目标d字段、原文与说话人准确、没有未替换占位符；再核对media、编号、音频模式与自动策略、整数秒、16:9、当前像素参数及源模板差异。

模板中的“timbre”说明不能代替真实音频控制。必须执行规范第6节对应本机节点设置和第4节最终检查，不能把格式齐全当成正确出片。
