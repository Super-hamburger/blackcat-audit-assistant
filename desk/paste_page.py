"""File paste page: add shelves to the Yamato template and export one table."""
import time
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QSizePolicy,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from desk import style
from desk.job import JobPage
from desk.output import OutputField, reveal
from desk.widgets import Cat, button, label, rule, zone_frame
from modules.shelf_fill.filler import ORDERS, ROLE_NAMES, TEMPLATE, FillError, generate, identify, make_plan


class Slot(QAbstractButton):
    """A sheet of paper that shows which workbook was added."""
    def __init__(self, role):
        super().__init__()
        self.role, self.name, self.count = role, "", 0
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(110)
        self.setMaximumHeight(180)
        self.set_file("", 0)

    def set_file(self, name, count):
        self.name, self.count = name, count
        self.setAccessibleName(f"{ROLE_NAMES[self.role]}，{name or '还没放入'}")
        self.setToolTip(name)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        area, fold = QRectF(self.rect()), 24
        sheet = QPainterPath()
        sheet.moveTo(area.topLeft())
        sheet.lineTo(area.right() - fold, area.top())
        sheet.lineTo(area.right(), area.top() + fold)
        sheet.lineTo(area.bottomRight())
        sheet.lineTo(area.bottomLeft())
        sheet.closeSubpath()
        painter.fillPath(sheet, QColor(255, 255, 255, 255 if self.name else 120))
        if self.hasFocus():
            painter.strokePath(sheet, QPen(QColor(style.INK), 4))
        inner = area.adjusted(18, 14, -18, -14)
        painter.setPen(QColor(style.INK))
        painter.setFont(style.text_font(17, True))
        painter.drawText(inner, Qt.AlignTop | Qt.AlignLeft, ROLE_NAMES[self.role])
        painter.setFont(style.text_font(14))
        text = painter.fontMetrics().elidedText(self.name or "拖进来，或点击选择", Qt.ElideMiddle, int(inner.width()))
        painter.drawText(inner.adjusted(0, 30, 0, 0), Qt.AlignTop | Qt.AlignLeft, text)
        if self.name:
            painter.setFont(style.number_font(28))
            painter.drawText(inner, Qt.AlignBottom | Qt.AlignLeft, f"{self.count:,} 单")


class PastePage(JobPage, QWidget):
    record_added = Signal()

    def __init__(self, settings, save_settings, sounds, data_manager):
        super().__init__()
        self.settings, self.save_settings = settings, save_settings
        self.sounds, self.data = sounds, data_manager
        self.files = {}  # role -> path
        self.plan = None
        self.output = None
        self.started = 0.0
        self._build()
        self.reset()

    # ---- layout -------------------------------------------------------
    def _build(self):
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        left = zone_frame("paste")
        box = QVBoxLayout(left)
        box.setContentsMargins(26, 20, 26, 26)
        box.setSpacing(16)
        head = QHBoxLayout()
        head.addWidget(label("文件粘贴", 22, True), 1)
        self.clear_button = button("换文件", "pill", self.reset)
        head.addWidget(self.clear_button)
        box.addLayout(head)
        self.slots = {}
        for role in (TEMPLATE, ORDERS):
            slot = self.slots[role] = Slot(role)
            slot.clicked.connect(lambda _checked=False: self.choose_files())
            box.addWidget(slot, 3)
        box.addStretch(1)
        self.folder_field = OutputField("paste_output_dir", self.settings, self.save_settings)
        box.addWidget(self.folder_field)
        line.addWidget(left, 34)

        right = QWidget()
        right.setObjectName("paper")
        box = QVBoxLayout(right)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_waiting())
        self.stack.addWidget(self._build_result())
        box.addWidget(self.stack, 1)
        box.addWidget(rule())
        foot = QHBoxLayout()
        foot.setContentsMargins(26, 14, 26, 14)
        foot.setSpacing(12)
        self.note = label("", wrap=True)
        self.open_button = button("打开文件夹", "pill", self.open_output)
        self.go = button("", "go", self.on_go)
        foot.addWidget(self.note, 1)
        foot.addWidget(self.open_button)
        foot.addWidget(self.go)
        box.addLayout(foot)
        line.addWidget(right, 66)

    def _build_waiting(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(40, 20, 40, 20)
        box.setSpacing(0)
        box.addStretch()
        self.cat = Cat(140, "sleep")
        box.addWidget(self.cat, 0, Qt.AlignHCenter)
        box.addWidget(rule())
        box.addSpacing(14)
        self.message = label("", 15, wrap=True)
        self.message.setAlignment(Qt.AlignHCenter)
        box.addWidget(self.message)
        box.addStretch()
        return page

    def _build_result(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(26, 18, 26, 12)
        box.setSpacing(14)
        numbers = QHBoxLayout()
        numbers.setSpacing(50)
        self.numbers = []
        for caption, role in (("已配好货架", "good"), ("需要处理", "bad")):
            column = QVBoxLayout()
            column.setSpacing(0)
            number = label("0", role=role)
            number.setFont(style.number_font(84, True))
            number.setFixedHeight(84)
            self.numbers.append(number)
            column.addWidget(number)
            column.addWidget(label(caption, bold=True))
            numbers.addLayout(column)
        numbers.addStretch()
        box.addLayout(numbers)
        self.table = QTableWidget(0, 3)
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        box.addWidget(self.table, 1)
        return page

    # ---- state --------------------------------------------------------
    @property
    def stop_on_problem(self):
        return bool(self.settings.get("paste_stop_on_problem", False))

    def reset(self):
        if self.busy:
            return
        self.files, self.plan, self.output = {}, None, None
        for slot in self.slots.values():
            slot.set_file("", 0)
        self._wait_for_files()

    def _wait_for_files(self, problem=""):
        self.plan = None
        self.stack.setCurrentIndex(0)
        missing = [ROLE_NAMES[role] for role in self.slots if role not in self.files]
        self.cat.set_mood("side" if problem else "sleep")
        self.message.setText(problem or ("把两份 Excel 一起拖进来" if len(missing) == 2 else f"还差{missing[0]}" if missing else ""))
        self.note.setText("")
        self._set_buttons("选择 Excel")

    def _set_buttons(self, text, enabled=True):
        self.go.setText(text)
        self.go.setEnabled(enabled)
        self.clear_button.setVisible(bool(self.files))
        self.clear_button.setEnabled(not self.busy)
        self.folder_field.setEnabled(not self.busy)
        self.open_button.setVisible(self.output is not None)

    def refresh(self):
        """Update the footer after the problem-order setting changed."""
        if self.plan and not self.busy and not self.output:
            self._show_plan()

    def _show_plan(self):
        plan = self.plan
        self.stack.setCurrentIndex(1)
        self.numbers[0].setText(f"{len(plan.good):,}")
        self.numbers[1].setText(f"{len(plan.problems):,}")
        self.table.setRowCount(len(plan.problems))
        for row, (number, reference, reason) in enumerate(plan.problems):
            for column, text in enumerate((reference or "没有单号", reason, f"模板第 {number} 行")):
                self.table.setItem(row, column, QTableWidgetItem(text))
        blocked = bool(plan.problems) and self.stop_on_problem
        notes = []
        if plan.problems:
            notes.append("修正 Excel 后重新放入" if blocked else f"另外 {len(plan.problems)} 单会单独存一份")
        if plan.extra_orders:
            notes.append(f"一件代发表里还有 {plan.extra_orders} 单不在模板里")
        self.note.setText("\n".join(notes))
        if blocked:
            self._set_buttons(f"先修正 {len(plan.problems)} 单", False)
        else:
            self._set_buttons(f"生成 {len(plan.good):,} 单", bool(plan.good))

    # ---- actions ------------------------------------------------------
    def on_go(self):
        if self.busy:
            return
        if self.output:
            self.reset()
            self.choose_files()
        elif self.plan:
            self.start_generate()
        else:
            self.choose_files()

    def choose_files(self):
        if self.busy:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择黑猫模板和一件代发表", "", "Excel (*.xlsx *.xlsm)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        if self.busy or not paths:
            return
        if self.output:
            self.reset()
        self.message.setText("正在读取")
        self.stack.setCurrentIndex(0)
        known = dict(self.files)

        def work():
            found = {}
            for path in paths:
                role, count = identify(path)
                if role in found:
                    raise FillError(f"放入了两份{ROLE_NAMES[role]}，只需要一份")
                found[role] = (str(path), count)
            files = known | {role: path for role, (path, _count) in found.items()}
            # Show recognised files even when the two tables do not match.
            try:
                plan = make_plan(files[TEMPLATE], files[ORDERS]) if len(files) == 2 else None
            except FillError as error:
                return found, None, str(error)
            return found, plan, ""

        self._run(work, self._on_read)

    def _run(self, work, on_success):
        self.run_job(work, on_success, self._on_failed)
        self._set_buttons("请稍等", False)

    def _on_read(self, value):
        found, self.plan, problem = value
        for role, (path, count) in found.items():
            self.files[role] = path
            self.slots[role].set_file(Path(path).name, count)
        if self.plan:
            self._show_plan()
        else:
            self._wait_for_files(problem)
        self.sounds.play("hold" if problem or (self.plan and self.plan.problems) else "file")

    def _on_failed(self, message):
        self._wait_for_files(message)
        self.sounds.play("hold")

    def start_generate(self):
        try:
            folder = self.folder_field.folder()
        except OSError:
            self.note.setText("输出文件夹用不了，请换一个位置")
            return self.sounds.play("hold")
        self.started = time.time()
        plan = self.plan
        self._run(lambda: generate(plan, folder), self._on_generated)

    def _on_generated(self, result):
        plan = self.plan
        self.output = result["output"]
        self.data.add_record({
            "type": "文件粘贴", "source": f"{plan.template}|{plan.orders}", "output": str(self.output.parent),
            "total": plan.total, "success": len(plan.good), "failed": len(plan.problems),
            "elapsed": time.time() - self.started,
            "note": f"{len(plan.problems)} 单需要处理" if plan.problems else "补货架",
        })
        saved = f"已生成 {self.output.name}"
        if result["problem_output"]:
            saved += f"\n问题订单 {result['problem_output'].name}"
        self.note.setText(saved)
        self._set_buttons("选下一批")
        self.sounds.play("done")
        self.record_added.emit()
        if self.settings.get("open_output", True):
            self.open_output()

    def open_output(self):
        if self.output:
            reveal([self.output])
