import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QFrame, QLabel, QLineEdit, QProgressBar, QScrollArea

from ui.main_window import MainWindow, ScanInputController


class FakeSoundEngine:
    def __init__(self):
        self.paths = []

    def play(self, path):
        self.paths.append(path)


class FakeText:
    def __init__(self, value):
        self.value = value

    def setText(self, value):
        self.value = value


class ScanFeedbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_scan_error_sound_is_valid_mono_wav(self):
        path = Path("assets/sounds/scan_error.wav")

        with wave.open(str(path), "rb") as audio:
            self.assertEqual(audio.getnchannels(), 1)
            self.assertEqual(audio.getsampwidth(), 2)
            self.assertGreater(audio.getframerate(), 0)
            self.assertGreater(audio.getnframes(), 0)

    def test_scan_error_sound_bypasses_general_sound_setting(self):
        window = MainWindow.__new__(MainWindow)
        window.sound_engine = FakeSoundEngine()
        window.sound_path = lambda name: f"sounds/{name}"

        MainWindow.play_scan_error_sound(window)

        self.assertEqual(window.sound_engine.paths, ["sounds/scan_error.wav"])

    def window_with_blocked_scan_result(self):
        window = MainWindow.__new__(MainWindow)
        window.scan_input = QLineEdit()
        window.scan_input.show()
        window.scan_input.setText("UNKNOWN-SKU")
        window.scan_block_enabled = QCheckBox()
        window.scan_block_enabled.setChecked(True)
        window.scan_service = SimpleNamespace(
            scan=lambda code: {"result": "block", "message": "SKU 不在当前出库单中"},
        )
        window.apply_scan_result = lambda result: None
        window.play_scan_error_sound = lambda: None
        self.application.processEvents()
        return window

    def progress_window(self):
        window = MainWindow.__new__(MainWindow)
        window.scan_metric_total_card = object()
        window.scan_metric_pass_card = object()
        window.scan_metric_fail_card = object()
        window.scan_metric_rate_card = object()
        window.set_info_card_value = lambda card, value: None
        window.scan_progress_bar = QProgressBar()
        window.scan_percent_label = QLabel()
        return window

    def status_window(self):
        window = MainWindow.__new__(MainWindow)
        window.scan_service = SimpleNamespace(summary=lambda: {
            "loaded": False,
            "active": False,
            "paused": False,
            "current_order": "",
            "current_order_status": "none",
        })
        window.scan_gate_status = QLabel()
        window.scan_gate_sub = QLabel()
        window.scan_gate_frame = QFrame()
        window.scan_gate_icon = QLabel()
        window.scan_current_result = QLabel()
        window.scan_order_hero_frame = QFrame()
        window.scan_current_order = QLabel()
        window.scan_order_time = QLabel()
        window.scan_current_sku = QLabel()
        window.scan_product_name = QLabel()
        window.scan_success_time = QLabel()
        return window

    def test_scan_workbench_can_scroll_current_result_into_viewport_at_minimum_size(self):
        window = MainWindow()
        try:
            window.resize(1160, 760)
            window.set_page(4)
            window.show()
            self.application.processEvents()

            viewport = next(
                area.viewport()
                for area in window.findChildren(QScrollArea)
                if area.isVisible()
            )
            viewport.parent().ensureWidgetVisible(window.scan_current_result)
            self.application.processEvents()
            viewport_top = viewport.mapTo(window, viewport.rect().topLeft()).y()
            viewport_bottom = viewport.mapTo(window, viewport.rect().bottomLeft()).y()
            order_top = window.scan_current_order.mapTo(
                window, window.scan_current_order.rect().topLeft()
            ).y()
            result_bottom = window.scan_current_result.mapTo(
                window, window.scan_current_result.rect().bottomLeft()
            ).y()

            self.assertGreaterEqual(order_top, viewport_top)
            self.assertLessEqual(result_bottom, viewport_bottom)
        finally:
            window.close()

    def test_blocked_scan_does_not_open_a_modal_warning_and_refocuses_input(self):
        window = self.window_with_blocked_scan_result()
        try:
            with patch("ui.main_window.show_warning") as warning:
                MainWindow.handle_scan_input(window)

            warning.assert_not_called()
            self.assertTrue(window.scan_input.hasFocus())
        finally:
            window.scan_input.close()

    def test_scan_summary_shows_matched_count_and_total(self):
        window = self.progress_window()

        MainWindow.update_scan_summary(window, {
            "total_scans": 3, "passed": 2, "failed": 1, "pass_rate": 66.7,
            "matched_count": 2, "matchable_count": 5, "progress_percent": 40,
        })

        self.assertEqual(window.scan_progress_bar.value(), 40)
        self.assertEqual(window.scan_percent_label.text(), "已匹配 2 / 5（40%）")

    def test_scan_summary_keeps_progress_label_in_hero_format(self):
        window = self.progress_window()

        MainWindow.update_scan_summary(window, {
            "total_scans": 4, "passed": 3, "failed": 1, "pass_rate": 75,
            "matched_count": 3, "matchable_count": 8, "progress_percent": 38,
        })

        self.assertEqual(window.scan_percent_label.text(), "已匹配 3 / 8（38%）")

    def test_scan_summary_clamps_corrupted_percentages_and_counts(self):
        window = self.progress_window()
        values = {}
        window.set_info_card_value = lambda card, value: values.__setitem__(card, value)

        MainWindow.update_scan_summary(window, {
            "total_scans": 1, "passed": 5, "failed": 3, "pass_rate": 500,
            "matched_count": 8, "matchable_count": 2, "progress_percent": 400,
        })

        self.assertEqual(window.scan_progress_bar.value(), 100)
        self.assertEqual(window.scan_percent_label.text(), "已匹配 2 / 2（100%）")
        self.assertEqual(values[window.scan_metric_rate_card], "100.0%")

    def test_scan_order_hero_changes_color_for_blocked_state(self):
        window = self.status_window()

        MainWindow.set_scan_status_visual(window, "block", "已拦截", "SKU 不属于当前出库单")

        self.assertIn("#FEF2F2", window.scan_order_hero_frame.styleSheet())

    def test_ready_order_hero_uses_light_secondary_text_on_dark_background(self):
        window = self.status_window()

        MainWindow.set_scan_order_hero_style(window, "ready")

        self.assertIn("#E2E8F0", window.scan_order_time.styleSheet())
        self.assertIn("#E2E8F0", window.scan_product_name.styleSheet())
        self.assertIn("#E2E8F0", window.scan_success_time.styleSheet())
        self.assertIn("#C4B5FD", window.scan_current_sku.styleSheet())

    def test_ready_status_visual_is_neutral_and_distinct_from_green_pass(self):
        window = self.status_window()

        MainWindow.set_scan_status_visual(window, "ready", "待确认", "仍有 1 件待确认")

        ready_frame_style = window.scan_gate_frame.styleSheet()
        ready_status_style = window.scan_gate_status.styleSheet()
        ready_icon = window.scan_gate_icon.text()
        self.assertEqual(ready_icon, "…")
        self.assertIn("#EEF2FF", ready_frame_style)
        self.assertIn("#4F46E5", ready_status_style)

        MainWindow.set_scan_status_visual(window, "pass", "放行中", "订单已完成")

        self.assertEqual(window.scan_gate_icon.text(), "✓")
        self.assertIn("#F0FDF4", window.scan_gate_frame.styleSheet())
        self.assertIn("#059669", window.scan_gate_status.styleSheet())
        self.assertNotEqual(ready_frame_style, window.scan_gate_frame.styleSheet())
        self.assertNotEqual(ready_status_style, window.scan_gate_status.styleSheet())

    def test_blocked_scan_reset_restores_waiting_text_only_for_current_token(self):
        window = MainWindow.__new__(MainWindow)
        window._scan_status_visual_token = 7
        window.scan_current_result = FakeText("SKU 不属于当前出库单")
        window.scan_service = SimpleNamespace(summary=lambda: {
            "loaded": True,
            "active": True,
            "paused": False,
            "current_order": "",
            "current_order_status": "none",
        })
        visual_updates = []
        window.set_scan_status_visual = lambda state, title, subtitle: visual_updates.append(
            (state, title, subtitle)
        )

        MainWindow._reset_scan_status_visual_if_current(window, 7)

        self.assertEqual(window.scan_current_result.value, "等待扫码")
        self.assertEqual(
            visual_updates,
            [("ready", "等待扫描", "请扫描出库单号。")],
        )

        window._scan_status_visual_token = 8
        window.scan_current_result.setText("新的扫码结果")
        MainWindow._reset_scan_status_visual_if_current(window, 7)

        self.assertEqual(window.scan_current_result.value, "新的扫码结果")
        self.assertEqual(
            visual_updates,
            [("ready", "等待扫描", "请扫描出库单号。")],
        )

    def reset_visual(self, summary):
        window = MainWindow.__new__(MainWindow)
        window._scan_status_visual_token = 1
        window.scan_current_result = FakeText("短暂反馈")
        window.scan_service = SimpleNamespace(summary=lambda: dict(summary))
        visual_updates = []
        window.set_scan_status_visual = lambda state, title, subtitle: visual_updates.append(
            (state, title, subtitle)
        )

        MainWindow._reset_scan_status_visual_if_current(window, 1)

        return window.scan_current_result.value, visual_updates[-1]

    def test_feedback_reset_stays_paused_and_forbids_confirmation(self):
        result_text, visual = self.reset_visual({
            "loaded": True, "active": True, "paused": True,
            "current_order": "SO-1", "current_order_status": "incomplete",
        })

        self.assertEqual(result_text, "已暂停")
        self.assertEqual(visual[0:2], ("paused", "已暂停"))
        self.assertIn("不可继续确认", visual[2])

    def test_feedback_reset_shows_not_started_when_session_is_inactive(self):
        result_text, visual = self.reset_visual({
            "loaded": True, "active": False, "paused": False,
            "current_order": "", "current_order_status": "none",
        })

        self.assertEqual(result_text, "未开始")
        self.assertEqual(visual, ("ready", "未开始", "请点击开始验单。"))

    def test_feedback_reset_keeps_marked_order_confirmable_with_reason(self):
        result_text, visual = self.reset_visual({
            "loaded": True, "active": True, "paused": False,
            "current_order": "SO-2", "current_order_status": "marked_incomplete",
            "current_order_pending_reason": "SKU 被遮挡",
        })

        self.assertEqual(result_text, "已标记：SKU 被遮挡")
        self.assertEqual(visual[0:2], ("paused", "已标记"))
        self.assertIn("仍可继续确认", visual[2])
        self.assertIn("SKU 被遮挡", visual[2])

    def test_feedback_reset_only_shows_pending_confirmation_for_incomplete_order(self):
        _, incomplete_visual = self.reset_visual({
            "loaded": True, "active": True, "paused": False,
            "current_order": "SO-3", "current_order_status": "incomplete",
        })
        _, completed_visual = self.reset_visual({
            "loaded": True, "active": True, "paused": False,
            "current_order": "SO-4", "current_order_status": "release_ready",
        })

        self.assertEqual(incomplete_visual[0:2], ("ready", "待确认"))
        self.assertEqual(completed_visual[0:2], ("pass", "可放行"))

    def test_scan_input_prefers_lowercase_latin_input(self):
        input_widget = QLineEdit()
        ScanInputController(input_widget, lambda: None)
        hints = input_widget.inputMethodHints()

        self.assertTrue(hints & Qt.ImhLatinOnly)
        self.assertTrue(hints & Qt.ImhPreferLowercase)


if __name__ == "__main__":
    unittest.main()
