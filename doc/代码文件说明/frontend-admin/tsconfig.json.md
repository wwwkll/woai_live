# tsconfig.json - 设定后台严格TypeScript编译与vue检查选项

代码路径：`frontend-admin/tsconfig.json`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

管理页面严格TypeScript编译配置。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

ES2022、Bundler解析、DOM库、strict；检查src内.ts/.vue，不生成独立JS。

## 验证与限制

vue-tsc检查通过；不覆盖Python或QML。

