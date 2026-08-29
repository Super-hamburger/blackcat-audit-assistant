import unittest
from unittest.mock import MagicMock

from modules.scan_check.co_creation_browser import (
    CoCreationBrowserSession,
    CoCreationPageReadError,
    CoCreationPageSnapshot,
    select_current_query_records,
)


class FakePaginationPage:
    def __init__(self, payloads):
        self.payloads = payloads
        self.current_index = 0
        self.frames = [FakePaginationFrame(self)]

    def wait_for_timeout(self, _milliseconds):
        return None


class FakePaginationFrame:
    def __init__(self, page):
        self.page = page
        self.next_clicks = 0

    def evaluate(self, script):
        if "next.click" in script:
            if self.page.current_index >= len(self.page.payloads) - 1:
                return False
            self.next_clicks += 1
            self.page.current_index += 1
            return True
        return self.page.payloads[self.page.current_index]


class CoCreationBrowserSnapshotTest(unittest.TestCase):
    def test_reads_a_table_with_any_visible_date_range(self):
        ignored = CoCreationPageSnapshot.from_payload({
            "visible_dates": ["2026-08-29", "2026-08-30"],
        })
        expected = CoCreationPageSnapshot.from_payload({
            "visible_dates": ["2025-01-01", "2026-08-30"],
            "records": [{"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": "1", "状态": "待发货"}],
        })

        records = select_current_query_records([ignored, expected])

        self.assertEqual(records, [dict(expected.records[0])])

    def test_reads_a_table_when_no_visible_dates_are_present(self):
        snapshot = CoCreationPageSnapshot.from_payload({
            "records": [{"出库单号": "390699098392"}],
        })

        self.assertEqual(
            select_current_query_records([snapshot]),
            [{"出库单号": "390699098392"}],
        )

    def test_rejects_when_no_order_table_is_available(self):
        with self.assertRaisesRegex(CoCreationPageReadError, "未找到可读取"):
            select_current_query_records([CoCreationPageSnapshot.from_payload({})])

    def test_reads_every_page_by_clicking_only_the_next_page_control(self):
        payloads = [
            {
                "table_found": True,
                "pagination": {"current_page": page, "total_pages": 3, "total_records": 897},
                "records": [{"出库单号": f"3906990983{page}", "SKU": f"SKU-{page}", "数量": "1", "状态": "待发货"}],
            }
            for page in range(1, 4)
        ]
        page = FakePaginationPage(payloads)
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = page

        records = session.read_current_query()

        self.assertEqual([record["SKU"] for record in records], ["SKU-1", "SKU-2", "SKU-3"])
        self.assertEqual(page.frames[0].next_clicks, 2)
        self.assertEqual(session.last_read_page_count, 3)

    def test_refuses_to_read_from_the_second_page_to_avoid_a_partial_import(self):
        page = FakePaginationPage([{
            "table_found": True,
            "pagination": {"current_page": 2, "total_pages": 3, "total_records": 897},
            "records": [{"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": "1", "状态": "待发货"}],
        }])
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = page

        with self.assertRaisesRegex(CoCreationPageReadError, "第一页"):
            session.read_current_query()

    def test_stops_if_total_pages_change_while_reading(self):
        page = FakePaginationPage([
            {
                "table_found": True,
                "pagination": {"current_page": 1, "total_pages": 3, "total_records": 897},
                "records": [{"出库单号": "390699098391", "SKU": "SKU-1"}],
            },
            {
                "table_found": True,
                "pagination": {"current_page": 2, "total_pages": 4, "total_records": 898},
                "records": [{"出库单号": "390699098392", "SKU": "SKU-2"}],
            },
        ])
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = page

        with self.assertRaisesRegex(CoCreationPageReadError, "页数发生变化"):
            session.read_current_query()
        self.assertEqual(page.frames[0].next_clicks, 1)
        self.assertEqual(session.last_read_page_count, 0)

    def test_navigation_reaches_pending_shipping_without_changing_query(self):
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = object()
        expected_frame = MagicMock()
        session._find_order_table_frame = MagicMock(return_value=expected_frame)
        result = session.navigate_to_pending_shipping()

        self.assertTrue(result.reached_pending_shipping)
        expected_frame.evaluate.assert_not_called()
