"""Main window: station tabs on top, one full-size page below."""
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (QAbstractButton, QApplication, QHBoxLayout, QMainWindow, QMessageBox, QStackedWidget,
                               QVBoxLayout, QWidget)

from core.app_logger import AppLogger
from core.config_manager import ConfigManager
from core.data_manager import DataManager
from core.path_manager import PathManager
from desk import style
from desk.pages import STATIONS, HomePage, RecordsPage, SettingsPage
from desk.paste_page import PastePage
from desk.print_page import PrintPage
from desk.scan_page import ScanPage
from desk.sounds import SoundBoard
from desk.updates import Updater
from desk.widgets import Cat, Tab, button
from desk.zip_page import ZipPage

SHARED_KEYS = ("batch_size", "auto_zip", "open_output")


def load_settings(data_dir):
    """Own settings file, so 5.0.5 and this version never overwrite each other."""
    config = ConfigManager(data_dir / "settings_desk.json")
    if not config.config_path.exists():
        old_path = data_dir / "settings.json"
        old = ConfigManager(old_path).load() if old_path.exists() else {}
        config.save({key: old[key] for key in SHARED_KEYS if key in old})
    return config, config.load()


class DeskWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config, self.settings = load_settings(PathManager.data_dir())
        self.data = DataManager(PathManager.data_dir())
        self.sounds = SoundBoard(self.settings, self)
        self.close_after_task = self.update_on_close = False
        self.setWindowTitle("黑猫审单助手")
        self.setMinimumSize(800, 620)
        self.resize(1120, 760)
        self.setAcceptDrops(True)

        self.scan = ScanPage(self.sounds, PathManager.data_dir() / "scan_check_desk.json")
        self.home = HomePage(self.data, self.scan_summary)
        self.paste = PastePage(self.settings, self.save_settings, self.sounds, self.data)
        self.print = PrintPage(self.settings, self.save_settings, self.sounds, self.data)
        self.zip = ZipPage(self.settings, self.save_settings, self.sounds, self.data, AppLogger())
        self.records = RecordsPage(self.data, self.scan.checker.released_by_day)
        self.updater = Updater(self.settings, self)
        self.options = SettingsPage(self.settings, self.save_settings, self.sounds, self.updater)
        self.pages = {"home": self.home}
        for zone, _title in STATIONS:
            self.pages[zone] = {"paste": self.paste, "zip": self.zip, "print": self.print, "scan": self.scan}[zone]
        self.pages.update(records=self.records, settings=self.options)
        self._build()
        self.home.chosen.connect(self.go)
        self.zip.record_added.connect(self.refresh_records)
        self.print.record_added.connect(self.refresh_records)
        self.paste.record_added.connect(self.refresh_records)
        self.options.paste_changed.connect(self.paste.refresh)
        self.zip.task_ended.connect(self.on_task_ended)
        self.options.theme_changed.connect(self.apply_theme)
        self.options.restart_wanted.connect(self.restart_into_update)
        self.updater.changed.connect(self.show_update_hint)
        self.apply_theme(self.settings.get("desk_theme", "light"))
        self.go("home")
        QApplication.instance().installEventFilter(self)

    def _build(self):
        root = QWidget()
        box = QVBoxLayout(root)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        top = QWidget()
        top.setObjectName("top")
        top.setFixedHeight(60)
        bar = QHBoxLayout(top)
        bar.setContentsMargins(14, 12, 14, 0)
        bar.setSpacing(4)
        logo = QWidget()
        logo_box = QVBoxLayout(logo)
        logo_box.setContentsMargins(0, 0, 10, 9)
        logo_box.addWidget(Cat(39, badge=True))
        bar.addWidget(logo)
        self.tabs = {}
        for name, title, zone in [("home", "今天", None), *((z, t, z) for z, t in STATIONS),
                                  ("records", "记录", None), ("settings", "设置", None)]:
            if name == "records":
                bar.addStretch()
                self.update_hint = button("", "pill", lambda: self.go("settings"))
                self.update_hint.hide()
                bar.addWidget(self.update_hint, 0, Qt.AlignTop)
                bar.addSpacing(8)
            tab = self.tabs[name] = Tab(title, zone)
            tab.clicked.connect(lambda _checked=False, n=name: self.go(n))
            bar.addWidget(tab)
        box.addWidget(top)
        self.stack = QStackedWidget()
        for page in self.pages.values():
            self.stack.addWidget(page)
        box.addWidget(self.stack, 1)
        self.setCentralWidget(root)

    def scan_summary(self):
        check = self.scan.checker
        if not check.total:
            return "", "还没读取订单"
        return f"{len(check.waiting()):,}", "单等待核对"

    def save_settings(self):
        self.config.save(self.settings)

    def apply_theme(self, name):
        QApplication.instance().setStyleSheet(style.stylesheet(name))
        self.records.refresh()

    def go(self, name):
        self.stack.setCurrentWidget(self.pages[name])
        for key, tab in self.tabs.items():
            tab.setChecked(key == name)
        if name in ("home", "records"):
            self.pages[name].refresh()

    def refresh_records(self):
        self.home.refresh()
        self.records.refresh()

    def eventFilter(self, target, event):
        if event.type() == QEvent.MouseButtonRelease and isinstance(target, QAbstractButton) and target.objectName() != "pad":
            self.sounds.play("click")
        return super().eventFilter(target, event)

    # ---- drag and drop ------------------------------------------------
    def dragEnterEvent(self, event):
        if self._dropped(event) and self._drop_target(event, entering=True):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = self._dropped(event)
        name = self._drop_target(event)
        if paths and name:
            event.acceptProposedAction()
            self.go(name)
            self.pages[name].add_files(paths)

    @staticmethod
    def _dropped(event):
        return [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]

    def _drop_target(self, event, entering=False):
        """Station that should take the files: the tile under the mouse, or the open page."""
        page = self.stack.currentWidget()
        if page is self.home:
            if entering:
                return "home"  # the tile is only known when the files are dropped
            name = self.home.station_at(self.home.mapFrom(self, event.position().toPoint()))
        else:
            name = next(key for key, widget in self.pages.items() if widget is page)
        target = self.pages.get(name)
        return name if hasattr(target, "add_files") and not target.busy else None

    # ---- updates ------------------------------------------------------
    def show_update_hint(self):
        ready = self.updater.state == "ready"
        self.update_hint.setText("重启更新" if ready else f"新版本 {self.updater.info.get('latest_version', '')}")
        self.update_hint.setVisible(ready or self.updater.state == "available")

    def restart_into_update(self):
        self.update_on_close = True
        self.close()
        if self.isVisible() and not self.close_after_task:
            self.update_on_close = False  # the user chose to let the running task finish

    # ---- closing ------------------------------------------------------
    def closeEvent(self, event):
        for page in (self.paste, self.print, self.updater):
            if page.busy:
                page.job.wait()
        if not self.zip.busy:
            self.scan.stop()
            if self.update_on_close:
                self.updater.launch()
            QApplication.instance().removeEventFilter(self)
            return event.accept()
        event.ignore()
        answer = QMessageBox.question(self, "还在处理", "面单还没处理完，要停止并退出吗？")
        if answer != QMessageBox.Yes:
            return
        if not self.zip.busy:
            return self.close()
        self.close_after_task = True
        if self.zip.state == "run":
            self.zip.on_go()

    def on_task_ended(self):
        if self.close_after_task:
            thread = self.zip.task.thread
            thread.finished.connect(self.close)
            thread.quit()
