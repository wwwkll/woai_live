# package.json - 声明白模工作台的依赖与运行脚本

代码路径：`blockout-studio/package.json`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

白模工作台的 Node 包清单：声明包名与模块类型、运行与验收脚本、以及开发期用到的第三方依赖。它同时是"怎么启动这个项目"的权威入口——读这一份就知道要跑哪些命令。

运行期只需要 Node：网页用的 three.js 走 `public/vendor/` 下的本地副本，出图是纯 CPU 光栅化，不启动浏览器、不调用显卡。因此 `npm install` 不是运行的前置条件，只影响造形/网页验收与测试脚本。

## 入口与输入输出

`name` 为 `blockout-studio`，`type` 为 `module`（全部源码按 ES module 解析），`version` 为 `0.1.0`，`main` 指向 `index.js`（项目没有这个文件，实际入口是 `server.mjs` 与 `mcp-server.mjs`）。

脚本：

| 脚本 | 命令 | 作用 |
| --- | --- | --- |
| `start` | `node server.mjs` | 启动网页 + REST 服务，默认 `http://127.0.0.1:4310` |
| `test` | `node test/e2e.mjs` | 端到端：出图、标签统计、画面描述、改摆位后再出图 |
| `test:mcp` | `node test/mcp-smoke.mjs` | MCP 冒烟：工具清单、下载/上传/版本冲突、出图与控制图、标注图 |
| `mcp` | `node mcp-server.mjs` | 以 stdio 方式启动 MCP 服务（供客户端配置调用） |
| `seed` | `node -e` 动态 `import('./lib/seed.mjs')` 并调用 `seedIfEmpty()` | 只在数据目录为空时写入内置演示场景与摆位，完成后打印 `seeded` |

依赖：`three`（^0.180.0，网页端 three.js）与 `puppeteer-core`（^24.43.1，真实浏览器验收脚本用）。两者都写在 `dependencies` 里，没有 `devDependencies` 分组；按实际用途它们只在开发与验收阶段需要。`package-lock.json` 锁定具体版本。

## 处理流程与依赖

`npm start` 与 `npm run mcp` 分别以 `server.mjs`、`mcp-server.mjs` 作为进程入口；`npm test`/`test:mcp` 是一次性执行的测试进程，跑完即退出并打印断言结果。`seed` 只是把 `server.mjs` 与 `mcp-server.mjs` 启动时本来就会做的初始化单独暴露出来，用于在导入数据前先准备好演示场景。

依赖之间的关系：`three` 供浏览器端（`public/app.js`）在开发时取包内模块，实际网页通过 importmap 读 `public/vendor/` 的本地副本；`puppeteer-core` 只在 `test/ui-shot.mjs`、`test/label-ui-test.mjs`、`test/select-test.mjs`、`test/model-scene-test.mjs` 以及 `test/debug/` 下的脚本里使用，会连接本机已安装的浏览器，不下载 Chromium。

## 约束、异常与日志

- 缺 `node_modules` 时 `npm start`、`npm run mcp`、`npm test` 仍可运行（运行期不 import 第三方包）；用到 puppeteer 的网页测试会因找不到模块失败。
- 脚本没有参数透传约定：`npm test` 不接受筛选参数，要跑单个用例直接 `node test/<文件>.mjs`。
- 没有 `lint`、`build`、`format` 脚本，也没有 `engines` 字段声明 Node 版本要求。
- 版本号 `0.1.0` 与 MCP 服务里自报的 `0.3.0` 不一致，二者各管一处，改动时容易漏。
- 脚本执行本身不写日志文件，输出都在标准输出/标准错误。

## 验证与限制

- `npm test`、`npm run test:mcp` 是可重复运行的验收命令；README 里另有 `node test/shapes-test.mjs`、`node test/label-ui-test.mjs`、`node test/ui-shot.mjs` 三条未纳入脚本的手工验证，其中后两条需要真实浏览器。
- 未验证：在干净环境（无 `node_modules`、无全局浏览器）里按 README 从零走一遍；`seed` 脚本在 PowerShell 下的引号转义没有专门用例。
- 已知限制：`main` 指向不存在的文件，若有工具按 `main` 解析会拿到空；依赖未区分 `devDependencies`，安装体积与实际运行需求不匹配。
