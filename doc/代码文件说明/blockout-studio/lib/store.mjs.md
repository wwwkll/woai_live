# store.mjs - 场景与摆位的读写、快照撤销与合并

代码路径：`blockout-studio/lib/store.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

白模工作台的数据只有两层：**基础场景**（固定布景：地形、房子、教室墙面）与**摆位方案**（每个镜头的差异：人物位置、机位）。这个文件是这两层数据的唯一落盘入口，负责目录约定、id 校验、整份写入、写前快照与撤销、批量补丁，以及渲染前的合并。见 [白模工作台说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模工作台说明.md) 第 5 节与 [白模服务使用说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模服务使用说明.md) 第 3 节。

## 入口与输入输出

- `DATA_DIR`：`path.resolve(process.cwd(), 'data')`，即**按启动时的当前目录**解析。子目录 `scenes/`、`layouts/`、`shots/`、`history/` 由 `ensureDirs()` 创建。因此命令必须在项目目录执行；在别处启动会把数据写到别处。
- `assertId(id)`：只接受 `^[a-zA-Z0-9_-]{1,64}$`，否则抛 `非法 id`。所有按 id 取文件的入口都会先过这一关，避免路径穿越。
- `readDoc(kind, id)`：返回解析后的对象；文件不存在返回 `null`；文件为空或 JSON 损坏直接抛错（不会静默当成空文档）。
- `findDoc(kind, id)`：先按文件名读；读不到再扫同一目录逐份解析，按文档里的 `id` 字段匹配（文件名不一定等于文档 id，例如 `ep01-loc01-classroom-r5.json` 的 id 是 `EP01-LOC01`）；都没有返回 `null`，坏文件跳过。
- `writeDoc(kind, id, doc)`：先尽力把旧内容压一份快照，再写临时文件并 `rename` 覆盖，避免半截文件；返回写入的文档。

基础场景首次通过 MCP 保存时记录审核轮次。后续写入和快照撤销保留该轮次，供上传回执区分首次独立检查和原作者自检。
- `listDocs(kind)`：列出目录下 id 合法且能解析的文档，返回 `{ id, name, sceneId }`，跳过临时文件与非法名字。
- `listHistory(kind, id)` / `undoDoc(kind, id)`：查看与回退快照；撤销成功返回 `{ ok: true, doc, remaining }`，没有可撤销项返回 `{ ok: false, reason }`。
- `applyOps(kind, id, ops, { createIfMissing })`：对一份文档连续执行物件/机位操作，最后一次写盘，返回 `{ doc, results }`。
- `mergeSceneLayout(scene, layout)`：把基础场景与摆位方案合成渲染与网页用的单一文档。
- `shotsDir()`：出图目录；`newId(prefix)`：进程内自增的临时 id（`前缀-时间基36+序号`）。

`kind` 实际只区分 `'scene'` 与 `'layout'`：`fileOf` 只判断是否等于 `'scene'`，其他值一律当摆位处理。

## 处理流程与依赖

**补丁**：`applyOps` 按 op 名后缀分派——`*_object` 走物件、`*_camera` 走机位，其余抛 `未知操作`。

- `add_object` 会补默认值：`id`（自动生成）、`name`、`label`（`未分类`）、`shape`（`box`）、`position`、`size`、`rotation`；`shape === 'patch'` 时补 `type`（`ellipse`）、`center`、`radii`、`color`。
- `update_object` / `update_camera` 用 `Object.assign` 合并补丁，并强制保留原 `id`；找不到目标抛错。
- `remove_object` / `remove_camera` 按 id 删除；找不到抛错。
- `createIfMissing` 为真且文档不存在时，按 kind 造一份空文档（场景带 `unit: 'meter'`，摆位带 `sceneId: null`）。

**合并**：物件以场景为底，摆位里的同名 id 覆盖字段、新 id 追加；机位**只取摆位里有的那份列表**，摆位没写机位时才回退场景机位；`lighting`、`palette` 取场景（`palette` 缺失时回退摆位），`id` 取场景 id，`name` 优先取摆位名。合并结果里的物件仍是相对高度的原始数据，吸附在渲染前由 `shared/placement.mjs` 完成。

**快照**：每次覆盖写之前把旧文件原样存到 `data/history/<kind>/<id>/<毫秒时间戳>-<随机>.json`，按文件名排序后只保留最近 20 份。`undoDoc` 把最新一份快照写回并删除该快照；写回本身**不产生新快照**，所以撤销不可重做。

## 约束、异常与日志

- 版本号不在本文件：MCP 层的 `studio_download` / `studio_upload` 用文件文本的 sha256 前 16 位当版本号做冲突检查，本文件不维护任何版本字段。
- 本文件不做字段级校验：shape 取值、高程长度、机位参数等结构校验在 MCP 上传路径上完成，直接调 `writeDoc` 或 `/api/scenes/:id` 会原样落盘。
- 写入是单文件原子替换，但**没有跨进程锁**：网页、MCP、命令行同时写同一份文档时后写者覆盖先写者，只能靠版本号在上传侧发现。
- 没有日志输出；错误以异常抛出，由 HTTP 层转 500、MCP 层转 `isError` 文本。错误消息为中文（`找不到物件 X`、`找不到场景 X`、`未知物件操作 X`）。

## 验证与限制

端到端测试覆盖了「改摆位 → 合并 → 出图 → 描述随之变化」与撤销链路；MCP 测试覆盖版本冲突拒绝。未做单元测试，也没有并发写用例。

已知限制：快照上限 20 份且没有过期清理之外的策略；撤销只能一步步回退、不能前进；`listDocs` 会逐份读取并解析整个文件，文档数量大时列表会变慢；`DATA_DIR` 依赖 `process.cwd()`，而模型库目录按模块位置解析（见 `models.mjs`），两者在非项目目录启动时会分叉。
