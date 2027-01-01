import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from core.utils.path_manager import PathManager
from desk.updates import DeskInstaller
from desk.window import DeskWindow
from tests.desk_window import dispose

NEWER = {"has_update": True, "latest_version": "6.1.0", "remote_error": "", "download_url": "x", "package_sha256": "y"}


class UpdateFlowTest(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        base = patch.object(PathManager, "writable_base_dir", staticmethod(lambda: Path(folder.name)))
        base.start()
        self.addCleanup(base.stop)
        self.window = DeskWindow()
        self.addCleanup(dispose, self.window)
        self.updater = self.window.updater
        self.launched = []
        self.updater.installer.launch_update_script = self.launched.append

    def wait(self):
        end = time.time() + 10
        while self.updater.busy and time.time() < end:
            self.app.processEvents()

    def check(self, result):
        self.updater.manager.check_update = lambda: result
        self.window.options._on_update()
        self.wait()
        return self.updater.state

    def test_latest_and_offline(self):
        self.assertEqual("latest", self.check({"has_update": False, "remote_error": ""}))
        self.assertEqual("failed", self.check({"has_update": False, "remote_error": "timeout"}))
        self.assertTrue(self.window.update_hint.isHidden())

    def test_download_then_restart(self):
        self.window.show()
        self.assertEqual("available", self.check(NEWER))
        self.assertEqual("新版本 6.1.0", self.window.update_hint.text())
        self.assertFalse(self.window.update_hint.isHidden())

        def prepare(info, progress):
            progress({"message": "正在下载更新包...", "downloaded_bytes": 1, "total_bytes": 4})
            return {"ok": True, "script_path": "apply.bat"}

        self.updater.installer.prepare_update = prepare
        self.window.options._on_update()
        self.wait()
        self.assertEqual("ready", self.updater.state)
        self.assertEqual([], self.launched)
        self.window.options._on_update()
        self.assertEqual((["apply.bat"], False), (self.launched, self.window.isVisible()))

    def test_failed_download_can_be_tried_again(self):
        self.check(NEWER)
        self.updater.installer.prepare_update = lambda info, progress: {"ok": False, "message": "安装包 SHA256 校验失败"}
        self.window.options._on_update()
        self.wait()
        self.assertEqual(("available", "安装包 SHA256 校验失败"), (self.updater.state, self.updater.text))

    def test_running_compression_is_not_cut_off(self):
        self.window.show()
        self.updater.script, self.updater.state = "apply.bat", "ready"
        self.window.zip.state = "run"
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            self.window.options._on_update()
        self.assertEqual(([], True, False), (self.launched, self.window.isVisible(), self.window.update_on_close))
        self.window.zip.state = "empty"
        self.window.close()
        self.assertEqual([], self.launched)

    def test_no_automatic_check_when_switched_off(self):
        self.window.settings["auto_update_check"] = False
        self.updater._check_by_itself()
        self.assertEqual("idle", self.updater.state)


@unittest.skipUnless(os.name == "nt", "Windows only")
class UpdateScriptTest(unittest.TestCase):
    def test_replaces_the_program_but_keeps_the_users_folders(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            new, old = Path(root) / "新 版", Path(root) / "安装 位置"
            harmless = Path(os.environ["SystemRoot"]) / "System32" / "rundll32.exe"  # does nothing without arguments
            for folder, text in ((new, "new"), (old, "old")):
                (folder / "_internal" / "data").mkdir(parents=True)
                shutil.copy(harmless, folder / "BlackCatAuditAssistant.exe")
                (folder / "_internal" / "data" / "changelog.json").write_text(text)
            (old / "_internal" / "gone.dll").write_text("old")
            for name in ("data", "logs", "output"):
                (old / name).mkdir()
                (old / name / "mine.txt").write_text("keep")
            script = DeskInstaller().write_update_script(Path(root), new, old, old / "BlackCatAuditAssistant.exe", 999999)
            self.assertEqual(0, subprocess.run(["cmd", "/c", str(script)], capture_output=True, timeout=60).returncode)
            self.assertEqual("new", (old / "_internal" / "data" / "changelog.json").read_text())
            self.assertFalse((old / "_internal" / "gone.dll").exists())
            self.assertEqual(3, sum((old / name / "mine.txt").exists() for name in ("data", "logs", "output")))


if __name__ == "__main__":
    unittest.main()
