import unittest
from datetime import date

from modules.scan_check.co_creation_browser import (
    CoCreationPageReadError,
    CoCreationPageSnapshot,
    select_recent_two_day_records,
)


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
