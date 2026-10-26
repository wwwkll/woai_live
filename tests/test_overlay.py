"""离屏验证回应弹幕的绘制、持久化及预览交互入口；不调用模型。"""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QObject, QPoint, QPointF, QUrl, QMetaObject, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtQml import QQmlApplicationEngine
from backend.config import ROOT
from workbench import overlay
from test_resilience import bridge


@pytest.fixture(scope='module')
def app():
    return QGuiApplication.instance() or QGuiApplication([])


def render(style, width=1280, height=720):
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill('#123456')
    painter = QPainter(image)
    rect = overlay.paint(painter, '当前弹幕：你好！自动换行测试。'*8, width, height, style)
    painter.end()
    return image, rect


def test_persistence_validation_and_corrupt_fallback(tmp_path):
    path = tmp_path / 'style.json'
    style = {**overlay.DEFAULTS, 'font': 'Arial', 'size': 40, 'bold': True, 'opacity': 0}
    assert overlay.load(path) == (overlay.DEFAULTS, '')
    overlay.save(path, style)
    assert overlay.load(path) == (style, '')
    for invalid in ({'size': True}, {'x': float('nan')}, {'opacity': 101}, {'color': 'bad-color'}, {'unknown': 1}):
        with pytest.raises(ValueError):
            overlay.normalize(invalid)
    path.write_text('broken', encoding='utf-8')
    assert overlay.load(path)[0] == overlay.DEFAULTS
    assert overlay.load(path)[1]


@pytest.mark.parametrize('size', [(1280, 720), (720, 1280), (640, 360)])
def test_wrapping_clamps_box_and_background_alpha(app, size):
    style = {**overlay.DEFAULTS, 'x': 1, 'y': 1, 'width': 40, 'opacity': 100, 'background': '#ff0000'}
    image, rect = render(style, *size)
    assert rect['x'] + rect['width'] <= 1.000001
    assert rect['y'] + rect['height'] <= 1.000001
    assert rect['height'] > style['size'] / 720
    point = QPoint(round((rect['x'] + .01) * size[0]), round((rect['y'] + .01) * size[1]))
    assert image.pixelColor(point).name() == '#ff0000'
    transparent, _ = render({**style, 'opacity': 0}, *size)
    assert transparent.pixelColor(point).name() == '#123456'


def test_workbench_style_drag_output_and_qml(app, bridge, tmp_path):
    import json
    bridge.overlay_path = tmp_path / 'style.json'
    bridge.saveOverlayStyle(json.dumps({**overlay.DEFAULTS, 'size': 48, 'bold': True}))
    before = bridge.frames.image.copy()
    assert bridge.frames.sample != before  # 示例没有进入最终画布。
    bridge.state['overlay'] = '当前回应弹幕'
    bridge.draw(0)
    assert bridge.frames.image != before
    bridge.moveOverlay(.95, .95)
    bridge.saveOverlayStyle(bridge.overlayStyleJson)
    assert overlay.load(bridge.overlay_path)[0] == bridge.overlay_style
    assert bridge.overlay_rect['x'] + bridge.overlay_rect['width'] <= 1.000001
    engine = QQmlApplicationEngine()
    engine.addImageProvider('frames', bridge.frames)
    engine.rootContext().setContextProperty('bridge', bridge)
    warnings = []
    engine.warnings.connect(lambda errors: warnings.extend(str(e) for e in errors))
    engine.load(QUrl.fromLocalFile(str(ROOT / 'workbench/Main.qml')))
    assert engine.rootObjects(), warnings
    app.processEvents()
    window = engine.rootObjects()[0]
    # 用真实QML鼠标事件验证留边画面内的拖拽，而非只测Python坐标函数。
    from PySide6.QtTest import QTest
    bridge.moveOverlay(.05, .4)
    window.setProperty('positionEditing', True)
    QTest.qWait(80)
    area = window.findChild(QObject, 'overlayVideoArea')
    rect = bridge.overlay_rect
    start = area.mapToScene(QPointF((rect['x'] + .1) * area.width(),
                                    (rect['y'] + rect['height'] / 2) * area.height())).toPoint()
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(window, start + QPoint(10, -20), 30)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, start + QPoint(10, -20))
    assert bridge.overlay_style['y'] < .4
    assert overlay.load(bridge.overlay_path)[0] == bridge.overlay_style
    dialog = window.findChild(QObject, 'overlayStyleDialog')
    QMetaObject.invokeMethod(dialog, 'open')
    QTest.qWait(100)
    assert dialog.property('opened')
    window.grabWindow().save(str(tmp_path / 'style-dialog.png'))
    assert not warnings, warnings
    window.setProperty('visible', False)
