# models.mjs - 模型库：几何、描述、快照与引用补全

代码路径：`blockout-studio/lib/models.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

导入的 SketchUp 白模动辄几万个三角面，写进场景 JSON 会让下载、上传、手改都变得笨重。这个文件把模型几何单独存成文件、场景里只留一句 `modelId` 引用。

模型库不只是几何仓库：每个模型还带**用途描述**和**快照图**。描述说清这栋房子是什么、什么风格、能演什么场景；快照是这个模型的白模照片。大模型先看图再写描述，后续调用方按描述判断模型能不能用在这个镜头里。见 [白模服务使用说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模服务使用说明.md) 第 3、5.3、5.4、10 节与 [白模工作台说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模工作台说明.md) 第 5、8 节。

## 入口与输入输出

**读**

- `listModels()` → 模型清单，不读几何；每条含 `id`、`name`、`label`、`type`、`facing`、`description`、`autoSummary`、`triangles`、`bbox`、`source`、`importedAt`、`snapshot`、`snapshotAt`。索引文件缺失或损坏时返回空数组；早期条目没有摘要时按包围盒现算，不改文件。
- `loadModel(id)` → 完整模型文档（含 `positions`）；没有 id、文件缺失或 JSON 损坏时返回 `null`。
- `modelRefs(objects)` → 场景里按模型归类的引用清单（`modelId`、`name`、`label`、`description`、`triangles`、`bbox`、`snapshot`、`usedBy`），不读几何坐标。
- `resolveMeshObjects(objects)` → **渲染前使用**：把 `shape === 'mesh'` 且没有内嵌 `positions` 的物件按 `modelId` 补上几何，返回新数组，不改原数据。
- `snapshotPath(id)` → 快照图片的绝对路径 `data/models/shots/<id>.png`。

**写**

- `saveModel({ id, name, label, type, facing, description, positions, source })` → 写入的完整文档。`positions` 必须是 9 的倍数且至少 9 个数，否则抛 `positions 必须是 9 的倍数（每 9 个数一个三角形）`；写入时补 `triangles`、`bbox`、`autoSummary`、`importedAt`，并刷新索引。
- `updateModel(id, fields)` → 改 `name`、`label`、`type`、`facing`、`description`、`snapshot`、`snapshotAt`，几何不动；模型不存在时抛 `模型库里没有 <id>`。
- `snapshotModel(id, { width, height })` → 拍快照：白模、四分之三视角、自动取景、底面贴地，写到 `snapshotPath`，同时把路径记回模型与索引，返回 `{ id, path, bytes, size }`。
- `removeModel(id)`：从索引移除、删模型文件、删快照、清缓存；文件不存在不报错。
- `autoSummaryOf({ bbox, triangles })` → 一句话摘要「长×高×宽 米，N 个三角面」，给大模型写描述时打底。

**存储位置**：`data/models/<id>.json`、索引 `data/models/index.json`（结构 `{ models: [...] }`，按 id 排序）、快照 `data/models/shots/<id>.png`。这个目录按**模块文件位置**解析（`lib/..`），不是 `process.cwd()`——与 `store.mjs` 的 `DATA_DIR` 规则不同。

## 处理流程与依赖

1. **导入**：`tools/skp/import_skp.py` 直接写模型文件与索引（不经过这个模块）；之后的命令行走 `saveModel` / `updateModel`。
2. **拍快照**：`snapshotModel` 组装一个只有「地面 + 这个模型」的临时场景，相机沿 (0.6, 0.5, 0.8) 方向、用 `fitDistance` 把包围盒八个角按实际投影算出距离（迭代六次收敛），再用 `raster.renderScene` 出图。地面让模型有落地感，主光从相机一侧打过来，正面才看得清。
3. **写描述**：`updateModel` 只改元信息，重写模型文件（临时文件 + `rename`）并刷新索引，缓存同步更新。
4. **渲染取值**：`raster.buildTriangles` 先调 `resolveMeshObjects`，再按 `positions`（加物件 `position` 偏移）生成三角面。`loadModel` 有进程内缓存，同一模型只读一次盘。
5. **删除**：只影响模型库、索引与快照，不会回头改引用它的场景；引用悬空由渲染与上传校验各自处理。

## 约束、异常与日志

- 模型文档字段：`id`、`name`、`label`、`type`（粗类型）、`facing`（正面朝向角，0 朝 +Z）、`description`、`autoSummary`、`triangles`、`bbox`（`size`/`min`/`max`）、`source`、`importedAt`、`snapshot`、`snapshotAt`、`positions`。`positions` 是扁平局部坐标，9 个数一个三角形，基准点是包围盒底面中心。
- 索引里只放元数据，不放几何；`snapshot` 存相对路径（`shots/<id>.png`），对外返回绝对路径。
- **缓存不感知外部改动**：直接改 `data/models/*.json` 后，正在运行的进程仍返回旧内容，需要重启服务或走 `saveModel` / `updateModel` / `removeModel`。
- **引用悬空是静默的**：`resolveMeshObjects` 找不到模型就原样返回该物件，渲染时它没有 `positions`、不会出现在图上，也不报警告；上传校验会拦（报「引用的模型不存在」），直接改文件不会。
- 快照失败（模型不存在）直接抛错，不会写半个文件；快照尺寸默认 640×480，可按模型大小调。
- 所有同步 I/O，没有日志，异常直接抛出。

## 验证与限制

`test/model-library-test.mjs` 覆盖：保存与包围盒、自动摘要、清单同步、描述与分类写入、快照生成（合法 PNG、尺寸正确、路径与索引一致）、删除后清理。`test/mcp-smoke.mjs` 验证 `studio_models` 返回的每条都带摘要与快照字段；端到端与网页验收验证引用模型的场景能打开并出图。实测 4 个重复组件导入后为 48 个三角面、尺寸 10×1×1 米，快照 640×480。

未验证：上万面的复杂模型（出图会明显变慢）、带开洞的 SKP、真实 SketchUp 商业文件。

限制：模型只能整体引用与整体删除，不能单独选中内部构件；没有减面、没有版本号、没有并发写保护；索引与模型文件不是事务写入（先写模型文件、再写索引），两次写入之间进程中断会出现索引与文件不一致。
