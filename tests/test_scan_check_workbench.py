import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock, patch

from openpyxl import Workbook
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from modules.scan_check.module import ScanCheckService
from modules.scan_check.state_store import ScanCheckStateStore
from ui.main_window import MainWindow


class FakeScanService:
    def __init__(self, summary=None):
        self.confirmed_skus = []
        self.selected_wave_ids = []
        self.selector_wave_ids = []
        self.cancel_calls = 0
        self.clear_calls = 0
        self.retry_calls = 0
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
            "current_order_status": "none",
            "current_order_pending_reason": "",
            "recent_logs": [],
            "persist_failed": False,
            "last_persist_error": "",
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

    def retry_persist_state(self):
        self.retry_calls += 1
        self._summary["persist_failed"] = False
        self._summary["last_persist_error"] = ""
        return {
            "status": "persist_recovered",
            "result": "neutral",
            "message": "本机验单状态已重新保存，安全锁已解除。",
            "summary": self.summary(),
            "items": [],
            "persist_failed": False,
        }


class ScanCheckWorkbenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def make_window(self, summary=None):
        service = FakeScanService(summary)
        return self.make_window_with_service(service)

    def make_window_with_service(self, service):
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

    def create_excel(self, root, name, rows):
        path = Path(root) / name
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["出库单号", "SKU", "数量", "商品名称"])
        for row in rows:
            sheet.append(row)
        workbook.save(path)
        workbook.close()
        return path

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

    def test_reading_co_creation_creates_a_single_item_wave_without_browser_writes(self):
        with tempfile.TemporaryDirectory() as root:
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            window = self.make_window_with_service(service)
            browser = MagicMock()
            browser.read_current_query.return_value = [
                {"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": 1, "状态": "待发货"},
                {"出库单号": "390699098393", "SKU": "SKU-TWO", "数量": 2, "状态": "待发货"},
            ]
            window.scan_co_creation_browser = browser
            window.play_click_sound = lambda: None
            window.play_error_sound = lambda: None
            window.sound_engine.play_import = lambda: None

            with patch("ui.main_window.show_info"):
                window.read_scan_co_creation_page()

            browser.read_current_query.assert_called_once_with()
            self.assertFalse(browser.method_calls and any(
                call[0] in {"click", "fill", "download", "export", "update"}
                for call in browser.method_calls
            ))
            summary = service.summary()
            self.assertEqual(summary["order_count"], 1)
            self.assertEqual(summary["waves"][0]["source_kind"], "co_creation")
            self.assertEqual(summary["waves"][0]["excluded_order_count"], 1)
            self.assertEqual(window.scan_status_badge.text(), "● 共创单件波次已读取")

    def test_opening_co_creation_does_not_apply_a_date_range(self):
        window = self.make_window()
        browser = MagicMock()
        browser.open.return_value.reached_pending_shipping = True
        window.scan_co_creation_browser = browser
        window.play_click_sound = lambda: None

        with patch("ui.main_window.show_info") as info:
            window.open_scan_co_creation_browser()

        browser.open.assert_called_once_with()
        button_texts = {button.text() for button in window.findChildren(QPushButton)}
        self.assertIn("打开共创待发货页", button_texts)
        self.assertIn("读取当前查询结果", button_texts)
        self.assertNotIn("打开共创（最近2天）", button_texts)
        self.assertIn("日期范围不受软件限制", info.call_args.args[2])
        self.assertNotIn("最近两天", info.call_args.args[2])
        self.assertEqual(
            window.scan_current_result.text(),
            "请在共创页面完成所需查询，并回到第一页",
        )

    def test_excel_reimport_reports_ignored_orders_without_stopping_scan(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "repeat.xlsx", [
                ["SO-REPEAT", "SKU-REPEAT", 1, "重复商品"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.play_click_sound = lambda: None
            window.play_error_sound = lambda: None
            window.sound_engine.play_import = lambda: None

            with (
                patch(
                    "ui.main_window.QFileDialog.getOpenFileName",
                    return_value=(str(source_path), "Excel 文件 (*.xlsx *.xlsm)"),
                ),
                patch("ui.main_window.show_info") as info,
            ):
                window.choose_scan_excel()

            summary = service.summary()
            self.assertEqual(summary["wave_count"], 1)
            self.assertTrue(summary["active"])
            self.assertEqual(window.scan_status_badge.text(), "● 验单中")
            self.assertIn("已自动忽略 1 个", window.scan_current_result.text())
            self.assertIn("未新增 Excel 波次", info.call_args.args[2])
            self.assertIn("已自动忽略 1 个", info.call_args.args[2])

    def test_co_creation_reimport_reports_duplicates_separately_from_rule_exclusions(self):
        with tempfile.TemporaryDirectory() as root:
            records = [
                {"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": 1, "状态": "待发货"},
                {"出库单号": "390699098393", "SKU": "SKU-TWO", "数量": 2, "状态": "待发货"},
            ]
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_co_creation_rows(records)
            service.start()
            window = self.make_window_with_service(service)
            browser = MagicMock()
            browser.read_current_query.return_value = records
            browser.last_read_page_count = 1
            window.scan_co_creation_browser = browser
            window.play_click_sound = lambda: None
            window.play_error_sound = lambda: None
            window.sound_engine.play_import = lambda: None

            with patch("ui.main_window.show_info") as info:
                window.read_scan_co_creation_page()

            summary = service.summary()
            self.assertEqual(summary["wave_count"], 1)
            self.assertTrue(summary["active"])
            self.assertEqual(window.scan_status_badge.text(), "● 验单中")
            self.assertIn("已自动忽略 1 个", window.scan_current_result.text())
            self.assertIn("按规则排除 1 个", window.scan_current_result.text())
            self.assertIn("未建立新的本机验单波次", info.call_args.args[2])
            self.assertIn("已自动忽略 1 个", info.call_args.args[2])
            self.assertIn("已安全排除 1 个", info.call_args.args[2])

    def test_scanning_order_renders_all_confirmable_skus_from_continued_rows(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "continued-order.xlsx", [
                ["SO-CONTINUED", "SKU-A", 1, "商品 A"],
                [None, "SKU-B", 1, "商品 B"],
                [None, "SKU-C", 1, "商品 C"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.play_scan_success_sound = lambda: None
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None

            window.scan_input.setText("SO-CONTINUED")
            window.handle_scan_input()

            self.assertEqual(window.scan_detail_table.rowCount(), 3)
            self.assertEqual(
                [window.scan_detail_table.item(row, 1).text() for row in range(3)],
                ["SKU-A", "SKU-B", "SKU-C"],
            )
            self.assertTrue(all(
                window.scan_detail_table.cellWidget(row, 6).isEnabled()
                and window.scan_detail_table.cellWidget(row, 6).text() == "确认 1 件"
                for row in range(3)
            ))

    def test_scanning_unique_order_shows_clickable_hero_sku_and_confirms(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "hero-sku.xlsx", [
                ["SO-ONE", "SKU-ONE", 1, "唯一商品"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.play_scan_success_sound = lambda: None
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None

            window.scan_input.setText("SO-ONE")
            window.handle_scan_input()

            self.assertEqual(window.scan_current_sku.text(), "SKU-ONE")
            self.assertTrue(window.scan_current_sku.isEnabled())
            window.scan_current_sku.click()

            self.assertEqual(window.scan_detail_table.item(0, 4).text(), "1")
            self.assertFalse(window.scan_current_sku.isEnabled())

    def test_hero_confirmation_plays_success_sound_when_order_is_release_ready(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "hero-success-sound.xlsx", [
                ["SO-SOUND", "SKU-SOUND", 1, "提示音商品"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.sound_enabled.setChecked(True)
            with patch.object(window.sound_engine, "play") as play:
                window.scan_input.setText("SO-SOUND")
                window.handle_scan_input()
                play.reset_mock()

                window.scan_current_sku.click()

                play.assert_called_once_with(window.sound_path("scan_success.wav"))

    def test_hero_confirmation_respects_disabled_sound_setting(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "hero-muted-sound.xlsx", [
                ["SO-MUTED", "SKU-MUTED", 1, "静音商品"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.sound_enabled.setChecked(False)
            with patch.object(window.sound_engine, "play") as play:
                window.scan_input.setText("SO-MUTED")
                window.handle_scan_input()
                play.reset_mock()

                window.scan_current_sku.click()

                play.assert_not_called()

    def test_hero_confirmation_returns_focus_and_accepts_the_next_order(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "next-order-after-hero.xlsx", [
                ["SO-FIRST", "SKU-FIRST", 1, "第一单商品"],
                ["SO-NEXT", "SKU-NEXT", 1, "下一单商品"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.play_scan_success_sound = lambda: None
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None
            window.show()
            self.application.processEvents()

            window.scan_input.setText("SO-FIRST")
            window.handle_scan_input()
            QTest.mouseClick(window.scan_current_sku, Qt.LeftButton)
            self.application.processEvents()

            self.assertTrue(window.scan_input.hasFocus())
            self.assertIn("下一单出库单号", window.scan_gate_sub.text())
            QTest.keyClicks(window.scan_input, "SO-NEXT")
            QTest.keyClick(window.scan_input, Qt.Key_Tab)
            self.application.processEvents()

            self.assertEqual(window.scan_current_order.text(), "SO-NEXT")
            self.assertEqual(window.scan_current_sku.text(), "SKU-NEXT")
            self.assertTrue(window.scan_current_sku.isEnabled())

    def test_multiple_skus_keep_hero_sku_confirmation_disabled(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "multiple-skus.xlsx", [
                ["SO-MULTI", "SKU-A", 1, "商品 A"],
                ["SO-MULTI", "SKU-B", 1, "商品 B"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.play_scan_success_sound = lambda: None
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None

            window.scan_input.setText("SO-MULTI")
            window.handle_scan_input()

            self.assertEqual(window.scan_current_sku.text(), "请在下方选择 SKU")
            self.assertFalse(window.scan_current_sku.isEnabled())

    def test_pausing_scan_disables_unique_hero_sku_confirmation(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "paused-hero-sku.xlsx", [
                ["SO-PAUSE", "SKU-PAUSE", 1, "暂停商品"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(source_path)
            service.start()
            window = self.make_window_with_service(service)
            window.play_scan_success_sound = lambda: None
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None

            window.scan_input.setText("SO-PAUSE")
            window.handle_scan_input()
            self.assertTrue(window.scan_current_sku.isEnabled())

            window.apply_scan_result(service.pause())

            self.assertFalse(window.scan_current_sku.isEnabled())

    def test_duplicate_order_opens_wave_chooser_before_item_render(self):
        window = self.make_window()
        result = {
            "status": "wave_selection_required", "order_number": "E-1020115",
            "wave_choices": [{
                "wave_id": "morning", "name": "same.xlsx · 2026-07-20T10:00:00+08:00 · ab12cd34",
                "wave_number": 2, "order_count": 3,
            }],
        }
        expected_label = "same.xlsx · 2026-07-20T10:00:00+08:00 · ab12cd34（第 2 波次，3 个订单）"
        with patch("ui.main_window.QInputDialog.getItem", return_value=(expected_label, True)) as chooser:
            window.resolve_scan_wave_choice(result)

        self.assertEqual(window.scan_service.selected_wave_ids, ["morning"])
        self.assertEqual(chooser.call_args.args[3], [expected_label])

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

    def test_wave_selector_shows_total_release_pending_and_incomplete_counts(self):
        summary = {
            "loaded": True, "active": False, "paused": False,
            "waves": [{
                "wave_id": "morning", "name": "早班", "order_count": 5,
                "completed_order_count": 2, "pending_order_count": 1,
                "incomplete_order_count": 2,
            }],
            "wave_count": 1, "current_wave_id": "morning", "current_order": "",
            "order_count": 5, "item_count": 5, "total_scans": 0, "failed": 0,
            "pass_rate": 0, "matched_count": 0, "matchable_count": 5,
            "progress_percent": 0, "direct_release_order_count": 2,
            "pending_order_count": 1, "recent_logs": [],
        }
        window = self.make_window(summary)

        self.assertEqual(
            window.scan_wave_selector.itemText(1),
            "早班（总订单 5｜可放行 2｜已标记 1｜待确认 2）",
        )

    def test_exception_metric_is_named_scan_block_count(self):
        window = self.make_window()
        labels = [label.text() for label in window.scan_metric_fail_card.findChildren(type(window.scan_gate_status))]

        self.assertIn("扫码拦截", labels)
        self.assertIn("失败扫码次数", labels)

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

        self.assertEqual(window.scan_status_badge.text(), "● 等待读取共创或导入 Excel")
        self.assertEqual(window.scan_gate_status.text(), "未开始")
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

    def test_wave_selection_required_immediately_shows_non_release_visual(self):
        window = self.make_window()

        window.apply_scan_result({
            "status": "wave_selection_required",
            "result": "neutral",
            "message": "该出库单号存在于多个波次，请选择波次。",
            "summary": window.scan_service.summary(),
            "items": [],
        })

        self.assertEqual(window.scan_gate_icon.text(), "!")
        self.assertEqual(window.scan_gate_status.text(), "不可放行")
        self.assertIn("选择", window.scan_gate_sub.text())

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

    def test_marked_order_table_has_required_columns(self):
        window = self.make_window()

        self.assertEqual(window.scan_pending_table.columnCount(), 6)
        self.assertEqual(
            [window.scan_pending_table.horizontalHeaderItem(index).text() for index in range(6)],
            ["波次", "出库单号", "原因", "时间", "SKU 进度", "放行状态"],
        )

    def test_marked_order_table_filters_by_reason_and_uses_reason_color(self):
        window = self.make_window()
        window.scan_service.pending_orders = lambda: [
            {
                "wave_name": "第一波", "order_number": "SO-MAIL",
                "reason": "改发投函", "marked_at": "2026-07-20 10:00:00",
                "sku_progress": "1/1",
            },
            {
                "wave_name": "第一波", "order_number": "SO-COVERED",
                "reason": "SKU 被遮挡", "marked_at": "2026-07-20 10:01:00",
                "sku_progress": "0/1",
            },
        ]

        window.scan_marked_reason_filter.setCurrentText("SKU 被遮挡")
        window.refresh_scan_pending_table()

        self.assertEqual(window.scan_pending_table.rowCount(), 1)
        reason_item = window.scan_pending_table.item(0, 2)
        self.assertEqual(reason_item.text(), "SKU 被遮挡")
        self.assertEqual(reason_item.background().color().name(), "#7c3aed")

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

    def test_corrupt_restored_state_error_is_visible_and_not_auto_reset(self):
        with tempfile.TemporaryDirectory() as root:
            state_path = Path(root) / "scan-state.json"
            state_path.write_text("{损坏", encoding="utf-8")
            service = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            error = service.summary()["last_persist_error"]

            window = self.make_window_with_service(service)
            visible_text = " | ".join((
                window.scan_status_badge.text(),
                window.scan_gate_status.text(),
                window.scan_gate_sub.text(),
                window.scan_current_result.text(),
            ))

            self.assertIn("恢复失败", window.scan_status_badge.text())
            self.assertEqual(window.scan_gate_status.text(), "恢复失败")
            self.assertIn(error, visible_text)

            QTest.qWait(1400)
            self.application.processEvents()

            visible_after_timer = " | ".join((
                window.scan_status_badge.text(),
                window.scan_gate_status.text(),
                window.scan_gate_sub.text(),
                window.scan_current_result.text(),
            ))
            self.assertEqual(window.scan_gate_status.text(), "恢复失败")
            self.assertIn(error, visible_after_timer)

    def test_pass_then_duplicate_cancel_immediately_clears_green_release_visual(self):
        with tempfile.TemporaryDirectory() as root:
            first_path = self.create_excel(root, "first.xlsx", [
                ["SO-PASS", "SKU-P", 1, "商品 P"],
                ["SO-DUP", "SKU-A", 1, "商品 A"],
            ])
            second_path = self.create_excel(root, "second.xlsx", [
                ["SO-DUP", "SKU-B", 1, "商品 B"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            service.load_excel(first_path)
            legacy_service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "legacy-state.json")
            )
            legacy_summary = legacy_service.load_excel(second_path)
            legacy_wave_id = legacy_summary["import_result"]["created_wave_id"]
            service.waves[legacy_wave_id] = legacy_service.waves[legacy_wave_id]
            service.current_wave_id = legacy_wave_id
            service._persist("测试兼容旧版重复波次")
            service.start()
            window = self.make_window_with_service(service)
            window.play_scan_success_sound = lambda: None
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None
            window.apply_scan_result(service.scan("SO-PASS"))
            window.apply_scan_result(service.confirm_current_item("SKU-P"))
            self.assertEqual(window.scan_gate_icon.text(), "✓")

            visual_during_chooser = {}

            def cancel_after_inspection(*args):
                visual_during_chooser["icon"] = window.scan_gate_icon.text()
                visual_during_chooser["status"] = window.scan_gate_status.text()
                return "", False

            window.scan_input.setText("SO-DUP")
            with patch("ui.main_window.QInputDialog.getItem", side_effect=cancel_after_inspection):
                window.handle_scan_input()

            self.assertEqual(visual_during_chooser, {"icon": "!", "status": "不可放行"})
            self.assertEqual(window.scan_gate_icon.text(), "!")
            self.assertEqual(window.scan_gate_status.text(), "不可放行")
            self.assertIn("重复单号", window.scan_gate_sub.text())

    def test_marked_order_keeps_confirmation_buttons_after_wave_switch_and_restart(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "pending.xlsx", [
                ["SO-PENDING", "SKU-A", 1, "商品 A"],
            ])
            state_path = Path(root) / "scan-state.json"
            service = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            summary = service.load_excel(source_path)
            wave_id = summary["waves"][0]["wave_id"]
            service.start()
            service.scan("SO-PENDING")
            service.mark_current_order_pending("SKU 被遮挡")
            service.select_wave(wave_id)

            restored = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            restored.start()
            result = restored.scan("SO-PENDING")
            window = self.make_window_with_service(restored)
            window.apply_scan_result(result)

            self.assertEqual(result["status"], "marked_incomplete")
            self.assertFalse(result["release_ready"])
            self.assertEqual(window.scan_gate_status.text(), "已标记")
            self.assertIn("仍可继续确认", window.scan_gate_sub.text())
            self.assertIn("SKU 被遮挡", window.scan_gate_sub.text())
            self.assertEqual(window.scan_detail_table.rowCount(), 1)
            self.assertTrue(window.scan_detail_table.cellWidget(0, 6).isEnabled())

    def test_invalid_pending_restore_stays_blocked_through_window_actions(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "damaged-pending.xlsx", [
                ["SO-DAMAGED", "SKU-A", 1, "商品 A"],
            ])
            state_path = Path(root) / "scan-state.json"
            service = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            summary = service.load_excel(source_path, wave_name="损坏待处理波次")
            wave_id = summary["waves"][0]["wave_id"]
            service.start()
            service.scan("SO-DAMAGED")
            service.confirm_current_item("SKU-A")
            service.mark_current_order_pending("SKU 被遮挡")

            payload = json.loads(state_path.read_text(encoding="utf-8"))
            payload["pending_orders"][0]["reason"] = "非法待处理原因"
            damaged_state = json.dumps(payload, ensure_ascii=False)
            state_path.write_text(damaged_state, encoding="utf-8")

            restored = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            window = self.make_window_with_service(restored)
            window.play_scan_error_sound = lambda: None
            window.play_error_sound = lambda: None
            window.play_click_sound = lambda: None

            def assert_persistent_restore_block():
                self.assertEqual(window.scan_gate_status.text(), "恢复失败")
                self.assertNotEqual(window.scan_gate_icon.text(), "✓")
                self.assertIn("恢复失败", window.scan_current_result.text())
                self.assertEqual(restored.summary()["direct_release_order_count"], 0)

            assert_persistent_restore_block()
            with patch("ui.main_window.show_warning"):
                window.start_scan_session()
            assert_persistent_restore_block()

            window.scan_input.setText("SO-DAMAGED")
            window.handle_scan_input()
            assert_persistent_restore_block()

            window.apply_scan_result(restored.select_wave(wave_id))
            assert_persistent_restore_block()
            QTest.qWait(1400)
            self.application.processEvents()
            assert_persistent_restore_block()

            self.assertEqual(state_path.read_text(encoding="utf-8"), damaged_state)
            self.assertTrue(source_path.exists())

    def test_confirmation_save_failure_stays_red_in_real_window(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "save-failure.xlsx", [
                ["SO-SAVE", "SKU-A", 1, "商品 A"],
            ])
            state_path = Path(root) / "scan-state.json"
            service = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            service.load_excel(source_path, wave_name="保存失败波次")
            service.start()
            service.scan("SO-SAVE")
            window = self.make_window_with_service(service)

            with patch.object(
                service.state_store,
                "save",
                side_effect=OSError("state file locked"),
            ):
                window.confirm_scan_item("SKU-A")

            def assert_persistent_save_block():
                visible_text = " | ".join((
                    window.scan_status_badge.text(),
                    window.scan_gate_status.text(),
                    window.scan_gate_sub.text(),
                    window.scan_current_result.text(),
                ))
                self.assertIn("本机验单状态保存失败", visible_text)
                self.assertEqual(window.scan_gate_status.text(), "保存失败")
                self.assertNotEqual(window.scan_gate_icon.text(), "✓")
                self.assertIn("不可放行", window.scan_current_result.text())
                self.assertNotIn("可以放行", window.scan_current_result.text())
                wave_label = window.scan_wave_selector.itemText(1)
                self.assertIn("可放行 0", wave_label)
                self.assertNotIn("可放行 1", wave_label)

            assert_persistent_save_block()
            QTest.qWait(1400)
            self.application.processEvents()
            assert_persistent_save_block()

    def test_clear_failure_stays_red_and_restart_reads_safety_lock(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "clear-save-failure.xlsx", [
                ["SO-CLEAR-SAVE", "SKU-CLEAR-SAVE", 1, "清空失败商品"],
            ])
            state_path = Path(root) / "scan-state.json"
            state_store = ScanCheckStateStore(state_path)
            service = ScanCheckService(state_store=state_store)
            service.load_excel(source_path, wave_name="清空失败波次")
            service.start()
            service.scan("SO-CLEAR-SAVE")
            completed = service.confirm_current_item("SKU-CLEAR-SAVE")
            window = self.make_window_with_service(service)
            window.apply_scan_result(completed)
            self.assertEqual(window.scan_gate_icon.text(), "✓")

            with (
                patch("ui.main_window.QMessageBox.question", return_value=QMessageBox.Yes),
                patch.object(state_store, "clear", side_effect=OSError("state file locked")),
                patch("ui.main_window.show_warning"),
            ):
                window.clear_scan_data()

            def assert_persistent_clear_block(target_window, target_service):
                visible_text = " | ".join((
                    target_window.scan_status_badge.text(),
                    target_window.scan_gate_status.text(),
                    target_window.scan_gate_sub.text(),
                    target_window.scan_current_result.text(),
                ))
                self.assertIn("本机验单状态", visible_text)
                self.assertIn("不可放行", visible_text)
                self.assertEqual(target_window.scan_gate_status.text(), "保存失败")
                self.assertNotEqual(target_window.scan_gate_icon.text(), "✓")
                self.assertTrue(target_service.summary()["persist_failed"])
                self.assertEqual(target_service.summary()["direct_release_order_count"], 0)

            assert_persistent_clear_block(window, service)
            QTest.qWait(1400)
            self.application.processEvents()
            assert_persistent_clear_block(window, service)

            restarted = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            restarted_window = self.make_window_with_service(restarted)
            assert_persistent_clear_block(restarted_window, restarted)

    def test_pending_save_failure_restart_stays_red_until_original_state_is_saved(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "pending-save-failure.xlsx", [
                ["SO-PENDING-LOCK", "SKU-PENDING-LOCK", 1, "待处理锁商品"],
            ])
            state_path = Path(root) / "scan-state.json"
            state_store = ScanCheckStateStore(state_path)
            service = ScanCheckService(state_store=state_store)
            summary = service.load_excel(source_path, wave_name="待处理锁波次")
            wave_id = summary["waves"][0]["wave_id"]
            service.start()
            service.scan("SO-PENDING-LOCK")
            completed = service.confirm_current_item("SKU-PENDING-LOCK")
            window = self.make_window_with_service(service)
            window.apply_scan_result(completed)

            with patch.object(
                state_store,
                "save",
                side_effect=OSError("state file locked"),
            ):
                window.scan_pending_reason.setCurrentText("SKU 被遮挡")
                window.mark_scan_order_pending()

            self.assertEqual(window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(window.scan_gate_icon.text(), "✓")
            self.assertEqual(service.summary()["direct_release_order_count"], 0)

            restarted_store = ScanCheckStateStore(state_path)
            restarted = ScanCheckService(state_store=restarted_store)
            restarted_window = self.make_window_with_service(restarted)
            self.assertEqual(restarted_window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(restarted_window.scan_gate_icon.text(), "✓")
            self.assertEqual(restarted.summary()["direct_release_order_count"], 0)
            self.assertEqual(restarted.summary()["pending_order_count"], 1)
            self.assertTrue(hasattr(restarted_window, "scan_retry_save_button"))
            self.assertTrue(restarted_window.scan_retry_save_button.isEnabled())

            restarted.start()
            restarted_window.apply_scan_result(restarted.scan("SO-PENDING-LOCK"))
            self.assertEqual(restarted_window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(restarted_window.scan_gate_icon.text(), "✓")
            self.assertEqual(restarted.summary()["direct_release_order_count"], 0)
            self.assertEqual(restarted.summary()["pending_order_count"], 1)

            restarted_window.apply_scan_result(restarted.select_wave(wave_id))
            self.assertEqual(restarted_window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(restarted_window.scan_gate_icon.text(), "✓")
            self.assertEqual(restarted.summary()["pending_order_count"], 1)

            self.assertTrue(hasattr(restarted_window, "retry_scan_state_save"))
            restarted_window.retry_scan_state_save()
            self.assertFalse(restarted.summary()["persist_failed"])
            self.assertFalse(restarted_window.scan_retry_save_button.isEnabled())

            final_restart = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            final_window = self.make_window_with_service(final_restart)
            final_restart.start()
            final_window.apply_scan_result(final_restart.scan("SO-PENDING-LOCK"))
            self.assertFalse(final_restart.summary()["persist_failed"])
            self.assertEqual(final_restart.summary()["pending_order_count"], 1)
            self.assertEqual(final_restart.summary()["direct_release_order_count"], 1)
            self.assertEqual(final_window.scan_gate_status.text(), "已标记可放行")
            self.assertEqual(final_window.scan_gate_icon.text(), "✓")

    def test_lock_only_restart_keeps_clear_button_available_for_recovery(self):
        with tempfile.TemporaryDirectory() as root:
            state_store = ScanCheckStateStore(Path(root) / "scan-state.json")
            state_store.save_safety_lock(
                "本机验单状态保存失败，当前状态不可放行。",
                {
                    "schema_version": 1,
                    "current_wave_id": "",
                    "waves": [],
                    "pending_orders": [],
                    "recent_logs": [],
                    "total_scans": 0,
                    "passed": 0,
                    "failed": 0,
                },
            )
            service = ScanCheckService(state_store=state_store)

            window = self.make_window_with_service(service)

            self.assertFalse(service.loaded)
            self.assertTrue(service.summary()["persist_failed"])
            self.assertTrue(window.scan_clear_button.isEnabled())

    def test_clear_lock_delete_failure_explains_snapshot_recovery_in_real_window(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "clear-lock-failure.xlsx", [
                ["SO-CLEAR-LOCK-UI", "SKU-CLEAR-LOCK-UI", 1, "清锁失败商品"],
            ])
            state_path = Path(root) / "scan-state.json"
            state_store = ScanCheckStateStore(state_path)
            service = ScanCheckService(state_store=state_store)
            service.load_excel(source_path)
            service.start()
            service.scan("SO-CLEAR-LOCK-UI")
            service.mark_current_order_pending("SKU 被遮挡")
            window = self.make_window_with_service(service)

            with (
                patch("ui.main_window.QMessageBox.question", return_value=QMessageBox.Yes),
                patch.object(
                    state_store,
                    "clear_safety_lock",
                    side_effect=ValueError("safety lock cannot be removed"),
                ),
                patch("ui.main_window.show_warning"),
            ):
                window.clear_scan_data()

            self.assertEqual(window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(window.scan_gate_icon.text(), "✓")
            self.assertIn("主状态已清空", window.scan_current_result.text())
            self.assertIn("安全锁快照仍保留", window.scan_current_result.text())
            self.assertFalse(state_path.exists())

            QTest.qWait(1400)
            self.application.processEvents()
            self.assertEqual(window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(window.scan_gate_icon.text(), "✓")

            restarted = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            restarted_window = self.make_window_with_service(restarted)
            self.assertTrue(restarted.summary()["persist_failed"])
            self.assertEqual(restarted.summary()["pending_order_count"], 1)
            self.assertEqual(restarted.summary()["direct_release_order_count"], 0)
            self.assertEqual(restarted_window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(restarted_window.scan_gate_icon.text(), "✓")

    def test_cross_order_and_cross_sku_restore_stay_red_in_real_window(self):
        cases = (
            (
                "cross-order",
                [
                    ["SO-A", "SKU-SAME", 1, "商品 A"],
                    ["SO-B", "SKU-SAME", 1, "商品 B"],
                ],
                "SO-A",
                "SKU-SAME",
                "SO-B\u001fSKU-SAME",
            ),
            (
                "cross-sku",
                [
                    ["SO-SAME", "SKU-A", 1, "商品 A"],
                    ["SO-SAME", "SKU-B", 1, "商品 B"],
                ],
                "SO-SAME",
                "SKU-A",
                "SO-SAME\u001fSKU-B",
            ),
        )
        for name, rows, order_number, confirmed_sku, pending_key in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as root:
                source_path = self.create_excel(root, f"{name}.xlsx", rows)
                state_path = Path(root) / "scan-state.json"
                service = ScanCheckService(state_store=ScanCheckStateStore(state_path))
                summary = service.load_excel(source_path, wave_name=f"{name} 波次")
                wave_id = summary["waves"][0]["wave_id"]
                service.start()
                service.scan(order_number)
                service.confirm_current_item(confirmed_sku)

                payload = json.loads(state_path.read_text(encoding="utf-8"))
                wave = payload["waves"][0]
                wave["matched_row_indexes"] = [1]
                wave["pending_row_indexes_by_key"][pending_key] = [0]
                damaged_state = json.dumps(payload, ensure_ascii=False)
                state_path.write_text(damaged_state, encoding="utf-8")

                restored = ScanCheckService(state_store=ScanCheckStateStore(state_path))
                window = self.make_window_with_service(restored)
                window.play_scan_error_sound = lambda: None
                window.play_click_sound = lambda: None

                def assert_persistent_restore_block():
                    self.assertEqual(window.scan_gate_status.text(), "恢复失败")
                    self.assertNotEqual(window.scan_gate_icon.text(), "✓")
                    self.assertIn("数据结构不可信", window.scan_current_result.text())
                    self.assertNotIn("可放行", window.scan_current_result.text())
                    self.assertEqual(restored.summary()["direct_release_order_count"], 0)

                assert_persistent_restore_block()
                with patch("ui.main_window.show_warning"):
                    window.start_scan_session()
                assert_persistent_restore_block()

                window.scan_input.setText(order_number)
                window.handle_scan_input()
                assert_persistent_restore_block()

                window.apply_scan_result(restored.select_wave(wave_id))
                QTest.qWait(1400)
                self.application.processEvents()
                assert_persistent_restore_block()
                self.assertEqual(state_path.read_text(encoding="utf-8"), damaged_state)
                self.assertTrue(source_path.exists())

    def test_import_save_failure_is_not_overwritten_by_success_visual(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "import-save-failure.xlsx", [
                ["SO-IMPORT", "SKU-A", 1, "商品 A"],
            ])
            service = ScanCheckService(
                state_store=ScanCheckStateStore(Path(root) / "scan-state.json")
            )
            window = self.make_window_with_service(service)
            import_sound_calls = []
            error_sound_calls = []
            window.play_click_sound = lambda: None
            window.sound_engine.play_import = lambda: import_sound_calls.append(True)
            window.play_error_sound = lambda: error_sound_calls.append(True)

            with (
                patch(
                    "ui.main_window.QFileDialog.getOpenFileName",
                    return_value=(str(source_path), "Excel 文件 (*.xlsx *.xlsm)"),
                ),
                patch.object(
                    service.state_store,
                    "save",
                    side_effect=OSError("state file locked"),
                ),
                patch("ui.main_window.show_info") as show_success,
                patch("ui.main_window.show_warning") as show_failure,
            ):
                window.choose_scan_excel()

            self.assertTrue(service.summary()["persist_failed"])
            self.assertEqual(window.scan_gate_status.text(), "保存失败")
            self.assertNotEqual(window.scan_gate_icon.text(), "✓")
            self.assertIn("本机验单状态保存失败", window.scan_current_result.text())
            self.assertFalse(import_sound_calls)
            self.assertTrue(error_sound_calls)
            show_success.assert_not_called()
            self.assertIn("保存失败", show_failure.call_args.args[1])

    def test_overlapping_restore_indexes_stay_red_in_real_window(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = self.create_excel(root, "overlapping-indexes.xlsx", [
                ["SO-OVERLAP", "SKU-A", 1, "商品 A"],
            ])
            state_path = Path(root) / "scan-state.json"
            service = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            summary = service.load_excel(source_path, wave_name="重叠索引波次")
            wave_id = summary["waves"][0]["wave_id"]
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            wave = payload["waves"][0]
            wave["matched_row_indexes"] = [0]
            wave["pending_row_indexes_by_key"]["SO-OVERLAP\u001fSKU-A"] = [0]
            damaged_state = json.dumps(payload, ensure_ascii=False)
            state_path.write_text(damaged_state, encoding="utf-8")

            restored = ScanCheckService(state_store=ScanCheckStateStore(state_path))
            window = self.make_window_with_service(restored)
            window.play_scan_error_sound = lambda: None
            window.play_click_sound = lambda: None

            def assert_persistent_restore_block():
                self.assertFalse(restored.summary()["loaded"])
                self.assertEqual(restored.summary()["direct_release_order_count"], 0)
                self.assertEqual(window.scan_gate_status.text(), "恢复失败")
                self.assertNotEqual(window.scan_gate_icon.text(), "✓")
                self.assertIn("数据结构不可信", window.scan_current_result.text())

            assert_persistent_restore_block()
            with patch("ui.main_window.show_warning"):
                window.start_scan_session()
            window.scan_input.setText("SO-OVERLAP")
            window.handle_scan_input()
            window.apply_scan_result(restored.select_wave(wave_id))
            QTest.qWait(1400)
            self.application.processEvents()
            assert_persistent_restore_block()
            self.assertEqual(state_path.read_text(encoding="utf-8"), damaged_state)
            self.assertTrue(source_path.exists())


if __name__ == "__main__":
    unittest.main()
