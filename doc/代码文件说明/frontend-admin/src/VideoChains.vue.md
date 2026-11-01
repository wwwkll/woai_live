# VideoChains.vue - 按人物场景管理视频链节点顺序、组资格并试编排时间线

代码路径：`frontend-admin/src/VideoChains.vue`。适用v0.5。独立菜单按已认可HTML原型接入正式API，不保留示例数据或模拟成功。

输入api、avatarId、active，输出dirty与materials事件。列表搜索／新建／编辑，基本名称与模型说明，顺序节点画布及单节点抽屉多选组。首尾和对口型资格继承组；不提供成员视频选择。save使用Entity版本，未保存状态反馈父页面；活动会话只读，未完成结构可保存草稿，check展示定位问题。

试编排发送duration和seed，后端返回实际时间线；静音底片按源fps、source_indices和速度顺序预览，不生成TTS或口型。关闭或卸载停止video。保存／检查／编排失败显示原错误并保留编辑；不盲目重发写请求。不在前端重复白平衡、缓存或正式评分算法。

依赖Vue及已有Api，无新包。tests/frontend/video_chains.test.cjs以真实SFC编译验证列表、侧栏多组、PUT版本与只读状态；vue-tsc和Vite构建验证。浏览器已在隔离后台验证正式布局、新建、保存与三节点侧栏；内存Vue宿主另验证拖动处理器保存顺序。真实拖动手感、人物视频观感与设备同步仍需目标机验收。

需求与数据契约：[视频链方案](../../../版本/v0.5/技术方案/视频链方案.md)。
