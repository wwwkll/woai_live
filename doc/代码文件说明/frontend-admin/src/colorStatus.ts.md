# colorStatus.ts - 统一判断素材是否需白平衡人工复查或显示处理入口

路径：`frontend-admin/src/colorStatus.ts`。职责：管理后台白平衡人工处理入口和待复查标记的统一前端判断，适用v0.5。

依据[视频素材交互需求](../../../版本/v0.5/业务需求/视频素材交互与统一处理需求.md)和[白平衡需求](../../../版本/v0.5/业务需求/场景与素材白平衡需求.md)。App.vue导入needsColorReview，输入公开素材JSON，返回布尔值；不发送请求、没有存储/服务副作用。

优先排除人工已接受和在制状态；使用后台color_needs_review字段，旧接口缺字段时按白平衡步骤及color_analysis状态兼容判断。applied/unchanged带参考图提示不构成未处理异常，review/failed/waiting_reference继续提示，queued/analyzing/matched等待流程完成。旧缺状态但有warnings仍保守提示。它不判断视频是否启用或媒体是否可用，不删除诊断原文。

验证：tests/frontend/asset_checks.test.cjs编译实际TypeScript模块，覆盖通过/失败、缺图、新步骤失败、已接受和等待；Vue类型检查与生产构建通过。真实浏览器点击及当前运行后端重新加载后整页计数仍需单独验证。
