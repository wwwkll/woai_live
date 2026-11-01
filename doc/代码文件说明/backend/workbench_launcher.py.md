# workbench_launcher.py - 用固定环境启动工作台，并通过Qt通道复用已有窗口

代码路径：`backend/workbench_launcher.py`。适用版本：v0.5。状态：开发实现。


## 网页直接启动与窗口复用

固定项目目录和后端Python环境启动-m workbench；Windows优先pythonw和隐藏控制台，标准输出/错误落logs/workbench-launch.log。open先通过本用户Qt本机通道激活已有窗口，未就绪按child状态和PlayerOwner锁去重。返回starting/activated/already_running；进程失败或系统启动错误转为可读异常，不执行用户传入命令，不接管或结束现有工作台。

依据：[开发部署说明](../../版本/v0.5/技术方案/开发部署说明.md)。输入输出、依赖和异常按上文入口约定；18项启动/稳定性回归通过，前端类型/构建通过，真实Windows前台展示及目标机待验收。
