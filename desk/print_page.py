"""Label printing page: one row per customer, labels in shelf order."""
import os
import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QFileDialog, QHBoxLayout, QScrollArea, QStackedWidget, QVBoxLayout,
                               QWidget)

from desk import style
from desk.job import JobPage
from desk.position_view import PositionView
from desk.widgets import Cat, Elided, button, label, rule, zone_frame
from modules.label_sort.sorter import KINDS, read_labels, write_group


class GroupRow(QWidget):
    generate = Signal(str)

    def __init__(self, customer, labels, split, positions):
        super().__init__()
        self.positions = positions  # the editor's dict, so changes are seen at once
        self.customer, self.labels, self.files, self.recorded = customer, labels, [], False
        counts = [(kind, sum(item.kind == kind for item in labels)) for kind in KINDS]
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 12, 8, 12)
        box.setSpacing(14)
        text = QVBoxLayout()
        text.setSpacing(2)
        number = label(customer)
        number.setFont(style.number_font(30, True))
        text.addWidget(number)
        text.addWidget(label("，".join(f"{kind} {count} 张" for kind, count in counts if count)))
        first, last = labels[0].shelf, labels[-1].shelf
        text.addWidget(label(f"货架 {first}" + (f" 到 {last}" if last != first else ""), role="mute"))
        box.addLayout(text, 1)
        self.choices = QButtonGroup(self)
        self.both_kinds = all(count for _kind, count in counts)
        for index, name in enumerate(("一起", "分开")):
            choice = button(name)
            choice.setCheckable(True)
            choice.setChecked(index == int(split))
            choice.setVisible(self.both_kinds)
            choice.setAccessibleName(f"{customer} {name}打印")
            self.choices.addButton(choice, index)
            box.addWidget(choice)
        self.action = button("", "pill", self.on_action)
        self.action.setFixedWidth(118)
        box.addSpacing(6)
        box.addWidget(self.action)
        self.show_state()

    @property
    def split(self):
        return self.both_kinds and self.choices.checkedId() == 1

    @property
    def recipe(self):
        """Everything that decides what the files look like."""
        kinds = {item.kind for item in self.labels}
        return self.split, {kind: self.positions[kind] for kind in kinds}

    @property
    def done(self):
        """True when the files on disk match the current choices."""
        return bool(self.files) and self.files_recipe == self.recipe

    def set_files(self, files, recipe):
        self.files, self.files_recipe = files, recipe
        self.show_state()

    def show_state(self):
        self.action.setText("打开" if self.done else "生成并打开")

    def on_action(self):
        self.open() if self.done else self.generate.emit(self.customer)

    def open(self):
        for path in self.files:
            if path.exists():
                os.startfile(path)


class PrintPage(JobPage, QWidget):
    record_added = Signal()

    def __init__(self, settings, save_settings, sounds, data_manager):
        super().__init__()
        self.settings, self.save_settings = settings, save_settings
        self.sounds, self.data = sounds, data_manager
        self.batch, self.folder, self.rows = None, None, {}
        self._build()
        self.reset()

    # ---- layout -------------------------------------------------------
    def _build(self):
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        left = zone_frame("print")
        box = QVBoxLayout(left)
        box.setContentsMargins(26, 20, 26, 26)
        box.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(label("面单打印", 22, True), 1)
        self.clear_button = button("换文件", "pill", self.reset)
        head.addWidget(self.clear_button)
        box.addLayout(head)
        box.addSpacing(14)
        self.number = label("0")
        self.number.setFont(style.number_font(96, True))
        self.number.setFixedHeight(92)
        box.addWidget(self.number)
        box.addWidget(label("张单件面单", 15, True))
        self.skipped = label("", wrap=True)
        box.addWidget(self.skipped)
        box.addSpacing(18)
        self.file_box = QVBoxLayout()
        self.file_box.setSpacing(6)
        box.addLayout(self.file_box)
        box.addStretch()
        self.position_button = button("调整位置", "pill", self.show_position)
        box.addWidget(self.position_button, 0, Qt.AlignLeft)
        line.addWidget(left, 30)

        right = QWidget()
        right.setObjectName("paper")
        box = QVBoxLayout(right)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.stack = QStackedWidget()
        waiting = QWidget()
        wait_box = QVBoxLayout(waiting)
        wait_box.setContentsMargins(40, 20, 40, 20)
        wait_box.setSpacing(0)
        wait_box.addStretch()
        self.cat = Cat(140, "sleep")
        wait_box.addWidget(self.cat, 0, Qt.AlignHCenter)
        wait_box.addWidget(rule())
        wait_box.addSpacing(14)
        self.message = label("", 15, wrap=True)
        self.message.setAlignment(Qt.AlignHCenter)
        wait_box.addWidget(self.message)
        wait_box.addStretch()
        self.stack.addWidget(waiting)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        self.row_box = QVBoxLayout(holder)
        self.row_box.setContentsMargins(26, 10, 18, 10)
        self.row_box.setSpacing(0)
        scroll.setWidget(holder)
        self.stack.addWidget(scroll)
        self.position = PositionView(self.settings, self.save_settings)
        self.stack.addWidget(self.position)
        box.addWidget(self.stack, 1)
        box.addWidget(rule())
        foot = QHBoxLayout()
        foot.setContentsMargins(26, 14, 26, 14)
        foot.setSpacing(12)
        self.note = label("", wrap=True)
        keep_space = self.note.sizePolicy()
        keep_space.setRetainSizeWhenHidden(True)
        self.note.setSizePolicy(keep_space)
        self.open_button = button("打开文件夹", "pill", self.open_folder)
        self.go = button("", "go", self.on_go)
        foot.addWidget(self.note, 1)
        foot.addWidget(self.open_button)
        foot.addWidget(self.go)
        box.addLayout(foot)
        line.addWidget(right, 70)

    @staticmethod
    def _clear(box):
        while box.count():
            widget = box.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    # ---- state --------------------------------------------------------
    def reset(self):
        if self.busy:
            return
        self.batch, self.folder, self.rows = None, None, {}
        self._show_waiting("把黑猫的面单 PDF 拖进来，可以一次放多份")

    def _show_waiting(self, text, problem=False):
        self._clear(self.row_box)
        self._clear(self.file_box)
        self.number.setText("0")
        self.skipped.setText("")
        self.cat.set_mood("side" if problem else "sleep")
        self.message.setText(text)
        self.note.setText("")
        self.stack.setCurrentIndex(0)
        self._refresh()

    def _show_batch(self):
        batch = self.batch
        self._clear(self.row_box)
        self._clear(self.file_box)
        self.number.setText(f"{batch.count:,}")
        self.skipped.setText(f"跳过 {batch.skipped} 张多件的" if batch.skipped else "")
        for path, pages in batch.files:
            row = QWidget()
            box = QHBoxLayout(row)
            box.setContentsMargins(0, 0, 0, 0)
            name = Elided(Path(path).name)
            name.setToolTip(path)
            box.addWidget(name, 1)
            box.addWidget(label(f"{pages} 页"))
            self.file_box.addWidget(row)
        self.rows = {}
        choices = self.settings.get("print_split", {})
        for customer, labels in batch.groups.items():
            if self.rows:
                self.row_box.addWidget(rule())
            row = self.rows[customer] = GroupRow(customer, labels, bool(choices.get(customer, False)), self.position.positions)
            row.generate.connect(lambda name: self.start([name], open_files=True))
            row.choices.idClicked.connect(lambda _id, name=customer: self.on_choice(name))
            self.row_box.addWidget(row)
        self.row_box.addStretch()
        self.note.setText("\n".join(batch.warnings))
        self.stack.setCurrentIndex(1)
        self._refresh()

    @property
    def adjusting(self):
        return self.stack.currentWidget() is self.position

    def show_position(self):
        self.stack.setCurrentWidget(self.position)
        self._refresh()

    def _refresh(self):
        self.position_button.setEnabled(not self.busy and not self.adjusting)
        self.note.setVisible(not self.adjusting)
        if self.adjusting:
            self.go.setText("完成")
            self.go.setEnabled(True)
            self.clear_button.hide()
            self.open_button.hide()
            return
        waiting = [name for name, row in self.rows.items() if not row.done]
        self.go.setText("请稍等" if self.busy else "选择 PDF" if not self.rows else
                        "选下一批" if not waiting else "全部生成" if len(waiting) == len(self.rows) else f"生成剩下 {len(waiting)} 组")
        self.go.setEnabled(not self.busy)
        self.clear_button.setVisible(bool(self.rows))
        self.clear_button.setEnabled(not self.busy)
        self.open_button.setVisible(any(row.files for row in self.rows.values()))
        for row in self.rows.values():
            row.setEnabled(not self.busy)
            row.show_state()

    # ---- actions ------------------------------------------------------
    def on_go(self):
        if self.busy:
            return
        if self.adjusting:
            self.stack.setCurrentIndex(1 if self.rows else 0)
            return self._refresh()
        waiting = [name for name, row in self.rows.items() if not row.done]
        self.start(waiting) if waiting else self.choose_files()

    def on_choice(self, customer):
        self.settings.setdefault("print_split", {})[customer] = self.rows[customer].split
        self.save_settings()
        self._refresh()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择黑猫面单 PDF", "", "PDF (*.pdf)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        if self.busy or not paths:
            return
        # Files already generated belong to the previous batch, so start over.
        keep = self.batch and not any(row.files for row in self.rows.values())
        paths = ([path for path, _pages in self.batch.files] if keep else []) + list(paths)
        self.run_job(lambda: read_labels(paths), self._on_read, self._on_read_failed)
        self._refresh()

    def _on_read(self, batch):
        self.batch, self.folder = batch, None
        if not batch.groups:
            self.reset()
            self._show_waiting("这些面单上都没有货架标记\n请用“文件粘贴”补好货架的表上传黑猫，再下载面单", True)
            return self.sounds.play("hold")
        self._show_batch()
        self.sounds.play("hold" if batch.warnings else "file")

    def _on_read_failed(self, message):
        self.reset()
        self._show_waiting(message, True)
        self.sounds.play("hold")

    def start(self, customers, open_files=False):
        if self.busy or not customers:
            return
        if self.folder is None:
            first = Path(self.batch.files[0][0]).parent
            self.folder = first / f"面单打印_{time.strftime('%Y%m%d_%H%M%S')}"
        batch, folder = self.batch, self.folder
        plans = [(name, self.rows[name].recipe, list(self.rows[name].files)) for name in customers]
        started, finished = time.time(), {}

        def work():
            for name, recipe, old in plans:
                finished[name] = write_group(batch, name, recipe[0], folder, old, recipe[1]), recipe

        def end(problem=""):
            for name, (files, recipe) in finished.items():
                self._on_group_written(name, files, recipe, time.time() - started)
            self.note.setText(problem or "\n".join([*batch.warnings, f"已生成 {sum(len(files) for files, _recipe in finished.values())} 份 PDF，打印时选“实际大小”"]))
            self._refresh()
            self.sounds.play("hold" if problem else "done")
            if problem:
                return
            if open_files:
                self.rows[customers[0]].open()
            elif self.settings.get("open_output", True):
                self.open_folder()

        self.run_job(work, lambda _value: end(), end)
        self._refresh()

    def _on_group_written(self, customer, files, recipe, elapsed):
        row = self.rows[customer]
        row.set_files(files, recipe)
        if row.recorded:  # generated again with another choice: same labels
            return
        row.recorded = True
        self.data.add_record({
            "type": "面单打印", "source": "|".join(path for path, _pages in self.batch.files), "output": str(self.folder),
            "total": len(row.labels), "success": len(row.labels), "failed": 0, "elapsed": elapsed, "note": f"客户 {customer}",
        })
        self.record_added.emit()

    def open_folder(self):
        if self.folder and self.folder.exists():
            os.startfile(self.folder)
