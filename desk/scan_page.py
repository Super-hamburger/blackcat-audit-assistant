"""Scan check page: outbound number, then SKU; only a full match releases the parcel."""
import queue
import threading
import time

from PySide6.QtCore import QDate, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QDateEdit, QFrame, QHBoxLayout, QHeaderView, QLabel, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from core.app_logger import AppLogger
from desk import style
from desk.output import default_folder, reveal
from desk.scan_field import ScanField
from desk.widgets import Cat, button, label, rule, set_role
from modules.order_check.checker import Checker, CheckError, export_waiting, read_excel
from modules.order_check.site import SiteError, SiteSession

# state: (background, text colour, cat, sound)
LOOKS = {
    "idle": (style.ZONES["scan"], style.INK, "sleep", None),
    "ready": (style.ZONES["scan"], style.INK, "open", None),
    "sku": ("#A78BFF", style.INK, "open", "order"),
    "pass": ("#0A774C", "#FFFFFF", "happy", "pass"),
    "block": ("#C51F2F", "#FFFFFF", "alarm", "block"),
    "hold": ("#FFB224", style.INK, "side", "hold"),
}


class SiteReader(QThread):
    """Owns the website window. Playwright only works in the thread that started it."""
    said = Signal(str)
    loaded = Signal(list, str)
    failed = Signal(str)

    def __init__(self, parent, session_class=SiteSession):
        super().__init__(parent)
        self.session_class, self.jobs, self.cancelled = session_class, queue.Queue(), threading.Event()

    def read(self, start, end):
        self.cancelled.clear()
        self.jobs.put((start, end))
        if not self.isRunning():
            self.start()

    def run(self):
        session = self.session_class()
        while (job := self.jobs.get()) is not None:
            begun = time.time()
            try:
                rows = session.read_orders(*job, say=self.said.emit, stopped=self.cancelled.is_set)
            except Exception as error:
                message = str(error) if isinstance(error, SiteError) else f"读取网站时出错：{error}"
                AppLogger().write("ERROR", f"扫码验单读取网站：{message}｜原因 {error.__cause__!r}｜{session.describe()}")
                self.failed.emit(message)
            else:
                AppLogger().write("INFO", f"扫码验单读取网站：成功，{len(rows)} 行，用时 {time.time() - begun:.0f} 秒")
                self.loaded.emit(rows, job[0] if job[0] == job[1] else f"{job[0]} 到 {job[1]}")
        session.close()

    def stop(self):
        self.cancelled.set()
        if self.isRunning():
            self.jobs.put(None)
            self.wait(15000)


class ScanPage(QWidget):
    changed = Signal()

    def __init__(self, sounds, path, session_class=SiteSession):
        super().__init__()
        self.sounds = sounds
        self.checker = Checker(path)
        self.reading = False
        self.reader = SiteReader(self, session_class)
        self.reader.said.connect(self._on_said)
        self.reader.loaded.connect(self._on_loaded)
        self.reader.failed.connect(self._on_failed)
        self._build()
        self._show_idle()
        self._say(f"上次读取：{self.checker.source}" if self.checker.total else "还没读取订单")
        self._refresh()

    # ---- layout -------------------------------------------------------
    def _build(self):
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_stage())
        self.stack.addWidget(self._build_list())
        line.addWidget(self.stack, 1)
        line.addWidget(self._build_side())

    def _build_stage(self):
        self.stage = QFrame()
        self.stage.setObjectName("stage")
        box = QVBoxLayout(self.stage)
        box.setContentsMargins(28, 18, 28, 26)
        box.setSpacing(0)
        head = QHBoxLayout()
        self.verdict = QLabel()
        self.verdict.setWordWrap(True)
        self.cat = Cat(130)
        head.addWidget(self.verdict, 1, Qt.AlignVCenter)
        head.addWidget(self.cat, 0, Qt.AlignBottom)
        box.addLayout(head)
        self.line = QFrame()
        self.line.setObjectName("line")
        self.line.setFixedHeight(4)
        box.addWidget(self.line)
        box.addStretch()
        self.number_caption = label("", 15)
        box.addWidget(self.number_caption)
        self.number = QLabel()
        box.addWidget(self.number)
        box.addSpacing(18)
        row = QHBoxLayout()
        column = QVBoxLayout()
        self.sku_caption = label("", 15)
        self.sku = QLabel()
        self.sku.setTextInteractionFlags(Qt.TextSelectableByMouse)
        column.addWidget(self.sku_caption)
        column.addWidget(self.sku)
        row.addLayout(column, 1)
        self.mark_button = button("标记这一单", "pill", self.on_mark)
        row.addWidget(self.mark_button, 0, Qt.AlignBottom)
        box.addLayout(row)
        box.addStretch()
        self.field = ScanField()
        self.field.setObjectName("gun")
        self.field.setAccessibleName("扫码输入")
        self.field.setFont(style.number_font(24))
        self.field.scanned.connect(self.on_scan)
        box.addWidget(self.field)
        return self.stage

    def _build_list(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(26, 18, 26, 18)
        box.setSpacing(12)
        head = QHBoxLayout()
        self.list_title = label("", 22, True)
        head.addWidget(self.list_title, 1)
        head.addWidget(button("导出 Excel", "pill", self.on_export))
        head.addWidget(button("回到扫码", "pill", self.show_stage))
        box.addLayout(head)
        self.table = QTableWidget(0, 4)
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        box.addWidget(self.table, 1)
        return page

    def _build_side(self):
        side = QWidget()
        side.setFixedWidth(290)
        box = QVBoxLayout(side)
        box.setContentsMargins(24, 18, 24, 18)
        box.setSpacing(8)
        box.addWidget(label("订单日期", bold=True))
        dates = QHBoxLayout()
        dates.setSpacing(6)
        self.dates = []
        for name in ("开始日期", "结束日期"):
            edit = QDateEdit(QDate.currentDate())
            edit.setDisplayFormat("yyyy-MM-dd")
            edit.setCalendarPopup(True)
            edit.setMaximumDate(QDate.currentDate())
            edit.setAccessibleName(name)
            self.dates.append(edit)
            dates.addWidget(edit)
        self.dates[0].dateChanged.connect(lambda day: self.dates[1].date() < day and self.dates[1].setDate(day))
        self.dates[1].dateChanged.connect(lambda day: self.dates[0].date() > day and self.dates[0].setDate(day))
        box.addLayout(dates)
        self.read_button = button("", "pill", self.on_read)
        box.addWidget(self.read_button)
        self.status = label("", role="mute", wrap=True)
        box.addWidget(self.status)
        box.addSpacing(6)
        box.addWidget(rule())
        self.count = label("0")
        self.count.setFont(style.number_font(76, True))
        self.count.setFixedHeight(76)
        box.addWidget(self.count)
        self.total = label("", 15, True)
        box.addWidget(self.total)
        self.tally = label("", role="mute")
        box.addWidget(self.tally)
        self.waiting_button = button("", "pill", self.show_waiting)
        box.addWidget(self.waiting_button)
        box.addSpacing(8)
        box.addWidget(label("最近扫描", 15, True))
        self.recent = QVBoxLayout()
        self.recent.setSpacing(6)
        box.addLayout(self.recent)
        box.addStretch()
        return side

    # ---- display ------------------------------------------------------
    def _look(self, state, text, number="", sku="", caption="应放入的 SKU"):
        background, colour, mood, sound = LOOKS[state]
        self.stage.setStyleSheet(
            f"QFrame#stage {{ background: {background}; }} QFrame#line {{ background: {colour}; }}"
            f"QFrame#stage QLabel {{ color: {colour}; }}"
            f"QFrame#stage QPushButton#pill {{ color: {colour}; border-color: {colour}; }}"
            f"QFrame#stage QPushButton#pill:hover {{ background: {colour}; color: {background}; }}"
            f"QLineEdit#gun {{ background: white; color: {style.INK}; border: 3px solid {style.INK}; padding: 0 16px; min-height: 56px; }}"
            f"QLineEdit#gun:disabled {{ background: #ECE7FF; color: {style.INK}; }}")
        self.state = state
        self.cat.set_mood(mood)
        self.verdict.setText(text)
        self.number_caption.setText("" if state == "idle" else "出库单号")
        self.number.setText("-".join((number[:4], number[4:8], number[8:])) if len(number) == 12 and number.isdigit() else number)
        self.sku_caption.setText(caption if sku else "")
        self.sku.setText(sku)
        self.mark_button.setVisible(self.checker.current is not None)
        self._fit()
        if sound:
            self.sounds.play(sound)

    def _fit(self):
        width = self.stage.width()
        self.verdict.setFont(style.text_font(max(32, min(66, width // 13)), True))
        self.number.setFont(style.number_font(max(40, min(88, width // 10)), True))
        self.sku.setFont(style.number_font(max(24, min(42, width // 20)), True))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _show_idle(self):
        if self.checker.total or self.checker.excluded:
            self._look("ready", "请扫单号", "等待扫描")
        else:
            self._look("idle", "先读取订单")

    def _say(self, text, problem=False):
        self.status.setText(text)
        set_role(self.status, "bad" if problem else "mute")

    def _refresh(self):
        check, waiting = self.checker, self.checker.waiting()
        self.count.setText(f"{check.released:,}")
        self.total.setText(f"/ {check.total:,} 单已放行")
        self.tally.setText(f"拦截 {check.blocked} 次，标记 {len(check.marked)} 单" +
                           (f"\n另有 {len(check.excluded)} 单不是单件，不在这里验" if check.excluded else ""))
        self.waiting_button.setText(f"查看没放行的 {len(waiting)} 单")
        self.waiting_button.setVisible(bool(waiting))
        self.read_button.setText("取消读取" if self.reading else "重新读取" if check.total else "从网站读取")
        for edit in self.dates:
            edit.setMaximumDate(QDate.currentDate())
            edit.setEnabled(not self.reading)
        self.field.setEnabled(bool(check.total or check.excluded))
        self.field.setPlaceholderText("扫码枪会自动输入到这里" if self.field.isEnabled() else "")
        self.changed.emit()

    def _note(self, code, text, role=None):
        row = QWidget()
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label(code), 1)
        box.addWidget(label(text, bold=True, role=role))
        self.recent.insertWidget(0, row)
        while self.recent.count() > 6:
            old = self.recent.takeAt(6).widget()
            old.hide()
            old.deleteLater()

    def show_stage(self):
        self.stack.setCurrentIndex(0)
        self.field.setFocus()

    def show_waiting(self):
        waiting = self.checker.waiting()
        self.list_title.setText(f"没放行的 {len(waiting)} 单")
        self.table.setRowCount(len(waiting))
        for row, order in enumerate(waiting):
            status = self.checker.status(order.number)
            for column, text in enumerate((order.number, order.sku, status, order.added[:16])):
                item = QTableWidgetItem(text)
                if status != "没扫" and column == 2:
                    item.setForeground(QColor(style.current["bad"]))
                self.table.setItem(row, column, item)
        self.stack.setCurrentIndex(1)
        self.field.setFocus()

    def on_export(self):
        try:
            path = export_waiting(self.checker, default_folder())
        except CheckError as error:
            self._say(str(error), True)
            return self.sounds.play("hold")
        self._say(f"已导出 {path.name}")
        reveal([path])
        self.sounds.play("done")
        self.field.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        self.field.setFocus()

    def keyPressEvent(self, event):
        # Wherever the focus went, a scan must still reach the field.
        if self.field.isEnabled() and not self.field.hasFocus() and event.text().strip():
            self.show_stage()
            self.field.keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    # ---- scanning -----------------------------------------------------
    def on_scan(self, code):
        result = self.checker.scan(code)
        if result is None:
            return
        self.stack.setCurrentIndex(0)
        if result.scanned and result.number:
            self._look("block", result.text, result.number, result.sku, f"应放入的 SKU，刚才扫到 {result.scanned}")
        elif result.scanned:
            self._look("block", result.text, result.scanned)
        else:
            self._look(result.state, result.text, result.number, result.sku)
        if result.state == "pass":
            self._note(result.number, "放行", "good")
        elif result.state == "block":
            self._note(result.scanned or result.number, "拦截", "bad")
        elif result.state == "hold":
            self._note(result.number, "重复")
        self._refresh()

    def on_mark(self):
        result = self.checker.mark()
        if result:
            self._look("hold", result.text, result.number, result.sku)
            self._note(result.number, "标记")
            self._refresh()
        self.field.setFocus()

    # ---- loading orders -----------------------------------------------
    def on_read(self):
        if self.reading:
            self.reader.cancelled.set()
            return self._say("正在取消")
        self.reading = True
        self._say("正在连接网站")
        self._refresh()
        self.reader.read(*(edit.date().toString("yyyy-MM-dd") for edit in self.dates))

    def _on_said(self, text):
        self._say(text)
        if self.state == "idle":
            self._look("idle", "请先登录" if "登录" in text else "正在读取")

    def _on_loaded(self, rows, source):
        self.reading = False
        self._load(rows, source)

    def _on_failed(self, message):
        self.reading = False
        self._say(message, True)
        if self.state == "idle":
            self._show_idle()
        self._refresh()
        self.sounds.play("hold")
        self.field.setFocus()

    def _load(self, rows, source):
        try:
            self.checker.load(rows, source)
        except (CheckError, OSError) as error:
            return self._on_failed(str(error) if isinstance(error, CheckError) else "订单没能保存，请检查磁盘空间")
        self._say(f"{source}，{time.strftime('%H:%M')} 读取")
        self._show_idle()
        self._refresh()
        self.show_stage()
        self.sounds.play("file")

    @property
    def busy(self):
        return self.reading

    def add_files(self, paths):
        """Orders exported by the website, for when it cannot be read directly."""
        try:
            rows = [row for path in paths for row in read_excel(path)]
        except CheckError as error:
            return self._on_failed(str(error))
        self._load(rows, "Excel 导出表")

    def stop(self):
        self.reader.stop()
