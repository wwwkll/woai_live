# blockout.mjs - 本地命令行工具包，直接改场景文件

代码路径：`blockout-studio/bin/blockout.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

给本机改白模场景的人或 Agent 提供一个**不起服务、不走 MCP** 的入口：直接读写 `data/scenes/*.json`、`data/layouts/*.json` 这两个场景文件，改完立刻生效，因为网页端、MCP 与它读的是同一份 JSON。

典型调用者有三类：本地改场景的 Agent（先 `--help` 看命令，再按需调）、人工调参（抬高地形、开个窗、复制一排队列）、以及需要批量造形的脚本。它把"参数换算成三角面"的工作放在工具里，调用方只给尺寸与位置。

坐标系与摆放口径必须与白模服务一致：单位米、Y 轴向上、物件基准点是包围盒底面中心、地形内坐标 `u/v` 取 0 到 1（`(0,0)` 在西北角）。这些口径写在命令帮助里，也是本文件所有坐标参数的隐含前提。

## 入口与输入输出

入口是 `node bin/blockout.mjs <命令> [子命令] --file <场景.json> [各命令参数]`。`--help`/`-h`/不带参数时打印分组的命令清单并正常退出。

命令行统一使用 `--file` 指定场景 JSON；其余参数由各命令自行消费，形式为 `--key value` 或只写 `--key`（后者按布尔真处理）。参数值里不出现空格时可省略引号，出现空格或 JSON 时必须加引号。

命令共 39 条，按用途分七组：地形 6、染色区 3、物件与机位 7、造形 10、检查 1、出图与描述 2、分类配色与回退 5、模型库 5。命令名在代码里是点号键（如 `terrain.info`），命令行里写成空格分隔的 `terrain info`。

| 组 | 条数 | 命令 |
| --- | --- | --- |
| 地形 | 6 | `terrain info`、`terrain raise`、`terrain lower`、`terrain flatten`、`terrain smooth`、`terrain probe` |
| 染色区 | 3 | `patch list`、`patch add`、`patch remove` |
| 物件与机位 | 7 | `object list/add/update/remove`、`camera add/remove`、`color set` |
| 造形 | 10 | `shape extrude/loft/revolve/hollow/cylinder/array/list`、`wall add`、`roof add`、`panel add` |
| 检查 | 1 | `validate` |
| 出图与描述 | 2 | `render`、`describe` |
| 分类配色与回退 | 5 | `palette list/set/remove`、`history`、`undo` |
| 模型库 | 5 | `model list/show/snapshot/update/remove` |

造形命令有两类写法，作用相同，只是历史命名不同：`shape xxx`（拉伸、放样、旋转体、空心体量、圆柱、阵列、清单）与 `xxx add`（墙、屋顶、贴片）。维护时新增造形命令按 `shape xxx` 归类即可，在 `commands` 表里加对应条目。

`render` 按机位出图，参数为 `--camera <机位 id|all>`、`--width/--height`（覆盖机位里存的分辨率）、`--out`（默认 `data/shots`）、`--controls`（`depth,lineart,normal`，逗号分隔）、`--depth-mode`（`inverse` 或默认 `linear`）、`--labels`（`category` 或 `object`，只对透视机位有效）。`describe` 只出文字描述，不出图，固定按 640×360 内存渲染后取统计，不落盘。

`render` 与 `describe` 读到的文件若带 `sceneId`（摆位文件），会先按 id 找到基础场景并合并，墙、窗、天花板等场景物件因此进入白模图与深度/线稿；文件名不等于文档 id 时也能找到。物件若写了 `controls` 字段，可单独关掉某类控制图（默认全部参与），用 `object update` 的补丁直接设置即可。

`palette` 改场景根上的分类配色表（`--label` 分类名、`--color` 写成 `#rrggbb`），影响的是彩色标注图，白模图仍按物件自己的 `color` 渲染。`history`/`undo` 是文件级撤销，快照放在 `data/history/cli/`，与网页撤销（服务端快照）互不干扰。

`model` 这组不带 `--file`，直接操作 `data/models/`：`snapshot` 是拍一张四分之三视角的白模照片（自动取景、底面贴地），`update` 写用途描述、分类、类型与正面朝向，两者合起来就是“导入 → 看图 → 写描述”的流程。

所有命令的成功结果都以 JSON 打印到标准输出（缩进 2 空格），没有额外的日志行、进度条或彩色输出，便于管道与程序解析。写文件的命令返回里带 `saved` 绝对路径，便于确认改到了哪一份。

失败时的约定：中文错误信息打到标准错误，前缀为 `出错：`，进程退出码为 1；命令名无法识别时提示 `未知命令：...` 并置退出码 2。任何一条命令出错都不会写文件。

## 处理流程与依赖

主流程很短：解析参数 → 找到命令函数 → 读文件 → 改文档对象 → 写回 → 打印结果。

- 读：`load()` 把 `--file` 按当前工作目录解析成绝对路径，读文本并 `JSON.parse`；缺 `--file` 直接报"缺少 --file 参数（场景 JSON 路径）"。
- 写：`save()` 先把当前文件复制到 `data/history/cli/<扁平化文件名>/` 留一份快照（最多 20 份），再以两空格缩进重写整份 JSON 并补尾换行。`undo` 按快照回退，回退本身不再留快照。没有临时文件与并发控制。
- 造形：先由 `lib/shapes.mjs` 算出三角面数组，再交给 `meshObject()` 归一化（把顶点平移成以包围盒中心为原点、把包围盒中心写成 `position`），最后推入 `objects`。因此造形产物就是普通网格物件，网页、出图、`shape list` 一视同仁。
- 地形与染色区：抬升/挖低/抹平/平滑走 `lib/terrain.mjs` 的高程网格编辑；染色区是独立物件（`shape: patch`），只改地表颜色，不加面。
- 出图与描述：`render`/`describe` 先按 `lib/models.mjs` 把场景里 `modelId` 引用的几何补进来，再调 `lib/renderer.mjs` 的 CPU 光栅化渲染器，标签与中文描述来自 `shared/describe.mjs`。这条链与 MCP 的 `studio_render`/`studio_describe` 是同一套实现。

依赖只有本仓库内的 `lib/terrain.mjs`、`lib/shapes.mjs`、`lib/renderer.mjs`、`lib/models.mjs` 与 `shared/describe.mjs`，以及 Node 内置的 `fs/promises`、`path`。不加载 `three`，不需要浏览器。

## 约束、异常与日志

- 只有 `--help` 与 `model xxx` 不需要 `--file`；其他命令缺 `--file` 一律报错退出。
- 数值参数统一用逗号分隔，个数与含义由命令决定（`--center u,v`、`--size 宽,高`、`--at x,y,z`、`--points "u,v;u,v"`）；格式不对时报"某某需要 N 个用逗号分开的数字"。
- 物件 `id` 重复、地形不存在、染色区不存在、机位不存在都会有中文提示；`terrain` 未指定时取文件里第一个 `shape: terrain` 的物件。
- 造形命令的 `--id` 可省略，省略时按 `kind-时间戳` 生成，便于连续追加；`shape array` 复制出的 id 冲突时自动加数字后缀。
- `validate` 做的是机械检查，不保证画面正确：物件 `id` 缺失或重复、`shape` 不在允许集合、地形高程数量不等于 `(resolution+1)²`、染色区缺 `center/radii` 或不足 3 个 `points`、网格既无合法 `positions` 也无 `modelId`、`normals` 数量不等于三角面数、机位缺 `id` 或 `position` 不是三个数。它不校验 `modelId` 指向的模型是否真的存在，也不校验机位朝向是否合理。
- `undo` 只在同一份文件的历史快照里回退，跨文件不会互相影响；快照按扁平化的文件路径分目录存放，同名不同目录的文件不会串。
- 工具包不写日志文件，只有标准输出/标准错误；调试时以命令返回的 JSON 和文件时间为准。
- 直接对同一文件并发执行两条写命令会互相覆盖，没有加锁；需要并行时按不同文件拆开。

## 验证与限制

- `--help` 输出即为命令的权威清单，新增或改名命令应同步这里的说明与索引。
- 造形命令的面数、尺寸、洞口确实为空、曲面法线由 `test/shapes-test.mjs` 覆盖；场景读写与出图的端到端路径由 `test/e2e.mjs` 覆盖；模型库的保存、摘要、描述、快照与删除由 `test/model-library-test.mjs` 覆盖；`palette` 与 `undo` 由 `test/mcp-smoke.mjs`（配色经上传往返）与人工核对覆盖。
- 未覆盖的部分：`render` 的彩色标注参数只有示例与人工核对，没有独立的自动化断言；`undo --steps` 多步回退只有人工验证；`object update` 使用浅合并，删字段需要显式写空值，这点没有测试保障。
- 已知能力边界：造形只做平面轮廓与平面直墙洞口，不做曲面洞口、斜洞与任意形体布尔运算；弧边是折线近似。需要这些形体时从 SketchUp 导入，导入后仍可用本工具包调位置与机位。
