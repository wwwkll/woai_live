# server.mjs - 网页编辑与出图的本地 HTTP 服务

代码路径：`blockout-studio/server.mjs`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

网页编辑器和 REST 接口共用同一个地址：浏览器打开它就是白模工作台，脚本调它就能读写场景、摆位与出图。默认监听 `127.0.0.1:4310`（可用环境变量 `PORT` 覆盖端口），只绑定本机回环地址，不对外网开放。

它承担四类事：托管网页静态资源（含本地 `public/vendor/` 里的 three.js）、读写场景与摆位 JSON、把两者合并后出图、提供健康检查与撤销。需求依据是白模服务使用说明里的数据分层与坐标口径；本文件不含业务规则，规则在 `lib/store.mjs`、`lib/renderer.mjs` 里。

使用方：网页端 `public/app.js`（保存、读取、拍照、生成描述都走这里）、测试脚本（`test/e2e.mjs` 直接调库而不走 HTTP，`test/ui-shot.mjs` 等走网页）、以及需要 HTTP 接口的外部调用者。**走 MCP 或走 `bin/blockout.mjs` 不需要本服务启动**。

## 入口与输入输出

模块导出 `createApp()`（建好但未监听的服务）与 `startServer(port, host)`（监听后返回 `{ server, port, url }`）。作为主模块直接执行时，启动并打印 `白模工作台已启动：<url>`。

路由一览：

| 方法 | 路径 | 输入 | 输出 |
| --- | --- | --- | --- |
| GET | `/`、`/index.html` | — | 网页外壳 |
| GET | `/app.js`、`/style.css`、`/vendor/*`、`/shared/*` | — | 静态文件，`public/` 与 `shared/` 两个目录 |
| GET | `/api/health` | — | `{ ok: true }` |
| GET | `/api/scenes`、`/api/layouts` | — | `[{ id, name, sceneId }]` |
| GET/PUT | `/api/scenes/<id>`、`/api/layouts/<id>` | PUT 的正文是整份文档 | GET 返回文档或 404；PUT 返回 `{ ok, id }` |
| GET | `/api/merged?scene=<id>&layout=<id>` | 查询参数 | 合并后的场景（摆位覆盖同名物件、机位优先取摆位） |
| POST | `/api/ops` | `{ target, id, ops, createIfMissing }` | `{ ok, results, doc }`，按补丁增删改物件与机位 |
| GET | `/api/models`、`/api/models/<id>[?geometry=1]` | — | 模型清单；单个模型详情，`geometry=1` 才带三角面坐标 |
| GET | `/api/history?target=&id=` | — | 该文档的历史快照列表（时间戳文件名） |
| POST | `/api/undo` | `{ target, id }` | 恢复上一份快照；没有可撤销记录时 409 |
| POST | `/api/render` | `{ merged 或 sceneId/layoutId, cameras, width, height, inline, labelColors }` | `{ ok, shots }`；`inline` 为真时图片以 `dataUrl` 返回，否则落盘并给路径 |

`/api/render` 的 `inline` 模式是网页"拍照"用的：图片不写 `data/shots/`，直接内联给浏览器显示与下载。`labelColors` 取 `category` 或 `object` 时，每张图额外带 `labelColors.legend`（颜色、名字、分类、占比）与图片（内联或路径）。

## 处理流程与依赖

启动时先 `ensureDirs()` 建好 `data/scenes`、`data/layouts`、`data/shots`、`data/history`，再 `seedIfEmpty()` 写入内置演示场景与摆位（只在一个都没有时写），然后开始接收请求。

每个请求按顺序匹配：静态页面 → 静态资源前缀 → 健康检查与 favicon → 场景/摆位集合 → 单个场景/摆位 → 合并读 → 补丁写入 → 模型 → 历史与撤销 → 出图 → 兜底 404。整段包在一个 `try/catch` 里，任何抛错都回 500 和 `{ error: <中文消息> }`，不会让进程退出。

几个具体约定：

- 请求正文按 8 MB 上限累积，超限抛"请求体过大"；空正文按 `{}` 处理。
- JSON 响应统一带 `content-type` 与 `content-length`；静态文件按扩展名给 MIME，未知类型回退二进制流。
- 静态文件只允许落在 `public/` 或 `shared/` 之下，路径前缀不符回 403，读不到回 404。
- 场景与摆位 id 都过 `assertId`（1—64 位字母数字下划线连字符），非法即 500 并在消息里带上原值。
- 写场景/摆位走 `lib/store.mjs` 的 `writeDoc`：先给旧内容留一份快照（最多 20 份），再写临时文件并原子改名；`/api/undo` 就是把最近一份快照恢复回去并删掉它。
- 出图调 `lib/renderer.mjs`，纯 CPU 光栅化，不启动浏览器、不占显卡；透视默认 2× 超采样，全景与鱼眼按各自投影出图。

依赖：Node 内置 `http/fs/path/url`，加上 `lib/store.mjs`、`lib/models.mjs`、`lib/seed.mjs`、`lib/renderer.mjs`（按需动态导入）。不需要 `three` 参与服务端渲染。

## 约束、异常与日志

- 只监听本机回环地址，没有鉴权、限流和跨域配置；不要把它暴露到局域网或公网。
- 没有请求日志与访问日志，只在启动与致命错误时输出到控制台；排障依赖返回的 `error` 字段。
- 静态目录前缀判断用的是字符串 `startsWith`，没有补路径分隔符；新增同级目录时不要复用 `public`、`shared` 的名字前缀。
- `/api/render` 若传 `merged` 就完全信任正文里的对象与机位，不再回读文件；网页端靠这条路径出"当前未保存的画面"。
- 写入没有并发控制：同一份文档被两个客户端同时 PUT，后写覆盖先写。需要防覆盖时走 MCP 的 `expectedVersion`。
- 服务退出不清理 `data/shots` 里的历史图片，图片会持续累积。

## 验证与限制

- `test/e2e.mjs`（`npm test`）覆盖渲染、标签统计、描述生成与"改摆位后重出图"，但它直接调库，不经过 HTTP；HTTP 层的行为由 `test/ui-shot.mjs`、`test/label-ui-test.mjs` 这类需要真实浏览器的脚本间接使用。
- 未验证：`/api/ops`、`/api/history`、`/api/undo`、`/api/models` 没有独立的接口级用例；8 MB 正文上限与 403 静态路径保护没有专门断言。
- 已知限制：没有登录与权限；不支持 HTTPS；不做压缩；场景切换与保存冲突都由前端自行处理。
