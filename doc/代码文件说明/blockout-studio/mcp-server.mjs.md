# mcp-server.mjs - 给大模型读写白模场景的 MCP 服务

代码路径：`blockout-studio/mcp-server.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

把白模场景的读写与出图能力包装成 MCP（stdio）服务，供大模型客户端直接调用：下载场景文件、本地改完传回、按机位出图、只要文字描述、查模型库并写模型描述。它面向的输入输出全部落在**文件系统**上，是"文件优先"的设计。

关键边界：**它不经过 HTTP 服务，直接读写 `data/` 下的场景与摆位文件**，因此 MCP 不依赖 `server.mjs` 是否在跑；网页、命令行工具包和它改的是同一份 JSON。需要遵守的数据口径（三层存储：基础场景、摆位方案、模型库；坐标单位米、Y 轴向上、基准点为包围盒底面中心）与白模服务使用说明一致。

## 入口与输入输出

启动方式为 `node mcp-server.mjs`（或 `npm run mcp`），用标准输入输出按行收发 JSON-RPC。实现了 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call` 五个方法；其余带 `id` 的方法回 `-32601`。`initialize` 回显客户端给的 `protocolVersion`（缺省 `2025-06-18`），并声明服务名 `blockout-studio`、版本 `0.3.0`。

工具共**六个**：

| 工具 | 输入 | 输出 |
| --- | --- | --- |
| `studio_download` | `sceneId`（省略取第一个）、`kind`（`scene`/`layout`）、`path` | `path`、`bytes`、`version`、`summary`（物件数、机位数、标签、地形高程范围、引用的模型） |
| `studio_upload` | `path`（必填）、`kind`（省略按内容判断）、`expectedVersion` | `kind`、`id`、新的 `version`、`summary` |
| `studio_models` | `sceneId`、`layoutId`、`modelId`、`withGeometry` | 不给 `modelId` 时返回模型清单（含用途描述、自动摘要、快照路径）与场景引用；给 `modelId` 时返回单条详情，`withGeometry` 为真才带三角面坐标 |
| `studio_model_update` | `modelId`（必填）、`name`、`label`、`type`、`facing`、`description`、`snapshot`、`width`、`height` | 更新后的模型元信息；`snapshot` 为真时附新快照路径与字节数 |
| `studio_render` | `sceneId`（必填）、`layoutId`、`cameraId`、`camera`、`width`、`height`、`controls`、`depthMode`、`labelColors` | 每张图的 `path`、相机信息、`labels`、`description`，按需附 `controls` 与 `labelColors` |
| `studio_describe` | 同上（不含尺寸与出图参数） | 每台机位一条中文描述与标签统计，不落盘 |

工具返回统一包成一条 `content: [{ type: 'text', text: <JSON 字符串> }]`。成功时 `isError: false`；失败时 `isError: true`，正文是中文错误；设了环境变量 `DEBUG` 时额外附带调用栈。

`studio_download` 省略 `path` 时写到当前工作目录的 `<id>.json`；`kind` 缺省为 `scene`，下载摆位时 `sceneId` 传的是摆位 id。`studio_upload` 的路径按当前工作目录解析。

## 处理流程与依赖

- 启动：先 `seedIfEmpty()`，空库时写入内置演示场景与摆位，再进入读取循环。也就是说 MCP 第一次启动会写数据目录，不是纯只读服务。
- 收消息：`readline` 逐行读标准输入，空行忽略，JSON 解析失败的行静默丢弃（不回错误）；解析成功的消息进一个串行队列，保证工具调用不会交错执行。
- 下载：按 `kind` 与 `id` 直接读 `data/scenes|layouts/<id>.json` 原文，**不重新序列化**，因此下载到的字节与磁盘一致；版本号是这个原文的 `sha256` 前 16 位十六进制。
- 上传：基础场景首次提交或重交成功后，在保存回执中返回 `selfReview`，含场景编号、保存版本、给建模子代理的派工步骤和《白模建模审核》正文。工具说明和回执均要求建模子代理创建孙代理完成检查。提示词从项目文档读取，缺失或不可读时提供取文档提示，保存结果仍有效。建模子代理修正已确认的建模偏差，按实际版本登记通过范围、待确认项、受影响用途和证据。摆位提交和提交错误沿用原回执。
- 上传：读本地文件 → 解析 JSON → `kind` 缺省时按有无 `sceneId` 判断是摆位还是场景 → 读服务器当前文件算版本 → 与 `expectedVersion` 比对，不一致直接拒绝并提示重新下载 → `validateScene()` 做结构校验 → 通过后 `writeDoc()` 原子落盘（写前留快照，供网页撤销，最多 20 份）。
- 校验范围：物件 `shape` 只能是 `box/billboard/terrain/patch/mesh`，`id` 不得重复；数值字段必须是有限数；地形 `resolution` 夹在 4—96，高程数量必须等于 `(resolution+1)²`，不足时补 0；`mesh` 要么 `positions` 长度是 9 的倍数，要么 `modelId` 指向的模型必须存在；机位 `projection` 只能是 `perspective/equirect/fisheye`，宽高取整；`equirect` 的宽度不大于 2048 时提到 4096，高度改为宽度的一半；`fisheye` 补 `fisheyeFov`（默认 180）。校验通过后只保留白名单字段。
- 出图/描述：按 `sceneId`(+`layoutId`) 合并场景与摆位，选机位（`camera` 临时机位优先于 `cameraId`，`all` 或不给则全部，一台都没有时用默认机位），再调 `lib/renderer.mjs` 的 CPU 光栅化渲染；`camera` 会先走一遍 `validateScene` 的机位校验。
- 依赖：`lib/store.mjs`（读写、合并、目录）、`lib/models.mjs`（模型库与引用）、`lib/seed.mjs`、`lib/renderer.mjs`、`lib/terrain.mjs` 与 `shared/describe.mjs`；Node 内置 `readline/fs/path/crypto`。不依赖 `server.mjs`，也不需要浏览器或显卡。

## 约束、异常与日志

- 单进程、单客户端：stdin 关闭即退出；不支持并发会话，也不做超时控制。
- 路径不做工作目录之外的越界校验，`path` 参数原样按当前目录解析；调用方应只传自己的临时文件。
- 上传是**整份覆盖**，但场景级字段都在白名单里：`view`、`lighting`（含 `model`、`ao`、`aoStrength`、`fog`、`fogDensity`、`fogMax`）与分类配色 `palette`（只收 `#rrggbb`）会原样保存；物件与机位仍只保留白名单字段，自定义字段不会延续。
- 上传的 `id` 优先取文件内容里的 `id`，没有则取文件名；非法 id（不是 1—64 位字母数字下划线连字符）会被 `assertId` 拒绝。
- 版本号只能防止"基于旧版本覆盖新改动"，不是完整并发控制：两个客户端同时下载、先后上传时，后传的会被拒绝，需要重新下载再改。
- 错误集中在工具返回里，不写日志文件；排查协议层问题用 `DEBUG=1` 启动看栈。

## 验证与限制

- `test/mcp-smoke.mjs`（`npm run test:mcp`）实际拉起本服务，断言：`tools/list` 返回 6 个工具、下载得到字节数与版本号、`studio_describe` 只出文字、`studio_models` 每条都带尺寸摘要与快照字段、上传后标签与分类配色都生效、`studio_render` 出图落盘并同时生成深度图与线稿图、彩色标注带至少 3 条颜色对照、用旧版本号上传被拒绝。
- 未验证：`equirect`/`fisheye` 机位经 upload 往返后的尺寸规整没有专门用例；`studio_model_update` 的 `snapshot` 分支在协议层没有用例（命令行 `model snapshot` 与模型库测试覆盖了同一函数）。
