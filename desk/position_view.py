"""Editor for where labels are printed: left/right, up/down and size per label type."""
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractSpinBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from desk import style
from desk.widgets import label
from modules.label_printing.calibration import LabelPrintAdjustment, adjustment_from_dict, adjustment_to_dict
from modules.label_sort.sorter import DEFAULT_POSITION, KINDS


def load_positions(settings):
    """Saved position per label type; anything missing or damaged becomes the default."""
    saved = settings.get("label_position")
    positions = {}
    for kind in KINDS:
        try:
            positions[kind] = adjustment_from_dict(saved[kind])
        except (TypeError, KeyError, ValueError):
            positions[kind] = DEFAULT_POSITION
    return positions


def describe(position):
    parts = []
    for value, less, more in ((position.offset_x_tenth_mm, "向左", "向右"), (position.offset_y_tenth_mm, "向上", "向下")):
        if value:
            parts.append(f"{less if value < 0 else more} {abs(value) / 10:.1f} 毫米")
    if position.scale_tenth_percent != 1000:
        parts.append(f"缩放 {position.scale_tenth_percent / 10:.1f}%")
    return "，".join(parts) or "不调整"


class Number(QDoubleSpinBox):
    def __init__(self, low, high, suffix, name):
        super().__init__()
        self.setDecimals(1)
        self.setRange(low, high)
        self.setSingleStep(.1)
        self.setSuffix(suffix)
        self.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(name)

    def wheelEvent(self, event):
        event.ignore()  # scrolling over a field must never move the labels


class Preview(QWidget):
    """The label page: dashed where it was, solid where it will be printed."""
    PAGE = (115.2, 198.1)

    def __init__(self):
        super().__init__()
        self.position = DEFAULT_POSITION
        self.setFixedSize(150, 258)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        unit = self.width() / self.PAGE[0]
        painter.fillRect(self.rect(), Qt.white)
        painter.setPen(QPen(QColor("#A6A3B0"), 1))
        painter.drawRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5))
        area = QRectF(13 * unit, 3 * unit, 99 * unit, 170 * unit)
        painter.setPen(QPen(QColor("#A6A3B0"), 1.5, Qt.DashLine))
        painter.drawRect(area)
        scale = self.position.scale_tenth_percent / 1000
        centre = QRectF(self.rect()).center()
        painter.translate(centre.x() + self.position.offset_x_tenth_mm / 10 * unit,
                          centre.y() + self.position.offset_y_tenth_mm / 10 * unit)
        painter.scale(scale, scale)
        painter.translate(-centre)
        painter.setPen(QPen(QColor(style.INK), 2))
        painter.setBrush(QColor(255, 159, 125, 70))
        painter.drawRect(area)
        for index in range(18):
            painter.fillRect(QRectF(area.x() + 10 + index * 4, area.y() + 10, 1 + index % 3, 24), QColor(style.INK))


class PositionView(QWidget):
    changed = Signal()

    def __init__(self, settings, save_settings):
        super().__init__()
        self.settings, self.save_settings = settings, save_settings
        self.positions = load_positions(settings)
        line = QHBoxLayout(self)
        line.setContentsMargins(26, 20, 26, 20)
        line.setSpacing(34)
        box = QVBoxLayout()
        box.setSpacing(6)
        box.addWidget(label("调整打印位置", 22, True))
        box.addWidget(label("左右：负数向左，正数向右\n上下：负数向上，正数向下", role="mute"))
        self.fields, self.texts = {}, {}
        for kind in KINDS:
            box.addSpacing(18)
            box.addWidget(label(kind, 17, True))
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(4)
            position = self.positions[kind]
            values = (position.offset_x_tenth_mm, position.offset_y_tenth_mm, position.scale_tenth_percent)
            self.fields[kind] = []
            for column, (name, low, high, suffix) in enumerate(
                    (("左右", -20, 20, " 毫米"), ("上下", -20, 20, " 毫米"), ("缩放", 50, 150, " %"))):
                field = Number(low, high, suffix, f"{kind} {name}")
                field.setValue(values[column] / 10)
                field.valueChanged.connect(lambda _value, k=kind: self._edit(k))
                self.fields[kind].append(field)
                grid.addWidget(label(name), 0, column)
                grid.addWidget(field, 1, column)
            box.addLayout(grid)
            self.texts[kind] = label(describe(position), bold=True)
            box.addWidget(self.texts[kind])
        box.addStretch()
        line.addLayout(box, 1)
        side = QVBoxLayout()
        side.setSpacing(8)
        side.addStretch()
        self.preview = Preview()
        self.caption = label("")
        side.addWidget(self.preview)
        side.addWidget(self.caption, 0, Qt.AlignHCenter)
        side.addStretch()
        line.addLayout(side)
        self._show(KINDS[0])

    def _show(self, kind):
        self.preview.position = self.positions[kind]
        self.preview.update()
        self.caption.setText(f"{kind}示意")

    def _edit(self, kind):
        self.positions[kind] = LabelPrintAdjustment(*(round(field.value() * 10) for field in self.fields[kind]))
        self.texts[kind].setText(describe(self.positions[kind]))
        self.settings["label_position"] = {name: adjustment_to_dict(value) for name, value in self.positions.items()}
        self.save_settings()
        self._show(kind)
        self.changed.emit()
