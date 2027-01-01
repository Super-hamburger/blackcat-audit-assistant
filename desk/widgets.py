"""Small painted widgets shared by the pages."""
from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QFrame, QLabel, QPushButton, QSizePolicy, QWidget)

from desk import style

_ROUND = '<ellipse cx="34" cy="52" rx="10" ry="11" fill="#FFE27A"/><ellipse cx="66" cy="52" rx="10" ry="11" fill="#FFE27A"/>'
_EYES = {
    "open": _ROUND + '<ellipse cx="34" cy="52" rx="3" ry="9" fill="#141216"/><ellipse cx="66" cy="52" rx="3" ry="9" fill="#141216"/>',
    "side": _ROUND + '<ellipse cx="28" cy="53" rx="4" ry="8" fill="#141216"/><ellipse cx="60" cy="53" rx="4" ry="8" fill="#141216"/>',
    "happy": '<path d="M24 56q10-15 20 0M56 56q10-15 20 0" fill="none" stroke="#FFE27A" stroke-width="5" stroke-linecap="round"/>',
    "sleep": '<path d="M24 54q10 8 20 0M56 54q10 8 20 0" fill="none" stroke="#FFE27A" stroke-width="4" stroke-linecap="round"/>',
    "alarm": '<circle cx="33" cy="51" r="14" fill="#fff"/><circle cx="67" cy="51" r="14" fill="#fff"/><circle cx="33" cy="51" r="4.5" fill="#141216"/><circle cx="67" cy="51" r="4.5" fill="#141216"/>',
}
_HEAD = ('<path d="M8 88C3 62 7 43 14 33L15 6Q16 1 21 5L39 20Q50 17 61 20L79 5Q84 1 85 6L86 33C93 43 97 62 92 88Z" fill="#141216"/>',
         '<path d="M46 67h8l-4 5z" fill="#FF9F7D"/>')


def paint_cat(painter, rect, mood="open"):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 88">{_HEAD[0]}{_EYES[mood]}{_HEAD[1]}</svg>'
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(rect))


class Cat(QWidget):
    def __init__(self, width=120, mood="open", badge=False):
        super().__init__()
        self.mood, self.badge = mood, badge
        self.setFixedSize(width, width if badge else round(width * .88))

    def set_mood(self, mood):
        if mood != self.mood:
            self.mood = mood
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self.badge:
            return paint_cat(painter, self.rect(), self.mood)
        clip = QPainterPath()
        clip.addEllipse(QRectF(self.rect()))
        painter.setClipPath(clip)
        painter.fillRect(self.rect(), QColor(style.ZONES["zip"]))
        size = self.width()
        paint_cat(painter, QRectF(size * .1, size * .3, size * .8, size * .704), self.mood)


class Tab(QAbstractButton):
    def __init__(self, text, zone=None):
        super().__init__()
        self.zone = zone
        self.setText(text)
        self.setCheckable(True)
        self.setFont(style.text_font(15, True))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setFixedHeight(48)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 34, 48)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        colours, area = style.current, QRectF(self.rect())
        zone = QColor(style.ZONES.get(self.zone, colours["fill"]))
        if self.isChecked() or self.underMouse():
            shape = QPainterPath()
            shape.addRoundedRect(area.adjusted(0, 0, 0, 12), 10, 10)
            painter.fillPath(shape, zone if self.isChecked() else QColor(colours["fill"]))
        if self.zone and not self.isChecked():
            painter.setPen(Qt.NoPen)
            painter.setBrush(zone)
            painter.drawRoundedRect(QRectF(17, 37, area.width() - 34, 4), 2, 2)
        painter.setPen(QColor(style.INK if self.zone and self.isChecked() else colours["text"]))
        painter.drawText(self.rect(), Qt.AlignCenter, self.text())
        if self.hasFocus():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(painter.pen().color(), 2))
            painter.drawRoundedRect(area.adjusted(4, 4, -4, -4), 7, 7)

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


class Check(QCheckBox):
    def __init__(self, text, checked=False):
        super().__init__(text)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(34)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 34, 34)

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        colours, top = style.current, (self.height() - 20) / 2
        on = self.isChecked()
        painter.setPen(QPen(QColor(colours["btn"] if on or self.hasFocus() else colours["mute"]), 2))
        painter.setBrush(QColor(colours["btn"] if on else colours["paper"]))
        painter.drawRoundedRect(QRectF(1, top, 20, 20), 4, 4)
        if on:
            tick = QPainterPath()
            tick.moveTo(6, top + 10.5)
            tick.lineTo(9.7, top + 14)
            tick.lineTo(16, top + 6.5)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(colours["btnt"]), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(tick)
        painter.setPen(QColor(colours["text"]))
        painter.drawText(self.rect().adjusted(31, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())


class Track(QWidget):
    """Thick progress bar for a coloured zone."""
    def __init__(self):
        super().__init__()
        self.ratio = 0.0
        self.setFixedHeight(16)

    def set_ratio(self, ratio):
        self.ratio = max(0.0, min(1.0, ratio))
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 8, 8)
        painter.setClipPath(shape)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 43))
        painter.fillRect(QRectF(0, 0, self.width() * self.ratio, 16), QColor(style.INK))


class FolderGrid(QWidget):
    """One box per output folder, filling up as its pages are saved."""
    GAP, HEIGHT, MIN_WIDTH = 10, 68, 78

    def __init__(self):
        super().__init__()
        self.total = self.size_each = self.saved = 0
        self.finished_label = "好了"
        self.finished = False

    def set_plan(self, total, size_each):
        self.total, self.size_each = total, max(1, size_each)
        self.saved, self.finished = 0, False
        self._fit()
        self.update()

    def set_saved(self, saved):
        self.saved = saved
        self.update()

    def set_finished(self, label):
        self.saved, self.finished, self.finished_label = self.total, True, label
        self.update()

    def count(self):
        return -(-self.total // self.size_each) if self.size_each else 0

    def folder(self, index):
        """(pages saved, pages planned) for one folder."""
        planned = min(self.size_each, self.total - index * self.size_each)
        return max(0, min(planned, self.saved - index * self.size_each)), planned

    def _columns(self):
        return max(1, (self.width() + self.GAP) // (self.MIN_WIDTH + self.GAP))

    def _fit(self):
        rows = -(-self.count() // self._columns())
        self.setMinimumHeight(max(0, rows * (self.HEIGHT + self.GAP) - self.GAP))

    def resizeEvent(self, event):
        self._fit()
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        columns, colours = self._columns(), style.current
        width = (self.width() - self.GAP * (columns - 1)) / columns
        yellow = QColor(style.ZONES["zip"])
        small, number = style.text_font(12), style.number_font(20, True)
        for index in range(self.count()):
            row, column = divmod(index, columns)
            box = QRectF(column * (width + self.GAP), row * (self.HEIGHT + self.GAP), width, self.HEIGHT)
            if not box.intersects(QRectF(event.rect())):
                continue
            saved, planned = self.folder(index)
            painter.fillRect(box, QColor("#FFF0B5" if saved else colours["fill"]))
            fill = self.HEIGHT * saved / planned
            painter.fillRect(QRectF(box.x(), box.bottom() - fill, width, fill), yellow)
            painter.setPen(QColor(style.INK if saved else colours["text"]))
            painter.setFont(number)
            painter.drawText(box.adjusted(10, 7, 0, 0), Qt.AlignLeft | Qt.AlignTop, f"{index + 1:02d}")
            painter.setFont(small)
            label = (self.finished_label if self.finished else "好了") if saved == planned else f"{saved} / {planned}" if saved else f"{planned} 页"
            painter.drawText(box.adjusted(10, 0, 0, -8), Qt.AlignLeft | Qt.AlignBottom, label)


class Elided(QLabel):
    """Single-line label that shortens long text in the middle."""
    def __init__(self, text=""):
        super().__init__(text)
        self.setToolTip(text)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft,
                         self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, self.width()))


def label(text="", px=14, bold=False, role=None, wrap=False):
    widget = QLabel(text)
    widget.setFont(style.text_font(px, bold))
    widget.setWordWrap(wrap)
    if role:
        widget.setProperty("role", role)
    return widget


def set_role(widget, role):
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def button(text, kind="", slot=None):
    widget = QPushButton(text)
    widget.setObjectName(kind)
    widget.setCursor(Qt.PointingHandCursor)
    widget.setFocusPolicy(Qt.TabFocus)
    if slot:
        widget.clicked.connect(lambda _checked=False: slot())
    return widget


def rule(vertical=False):
    line = QFrame()
    line.setObjectName("rule")
    line.setFixedWidth(2) if vertical else line.setFixedHeight(2)
    return line


def zone_frame(zone):
    frame = QFrame()
    frame.setObjectName("zone")
    frame.setStyleSheet(f"QFrame#zone {{ background: {style.ZONES[zone]}; }}")
    return frame
