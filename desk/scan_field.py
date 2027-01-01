"""Input for barcode scanners: ones that send Enter, Tab, or nothing after the code."""
import time

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QLineEdit

FAST_KEY = .06  # seconds between keys; nobody types six characters this quickly
MIN_LENGTH = 6
QUIET_MS = 150  # a scanner without an end key is done after this pause
REPEAT = .6  # the same code again within this time is the scanner firing twice


class ScanField(QLineEdit):
    scanned = Signal(str)

    def __init__(self):
        super().__init__()
        # A Chinese or Japanese input method would swallow or change the code.
        self.setAttribute(Qt.WA_InputMethodEnabled, False)
        self.setInputMethodHints(Qt.ImhLatinOnly | Qt.ImhNoPredictiveText)
        self.setMaxLength(80)
        self.fast_keys, self.last_key = 0, 0.0
        self.last_code, self.last_code_at = "", 0.0
        self.quiet = QTimer(self)
        self.quiet.setSingleShot(True)
        self.quiet.setInterval(QUIET_MS)
        self.quiet.timeout.connect(self.submit)

    def event(self, event):
        # Tab normally moves the focus before keyPressEvent sees it.
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Tab and self.text():
            self.submit()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            return self.submit()
        now = event.timestamp() / 1000 if event.timestamp() else time.monotonic()
        self.fast_keys = self.fast_keys + 1 if now - self.last_key <= FAST_KEY else 1
        self.last_key = now
        super().keyPressEvent(event)
        if self.fast_keys >= MIN_LENGTH and len(self.text()) >= MIN_LENGTH:
            self.quiet.start()
        else:
            self.quiet.stop()  # slow typing by hand waits for Enter

    def submit(self):
        self.quiet.stop()
        self.fast_keys = 0
        code = self.text().strip()
        self.clear()
        now = time.monotonic()
        if not code or (code == self.last_code and now - self.last_code_at < REPEAT):
            return
        self.last_code, self.last_code_at = code, now
        self.scanned.emit(code)
