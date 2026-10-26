"""回应弹幕的本机样式持久化与最终画布绘制。"""
import json
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QTextCharFormat, QTextLayout, QTextOption

DEFAULTS = dict(font='Microsoft YaHei', size=32, bold=False, color='#ffffff',
                outline_color='#000000', outline=2, background='#000000', opacity=67,
                radius=10, padding=16, align='left', width=90, x=.05, y=.72)
LIMITS = dict(size=(12, 96), outline=(0, 8), opacity=(0, 100), radius=(0, 60),
              padding=(0, 48), width=(15, 100), x=(0, 1), y=(0, 1))


def normalize(value):
    result = dict(DEFAULTS)
    for key, item in value.items():
        if key in LIMITS:
            lo, hi = LIMITS[key]
            if type(item) not in (int, float) or not math.isfinite(item) or not lo <= item <= hi:
                raise ValueError('弹幕样式数值超出范围：' + key)
            result[key] = float(item) if key in ('x', 'y') else round(item)
        elif key in ('color', 'outline_color', 'background'):
            if not isinstance(item, str) or not QColor(item).isValid():
                raise ValueError('弹幕颜色无效：' + key)
            result[key] = QColor(item).name()
        elif key == 'bold' and type(item) is bool:
            result[key] = item
        elif key == 'font' and isinstance(item, str) and 0 < len(item.strip()) <= 100:
            result[key] = item.strip()
        elif key == 'align' and item in ('left', 'center', 'right'):
            result[key] = item
        else:
            raise ValueError('弹幕样式字段无效：' + key)
    return result


def load(path):
    try:
        return normalize(json.loads(Path(path).read_text('utf-8'))), ''
    except FileNotFoundError:
        return dict(DEFAULTS), ''
    except (OSError, ValueError, TypeError, AttributeError):
        return dict(DEFAULTS), '弹幕样式文件读取失败，已使用默认样式；可重新设置并保存'


def save(path, value):
    value = normalize(value)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
    return value


def paint(painter, text, width, height, style):
    """尺寸按720高基准缩放；返回受画布约束的归一化矩形供预览拖动。"""
    scale = height / 720
    inset = (style['padding'] + style['outline']) * scale
    box_width = width * style['width'] / 100
    font = QFont(style['font'])
    font.setPixelSize(max(1, round(style['size'] * scale)))
    font.setBold(style['bold'])
    text = text.replace('\n', '\u2028')
    text_width = max(1, box_width - 2 * inset)
    # 先排版定位第三行，再将剩余内容省略成一行；QString索引按UTF-16计算。
    probe = QTextLayout(text, font)
    probe_option = QTextOption()
    probe_option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
    probe.setTextOption(probe_option)
    probe.beginLayout()
    for index in range(3):
        line = probe.createLine()
        if not line.isValid():
            break
        line.setLineWidth(text_width)
        if index == 2:
            encoded = text.encode('utf-16-le')
            start = line.textStart() * 2
            prefix = encoded[:start].decode('utf-16-le')
            tail = encoded[start:].decode('utf-16-le').replace('\u2028', ' ')
            text = prefix + QFontMetricsF(font).elidedText(tail, Qt.ElideRight, text_width)
    probe.endLayout()
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
    option.setAlignment({'left': Qt.AlignLeft, 'center': Qt.AlignHCenter, 'right': Qt.AlignRight}[style['align']])
    layout.setTextOption(option)
    fmt = QTextCharFormat()
    fmt.setForeground(QColor(style['color']))
    if style['outline']:
        fmt.setTextOutline(QPen(QColor(style['outline_color']), style['outline'] * scale,
                                Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    span = QTextLayout.FormatRange()
    span.start, span.length, span.format = 0, len(text.encode('utf-16-le')) // 2, fmt
    layout.setFormats([span])
    layout.beginLayout()
    content_height = 0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(text_width)
        line.setPosition(QPointF(0, content_height))
        content_height += line.height()
    layout.endLayout()
    box_height = min(height, content_height + 2 * inset)
    x = min(width - box_width, width * style['x'])
    y = min(height - box_height, height * style['y'])
    rect = QRectF(x, y, box_width, box_height)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    background = QColor(style['background'])
    background.setAlphaF(style['opacity'] / 100)
    painter.setPen(Qt.NoPen)
    painter.setBrush(background)
    painter.drawRoundedRect(rect, style['radius'] * scale, style['radius'] * scale)
    painter.setClipRect(rect)
    layout.draw(painter, QPointF(x + inset, y + inset))
    painter.restore()
    return dict(x=x / width, y=y / height, width=box_width / width, height=box_height / height)
