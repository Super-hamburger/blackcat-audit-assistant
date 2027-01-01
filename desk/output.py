"""Where finished files go, and showing them in Explorer."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import time

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from core.path_manager import PathManager
from desk.widgets import button, label


def default_folder():
    """A folder on the desktop named after today, such as 2027-01-01."""
    return PathManager.desktop_dir() / time.strftime("%Y-%m-%d")


def reveal(paths):
    """Open the folder in Explorer with these files selected. All must be in one folder."""
    paths = [Path(path).resolve() for path in paths if Path(path).exists()]
    if not paths:
        return False
    try:
        _select_in_explorer(paths)
    except OSError:
        os.startfile(paths[0].parent)
    return True


def _select_in_explorer(paths):
    shell = ctypes.WinDLL("shell32")
    shell.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell.ILCreateFromPathW.restype = ctypes.c_void_p
    shell.ILFindLastID.argtypes = [ctypes.c_void_p]
    shell.ILFindLastID.restype = ctypes.c_void_p
    shell.ILFree.argtypes = [ctypes.c_void_p]
    shell.ILFree.restype = None
    shell.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD]
    shell.SHOpenFolderAndSelectItems.restype = ctypes.HRESULT  # a failure raises OSError
    lists = []
    try:
        for path in [paths[0].parent, *paths]:
            item = shell.ILCreateFromPathW(str(path))
            if not item:
                raise OSError(f"not available in Explorer: {path}")
            lists.append(item)
        names = (ctypes.c_void_p * len(paths))(*(shell.ILFindLastID(item) for item in lists[1:]))
        shell.SHOpenFolderAndSelectItems(lists[0], len(paths), names, 0)
    finally:
        for item in lists:
            shell.ILFree(item)


class OutputField(QWidget):
    """"输出到" with its folder. Follows today's default until the user picks a folder."""
    def __init__(self, key, settings, save_settings):
        super().__init__()
        self.key, self.settings, self.save_settings = key, settings, save_settings
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(label("输出到", bold=True), 1)
        head.addWidget(button("更改", "pill", self.choose))
        box.addLayout(head)
        self.edit = QLineEdit()
        self.edit.setAccessibleName("输出到")
        self.edit.editingFinished.connect(self._save)
        box.addWidget(self.edit)
        self._show()

    def _show(self):
        self.default = str(default_folder())
        self.edit.setText(self.settings.get(self.key) or self.default)
        self.edit.end(False)  # a long path shows its end, where the date is
        self.edit.setToolTip(f"{self.edit.text()}\n清空就会恢复默认：桌面上当天日期的文件夹")

    def showEvent(self, event):
        self._save()  # the app may have been open since yesterday
        super().showEvent(event)

    def folder(self):
        """The folder to use now, created if needed; raises OSError when that is impossible."""
        self._save()
        folder = Path(self.edit.text())
        if not folder.is_absolute():
            raise OSError("not a full path")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def set_folder(self, path):
        self.edit.setText(str(Path(path)))
        self._save()

    def choose(self):
        path = QFileDialog.getExistingDirectory(self, "选择输出文件夹", self.edit.text())
        if path:
            self.set_folder(path)

    def _save(self):
        text = self.edit.text().strip().strip('"')
        # Only a folder the user picked is stored; the default moves on with the date.
        value = "" if text in ("", self.default) else text
        if value != self.settings.get(self.key, ""):
            self.settings[self.key] = value
            self.save_settings()
        self._show()
