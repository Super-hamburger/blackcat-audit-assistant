import tempfile
import unittest
from pathlib import Path

from modules.scan_check.co_creation_source import filter_single_item_pending_orders
from modules.scan_check.module import ScanCheckService
from modules.scan_check.state_store import ScanCheckStateStore


class CoCreationSingleItemSourceTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "scan-state.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def create_service(self):
        return ScanCheckService(state_store=ScanCheckStateStore(self.state_path))

    def test_filters_to_one_pending_numeric_order_with_one_sku(self):
        batch = filter_single_item_pending_orders([
            {"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": "1", "状态": "待发货"},
            {"出库单号": "390699098393", "SKU": "SKU-TWO", "数量": 2, "状态": "待发货"},
            {"出库单号": "390699098394", "SKU": "SKU-THREE", "数量": 1, "状态": "已发货"},
            {"出库单号": "390699098395", "SKU": "SKU-A", "数量": 1, "状态": "待发货"},
            {"出库单号": "390699098395", "SKU": "SKU-B", "数量": 1, "状态": "待发货"},
        ])

        self.assertEqual([(row.order_number, row.sku) for row in batch.accepted_rows], [("390699098392", "SKU-ONE")])
        self.assertEqual(
            {(item["order_number"], item["reason"]) for item in batch.excluded_orders},
            {
                ("390699098393", "数量不是 1，仅处理单件订单"),
                ("390699098394", "订单状态不是待发货"),
                ("390699098395", "同一出库单含多条商品记录，仅处理单件订单"),
            },
        )

    def test_service_loads_the_filtered_rows_and_requires_order_then_sku(self):
        service = self.create_service()
        summary = service.load_co_creation_rows(
            [
                {"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": 1, "状态": "待发货", "商品名称": "测试商品"},
                {"出库单号": "390699098395", "SKU": "SKU-A", "数量": 1, "状态": "待发货"},
                {"出库单号": "390699098395", "SKU": "SKU-B", "数量": 1, "状态": "待发货"},
            ],
            start_date="2026-07-31",
            end_date="2026-08-01",
        )

        self.assertEqual(summary["order_count"], 1)
        self.assertEqual(summary["excluded_order_count"], 1)
        self.assertEqual(summary["waves"][0]["source_kind"], "co_creation")
        self.assertEqual(summary["waves"][0]["excluded_order_count"], 1)

        service.start()
        selected = service.scan("390699098392")
        self.assertEqual(selected["status"], "order_selected")
        matched = service.scan("SKU-ONE")
        self.assertEqual(matched["result"], "pass")
        self.assertTrue(matched["release_ready"])

    def test_service_rejects_a_source_with_no_single_item_pending_orders(self):
        service = self.create_service()

        with self.assertRaisesRegex(ValueError, "没有可用的单件待发货订单"):
            service.load_co_creation_rows(
                [{"出库单号": "390699098395", "SKU": "SKU-A", "数量": 2, "状态": "待发货"}],
                start_date="2026-07-31",
                end_date="2026-08-01",
            )

    def test_continued_order_or_multiline_sku_is_never_accepted_as_one_piece(self):
        batch = filter_single_item_pending_orders([
            {"出库单号": "390699098392", "SKU": "SKU-A", "数量": 1, "状态": "待发货"},
            {"出库单号": "", "SKU": "SKU-B", "数量": 1, "状态": "待发货"},
            {"出库单号": "390699098396", "SKU": "SKU-C\nSKU-D", "数量": 1, "状态": "待发货"},
        ])

        self.assertEqual(batch.accepted_rows, ())
        self.assertEqual(
            {(item["order_number"], item["reason"]) for item in batch.excluded_orders},
            {
                ("390699098392", "同一出库单含多条商品记录，仅处理单件订单"),
                ("390699098396", "SKU 单元格包含多条商品记录，仅处理单件订单"),
            },
        )

    def test_co_creation_wave_restores_with_source_and_exclusion_metadata(self):
        first_service = self.create_service()
        first_service.load_co_creation_rows(
            [
                {"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": 1, "状态": "待发货"},
                {"出库单号": "390699098393", "SKU": "SKU-TWO", "数量": 2, "状态": "待发货"},
            ],
            start_date="2026-07-31",
            end_date="2026-08-01",
        )

        restored = self.create_service().summary()

        self.assertEqual(restored["wave_count"], 1)
        self.assertEqual(restored["waves"][0]["source_kind"], "co_creation")
        self.assertEqual(restored["waves"][0]["excluded_order_count"], 1)
