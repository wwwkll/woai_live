# asset_update_queue.test.cjs

代码路径：`tests/frontend/asset_update_queue.test.cjs`。适用v0.5，依据[统一队列方案](../../../版本/v0.5/技术方案/素材统一更新队列方案.md)。

用Vue编译器编译实际AssetUpdateQueue.vue，在自定义内存renderer挂载；api、localStorage、计时器均替身，不连接本机模型服务。验证挂载只GET、真实队列阶段和失败/批次进度展示、卸载后旧计时器不发请求、网络未知提交刷新后不自动POST且明确重试沿用key/body、读快照核对丢回执，以及损坏响应保留旧任务而不报全部完成。

入口：Node内置test运行器。依赖frontend-admin现有Vue/TypeScript开发包，无新依赖。组件事件和渲染验证不代替浏览器视觉与目标机验收。

回执协议保护用例：旧接口忽略queue或返回损坏回执时，不能清除未知提交凭据或冒充统一队列已经接收；用户可按原编号核对后重试。
