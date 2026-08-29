import json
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


class ToggleFailingSaveStateStore(ScanCheckStateStore):
    def __init__(self, path, fail_saves=False):
        super().__init__(path)
        self.fail_saves = fail_saves

    def save(self, payload):
        if self.fail_saves:
            raise OSError("state file locked")
        super().save(payload)


class FailingSafetyLockStateStore(ToggleFailingSaveStateStore):
    def save_safety_lock(self, reason, state_snapshot, snapshot_trusted=True):
        raise OSError("safety lock unavailable")


class ToggleFailingSafetyLockSaveStateStore(ToggleFailingSaveStateStore):
    def __init__(self, path, fail_saves=False, fail_safety_lock_saves=False):
        super().__init__(path, fail_saves=fail_saves)
        self.fail_safety_lock_saves = fail_safety_lock_saves
        self.save_calls = 0
        self.safety_lock_save_calls = 0

    def save(self, payload):
        self.save_calls += 1
        super().save(payload)

    def save_safety_lock(self, reason, state_snapshot, snapshot_trusted=True):
        self.safety_lock_save_calls += 1
        if self.fail_safety_lock_saves:
            raise OSError("safety lock snapshot cannot be updated")
        super().save_safety_lock(reason, state_snapshot, snapshot_trusted)


class FailingSafetyLockClearStateStore(ToggleFailingSaveStateStore):
    def clear_safety_lock(self):
        raise ValueError("safety lock cannot be removed")


class ValueErrorSaveStateStore(ScanCheckStateStore):
    def save(self, payload):
        raise ValueError("payload cannot be encoded")


class FailingSafetyLockReadStateStore(ScanCheckStateStore):
    def load_safety_lock(self):
        raise UnicodeError("safety lock cannot be decoded")


class FailingSafetyLockReadAndClearStateStore(FailingSafetyLockReadStateStore):
    def clear(self):
        raise OSError("state file cannot be removed")


class ScanCheckMultiWaveTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.state_path = self.root / "runtime" / "scan_check_state.json"
        self.safety_lock_path = self.state_path.with_name("scan_check_state_safety_lock.json")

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

    def add_legacy_wave(self, service, source_path, wave_name):
        legacy_state_path = self.root / "legacy" / f"wave-{len(service.waves)}.json"
        legacy_service = ScanCheckService(
            state_store=ScanCheckStateStore(legacy_state_path)
        )
        legacy_summary = legacy_service.load_excel(source_path, wave_name=wave_name)
        legacy_wave_id = legacy_summary["import_result"]["created_wave_id"]
        service.waves[legacy_wave_id] = legacy_service.waves[legacy_wave_id]
        service.current_wave_id = legacy_wave_id
        service._persist("测试兼容旧版重复波次")
        return legacy_wave_id

    def test_legacy_duplicate_order_number_requires_wave_selection(self):
        first_path = self.create_excel("first.xlsx", [["SO-100", "SKU-A", 1, "商品 A"]])
        second_path = self.create_excel("second.xlsx", [["SO-100", "SKU-B", 1, "商品 B"]])
        service = self.create_service()
        first_summary = service.load_excel(first_path, wave_name="第一波")
        second_wave_id = self.add_legacy_wave(service, second_path, "第二波")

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

    def test_blank_order_cells_continue_the_previous_order_sku_details(self):
        source_path = self.create_excel("continued-order.xlsx", [
            ["SO-CONTINUED", "SKU-A", 1, "商品 A"],
            [None, "SKU-B", 1, "商品 B"],
            [None, "SKU-C", 1, "商品 C"],
        ])
        service = self.create_service()

        summary = service.load_excel(source_path)
        service.start()
        selected = service.scan("SO-CONTINUED")

        self.assertEqual(summary["order_count"], 1)
        self.assertEqual(summary["item_count"], 3)
        self.assertEqual(
            [item["sku"] for item in selected["items"]],
            ["SKU-A", "SKU-B", "SKU-C"],
        )

    def test_blank_order_cell_sku_details_restore_and_remain_confirmable(self):
        source_path = self.create_excel("continued-order-restore.xlsx", [
            ["SO-CONTINUED-RESTORE", "SKU-A", 1, "商品 A"],
            [None, "SKU-B", 1, "商品 B"],
            [None, "SKU-C", 1, "商品 C"],
        ])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-CONTINUED-RESTORE")
        service.confirm_current_item("SKU-A")

        restored = self.create_service()
        self.assertTrue(restored.loaded)
        self.assertEqual(restored.summary()["item_count"], 3)
        restored.start()
        selected = restored.scan("SO-CONTINUED-RESTORE")

        self.assertEqual(
            [(item["sku"], item["scanned"]) for item in selected["items"]],
            [("SKU-A", 1), ("SKU-B", 0), ("SKU-C", 0)],
        )
        self.assertFalse(restored.confirm_current_item("SKU-B")["release_ready"])
        self.assertTrue(restored.confirm_current_item("SKU-C")["release_ready"])

    def test_same_file_imported_twice_ignores_the_second_import(self):
        source_path = self.create_excel("same.xlsx", [["SO-101", "SKU-A", 1, "商品 A"]])
        service = self.create_service()

        first_summary = service.load_excel(source_path)
        second_summary = service.load_excel(source_path)

        waves = service.summary()["waves"]
        self.assertEqual(len(waves), 1)
        self.assertEqual(
            first_summary["import_result"]["created_wave_id"],
            waves[0]["wave_id"],
        )
        self.assertEqual(second_summary["import_result"]["status"], "duplicate_only")
        self.assertFalse(second_summary["import_result"]["wave_created"])
        self.assertEqual(second_summary["import_result"]["imported_order_count"], 0)
        self.assertEqual(
            second_summary["import_result"]["ignored_duplicate_order_count"],
            1,
        )

        service.start()
        selection = service.scan("SO-101")

        self.assertEqual(selection["status"], "order_selected")
        self.assertEqual([item["sku"] for item in selection["items"]], ["SKU-A"])

    def test_manual_confirmation_then_marking_remains_release_eligible(self):
        source_path = self.create_excel("manual.xlsx", [["SO-200", "SKU-M", 1, "商品 M"]])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-200")

        confirmed = service.confirm_current_item("SKU-M")
        pending = service.mark_current_order_pending("SKU 被遮挡")

        self.assertEqual(confirmed["status"], "matched")
        self.assertEqual(pending["status"], "marked_release_ready")
        self.assertTrue(pending["release_ready"])
        self.assertEqual(service.pending_orders()[0]["reason"], "SKU 被遮挡")
        self.assertEqual(service.pending_orders()[0]["sku_progress"], "1/1")
        self.assertEqual(service.pending_orders()[0]["release_status"], "可放行")
        self.assertEqual(service.summary()["direct_release_order_count"], 1)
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
        self.assertEqual(rows[0], ("波次", "出库单号", "原因", "标记时间", "SKU 进度", "放行状态"))
        self.assertEqual(rows[1][0:3], ("待处理波次", "SO-600", "无 SKU"))
        self.assertEqual(rows[1][5], "待确认")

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

        try:
            result = service.clear_all_data()
        except ValueError as error:
            self.fail(f"清空时安全锁删除异常不应逃逸：{error}")

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["result"], "block")
        self.assertTrue(result["persist_failed"])
        self.assertFalse(result["release_ready"])
        self.assertIn("state file locked", result["message"])
        after = service.summary()
        for key in (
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
        self.assertEqual(after["waves"][0]["wave_id"], before["waves"][0]["wave_id"])
        self.assertEqual(after["waves"][0]["matched_count"], before["waves"][0]["matched_count"])
        self.assertEqual(after["waves"][0]["pending_order_count"], before["waves"][0]["pending_order_count"])
        self.assertTrue(self.state_path.exists())
        self.assertTrue(self.safety_lock_path.exists())
        self.assertEqual(after["direct_release_order_count"], 0)
        self.assertEqual(after["current_order_status"], "persist_failed")
        self.assertEqual(after["waves"][0]["completed_order_count"], 0)
        self.assertIn("state file locked", after["last_persist_error"])

        lock_payload = json.loads(self.safety_lock_path.read_text(encoding="utf-8"))
        self.assertIn("本机验单状态清空失败", lock_payload["reason"])
        self.assertTrue(lock_payload["created_at"])
        self.assertIn("state_snapshot", lock_payload)
        self.assertEqual(lock_payload["state_snapshot"]["schema_version"], 1)

        restarted = ScanCheckService(
            state_store=ToggleFailingSaveStateStore(self.state_path, fail_saves=True)
        )
        restarted_summary = restarted.summary()
        self.assertTrue(restarted_summary["persist_failed"])
        self.assertEqual(restarted_summary["direct_release_order_count"], 0)
        self.assertEqual(restarted_summary["waves"][0]["completed_order_count"], 0)
        self.assertIn("不可放行安全锁", restarted_summary["last_persist_error"])

        restarted.start()
        rescanned = restarted.scan("SO-800")
        self.assertEqual(rescanned["status"], "persist_failed")
        self.assertFalse(rescanned["release_ready"])
        self.assertEqual(rescanned["summary"]["direct_release_order_count"], 0)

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
        self.assertEqual(wave_summary["incomplete_order_count"], 1)
        self.assertEqual(
            wave_summary["completed_order_count"]
            + wave_summary["pending_order_count"]
            + wave_summary["incomplete_order_count"],
            wave_summary["order_count"],
        )

    def test_restore_rejects_untrusted_indexes_and_confirmation_counts(self):
        source_path = self.create_excel("damaged-counts.xlsx", [["SO-1110", "SKU-A", 1, "商品 A"]])
        service = self.create_service()
        service.load_excel(source_path)
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        wave = payload["waves"][0]
        wave["matched_row_indexes"] = [-1, 0, 3, "bad"]
        wave["orders"]["SO-1110"]["items"]["SKU-A"]["scanned"] = 9
        wave["pending_row_indexes_by_key"]["SO-1110\u001fSKU-A"] = [-1, 0, 3, "bad"]
        payload.update({"total_scans": 1, "passed": 9, "failed": 4})
        damaged_state = json.dumps(payload, ensure_ascii=False)
        self.state_path.write_text(damaged_state, encoding="utf-8")

        restored = self.create_service()
        summary = restored.summary()

        self.assertFalse(summary["loaded"])
        self.assertEqual(summary["wave_count"], 0)
        self.assertEqual(summary["direct_release_order_count"], 0)
        self.assertIn("恢复失败", summary["last_persist_error"])
        self.assertIn("数据结构不可信", summary["last_persist_error"])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), damaged_state)
        self.assertTrue(source_path.exists())

    def test_restore_rejects_matched_and_pending_index_overlap(self):
        source_path = self.create_excel(
            "overlapping-indexes.xlsx",
            [["SO-OVERLAP", "SKU-A", 1, "商品 A"]],
        )
        service = self.create_service()
        service.load_excel(source_path, wave_name="重叠索引波次")
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        wave = payload["waves"][0]
        wave["matched_row_indexes"] = [0]
        wave["pending_row_indexes_by_key"]["SO-OVERLAP\u001fSKU-A"] = [0]
        damaged_state = json.dumps(payload, ensure_ascii=False)
        self.state_path.write_text(damaged_state, encoding="utf-8")

        restored = self.create_service()
        summary = restored.summary()

        self.assertFalse(summary["loaded"])
        self.assertEqual(summary["wave_count"], 0)
        self.assertEqual(summary["direct_release_order_count"], 0)
        self.assertIn("恢复失败", summary["last_persist_error"])
        self.assertIn("数据结构不可信", summary["last_persist_error"])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), damaged_state)
        self.assertTrue(source_path.exists())

    def test_restore_accepts_valid_index_lists_in_any_order(self):
        source_path = self.create_excel("reordered-indexes.xlsx", [
            ["SO-ORDER", "SKU-A", 1, "商品 A"],
            ["SO-ORDER", "SKU-A", 1, "商品 A"],
            ["SO-ORDER", "SKU-A", 1, "商品 A"],
            ["SO-ORDER", "SKU-A", 1, "商品 A"],
        ])
        service = self.create_service()
        service.load_excel(source_path, wave_name="合法乱序波次")
        service.start()
        service.scan("SO-ORDER")
        service.confirm_current_item("SKU-A")
        service.confirm_current_item("SKU-A")
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        wave = payload["waves"][0]
        wave["matched_row_indexes"] = [1, 0]
        wave["pending_row_indexes_by_key"]["SO-ORDER\u001fSKU-A"] = [3, 2]
        self.state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        restored = self.create_service()
        summary = restored.summary()

        self.assertTrue(summary["loaded"])
        self.assertEqual(summary["matched_count"], 2)
        self.assertEqual(summary["direct_release_order_count"], 0)
        restored_wave = next(iter(restored.waves.values()))
        self.assertEqual(restored_wave.matched_row_indexes, {0, 1})
        self.assertEqual(
            list(restored_wave.pending_row_indexes_by_key[("SO-ORDER", "SKU-A")]),
            [3, 2],
        )

    def test_restore_with_empty_orders_falls_back_to_empty_state_with_chinese_error(self):
        source_path = self.create_excel("empty-orders.xlsx", [["SO-1120", "SKU-A", 1, "商品 A"]])
        service = self.create_service()
        service.load_excel(source_path)
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        payload["waves"][0]["orders"] = {}
        self.state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        restored = self.create_service()
        summary = restored.summary()

        self.assertFalse(summary["loaded"])
        self.assertEqual(summary["wave_count"], 0)
        self.assertIn("恢复失败", summary["last_persist_error"])

    def test_restore_with_wrong_container_types_does_not_crash(self):
        cases = [
            {"schema_version": 1, "waves": "不是列表"},
            {"schema_version": 1, "waves": [{}], "pending_orders": {}},
        ]
        for index, payload in enumerate(cases):
            with self.subTest(index=index):
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                self.state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

                restored = self.create_service()
                summary = restored.summary()

                self.assertFalse(summary["loaded"])
                self.assertEqual(summary["wave_count"], 0)
                self.assertIn("恢复失败", summary["last_persist_error"])

    def test_malformed_json_state_is_ignored_with_visible_chinese_error(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text("{损坏", encoding="utf-8")

        restored = self.create_service()

        self.assertFalse(restored.loaded)
        self.assertIn("恢复失败", restored.summary()["last_persist_error"])

    def test_marked_order_stays_confirmable_after_restart_and_reselection(self):
        source_path = self.create_excel("pending-restart.xlsx", [["SO-1130", "SKU-A", 1, "商品 A"]])
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-1130")
        service.mark_current_order_pending("SKU 被遮挡")

        restored = self.create_service()
        restored.start()
        selected = restored.scan("SO-1130")

        self.assertEqual(selected["status"], "marked_incomplete")
        self.assertFalse(selected["release_ready"])
        self.assertIn("已标记", selected["message"])
        self.assertIn("SKU 被遮挡", selected["message"])
        self.assertEqual(selected["summary"]["current_order_status"], "marked_incomplete")
        self.assertEqual(selected["summary"]["current_order_pending_reason"], "SKU 被遮挡")

    def test_invalid_pending_record_fails_closed_without_deleting_source_files(self):
        source_path = self.create_excel(
            "damaged-pending.xlsx",
            [["SO-1131", "SKU-A", 1, "商品 A"]],
        )
        service = self.create_service()
        summary = service.load_excel(source_path, wave_name="安全恢复波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-1131")
        service.confirm_current_item("SKU-A")
        service.mark_current_order_pending("SKU 被遮挡")

        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        payload["pending_orders"][0]["reason"] = "非法待处理原因"
        damaged_state = json.dumps(payload, ensure_ascii=False)
        self.state_path.write_text(damaged_state, encoding="utf-8")

        restored = self.create_service()
        restored_summary = restored.summary()

        self.assertFalse(restored_summary["loaded"])
        self.assertEqual(restored_summary["wave_count"], 0)
        self.assertEqual(restored_summary["direct_release_order_count"], 0)
        self.assertIn("恢复失败", restored_summary["last_persist_error"])
        self.assertIn("不可信", restored_summary["last_persist_error"])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), damaged_state)
        self.assertTrue(source_path.exists())

        attempts = (
            restored.start(),
            restored.scan("SO-1131"),
            restored.select_wave(wave_id),
        )
        for attempt in attempts:
            with self.subTest(status=attempt["status"]):
                self.assertNotEqual(attempt.get("result"), "pass")
                self.assertFalse(attempt.get("release_ready", False))
                self.assertEqual(
                    attempt["summary"]["direct_release_order_count"],
                    0,
                )
                self.assertIn("恢复失败", attempt["summary"]["last_persist_error"])

    def test_cross_order_confirmed_and_pending_indexes_fail_closed(self):
        source_path = self.create_excel("cross-order-indexes.xlsx", [
            ["SO-A", "SKU-SAME", 1, "商品 A"],
            ["SO-B", "SKU-SAME", 1, "商品 B"],
        ])
        service = self.create_service()
        summary = service.load_excel(source_path, wave_name="跨订单索引波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-A")
        service.confirm_current_item("SKU-SAME")

        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        wave = payload["waves"][0]
        wave["matched_row_indexes"] = [1]
        wave["pending_row_indexes_by_key"]["SO-B\u001fSKU-SAME"] = [0]
        damaged_state = json.dumps(payload, ensure_ascii=False)
        self.state_path.write_text(damaged_state, encoding="utf-8")

        restored = self.create_service()
        restored_summary = restored.summary()

        self.assertFalse(restored_summary["loaded"])
        self.assertEqual(restored_summary["wave_count"], 0)
        self.assertEqual(restored_summary["direct_release_order_count"], 0)
        self.assertIn("恢复失败", restored_summary["last_persist_error"])
        self.assertIn("数据结构不可信", restored_summary["last_persist_error"])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), damaged_state)
        self.assertTrue(source_path.exists())

        for attempt in (
            restored.start(),
            restored.scan("SO-A"),
            restored.select_wave(wave_id),
        ):
            with self.subTest(status=attempt["status"]):
                self.assertNotEqual(attempt.get("result"), "pass")
                self.assertFalse(attempt.get("release_ready", False))
                self.assertEqual(attempt["summary"]["direct_release_order_count"], 0)

    def test_same_order_cross_sku_confirmed_and_pending_indexes_fail_closed(self):
        source_path = self.create_excel("cross-sku-indexes.xlsx", [
            ["SO-SAME", "SKU-A", 1, "商品 A"],
            ["SO-SAME", "SKU-B", 1, "商品 B"],
        ])
        service = self.create_service()
        summary = service.load_excel(source_path, wave_name="跨 SKU 索引波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-SAME")
        service.confirm_current_item("SKU-A")

        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        wave = payload["waves"][0]
        wave["matched_row_indexes"] = [1]
        wave["pending_row_indexes_by_key"]["SO-SAME\u001fSKU-B"] = [0]
        damaged_state = json.dumps(payload, ensure_ascii=False)
        self.state_path.write_text(damaged_state, encoding="utf-8")

        restored = self.create_service()
        restored_summary = restored.summary()

        self.assertFalse(restored_summary["loaded"])
        self.assertEqual(restored_summary["wave_count"], 0)
        self.assertEqual(restored_summary["direct_release_order_count"], 0)
        self.assertIn("恢复失败", restored_summary["last_persist_error"])
        self.assertIn("数据结构不可信", restored_summary["last_persist_error"])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), damaged_state)
        self.assertTrue(source_path.exists())

        for attempt in (
            restored.start(),
            restored.scan("SO-SAME"),
            restored.select_wave(wave_id),
        ):
            with self.subTest(status=attempt["status"]):
                self.assertNotEqual(attempt.get("result"), "pass")
                self.assertFalse(attempt.get("release_ready", False))
                self.assertEqual(attempt["summary"]["direct_release_order_count"], 0)

    def test_state_changing_actions_report_persist_failure_and_never_release(self):
        actions = ("confirm", "mark_pending", "select_wave", "select_order")
        for index, action in enumerate(actions):
            with self.subTest(action=action):
                source_path = self.create_excel(
                    f"persist-action-{index}.xlsx",
                    [[f"SO-{index}", f"SKU-{index}", 1, f"商品 {index}"]],
                )
                state_store = ToggleFailingSaveStateStore(
                    self.root / "runtime" / f"persist-action-{index}.json"
                )
                service = ScanCheckService(state_store=state_store)
                summary = service.load_excel(source_path, wave_name=f"保存失败波次 {index}")
                wave_id = summary["waves"][0]["wave_id"]
                service.start()
                if action != "select_order":
                    service.scan(f"SO-{index}")
                state_store.fail_saves = True

                if action == "confirm":
                    result = service.confirm_current_item(f"SKU-{index}")
                elif action == "mark_pending":
                    result = service.mark_current_order_pending("SKU 被遮挡")
                elif action == "select_wave":
                    result = service.select_wave(wave_id)
                else:
                    result = service.scan(f"SO-{index}")

                self.assertEqual(result["status"], "persist_failed")
                self.assertEqual(result["result"], "block")
                self.assertFalse(result["release_ready"])
                self.assertTrue(result["persist_failed"])
                self.assertIn("本机验单状态保存失败", result["message"])
                self.assertTrue(result["summary"]["persist_failed"])
                self.assertEqual(result["summary"]["direct_release_order_count"], 0)

    def test_successful_persist_after_failure_restores_release_eligibility(self):
        source_path = self.create_excel(
            "persist-recovery.xlsx",
            [["SO-RECOVER", "SKU-RECOVER", 1, "恢复商品"]],
        )
        state_store = ToggleFailingSaveStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        summary = service.load_excel(source_path, wave_name="持久化恢复波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-RECOVER")
        state_store.fail_saves = True

        failed = service.confirm_current_item("SKU-RECOVER")

        self.assertTrue(failed["persist_failed"])
        self.assertFalse(failed["release_ready"])
        self.assertEqual(failed["summary"]["direct_release_order_count"], 0)
        self.assertEqual(failed["summary"]["current_order_status"], "persist_failed")
        self.assertEqual(failed["summary"]["waves"][0]["completed_order_count"], 0)

        state_store.fail_saves = False
        still_locked = service.select_wave(wave_id)

        self.assertTrue(still_locked["persist_failed"])
        self.assertEqual(still_locked["summary"]["direct_release_order_count"], 0)
        self.assertTrue(self.safety_lock_path.exists())

        self.assertTrue(hasattr(service, "retry_persist_state"))
        recovered = service.retry_persist_state()

        self.assertEqual(recovered["status"], "persist_recovered")
        self.assertFalse(recovered["persist_failed"])
        self.assertEqual(recovered["summary"]["last_persist_error"], "")
        self.assertEqual(recovered["summary"]["direct_release_order_count"], 1)
        self.assertFalse(self.safety_lock_path.exists())

        restarted = ScanCheckService(state_store=ScanCheckStateStore(self.state_path))
        self.assertEqual(restarted.summary()["direct_release_order_count"], 1)
        self.assertFalse(restarted.summary()["persist_failed"])

    def test_pending_save_failure_lock_survives_restart_until_full_state_is_saved(self):
        source_path = self.create_excel(
            "pending-save-restart.xlsx",
            [["SO-PENDING-SAVE", "SKU-PENDING-SAVE", 1, "待处理恢复商品"]],
        )
        state_store = ToggleFailingSaveStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        summary = service.load_excel(source_path, wave_name="待处理保存失败波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-PENDING-SAVE")
        completed = service.confirm_current_item("SKU-PENDING-SAVE")
        self.assertTrue(completed["release_ready"])

        state_before_failure = self.state_path.read_text(encoding="utf-8")
        state_store.fail_saves = True
        failed = service.mark_current_order_pending("SKU 被遮挡")

        self.assertEqual(failed["status"], "persist_failed")
        self.assertEqual(failed["result"], "block")
        self.assertFalse(failed["release_ready"])
        self.assertTrue(failed["persist_failed"])
        self.assertEqual(failed["summary"]["direct_release_order_count"], 0)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), state_before_failure)
        self.assertTrue(self.safety_lock_path.exists())

        lock_payload = json.loads(self.safety_lock_path.read_text(encoding="utf-8"))
        self.assertIn("state_snapshot", lock_payload)
        self.assertEqual(
            lock_payload["state_snapshot"]["pending_orders"][0]["reason"],
            "SKU 被遮挡",
        )

        restarted_store = ToggleFailingSaveStateStore(self.state_path)
        restarted = ScanCheckService(state_store=restarted_store)
        restarted_summary = restarted.summary()
        self.assertTrue(restarted_summary["persist_failed"])
        self.assertEqual(restarted_summary["direct_release_order_count"], 0)
        self.assertEqual(restarted_summary["waves"][0]["completed_order_count"], 0)
        self.assertEqual(restarted_summary["pending_order_count"], 1)
        self.assertIn("SKU 被遮挡", restarted_summary["last_persist_error"])

        restarted.start()
        rescanned = restarted.scan("SO-PENDING-SAVE")
        self.assertEqual(rescanned["status"], "persist_failed")
        self.assertFalse(rescanned["release_ready"])
        self.assertEqual(rescanned["summary"]["direct_release_order_count"], 0)
        self.assertEqual(rescanned["summary"]["pending_order_count"], 1)
        self.assertTrue(self.safety_lock_path.exists())

        reselected = restarted.select_wave(wave_id)
        self.assertEqual(reselected["status"], "persist_failed")
        self.assertFalse(reselected["release_ready"])
        self.assertEqual(reselected["summary"]["pending_order_count"], 1)
        self.assertEqual(reselected["summary"]["direct_release_order_count"], 0)
        self.assertTrue(self.safety_lock_path.exists())

        self.assertTrue(hasattr(restarted, "retry_persist_state"))
        recovered = restarted.retry_persist_state()

        self.assertFalse(recovered["persist_failed"])
        self.assertEqual(recovered["summary"]["pending_order_count"], 1)
        self.assertEqual(recovered["summary"]["direct_release_order_count"], 1)
        self.assertFalse(self.safety_lock_path.exists())

        final_restart = self.create_service()
        final_summary = final_restart.summary()
        self.assertFalse(final_summary["persist_failed"])
        self.assertEqual(final_summary["pending_order_count"], 1)
        self.assertEqual(final_summary["direct_release_order_count"], 1)
        final_restart.start()
        selected = final_restart.scan("SO-PENDING-SAVE")
        self.assertEqual(selected["status"], "marked_release_ready")
        self.assertTrue(selected["release_ready"])
        self.assertIn("SKU 被遮挡", selected["message"])

    def test_confirmation_failure_with_sku_named_marking_action_stays_untrusted(self):
        source_path = self.create_excel(
            "confirmation-action-name.xlsx",
            [["SO-ACTION-NAME", "标记订单", 1, "安全锁商品"]],
        )
        state_store = ToggleFailingSaveStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        service.load_excel(source_path)
        service.start()
        service.scan("SO-ACTION-NAME")
        state_store.fail_saves = True

        failed = service.confirm_current_item("标记订单")

        self.assertTrue(failed["persist_failed"])
        lock_payload = json.loads(self.safety_lock_path.read_text(encoding="utf-8"))
        self.assertIsNot(
            lock_payload["state_snapshot"].get("_safety_retry_allowed_when_release_eligible"),
            True,
        )

        restarted = ScanCheckService(
            state_store=ToggleFailingSaveStateStore(self.state_path)
        )
        recovered = restarted.retry_persist_state()

        self.assertTrue(recovered["persist_failed"])
        self.assertIn("无法可信恢复", recovered["message"])

    def test_locked_mutations_do_not_change_or_write_an_old_incomplete_snapshot(self):
        source_path = self.create_excel(
            "locked-incomplete-snapshot.xlsx",
            [["SO-LOCKED", "SKU-LOCKED", 1, "锁期未完成商品"]],
        )
        state_store = ToggleFailingSafetyLockSaveStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        summary = service.load_excel(source_path, wave_name="锁期未完成波次")
        wave_id = summary["waves"][0]["wave_id"]
        service.start()
        service.scan("SO-LOCKED")

        state_store.fail_saves = True
        first_failure = service.scan("WRONG-SKU")
        self.assertTrue(first_failure["persist_failed"])
        self.assertEqual(first_failure["summary"]["matched_count"], 0)
        old_main = self.state_path.read_text(encoding="utf-8")
        old_lock = self.safety_lock_path.read_text(encoding="utf-8")
        old_summary = service.summary()
        old_save_calls = state_store.save_calls
        old_lock_save_calls = state_store.safety_lock_save_calls

        state_store.fail_saves = False
        state_store.fail_safety_lock_saves = True
        blocked_actions = (
            service.start,
            service.pause,
            lambda: service.load_excel(source_path, wave_name="禁止追加波次"),
            lambda: service.scan("SKU-LOCKED"),
            lambda: service.select_wave_for_current_order(wave_id),
            lambda: service.select_wave(wave_id),
            service.cancel_wave_selection,
            lambda: service.confirm_current_item("SKU-LOCKED"),
            lambda: service.mark_current_order_pending("SKU 被遮挡"),
        )
        for action in blocked_actions:
            with self.subTest(action=action):
                blocked = action()
                self.assertEqual(blocked["status"], "persist_failed")
                self.assertEqual(blocked["result"], "block")
                self.assertFalse(blocked["release_ready"])
                self.assertIn("保存失败，请先重试保存或清空数据", blocked["message"])
                self.assertEqual(service.summary(), old_summary)
                self.assertEqual(self.state_path.read_text(encoding="utf-8"), old_main)
                self.assertEqual(self.safety_lock_path.read_text(encoding="utf-8"), old_lock)
                self.assertEqual(state_store.save_calls, old_save_calls)
                self.assertEqual(state_store.safety_lock_save_calls, old_lock_save_calls)

        restarted = self.create_service()
        self.assertTrue(restarted.summary()["persist_failed"])
        self.assertEqual(restarted.summary()["matched_count"], 0)
        blocked_confirmation = restarted.confirm_current_item("SKU-LOCKED")
        self.assertEqual(blocked_confirmation["result"], "block")
        self.assertFalse(blocked_confirmation["release_ready"])

        retry = restarted.retry_persist_state()
        self.assertEqual(retry["status"], "persist_recovered")
        self.assertFalse(retry["persist_failed"])
        self.assertEqual(retry["summary"]["matched_count"], 0)
        restarted.start()
        restarted.scan("SO-LOCKED")
        completed = restarted.confirm_current_item("SKU-LOCKED")
        self.assertTrue(completed["release_ready"])
        self.assertEqual(completed["summary"]["pending_order_count"], 0)

    def test_serialization_exceptions_fail_closed_and_write_untrusted_lock(self):
        from unittest.mock import patch

        for index, error in enumerate(
            (
                TypeError("state is not serializable"),
                ValueError("state value is invalid"),
                AttributeError("state record has no dictionary"),
            )
        ):
            with self.subTest(error_type=type(error).__name__):
                state_path = self.root / "runtime" / f"serialize-{index}.json"
                lock_path = state_path.with_name(f"{state_path.stem}_safety_lock.json")
                source_path = self.create_excel(
                    f"serialize-{index}.xlsx",
                    [[f"SO-SERIALIZE-{index}", f"SKU-SERIALIZE-{index}", 1, "序列化异常商品"]],
                )
                service = ScanCheckService(state_store=ScanCheckStateStore(state_path))

                with patch.object(service, "_serialize_state", side_effect=error):
                    try:
                        summary = service.load_excel(source_path)
                    except type(error) as escaped:
                        self.fail(f"{type(error).__name__} 不应逃逸：{escaped}")

                self.assertTrue(summary["persist_failed"])
                self.assertEqual(summary["direct_release_order_count"], 0)
                self.assertIn("状态序列化失败", summary["last_persist_error"])
                self.assertTrue(lock_path.exists())
                lock_payload = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertFalse(lock_payload["snapshot_trusted"])
                self.assertEqual(lock_payload["state_snapshot"], {})

                restarted = ScanCheckService(state_store=ScanCheckStateStore(state_path))
                retry = restarted.retry_persist_state()
                self.assertTrue(retry["persist_failed"])
                self.assertEqual(retry["result"], "block")
                self.assertFalse(retry["release_ready"])

    def test_safety_lock_write_failure_is_reported_without_unlocking_memory(self):
        source_path = self.create_excel(
            "lock-write-failure.xlsx",
            [["SO-LOCK-WRITE", "SKU-LOCK-WRITE", 1, "锁写失败商品"]],
        )
        state_store = FailingSafetyLockStateStore(self.state_path, fail_saves=True)
        service = ScanCheckService(state_store=state_store)

        summary = service.load_excel(source_path)

        self.assertTrue(summary["persist_failed"])
        self.assertEqual(summary["direct_release_order_count"], 0)
        self.assertIn("本机验单状态保存失败", summary["last_persist_error"])
        self.assertIn("不可放行安全锁写入失败", summary["last_persist_error"])
        self.assertIn("safety lock unavailable", summary["last_persist_error"])

    def test_safety_lock_clear_failure_does_not_report_persist_success(self):
        source_path = self.create_excel(
            "lock-clear-failure.xlsx",
            [["SO-LOCK-CLEAR", "SKU-LOCK-CLEAR", 1, "锁删失败商品"]],
        )
        state_store = FailingSafetyLockClearStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        service.load_excel(source_path)
        service.start()
        service.scan("SO-LOCK-CLEAR")
        state_store.fail_saves = True
        service.confirm_current_item("SKU-LOCK-CLEAR")
        state_store.fail_saves = False

        self.assertTrue(hasattr(service, "retry_persist_state"))
        try:
            result = service.retry_persist_state()
        except ValueError as error:
            self.fail(f"安全锁清除异常不应逃逸：{error}")

        self.assertEqual(result["status"], "persist_failed")
        self.assertEqual(result["result"], "block")
        self.assertFalse(result["release_ready"])
        self.assertTrue(result["persist_failed"])
        self.assertEqual(result["summary"]["direct_release_order_count"], 0)
        self.assertIn("不可放行安全锁清除失败", result["message"])
        self.assertTrue(self.safety_lock_path.exists())

    def test_value_error_during_main_save_is_fail_closed_and_snapshotted(self):
        source_path = self.create_excel(
            "value-error-save.xlsx",
            [["SO-VALUE-ERROR", "SKU-VALUE-ERROR", 1, "编码失败商品"]],
        )
        service = ScanCheckService(state_store=ValueErrorSaveStateStore(self.state_path))

        try:
            summary = service.load_excel(source_path)
        except ValueError as error:
            self.fail(f"主状态 ValueError 不应逃逸：{error}")

        self.assertTrue(summary["persist_failed"])
        self.assertEqual(summary["direct_release_order_count"], 0)
        self.assertIn("payload cannot be encoded", summary["last_persist_error"])
        payload = json.loads(self.safety_lock_path.read_text(encoding="utf-8"))
        self.assertEqual(
            payload["state_snapshot"]["waves"][0]["orders"]["SO-VALUE-ERROR"]["order_number"],
            "SO-VALUE-ERROR",
        )

    def test_unreadable_safety_lock_never_unlocks_old_completed_state(self):
        source_path = self.create_excel(
            "unreadable-lock.xlsx",
            [["SO-UNREADABLE", "SKU-UNREADABLE", 1, "不可读锁商品"]],
        )
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-UNREADABLE")
        service.confirm_current_item("SKU-UNREADABLE")

        restarted = ScanCheckService(
            state_store=FailingSafetyLockReadStateStore(self.state_path)
        )
        summary = restarted.summary()

        self.assertTrue(summary["persist_failed"])
        self.assertEqual(summary["direct_release_order_count"], 0)
        self.assertIn("安全锁读取失败", summary["last_persist_error"])

        restarted.start()
        rescanned = restarted.scan("SO-UNREADABLE")
        self.assertEqual(rescanned["status"], "persist_failed")
        self.assertFalse(rescanned["release_ready"])
        self.assertEqual(rescanned["summary"]["direct_release_order_count"], 0)

        self.assertTrue(hasattr(restarted, "retry_persist_state"))
        retry = restarted.retry_persist_state()
        self.assertEqual(retry["status"], "persist_failed")
        self.assertFalse(retry["release_ready"])
        self.assertTrue(retry["persist_failed"])
        self.assertIn("无法可信恢复", retry["message"])

    def test_safety_lock_stat_permission_error_is_fail_closed(self):
        source_path = self.create_excel(
            "lock-stat-error.xlsx",
            [["SO-LOCK-STAT", "SKU-LOCK-STAT", 1, "锁权限商品"]],
        )
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-LOCK-STAT")
        service.confirm_current_item("SKU-LOCK-STAT")
        original_stat = Path.stat

        def fail_safety_lock_stat(path, *args, **kwargs):
            if path == self.safety_lock_path:
                raise PermissionError("safety lock permission denied")
            return original_stat(path, *args, **kwargs)

        from unittest.mock import patch
        with patch("pathlib.Path.stat", new=fail_safety_lock_stat):
            restarted = self.create_service()

        summary = restarted.summary()
        self.assertTrue(summary["persist_failed"])
        self.assertEqual(summary["direct_release_order_count"], 0)
        self.assertIn("安全锁读取失败", summary["last_persist_error"])
        self.assertIn("permission denied", summary["last_persist_error"])

    def test_clear_lock_delete_failure_restores_snapshot_after_main_state_is_gone(self):
        source_path = self.create_excel(
            "clear-lock-delete-failure.xlsx",
            [["SO-CLEAR-LOCK", "SKU-CLEAR-LOCK", 1, "清锁失败商品"]],
        )
        state_store = FailingSafetyLockClearStateStore(self.state_path)
        service = ScanCheckService(state_store=state_store)
        service.load_excel(source_path)
        service.start()
        service.scan("SO-CLEAR-LOCK")
        service.mark_current_order_pending("SKU 被遮挡")

        try:
            result = service.clear_all_data()
        except ValueError as error:
            self.fail(f"清空时安全锁删除异常不应逃逸：{error}")

        self.assertEqual(result["result"], "block")
        self.assertTrue(result["persist_failed"])
        self.assertFalse(result["release_ready"])
        self.assertFalse(self.state_path.exists())
        self.assertTrue(self.safety_lock_path.exists())
        self.assertEqual(result["summary"]["pending_order_count"], 1)
        self.assertIn("主状态已清空", result["message"])
        self.assertIn("安全锁快照仍保留", result["message"])

        restarted = self.create_service()
        summary = restarted.summary()
        self.assertTrue(summary["persist_failed"])
        self.assertEqual(summary["pending_order_count"], 1)
        self.assertEqual(summary["direct_release_order_count"], 0)

        cleared = restarted.clear_all_data()
        self.assertFalse(cleared["persist_failed"])
        self.assertEqual(cleared["wave_count"], 0)
        self.assertFalse(self.safety_lock_path.exists())

    def test_failed_clear_does_not_promote_untrusted_old_state_to_retryable_snapshot(self):
        source_path = self.create_excel(
            "untrusted-clear-failure.xlsx",
            [["SO-UNTRUSTED-CLEAR", "SKU-UNTRUSTED-CLEAR", 1, "不可信清空商品"]],
        )
        service = self.create_service()
        service.load_excel(source_path)
        service.start()
        service.scan("SO-UNTRUSTED-CLEAR")
        service.confirm_current_item("SKU-UNTRUSTED-CLEAR")

        untrusted = ScanCheckService(
            state_store=FailingSafetyLockReadAndClearStateStore(self.state_path)
        )
        failed = untrusted.clear_all_data()

        self.assertTrue(failed["persist_failed"])
        self.assertEqual(failed["summary"]["direct_release_order_count"], 0)
        lock_payload = json.loads(self.safety_lock_path.read_text(encoding="utf-8"))
        self.assertFalse(lock_payload["snapshot_trusted"])

        restarted = self.create_service()
        self.assertTrue(restarted.summary()["persist_failed"])
        self.assertEqual(restarted.summary()["direct_release_order_count"], 0)
        retry = restarted.retry_persist_state()
        self.assertTrue(retry["persist_failed"])
        self.assertFalse(retry["release_ready"])
        self.assertIn("无法可信恢复", retry["message"])

    def test_restart_restores_selected_wave_without_starting_session(self):
        first_path = self.create_excel("selected-first.xlsx", [["SO-1132", "SKU-A", 1, "商品 A"]])
        second_path = self.create_excel("selected-second.xlsx", [["SO-1133", "SKU-B", 1, "商品 B"]])
        service = self.create_service()
        first_summary = service.load_excel(first_path, wave_name="第一波")
        first_wave_id = first_summary["waves"][0]["wave_id"]
        service.load_excel(second_path, wave_name="第二波")
        service.select_wave(first_wave_id)

        restored = self.create_service()
        summary = restored.summary()

        self.assertEqual(summary["current_wave_id"], first_wave_id)
        self.assertFalse(summary["active"])
        self.assertFalse(summary["paused"])
        self.assertEqual(summary["current_order"], "")

    def test_invalid_restored_current_wave_is_cleared_with_chinese_repair_notice(self):
        source_path = self.create_excel("invalid-wave.xlsx", [["SO-1134", "SKU-A", 1, "商品 A"]])
        service = self.create_service()
        service.load_excel(source_path)
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        payload["current_wave_id"] = "missing-wave"
        self.state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        restored = self.create_service()
        summary = restored.summary()

        self.assertTrue(summary["loaded"])
        self.assertEqual(summary["current_wave_id"], "")
        self.assertIn("当前波次", summary["last_persist_error"])
        self.assertIn("安全清空", summary["last_persist_error"])

    def test_unique_order_selection_log_is_persisted_immediately(self):
        source_path = self.create_excel("selection-log.xlsx", [["SO-1135", "SKU-A", 1, "商品 A"]])
        service = self.create_service()
        service.load_excel(source_path, wave_name="选单日志波次")
        service.start()
        selected = service.scan("SO-1135")
        self.assertEqual(selected["status"], "order_selected")

        restored = self.create_service()

        self.assertTrue(any(
            log.get("order_number") == "SO-1135" and "选中出库单" in log.get("result", "")
            for log in restored.summary()["recent_logs"]
        ))

    def test_legacy_duplicate_order_wave_selection_log_is_persisted_immediately(self):
        first_path = self.create_excel("duplicate-first.xlsx", [["SO-1136", "SKU-A", 1, "商品 A"]])
        second_path = self.create_excel("duplicate-second.xlsx", [["SO-1136", "SKU-B", 1, "商品 B"]])
        service = self.create_service()
        service.load_excel(first_path, wave_name="重复第一波")
        second_wave_id = self.add_legacy_wave(service, second_path, "重复第二波")
        service.start()
        selection = service.scan("SO-1136")
        self.assertEqual(selection["status"], "wave_selection_required")
        service.select_wave_for_current_order(second_wave_id)

        restored = self.create_service()
        summary = restored.summary()

        self.assertEqual(summary["current_wave_id"], second_wave_id)
        self.assertTrue(any(
            log.get("order_number") == "SO-1136" and "重复第二波" in log.get("result", "")
            for log in summary["recent_logs"]
        ))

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

    def test_marked_order_can_release_after_all_skus_are_confirmed(self):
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

        self.assertIn("已标记", marked["message"])
        self.assertTrue(confirmed["release_ready"])
        self.assertIn("SKU 被遮挡", confirmed["message"])
        self.assertIn("可以放行", confirmed["message"])
        self.assertEqual(confirmed["summary"]["pending_order_count"], 1)
        self.assertEqual(confirmed["summary"]["direct_release_order_count"], 1)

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
