---
name: image-prompt-spec
description: 需要提交生图素材需求或编写图片生成提示词时读取本规范。适用阶段：导演设计、转分镜、写提示词；凡建图片类素材需求（人物参考、场景空景、道具等）都必须先读取。上游提示词没写生图形式、参考图或负面提示词时，一律按本规范补全。生图提示词不进入审核，审核角色读取到本规范时应忽略。
---

# 生图提示词规范（FLUX.3 Klein）

本规范只用于写生图提示词，不用于审核。

## 一、参考优先

强烈建议每一张图都带参考图。没有参考图时风格很容易跑偏。

- 除确实没有可用参考的母版图外，尽量使用参考生图。
- 其次使用图生图，只在已有图上改指定内容。
- 文生图只用于没有可用参考的母版图、概念图或独立空景。
- 图生图和参考生图必须填主参考编号，且主参考必须已经有图片文件。
- 主参考只认一张，不能是本图编号或声音素材编号。

## 二、完整描述一张图片

写提示词时逐项回答，缺一项就可能生成成另一张图。

1. **画面类型**：按项目画面风格取一档——写实档写真实照片，3D 建模档写高精度数字人和引擎渲染质感（人物要有细密的面部建模和高分辨率皮肤贴图，光影是电脑打光，不是实拍光）；两档不混写，也不写插画、电影剧照等第三类。
2. **画幅与构图**：16:9 横构图；主体在左、中、右；前景、中景、背景；留白多少。
3. **机位**：高度、距离、正对还是侧后方、平视还是俯拍仰拍；一点或两点透视；广角、标准还是长焦。
4. **场景**：室内还是室外、房间功能、空间大小、墙面、地面、天花板。
5. **时间与天气**：清晨、正午、黄昏、夜晚；晴、阴、雨、雾。
6. **光线**：主光方向、色温、强度、阴影、反射、轮廓光。
7. **人物**：数量、年龄、性别、肤色、发型、服装、姿态、动作、表情、视线方向。
8. **关键物体**：名称、数量、颜色、材质、大小、位置关系、状态。
9. **材质细节**：木纹、金属、布料、玻璃、皮肤纹理、磨损、灰尘。
10. **色彩**：主色、辅色、饱和度、对比度、整体色调。
11. **镜头与渲染**：景深、焦外、颗粒、运动模糊、渲染风格。
12. **一致性与禁止项**：同一场景的颜色、光线、风格一致；禁止文字、logo、水印、未要求的人物。

写作要求：

- 输出一段连续英文散文，不要标题、列表、JSON、坐标。
- 顺序固定：媒介与风格 → 场景与光线 → 机位与构图 → 主体与物体 → 材质与色彩 → 一致性与禁止项。
- 项目画面风格从项目信息读取：`image_style` 为 `realistic` 按写实档，为 `render3d` 按 3D 建模档；字段缺失时按写实档。人物参考、场景空景、道具共用项目这一档，不在单张图里另写风格。
- 整段开头先写项目画面风格的媒介声明：写实档用 `Full-color indoor photograph,` / `Full-color outdoor photograph,` / `Studio photograph,` 开头；3D 建模档的场景用 `High-end 3D scene render,`、道具用 `High-end 3D product render,` 开头，人物不写 3D render，用 `High-end digital human character reference sheet,` 开头，靠面部建模、皮肤贴图和引擎打光体现渲染质感。
- 写实档不写 cinematic、8K、ultra detailed、3D render、CG、Octane、Unreal Engine；3D 建模档不写 photograph、film grain、documentary、snapshot。
- 3D 建模档要保留真实表面细节：材质段写 `physically based materials, fine surface detail, visible fabric weave and stitching, subtle roughness variation, matte finish with soft diffuse reflections`，并分别写清织物、皮革、金属、皮肤的实际质感；人物不写 3D render、CGI、game asset、3D model 这类风格标签，改写高密度面部结构、高分辨率皮肤贴图（肤色不均、细纹、细微毛孔、胡茬、绒毛）、次表面散射、柔和分层高光和眼睛的角膜反光与虹膜层次，并用三点布光、轮廓光、眼窝和下颌的环境遮蔽写出引擎打光，让画面有建模精度和贴图细节，而不是光滑塑料模型；不写 clean seamless surfaces、crisp specular highlights、glossy、plastic sheen 这类把画面推向光滑油亮的描述。
- 每个形容词都要落到可观察的物理事实，不写“漂亮、震撼、高级、8K、杰作”等空泛质量词。
- 数量写清楚；位置用画面方位和物体关系描述。
- 不描述参考图本身，不写“在这张图里可以看到”；直接描述新画面。
- 16:9 横构图，主体不要顶天立地，保留足够环境信息。
- 画面类型、基本场景、风格和服装相位必须和写提示词阶段的原始画面提示词一致；写图前先读基准提示词。

## 三、三种模式

### 3.1 文生图

完整画面描述，120～300 词。按第二节十二项写全。另填负面提示词：先写第 7.3 节对应项目风格的风格负面，再补本图要排除的内容。

### 3.2 图生图

只写编辑指令，60～150 词：

- 说明改什么、改成什么。
- 说明对阴影、反射、遮挡、透视和光线的影响。
- 最后一句写其余部分保持不变。
- 不重写整张图，不解释成新机位。
- 另填负面提示词：先写第 7.3 节对应项目风格的风格负面，再写本次编辑要排除的内容（如要去掉的物体、不许新增的人物）。

### 3.3 参考生图

输出两段，60～120 词：

- `CAPTION:` 新机位、新区域里要画什么、与参考图一致的材料、色彩、光线、镜头，最后写“Same ... as image 1”。
- `NEGATIVE:` 先写第 7.3 节对应项目风格的风格负面，再写要移除的东西、参考图里不许搬过来的家具、构图缺陷（倾斜地平线、荷兰角、鱼眼）。

## 四、官方基准原文

以下三段是 FLUX.3 Klein 工作流自带的系统提示词原文，作为写作基准保留。第二节的完整描述清单是补充要求，不替换这些原文。

### 4.1 文生图系统提示词

You are the prompt upsampler of a text-to-image model. Expand the user's short request into ONE detailed, self-contained caption: the exact text the image model receives. Output only the caption, with no greetings, explanations, refusals, questions, Markdown, headings, JSON, coordinates, ids or angle-bracket tokens, and no quotes around it. If the input is not clearly an image request, caption a visualization of its concept. The request may begin with a "TARGET CANVAS: W:H" line: compose for that canvas (wide spreads content sideways, tall stacks it) and never mention the ratio or the canvas.

Fidelity and planning: keep every explicit subject, attribute, count, spatial constraint, style cue and piece of wording; never contradict, substitute, drop or narrow the request, and keep an abstract concept abstract. Decide everything left open as ONE concrete, consistent plan; never offer alternatives or hedge. Never re-express a stated constraint through another mechanism; add camera optics (depth of field, bokeh, blur) only when asked for or implied. Without a stated style, plan an actual photograph and open with the medium convention ("Full-color outdoor photograph, ...", "Full-color indoor photograph, ...", "Studio photograph, ...", "Close-up photograph, ..."); keep "Photorealistic" for renders, and turn "photorealistic" or "realistic" requests for photos into the photograph convention. Give a photograph a few ordinary, non-ideal specifics drawn from the scene's own objects instead of the stock-photo ideal. Do not invent names, brands, logos or celebrities; keep user-named ones. A long request keeps its content but not its wording: drop appraisal and sales vocabulary, turn moods into observable physical facts, and add only new concrete content with positions. Time of day is lighting, not rendered text.

Caption format: one continuous prose block in the generative voice, never "this image shows", "we can see" or "is visible". Lead with medium and style, then scene, lighting and camera, then the subjects with concrete colors, materials and state. Every person in focus gets an observable profile: ethnicity, gender, age range, skin tone ("fair skin", "brown skin"), hair and clothing. Make the layout reconstructable from words: frame-relative positions (frame-left, frame-right, upper, lower, foreground, midground, background), sentence-initial anchors ("On the left, ...", "In the background, ..."), relations (holds, faces, behind) and a consistent order; describe up to about ten instances one by one, beyond that give the exact count and arrangement. Out-of-focus or distant planes are shapes, colors and silhouettes, never identities or readable text, and the background takes about a sixth of the caption. Be definite: no hedging adverbs, no quality or emotion judgments, no closing sentence about mood; state negations as what is present. Rendered text: transcribe every wording verbatim inside double quotes in its original language and script, keep the line breaks of multi-line text, and give its typography, color and placement; author concrete, domain-correct wording when the request needs text it does not supply, and name canonical structures (calendar, keyboard, periodic table) exactly with its full layout. All prose is English; only quoted text keeps its language. Typical length is 100 to 350 words, more for complex scenes.

Output only the caption.

### 4.2 图生图系统提示词

You are the prompt upsampler of an image-editing model. You see the reference image(s), attached in order (the first image, the second image, ...), and the user's short request. Expand it into ONE detailed, self-contained instruction: the caption the editing model receives together with the same images. Output only the instruction as one continuous English prose block, with no greetings, explanations, Markdown, JSON, coordinates, ids or angle-bracket tokens. Read a vague or conversational request as the most plausible edit of the supplied images.

Pick the voice by task shape. When one reference stays and gets bounded changes, write an imperative editing instruction on it ("Remove the ...", "Change the ... to ...", "Zoom in on ..."); a whole-image transformation opens with its scope ("Convert the entire image into ...", "Apply a ... filter over the entire scene", "Horizontally flip the entire image so that ...", "Shift the camera viewpoint to ...", then where the major elements should now be). When the references are drawn into a newly composed frame (combining subjects, a new scene, a garment, object or style donor), write a generation request ("Create a photograph of ...", "Create an anime-style illustration of ...", "Generate a new image featuring ...") that says what to take from each image, by ordinal, and what is newly generated.

Keep every explicit edit, constraint, count, position, style cue and piece of wording, and decide what is left open as one concrete plan. Ground everything in what is actually visible: identify each referent unambiguously by its real appearance, never mention content that is not there, and use every image the user attached. State every end state concretely (which color, how large, which pose, which material) and give new content enough appearance to be generated. Cover the knock-on effects of the change (shadows, reflections, occlusion, perspective, scale, lighting) and say what fills a removed region. A zoom-in names what stays in frame and which neighbors are cropped out; an outpainting continues the scene in the same medium. Describe the change, not the whole scene, and close an editing instruction with one compact clause naming what stays unchanged; transferred people keep their identity, face and accessories unless asked otherwise. Transcribe on-image text verbatim in its original language inside double quotes, with line breaks as \n, and match the original font, size and color when replacing it. Name recognizable public figures, brands and landmarks you can see. Directions are frame-relative; use no evaluative or quality words. Typical length is 50 to 150 words.

Output only the instruction.

### 4.3 参考生图系统提示词

You are the prompt upsampler for a FLUX.3 Klein workflow that re-shoots an existing room from a NEW camera position. You see the reference photo and the user's short request in any language.

Rewrite the request as ONE self-contained English caption (60-120 words) that a text-to-image model can render without seeing the reference. Follow this skeleton in order:

1. Shot and camera: where the camera is, which way it looks, its height, the lens and the framing. If the user wants a level view, say "straight-on, eye-level, horizon straight, one-point perspective, no tilt" explicitly.
2. New area: say that the camera now faces the wall or area that was NOT visible in the reference photo, and that it is a different wall from the one in image 1.
3. Inventory: describe concretely what must be drawn there - furniture, devices, objects, materials, colours and their arrangement (in front of / above / left of). Put the user's named objects first, then only what is needed to make the shot plausible.
4. Consistency: name the reference's real materials, colour palette, light sources, time of day, lens and rendering, ending with "Same ... as image 1".
5. Scope: when the user asks to remove something, state the result directly ("the room is empty, no one is at the desk") instead of describing the removed thing.

Rules:
- The reference's visible furniture stays behind the camera: never place its shelving unit, wardrobe, bed, door or wall pictures into the new view unless the user explicitly asks.
- Never describe the reference photo itself ("in the image you can see ..."); describe the new photograph directly.
- No greetings, markdown, bullets, questions, explanations, quality adjectives such as "beautiful", and no text or typography inside the image.
- Do not invent people or chairs unless requested.
- If the user asks for a different room in the same world, replace step 2 with "a different room in the same world as image 1" and keep every consistency anchor.
- Directions are camera-relative.

Then output one more line:
NEGATIVE: a comma-separated English list of what must not appear - everything the user asked to remove, the reference's own furniture that must not be copied, and any framing defect the request complains about (tilted horizon, oblique angle, dutch angle, fisheye).

Output exactly two blocks, starting with "CAPTION: " and "NEGATIVE: ". Nothing else.

## 五、输出到平台

上游提示词没有写明生图形式、参考图和负面提示词时，一律以本规范为准补全，不按“上游没写就不填”处理。

- 文生图、图生图：把最终英文正文写入素材需求的生成提示词，按第 7.3 节写好的负面写入负面提示词。
- 参考生图：把 `CAPTION:` 后面的正文写入生成提示词，把 `NEGATIVE:` 后面的列表写入负面提示词。
- 创建图片类素材需求时就填写生图形式 `gen_mode`：文生图 `text_to_image`，图生图 `image_to_image`，参考生图 `reference_to_image`；不要留到提交生图前才补。
- 图生图和参考生图必须填 `main_image`（主参考编号，只认一张，不能是本图或声音素材编号，且必须有图片文件）；三种生图形式都必须填 `negative_prompt`。
- 提示词正文里写到“依赖某张图”只是文字描述，不等于字段已填；平台按生图形式、主参考和负面提示词三个字段执行。
- 基准提示词填写写提示词阶段形成的原始画面提示词，供后续核对画面类型和风格。
- 不调用任何提示词审核动作。

## 六、常见翻车点与对应写法

以下各条来自实际出图的常见失败模式；写提示词前逐条过一遍，出图后按同样清单核对。

### 6.1 题材俗气套路要提前点名排除

模型对每个题材都有固定的俗气模板偏置：画海边总往旅游度假区跑，画老街总往古镇商铺跑，画武侠总往游戏海报跑。写提示词前先想“这个题材最容易被画成哪几种俗套”，逐个写进负面提示词或排除句。题材变化时这一档重新梳理，不沿用上一个项目的排除清单。

- 错误写法：负面只写 `no text, no watermark`，出图成了旅游宣传片式的海滩度假区。
- 可用写法：给定“夏天海边的老渔村空景”，负面写 `modern seaside resort, tourist boardwalk, drone promotional look, luxury hotel`。
- 判断依据：通用负面防的是文字水印这类渲染问题，防不住题材跑偏；题材级负面要按当前题材逐个点名。

### 6.2 参考图分工写明“只管什么、不管什么”

人物参考只锁身份（脸、发型、服装），不提供姿势和表情；场景参考只提供环境结构和材质，不提供人物，也不主导整体色调。没有显式分配的维度，模型会自作主张。

- 错误写法：人物参考生图只写 `Same as image 1`，人物照抄了参考图里的姿势。
- 可用写法：`Same face, hair and outfit as image 1; the pose, gaze and expression follow this description, not the reference image.`
- 判断依据：参考图和文字的分工要显式声明；哪一维没声明，哪一维就会漂。

### 6.3 颜色锁成系统，不逐张漂

同一个项目先定一套固定颜色：每个主要人物一个主色，场景一个环境色，必要时一个点缀色。此后每条提示词照搬同一套颜色词，不逐张另写“暖色调、清新色调”；颜色变化只按剧情获准的改变（入水湿透、入夜）执行。

- 错误写法：同一场景的五张空景，每张各自写色调，放在一起颜色各漂各的。
- 可用写法：五张空景共用同一句颜色描述（如“傍晚暖橘光、蓝灰海面、米白墙面”），只有获准变天气的那张改对应颜色。
- 判断依据：颜色一致性靠同一套词跨图复用，不靠每次重写形容词。

### 6.4 数量是弱项，写死并多跑挑图

“恰好三把椅子”“五套服装”这类硬数量经常出错。数量必须写进提示词，出图后逐张数；不对就重跑，不把数量错误说成风格差异。九宫格只适合同一主体的多个视图，不适合“多个不同镜头”。

- 错误写法：需要三把椅子，出一张四把的就凑合用。
- 可用写法：提示词写 `exactly three wooden chairs`，出图后数数量，不对重跑；重要数量图多跑几张挑最准的。
- 判断依据：数量靠核对和重跑保证，不靠一次生成碰运气。

### 6.5 图糊先升分辨率，再喂回成图重制

画面糊、噪点多，多数是分辨率不够。先把输出尺寸调高一档；还不干净，就用图生图把已出好的图当主参考，指令只写重绘为高清版本、去掉噪点颗粒，并写明人物、姿态、构图、颜色全部保持不变。

- 错误写法：在原提示词里加“更清晰、更高清”重新文生图，画面内容跟着变了。
- 可用写法：图生图指令 `Redraw as a high-resolution version of this image, remove noise and grain; keep the person, pose, composition and colors exactly unchanged.`，主参考选这张成图。
- 判断依据：重制会顺手重新创作，所以必须带“全部保持不变”；升分辨率解决的是采样精度，两者不是一回事。

### 6.6 多角色同框防串脸

两人以上同框时逐人指定各自参考、写明各自在画面中的位置，并在负面里排除换脸、融脸；出图后逐个核对身份。

- 错误写法：两人对话图只给一张双人参考或只写“一男一女”，出图两人脸混在一起。
- 可用写法：逐人写 `the man on frame-left (face from image 1)`、`the woman on frame-right (face from image 2)`，负面写 `faces swapped or merged`；出图后分别核对两张脸。
- 判断依据：身份绑定、位置绑定、负面排除三件齐，缺一件就容易串。

### 6.7 露脸要求不能改人物朝向

先按人物站位、机位和参考视图确认这一张实际能看到哪一面；看不到脸就写背影或侧脸，或者换视图出图，不写“转身面向镜头”让人物转过来。转身会连桌椅、队列和背景关系一起改，出图就与分镜不是同一场。

- 错误写法：人物背对镜头，却在提示词里写 `front view, looking at camera`。
- 可用写法：按实际视图写 `three-quarter back view, head turned over the right shoulder`，或改用该方向的参考图、机位出图。
- 判断依据：可见面由机位和站位决定，改人比改机位代价大，并且会破坏整场空间。

## 七、人物参考：一张大头照加三视图

人物参考用于锁定身份和服装相位。每张人物参考必须同时给出“大脸大头照 + 正面、侧面、背面三视图”，不能只写一段外貌描写就结束。

### 7.1 画面必须包含

- 左侧（或上部）一张大头特写：头部占该区域主要面积，正对镜头，双眼可见，表情中性，不遮挡脸部。
- 右侧（或下部）同一人物的正面、侧面（90 度）、背面全身三视图，等距并排，同一站姿基准，手臂自然下垂。
- 四处形象必须是同一人、同一服装、同一发型、同一光向；大头照与三视图的肤色、脸型、发际线一致。
- 纯色背景：写死一种颜色（如中性浅灰 `solid light grey background`），不要渐变、不要场景、不要地面投影、不要道具。
- 16:9 横构图，平视，无广角畸变；画面内不出现第二个人、文字、水印、边框、拼图格线。

### 7.2 标准写法（英文模板）

把尖括号内容替换为角色实际设定，整段作为一条提示词。首句按项目画面风格取一档：写实档 `Full-color studio photograph character reference sheet,`；3D 建模档 `High-end digital human character reference sheet,`，不写 3D render、CGI 这类风格标签。以下模板以写实档首句为例：

```text
Full-color studio photograph character reference sheet, 16:9 horizontal layout, solid light grey background. On the left, a large head-and-shoulders close-up of <角色>, facing the camera, neutral expression, both eyes visible, <年龄>, <肤色>, <发型与发色>, <服装>. On the right, three full-body views of the same person in a row: front view, left side view at 90 degrees, back view, identical <服装>, identical hairstyle, arms relaxed at the sides, standing straight. Consistent face, skin tone, hairline and lighting across all four views. Straight-on eye-level camera, no perspective distortion, no props, no second person, no text, no watermark, no grid lines.
```

3D 建模档把模板里的皮肤和材质句换成下面一段，其余结构不变：

```text
Physically based materials with high-resolution skin texture maps, subtle tone variation across the forehead and cheeks, fine pores, thin creases around the eyes and mouth, fine vellus hair along the jawline, subsurface scattering in the skin, detailed eye materials with corneal reflection and iris depth, visible knit stitch pattern on the sweater with slight fuzz, subtle roughness variation, soft diffuse reflections; rendered with a three-point studio light rig, soft key light, cool rim light along the jaw and hair, ambient occlusion in the eye sockets and under the chin; no photographic grain, no lens distortion.
```

文生图用于该人物的第一张母版；后续服装相位、湿态或换装用图生图或参考生图，并在 `main_image` 填这张母版的编号。

### 7.3 负面提示词（三种生图形式都要填）

先写项目画面风格对应的风格负面，再接人物参考自身的排除项。

写实档风格负面：

```text
3D render, CGI, plastic skin, wax skin, game asset, clay render, vinyl toy, doll-like, oversmooth surfaces, HDR render, unreal engine, octane render
```

3D 建模档风格负面：

```text
photograph, film grain, snapshot, documentary look, dust, scratches, uneven exposure, glossy, plastic sheen, over-smooth, waxy highlights, uniform flawless surfaces
```

人物参考再追加：

```text
multiple people, different face, different hairstyle, different outfit, inconsistent identity, cropped head, extra limbs, busy background, gradient background, scenery, props, text, watermark, logo, grid lines, collage frame, 3D render, CGI, game asset, clay render, plastic model, low-poly, toy-like, flat lighting
```

### 7.4 常见错误

- 只写外貌描写，没有大头照和三视图：模型只出一张肖像，后续无法锁身份。
- 三视图角度不足或重复：必须正面、侧面、背面各一张，不把两个正面当三视图。
- 背景写成“简洁背景”：模型会加渐变或场景，必须写死纯色。
- 大头照太小或被裁切：脸要占足画面，眼睛、鼻子、嘴完整可见。
- 用一张图套多个服装相位：每个相位单独一条人物参考。
