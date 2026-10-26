# overlay.py

代码路径：workbench/overlay.py。适用版本：v0.5。开发实现，依据[回应弹幕样式与朗读方案](../../版本/v0.5/技术方案/回应弹幕样式与朗读方案.md)。

负责本机回应弹幕样式验证、JSON原子保存、读取回退及最终画布绘制。DEFAULTS/LIMITS定义字体、字号、加粗、颜色、描边、背景透明度、圆角、内边距、对齐、宽度和归一化位置。normalize拒绝未知/非法字段、非有限数值及布尔数值；load缺文件采用默认、损坏返回告警；save先写同目录临时文件再replace，IO错误交Bridge显示。

paint接收QPainter、纯文本、画布宽高及已验证样式，返回受画布约束的归一化矩形；字号等按720高缩放，QTextLayout自动换行，最多三行，最后一行用QFontMetricsF省略。Qt索引使用UTF-16长度，兼容非BMP字符。文字与背景透明度独立；画布外裁切，不解释HTML。字体依赖系统安装，找不到时由Qt回退。

Bridge.draw同时用于真实回应和独立示例，QML按返回矩形定位拖拽框。tests/test_overlay.py验证配置、背景透明、横竖屏边界与QML拖动；目标机字体视觉、真实推流待验收。
