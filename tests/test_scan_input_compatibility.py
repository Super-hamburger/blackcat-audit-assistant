import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from ui.main_window import ScanInputController


class ScanInputCompatibilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.input_widget = QLineEdit()
        self.input_widget.show()
        self.input_widget.setFocus()
        self.application.processEvents()
        self.submissions = []
        self.controller = ScanInputController(
            self.input_widget,
            lambda: self.submissions.append(self.input_widget.text()),
        )

    def tearDown(self):
        self.input_widget.close()

    @patch("ui.main_window.activate_keyboard_layout")
    @patch("ui.main_window.activate_english_keyboard_layout")
    @patch("ui.main_window.current_keyboard_layout", return_value=0x04110411)
    def test_focus_out_restores_layout_captured_before_scanner_focus(
        self, current_layout, activate_english, activate_layout,
    ):
        self.input_widget.clearFocus()
        self.application.processEvents()
        self.input_widget.setFocus()
        self.application.processEvents()
        self.input_widget.clearFocus()
        self.application.processEvents()

        current_layout.assert_called_once_with()
        activate_english.assert_called_once_with()
        activate_layout.assert_called_once_with(0x04110411)

    @patch("ui.main_window.activate_keyboard_layout")
    @patch("ui.main_window.current_keyboard_layout", return_value=0)
    def test_focus_out_does_not_restore_unknown_layout(self, current_layout, activate_layout):
        self.input_widget.clearFocus()
        self.application.processEvents()
        self.input_widget.setFocus()
        self.application.processEvents()
        self.input_widget.clearFocus()
        self.application.processEvents()

        activate_layout.assert_not_called()

    def test_tab_submits_input_without_moving_focus(self):
        self.input_widget.setFocus()
        QTest.keyClicks(self.input_widget, "ORDER-100")
        QTest.keyClick(self.input_widget, Qt.Key_Tab)

        self.assertEqual(self.submissions, ["ORDER-100"])
        self.assertTrue(self.input_widget.hasFocus())

    def test_fast_input_without_terminator_submits_after_idle_delay(self):
        QTest.keyClicks(self.input_widget, "ORDER-100")
        QTest.qWait(200)

        self.assertEqual(self.submissions, ["ORDER-100"])

    def test_input_completed_within_one_second_submits_after_idle_delay(self):
        code = "ORDER-1000"
        for index, character in enumerate(code):
            QTest.keyClick(self.input_widget, character)
            if index < len(code) - 1:
                QTest.qWait(95)
        QTest.qWait(200)

        self.assertEqual(self.submissions, [code])

    def test_slow_input_waits_for_enter(self):
        QTest.keyClick(self.input_widget, "O")
        QTest.qWait(1100)
        QTest.keyClicks(self.input_widget, "RDER-100")
        QTest.qWait(200)

        self.assertEqual(self.submissions, [])

        QTest.keyClick(self.input_widget, Qt.Key_Return)
        self.assertEqual(self.submissions, ["ORDER-100"])

    def test_return_submission_cancels_pending_automatic_submission(self):
        QTest.keyClicks(self.input_widget, "ORDER-100")
        QTest.keyClick(self.input_widget, Qt.Key_Return)
        QTest.qWait(200)

        self.assertEqual(self.submissions, ["ORDER-100"])


if __name__ == "__main__":
    unittest.main()
