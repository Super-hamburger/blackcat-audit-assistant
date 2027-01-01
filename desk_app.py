"""Entry point for the new BlackCat interface."""
import ctypes
import sys
import traceback

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from core.resource_manager import ResourceManager
from core.single_instance import SingleInstanceController
from desk import style
from desk.window import DeskWindow


# Without an identity of its own, Windows files the window under Python and shows Python's icon.
# The packaged program replaces 5.0.5, so it keeps that identity and its taskbar pin.
APP_ID = "blackcat.audit.assistant" if getattr(sys, "frozen", False) else "blackcat.audit.assistant.desk"


def main():
    if "--self-test" in sys.argv:
        from desk.self_test import run
        option = "--self-test-output"
        return run(sys.argv[sys.argv.index(option) + 1] if option in sys.argv else None)
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    app = QApplication(sys.argv)
    app.setApplicationName("BlackCat Desk")
    app.setStyle("Fusion")
    app.setFont(style.text_font(14))
    app.setWindowIcon(QIcon(str(ResourceManager().icon("blackcat_desk.ico"))))
    instance = SingleInstanceController("blackcat-audit-assistant-desk")
    if instance.is_duplicate:
        return 0
    try:
        window = DeskWindow()
    except Exception as error:
        traceback.print_exc()
        QMessageBox.critical(None, "启动失败", str(error))
        return 1

    def activate():
        window.showNormal() if window.isMinimized() else window.show()
        window.raise_()
        window.activateWindow()

    instance.activation_requested.connect(activate)
    window.show()
    window.updater.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
