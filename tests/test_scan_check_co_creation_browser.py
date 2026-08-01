import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from modules.scan_check.co_creation_browser import (
    CoCreationBrowserSession,
    CoCreationPageReadError,
    CoCreationPageSnapshot,
    select_recent_two_day_records,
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
    def test_uses_only_a_table_that_visibly_has_the_requested_two_dates(self):
        ignored = CoCreationPageSnapshot.from_payload({
            "visible_dates": ["2026-07-30", "2026-07-31"],
            "records": [{"出库单号": "old", "SKU": "OLD"}],
        })
        expected = CoCreationPageSnapshot.from_payload({
            "visible_dates": ["2026-07-31", "2026-08-01"],
            "records": [{"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": "1", "状态": "待发货"}],
        })

        records = select_recent_two_day_records(
            [ignored, expected], date(2026, 7, 31), date(2026, 8, 1)
        )

        self.assertEqual(records, [dict(expected.records[0])])

    def test_rejects_when_the_visible_date_range_does_not_match(self):
        snapshot = CoCreationPageSnapshot.from_payload({
            "visible_dates": ["2026-07-30", "2026-07-31"],
            "records": [{"出库单号": "390699098392"}],
        })

        with self.assertRaisesRegex(CoCreationPageReadError, "日期范围"):
            select_recent_two_day_records([snapshot], date(2026, 7, 31), date(2026, 8, 1))

    def test_reads_every_page_by_clicking_only_the_next_page_control(self):
        payloads = [
            {
                "table_found": True,
                "visible_dates": ["2026-07-31", "2026-08-01"],
                "pagination": {"current_page": page, "total_pages": 3, "total_records": 897},
                "records": [{"出库单号": f"3906990983{page}", "SKU": f"SKU-{page}", "数量": "1", "状态": "待发货"}],
            }
            for page in range(1, 4)
        ]
        page = FakePaginationPage(payloads)
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = page

        records = session.read_recent_two_days(date(2026, 7, 31), date(2026, 8, 1))

        self.assertEqual([record["SKU"] for record in records], ["SKU-1", "SKU-2", "SKU-3"])
        self.assertEqual(page.frames[0].next_clicks, 2)
        self.assertEqual(session.last_read_page_count, 3)

    def test_refuses_to_read_from_the_second_page_to_avoid_a_partial_import(self):
        page = FakePaginationPage([{
            "table_found": True,
            "visible_dates": ["2026-07-31", "2026-08-01"],
            "pagination": {"current_page": 2, "total_pages": 3, "total_records": 897},
            "records": [{"出库单号": "390699098392", "SKU": "SKU-ONE", "数量": "1", "状态": "待发货"}],
        }])
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = page

        with self.assertRaisesRegex(CoCreationPageReadError, "第一页"):
            session.read_recent_two_days(date(2026, 7, 31), date(2026, 8, 1))

    def test_navigation_reuses_only_the_pending_shipping_list_and_date_query(self):
        session = CoCreationBrowserSession()
        session._context = object()
        session._page = object()
        expected_frame = object()
        session._find_order_table_frame = MagicMock(return_value=expected_frame)
        with patch.object(
            session,
            "_apply_recent_date_query",
            return_value=True,
        ) as apply_query:
            result = session.navigate_to_pending_shipping(
                date(2026, 7, 31), date(2026, 8, 1)
            )

        self.assertTrue(result.reached_pending_shipping)
        self.assertTrue(result.date_query_triggered)
        apply_query.assert_called_once_with(
            expected_frame, date(2026, 7, 31), date(2026, 8, 1)
        )
