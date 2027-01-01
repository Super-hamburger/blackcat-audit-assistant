"""Check for a new version, download it, and restart into it."""
import json
from pathlib import Path
import time

from PySide6.QtCore import QObject, QTimer, Signal

from core.resource_manager import ResourceManager
from core.update_installer import UpdateInstaller
from core.update_manager import UpdateManager
from desk.job import JobPage

FIRST_CHECK_MS = 8_000
CHECK_EVERY_MS = 6 * 60 * 60 * 1000


def app_version():
    return json.loads((ResourceManager.runtime_root() / "version.json").read_text(encoding="utf-8"))["version"]


class DeskInstaller(UpdateInstaller):
    def write_update_script(self, work_dir, source_dir, install_dir, current_exe, pid):
        """Like 5.0.5, but never deletes the user's own folders.

        Records and settings live in Desktop\\\\BlackCatAuditAssistant. Someone who unpacked
        the program right there has data, logs and output next to the exe, and /MIR would
        remove them. The app is also started again when copying failed.
        """
        keep = " ".join(f'"%TARGET%\\{name}"' for name in ("data", "logs", "output"))
        script = f"""@echo off
chcp 65001 >nul
setlocal
set "SOURCE={source_dir}"
set "TARGET={install_dir}"
set "EXE={current_exe}"

if not exist "%SOURCE%\\{self.app_name}.exe" exit /b 1
if not exist "%TARGET%\\{self.app_name}.exe" exit /b 1

powershell -NoProfile -ExecutionPolicy Bypass -Command "Wait-Process -Id {int(pid)} -ErrorAction SilentlyContinue -Timeout 60"
timeout /t 2 /nobreak >nul
robocopy "%SOURCE%" "%TARGET%" /MIR /XD {keep} /R:5 /W:2 /NFL /NDL /NJH /NJS /NP >nul
set "RESULT=%ERRORLEVEL%"
start "" "%EXE%"
if %RESULT% GEQ 8 exit /b 1
exit /b 0
"""
        path = Path(work_dir) / "apply_update.bat"
        path.write_text(script, encoding="utf-8", newline="\r\n")
        return path


class Updater(JobPage, QObject):
    """state: idle, checking, latest, available, downloading, ready or failed."""
    changed = Signal()
    progressed = Signal(object)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings, self.version = settings, app_version()
        manifest = ResourceManager.runtime_root() / "updater" / "update_manifest.example.json"
        self.manager, self.installer = UpdateManager(self.version, manifest), DeskInstaller()
        self.state, self.text, self.info, self.script = "idle", "", {}, None
        self.progressed.connect(self._on_progress)
        self.timer = QTimer(self)
        self.timer.setInterval(CHECK_EVERY_MS)
        self.timer.timeout.connect(self._check_by_itself)

    def start(self):
        QTimer.singleShot(FIRST_CHECK_MS, self, self._check_by_itself)
        self.timer.start()

    def _check_by_itself(self):
        if self.settings.get("auto_update_check", True) and self.state in ("idle", "latest", "failed"):
            self.check()

    def _set(self, state, text=""):
        self.state, self.text = state, text
        self.changed.emit()

    def check(self):
        if self.busy or self.state == "ready":
            return
        self.run_job(self.manager.check_update, self._on_checked, lambda text: self._set("failed", text))
        self._set("checking", "正在检查更新")

    def _on_checked(self, result):
        if result["has_update"]:
            self.info = result
            self._set("available", f"有新版本 {result['latest_version']}")
        elif result["remote_error"]:
            self._set("failed", "连不上更新服务器，请检查网络后再试")
        else:
            self._set("latest", f"已经是最新版，{time.strftime('%H:%M')} 检查")

    def download(self):
        if self.busy or self.state != "available":
            return
        info = dict(self.info)
        self.run_job(lambda: self.installer.prepare_update(info, self.progressed.emit), self._on_prepared,
                     lambda text: self._set("available", text))
        self._set("downloading", "正在下载")

    def _on_progress(self, event):
        text = event["message"].rstrip(".")
        if event.get("downloaded_bytes") and event.get("total_bytes"):
            text += f" {event['downloaded_bytes'] * 100 // event['total_bytes']}%"
        if self.state == "downloading":
            self._set("downloading", text)

    def _on_prepared(self, result):
        if result["ok"]:
            self.script = result["script_path"]
            self._set("ready", "已下载好，重启后完成更新")
        else:
            self._set("available", result["message"])

    def launch(self):
        """Start the script that waits for this program to end and then replaces it."""
        self.installer.launch_update_script(self.script)
