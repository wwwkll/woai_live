# OriginalAudioEditor.vue

代码路径：`frontend-admin/src/OriginalAudioEditor.vue`。适用版本：v0.5。状态：开发实现。


## 单视频原声编辑

输入asset实体及disabled，显示来源并维护是否有原声、可多选类型及描述。有原声须有类型和非空描述；切换无声/未知清空类型。用户试听后点击保存发出含version的save事件，由App调用API；不直接修改组资料或调用识别模型。

依据：[原声控制方案](../../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。
