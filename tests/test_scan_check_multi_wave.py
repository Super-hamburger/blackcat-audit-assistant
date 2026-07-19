import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from modules.scan_check.module import ScanCheckService
from modules.scan_check.state_store import ScanCheckStateStore


class FailingSaveStateStore:
    def load(self):
        return {}

    def save(self, payload):
        raise OSError("disk unavailable")

    def clear(self):
        raise OSError("disk unavailable")


class FailingClearStateStore(ScanCheckStateStore):
    def clear(self):
        raise OSError("state file locked")


class ScanCheckMultiWaveTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.state_path = self.root / "runtime" / "scan_check_state.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def create_excel(self, name, rows, headers=None):
        path = self.root / name
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(headers or ["出库单号", "SKU", "数量", "商品名称"])
        for row in rows:
            sheet.append(row)
        workbook.save(path)
        workbook.close()
        return path

    def create_service(self):
        return ScanCheckService(state_store=ScanCheckStateStore(self.state_path))

    def test_duplicate_order_number_requires_wave_selection(self):
        first_path = self.create_excel("first.xlsx", [["SO-100", "SKU-A", 1, "商品 A"]])
        second_path = self.create_excel("second.xlsx", [["SO-100", "SKU-B", 1, "商品 B"]])
        service = self.create_service()
        first_summary = service.load_excel(first_path, wave_name="第一波")
        second_summary = service.load_excel(second_path, wave_name="第二波")
        second_wave_id = second_summary["waves"][-1]["wave_id"]

        service.start()
        selection = service.scan("SO-100")

        self.assertEqual(selection["status"], "wave_selection_required")
        self.assertEqual(
            [(choice["wave_id"], choice["name"]) for choice in selection["wave_choices"]],
            [(first_summary["waves"][0]["wave_id"], "第一波"), (second_wave_id, "第二波")],
        )

        selected = service.select_wave_for_current_order(second_wave_id)

        self.assertEqual(selected["status"], "order_selected")
        self.assertEqual(selected["summary"]["current_wave_id"], second_wave_id)
        self.assertEqual([item["sku"] for item in selected["items"]], ["SKU-B"])

    def test_manual_confirmation_then_pending_excludes_direct_release(self):
        source_path = self.create_excel("manual.xlsx", [["SO-200", "SKU-M", 1, "商品 M"]])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-200")

        confirmed = service.confirm_current_item("SKU-M")
        pending = service.mark_current_order_pending("SKU 被遮挡")

        self.assertEqual(confirmed["status"], "matched")
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(service.pending_orders()[0]["reason"], "SKU 被遮挡")
        self.assertEqual(service.pending_orders()[0]["sku_progress"], "1/1")
        self.assertEqual(service.summary()["direct_release_order_count"], 0)
        self.assertEqual(service.summary()["pending_order_count"], 1)

    def test_state_restores_confirmations_and_clear_preserves_source_excel(self):
        source_path = self.create_excel("restore.xlsx", [["SO-300", "SKU-R", 1, "商品 R"]])
        service = self.create_service()
        service.load_excel(source_path, wave_name="恢复波次")
        service.start()
        service.scan("SO-300")
        service.scan("SKU-R")
        self.assertTrue(self.state_path.exists())

        restored = self.create_service()

        restored_summary = restored.summary()
        self.assertEqual(restored_summary["wave_count"], 1)
        self.assertEqual(restored_summary["matched_count"], 1)
        self.assertFalse(restored_summary["active"])
        self.assertFalse(restored_summary["paused"])
        self.assertEqual(restored_summary["current_order"], "")

        cleared = restored.clear_all_data()

        self.assertEqual(cleared["wave_count"], 0)
        self.assertFalse(self.state_path.exists())
        self.assertTrue(source_path.exists())

    def test_failed_import_keeps_existing_waves(self):
        valid_path = self.create_excel("valid.xlsx", [["SO-400", "SKU-V", 1, "商品 V"]])
        invalid_path = self.create_excel(
            "invalid.xlsx",
            [["SO-500", "SKU-X"]],
            headers=["无效列一", "无效列二"],
        )
        service = self.create_service()
        loaded = service.load_excel(valid_path, wave_name="有效波次")
        existing_wave_id = loaded["waves"][0]["wave_id"]

        with self.assertRaises(ValueError):
            service.load_excel(invalid_path, wave_name="失败波次")

        summary = service.summary()
        self.assertEqual(summary["wave_count"], 1)
        self.assertEqual(summary["waves"][0]["wave_id"], existing_wave_id)

    def test_export_pending_orders_has_required_columns(self):
        source_path = self.create_excel("pending.xlsx", [["SO-600", "SKU-P", 1, "商品 P"]])
        output_path = self.root / "pending.csv"
        service = self.create_service()
        service.load_excel(source_path, wave_name="待处理波次")
        service.start()
        service.scan("SO-600")
        service.mark_current_order_pending("无 SKU")

        output = service.export_pending_orders(output_path)

        self.assertEqual(Path(output).suffix, ".xlsx")
        workbook = load_workbook(output, read_only=True, data_only=True)
        rows = list(workbook.active.iter_rows(values_only=True))
        workbook.close()
        self.assertEqual(rows[0], ("波次", "出库单号", "原因", "标记时间", "SKU 进度"))
        self.assertEqual(rows[1][0:3], ("待处理波次", "SO-600", "无 SKU"))

    def test_persist_error_keeps_imported_wave_in_memory(self):
        source_path = self.create_excel("persist-error.xlsx", [["SO-700", "SKU-E", 1, "商品 E"]])
        service = ScanCheckService(state_store=FailingSaveStateStore())

        summary = service.load_excel(source_path)

        self.assertEqual(summary["wave_count"], 1)
        self.assertIn("disk unavailable", summary["last_persist_error"])

    def test_clear_failure_preserves_memory_and_returns_error_result(self):
        source_path = self.create_excel("clear-error.xlsx", [["SO-800", "SKU-C", 1, "商品 C"]])
        state_store = FailingClearStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        service.load_excel(source_path, wave_name="不可清空波次")
        service.start()
        service.scan("SO-800")
        service.scan("SKU-C")
        service.mark_current_order_pending("改发投函")
        before = service.summary()

        result = service.clear_all_data()

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["result"], "block")
        self.assertIn("state file locked", result["message"])
        after = service.summary()
        for key in (
            "waves",
            "wave_count",
            "current_wave_id",
            "current_order_key",
            "active",
            "paused",
            "matched_count",
            "pending_order_count",
            "recent_logs",
        ):
            self.assertEqual(after[key], before[key], key)
        self.assertTrue(self.state_path.exists())
        self.assertIn("state file locked", after["last_persist_error"])

    def test_restart_restores_scan_counters_without_counting_manual_confirmation_as_scan(self):
        source_path = self.create_excel("statistics.xlsx", [["SO-900", "SKU-S", 1, "商品 S"]])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-900")
        service.confirm_current_item("SKU-S")

        after_manual = service.summary()
        self.assertEqual(after_manual["total_scans"], 0)
        self.assertEqual(after_manual["passed"], 0)
        self.assertEqual(after_manual["failed"], 0)
        self.assertEqual(after_manual["pass_rate"], 0)
        self.assertEqual(after_manual["matched_count"], 1)

        service.scan("UNKNOWN-SKU")
        before = service.summary()
        self.assertEqual(before["total_scans"], 1)
        self.assertEqual(before["passed"], 0)
        self.assertEqual(before["failed"], 1)
        self.assertEqual(before["pass_rate"], 0)
        self.assertEqual(before["matched_count"], 1)

        restored = self.create_service()
        after = restored.summary()

        self.assertEqual(after["matched_count"], before["matched_count"])
        self.assertEqual(after["total_scans"], before["total_scans"])
        self.assertEqual(after["passed"], before["passed"])
        self.assertEqual(after["failed"], before["failed"])
        self.assertEqual(after["pass_rate"], before["pass_rate"])

    def test_select_wave_clears_current_order(self):
        source_path = self.create_excel("select-wave.xlsx", [["SO-1000", "SKU-W", 1, "商品 W"]])
        service = self.create_service()
        summary = service.load_excel(source_path, wave_name="选择波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-1000")

        result = service.select_wave(wave_id)

        self.assertEqual(result["status"], "wave_selected")
        self.assertEqual(result["summary"]["current_wave_id"], wave_id)
        self.assertEqual(result["summary"]["current_order"], "")

    def test_select_unknown_wave_is_blocked(self):
        service = self.create_service()

        result = service.select_wave("missing-wave")

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["result"], "block")

    def test_wave_summary_counts_completed_and_pending_orders(self):
        source_path = self.create_excel("wave-summary.xlsx", [
            ["SO-1100", "SKU-C", 1, "商品 C"],
            ["SO-1200", "SKU-P", 1, "商品 P"],
            ["SO-1300", "SKU-U", 1, "商品 U"],
        ])
        service = self.create_service()
        summary = service.load_excel(source_path, wave_name="汇总波次")
        service.start()
        service.scan("SO-1100")
        service.confirm_current_item("SKU-C")
        service.scan("SO-1200")
        service.mark_current_order_pending("改发宅急便")

        wave_summary = service.summary()["waves"][0]

        self.assertEqual(wave_summary["completed_order_count"], 1)
        self.assertEqual(wave_summary["pending_order_count"], 1)

    def test_partial_confirmation_reports_remaining_items_without_release(self):
        source_path = self.create_excel("partial.xlsx", [
            ["SO-1400", "SKU-A", 1, "商品 A"],
            ["SO-1400", "SKU-B", 1, "商品 B"],
        ])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-1400")

        result = service.confirm_current_item("SKU-A")

        self.assertFalse(result["release_ready"])
        self.assertIn("仍有 1 件待确认", result["message"])
        self.assertNotIn("可以放行", result["message"])

    def test_pending_order_confirmation_never_reports_release(self):
        source_path = self.create_excel("pending-confirm.xlsx", [
            ["SO-1500", "SKU-A", 1, "商品 A"],
            ["SO-1500", "SKU-B", 1, "商品 B"],
        ])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-1500")
        service.confirm_current_item("SKU-A")

        marked = service.mark_current_order_pending("SKU 被遮挡")
        confirmed = service.confirm_current_item("SKU-B")

        self.assertIn("已标记待处理，不可放行", marked["message"])
        self.assertFalse(confirmed["release_ready"])
        self.assertIn("已标记待处理，不可放行", confirmed["message"])
        self.assertNotIn("可以放行", confirmed["message"])

    def test_manual_confirmation_is_blocked_while_paused_and_recovers_after_resume(self):
        source_path = self.create_excel("paused-confirm.xlsx", [["SO-1600", "SKU-A", 1, "商品 A"]])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-1600")
        service.pause()

        blocked = service.confirm_current_item("SKU-A")

        self.assertEqual(blocked["result"], "block")
        self.assertEqual(blocked["message"], "当前已暂停")
        self.assertEqual(blocked["items"][0]["scanned"], 0)

        service.pause()
        confirmed = service.confirm_current_item("SKU-A")

        self.assertEqual(confirmed["result"], "pass")
        self.assertTrue(confirmed["release_ready"])
        self.assertEqual(confirmed["items"][0]["scanned"], 1)


if __name__ == "__main__":
    unittest.main()
