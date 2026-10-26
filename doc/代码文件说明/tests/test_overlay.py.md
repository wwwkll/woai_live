# test_overlay.py

代码路径：tests/test_overlay.py。适用版本：v0.5。依据[回应弹幕样式与朗读需求](../../版本/v0.5/业务需求/回应弹幕样式与朗读需求.md)。

使用离屏QGuiApplication、QImage/QPainter和test_resilience的隔离Bridge网络替身，覆盖JSON保存读回、缺文件/损坏回退、数值/颜色校验，横竖屏与缩放下的换行/画布约束和背景透明度，示例与最终输出隔离。加载真实Main.qml，使用QTest鼠标事件拖动并验证保存，打开样式弹窗检查QML警告并输出临时截图。

数据只写pytest临时目录，不修改本机正式样式或调用模型，不发送平台消息或真实推流。失败由pytest断言/QML警告报告；不证明真实字体、设备或目标机验收。环境受限时可指定仓库data下独立--basetemp。
