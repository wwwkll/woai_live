# index.html - 后台HTML入口，声明编码、挂载点并加载main.ts

代码路径：`frontend-admin/index.html`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

管理后台HTML宿主。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

中文lang、UTF-8、响应式viewport、#app挂载点，加载src/main.ts；不嵌入凭据或媒体数据。

## 验证与限制

生产构建和浏览器空安装页面检查通过。

