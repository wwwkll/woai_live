# 白模工作台（blockout-studio）

浏览器里搭白模场景、存下来复用、按机位出图，并让大模型通过 MCP 直接改场景与拍照。**独立项目**，不依赖主仓库，也不依赖 Blender 或显卡。

> 给别的 Agent 调用的完整说明（接入配置、六个工具、数据结构、工具包、排错与边界）见
> [白模服务使用说明](C:\woai_live\doc\版本\v1.6.1\生图流程\白模\白模服务使用说明.md)；
> 面向人的整体介绍见 [白模工作台说明](C:\woai_live\doc\版本\v1.6.1\生图流程\白模\白模工作台说明.md)。

## 它能做什么

- **网页编辑**：拖动物件、改尺寸、加盒子、加人物占位（永远朝相机）、摆机位。
- **AI 编辑**：MCP 六个工具，下载场景文件、本地改、传回、出图、看模型库与画面描述、写模型描述。
- **两层存储**：基础场景（房间、地形、家具）与摆位方案（人物位置、机位）分开存，换机位不重搭场景。
- **出图**：普通透视（可按毫米焦距）、360 全景（等距柱状）、鱼眼（等距投影）。拍照输出**只有模型**，没有界面、坐标轴、网格。
- **画面描述**：每张图附带"哪一侧、多远、是什么、占多少"的中文描述，给大模型读平面图用。标签来自场景元素的语义标签（地形、湖、瀑布、人物、云……）。
- **彩色标注图**：每个元素有名字和分类；出图时可选按分类或按元素上色，并给颜色对照表。颜色可以人改，也可以让大模型改。
- **造形工具**：轮廓拉伸、放样（可扭转）、旋转体、空心体量、门窗洞（矩形、半圆拱、圆窗、尖拱）、中式曲面屋顶、贴片、阵列。大模型给几个参数，三角面由工具算，结果就是普通网格物件。
- **不占显存**：出图是纯 CPU 光栅化，不启动浏览器、不调用显卡；网页开着时的渲染占用随关闭释放。

## 快速开始

```powershell
cd C:\woai_live\blockout-studio
npm install        # 只有开发期需要；运行只需要 node
node server.mjs    # 打开 http://127.0.0.1:4310
```

首次启动会自动写入两个演示场景：`教室基础场景`、`户外基础场景`，以及三份摆位方案。

## 接大模型（MCP）

在 MCP 客户端的配置里加：

```json
{
  "mcpServers": {
    "blockout-studio": {
      "command": "node",
      "args": ["C:\\woai_live\\blockout-studio\\mcp-server.mjs"]
    }
  }
}
```

工具一览（文件优先，一共六个）：

| 工具 | 作用 |
| --- | --- |
| `studio_download` | 把场景导出成本地 JSON 文件，返回路径、字节数、版本号；摘要里带这个场景用到的模型 |
| `studio_upload` | 用本地文件路径整份上传，先校验再保存；带版本号可防止覆盖别人刚改的内容 |
| `studio_models` | 看模型库：不给 id 列全部模型（名字、分类、用途描述、自动摘要、面数、尺寸、快照路径）和场景引用了哪些；给 id 看单个，需要时才带三角面坐标 |
| `studio_model_update` | 改模型的名称、分类、用途描述，也可以让它重新拍快照；几何不动 |
| `studio_render` | 按机位出图，返回图片路径、标签统计与中文描述（镜头焦距 + 九宫格逐格 + 远近朝向） |
| `studio_describe` | 只返回文字描述，不出图，用来先确认机位对不对 |

工作流：`download` 拿到文件 → 用本地编辑器和下面的工具包改 → `upload` 传回 → `render` 看图 → 不满意再改。

## 模型库：导入的模型不放进场景文件

导入的 SKP 白模单独存在 `data/models/` 下，一个模型一个文件；场景里只留一句引用（模型 id）。这样：

- 场景 JSON 始终很小（实测 954 字节），下载、上传、手改都不会搬动几万个三角面
- 模型清单在 `data/models/index.json`，有名字、分类、用途描述、自动摘要、三角面数、包围盒尺寸、快照路径；大模型读这一个文件就知道有哪些模型，不用逐个打开
- 渲染和网页会自动按 id 取几何，不用手动拼

每个模型还带一张快照（`data/models/shots/<id>.png`）：白模的四分之三视角、自动取景、底面贴地。导入后拍一张，大模型看图写用途描述，人也能一眼认出是哪个模型。

| 想看什么 | 怎么拿 |
| --- | --- |
| 有哪些模型 | `studio_models`（或直接读 `data/models/index.json`） |
| 某个场景用了哪些 | `studio_models` 传 `sceneId`，或 `download` 的摘要 |
| 模型长什么样 | 清单里每条都有 `snapshot` 图片路径 |
| 模型的几何 | 一般不用；真要就 `studio_models` 传 `modelId` 加 `withGeometry` |
| 写/改用途描述 | `studio_model_update` 传 `description`，或命令行 `model update` |

## 源码编辑工具包

不跑服务、不走 MCP，直接改场景 JSON，适合本地改源码的 Agent 和手工调参：

```bash
# 地形
node bin/blockout.mjs terrain info    --file data/scenes/outdoor.json
node bin/blockout.mjs terrain raise   --file data/scenes/outdoor.json --center 0.5,0.2 --radius 0.25 --strength 2
node bin/blockout.mjs terrain probe   --file data/scenes/outdoor.json --points "0.5,0.2;0.3,0.5"

# 染色区（湖、瀑布、草地）
node bin/blockout.mjs patch add       --file data/scenes/outdoor.json --label 湖 --color "#7fb6d9" --center 0.3,0.5 --radii 0.15,0.1
node bin/blockout.mjs patch remove    --file data/scenes/outdoor.json --id patch-lake

# 物件与机位
node bin/blockout.mjs object add      --file data/scenes/outdoor.json --json '{"label":"树","shape":"box","position":[2,0,3],"size":[1,4,1],"color":"#6f8a5b"}'
node bin/blockout.mjs camera add      --file data/scenes/outdoor.json --json '{"name":"越肩","position":[1,1.5,2.6],"target":[-0.5,1.2,1]}'
node bin/blockout.mjs validate        --file data/scenes/outdoor.json
```

造形命令（异形体块、门窗洞、曲面屋顶、成排复制），大模型只给参数，三角面由工具算：

```bash
node bin/blockout.mjs shape extrude  --file X --id 主楼 --label 建筑 --profile "0,0;8,0;8,5;5,5;5,9;0,9" --height 12
node bin/blockout.mjs shape loft     --file X --id 扭转塔 --label 建筑 --bottom "0,0;6,0;6,6;0,6" --top "0,0;6,0;6,6;0,6" --y1 40 --twist 120
node bin/blockout.mjs shape revolve  --file X --id 塔身 --label 建筑 --profile "3,0;3,8;2.2,10;0,12"
node bin/blockout.mjs shape hollow   --file X --id 中庭 --label 建筑 --outer "0,0;12,0;12,9;0,9" --inner "3,2;9,2;9,7;3,7" --height 5
node bin/blockout.mjs wall add       --file X --id 正立面 --label 墙 --from 0,0 --to 16,0 --height 10 --thickness 0.3 --openings "2,1.9,1.8,1.7;arch,6,1.4,2,2.6"
node bin/blockout.mjs roof add       --file X --id 屋顶 --label 屋顶 --from 0,4 --to 12,4 --width 12 --height 6 --rise 2.6 --lift 1.1
node bin/blockout.mjs panel add      --file X --id 彩窗 --label 彩窗 --at 2,2,3 --normal 0,0,1 --size 1.2,1.6
node bin/blockout.mjs shape cylinder --file X --id 圆塔 --label 建筑 --at 18,5 --radius 2.6 --height 13.5 --segments 16
node bin/blockout.mjs shape array    --file X --source col-1 --count 5 --offset 1.1,0,0
node bin/blockout.mjs shape list     --file X
```

窗可以开洞，也可以只贴一块有色薄片；视线要穿过洞口才开洞，只是要个窗的颜色块就用贴片。

出图和看描述也在工具包里，不需要服务和 MCP：

```bash
node bin/blockout.mjs describe --file data/scenes/outdoor.json
node bin/blockout.mjs render   --file data/scenes/outdoor.json --camera o-1
node bin/blockout.mjs render   --file data/scenes/outdoor.json --camera o-360 --controls depth,lineart --depth-mode inverse
```

分类配色、改错回退、模型库也在这里：

```bash
node bin/blockout.mjs palette set  --file data/scenes/outdoor.json --label 房子 --color "#e0603c"
node bin/blockout.mjs history      --file data/scenes/outdoor.json
node bin/blockout.mjs undo         --file data/scenes/outdoor.json

node bin/blockout.mjs model list
node bin/blockout.mjs model snapshot --id my-model
node bin/blockout.mjs model update   --id my-model --description "两层民房，白墙坡屋顶，带一楼门廊"
```

每次改文件前都会自动留一份快照（`data/history/cli/`，最近 20 份），改错了 `undo` 退回去。

完整命令用 `node bin/blockout.mjs --help`。

## 导入 SketchUp 白模

只要白模，材质、贴图、样式全部丢弃，统一浅灰；单位从英寸换成米，整体落到地面、平面居中：

```bash
pip install --target tools/skp/vendor skppy
python tools/skp/import_skp.py 模型.skp --out data/scenes/我的模型.json --id my-model
```

导入结果是模型库里的一条记录，加一个只含引用的场景文件；可以直接渲染、写进摆位，也能上传到服务里用网页看。实测一个 1 米立方体：模型文件 872 字节、12 个三角面、尺寸 1.00×1.00×1.00 米，场景文件 954 字节。

## 地形与摆放的口径

- 地形是一张**高程网格**（默认 32×32，可到 96×96），默认全 0 就是平地；抬高、挖低、抹平、平滑都是改这张网格的顶点高度，**不切割网格、不做布尔运算**，所以不会出现重叠面和闪面。
- 湖、瀑布、草地这类**是独立对象**（形状为染色区）：在地形上画一个圈就生成一块，有自己的名字、标签、颜色、中心与半径，可以单独选中、单独改、单独删，也能被大模型按对象读写。它们只改地表颜色与标签，不新增几何，因此同样不会闪面。
- **染色区边界是逐像素判定的**，画出来的圈就是精确的圈，不会像网格那样变成多边形；受分辨率限制的只有高程（山的起伏），不是颜色边界。
- 网页里改错了按「撤销」或 Ctrl+Z 回退。每次写盘前都会自动留一份快照，最多保留 20 步。
- 改完想核对，用 `studio_describe` 先看文字描述（不出图、快），确认机位和标签占比对得上再出图。
- 每个物件的基准点是**包围盒底面的中心**。放到场景里默认**吸附到地形表面**（无需设高度）；想抬高就填相对高度；云、太阳这类天空物件关掉「吸附地形」，用绝对高度。

## 出图与投影

网页右侧「机位」面板里可以直接选投影类型、填毫米焦距或视角、改分辨率，然后点「拍照」。三种投影：

| projection | 说明 |
| --- | --- |
| 不填 / `perspective` | 普通透视，可用 `lens`（毫米焦距）或 `fov`（竖向视场角） |
| `equirect` | 360 全景，等距柱状，默认 4096×2048 |
| `fisheye` | 鱼眼，等距投影，默认 180°，默认 1024×1024 |

透视出图默认 **2× 超采样后再缩回目标分辨率**（`supersample`，可设 1—4），因此 720p 也不会有明显锯齿；全景与鱼眼是六面立方体拼接后双线性重采样，边缘也是平滑的。

方向约定：全景图 u=0.5 处朝 +Z，向右依次是观察者的右手边，与透视出图完全一致，不会左右镜像。

出图文件落在 `data/shots/`，命名 `场景-机位[-投影]-宽x高.png`。

### 控制图：深度、线稿、法线

出图时可以同时要控制图，给 Depth / Lineart / Normal ControlNet 用（不是白模截图本身）：

```
studio_render { sceneId, cameraId, controls: ["depth", "lineart", "normal"] }
```

- **深度**：按机位距离渲染，近亮远暗，背景按最远压成黑色；同一帧内自动归一化
- **线稿**：从标签边界和深度跳变提取轮廓，白底黑线；因为边界来自几何本身，比在截图上跑边缘检测干净，没有材质噪点
- **法线**：直接取几何面朝向，给 Normal ControlNet 备选

三种通道透视和 360 全景都支持；全景是整幅 360 摊平的一套图，线稿在左右接缝处接着画。鱼眼只出白模图，不出控制图。

物件默认参与全部三种控制图。某个物件不该进某张图时，在它的 JSON 里加 `controls` 字段：`"controls": false` 表示三种都不算，写对象如 `"controls": {"depth": false}` 只关掉深度，其他通道照常。白模彩图始终用完整场景，不受这个字段影响。命令行出图读到的摆位文件若带 `sceneId`，会先合并对应的基础场景，墙、窗、天花板也会一起进入白模图和控制图。

三条通道都是独立 PNG，跟白模图同尺寸，可以直接喂给对应的 ControlNet；社区常用做法是 Depth 权重 0.75 左右、线稿作辅助。

## 数据目录

```
data/scenes/*.json    基础场景（物件 + 地形）
data/layouts/*.json   摆位方案（人物位置 + 机位）
data/shots/*.png      出图
```

场景与摆位都是可读的 JSON，直接改也能生效，大模型和人共用同一份数据。

## 目录结构

```
public/          网页端（three.js 编辑 + 预览）
shared/          浏览器与 Node 共用的纯函数（描述生成、地形编辑、吸附摆放）
lib/             存储、CPU 光栅化、出图调度、种子数据
server.mjs       网页 + REST 服务
mcp-server.mjs   MCP 服务（stdio）
test/            端到端、MCP 冒烟、网页验收
```

## 验证命令

```powershell
npm test          # 出图 + 标签 + 描述 + 改场景后重出
npm run test:mcp  # MCP 协议与场景/地形改动
node test/shapes-test.mjs  # 造形命令：面数、尺寸、洞口确实为空、曲面法线
node test/pano-controls-test.mjs  # 全景控制图、天空压黑、鱼眼拒绝出控制图
node test/label-ui-test.mjs  # 需要真实浏览器：彩色标注与颜色对照
node test/model-library-test.mjs  # 模型库：几何、摘要、描述、快照
node test/ui-shot.mjs  # 需要真实浏览器：网页端加载、出图、选地形
```

## 已知边界

- 白模只有纯色与方向光，没有阴影、反射、材质。
- 控制图支持透视和 360 全景；鱼眼只出白模图，不出控制图。
- 造形只做平面轮廓和平面直墙洞口，不做曲面洞口、斜洞和任意形体互相切割（布尔运算）；自由曲面从 SketchUp 导入。
- 洞口和曲面的弧边是折线近似（每 0.1 米一段），贴近看能看出小折线。
- 地形染色区在网页预览里按顶点着色，边缘略呈块状；出图时按像素判定，边缘是准的。
- 鱼眼只做等距投影一种；全景用六面立方体拼，极端近距离物体接缝可能有轻微错位。
- 摆位方案保存时会整份快照，不是增量差异。
- SKP 导入走命令行脚本，网页没有导入按钮；重复使用的组件实例是否逐个保留还没实测。
