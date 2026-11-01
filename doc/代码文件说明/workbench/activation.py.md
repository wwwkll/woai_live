# activation.py - 经本机套接字把已运行的工作台窗口激活并置前

代码路径：`workbench/activation.py`。适用版本：v0.5。状态：开发实现。


## 网页直接启动与窗口复用

server_name按项目路径哈希隔离。activate_existing用同步QLocalSocket发送固定activate并等待短时ack；serve_activation建立UserAccessOption的QLocalServer，最多32字节固定消息，恢复窗口、raise并请求激活。服务只在持有PlayerOwner后创建，启动名称冲突时清理本项目残留；不提供通用命令执行。真实前台是否获焦受操作系统限制。

依据：[开发部署说明](../../版本/v0.5/技术方案/开发部署说明.md)。输入输出、依赖和异常按上文入口约定；18项启动/稳定性回归通过，前端类型/构建通过，真实Windows前台展示及目标机待验收。
