# vitest.config.ts - 配置前端页面组件的隔离测试环境

代码路径：`frontend-admin/vitest.config.ts`。适用业务版本：v1.1。状态：已实现。

## 职责与需求依据

为 `frontend-admin/tests/` 下的 Vue 页面组件测试提供 Vitest 配置：加载 Vue 插件、使用 jsdom 模拟浏览器 DOM、只收集 `tests/**/*.test.ts`，不启动真实后端或浏览器。用于验证页面交互，不只测 HTTP 接口。

## 入口、输入输出

- `plugins: [vue()]`：编译 `.vue` 单文件组件。
- `test.environment: 'jsdom'`：提供 `window`、DOM 和事件。
- `test.include`：只匹配 `tests/**/*.test.ts`。
- `test.globals: true`：测试文件可直接使用 `describe`、`it`、`expect`。
- `test.css: false`：不处理组件样式，避免测试环境加载无关 CSS。

## 处理流程与依赖

`npm test` 调用 `vitest run`，由本配置加载测试文件。测试通过 `mount` 挂载 `DramaWorkspace.vue`，用 mock `api` 函数返回固定项目、队列、参考库和导出数据，再断言请求路径、方法和页面状态。

## 约束、异常与日志

- 测试不访问真实控制服务、数据库、ComfyUI 或网络。
- 页面测试不替代目标机真实生成和浏览器端到端验收。
- 新增页面测试放在 `frontend-admin/tests/`，沿用 mock `api`，不要写入真实数据。

## 验证与限制

`npm test` 运行 `tests/DramaWorkspace.test.ts` 的 10 个页面用例，覆盖项目打开、项目文档/批量生成、新建文档/分镜段/提示词、知识/角色/素材正文编辑、参考库抓取与正文编辑、生成队列、导出、文档编辑和提示词编辑；`npm run build` 同时通过。浏览器真实渲染、跨页面导航和视觉样式未纳入组件测试。
