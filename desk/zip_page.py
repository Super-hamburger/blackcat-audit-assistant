"""Label compression page. Processing itself is the unchanged 5.0.5 module."""
import os
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QAbstractSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
                               QScrollArea, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from core.task_manager import TaskManager
from desk import style
from desk.output import OutputField, reveal
from desk.widgets import (Cat, Elided, FolderGrid, Track, button, label, rule, zone_frame)
from modules.label_compress.pdf_engine import PdfEngine

TITLES = {"empty": "放入面单 PDF", "ready": "可以开始", "run": "正在处理", "stopping": "正在停止",
          "stopped": "已停止", "failed": "已停止，需要检查", "done": "全部完成"}
ACTIONS = {"empty": "选择 PDF", "ready": "开始处理", "run": "停止", "stopping": "正在停止",
           "stopped": "重新处理", "failed": "重新处理", "done": "选下一批"}


def remaining_text(data):
    left = max(int(data.get("total", 0)) - int(data.get("current", 0)), 0)
    speed = float(data.get("speed", 0))
    if not left:
        return "正在收尾"
    if speed <= 0:
        return ""
    seconds = max(1, round(left / speed))
    return f"剩余约 {seconds} 秒" if seconds < 90 else f"剩余约 {round(seconds / 60)} 分钟"


class ZipPage(QWidget):
    record_added = Signal()
    task_ended = Signal()

    def __init__(self, settings, save_settings, sounds, data_manager, logger):
        super().__init__()
        self.settings, self.save_settings = settings, save_settings
        self.sounds, self.data, self.logger = sounds, data_manager, logger
        self.files = []  # [(path, pages)]
        self.state = "empty"
        self.output_dir = ""
        self.task = TaskManager()
        self.task.stats.connect(self.on_stats)
        self.task.log.connect(self.add_log)
        self.task.done.connect(self.on_done)
        self.task.error.connect(self.on_error)
        self._build()
        self._set_state("empty")

    # ---- layout -------------------------------------------------------
    def _build(self):
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        hero = zone_frame("zip")
        box = QVBoxLayout(hero)
        box.setContentsMargins(26, 20, 26, 22)
        box.setSpacing(10)
        self.title = label("", 22, True)
        box.addWidget(self.title)
        line = QHBoxLayout()
        line.setSpacing(12)
        self.number = QLabel("0")
        self.pages = label("")
        self.pages.setFont(style.number_font(22))
        self.pages.setContentsMargins(0, 0, 0, 8)
        self.open_button = button("打开文件夹", "pill", self.open_output)
        self.go = button("", "go", self.on_go)
        line.addWidget(self.number)
        line.addWidget(self.pages, 1)
        for widget in (self.open_button, self.go):
            line.addWidget(widget)
        box.addLayout(line)
        self.track = Track()
        box.addWidget(self.track)
        page.addWidget(hero)

        body = QHBoxLayout()
        body.setSpacing(0)
        body.addWidget(self._build_result(), 1)
        body.addWidget(rule(vertical=True))
        body.addWidget(self._build_side())
        page.addLayout(body, 1)
        self.resize_number()

    def _build_result(self):
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(26, 18, 18, 18)
        box.setSpacing(12)
        head = QHBoxLayout()
        self.plan = label("", 15, True)
        self.log_button = button("日志", "pill")
        self.log_button.setCheckable(True)
        self.log_button.toggled.connect(lambda _on: self._show_result())
        head.addWidget(self.plan, 1)
        head.addWidget(self.log_button)
        box.addLayout(head)
        self.notice = QFrame()
        self.notice.setObjectName("notice")
        self.notice_text = label("", wrap=True)
        notice_box = QHBoxLayout(self.notice)
        notice_box.setContentsMargins(18, 12, 14, 12)
        notice_box.addWidget(self.notice_text, 1)
        box.addWidget(self.notice)

        self.stack = QStackedWidget()
        empty = QWidget()
        empty_box = QVBoxLayout(empty)
        empty_box.setSpacing(0)
        empty_box.addStretch()
        cat_row = QHBoxLayout()
        cat_row.addStretch()
        cat_row.addWidget(Cat(140, "sleep"))
        cat_row.addStretch()
        empty_box.addLayout(cat_row)
        hint = label("把 PDF 拖到这里，可以一次放多个", 15)
        hint_row = QHBoxLayout()
        hint_row.addStretch()
        hint_row.addWidget(hint)
        hint_row.addStretch()
        empty_box.addWidget(rule())
        empty_box.addSpacing(14)
        empty_box.addLayout(hint_row)
        empty_box.addStretch()
        self.grid = FolderGrid()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        holder_box = QVBoxLayout(holder)
        holder_box.setContentsMargins(0, 0, 8, 0)
        holder_box.addWidget(self.grid)
        holder_box.addStretch()
        scroll.setWidget(holder)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        for widget in (empty, scroll, self.log_view):
            self.stack.addWidget(widget)
        box.addWidget(self.stack, 1)
        return panel

    def _build_side(self):
        side = QWidget()
        side.setFixedWidth(290)
        box = QVBoxLayout(side)
        box.setContentsMargins(24, 18, 24, 18)
        box.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(label("面单 PDF", 15, True), 1)
        self.add_button = button("添加", "pill", self.choose_files)
        head.addWidget(self.add_button)
        box.addLayout(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        self.file_box = QVBoxLayout(holder)
        self.file_box.setContentsMargins(0, 0, 0, 0)
        self.file_box.setSpacing(2)
        scroll.setWidget(holder)
        box.addWidget(scroll, 1)
        box.addWidget(label("每个文件夹最多", bold=True))
        self.batch = QSpinBox()
        self.batch.setRange(1, 9999)
        self.batch.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.batch.setValue(int(self.settings.get("batch_size", 90) or 90))
        self.batch.valueChanged.connect(self.on_batch_changed)
        box.addWidget(self.batch)
        box.addSpacing(6)
        self.output = OutputField("zip_output_dir", self.settings, self.save_settings)
        box.addWidget(self.output)
        return side

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_number()

    def resize_number(self):
        px = max(64, min(120, self.width() // 10))
        self.number.setFont(style.number_font(px, True))
        self.number.setFixedHeight(round(px * .92))

    # ---- state --------------------------------------------------------
    @property
    def total(self):
        return sum(pages for _path, pages in self.files)

    @property
    def busy(self):
        return self.state in ("run", "stopping")

    def _set_state(self, state, notice=""):
        self.state = state
        self.title.setText(TITLES[state])
        self.go.setText(ACTIONS[state])
        self.go.setEnabled(state != "stopping")
        for widget in (self.add_button, self.batch, self.output):
            widget.setEnabled(not self.busy)
        self.open_button.setVisible(bool(self.output_dir) and state in ("done", "failed", "stopped"))
        self.notice.setVisible(bool(notice))
        self.notice_text.setText(notice)
        self._show_files()
        self._show_result()

    def _show_result(self):
        self.stack.setCurrentIndex(2 if self.log_button.isChecked() else 1 if self.files else 0)
        self.plan.setText(f"分成 {self.grid.count()} 个文件夹" if self.files else "")

    def _show_files(self):
        while self.file_box.count():
            item = self.file_box.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        for index, (path, pages) in enumerate(self.files):
            row = QWidget()
            box = QHBoxLayout(row)
            box.setContentsMargins(0, 0, 0, 0)
            name = Elided(Path(path).name)
            name.setToolTip(path)
            box.addWidget(name, 1)
            box.addWidget(label(f"{pages:,} 页", role="mute"))
            remove = button("×", "x", lambda i=index: self.remove_file(i))
            remove.setAccessibleName(f"移除 {Path(path).name}")
            remove.setToolTip("移除")
            remove.setEnabled(not self.busy)
            box.addWidget(remove)
            self.file_box.addWidget(row)
        self.file_box.addStretch()

    def _show_progress(self, saved, extra=""):
        self.number.setText(f"{saved:,}")
        self.pages.setText(f"/ {self.total:,} 页" + (f"　{extra}" if extra else ""))
        self.track.set_ratio(saved / self.total if self.total else 0)

    def _reset_plan(self, notice=""):
        self.output_dir = ""
        self.grid.set_plan(self.total, self.batch.value())
        self._show_progress(0)
        self._set_state("ready" if self.files else "empty", notice)

    # ---- user actions -------------------------------------------------
    def on_go(self):
        if self.state == "run":
            self.task.cancel()
            self._set_state("stopping")
        elif self.state in ("empty", "done"):
            self.choose_files()
        elif not self.busy:
            self.start()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择一个或多个面单 PDF", "", "PDF (*.pdf)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        if self.busy or not paths:
            return
        if self.state == "done":
            self.files = []
        known = {os.path.normcase(os.path.abspath(path)) for path, _pages in self.files}
        problems, added = [], 0
        for path in paths:
            key = os.path.normcase(os.path.abspath(path))
            name = Path(path).name
            if key in known:
                problems.append(f"{name} 已经在列表里")
                continue
            if Path(path).suffix.lower() != ".pdf":
                problems.append(f"{name} 不是 PDF")
                continue
            try:
                pages = PdfEngine(path).get_page_count()
            except Exception:
                problems.append(f"{name} 打不开，文件可能已损坏")
                continue
            if not pages:
                problems.append(f"{name} 没有页面")
                continue
            self.files.append((str(path), pages))
            known.add(key)
            added += 1
        self._reset_plan("\n".join(problems))
        self.sounds.play("file" if added else "hold")

    def remove_file(self, index):
        if not self.busy and 0 <= index < len(self.files):
            del self.files[index]
            self._reset_plan()

    def on_batch_changed(self, value):
        self.settings["batch_size"] = value
        self.save_settings()
        if self.files:
            self._reset_plan()

    def open_output(self):
        """Show the results: the ZIPs, else the folders of PDFs, else the run folder."""
        run = Path(self.output_dir)
        if not self.output_dir or not run.exists():
            return
        finished = self.state == "done" and (sorted(run.glob("zip/*.zip")) or sorted(run.glob("batch_*")))
        if not (finished and reveal(finished)):
            os.startfile(run)

    def start(self):
        missing = [Path(path).name for path, _pages in self.files if not Path(path).exists()]
        if missing:
            self.sounds.play("hold")
            return self._set_state(self.state, "这些文件已经不在原来的位置：\n" + "\n".join(missing))
        try:
            output = str(self.output.folder())
        except OSError:
            self.sounds.play("hold")
            return self._set_state(self.state, "输出文件夹用不了，请换一个位置")
        self._reset_plan()
        self.log_view.clear()
        config = {
            "pdf": [path for path, _pages in self.files],
            "output": output,
            "batch_size": self.batch.value(),
            "auto_zip": bool(self.settings.get("auto_zip", True)),
            "open_output": False,  # this page opens the folder itself, with the files selected
        }
        if self.task.start(config):
            self._set_state("run")

    # ---- task events --------------------------------------------------
    def on_stats(self, data):
        saved = int(data.get("success", 0))
        self.grid.set_saved(saved)
        self._show_progress(saved, remaining_text(data))

    def add_log(self, level, message):
        self.log_view.appendPlainText(f"{'' if level in ('INFO', 'SUCCESS') else '【' + level + '】'}{message}")
        if self.settings.get("save_logs", True):
            self.logger.write(level, message)

    def on_done(self, result):
        self.output_dir = result.get("output_dir", "")
        saved = int(result.get("saved_count", 0))
        if result.get("cancelled"):
            self._show_progress(saved)
            self._set_state("stopped")
        elif result.get("success"):
            self._record(result, "面单压缩", "PDF处理")
            self.grid.set_finished("ZIP 好了" if self.settings.get("auto_zip", True) else "好了")
            self._show_progress(saved, f"用时 {float(result.get('elapsed', 0)):.0f} 秒")
            self._set_state("done")
            self.sounds.play("done")
            if self.settings.get("open_output", True):
                self.open_output()
        else:
            duplicate = result.get("duplicate_info")
            self._record(result, "面单压缩失败", "重复单号" if duplicate else "识别待检查")
            self._show_progress(saved)
            if duplicate:
                notice = (f"单号 {duplicate['number']} 重复了\n首次出现：{duplicate['first_location']}\n"
                          f"重复出现：{duplicate['current_location']}\n没有生成 ZIP，请检查 PDF 后重新处理。")
            else:
                rows = result.get("recognition_rows") or [{}]
                notice = (f"{rows[-1].get('location', '有一页')} 认不出单号\n"
                          "这一页已经存到输出目录的 unrecognized_pages 文件夹。没有生成 ZIP，请检查后重新处理。")
            self._set_state("failed", notice)
            self.sounds.play("hold")
        self.task_ended.emit()

    def on_error(self, message):
        self.add_log("ERROR", message)
        self._set_state("failed", f"处理时出错：{message}")
        self.sounds.play("hold")
        self.task_ended.emit()

    def _record(self, result, kind, note):
        self.data.add_record({
            "type": kind,
            "source": "|".join(path for path, _pages in self.files),
            "output": result.get("output_dir", ""),
            "total": result.get("page_count", 0),
            "success": result.get("saved_count", 0),
            "failed": len(result.get("failed", [])),
            "elapsed": result.get("elapsed", 0),
            "note": note,
        })
        self.record_added.emit()
