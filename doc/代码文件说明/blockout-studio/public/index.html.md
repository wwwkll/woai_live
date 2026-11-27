# index.html - 白模工作台的网页外壳与控件骨架

代码路径：`blockout-studio/public/index.html`。
适用业务版本：v1.6.1 生图流程（白模），独立项目，未并入主系统。
状态：已实现。

## 职责与需求依据

定义白模工作台的页面结构：三栏布局（左侧编辑、中间画布、右侧机位与出图）、全部控件与它们的 `id`，以及 three.js 的模块加载方式。页面本身不含业务逻辑，控件行为都由 `app.js` 按 `id` 绑定。

它也是"离线可用"的关键一环：three.js 通过页面内的 importmap 从本地 `public/vendor/` 加载（`three` → `/vendor/three.module.js`，`three/addons/` → `/vendor/addons/`），不联外网；网络断开时页面照常打开。

## 入口与输入输出

浏览器访问 `/` 或 `/index.html` 时由 `server.mjs` 返回本文件。输出就是 DOM 结构，不含脚本逻辑；唯一的脚本引用是末尾的 `<script type="module" src="/app.js">`。

页面元素与 `id` 一览（供维护时对齐 `app.js` 与样式）：

| 区域 | 元素 |
| --- | --- |
| 顶部场景选择 | `scene-select`、`layout-select` |
| 操作按钮 | `btn-save`、`btn-undo`、`btn-reload` |
| 加物件 | `add-shape`（盒子/永远朝相机/地形）、`btn-add` |
| 物件区 | `object-list`、`sel-panel`、快捷键提示 |
| 画布 | `view`（canvas） |
| 机位 | `btn-addcam`、`camera-list`、`cam-panel` |
| 出图 | `btn-shot`、`btn-describe`、`chk-labels`、`label-mode`（按分类/按元素）、`palette-panel`、`shot-info`、`preview`、`preview-labels`、`describe-out` |

`preview` 默认隐藏（由样式控制），`preview-labels` 由脚本在拍照后切换显隐；`describe-out` 用来放颜色对照或画面描述文本，`shot-info` 放状态与尺寸提示。

## 处理流程与依赖

加载顺序是：解析 head 里的 charset 与样式表 → 注册 importmap → 渲染三栏骨架 → 加载 `/app.js`。`app.js` 执行时按 `id` 取节点、初始化 three.js 渲染器与控制器，并请求 `/api/scenes`、`/api/layouts` 填充两个下拉框。

依赖：同目录的 `style.css`、`/app.js`、本地 `public/vendor/` 下的 three.js，以及服务端提供的接口。没有 CDN、字体、图标库或分析脚本。

## 约束、异常与日志

- 控件 `id` 是 `app.js` 的选择器契约，改名必须同步改 `app.js`，否则控件静默失效（取不到节点时 `app.js` 会抛错，页面停在空白状态）。
- 页面没有兜底错误提示区域，接口失败只在控制台留下错误；`describe-out` 与 `shot-info` 会被业务代码复用为提示区。
- 文案中的"永远朝相机""按分类/按元素"等词是页面既有叫法，改动前先确认与业务文档一致。
- 不含内联脚本，不写 cookie，不引用外部域名。

## 验证与限制

- 页面能打开、能出图、能选中地形，由 `test/ui-shot.mjs` 在真实浏览器里验证；`?headless` 参数配合样式隐藏两侧面板，供截图脚本使用。
- 未验证：没有 HTML 结构或可访问性检查；没有针对每个控件 `id` 与 `app.js` 对应关系的自动断言。
- 已知限制：没有响应式布局，窄屏下三栏会挤在一起；没有加载态与错误态占位；控件类型与数量是当前功能的固定集合，新增功能需要同时改本文件、`app.js` 与 `style.css`。
