"""Home, records, settings, and the placeholder for stations not built yet."""
import os
import time
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QButtonGroup, QGridLayout, QHBoxLayout, QHeaderView,
                               QPushButton, QScrollArea, QSizePolicy, QSlider, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from desk import style
from desk.sounds import SOUNDS
from desk.widgets import Check, button, label, paint_cat, rule, zone_frame

STATIONS = [("paste", "文件粘贴"), ("zip", "面单压缩"), ("print", "面单打印"), ("scan", "扫码验单")]


def finished_count(records, kind, prefix):
    """Pages or orders finished by one station in records whose time starts with prefix."""
    return sum(int(r.get("success", 0) or 0) for r in records
               if r.get("type") == kind and str(r.get("time", "")).startswith(prefix))


class Tile(QAbstractButton):
    def __init__(self, zone, title):
        super().__init__()
        self.zone, self.title, self.number, self.caption, self.cat = zone, title, "", "", False
        self.setAccessibleName(title)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_content(self, number, caption, cat=False):
        self.number, self.caption, self.cat = number, caption, cat
        self.update()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        zone, area = QColor(style.ZONES[self.zone]), QRectF(self.rect())
        painter.fillRect(self.rect(), zone.lighter(106) if self.underMouse() else zone)
        if self.cat:
            size = min(200, area.width() * .3, area.height() * .55)
            paint_cat(painter, QRectF(area.right() - size - 26, area.bottom() - size * .88 + 1, size, size * .88))
        painter.setPen(QColor(style.INK))
        painter.setFont(style.text_font(21, True))
        painter.drawText(area.adjusted(28, 22, -28, 0), Qt.AlignTop | Qt.AlignLeft, self.title)
        painter.setFont(style.text_font(15))
        painter.drawText(area.adjusted(28, 0, -28, -24), Qt.AlignBottom | Qt.AlignLeft, self.caption)
        if self.number:
            painter.setFont(style.number_font(max(64, min(120, self.window().width() // 10)), True))
            painter.drawText(area.adjusted(26, 0, 0, -48), Qt.AlignBottom | Qt.AlignLeft, self.number)
        if self.hasFocus():
            painter.setPen(QPen(QColor(style.INK), 3))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(area.adjusted(7, 7, -7, -7))


class HomePage(QWidget):
    chosen = Signal(str)

    def __init__(self, data_manager, scan_summary):
        super().__init__()
        self.data, self.scan_summary = data_manager, scan_summary
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        grid.setColumnStretch(0, 5)
        grid.setColumnStretch(1, 5)
        self.tiles = {}
        for index, (zone, title) in enumerate(STATIONS):
            tile = self.tiles[zone] = Tile(zone, title)
            tile.clicked.connect(lambda _checked=False, z=zone: self.chosen.emit(z))
            grid.addWidget(tile, index // 2, index % 2)
        self.refresh()

    def station_at(self, position):
        """Station whose tile is under a point of this page."""
        return next((zone for zone, tile in self.tiles.items() if tile.geometry().contains(position)), None)

    def refresh(self):
        records, today = self.data.get_records(), time.strftime("%Y-%m-%d")
        self.tiles["paste"].set_content(f"{finished_count(records, '文件粘贴', today):,}", "单，今天已完成")
        self.tiles["scan"].set_content(*self.scan_summary())
        self.tiles["print"].set_content(f"{finished_count(records, '面单打印', today):,}", "张，今天已生成")
        self.tiles["zip"].set_content(f"{finished_count(records, '面单压缩', today):,}", "页，今天已完成", cat=True)


class RecordsPage(QWidget):
    def __init__(self, data_manager, released_by_day):
        super().__init__()
        self.data, self.released_by_day = data_manager, released_by_day
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        frame = zone_frame("zip")
        line = QHBoxLayout(frame)
        line.setContentsMargins(26, 18, 26, 20)
        line.setSpacing(60)
        self.numbers = []
        for caption in ("今天压缩（页）", "本月压缩（页）"):
            column = QVBoxLayout()
            column.setSpacing(2)
            number = label("0")
            number.setFont(style.number_font(60, True))
            self.numbers.append(number)
            column.addWidget(number)
            column.addWidget(label(caption, bold=True))
            line.addLayout(column)
        line.addStretch()
        box.addWidget(frame)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["时间", "功能", "数量", "结果", "输出目录"])
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setToolTip("双击打开输出目录")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(self.open_row)
        holder = QVBoxLayout()
        holder.setContentsMargins(18, 10, 18, 10)
        self.empty = label("还没有记录", role="mute")
        holder.addWidget(self.empty)
        holder.addWidget(self.table, 1)
        box.addLayout(holder, 1)
        self.refresh()

    def refresh(self):
        records = self.data.get_records() + [
            {"time": day, "type": "扫码验单", "total": count, "note": "放行"} for day, count in self.released_by_day().items()]
        records.sort(key=lambda record: str(record.get("time", "")), reverse=True)
        for widget, prefix in zip(self.numbers, (time.strftime("%Y-%m-%d"), time.strftime("%Y-%m"))):
            widget.setText(f"{finished_count(records, '面单压缩', prefix):,}")
        self.empty.setVisible(not records)
        self.table.setVisible(bool(records))
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            failed = int(record.get("failed", 0) or 0)
            kind = str(record.get("type", ""))
            bad = failed or kind.endswith("失败")
            values = [str(record.get("time", ""))[:16], kind.removesuffix("失败"),
                      f"{int(record.get('total', 0) or 0):,}", (record.get("note") or "未完成") if bad else "完成",
                      str(record.get("output", ""))]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 3:
                    item.setForeground(QColor(style.current["bad" if bad else "good"]))
                self.table.setItem(row, column, item)

    def open_row(self, row, _column):
        path = Path(self.table.item(row, 4).text())
        if str(path) != "." and path.exists():
            os.startfile(path)


class SettingsPage(QWidget):
    theme_changed = Signal(str)
    paste_changed = Signal()
    restart_wanted = Signal()

    def __init__(self, settings, save_settings, sounds, updater):
        super().__init__()
        self.settings, self.save_settings, self.sounds = settings, save_settings, sounds
        self.updater = updater
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._build_sounds())
        line.addWidget(scroll, 17)
        line.addWidget(self._build_options(), 10)

    def _toggle(self, key, text, default):
        check = Check(text, bool(self.settings.get(key, default)))
        check.toggled.connect(lambda on: self._save(key, on))
        return check

    def _save(self, key, value):
        self.settings[key] = value
        self.save_settings()

    def _build_sounds(self):
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(26, 20, 26, 20)
        box.setSpacing(10)
        box.addWidget(label("音效", 22, True))
        box.addWidget(label("点一下试听", role="mute"))
        pads = QGridLayout()
        pads.setSpacing(12)
        for index, (name, (title, use, colour)) in enumerate(SOUNDS.items()):
            pad = QPushButton(f"{title}\n{use}")
            pad.setObjectName("pad")
            pad.setCursor(Qt.PointingHandCursor)
            pad.setMinimumHeight(88)
            pad.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            pad.setStyleSheet(
                f"QPushButton {{ background: {colour}; color: {style.INK}; border-radius: 10px; text-align: left; padding: 8px 14px; font-weight: bold; }}"
                f"QPushButton:hover {{ background: {QColor(colour).lighter(107).name()}; }}"
                f"QPushButton:focus {{ border: 3px solid {style.INK}; }}")
            pad.clicked.connect(lambda _checked=False, n=name: self.sounds.play(n))
            pads.addWidget(pad, index // 3, index % 3)
        box.addLayout(pads)
        box.addSpacing(8)
        box.addWidget(rule())
        row = QHBoxLayout()
        row.addWidget(label("音量", bold=True), 1)
        slider = QSlider(Qt.Horizontal)
        slider.setAccessibleName("音量")
        slider.setRange(0, 100)
        slider.setFixedWidth(260)
        slider.setValue(int(self.settings.get("volume", 60)))
        slider.valueChanged.connect(lambda value: self._save("volume", value))
        slider.sliderReleased.connect(lambda: self.sounds.play("pass"))
        row.addWidget(slider)
        box.addLayout(row)
        box.addWidget(self._toggle("click_sound", "按钮点击音", False))
        box.addWidget(self._toggle("alarm_when_muted", "静音时仍播放拦截警报", True))
        box.addStretch()
        return panel

    def _build_options(self):
        panel = QWidget()
        panel.setObjectName("fill")
        panel.setAttribute(Qt.WA_StyledBackground)
        box = QVBoxLayout(panel)
        box.setContentsMargins(26, 20, 26, 20)
        box.setSpacing(6)
        box.addWidget(label("常用选项", 22, True))
        box.addSpacing(10)
        box.addWidget(self._toggle("open_output", "完成后打开文件夹并选中文件", True))
        box.addSpacing(12)
        box.addWidget(label("文件粘贴", bold=True))
        stop = self._toggle("paste_stop_on_problem", "有问题订单就全部停止", False)
        stop.toggled.connect(lambda _on: self.paste_changed.emit())
        box.addWidget(stop)
        box.addSpacing(12)
        box.addWidget(label("面单压缩", bold=True))
        box.addWidget(self._toggle("auto_zip", "压缩成 ZIP", True))
        box.addSpacing(16)
        box.addWidget(label("外观", bold=True))
        row = QHBoxLayout()
        self.theme_group = QButtonGroup(self)
        for name, text in (("light", "浅色"), ("dark", "深色")):
            choice = button(text)
            choice.setCheckable(True)
            choice.setChecked(self.settings.get("desk_theme", "light") == name)
            choice.clicked.connect(lambda _checked=False, n=name: self._choose_theme(n))
            self.theme_group.addButton(choice)
            row.addWidget(choice)
        row.addStretch()
        box.addLayout(row)
        box.addSpacing(16)
        box.addWidget(label(f"版本 {self.updater.version}", bold=True))
        box.addWidget(self._toggle("auto_update_check", "自动检查更新", True))
        self.update_text = label("", role="mute", wrap=True)
        box.addWidget(self.update_text)
        self.update_button = button("", "pill", self._on_update)
        box.addWidget(self.update_button, 0, Qt.AlignLeft)
        self.updater.changed.connect(self._show_update)
        self._show_update()
        box.addStretch()
        return panel

    def _show_update(self):
        updater = self.updater
        self.update_text.setText(updater.text)
        self.update_text.setVisible(bool(updater.text))
        names = {"available": "下载新版本", "ready": "重启并更新", "checking": "请稍等", "downloading": "请稍等"}
        self.update_button.setText(names.get(updater.state, "检查更新"))
        self.update_button.setEnabled(updater.state not in ("checking", "downloading"))

    def _on_update(self):
        if self.updater.state == "ready":
            self.restart_wanted.emit()
        elif self.updater.state == "available":
            self.updater.download()
        else:
            self.updater.check()

    def _choose_theme(self, name):
        self._save("desk_theme", name)
        self.theme_changed.emit(name)
