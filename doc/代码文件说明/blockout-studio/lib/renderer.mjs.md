# renderer.mjs - 按机位出白模图、标注图与控制图

代码路径：`blockout-studio/lib/renderer.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

把「合并后的场景 + 机位列表」变成落盘图片，并统一命名、分辨率与返回结构。它是网页拍照、MCP `studio_render`、命令行工具包三条入口共用的出图调度层：投影分派给 `raster.mjs`，自己只管选尺寸、选机位、拼文件名、写文件、汇总结果。见 [白模服务使用说明]() 第 5 节。

## 入口与输入输出

三个导出函数，签名都以 `{ merged, camera(s), width, height, outDir }` 为主：

- `renderCameras({ merged, cameras, width = 1280, height = 720, outDir = null })` → `{ ok: true, shots: [...] }`。每张 `shot` 含 `camera`（回写实际宽高）、`name`、`bytes`、`stats`（标签统计）、`ms`，给了 `outDir` 时另有 `path`，否则带 `png`。
- `renderLabelColors({ merged, camera, width, height, outDir, mode = 'category', palette = null })` → `{ ok, width, height, legend, path | png }`；`mode` 为 `object` 时文件名带 `-obj`，`legend` 是颜色/名字/分类/像素/占比的对照表。
- `renderControls({ merged, camera, width, height, outDir, controls = ['depth','lineart','normal'], supersample = 1, depthMode = 'linear' })` → `{ ok, width, height, files: { depth?, lineart?, normal? } }`，`files` 的每个值是文件路径（给了 `outDir`）或 PNG Buffer。

`merged` 是 `store.mjs` 的 `mergeSceneLayout` 结果（渲染前 `raster.mjs` 会再补模型几何与地形吸附）。

## 处理流程与依赖

1. **投影判定**：`projectionOf(cam)` 只认 `equirect`、`fisheye`，其余一律当 `perspective`。
2. **尺寸优先级**：机位里存的 `cam.width` / `cam.height` **优先于调用方传入的默认值**。全景缺省 4096×2048；鱼眼 `width` 缺省 1024、`height` 缺省等于 `width`（方图）；透视缺省用调用方的 1280×720。返回的 `camera.width/height` 是实际使用的尺寸。
3. **分派**：透视走 `renderScene`（`supersample: cam.supersample ?? 2`）；全景走 `renderPano`（`cubeSize: cam.cubeSize || 1024`、`yaw: cam.yaw || 0`）；鱼眼走 `renderFisheye`（`fovDeg: cam.fisheyeFov || 180`）。
4. **命名**：`<场景id>-<机位id><投影后缀>-<宽>x<高>.png`，透视无后缀、全景 `-equirect`、鱼眼 `-fisheye`；控制图再加 `-depth`（视差模式 `-depth-inv`）、`-lineart`、`-normal`；标注图为 `-labels` 或 `-labels-obj`。
5. **写盘**：给了 `outDir` 就 `mkdir -p` 后逐个写 PNG；没给就把 Buffer 放回返回值，供 HTTP 内联成 data URL。

控制图的缓冲来源与机位投影一致：全景调 `renderPanoBuffers`（立方体面尺寸取 `min(cam.cubeSize || 1024, max(256, W/4))`），透视调 `renderBuffers`，`wrapX` 只在全景时为真。每个通道先经 `mergedForControl` 取自己的物件范围（物件 `controls` 可关掉某类控制图）；没有物件声明关闭时三张图共用同一份缓冲，不重复光栅化。

## 约束、异常与日志

- **鱼眼不出控制图**：`renderControls` 一发现 `projection === 'fisheye'` 就抛 `鱼眼机位暂不支持控制图，改用透视或全景机位`，调用方（MCP、命令行）直接收到错误文本。
- 控制图的 `supersample` 由调用方给，默认 1；像素尺寸是 `w * supersample × h * supersample`。
- 不校验尺寸与机位字段；`merged` 缺 `objects` 时出的是纯天空图。没有日志输出，异常直接抛出。

## 验证与限制

`test/e2e.mjs`、`test/pano-controls-test.mjs` 与 `test/debug/*` 脚本覆盖了三种投影的出图、控制图落盘与命名；README 记录的实测性能为 720p 约 0.4—1.3 秒、全景约 2—3 秒。

限制与需注意之处：

- 控制图在 `supersample > 1` 时文件名仍写 `w×h`，实际像素是放大后的尺寸，文件名与像素不一致。
- `renderLabelColors` 最终走 `raster.renderLabelMap`，而后者只实现透视缓冲；拿 `equirect` / `fisheye` 机位调用会用透视相机在目标尺寸上出标注图（全景机位因此没有 360° 语义），当前调用链（MCP、网页）对全景机位也会照此执行。
- 全景控制图的立方体面尺寸会被压到约 1/4 宽度，控制图分辨率越高，重采样细节越依赖这个立方体尺寸。
