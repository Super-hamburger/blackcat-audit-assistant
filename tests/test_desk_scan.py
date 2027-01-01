import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from core.utils.path_manager import PathManager
from desk.scan_field import ScanField
from desk.window import DeskWindow
from modules.order_check.site import SiteError
from tests.desk_window import dispose
from tests.test_order_check import A, B, ROWS

SKU_A, SKU_B = "01jan20sample01aa", "02feb20sample02aa"


def app():
    return QApplication.instance() or QApplication([])


def press(widget, key, text="", at=0):
    event = QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier, text)
    event.setTimestamp(at)
    QApplication.sendEvent(widget, event)


def type_code(widget, code, gap=5, start=100_000):
    """Send keys the way a scanner (small gap in milliseconds) or a person does."""
    for index, char in enumerate(code):
        press(widget, Qt.Key_unknown, char, start + index * gap)


def wait(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app().processEvents()
        time.sleep(.005)


class ScanFieldTest(unittest.TestCase):
    def setUp(self):
        app()
        self.field, self.codes = ScanField(), []
        self.field.scanned.connect(self.codes.append)

    def test_scanners_that_end_with_enter_or_tab(self):
        for key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
            code = f"4000000010{int(key) % 100:02d}"
            with self.subTest(key):
                self.codes.clear()
                type_code(self.field, code)
                press(self.field, key)
                wait(.25)
                self.assertEqual([code], self.codes)

    def test_scanner_without_an_end_key(self):
        type_code(self.field, A)
        self.assertEqual([], self.codes)
        wait(.25)
        self.assertEqual([A], self.codes)

    def test_late_or_double_end_keys_do_not_scan_twice(self):
        type_code(self.field, A)
        wait(.25)
        for key in (Qt.Key_Return, Qt.Key_Tab, Qt.Key_Return):
            press(self.field, key)
        self.assertEqual([A], self.codes)

    def test_trigger_that_fires_twice_counts_once(self):
        for _ in range(2):
            type_code(self.field, SKU_A)
            press(self.field, Qt.Key_Return)
        self.assertEqual([SKU_A], self.codes)

    def test_typing_by_hand_waits_for_enter(self):
        type_code(self.field, A, gap=180)
        wait(.3)
        self.assertEqual([], self.codes)
        press(self.field, Qt.Key_Return)
        self.assertEqual([A], self.codes)


class FakeSession:
    rows, error, dates, closed = ROWS, None, [], 0

    def read_orders(self, start, end, say, stopped, **_options):
        FakeSession.dates.append((start, end))
        say("请在打开的 Edge 窗口里登录，登录后会自动继续")
        if FakeSession.error == "wait":
            while not stopped():
                time.sleep(.01)
            raise SiteError("已取消读取")
        if FakeSession.error:
            raise SiteError(FakeSession.error)
        return FakeSession.rows

    def describe(self):
        return "fake"

    def close(self):
        FakeSession.closed += 1


class ScanPageTest(unittest.TestCase):
    def setUp(self):
        app()
        FakeSession.error, FakeSession.dates, FakeSession.closed = None, [], 0
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        base = patch.object(PathManager, "writable_base_dir", staticmethod(lambda: Path(folder.name)))
        base.start()
        self.addCleanup(base.stop)
        self.window = DeskWindow()
        self.addCleanup(dispose, self.window)
        self.page = self.window.scan
        self.page.reader.session_class = FakeSession
        self.window.settings["volume"] = 0
        self.sounds = patch.object(self.window.sounds, "play").start()
        self.addCleanup(patch.stopall)
        self.window.go("scan")

    def read(self):
        self.page.on_read()
        end = time.time() + 5
        while self.page.reading and time.time() < end:
            app().processEvents()
        self.assertFalse(self.page.reading)

    def scan(self, code):
        self.sounds.reset_mock()
        self.page.field.scanned.emit(code)
        return self.page.state, [call.args[0] for call in self.sounds.call_args_list]

    def test_every_result_has_its_own_colour_and_sound(self):
        self.read()
        self.assertEqual(("sku", ["order"]), self.scan(A))
        self.assertEqual(("block", ["block"]), self.scan(SKU_B))
        self.assertIn(SKU_B, self.page.sku_caption.text())
        self.assertEqual(SKU_A, self.page.sku.text())
        self.assertEqual(("pass", ["pass"]), self.scan(SKU_A))
        self.assertEqual(("hold", ["hold"]), self.scan(A))
        self.assertEqual("1", self.page.count.text())
        self.assertEqual("拦截，这一单不止 1 件", (self.scan("400000002394"), self.page.verdict.text())[1])

    def test_reads_the_chosen_days(self):
        today = QDate.currentDate()
        self.page.dates[0].setDate(today.addDays(-1))
        self.read()
        self.assertEqual([(today.addDays(-1).toString("yyyy-MM-dd"), today.toString("yyyy-MM-dd"))], FakeSession.dates)
        self.assertIn("3 单", self.page.total.text())

    def test_failure_keeps_the_orders_already_loaded(self):
        self.read()
        FakeSession.error = "网站没有显示查询结果，请再试一次"
        self.read()
        self.assertEqual((3, FakeSession.error), (self.page.checker.total, self.page.status.text()))

    def test_cancel_and_close_while_waiting_for_sign_in(self):
        FakeSession.error = "wait"
        self.page.on_read()
        wait(.1)
        self.assertIn("登录", self.page.status.text())
        self.assertEqual("请先登录", self.page.verdict.text())
        self.page.on_read()
        wait(.2)
        self.assertEqual(("已取消读取", "先读取订单"), (self.page.status.text(), self.page.verdict.text()))
        self.page.on_read()
        self.window.close()
        self.assertEqual((1, False), (FakeSession.closed, self.page.reader.isRunning()))

    def test_scan_reaches_the_field_from_anywhere_on_the_page(self):
        self.read()
        self.window.show()
        self.page.show_waiting()
        self.assertEqual(3, self.page.table.rowCount())
        self.page.dates[0].setFocus()
        for char in A:
            self.page.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_unknown, Qt.NoModifier, char))
        press(self.page.field, Qt.Key_Return)
        self.assertEqual("sku", self.page.state)
        self.assertEqual(0, self.page.stack.currentIndex())

    def test_export_button_writes_the_list_and_selects_the_file(self):
        self.read()
        self.scan(A), self.scan(SKU_A), self.scan(B), self.scan("other")
        self.page.show_waiting()
        self.assertEqual(["SKU 不对", "没扫"], [self.page.table.item(row, 2).text() for row in range(2)])
        with tempfile.TemporaryDirectory() as folder, patch("desk.scan_page.default_folder", lambda: Path(folder)), patch("desk.scan_page.reveal") as reveal:
            self.page.on_export()
            files = list(Path(folder).iterdir())
            reveal.assert_called_once_with(files)
        self.assertIn("已导出 未放行订单_", self.page.status.text())

    def test_home_and_records_follow_the_progress(self):
        self.read()
        self.scan(A), self.scan(SKU_A)
        self.window.go("home")
        self.assertEqual("2", self.window.home.tiles["scan"].number)
        self.window.go("records")
        self.assertEqual(("扫码验单", "1", "完成"), tuple(self.window.records.table.item(0, c).text() for c in (1, 2, 3)))


if __name__ == "__main__":
    unittest.main()
