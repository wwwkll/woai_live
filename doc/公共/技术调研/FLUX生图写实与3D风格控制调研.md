# FLUX 生图写实与 3D 建模风格控制调研

- 状态：第一阶段已落地。项目画面风格两档、提示词规范与平台规则条目已同步，文生图、图生图、参考生图都提交负面提示；3D 档已按反馈改为 3D 动画质感并去掉光滑油亮强调，样张重出。样张见 `FLUX风格样张/`。风格 LoRA 未接入。
- 范围：短剧素材生图（人物参考、场景空景、道具）在现有 FLUX.3 Klein 链路上，稳定区分“写实”与“3D 建模”两种风格。

## 1 要解决的问题

同一套生图链路要能按项目稳定产出两种画面风格：写实（实拍照片感）与 3D 建模（接近 3D 动画成片的渲染质感，材质立体但表面细节充足、不油亮）。人物参考、场景空景、道具三类素材要各自在同一风格内保持一致，不能同一项目人物是 3D、场景是实拍。

实际问题是反向的：目前大量图默认出成 3D 建模感，写实风格反而需要额外争取。本调研回答两件事：靠提示词能否控制住，以及是否需要引入 LoRA。

## 2 现状核对

以下为本机实际核对结果，不是推测。

| 项目 | 现状 |
| --- | --- |
| 底模 | `flux3-image-klein-bf16.safetensors`（FLUX.3 Klein 步数蒸馏版，4B 级小模型；官方用法为 4–16 步、引导 1，见[FLUX3 Klein 生图提速调研](<FLUX3 Klein 生图提速调研.md>)） |
| 文本编码器 | `qwen3vl_4b_int8_convrot.safetensors` |
| VAE | `flux2-vae.safetensors` |
| 三套画布 | 文生图 `c:\models\minimax\flux3_klein_base_bf16_t2i.json`；图生图 `c:\models\minimax\flux3_klein_base_bf16_i2i.json`；参考生图 `d:\ComfyUI-aki-v1.5\my_workflows\flux3_klein_reverse_shot.json` |
| LoRA 节点 | 三套画布都没有 LoRA 节点 |
| 已装 LoRA | 模型清单中的 LoRA 基本是 FLUX.1 时期产物（如“极致逼真人像”“In-Context portrait-photography”“动漫二次元”），与当前 Klein 底模架构不兼容，不能直接使用 |
| 采样 | 50 步、CFG 4.0、euler / simple（完整版的参数，被用在蒸馏版权重上） |
| 负面提示 | 文生图画布内有负面节点但默认空，提交时没有写入；图生图画布没有负面节点；只有参考生图的负面会被提交 |
| 提示词规范 | “画面类型”第一项可选真实照片、电影剧照、产品图、插画、3D 渲染；人物参考模板没有写媒介；负面提示只在参考生图要求填写 |
| 提示词放大器 | 提交时被强制关闭，模型不会自动补“照片”这类媒介约定 |
| 工作流选择 | 每种生图形式只取第一条启用记录，没有风格维度 |

补充说明：CFG 4.0 与 FLUX.1 dev 的 CFG 1 不同，说明这套画布是带条件引导的，负面提示在原理上能起作用，不是写了也白写。但现状是负面节点没接上或没填。

## 3 为什么容易出 3D 建模感

1. 底模审美偏置。FLUX 系列默认倾向干净、光滑、影棚感的画面，皮肤容易偏塑料，材质容易偏“渲染”，不写媒介时模型会按这个默认走。
2. 提示词没有锁媒介。现有规范把“画面类型”列为第一项，但只是建议逐项回答；人物参考模板以“Character reference sheet”开头，没写照片还是 3D；场景和道具多数写法同样以内容开头。开头没有媒介，模型就回到默认偏置。
3. 负面提示基本没生效。文生图、图生图传的是空负面，且注入逻辑只认顶层标题含 negative 的文本节点，文生图的负面节点在子图里、类型也不同，实际没有被写入。
4. 参考图自强化。首批图一旦是 3D 感，后续参考生图会继续复制这种材质和光线，越走越偏。
5. 采样偏“精修”。50 步、CFG 4.0 会强化平滑和完整感，进一步加重 CG 观感。

## 4 控制手段对比

| 手段 | 作用强度 | 成本 | 主要风险 | 适用 |
| --- | --- | --- | --- | --- |
| 只改提示词（正负面） | 中 | 低 | 不稳定，需要多跑挑图；风格靠词碰运气 | 先做，快速验证 |
| 项目级风格短语 + 负面 | 中强 | 低 | 仍受底模偏置限制 | 第一阶段主力 |
| 风格 LoRA | 强 | 中 | 需要与 Klein 兼容的 LoRA；权重过高会身份漂移、材质假 | 稳定交付时上 |
| 换底模或双底模 | 最强 | 高 | 两套画布、显存和参数都要维护 | 两种风格差异要求极大时 |
| 风格锚图（固定参考图） | 中强 | 低到中 | 锚图本身要先验收，参考模式限制多 | 可作为 LoRA 的过渡或补充 |

## 5 结论

1. 只靠提示词可以提高写实比例，但压不住底模的 3D 偏向，做不到“两种风格稳定分开”。要稳定，推荐“提示词 + 负面 + 风格工作流（LoRA）”的组合，分两步走，先提示词后 LoRA。
2. 当前已装 LoRA 不能用于 Klein，必须找 FLUX.2/Klein 兼容的风格 LoRA，或自行训练。在找到兼容 LoRA 之前，第一阶段的提示词方案就是唯一可立即执行的手段。
3. 风格必须在项目级确定，人物、场景、道具共用同一套风格词和同一套工作流。逐张图各自写风格，必然漂。
4. 人物参考是重灾区。模板缺媒介句，而人物参考又是后续所有人物图的母版，母版一旦是 3D 感，整条链路都跟着偏。
5. 负面提示目前形同虚设，是成本最低、收益最直接的一处修补。

## 6 建议落地顺序

### 6.1 第一阶段：不改模型，先把提示词和负面管住

1. 项目增加画面风格两档：写实、3D 建模（3D 动画渲染质感）。已确认按项目统一，不复用现有“风格与题材”，那一项参与规则匹配，混用会影响规则筛选。
2. 固化两套风格短语，写进生图提示词规范，三套生图形式、三类素材统一使用：
   - 写实正面：真实照片、实拍感、自然皮肤纹理、可用光、轻微颗粒、真实瑕疵；避免“电影感”“超写实 CG”这类仍会被画成渲染的词。
   - 写实负面：3D render、CGI、plastic skin、game asset、clay render、cartoon、doll-like、oversmooth。
   - 3D 建模正面：High-end 3D render 开头，物理材质、织物纹理与缝线、粗糙度变化、哑光漫反射；已定为 3D 动画成片质感，不强调光滑高光。
   - 3D 负面：photograph、film grain、skin pores、documentary、glossy、plastic sheen、over-smooth、waxy highlights。
3. 人物参考模板补一句媒介声明，场景空景与道具同样在开头写清媒介。
4. 让负面提示在文生图、图生图也生效：两种画布的负面节点都在子图内，注入时按节点标题识别；参考生图仍走顶层负面字段。

### 6.2 第二阶段：效果不达标再上风格工作流

1. 每种风格各一套生图工作流，三形式乘两风格共六套；提交时按项目风格选工作流。这是“每个生图形式只取第一条启用记录”之外要新增的维度。
2. 在画布中接入 LoRA 节点，用工作流的模型覆盖项按风格填 LoRA 名称与权重。权重起点建议 0.6 到 0.85，逐档实测，不一次拉满，避免人物身份漂移。
3. 若两种风格差异要求极高、LoRA 仍不够，再评估双底模，不作为首选。

### 6.3 两档风格短语（第一版，待小样验证）

项目选定风格后，所有素材共用同一档，不在单张图里另写风格。短语放在整段开头，作为媒介声明；官方系统提示词本来就要求“未声明风格时按照片处理”，这里是把媒介写死，避免模型回到默认偏置。

写实档：

```text
媒介开头：Full-color indoor photograph, / Full-color outdoor photograph, / Studio photograph,
画面补充：natural skin with visible pores and slight tone unevenness, ordinary wear on surfaces, available light with soft falloff, subtle film grain
负面：3D render, CGI, plastic skin, wax skin, game asset, clay render, vinyl toy, doll-like, oversmooth surfaces, HDR render, unreal engine, octane render
```

3D 动画渲染质感档：

```text
媒介开头：High-end 3D character render, / High-end 3D scene render, / High-end 3D product render,
画面补充：physically based materials, fine surface detail, visible fabric weave and stitching, subtle roughness variation, matte finish with soft diffuse reflections, studio HDRI lighting, soft contact shadows
负面：photograph, film grain, skin pores, blemishes, snapshot, documentary look, dust, scratches, uneven exposure, glossy, plastic sheen, over-smooth, waxy highlights, uniform flawless surfaces
```

写作约束：

1. 写实档禁止出现 cinematic、8K、ultra detailed、3D render、CG、Octane、Unreal Engine 这类会把画面推向渲染的词。
2. 3D 档禁止出现 photograph、film grain、documentary、snapshot 这类会把画面拉回实拍的词。
3. 人物参考模板首句按档替换：写实为 `Full-color studio photograph character reference sheet, ...`，3D 为 `High-end 3D character render reference sheet, ...`，其余结构不动。
4. 场景空景与道具沿用同一档的媒介开头，不单独另立写法。
5. 图生图、参考生图只改内容，不改风格；编辑指令里不出现另一档的媒介词。
6. 3D 档不写 clean seamless surfaces、crisp specular highlights、glossy、plastic sheen 这类光滑油亮描述；要写出织物纹理、缝线、皮革和金属的粗糙度变化，用哑光、漫反射收住高光。

## 7 验收方法
第一轮参考样张已出：人物参考、场景空景、道具各一对，写实与 3D 建模在同一素材、同一种子下可一眼分开，文件在 `FLUX风格样张/`，对照页为 `FLUX风格样张/对比.html`。2026-11-21 按“增加表面细节、去掉光滑油亮”的要求重出 3D 档三张，方向已确认；以下 48 张盲评尚未执行。

1. 固定小样：4 张人物参考、4 张场景空景、4 张道具，两种风格、每种两次不同随机种子，共 48 张。
2. 盲评三项：风格命中（是不是一眼认得出写实或 3D）、同风格跨图一致（光线、材质、色调）、人物身份不漂（脸、发型、服装）。
3. 判据：单一风格命中率低于 85%，或同风格跨图明显跳色，视为该阶段不达标，进入第二阶段；不达标的图不允许当作后续参考图使用，避免自强化。

## 8 待确认

1. 是否允许下载或训练 Klein 兼容的风格 LoRA；不训练就只能等社区可用模型。
2. 3D 档当前为 3D 动画成片质感加真实表面细节；是否继续提高细节密度或风格化强度，需要用户给 3 到 5 张定标参考图后再定。

## 9 本次未验证

1. 出了两轮方向样张（第一轮 6 张，2026-11-21 重出 3D 档 3 张），未执行 48 张盲评，未统计风格命中率。
2. 未测试 Klein 兼容 LoRA 的可用性、权重区间和显存占用。
3. 图生图、参考生图沿用同一套风格词和负面注入，但未单独出图对比。
