import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from modules.scan_check.module import ScanCheckService
from modules.scan_check.state_store import ScanCheckStateStore


class ToggleFailingSaveStateStore(ScanCheckStateStore):
    def __init__(self, path):
        super().__init__(path)
        self.fail_saves = False

    def save(self, payload):
        if self.fail_saves:
            raise OSError("state file locked")
        super().save(payload)


class ScanCheckImportDedupTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.state_path = self.root / "runtime" / "scan_check_state.json"
        self.safety_lock_path = self.state_path.with_name(
            "scan_check_state_safety_lock.json"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def create_excel(self, name, rows):
        path = self.root / name
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["出库单号", "SKU", "数量", "商品名称"])
        for row in rows:
            sheet.append(row)
        workbook.save(path)
        workbook.close()
        return path

    def create_service(self, state_store=None):
        return ScanCheckService(
            state_store=state_store or ScanCheckStateStore(self.state_path)
        )

    @staticmethod
    def co_creation_row(order_number, sku, *, quantity=1, status="待发货"):
        return {
            "出库单号": order_number,
            "SKU": sku,
            "数量": quantity,
            "商品名称": f"商品 {sku}",
            "状态": status,
        }

    def load_co_creation(self, service, rows):
        return service.load_co_creation_rows(rows)

    def assert_import_result(self, summary, **expected):
        result = summary["import_result"]
        for key, value in expected.items():
            self.assertEqual(result[key], value, key)
        return result

    def test_excel_duplicate_only_keeps_existing_state_and_progress_unchanged(self):
        original_path = self.create_excel(
            "original.xlsx",
            [
                ["SO 100", "SKU-A", 1, "商品 A"],
                [None, "SKU-B", 1, "商品 B"],
            ],
        )
        duplicate_path = self.create_excel(
            "duplicate.xlsx",
            [
                [" so100 ", "SKU-X", 1, "重复商品 X"],
                ["S O 1 0 0", "SKU-Y", 1, "重复商品 Y"],
            ],
        )
        service = self.create_service()
        service.load_excel(original_path)
        service.start()
        service.scan("so100")
        service.scan("SKU-A")
        before = service.summary()

        duplicate_summary = service.load_excel(duplicate_path)

        self.assert_import_result(
            duplicate_summary,
            source_kind="excel",
            status="duplicate_only",
            wave_created=False,
            imported_order_count=0,
            imported_sku_count=0,
            imported_row_count=0,
            ignored_duplicate_order_count=1,
            ignored_duplicate_row_count=2,
        )
        unchanged_summary = dict(duplicate_summary)
        unchanged_summary.pop("import_result")
        self.assertEqual(unchanged_summary, before)
        self.assertEqual(before["progress_percent"], 50)
        self.assertEqual(before["matched_count"], 1)

    def test_excel_partial_duplicate_imports_only_new_whole_order_with_all_skus(self):
        original_path = self.create_excel(
            "existing.xlsx",
            [["100001", "SKU-OLD", 1, "旧商品"]],
        )
        mixed_path = self.create_excel(
            "mixed.xlsx",
            [
                [" 1 0 0 0 0 1 ", "SKU-DUP", 1, "重复单商品"],
                ["200002", "SKU-NEW-A", 1, "新商品 A"],
                [None, "SKU-NEW-B", 1, "新商品 B"],
            ],
        )
        service = self.create_service()
        service.load_excel(original_path)

        summary = service.load_excel(mixed_path)

        result = self.assert_import_result(
            summary,
            source_kind="excel",
            status="partial",
            wave_created=True,
            imported_order_count=1,
            imported_sku_count=2,
            imported_row_count=2,
            ignored_duplicate_order_count=1,
            ignored_duplicate_row_count=1,
        )
        wave = service.waves[result["created_wave_id"]]
        self.assertEqual(set(wave.orders), {"200002"})
        self.assertEqual(
            set(wave.orders["200002"]["items"]),
            {"SKU-NEW-A", "SKU-NEW-B"},
        )
        self.assertEqual(len(wave.eligible_rows), 2)
        self.assertEqual(summary["wave_count"], 2)
        self.assertEqual(summary["order_count"], 2)

    def test_excel_then_co_creation_deduplicates_across_sources(self):
        excel_path = self.create_excel(
            "excel-first.xlsx",
            [[310001, "SKU-EXCEL", 1, "Excel 商品"]],
        )
        service = self.create_service()
        service.load_excel(excel_path)

        summary = self.load_co_creation(
            service,
            [
                self.co_creation_row("310001", "SKU-DUP"),
                self.co_creation_row("310002", "SKU-CO-NEW"),
            ],
        )

        result = self.assert_import_result(
            summary,
            source_kind="co_creation",
            status="partial",
            imported_order_count=1,
            imported_row_count=1,
            ignored_duplicate_order_count=1,
            ignored_duplicate_row_count=1,
        )
        wave = service.waves[result["created_wave_id"]]
        self.assertEqual(set(wave.orders), {"310002"})
        self.assertEqual(summary["wave_count"], 2)

    def test_co_creation_then_excel_deduplicates_across_sources(self):
        service = self.create_service()
        self.load_co_creation(
            service,
            [self.co_creation_row("320001", "SKU-CO")],
        )
        excel_path = self.create_excel(
            "excel-second.xlsx",
            [
                [320001, "SKU-DUP", 1, "重复 Excel 商品"],
                [320002, "SKU-EXCEL-NEW", 1, "新 Excel 商品"],
            ],
        )

        summary = service.load_excel(excel_path)

        result = self.assert_import_result(
            summary,
            source_kind="excel",
            status="partial",
            imported_order_count=1,
            imported_row_count=1,
            ignored_duplicate_order_count=1,
            ignored_duplicate_row_count=1,
        )
        wave = service.waves[result["created_wave_id"]]
        self.assertEqual(set(wave.orders), {"320002"})
        self.assertEqual(summary["wave_count"], 2)

    def test_restart_restores_imported_orders_used_for_deduplication(self):
        original_path = self.create_excel(
            "before-restart.xlsx",
            [["Order 900", "SKU-ORIGINAL", 1, "重启前商品"]],
        )
        duplicate_path = self.create_excel(
            "after-restart.xlsx",
            [[" order900 ", "SKU-DUP", 1, "重启后重复商品"]],
        )
        service = self.create_service()
        service.load_excel(original_path)

        restarted = self.create_service()
        before = restarted.summary()
        summary = restarted.load_excel(duplicate_path)

        self.assert_import_result(
            summary,
            status="duplicate_only",
            wave_created=False,
            imported_order_count=0,
            ignored_duplicate_order_count=1,
            ignored_duplicate_row_count=1,
        )
        unchanged_summary = dict(summary)
        unchanged_summary.pop("import_result")
        self.assertEqual(unchanged_summary, before)
        self.assertEqual(summary["wave_count"], 1)

    def test_clear_all_data_allows_same_order_to_be_imported_again(self):
        source_path = self.create_excel(
            "clear-and-reimport.xlsx",
            [["330001", "SKU-CLEAR", 1, "清空测试商品"]],
        )
        service = self.create_service()
        service.load_excel(source_path)

        cleared = service.clear_all_data()
        reimported = service.load_excel(source_path)

        self.assertEqual(cleared["wave_count"], 0)
        self.assertFalse(cleared["loaded"])
        self.assert_import_result(
            reimported,
            status="created",
            wave_created=True,
            imported_order_count=1,
            ignored_duplicate_order_count=0,
            ignored_duplicate_row_count=0,
        )
        self.assertEqual(reimported["wave_count"], 1)
        self.assertEqual(reimported["order_count"], 1)

    def test_co_creation_duplicate_only_counts_rule_exclusions_separately(self):
        service = self.create_service()
        self.load_co_creation(
            service,
            [self.co_creation_row("340001", "SKU-ORIGINAL")],
        )
        before = service.summary()

        summary = self.load_co_creation(
            service,
            [
                self.co_creation_row("340001", "SKU-DUP"),
                self.co_creation_row("340002", "SKU-EXCLUDED", quantity=2),
            ],
        )

        self.assert_import_result(
            summary,
            source_kind="co_creation",
            status="duplicate_only",
            wave_created=False,
            source_order_count=1,
            imported_order_count=0,
            imported_row_count=0,
            ignored_duplicate_order_count=1,
            ignored_duplicate_row_count=1,
            excluded_order_count=1,
        )
        unchanged_summary = dict(summary)
        unchanged_summary.pop("import_result")
        self.assertEqual(unchanged_summary, before)

    def test_persistence_lock_blocks_duplicate_imports_from_both_sources(self):
        source_path = self.create_excel(
            "locked.xlsx",
            [["350001", "SKU-LOCKED", 1, "安全锁商品"]],
        )
        state_store = ToggleFailingSaveStateStore(self.state_path)
        service = self.create_service(state_store)
        service.load_excel(source_path)
        service.start()
        state_store.fail_saves = True
        failed = service.scan("350001")
        self.assertTrue(failed["persist_failed"])
        self.assertTrue(self.safety_lock_path.exists())
        before = service.summary()
        main_state_before = self.state_path.read_bytes()
        safety_lock_before = self.safety_lock_path.read_bytes()

        attempts = (
            ("excel", lambda: service.load_excel(source_path)),
            (
                "co_creation",
                lambda: self.load_co_creation(
                    service,
                    [self.co_creation_row("350001", "SKU-DUP")],
                ),
            ),
        )
        for source_kind, attempt in attempts:
            with self.subTest(source_kind=source_kind):
                blocked = attempt()
                self.assertEqual(blocked["status"], "persist_failed")
                self.assertEqual(blocked["result"], "block")
                self.assertFalse(blocked["release_ready"])
                self.assertNotIn("import_result", blocked)
                self.assertEqual(blocked["summary"], before)
                self.assertEqual(service.summary(), before)
                self.assertEqual(self.state_path.read_bytes(), main_state_before)
                self.assertEqual(self.safety_lock_path.read_bytes(), safety_lock_before)


if __name__ == "__main__":
    unittest.main()
