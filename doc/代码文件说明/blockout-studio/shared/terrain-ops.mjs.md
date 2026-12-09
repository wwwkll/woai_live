# terrain-ops.mjs - 地形高程与染色区的纯函数编辑

代码路径：`blockout-studio/shared/terrain-ops.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

地形是一张高程网格，网页（预览与拖拽抬地形）、Node（命令行工具包、MCP 上传校验、种子数据）、渲染（按地面高度吸附、按高程三角化）都要用同一套算法。这个文件就是那份共享实现：只改高程与表面颜色，**不切割网格、不做布尔运算**，因此不会产生重叠面与闪面。见 [白模工作台说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模工作台说明.md) 第 3 节与 [白模服务使用说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模服务使用说明.md) 第 4、7 节。

## 入口与输入输出

- `TERRAIN_DEFAULT_RES = 32`；`terrainRes(obj)` 把 `resolution` 夹到 4—96（缺省 32）。
- `ensureHeights(obj)`：保证 `heights` 数量为 `(resolution+1)²`，**长度不符时静默重建为全 0**，并补 `regions: []`；返回同一个对象。
- `editTerrain(obj, opt)`：圆形区域编辑。`opt = { center: [u,v], radius, strength, op }`，`op` 取 `raise`（抬高）、`lower`（挖低）、`flatten`（抹平到 `strength` 这个绝对高度）、`smooth`（向 3×3 邻域均值靠拢）。返回 `{ touched, vertices }`。
- `setRegion(obj, region)` / `removeRegion(obj, id)`：维护旧的椭圆/多边形染色区（`regions`），按 id 覆盖或新增，缺 id 时自动生成 `region-<时间基36>`。
- `regionAt(obj, u, v)` / `patchAt(patches, u, v)`：按归一化坐标判断落在哪个染色区/贴片里，后出现的覆盖先出现的。
- `pointInPoly(u, v, pts)`：射线法点在多边形内。
- `terrainBounds(obj)`：高程最小/最大值（空网格返回 0/0）。
- `heightAt(obj, u, v)`：双线性插值取该处高程（米），`u/v` 先夹到 0—1。
- `surfaceYAt(terrains, x, z)`：给一组地形与世界坐标，返回地表高度；落在所有地形范围外返回 0，多块地形重叠时取最高的一块。

## 处理流程与依赖

1. **网格约定**：`heights` 是行优先的 `(resolution+1) × (resolution+1)` 数组，下标 `iz * (resolution+1) + ix`；`u/v` 是 0—1 的归一化内坐标，`(0,0)` 在地形一角、`(1,1)` 在对角，与渲染时的平面坐标换算一致。
2. **衰减**：`smoothFalloff(t) = 0.5 - 0.5·cos(π(1-t))`，圆形区域内中心最强、边界为 0，`t ≥ 1` 直接不参与，避免出现硬边。
3. **编辑**：每次编辑先复制一份 `src`，所有顶点都基于这份原始高程计算，因此同一次调用里不会出现「先改的点影响后改的点」；`smooth` 取的是 `src` 的 3×3 均值（越界邻居跳过、按实际个数平均）。结束后统一保留 4 位小数。
4. **染色区**：`regionAt` 支持 `ellipse`（`center` + `radii`）与 `polygon`（`points`）；`type` 为空按椭圆处理。`patchAt` 是同一套判定，用于独立成对象的染色区（湖、瀑布）。
5. **取高**：`heightAt` 用 `floor` 定位格子再做双线性插值，边界处索引夹到 `res-1`；`surfaceYAt` 加上地形自身的 `position[1]`。

## 约束、异常与日志

- **静默重建是本文件最容易踩的坑**：`ensureHeights` 发现高程数量不对会直接换成全 0，不报错。要严格保留数据请用 `lib/terrain.mjs` 的 `setHeights`（长度不符直接抛错）。
- `radius` 下限 0.01、缺省 0.2；`strength` 缺省 1；`center` 缺省 `[0.5, 0.5]`；`op` 缺省 `raise`，传了未知值时不改高程但 `touched` 照常计数（不报错）。
- 所有函数原地修改传入对象，不返回副本；没有日志、没有异步、没有文件访问。
- 高程只影响渲染与吸附，不会改动 `size`、`position`、`resolution` 之外的结构。

## 验证与限制

地形编辑通过命令行工具包与端到端测试实测（抬高、挖低、抹平、平滑、取点高度、摘要），种子场景的山/湖即由 `editTerrain` 生成；MCP 上传会拒绝高程数量不符的场景。

限制：只做高程编辑与表面染色，没有拓扑变化（悬挑、洞穴、悬崖倒挂都做不出）；`resolution` 上限 96，起伏细节受网格密度限制；染色区边界在出图时按像素判定、在网页预览里按顶点着色，两边观感略有差异；`flatten` 的 `strength` 是绝对高度而不是相对量；`editTerrain` 对大半径、高分辨率地形是逐顶点循环，没有分块或并行。
