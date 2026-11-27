# app.js - three.js 网页端白模场景编辑器

代码路径：`blockout-studio/public/app.js`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

这是白模工作台的网页端：在浏览器里加载一份场景（可叠加摆位方案），用 three.js 显示地形、盒子、人物占位与导入的网格，支持点选、拖动手柄改位置/旋转/尺寸、加物件、刷地形、摆机位、拍照和看画面描述。

它只负责"看与改"，所有持久化都调 `server.mjs` 的接口：读场景与摆位、保存、撤销、按机位出图。需求口径与后端一致：单位米、Y 轴向上、物件基准点是包围盒底面中心、默认吸附地形、地形内坐标 `u/v` 为 0—1。

被谁使用：人在浏览器里直接操作；自动化脚本通过 `window.__studio` 调用（`loadScene`、`shoot`、`project` 等），这也是无头截图与网页验收脚本的入口。

## 入口与输入输出

浏览器加载 `index.html` 后以 ES module 方式执行。启动时用页面 URL 的 `?scene=<id>&layout=<id>` 指定要打开的场景与摆位；带 `?headless` 时给 `<body>` 加 `headless` 类，隐藏两侧面板只留画布（供无头截图）。

对外输出：

- DOM 面板：左侧场景/摆位下拉、保存/撤销/重载、加物件、物件列表、选中面板与快捷键提示；右侧机位列表与机位参数、拍照/生成描述、彩色标注开关与配色面板、预览图与描述文本。
- 网络请求：`GET /api/scenes`、`/api/layouts`、`/api/scenes/<id>`、`/api/layouts/<id>`、`/api/models/<id>?geometry=1`、`PUT` 保存、`POST /api/render`（`inline: true`，拿内联 PNG）、`POST /api/undo`。
- 测试接口 `window.__studio`：`ready` 标志、`loadScene`、`shoot`、`getObjects`/`setObjects`、`listCameras`/`setCameras`、`describe`、`summary`、`project`、`debug`、`setAxis`，另有失败时写入的 `window.__studioError`。

保存语义有两套：选了摆位方案时只写摆位（物件与机位）；没选摆位时写回基础场景的物件与机位。分类配色（`palette`）单独通过一次 `PUT` 写回场景。

## 处理流程与依赖

**加载**：并行拉场景与摆位列表 → 按 id 拉两份文档 → `mergeDocs()` 合并（摆位里同 id 物件覆盖场景，机位优先用摆位的，为空才回落到场景）→ 对 `shape: mesh` 且只有 `modelId` 的物件按需拉一次几何并写回内存（失败只 `console.warn`，不中断）→ 相机位置套用场景 `view` → `rebuild()` 重建场景图并渲染面板。

**物件构造**：地形用 `PlaneGeometry(res, res)` 逐顶点写高度并按染色区/区域着色，`vertexColors` 打开；`billboard` 用一块平面并每帧拷贝相机朝向，同时抬升半高；`mesh` 用 `positions` 造 `BufferGeometry`；其余按 `size` 造盒子并抬升半高（保证基准点是底面中心）。网格物件如果没有法线，就 `computeVertexNormals()` 并把材质设成 `flatShading: true`（平面着色）；带 `normals` 时按每个三角面的法线复制到三个顶点，材质不再开 `flatShading`。

**交互**：`OrbitControls` 转视角、`TransformControls` 拖物件，`W/E/R` 切移动/旋转/缩放，`Delete`/`Backspace` 删除选中物件，`Ctrl+Z` 触发撤销。拖动时禁用轨道控制；`pointerup` 里按位移距离（超过 4 像素）判定是拖动还是点选，避免"拖 A 选中 B"。缩放时把缩放折算回 `size` 并复原手柄缩放，位置存成相对地形的高度。

**地形笔刷**：选中地形后在面板里选抬高/挖低/抹平/平滑，或"在地形上点一块"生成染色区；点击处按地形尺寸换算成 `u/v` 再调 `shared/terrain-ops.mjs` 的编辑函数，改完重建地形几何。染色区在面板里可改颜色、中心、半径、删除。

**机位与出图**：机位列表显示投影类型与焦距/视角标签；面板可改投影（透视/360 全景/鱼眼）、毫米焦距或视角、鱼眼视角、宽高。拍照与生成描述都调 `/api/render`，把当前内存里的物件、机位、`lighting`、`palette` 作为 `merged` 传上去，由服务端 CPU 渲染，网页不自己截图——因此网页出图与 MCP、命令行出图完全一致，且画面里没有网格、坐标轴和手柄。拍照会把内联 PNG 显示到预览并触发浏览器下载；勾选彩色标注时再传 `labelColors`，把颜色对照表打印到描述区。

依赖：`three` 与其 `addons`（`OrbitControls`、`TransformControls`），由 `index.html` 的 importmap 指向本地 `public/vendor/`；以及 `shared/describe.mjs`、`shared/terrain-ops.mjs`、`shared/placement.mjs`（被服务端同时以 `/shared/` 提供）。没有任何外网请求。

## 约束、异常与日志

- 所有改动物件、机位的操作只改内存，必须点"保存"才写盘；"撤销"走服务端快照，会先于内存改动，未保存的改动不会进快照。
- 删除物件、删除机位、删除染色区同样只改内存，保存前刷新页面会丢失。
- 保存时无论走摆位还是基础场景，都会先过 `sanitizeObjects()` 剥掉按需拉下来的模型几何、只留 `modelId`，场景文件不会因为预览加载过模型而变大。
- `makeMesh()` 用 `shared/placement.mjs` 的 `placed()` 算位置（含地形吸附），与出图、MCP 渲染同一套规则，预览高度与成图一致；天空物（关闭吸附）与导入网格按绝对高度放置。
- 启动失败（接口不通、场景 id 不存在）时把错误写到 `window.__studioError` 并在控制台打印，页面保持空白，没有用户可见的错误提示。
- 没有自己的日志文件；排查时看浏览器控制台与服务端返回的 `error`。

## 验证与限制

- `test/ui-shot.mjs`、`test/label-ui-test.mjs`、`test/select-test.mjs`、`test/model-scene-test.mjs` 通过 `window.__studio` 打开页面、出图、选物件、验证标注与模型加载，需要真实浏览器与 `puppeteer-core`。
- `test/shapes-test.mjs` 覆盖造形结果，不经过本文件。
- 未验证：地形笔刷的地形编辑只在浏览器里人工验证；`?headless` 只影响样式，其行为依赖截图脚本；缩放后 `size` 与 `baseSize` 的一致性没有自动断言。
- 已知限制：没有多选框选、没有复制粘贴、没有拖入模型文件；没有撤销内存改动（只有服务端快照）；机位不能直接拖拽调位置，只能"用当前视角建机位"再改数值；地形染色区在网页里按顶点着色，边缘略呈块状（出图按像素判定是准的）。
