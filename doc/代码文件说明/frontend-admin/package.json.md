# package.json - 声明Vue后台依赖版本及构建与类型检查命令

代码路径：`frontend-admin/package.json`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Vue3+TypeScript管理页面的依赖和构建命令。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

直接依赖固定版本，npm install生成package-lock.json；build先vue-tsc再vite，dev只绑定127.0.0.1。2026-10-31增加 `test: vitest run`，开发依赖加入 `vitest`、`@vue/test-utils` 和 `jsdom`，用于 `frontend-admin/tests/` 下的页面组件测试；构建命令不变。

## 验证与限制

生产构建通过。实际发布用控制服务同源dist，避免开发代理Origin与令牌不匹配；dev跨端口写操作尚未支持。页面测试使用隔离的 mock `api`，不启动真实后端或浏览器。

