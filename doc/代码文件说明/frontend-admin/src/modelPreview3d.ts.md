# modelPreview3d.ts - 三维模型三角面解析与画布投影渲染工具

代码路径：`frontend-admin/src/modelPreview3d.ts`。
适用业务版本：v1.6.2《分镜台、生成队列与返修需求》§3.4、§6.1.5。
状态：已实现。

## 职责

在不新增 three 依赖的前提下，为 [ModelPreview.vue](ModelPreview.vue.md) 提供三维模型文件的三角面解析、归一化取景和二维画布投影绘制。只处理几何，不处理材质、贴图、骨骼、动画和节点变换。

## 主要入口

- `modelExtension(name?, format?)`：按后台给出的格式或文件名后缀取小写扩展名。
- `isSupportedModelFormat(format)`：当前可解析格式为 `obj`、`stl`、`glb`。
- `parseObj(text)`：解析文本 OBJ 的 `v` 和 `f`，支持面片索引与多边形扇形拆分，忽略法线、纹理坐标和材质。
- `parseStl(buffer)`：先按二进制 STL 的长度与面数一致性识别，否则按 ASCII `vertex` 行解析。
- `parseGlb(buffer)`：解析 GLB 容器头、JSON 块与 BIN 块，读取 `meshes.primitives` 的 `POSITION` 与 `indices`，支持常见分量类型与字节跨距；不应用节点变换和材质。
- `parseModelBuffer(data, format)`：统一入口，返回 `{ triangles, format, radius, sourceTriangles }`，超过 60000 个三角面时均匀抽样以保护页面帧率。
- `projectTriangles(geometry, view, width, height)`：按旋转角、缩放和画布尺寸把归一化顶点投影为二维坐标，按深度从远到近排序，计算方向光着色系数。
- `drawModel(context, triangles, width, height)`：在 2D 画布上逐面填色并描边，形成可辨认的几何预览。

## 约束与异常

- 输入数据损坏、内容为空或只有非几何数据时返回空三角面，由调用方显示“未解析出几何”的原因，不抛出到页面。
- GLB 的 JSON 块允许尾部填充空字节；解析前去除尾部空字节再解析。
- 归一化把模型包围盒中心移到原点并按最长边缩放，保证不同尺寸文件都能完整入镜；`radius` 保留原始尺寸信息。
- 只读纯函数，不读写文件、不发起网络请求、不修改素材记录。

## 相关验证

`tests/ModelPreview.test.ts` 以手工构造的 OBJ 文本、ASCII STL 和最小 GLB 二进制覆盖三种解析器、归一化半径、投影坐标与着色范围，并覆盖不支持的格式返回空几何的降级路径。
