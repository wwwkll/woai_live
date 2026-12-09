# shapes.mjs - 九种参数化造形与网格物件封装

代码路径：`blockout-studio/lib/shapes.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

白模主力是方盒，但异形体量、门窗洞、曲面屋顶靠手摆方盒拼不出来。这个文件把常见造形做成参数化函数：调用方只给轮廓点、高度、洞口等少量参数，三角面由函数算出来，结果仍是普通网格物件（`shape: 'mesh'` + `positions`），因此渲染、网页编辑、出图、彩色标注都不需要为它改任何东西。见 [白模服务使用说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模服务使用说明.md) 第 10 节与 [白模工作台说明](../../../版本/v1.6.1/生图流程/Reference/白模/白模工作台说明.md) 第 3 节。

## 入口与输入输出

**造形九件套**（全部返回 `positions` 扁平数组，每 9 个数一个三角形）

| 函数 | 作用 | 关键参数 | 坐标约定 |
| --- | --- | --- | --- |
| `extrudeProfile(profile, { y0, height })` | 平面轮廓拉成封闭实体 | `profile` 为 `[[x,z],…]`，至少 3 点，可凹 | 轮廓在 XZ 平面，从 `y0` 拉到 `y0+height` |
| `wallWithOpenings({ from, to, y0, height, thickness, openings })` | 带门窗洞的直墙 | `from`/`to` 为墙中心线两端；`openings` 见下 | `u` 沿墙从 `from` 起算（米），`v` 离墙底高度 |
| `hollowPrism({ outer, inner, y0, height, top, bottom, segments })` | 空心体量（中庭、天井、筒体） | 内外两个 XZ 轮廓，按弧长重采样成同点数 | 上下各一圈环面封口，可用 `top`/`bottom` 关 |
| `curvedRoof({ from, to, width, y0, rise, lift, thickness, segU, segV })` | 中式曲面屋顶（凹曲 + 四角起翘） | `from`/`to` 为屋脊两端，`width` 总宽，`rise` 脊高，`lift` 角翘 | 屋面网格 + 向下偏移 `thickness` 的底层 + 四边封边 |
| `loftProfiles(bottom, top, { y0, y1, rings, twist, segments })` | 放样（可扭转、收分） | 上下两个 XZ 轮廓，`twist` 单位为度 | 逐层插值并绕 Y 轴扭转，顶底用耳切封口 |
| `revolveProfile(profile, { at, segments, closed })` | 旋转体（塔、穹顶、檐口） | `profile` 为 `[[半径, 高度],…]`，半径 0 表示收尖 | `closed` 为真时截面首尾相接成环（有厚度），否则上下封盘 |
| `cylinderSolid({ center, y0, radius, height, segments })` | 圆柱 | `center` 为 `[x,z]` | 侧壁 + 顶底三角扇 |
| `panelSolid({ center, normal, width, height, thickness, shape, segments })` | 贴片（窗、彩窗、招牌） | `shape` 取 `rect` 或 `disc`，`normal` 是正面朝向 | 薄片贴在任意朝向，不参与开洞 |
| `arrayCopies(source, { count, offset, rows, rowOffset, prefix })` | 阵列复制 | 行列偏移向量 | 源物件算第一份，返回其余副本（深拷贝，新 id/name） |

**洞口写法**：`openings: [{ u, v, width, height, shape }]`，`shape` 取 `rect`（默认）、`arch`（下半矩形 + 上半半圆）、`circle`（圆窗，宽高相等即正圆）、`pointed`（尖拱，两段圆弧交于顶点）。`arch`/`pointed` 的高度小于宽度一半时抛 `拱形洞口的高度不能小于宽度的一半`。

**辅助导出**：`smoothProfile(points, { closed, segments })`（Catmull-Rom 插值成平滑轮廓，供拉伸/放样前处理）、`triangulatePolygon(points)`（耳切三角化，返回下标三元组）、`openingPolygon(o, L, H)`、`pointInPolygon(p, poly)`、`boundsOfPositions(positions)`、`meshObject({ id, name, label, color, positions, meta })`、`class Mesh`。

**`meshObject`** 是造形结果进入场景的必经一步：把世界坐标三角面转成「`position` 取包围盒**底面中心**、三角面改为相对坐标」的普通物件，这样网页里还能整体拖动。它同时把 `positions.normals` / `positions.vertexNormals` 复制到物件上；长度不对报 `三角面数据格式不对：长度应为 9 的倍数`。

## 处理流程与依赖

- **绕序与法线**：`Mesh.tri` 先算几何法线，若给了期望朝向 `want` 且点积为负就交换两个顶点；三角面法线记为归一化的 `want`（没有 `want` 就用几何法线），顶点法线默认与面法线相同。`triS` / `quadS` 是带逐顶点法线的版本，供曲面用。
- **两个法线数组**：`positions.normals` 每三角面 3 个数（共 `positions.length / 3` 组），`positions.vertexNormals` 每顶点 3 个数（共 `positions.length` 个数）。它们挂在数组对象上，**不会随 JSON 序列化保留**，必须经 `meshObject` 复制到物件字段，否则存盘再读回就只剩几何，曲面出图会出现一格一格的条纹。
- **墙的分段**：`wallWithOpenings` 先把所有洞口边界和 `0.1` 米采样点并入 `u` 列表，再按最长 `0.6` 米补分段；横向另按洞口多边形顶点的 `v` 切成水平带。每一竖条取条带中点判断实心还是洞口，实心就画正反两面，因此洞口边缘不会漏缝；相邻竖条的实心分段完全相同时合并成一条，整面墙不会被切成碎三角面。洞口轮廓每条边再连前后两面生成侧壁，墙两端与顶面单独封口。弧边用固定段数折线近似，拱形洞口的面积误差在 1 米宽量级下约 5%。
- **曲面的顶点法线**：`curvedRoof` 用中心差分算法线并强制朝上；`loftProfiles` 用「沿环方向 × 沿高度方向」叉乘并统一朝外；`revolveProfile` 用截面切线求外法线；`cylinderSolid` 侧壁用径向法线。这些都是为了让低面数曲面出图平滑。
- **封口**：拉伸的顶底、放样的顶底、空心体量的上下环面、屋顶的四周封边都由本文件生成，因此结果是封闭体（不需要布尔运算）。

## 约束、异常与日志

- 坐标：Y 轴向上、单位米；造形函数的输入输出都在世界坐标，`meshObject` 之后才变成相对坐标。
- 输入校验：轮廓少于 3 点、墙两端重合（小于 1e-6）、屋脊两端重合、空心体量内外轮廓不足 3 点、旋转体截面少于 2 点、`positions` 长度不是 9 的倍数，都会抛中文错误。
- 不生成 UV、材质、分组；一个造形结果就是一个物件，导入模型也是整体，不能单独选中内部构件。
- 没有日志；错误直接抛给调用方（命令行、MCP、网页）。

## 验证与限制

`test/shapes-test.mjs` 覆盖九条命令的面数、外形尺寸、洞口中心采样为空、**墙面面积等于「墙面减洞口」**（矩形窗 16.000、落地门 13.200）、曲面物件带顶点法线；三个演示结构（哥特高塔、中式楼阁、扭转塔）在网页能打开并出图。

限制：不做曲面洞口、斜洞、任意形体互相切割（布尔运算）；弧边是折线，贴近看能看出小折角，拱形洞口的面积比理论值略大（1 米宽量级下约 5%）；自由曲面（家具、雕塑）不做，从 SketchUp 导入。
