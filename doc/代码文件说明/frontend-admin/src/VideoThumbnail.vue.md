# VideoThumbnail.vue

代码路径：`frontend-admin/src/VideoThumbnail.vue`。适用版本：v0.5，2026-10-27。

从src对应的本地视频对象读取静态方形JPEG缩略图，用label作为替代文字；PlanningWorkspace在每条提示词视频网格中调用。离屏video只读取元数据和首帧附近画面，不播放、不展示多个播放器；canvas保持比例居中填充。

src变化重建读取资源，完成、错误、15秒超时或组件卸载时清除事件、计时器和视频src。读取失败保留可点击文字占位，实际预览由父组件唯一弹窗负责。无后端写入或媒体修改。验证包含Vue类型/构建与隔离浏览器渲染；真实不同编码缩略图仍受浏览器解码支持限制。
