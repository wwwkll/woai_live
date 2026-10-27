# verify_planning_variants.cjs

## 列表交互修订（2026-10-27）

浏览器验收扩展为多策划、非连续旧编号和废弃项：验证1～3页内显示、全选排除废弃项/取消选择、各层互斥展开及内部高度上限。真实App视频素材页使用内存HTTP替身，验证单视频组展开、560px滚动和触底加载下一页；全程只读，不连接运行后端。

代码路径：`tests/manual/verify_planning_variants.cjs`。适用版本：v0.5，2026-10-27。

隔离真实Vue页面的浏览器交互与截图检查，内存API提供两条提示词及多个视频占位；独立Vite5197端口，禁止/api网络请求，不连接当前运行后端。生成HTML、截图与结果JSON写tests/.artifacts/planning-variants（生成物不纳入逐文件说明）。

入口：node tests/manual/verify_planning_variants.cjs <playwright包路径>，需前端依赖、Playwright及本机Edge。检验初始无写入、横行子表、视频展开、单播放器前后切换/关闭、独立提示词编辑、每提示词补足参数与多选检查入口，并输出桌面/紧凑窗口截图。finally关闭浏览器及Vite；模型和媒体真实质量不在该脚本验收范围。
