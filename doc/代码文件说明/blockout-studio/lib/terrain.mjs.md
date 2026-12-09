# terrain.mjs - 地形高程编辑的 Node 侧入口与统计

代码路径：`blockout-studio/lib/terrain.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

地形是一张高程网格，网页与 Node 用同一套编辑逻辑。这个文件是 Node 侧的入口：把 `shared/terrain-ops.mjs` 的纯函数原样再导出，另外补三件只有服务端才需要的能力——地形摘要、高程夹取、整份高程替换。见 [白模工作台说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模工作台说明.md) 第 3 节与 [白模服务使用说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模服务使用说明.md) 第 7 节。

## 入口与输入输出

**再导出**（实现都在 `shared/terrain-ops.mjs`，语义见该文件的说明）：`TERRAIN_DEFAULT_RES`、`terrainRes`、`ensureHeights`、`editTerrain`、`setRegion`、`removeRegion`、`regionAt`、`terrainBounds`、`pointInPoly`、`heightAt`、`surfaceYAt`。

**本文件新增**

- `terrainInfo(obj)`：先补齐高程，再返回 `{ id, name, resolution, size, vertices, triangles, heightMin, heightMax, regions }`。`vertices` 是 `heights.length`，`triangles` 是 `resolution² × 2`，`regions` 只列旧的椭圆/多边形染色区（不含独立成对象的 `patch`）。
- `clampHeights(obj, { min, max })`：把高程夹到区间内，保留 4 位小数，返回 `{ vertices }`。适合把异常尖峰压回合理范围。
- `setHeights(obj, heights)`：整份替换高程，长度必须等于 `(resolution+1)²`，否则抛 `高程数组长度应为 N（resolution=R 的 (n+1)²）`；写回时保留 4 位小数。

## 处理流程与依赖

调用方（命令行工具包 `bin/blockout.mjs`、MCP 上传校验、种子数据）都是先拿到地形物件，再调这里的函数：`ensureHeights` 保证网格尺寸正确，`editTerrain` 改高程，`setRegion`/`removeRegion` 维护表面染色区，`terrainInfo` 用于汇报，`heightAt`/`surfaceYAt` 用于摆放高度查询。函数全部原地修改传入的 `obj`，没有返回值副本。

## 约束、异常与日志

- `resolution` 夹在 4—96，缺省 32；高程数量必须是 `(resolution+1)²`。
- 与 `shared/terrain-ops.mjs` 的差别：那边的 `ensureHeights` 在长度不符时**静默重建为全 0**，这边的 `setHeights` 是**严格模式**，长度不对直接报错。要覆盖已有地形请用 `setHeights`，避免误把山抹平。
- `terrainInfo` 报错文案里的 `(n+1)²` 是把变量名写进了提示，实际含义是 `(resolution+1)²`；按这条错误提示排查时以 `resolution` 为准。
- 没有日志，异常直接抛出。

## 验证与限制

地形编辑通过端到端测试与工具包命令实测（抬高、挖低、抹平、平滑、取某点高度、摘要输出），MCP 上传校验会拒绝高程数量不符的场景。

限制：只改高程与表面颜色，不切割网格、不做布尔运算，因此不会有重叠面和闪面，也做不出悬挑、洞穴这类拓扑变化；`terrainInfo` 不含 `patch` 对象的信息；`clampHeights` 只在给定 `min`/`max` 时生效，没给就只做 4 位小数规整。
