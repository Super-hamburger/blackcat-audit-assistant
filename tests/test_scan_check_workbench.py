import unittest
from copy import deepcopy
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from ui.main_window import MainWindow


class FakeScanService:
    def __init__(self, summary=None):
        self.confirmed_skus = []
        self.selected_wave_ids = []
        self.selector_wave_ids = []
        self.cancel_calls = 0
        self.clear_calls = 0
        self._summary = summary or {
            "loaded": False,
            "active": False,
            "paused": False,
            "waves": [],
            "wave_count": 0,
            "current_wave_id": "",
            "current_order": "",
            "order_count": 0,
            "item_count": 0,
            "total_scans": 0,
            "failed": 0,
            "pass_rate": 0,
            "matched_count": 0,
            "matchable_count": 0,
            "progress_percent": 0,
            "direct_release_order_count": 0,
            "pending_order_count": 0,
            "recent_logs": [],
        }

    @property
    def loaded(self):
        return bool(self._summary.get("loaded"))

    def summary(self):
        return deepcopy(self._summary)

    def current_items(self):
        return []

    def pending_orders(self):
        return []

    def confirm_current_item(self, sku):
        self.confirmed_skus.append(sku)
        return {
            "status": "matched",
            "result": "pass",
            "message": "人工确认成功。",
            "sku": sku,
            "summary": self.summary(),
            "items": [],
        }

    def select_wave_for_current_order(self, wave_id):
        self.selected_wave_ids.append(wave_id)
        return {
            "status": "order_selected",
            "message": "已选中出库单。",
            "summary": self.summary(),
            "items": [],
        }

    def cancel_wave_selection(self):
        self.cancel_calls += 1
        self._summary["current_wave_id"] = ""
        self._summary["current_order"] = ""
        return {
            "status": "wave_selection_cancelled",
            "message": "重复单号：请先选择正确波次。",
            "summary": self.summary(),
            "items": [],
        }

    def select_wave(self, wave_id):
        self.selector_wave_ids.append(wave_id)
        return {
            "status": "wave_selected",
            "message": "已切换波次。",
            "summary": self.summary(),
            "items": [],
        }

    def clear_all_data(self):
        self.clear_calls += 1
        self._summary.update({
            "loaded": False,
            "active": False,
            "paused": False,
            "waves": [],
            "wave_count": 0,
            "current_wave_id": "",
            "current_order": "",
            "order_count": 0,
            "item_count": 0,
            "total_scans": 0,
            "failed": 0,
            "pass_rate": 0,
            "matched_count": 0,
            "matchable_count": 0,
            "progress_percent": 0,
            "direct_release_order_count": 0,
            "pending_order_count": 0,
            "recent_logs": [],
        })
        return self.summary()


class ScanCheckWorkbenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def make_window(self, summary=None):
        service = FakeScanService(summary)
        with (
            patch("ui.main_window.ScanCheckService", return_value=service),
            patch.object(MainWindow, "setup_tray_icon"),
            patch.object(MainWindow, "preload_sounds"),
            patch.object(MainWindow, "setup_auto_update_checks"),
            patch.object(MainWindow, "add_pdf_log"),
        ):
            window = MainWindow()
        self.addCleanup(window.close)
        window.scan_service = service
        return window

    def test_detail_table_creates_confirmation_button_for_pending_sku(self):
        window = self.make_window()
        window.scan_service._summary["active"] = True
        window.refresh_scan_detail_table([{
            "sku": "SKU-A", "product_name": "商品 A", "quantity": 1,
            "scanned": 0, "remaining": 1, "status": "未开始",
        }])

        button = window.scan_detail_table.cellWidget(0, 6)
        self.assertEqual(button.text(), "确认 1 件")
        button.click()
        self.assertEqual(window.scan_service.confirmed_skus, ["SKU-A"])

    def test_duplicate_order_opens_wave_chooser_before_item_render(self):
        window = self.make_window()
        result = {
            "status": "wave_selection_required", "order_number": "E-1020115",
            "wave_choices": [{"wave_id": "morning", "name": "morning"}],
        }
        with patch("ui.main_window.QInputDialog.getItem", return_value=("morning（第 1 波次）", True)):
            window.resolve_scan_wave_choice(result)

        self.assertEqual(window.scan_service.selected_wave_ids, ["morning"])

    def test_clear_data_requires_confirmation(self):
        window = self.make_window()
        with patch("ui.main_window.QMessageBox.question", return_value=QMessageBox.Yes):
            window.clear_scan_data()

        self.assertEqual(window.scan_service.clear_calls, 1)

    def test_cancel_duplicate_order_selection_calls_service(self):
        window = self.make_window()
        result = {
            "status": "wave_selection_required", "order_number": "E-1020115",
            "wave_choices": [{"wave_id": "morning", "name": "morning"}],
        }
        with patch("ui.main_window.QInputDialog.getItem", return_value=("", False)):
            window.resolve_scan_wave_choice(result)

        self.assertEqual(window.scan_service.cancel_calls, 1)
        self.assertEqual(window.scan_detail_table.rowCount(), 0)

    def test_wave_selector_change_calls_select_wave(self):
        summary = {
            "loaded": True,
            "active": False,
            "paused": False,
            "waves": [{
                "wave_id": "morning", "name": "morning", "order_count": 2,
                "completed_order_count": 1, "pending_order_count": 0,
            }],
            "wave_count": 1,
            "current_wave_id": "",
            "current_order": "",
            "order_count": 2,
            "item_count": 2,
            "total_scans": 0,
            "failed": 0,
            "pass_rate": 0,
            "matched_count": 0,
            "matchable_count": 2,
            "progress_percent": 0,
            "direct_release_order_count": 0,
            "pending_order_count": 0,
            "recent_logs": [],
        }
        window = self.make_window(summary)

        window.scan_wave_selector.setCurrentIndex(1)

        self.assertEqual(window.scan_service.selector_wave_ids, ["morning"])

    def test_wave_selector_placeholder_cancels_current_wave_selection(self):
        summary = {
            "loaded": True,
            "active": False,
            "paused": False,
            "waves": [{
                "wave_id": "morning", "name": "morning", "order_count": 2,
                "completed_order_count": 1, "pending_order_count": 0,
            }],
            "wave_count": 1,
            "current_wave_id": "morning",
            "current_order": "",
            "order_count": 2,
            "item_count": 2,
            "total_scans": 0,
            "failed": 0,
            "pass_rate": 0,
            "matched_count": 0,
            "matchable_count": 2,
            "progress_percent": 0,
            "direct_release_order_count": 0,
            "pending_order_count": 0,
            "recent_logs": [],
        }
        window = self.make_window(summary)

        self.assertFalse(window.scan_wave_selector.model().item(0).isEnabled())
        window.scan_wave_selector.setCurrentIndex(0)

        self.assertEqual(window.scan_service.cancel_calls, 1)
        self.assertEqual(window.scan_wave_selector.currentData(), "")

    def test_partial_match_result_does_not_show_release_state(self):
        window = self.make_window()
        visual_updates = []
        window.set_scan_status_visual = lambda state, title, subtitle: visual_updates.append(
            (state, title, subtitle)
        )

        window.apply_scan_result({
            "status": "matched",
            "result": "pass",
            "release_ready": False,
            "message": "人工确认成功，仍有 1 件待确认。",
            "summary": window.scan_service.summary(),
            "items": [],
        })

        self.assertEqual(
            visual_updates[-1],
            ("ready", "待确认", "人工确认成功，仍有 1 件待确认。"),
        )

    def test_initial_scan_gate_does_not_show_release_state(self):
        window = self.make_window()

        self.assertEqual(window.scan_gate_status.text(), "待确认")
        self.assertNotIn("放行", window.scan_gate_status.text())

    def test_order_selection_does_not_show_release_state(self):
        window = self.make_window()
        visual_updates = []
        window.set_scan_status_visual = lambda state, title, subtitle: visual_updates.append(
            (state, title, subtitle)
        )

        window.apply_scan_result({
            "status": "order_selected",
            "result": "neutral",
            "message": "已选中出库单。",
            "summary": window.scan_service.summary(),
            "items": [],
        })

        self.assertEqual(
            visual_updates[-1],
            ("ready", "待确认", "已选中出库单，请继续扫描 SKU"),
        )

    def test_confirmation_button_is_disabled_while_paused_and_enabled_after_resume(self):
        window = self.make_window()
        item = {
            "sku": "SKU-A", "product_name": "商品 A", "quantity": 1,
            "scanned": 0, "remaining": 1, "status": "未开始",
        }
        window.scan_service._summary.update({"loaded": True, "active": True, "paused": True})

        window.refresh_scan_detail_table([item])

        self.assertFalse(window.scan_detail_table.cellWidget(0, 6).isEnabled())

        window.scan_service._summary["paused"] = False
        window.refresh_scan_detail_table([item])

        self.assertTrue(window.scan_detail_table.cellWidget(0, 6).isEnabled())

    def test_pending_table_has_five_required_columns(self):
        window = self.make_window()

        self.assertEqual(window.scan_pending_table.columnCount(), 5)
        self.assertEqual(
            [window.scan_pending_table.horizontalHeaderItem(index).text() for index in range(5)],
            ["波次", "出库单号", "原因", "时间", "SKU 进度"],
        )

    def test_restored_data_enables_start_without_showing_active_status(self):
        summary = {
            "loaded": True,
            "active": False,
            "paused": False,
            "waves": [{
                "wave_id": "restored", "name": "恢复波次", "order_count": 1,
                "completed_order_count": 0, "pending_order_count": 0,
            }],
            "wave_count": 1,
            "current_wave_id": "",
            "current_order": "",
            "order_count": 1,
            "item_count": 1,
            "total_scans": 0,
            "failed": 0,
            "pass_rate": 0,
            "matched_count": 0,
            "matchable_count": 1,
            "progress_percent": 0,
            "direct_release_order_count": 0,
            "pending_order_count": 0,
            "recent_logs": [],
        }
        window = self.make_window(summary)

        self.assertEqual(window.scan_status_badge.text(), "● 已恢复验单数据")
        self.assertTrue(window.scan_start_button.isEnabled())
        self.assertFalse(window.scan_pause_button.isEnabled())
        self.assertNotIn("验单中", window.scan_status_badge.text())


if __name__ == "__main__":
    unittest.main()
