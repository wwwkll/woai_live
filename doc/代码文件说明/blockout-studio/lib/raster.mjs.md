# raster.mjs - 纯 CPU 光栅化出图与三种控制图

代码路径：`blockout-studio/lib/raster.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

白模出图不启动浏览器、不调用显卡：这个文件用纯 JavaScript 把场景三角面光栅化成 RGB 图，同时留下深度、标签、法线三类缓冲，再据此生成给 ControlNet 用的深度图、线稿、法线图，以及带颜色对照表的彩色标注图。三种投影都在这一层实现：`perspective` 透视、`equirect` 360 全景（等距柱状）、`fisheye` 鱼眼（等距投影）。见 [白模工作台说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模工作台说明.md) 第 6 节与 [白模服务使用说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模服务使用说明.md) 第 5 节。

## 入口与输入输出

**出白模图**

- `renderScene({ merged, camera, width, height, supersample })`：透视出图，返回 `{ png, stats }`。`supersample` 默认 2、夹在 1—4，内部按 `width*ss × height*ss` 渲染后再降采样。
- `renderPano({ merged, eye, width, height, cubeSize, yaw })`：360 全景，默认 4096×2048，返回 `{ png, stats }`。
- `renderFisheye({ merged, camera, width, height, cubeSize, fovDeg })`：鱼眼，默认 180° 视角，返回 `{ png, stats }`。**不返回缓冲**，因此这一投影没有控制图。
- `renderBuffers({ merged, camera, width, height, basis })`：透视投影的原始缓冲，全景/鱼眼内部也复用它渲六面。
- `renderPanoBuffers(...)`：全景的四件缓冲 `{ rgb, zbuf, lab, nbuf, labels, W, H }`。

**控制图**（输入都是 `renderBuffers` / `renderPanoBuffers` 的结果）

- `depthImage({ buffers, near, far, invert, mode })`：`mode` 取 `linear`（线性距离，近亮远暗）或 `inverse`（视差 `1/z`）。返回 `{ png, near, far }`。
- `objectInControl(obj, channel)` / `mergedForControl(merged, channel)`：控制图的物件范围。物件没写 `controls` 时默认三种控制图都算；写 `controls: false` 表示三种都不算；写对象（`{ depth: false, lineart: false, normal: false }`）时只关指定通道，没写的通道仍算。`mergedForControl` 返回去掉该通道不参与物件的场景副本，白模彩图仍用完整场景。
- `lineartImage({ buffers, depthJump, width, wrapX })`：白底黑线，轮廓来自标签边界与深度跳变。
- `normalImage({ buffers })`：优先用 `nbuf` 里的几何法线，没有才按深度梯度近似。

**其他**：`renderLabelMap(...)`（彩色标注图，`mode` 取 `category` 或 `object`，返回 `{ png, legend, W, H }`）、`statsFromBuffers(...)`（标签覆盖、包围盒、中心、深度分位；给了物件缓冲时再逐物件统计一份，含遮挡比例与遮挡来源）、`buildCamera` / `lensToFov`（毫米焦距换竖向视场角）、`defaultColorAt(i)`（黄金角散开的默认配色）、`encodePng(rgb, W, H)`（内置最小 PNG 编码，8 位 RGB、无交错）。

## 处理流程与依赖

1. **作业列表**：`buildTriangles` 先 `placed()` 吸附地形，再按 `shape` 分派——`box`、`billboard`（永远朝相机的两片）、`terrain`（高程网格）、`mesh`（内嵌或从模型库补来的 `positions`）；`patch`（地表染色区）不产生几何，只在采样地形颜色时被查询。标签去重后形成 `labels` 索引。
2. **缓冲四件**：颜色 `rgb`、深度 `zbuf`、标签 `lab`（另有按物件的 `idbuf` 供标注图用）、相机空间法线 `nbuf`。天空初始 `zbuf = Infinity`、`lab = -1`、`nbuf = NaN`，颜色填天空色。
3. **几何管线**：世界坐标 → 视图坐标 → 近平面裁剪（`NEAR = 0.05`，多边形逐边插值）→ 屏幕坐标。深度用 `1/z` 插值做 z-buffer 比较，透视正确。着色前先判定朝向：法线背对机位时整体翻转（有顶点法线时以顶点法线均值为准），所以导入模型绕序不统一也不会出现「该亮的面发黑」，法线图拿到的也总是朝向观察者的那一面。
4. **着色**：`shadeOf` 为半球环境光（朝上的面更亮）+ 主光 `sunDirection`/`sunIntensity` + 反方向补光；`model: 'simple'` 时只留主光并跳过接触阴影与雾。曲面带 `vertexNormals` 时逐像素插值着色。
5. **全局后处理**：屏幕空间接触阴影（3 圈 × 8 邻域，邻域里有更近的像素就压暗，可用 `aoStrength` 调、`ao: false` 关）与远景轻雾（指数逼近，`fogDensity`/`fogMax`，`fog: false` 关）。
6. **降采样**：颜色取块平均，标签取块内出现最多的那个，深度取该标签块内最近值。
7. **全景与鱼眼**：先把场景渲成六个 **90° 视角**的立方体面（`CUBE_FACES` 定方向与上方向），再对目标像素求方向、选点积最大的面、双线性重采样颜色、最近邻取标签与法线、四角平均取深度。立方体面必须是 90°，否则超出视野的方向会被当成空白。全景方向约定 `u = 0.5` 朝 `+Z`，向右对应观察者右手边（`-X`），不会左右镜像；`yaw` 整体旋转。
8. **控制图**：深度按帧内有限深度的最小/最大值归一（也可传 `near`/`far`），天空按最远处理并压成黑色；线稿比较右、下两个邻居的标签与相对深度差（`depthJump` 默认 0.08），`wrapX = true` 时最后一列与第一列比较，全景接缝不会断线；法线把 `nbuf` 的 `x/y/z` 映射到 RGB，`z` 取反后写入蓝色通道，`zbuf` 为无穷或法线为 `NaN` 的像素保持中灰。每个通道的物件范围由 `mergedForControl` 决定，可逐物件关掉某类控制图。
9. **统计**：`statsFromBuffers` 只统计 `lab >= 0` 的像素，给出 `coverage`、`bbox`、`centerX/Y`、`meanDepth` 与 5%/50%/95% 深度分位；同时读物件缓冲 `idbuf`，再产出 `objects`（每个物件的像素数、中心、距离中位数与朝向），供 `shared/describe.mjs` 按九宫格与朝向写描述。降采样时物件编号跟着标签一起带下去，超采样不影响统计。
10. **遮挡探针**：每个物件单独渲一遍自己的轮廓（`rasterizeCore`，只填深度、不记归属，背面按主渲染同样的规则剔除），得到的像素数记为 `ownPixels`——"如果画面里只有它，它本该占多少"。与实测可见像素一比即可知道被挡掉多少。主渲染结束后再回看这份轮廓：探针显示本该画在这里、`idbuf` 却画了别人，那个别人就记进 `coreBlocked`，按像素数排出 `blockedBy`。遮挡比例在全分辨率上算好再交给降采样后的统计（`coreHidden`），否则可见像素数一变比例就失真。
11. **出镜探针**：同一遍轮廓里记下"这件东西在画面上边、下边各被切掉多少"（`coreFrame`），只用世界高度不低于它自己落点的那部分，模型埋在地下的底座不算体积。出画与被人挡住是两回事：挡住是前面有东西，出画是画面框子切掉了，出图要补的方向不同。

## 约束、异常与日志

- 立牌（`billboard`）竖轴固定为世界向上，横向取镜头右向压到水平面后的方向，只跟着镜头左右转。镜头的"上"方向会随俯仰偏斜；直接拿它当立牌竖轴，俯拍时人会被压成矮方块。
- 网格约定：`positions` 每 9 个数一个三角形；面法线按三角面存，共 `positions.length / 3` 组、每组 3 个数；顶点法线共 `positions.length` 个数。长度不符时面法线按绕序现算、顶点法线直接忽略。
- 地形约定：`heights` 数量必须是 `(resolution+1)²`，`resolution` 夹在 4—96；缺省或长度不符时按 0 处理（平滑着色用的顶点法线由相邻高程差算）。
- 天空约定：透视下没有几何的像素 `zbuf` 保持 `Infinity`；全景/鱼眼里只有采样四角都没有几何时才给 `Infinity`，否则取有限值的平均，避免物体边缘被当成天空压黑。
- 相机：`lens`（毫米，配合 `sensorHeight`，默认 24mm）优先于 `fov`，两者都没有时按 55°；眼点缺省 `[8, 6, 10]`、目标缺省 `[0, 1, 0]`；视线与世界上方向平行时右向量回退为 `[1, 0, 0]`。
- 颜色：`#rrggbb` 解析失败回退浅灰；所有通道写回时夹在 0—255。
- 没有日志，异常以普通 `Error` 抛出；这里不做机位参数校验，非法尺寸会直接得到异常或空图。

## 验证与限制

`test/pano-controls-test.mjs` 覆盖全景四件缓冲、全景线稿接缝连续、天空压黑、鱼眼拒绝出控制图；`test/e2e.mjs` 覆盖透视出图与标签占比；性能实测 720p 透视约 0.4—1.3 秒、4096×2048 全景约 2—3 秒。

限制：鱼眼只出白模图，没有 `nbuf` 也没有控制图；极端近距离物体在立方体面接缝处可能有轻微错位；没有阴影、反射、材质、纹理；`renderLabelMap` 只走透视缓冲，上层 `renderer.mjs` 对全景/鱼眼机位直接拒绝，不会拿透视相机硬渲；`renderFisheye` 圆外像素只填天空色、深度保留固定初值，不参与任何控制图计算。
