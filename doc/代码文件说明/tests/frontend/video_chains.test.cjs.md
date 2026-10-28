# 视频链前端交互专项

代码路径：`tests/frontend/video_chains.test.cjs`。Node内置test编译真实VideoChains.vue，依赖项目现有Vue、TypeScript和compiler-sfc。自定义内存renderer承接实际VNode和事件，API与window为替身，不访问正式后台／浏览器。

验证列表展示、单节点抽屉多个组复选而不选成员、不重复添加对口型开关、改说明PUT携带原版本、活动会话禁用新建和保存，以及拖动节点后PUT保存的顺序和组引用。mount/flush/事件后的结果基于实际组件输出，结束卸载组件。不代表浏览器像素或真实拖放验收。

需求与数据契约：[视频链方案](../../../版本/v0.5/技术方案/视频链方案.md)。
