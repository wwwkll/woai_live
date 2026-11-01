# vite.config.ts - 配置Vue插件、构建输出及开发期api到8765的本地代理

代码路径：`frontend-admin/vite.config.ts`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Vue插件和本地开发代理。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

Vite构建dist供FastAPI挂载；开发/api代理到127.0.0.1:8765。

## 验证与限制

生产构建通过；正式开发演示使用同源8765，5173开发服务器写接口会受Origin校验限制。


2026-10-25接入修正：开发服务固定监听127.0.0.1:5173并strictPort，/api代理到8765。仅将127.0.0.1:5173或localhost:5173两个明确开发来源映射为控制来源；其他Origin保持原值交由后端拒绝，不全局放宽CORS/Origin或令牌检查。变更后端端口时须同步controlOrigin。tests/frontend/generation_queue.test.cjs离线验证来源边界。
