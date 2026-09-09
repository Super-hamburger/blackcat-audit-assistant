import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from openpyxl import Workbook, load_workbook

from modules.file_paste.converter import (
    ConversionCancelled,
    ConversionControl,
    ConversionError,
    MAX_OUTPUT_ROWS,
    MARK_ADDRESS_OVERFLOW,
    MARK_QUANTITY_ISSUE,
    NEW_BLACKCAT_HEADERS,
    ONE_PIECE_HEADERS,
    ONE_PIECE_REQUIRED_HEADERS,
    OrderSetMismatchError,
    UploadConverter,
    WORKBOOK_ROLE_NEW_BLACKCAT,
    WORKBOOK_ROLE_ONE_PIECE,
    WORKBOOK_ROLE_YAMATO_SENDER,
    YAMATO_SENDER_HEADERS,
    chunk_records,
    clone_template_row,
    detect_workbook_role,
    make_pdf_label_marker,
    resolve_file_paste_sources,
    set_text,
    split_records_by_sku_kind,
    write_order_mismatch_report,
)
from modules.file_paste.template import load_upload_template


def color_suffix(fill):
    return (fill.fgColor.rgb or "")[-6:]


class UploadConverterTest(unittest.TestCase):
    def create_workbook(self, path, headers, rows):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(headers)
        for row in rows:
            sheet.append([row.get(header, "") for header in headers])
        workbook.save(path)

    def create_sender_source_for(self, source_path, sender_rows=None, suffix="sender"):
        source_book = load_workbook(source_path, data_only=True)
        try:
            sheet = source_book.active
            headers = [cell.value for cell in sheet[1]]
            header_map = {header: index for index, header in enumerate(headers) if header}
            if not all(header in header_map for header in ONE_PIECE_HEADERS):
                return None
            if sender_rows is None:
                sender_rows = []
                for row in sheet.iter_rows(min_row=2, values_only=True):
                    values = {
                        header: row[index]
                        for header, index in header_map.items()
                    }
                    if values.get("参考单号"):
                        sender_rows.append({
                            "お客様管理番号(内部ID)": values.get("参考单号"),
                            "お届け先電話番号": values.get("收件电话"),
                            "お届け先郵便番号": values.get("收件邮编"),
                            "お届け先名": values.get("收件人"),
                            "ご依頼主電話番号": "08000000001",
                        })
        finally:
            source_book.close()

        sender_path = Path(source_path).with_name(f"{Path(source_path).stem}-{suffix}.xlsx")
        self.create_workbook(sender_path, YAMATO_SENDER_HEADERS, sender_rows)
        return sender_path

    def convert(self, source_path, output_dir, **kwargs):
        if "sender_source_path" not in kwargs:
            sender_source_path = self.create_sender_source_for(source_path)
            if sender_source_path:
                kwargs["sender_source_path"] = sender_source_path
        return UploadConverter().convert(source_path, output_dir, **kwargs)

    def convert_and_load(self, source_path, temp_dir):
        result = self.convert(source_path, Path(temp_dir), open_after=False)
        workbook = load_workbook(result["output_path"])
        return result, workbook.active

    @staticmethod
    def output_references(path):
        workbook = load_workbook(path, data_only=True)
        try:
            return [
                row[0]
                for row in workbook.active.iter_rows(min_row=2, values_only=True)
                if row[0]
            ]
        finally:
            workbook.close()

    def convert_and_load_one_piece(self, rows):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)
            result, sheet = self.convert_and_load(source_path, temp_dir)
            values = [[cell.value for cell in row] for row in sheet.iter_rows()]
            fills = {
                coordinate: color_suffix(sheet[coordinate].fill)
                for coordinate in ("AD2", "O2")
            }
        return result, values, fills

    def convert_and_load_blackcat(self, row):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "blackcat.xlsx"
            headers = NEW_BLACKCAT_HEADERS + ["备注"]
            self.create_workbook(source_path, headers, [row])
            result, sheet = self.convert_and_load(source_path, temp_dir)
            values = [[cell.value for cell in line] for line in sheet.iter_rows()]
            fills = {"B2": color_suffix(sheet["B2"].fill)}
        return result, values, fills

    def one_piece_row(
        self, reference, sku, quantity, shelf, address="芝公園1-2-3", shipping_method="宅急便"
    ):
        return {
            "参考单号": reference,
            "SKU": sku,
            "数量": quantity,
            "货架": shelf,
            "运输方式": shipping_method,
            "收件人": "山田太郎",
            "收件电话": "0312345678",
            "州": "東京都",
            "城市": "港区",
            "地址": address,
            "地址2": "101号室",
            "收件公司": "",
            "收件邮编": "1050011",
            "客户编号": "12029",
        }

    @staticmethod
    def sender_row(one_piece_row, requester_phone="08000000001"):
        return {
            "お客様管理番号(内部ID)": one_piece_row["参考单号"],
            "お届け先電話番号": one_piece_row["收件电话"],
            "お届け先郵便番号": one_piece_row["收件邮编"],
            "お届け先名": one_piece_row["收件人"],
            "ご依頼主電話番号": requester_phone,
        }

    def test_file_selection_auto_detects_reversed_main_and_sender_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            sender_path = Path(temp_dir) / "sender.xlsx"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [row])
            self.create_workbook(
                sender_path,
                YAMATO_SENDER_HEADERS,
                [self.sender_row(row)],
            )

            selection = resolve_file_paste_sources([sender_path, source_path])
            source_role = detect_workbook_role(source_path)
            sender_role = detect_workbook_role(sender_path)

        self.assertEqual(selection["source_path"], str(source_path.resolve()))
        self.assertEqual(selection["sender_source_path"], str(sender_path.resolve()))
        self.assertEqual(source_role, WORKBOOK_ROLE_ONE_PIECE)
        self.assertEqual(sender_role, WORKBOOK_ROLE_YAMATO_SENDER)

    def test_file_selection_allows_a_single_new_blackcat_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "blackcat.xlsx"
            self.create_workbook(source_path, NEW_BLACKCAT_HEADERS, [])

            selection = resolve_file_paste_sources([source_path])

            self.assertEqual(detect_workbook_role(source_path), WORKBOOK_ROLE_NEW_BLACKCAT)
            self.assertEqual(selection["source_path"], str(source_path.resolve()))
            self.assertIsNone(selection["sender_source_path"])

    def test_file_selection_rejects_missing_duplicate_or_incompatible_roles(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            main_one = Path(temp_dir) / "main-one.xlsx"
            main_two = Path(temp_dir) / "main-two.xlsx"
            sender = Path(temp_dir) / "sender.xlsx"
            blackcat = Path(temp_dir) / "blackcat.xlsx"
            unknown = Path(temp_dir) / "unknown.xlsx"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            main_headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(main_one, main_headers, [row])
            self.create_workbook(main_two, main_headers, [row])
            self.create_workbook(sender, YAMATO_SENDER_HEADERS, [self.sender_row(row)])
            self.create_workbook(blackcat, NEW_BLACKCAT_HEADERS, [])
            self.create_workbook(unknown, ["unknown"], [])

            cases = [
                ([main_one], "还需要同时选择"),
                ([sender], "不能单独生成"),
                ([main_one, main_one], "重复选择"),
                ([main_one, main_two], "组合不正确"),
                ([blackcat, sender], "组合不正确"),
                ([main_one, sender, blackcat], "最多选择两份"),
                ([unknown], "无法识别 Excel 类型"),
            ]
            for paths, message in cases:
                with self.subTest(message=message):
                    with self.assertRaisesRegex(ConversionError, message):
                        resolve_file_paste_sources(paths)

    def test_one_piece_role_requires_and_checks_all_business_critical_headers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            incomplete_path = Path(temp_dir) / "incomplete-one-piece.xlsx"
            duplicate_path = Path(temp_dir) / "duplicate-shelf.xlsx"
            self.create_workbook(incomplete_path, ONE_PIECE_HEADERS, [])
            self.create_workbook(
                duplicate_path,
                ONE_PIECE_REQUIRED_HEADERS + ["货架"],
                [],
            )

            with self.assertRaisesRegex(ConversionError, "无法识别 Excel 类型"):
                detect_workbook_role(incomplete_path)
            with self.assertRaisesRegex(ConversionError, "必需表头重复"):
                detect_workbook_role(duplicate_path)

    def test_converter_accepts_reversed_main_and_sender_arguments(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [row])
            sender_path = self.create_sender_source_for(source_path)

            result = UploadConverter().convert(
                sender_path,
                Path(temp_dir) / "output",
                open_after=False,
                sender_source_path=source_path,
            )
            workbook = load_workbook(result["output_path"], data_only=True)
            try:
                requester_phone = workbook.active["T2"].value
            finally:
                workbook.close()

        self.assertEqual(result["source_type"], "一件代发表格")
        self.assertEqual(result["phone_merge_count"], 1)
        self.assertEqual(requester_phone, "08000000001")

    def test_make_pdf_label_marker_uses_fixed_format(self):
        self.assertEqual(
            make_pdf_label_marker("1-3-2-1", "12029", "REF-1"),
            "LP[1-3-2-1/12029]",
        )

    def test_complete_sheet_writes_marker_to_ab_and_keeps_item_text_in_ad(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            rows = [
                {**self.one_piece_row("REF-ONE", "SKU-ONE", 1, "1-3-2-1"), "客户编号": "12029"},
                {**self.one_piece_row("REF-MANY", "SKU-MANY", 2, "1-3-2-2"), "客户编号": "12029"},
            ]
            self.create_workbook(source_path, headers, rows)
            result = self.convert(source_path, Path(temp_dir), open_after=False)
            complete_book = load_workbook(result["output_paths"][2], data_only=True)
            try:
                ab_values = [complete_book.active[f"AB{row}"].value for row in (2, 3)]
                ac_values = [complete_book.active[f"AC{row}"].value for row in (2, 3)]
                ad_values = [complete_book.active[f"AD{row}"].value for row in (2, 3)]
            finally:
                complete_book.close()

        self.assertEqual(ab_values, ["LP[1-3-2-1/12029]", "1-3-2-2"])
        self.assertEqual(ac_values, [None, None])
        self.assertEqual(ad_values, ["SKU-ONE*1", "SKU-MANY*2"])

    def test_one_piece_requires_a_sender_phone_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [self.one_piece_row("REF-1", "SKU-1", 1, "1-1")]
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)

            with self.assertRaisesRegex(ConversionError, "还需要同时选择"):
                UploadConverter().convert(source_path, output_dir, open_after=False)

            self.assertFalse(output_dir.exists())

    def test_one_piece_matches_requester_phone_by_reference_before_sorting(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            rows = [
                self.one_piece_row("REF-C", "SKU-C", 1, "3-1"),
                self.one_piece_row("REF-A", "SKU-A", 1, "1-1"),
                self.one_piece_row("REF-B", "SKU-B", 1, "2-1"),
            ]
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)
            expected = {
                "REF-A": "08000000001",
                "REF-B": "08000000002",
                "REF-C": "08000000003",
            }
            sender_rows = [
                self.sender_row(rows[2], expected["REF-B"]),
                self.sender_row(rows[0], expected["REF-C"]),
                self.sender_row(rows[1], expected["REF-A"]),
            ]
            sender_path = self.create_sender_source_for(source_path, sender_rows)

            result = UploadConverter().convert(
                source_path,
                Path(temp_dir) / "output",
                open_after=False,
                sender_source_path=sender_path,
            )
            workbook = load_workbook(result["output_paths"][0], data_only=True)
            try:
                sheet = workbook.active
                references = [sheet[f"A{row}"].value for row in range(2, 5)]
                actual = {
                    sheet[f"A{row}"].value: sheet[f"T{row}"].value
                    for row in range(2, 5)
                }
                formats = [sheet[f"T{row}"].number_format for row in range(2, 5)]
            finally:
                workbook.close()

        self.assertEqual(references, ["REF-A", "REF-B", "REF-C"])
        self.assertEqual(actual, expected)
        self.assertEqual(formats, ["@", "@", "@"])
        self.assertEqual(result["phone_merge_count"], 3)

    def test_sender_source_requires_the_same_unique_order_keys(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [self.one_piece_row("REF-1", "SKU-1", 1, "1-1")]
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)

            mismatch = self.sender_row(rows[0])
            mismatch["お客様管理番号(内部ID)"] = "OTHER-REF"
            sender_path = self.create_sender_source_for(source_path, [mismatch])
            with self.assertRaisesRegex(ConversionError, "数据不一致明细已导出"):
                UploadConverter().convert(
                    source_path,
                    output_dir,
                    open_after=False,
                    sender_source_path=sender_path,
                )

            reports = list(output_dir.glob("数据不一致明细_*.xlsx"))
            self.assertEqual(len(reports), 1)
            report_book = load_workbook(reports[0], data_only=True)
            try:
                primary_only = report_book["一件代发表未匹配"]
                sender_only = report_book["黑猫辅助表未匹配"]
                self.assertEqual(primary_only["B2"].value, "REF-1")
                self.assertEqual(sender_only["B2"].value, "OTHER-REF")
            finally:
                report_book.close()

            duplicate_path = self.create_sender_source_for(
                source_path,
                [self.sender_row(rows[0]), self.sender_row(rows[0])],
                suffix="duplicate-sender",
            )
            duplicate_output_dir = Path(temp_dir) / "duplicate-output"
            with self.assertRaisesRegex(ConversionError, "黑猫辅助表未匹配 1 条"):
                UploadConverter().convert(
                    source_path,
                    duplicate_output_dir,
                    open_after=False,
                    sender_source_path=duplicate_path,
                )

            duplicate_reports = list(
                duplicate_output_dir.glob("数据不一致明细_*.xlsx")
            )
            self.assertEqual(len(duplicate_reports), 1)
            duplicate_report = load_workbook(duplicate_reports[0], data_only=True)
            try:
                self.assertEqual(
                    duplicate_report["黑猫辅助表未匹配"]["B2"].value,
                    "REF-1",
                )
            finally:
                duplicate_report.close()

    def test_equal_duplicate_keys_still_stop_without_generating_upload_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [row, row])
            sender_path = self.create_sender_source_for(
                source_path,
                [self.sender_row(row), self.sender_row(row)],
            )

            with self.assertRaisesRegex(ConversionError, "重复订单键"):
                UploadConverter().convert(
                    source_path,
                    output_dir,
                    open_after=False,
                    sender_source_path=sender_path,
                )

            self.assertEqual(list(output_dir.iterdir()), [])

    def test_text_writer_preserves_formula_like_values_as_plain_text(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "text.xlsx"
            workbook = Workbook()
            try:
                set_text(workbook.active, "A1", "=1+1")
                workbook.save(output_path)
            finally:
                workbook.close()

            saved_book = load_workbook(output_path, data_only=False)
            try:
                cell = saved_book.active["A1"]
                self.assertEqual(cell.value, "=1+1")
                self.assertEqual(cell.data_type, "s")
                self.assertEqual(cell.number_format, "@")
            finally:
                saved_book.close()

    def test_different_row_counts_stop_and_export_only_the_unmatched_orders(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [
                self.one_piece_row(
                    f"REF-{index:03d}",
                    f"SKU-{index:03d}",
                    1,
                    f"1-{index}",
                )
                for index in range(1, 56)
            ]
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)
            sender_path = self.create_sender_source_for(
                source_path,
                [self.sender_row(row) for row in rows[:53]],
            )

            with self.assertRaisesRegex(
                ConversionError,
                "一件代发表 55 条，黑猫辅助表 53 条",
            ):
                UploadConverter().convert(
                    source_path,
                    output_dir,
                    open_after=False,
                    sender_source_path=sender_path,
                )

            reports = list(output_dir.glob("数据不一致明细_*.xlsx"))
            self.assertEqual(len(reports), 1)
            self.assertEqual(list(output_dir.glob("黑猫上传表_*")), [])
            report_book = load_workbook(reports[0], data_only=True)
            try:
                summary_values = {
                    row[0]: row[1]
                    for row in report_book["对比说明"].iter_rows(
                        min_row=2,
                        values_only=True,
                    )
                }
                primary_only = report_book["一件代发表未匹配"]
                sender_only = report_book["黑猫辅助表未匹配"]
                self.assertEqual(summary_values["一件代发表数据量"], "55")
                self.assertEqual(summary_values["黑猫辅助表数据量"], "53")
                self.assertEqual(primary_only.max_row, 3)
                self.assertEqual(primary_only["B2"].value, "REF-054")
                self.assertEqual(primary_only["B3"].value, "REF-055")
                self.assertEqual(primary_only["F2"].value, "SKU-054")
                self.assertEqual(sender_only.max_row, 1)
            finally:
                report_book.close()

    def test_more_sender_orders_export_only_the_sender_difference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [
                self.one_piece_row("REF-1", "SKU-1", 1, "1-1"),
                self.one_piece_row("REF-2", "SKU-2", 1, "1-2"),
            ]
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)
            extra_row = self.one_piece_row("REF-3", "SKU-3", 1, "1-3")
            sender_path = self.create_sender_source_for(
                source_path,
                [
                    self.sender_row(rows[0]),
                    self.sender_row(rows[1]),
                    self.sender_row(extra_row),
                ],
            )

            with self.assertRaisesRegex(
                ConversionError,
                "一件代发表 2 条，黑猫辅助表 3 条",
            ):
                UploadConverter().convert(
                    sender_path,
                    output_dir,
                    open_after=False,
                    sender_source_path=source_path,
                )

            reports = list(output_dir.glob("数据不一致明细_*.xlsx"))
            self.assertEqual(len(reports), 1)
            report_book = load_workbook(reports[0], data_only=True)
            try:
                primary_only = report_book["一件代发表未匹配"]
                sender_only = report_book["黑猫辅助表未匹配"]
                self.assertEqual(primary_only.max_row, 1)
                self.assertEqual(sender_only.max_row, 2)
                self.assertEqual(sender_only["B2"].value, "REF-3")
            finally:
                report_book.close()

    def test_empty_sender_table_exports_all_main_orders_as_the_difference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            sender_path = Path(temp_dir) / "sender.xlsx"
            output_dir = Path(temp_dir) / "output"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [row])
            self.create_workbook(sender_path, YAMATO_SENDER_HEADERS, [])

            with self.assertRaisesRegex(
                ConversionError,
                "一件代发表 1 条，黑猫辅助表 0 条",
            ):
                UploadConverter().convert(
                    source_path,
                    output_dir,
                    open_after=False,
                    sender_source_path=sender_path,
                )

            reports = list(output_dir.glob("数据不一致明细_*.xlsx"))
            self.assertEqual(len(reports), 1)
            report_book = load_workbook(reports[0], data_only=True)
            try:
                self.assertEqual(
                    report_book["一件代发表未匹配"]["B2"].value,
                    "REF-1",
                )
                self.assertEqual(report_book["黑猫辅助表未匹配"].max_row, 1)
            finally:
                report_book.close()

    def test_mismatch_report_keeps_formula_like_values_as_plain_text(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mismatch = OrderSetMismatchError(
                "mismatch",
                [{
                    "source_row": 2,
                    "reference": "=1+1",
                    "recipient": "=HYPERLINK(\"https://example.invalid\",\"x\")",
                }],
                [],
                1,
                0,
            )
            report_path = write_order_mismatch_report(
                mismatch,
                Path(temp_dir),
                Path(temp_dir) / "=source.xlsx",
                Path(temp_dir) / "sender.xlsx",
            )
            report_book = load_workbook(report_path, data_only=False)
            try:
                summary = report_book["对比说明"]
                primary_only = report_book["一件代发表未匹配"]
                self.assertEqual(summary["B4"].value, "=source.xlsx")
                self.assertEqual(summary["B4"].data_type, "s")
                self.assertEqual(primary_only["B2"].value, "=1+1")
                self.assertEqual(primary_only["B2"].data_type, "s")
                self.assertEqual(primary_only["C2"].data_type, "s")
            finally:
                report_book.close()

            self.assertEqual(list(Path(temp_dir).glob(".*.tmp.xlsx")), [])

    def test_sender_source_accepts_capacity_truncation_and_preserves_full_names(self):
        cases = [
            ("試" * 11 + " " + "験" * 4 + "所", "試" * 11 + " " + "験" * 4),
            ("試" * 4 + " " + "験" * 11 + "ん", "試" * 4 + " " + "験" * 11),
            ("試" * 16 + "験", "試" * 16),
            ("A" * 32 + "B", "A" * 32),
            ("試" * 15 + "AB" + "験", "試" * 15 + "AB"),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            rows = []
            sender_rows = []
            expected = {}
            for index, (full_name, sender_name) in enumerate(cases, 1):
                row = self.one_piece_row(f"REF-{index}", "SKU-1", 1, f"1-{index}")
                row["收件人"] = full_name
                rows.append(row)
                sender = self.sender_row(row, f"0800000000{index}")
                sender["お届け先名"] = sender_name
                sender_rows.append(sender)
                expected[row["参考单号"]] = (full_name, sender["ご依頼主電話番号"])
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)
            sender_path = self.create_sender_source_for(source_path, list(reversed(sender_rows)))
            result = UploadConverter().convert(
                source_path, Path(temp_dir) / "output", open_after=False,
                sender_source_path=sender_path,
            )
            self.assertEqual(result["row_count"], len(cases))
            self.assertEqual(result["phone_merge_count"], len(cases))
            for output_path in result["output_paths"]:
                with self.subTest(output=Path(output_path).name):
                    book = load_workbook(output_path, data_only=True)
                    try:
                        actual = {
                            values[0]: (values[15], values[19])
                            for values in book.active.iter_rows(min_row=2, values_only=True)
                            if values[0]
                        }
                        self.assertEqual(actual, expected)
                    finally:
                        book.close()

    def test_sender_source_rejects_unproven_name_prefixes(self):
        cases = [
            ("試" * 17, "試" * 15),
            ("試" * 18, "試" * 17),
            ("試" * 17, "試" * 15 + "別"),
            ("試" * 16, "試" * 17),
            ("試" * 16, "試" * 15),
            ("A" * 33, "A" * 16),
            ("A" * 33, "A" * 31),
            ("試" * 15 + "ABZ", "試" * 15),
            ("試" * 16 + "😀", "試" * 16),
            ("試" * 17, "試" * 8 + " " + "試" * 8),
            ("A" * 31 + "ｶﾞ", "A" * 31 + "ｶ"),
            ("試" * 17, ""),
            ("", "試" * 16),
        ]
        for index, (full_name, sender_name) in enumerate(cases):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as temp_dir:
                source_path = Path(temp_dir) / "one-piece.xlsx"
                output_dir = Path(temp_dir) / "output"
                row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
                row["收件人"] = full_name
                headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
                self.create_workbook(source_path, headers, [row])
                sender = self.sender_row(row)
                sender["お届け先名"] = sender_name
                sender_path = self.create_sender_source_for(source_path, [sender])
                message = "收件人名为空" if not full_name or not sender_name else "收件人名不一致"
                with self.assertRaisesRegex(ConversionError, message):
                    UploadConverter().convert(
                        source_path, output_dir, open_after=False,
                        sender_source_path=sender_path,
                    )
                self.assertEqual(list(output_dir.iterdir()), [])

    def test_sender_source_keeps_other_identity_guards_for_truncated_names(self):
        cases = [
            ("お届け先電話番号", "09000000000", "收件电话不一致"),
            ("お届け先郵便番号", "9999999", "收件邮编不一致"),
            ("ご依頼主電話番号", "", "客服号码为空"),
        ]
        for field, value, message in cases:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp_dir:
                source_path = Path(temp_dir) / "one-piece.xlsx"
                output_dir = Path(temp_dir) / "output"
                row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
                row["收件人"] = "試" * 17
                headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
                self.create_workbook(source_path, headers, [row])
                sender = self.sender_row(row)
                sender["お届け先名"] = "試" * 16
                sender[field] = value
                sender_path = self.create_sender_source_for(source_path, [sender])
                with self.assertRaisesRegex(ConversionError, message):
                    UploadConverter().convert(
                        source_path, output_dir, open_after=False,
                        sender_source_path=sender_path,
                    )
                self.assertEqual(list(output_dir.iterdir()), [])

    def test_sender_source_retains_complete_name_normalization(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            row["收件人"] = "ＡＢＣ　テスト " + "試" * 17
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [row])
            sender = self.sender_row(row)
            sender["お届け先名"] = "ABCﾃｽﾄ" + "試" * 17
            sender_path = self.create_sender_source_for(source_path, [sender])
            result = UploadConverter().convert(
                source_path, Path(temp_dir) / "output", open_after=False,
                sender_source_path=sender_path,
            )
            book = load_workbook(result["output_path"], data_only=True)
            try:
                self.assertEqual(book.active["P2"].value, row["收件人"])
            finally:
                book.close()

    def test_sender_source_rejects_recipient_identity_conflicts(self):
        cases = [
            ("お届け先電話番号", "09000000000", "收件电话不一致"),
            ("お届け先郵便番号", "9999999", "收件邮编不一致"),
            ("お届け先名", "別人", "收件人名不一致"),
        ]
        for field, value, message in cases:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp_dir:
                source_path = Path(temp_dir) / "one-piece.xlsx"
                output_dir = Path(temp_dir) / "output"
                rows = [self.one_piece_row("REF-1", "SKU-1", 1, "1-1")]
                headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
                self.create_workbook(source_path, headers, rows)
                sender_row = self.sender_row(rows[0])
                sender_row[field] = value
                sender_path = self.create_sender_source_for(source_path, [sender_row])

                with self.assertRaisesRegex(ConversionError, message):
                    UploadConverter().convert(
                        source_path,
                        output_dir,
                        open_after=False,
                        sender_source_path=sender_path,
                    )

                self.assertEqual(list(output_dir.iterdir()), [])

    def test_sender_source_rejects_blank_invalid_or_numeric_requester_phone(self):
        cases = ["", "not-a-phone", "0800000000000001", "+81000000001", 8000000001]
        for index, requester_phone in enumerate(cases):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as temp_dir:
                source_path = Path(temp_dir) / "one-piece.xlsx"
                output_dir = Path(temp_dir) / "output"
                rows = [self.one_piece_row("REF-1", "SKU-1", 1, "1-1")]
                headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
                self.create_workbook(source_path, headers, rows)
                sender_path = self.create_sender_source_for(
                    source_path,
                    [self.sender_row(rows[0], requester_phone)],
                )

                with self.assertRaisesRegex(ConversionError, "客服号码为空、不是文本或格式不正确"):
                    UploadConverter().convert(
                        source_path,
                        output_dir,
                        open_after=False,
                        sender_source_path=sender_path,
                    )

                self.assertEqual(list(output_dir.iterdir()), [])

    def test_equal_invalid_recipient_phones_report_format_and_original_rows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            sender_path = Path(temp_dir) / "sender.xlsx"
            output_dir = Path(temp_dir) / "output"
            good = self.one_piece_row("GOOD", "SKU-1", 1, "9-1")
            bad = {**self.one_piece_row("BAD", "SKU-2", 1, "1-1"),
                   "收件电话": "0800000000000001"}
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [good, {}, bad])
            self.create_workbook(sender_path, YAMATO_SENDER_HEADERS,
                                 [self.sender_row(bad), {}, self.sender_row(good)])
            originals = [path.read_bytes() for path in (source_path, sender_path)]

            with self.assertRaises(ConversionError) as caught:
                UploadConverter().convert(source_path, output_dir, open_after=False,
                                          sender_source_path=sender_path)

            message = str(caught.exception)
            self.assertIn("收件电话格式不正确 1 单", message)
            self.assertNotIn("收件电话不一致", message)
            self.assertIn("主表第 4 行（收件电话）", message)
            self.assertIn("辅助表第 2 行（お届け先電話番号）", message)
            self.assertIn("15", message)
            self.assertNotIn("0 开头", message)
            self.assertNotIn("10 或 11 位", message)
            self.assertNotIn(bad["收件电话"], message)
            self.assertEqual(originals, [path.read_bytes() for path in (source_path, sender_path)])
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_recipient_phone_errors_do_not_mislabel_invalid_values_as_mismatch(self):
        cases = [("", "为空"), ("  ", "为空"), (80000000001, "不是文本"),
                 ("0800000000000001", "格式不正确"), ("not-a-phone", "格式不正确"),
                 ("+81000000001", "格式不正确"), ("0800000000A", "格式不正确")]
        for bad_value, category in cases:
            for side in ("main", "sender"):
                with self.subTest(value=bad_value, side=side), tempfile.TemporaryDirectory() as temp_dir:
                    source_path = Path(temp_dir) / "main.xlsx"
                    output_dir = Path(temp_dir) / "output"
                    row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
                    sender = self.sender_row(row)
                    if side == "main":
                        row["收件电话"] = bad_value
                    else:
                        sender["お届け先電話番号"] = bad_value
                    self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [row])
                    sender_path = self.create_sender_source_for(source_path, [sender])
                    with self.assertRaises(ConversionError) as caught:
                        UploadConverter().convert(source_path, output_dir, open_after=False,
                                                  sender_source_path=sender_path)
                    message = str(caught.exception)
                    self.assertIn(f"收件电话{category} 1 单", message)
                    self.assertNotIn("收件电话不一致", message)
                    self.assertIn("主表第 2 行" if side == "main" else "辅助表第 2 行", message)
                    self.assertEqual(list(output_dir.iterdir()), [])

    def test_valid_different_recipient_phones_still_report_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            row = self.one_piece_row("REF-1", "SKU-1", 1, "1-1")
            sender = {**self.sender_row(row), "お届け先電話番号": "08000000001"}
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [row])
            sender_path = self.create_sender_source_for(source_path, [sender])
            with self.assertRaises(ConversionError) as caught:
                UploadConverter().convert(source_path, output_dir, open_after=False,
                                          sender_source_path=sender_path)
            message = str(caught.exception)
            self.assertIn("收件电话不一致 1 单", message)
            self.assertNotIn("收件电话格式不正确", message)
            self.assertIn("主表第 2 行", message)
            self.assertIn("辅助表第 2 行", message)
            self.assertNotIn(row["收件电话"], message)
            self.assertNotIn(sender["お届け先電話番号"], message)
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_equivalent_phone_formats_write_ascii_digits_without_changing_sources(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            row = {**self.one_piece_row("REF-1", "SKU-1", 1, "1-1"),
                   "收件电话": "０８０（００００）－０００１"}
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [row])
            sender_path = self.create_sender_source_for(source_path, [
                {**self.sender_row(row, "０９０（００００）－０００２"),
                 "お届け先電話番号": "080 0000 0001"}])
            originals = [path.read_bytes() for path in (source_path, sender_path)]
            result = UploadConverter().convert(source_path, Path(temp_dir) / "output",
                                               open_after=False, sender_source_path=sender_path)
            self.assertEqual(result["phone_merge_count"], 1)
            for output_path in result["output_paths"]:
                workbook = load_workbook(output_path)
                try:
                    for column, expected in (("I", "08000000001"), ("T", "09000000002")):
                        self.assertEqual(workbook.active[f"{column}2"].value, expected)
                        self.assertEqual(workbook.active[f"{column}2"].data_type, "s")
                        self.assertEqual(workbook.active[f"{column}2"].number_format, "@")
                finally:
                    workbook.close()
            self.assertEqual(originals, [path.read_bytes() for path in (source_path, sender_path)])

    def test_b2_phone_boundaries_preserve_digits_customer_mapping_and_shelf(self):
        cases = [
            ("001234567890", "００１２３４５６７８９０", "１２３４５６７８９０１２",
             "001234567890", "123456789012"),
            ("１２３４５－６７８９０－１２３４５", "12345 67890 12345", "00000-12345-67890",
             "123456789012345", "000001234567890"),
            ("5", "５", "９", "5", "9"),
            ("18000000000", "180 0000 0000", "1800000000", "18000000000", "1800000000"),
            ("123456789012", "1234-5678-9012", "080000000001", "123456789012", "080000000001"),
            ("0", "０", "1", "0", "1"),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            rows = []
            senders = []
            expected = {}
            for index, (primary_phone, delivery_phone, requester_phone, expected_i, expected_t) in enumerate(cases):
                quantity = 1 if index % 2 == 0 else 2
                shelf = f"{len(cases) - index}-1"
                row = {
                    **self.one_piece_row(f"PHONE-FORMAT-{index}", f"SKU-{index}", quantity, shelf),
                    "收件电话": primary_phone,
                }
                rows.append(row)
                senders.append({**self.sender_row(row, requester_phone), "お届け先電話番号": delivery_phone})
                expected[row["参考单号"]] = (
                    expected_i, expected_t, f"LP[{shelf}/12029]" if quantity == 1 else shelf,
                )
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path, list(reversed(senders)))
            originals = [path.read_bytes() for path in (source_path, sender_path)]
            result = UploadConverter().convert(source_path, Path(temp_dir) / "output",
                                               open_after=False, sender_source_path=sender_path)
            self.assertEqual(result["row_count"], len(cases))
            self.assertEqual(result["phone_merge_count"], len(cases))
            self.assertEqual(result["file_count"], 3)
            observed = {}
            complete_copies = 0
            for output_path in result["output_paths"]:
                workbook = load_workbook(output_path)
                try:
                    file_rows = {}
                    for cells in workbook.active.iter_rows(min_row=2):
                        if not cells[0].value:
                            continue
                        reference = cells[0].value
                        actual = (cells[8].value, cells[19].value, cells[27].value)
                        self.assertEqual(actual, expected[reference])
                        for cell in (cells[8], cells[19]):
                            self.assertEqual(cell.data_type, "s")
                            self.assertEqual(cell.number_format, "@")
                            self.assertTrue(cell.value.isascii() and cell.value.isdigit())
                            self.assertGreaterEqual(len(cell.value), 1)
                            self.assertLessEqual(len(cell.value), 15)
                        file_rows[reference] = actual
                    if file_rows == expected:
                        complete_copies += 1
                    observed.update(file_rows)
                finally:
                    workbook.close()
            self.assertEqual(observed, expected)
            self.assertEqual(complete_copies, 1)
            self.assertEqual(originals, [path.read_bytes() for path in (source_path, sender_path)])

    def test_different_twelve_digit_recipient_phones_are_true_mismatches(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            row = {**self.one_piece_row("PHONE-CONFLICT", "SKU-1", 1, "1-1"),
                   "收件电话": "001234567890"}
            sender = {**self.sender_row(row), "お届け先電話番号": "001234567891"}
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [{}, {}, row])
            sender_path = self.create_sender_source_for(source_path, [sender])
            with self.assertRaises(ConversionError) as caught:
                UploadConverter().convert(source_path, output_dir, open_after=False,
                                          sender_source_path=sender_path)
            message = str(caught.exception)
            self.assertIn("收件电话不一致 1 单", message)
            self.assertNotIn("收件电话格式不正确", message)
            self.assertIn("主表第 4 行（收件电话）", message)
            self.assertIn("辅助表第 2 行（お届け先電話番号）", message)
            self.assertNotIn(row["收件电话"], message)
            self.assertNotIn(sender["お届け先電話番号"], message)
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_phone_issues_are_counted_per_order_and_locations_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [{**self.one_piece_row(f"REF-{index}", "SKU-1", 1, "1-1"),
                     "收件电话": "0800000000000001"} for index in range(10)]
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path)
            with self.assertRaises(ConversionError) as caught:
                UploadConverter().convert(source_path, output_dir, open_after=False,
                                          sender_source_path=sender_path)
            message = str(caught.exception)
            self.assertIn("收件电话格式不正确 10 单", message)
            self.assertNotIn("不一致", message)
            self.assertIn("另有 12 处", message)
            self.assertEqual(message.count("行（"), 8)
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_mixed_phone_categories_preserve_independent_errors(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [self.one_piece_row(f"REF-{index}", "SKU-1", 1, "1-1") for index in range(4)]
            rows[0]["收件电话"] = "0800000000000001"
            rows[1]["收件电话"] = ""
            senders = [self.sender_row(row) for row in rows]
            senders[1]["お届け先電話番号"] = 80000000001
            senders[2]["お届け先電話番号"] = "08000000001"
            senders[3]["ご依頼主電話番号"] = ""
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path, senders)
            with self.assertRaises(ConversionError) as caught:
                UploadConverter().convert(source_path, output_dir, open_after=False,
                                          sender_source_path=sender_path)
            message = str(caught.exception)
            for category in ("为空", "不是文本", "格式不正确", "不一致"):
                self.assertIn(f"收件电话{category} 1 单", message)
            self.assertIn("客服号码为空、不是文本或格式不正确 1 单", message)
            self.assertIn("辅助表第 5 行（ご依頼主電話番号）", message)
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_invalid_postals_report_the_problem_and_original_rows(self):
        cases = [
            (None, "为空"),
            (" \t　 ", "为空"),
            ("105001", "格式不正确"),
            (105001, "格式不正确"),
            ("10500111", "格式不正确"),
            ("ABC-0011", "格式不正确"),
        ]
        for value, category in cases:
            for side in ("main", "sender", "both"):
                with self.subTest(value=value, side=side), tempfile.TemporaryDirectory() as temp_dir:
                    source_path = Path(temp_dir) / "main.xlsx"
                    sender_path = Path(temp_dir) / "sender.xlsx"
                    output_dir = Path(temp_dir) / "output"
                    good = self.one_piece_row("POSTAL-GOOD", "SKU-1", 1, "9-1")
                    bad = self.one_piece_row("POSTAL-BAD", "SKU-2", 1, "1-1")
                    sender = self.sender_row(bad)
                    if side in ("main", "both"):
                        bad["收件邮编"] = value
                    if side in ("sender", "both"):
                        sender["お届け先郵便番号"] = value
                    self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [good, {}, bad])
                    self.create_workbook(sender_path, YAMATO_SENDER_HEADERS,
                                         [sender, {}, self.sender_row(good)])
                    with self.assertRaises(ConversionError) as caught:
                        UploadConverter().convert(source_path, output_dir, open_after=False,
                                                  sender_source_path=sender_path)
                    message = str(caught.exception)
                    self.assertIn(f"收件邮编{category} 1 单", message)
                    self.assertNotIn("收件邮编不一致", message)
                    if side in ("main", "both"):
                        self.assertIn("主表第 4 行（收件邮编）", message)
                    if side in ("sender", "both"):
                        self.assertIn("辅助表第 2 行（お届け先郵便番号）", message)
                    self.assertEqual(list(output_dir.iterdir()), [])

    def test_blank_recipient_names_report_missing_values_and_original_rows(self):
        for value in (None, "", " \t　 "):
            for side in ("main", "sender", "both"):
                with self.subTest(value=value, side=side), tempfile.TemporaryDirectory() as temp_dir:
                    source_path = Path(temp_dir) / "main.xlsx"
                    sender_path = Path(temp_dir) / "sender.xlsx"
                    output_dir = Path(temp_dir) / "output"
                    good = self.one_piece_row("NAME-GOOD", "SKU-1", 1, "9-1")
                    bad = self.one_piece_row("NAME-BAD", "SKU-2", 1, "1-1")
                    sender = self.sender_row(bad)
                    if side in ("main", "both"):
                        bad["收件人"] = value
                    if side in ("sender", "both"):
                        sender["お届け先名"] = value
                    self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [good, {}, bad])
                    self.create_workbook(sender_path, YAMATO_SENDER_HEADERS,
                                         [sender, {}, self.sender_row(good)])
                    with self.assertRaises(ConversionError) as caught:
                        UploadConverter().convert(source_path, output_dir, open_after=False,
                                                  sender_source_path=sender_path)
                    message = str(caught.exception)
                    self.assertIn("收件人名为空 1 单", message)
                    self.assertNotIn("收件人名不一致", message)
                    if side in ("main", "both"):
                        self.assertIn("主表第 4 行（收件人）", message)
                    if side in ("sender", "both"):
                        self.assertIn("辅助表第 2 行（お届け先名）", message)
                    self.assertEqual(list(output_dir.iterdir()), [])

    def test_true_postal_and_recipient_conflicts_still_stop_with_locations(self):
        cases = [
            ("收件邮编", "お届け先郵便番号", "9999999", "收件邮编"),
            ("收件人", "お届け先名", "別の検証名", "收件人名"),
        ]
        for primary_field, sender_field, different_value, label in cases:
            with self.subTest(field=primary_field), tempfile.TemporaryDirectory() as temp_dir:
                source_path = Path(temp_dir) / "main.xlsx"
                sender_path = Path(temp_dir) / "sender.xlsx"
                output_dir = Path(temp_dir) / "output"
                good = self.one_piece_row("IDENTITY-GOOD", "SKU-1", 1, "9-1")
                bad = self.one_piece_row("IDENTITY-CONFLICT", "SKU-2", 1, "1-1")
                sender = {**self.sender_row(bad), sender_field: different_value}
                self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [good, {}, bad])
                self.create_workbook(sender_path, YAMATO_SENDER_HEADERS,
                                     [sender, {}, self.sender_row(good)])
                with self.assertRaises(ConversionError) as caught:
                    UploadConverter().convert(source_path, output_dir, open_after=False,
                                              sender_source_path=sender_path)
                message = str(caught.exception)
                self.assertIn(f"{label}不一致 1 单", message)
                self.assertNotIn(f"{label}为空", message)
                self.assertNotIn(f"{label}格式不正确", message)
                self.assertIn(f"主表第 4 行（{primary_field}）", message)
                self.assertIn(f"辅助表第 2 行（{sender_field}）", message)
                self.assertNotIn(str(bad[primary_field]), message)
                self.assertNotIn(different_value, message)
                self.assertEqual(list(output_dir.iterdir()), [])

    def test_mixed_identity_issues_count_orders_and_bound_combined_locations(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [
                {
                    **self.one_piece_row(f"MIXED-{index}", "SKU-1", 1, "1-1"),
                    "收件电话": "0800000000000001",
                    "收件邮编": "105001",
                    "收件人": "",
                }
                for index in range(2)
            ]
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path)
            with self.assertRaises(ConversionError) as caught:
                UploadConverter().convert(source_path, output_dir, open_after=False,
                                          sender_source_path=sender_path)
            message = str(caught.exception)
            self.assertIn("收件电话格式不正确 2 单", message)
            self.assertIn("收件邮编格式不正确 2 单", message)
            self.assertIn("收件人名为空 2 单", message)
            self.assertNotIn("不一致", message)
            self.assertIn("另有 4 处", message)
            self.assertEqual(message.count("行（"), 8)
            self.assertNotIn(rows[0]["收件电话"], message)
            self.assertNotIn(rows[0]["收件邮编"], message)
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_supported_postal_formats_write_seven_ascii_digits_without_source_changes(self):
        cases = [
            ("１０５－００１１", "1050011", "1050011"),
            ("105-0011", "１０５００１１", "1050011"),
            ("105 0011", "105-0011", "1050011"),
            (1050011, "1050011", "1050011"),
            ("1050011", 1050011, "1050011"),
            ("００１－００１１", "001 0011", "0010011"),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            rows = []
            senders = []
            expected = {}
            for index, (primary_postal, sender_postal, expected_postal) in enumerate(cases):
                row = {
                    **self.one_piece_row(f"POSTAL-FORMAT-{index}", "SKU-1", 1, "1-1"),
                    "收件邮编": primary_postal,
                }
                rows.append(row)
                senders.append({**self.sender_row(row), "お届け先郵便番号": sender_postal})
                expected[row["参考单号"]] = expected_postal
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path, list(reversed(senders)))
            originals = [path.read_bytes() for path in (source_path, sender_path)]
            result = UploadConverter().convert(source_path, Path(temp_dir) / "output",
                                               open_after=False, sender_source_path=sender_path)
            self.assertEqual(result["row_count"], len(cases))
            self.assertEqual(result["phone_merge_count"], len(cases))
            self.assertFalse(result["output_opened"])
            self.assertEqual(result["output_open_warning"], "")
            for output_path in result["output_paths"]:
                workbook = load_workbook(output_path, data_only=True)
                try:
                    actual = {
                        values[0]: values[10]
                        for values in workbook.active.iter_rows(min_row=2, values_only=True)
                        if values[0]
                    }
                    self.assertEqual(actual, expected)
                finally:
                    workbook.close()
            self.assertEqual(originals, [path.read_bytes() for path in (source_path, sender_path)])

    def test_output_folder_open_failure_keeps_completed_readable_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [
                self.one_piece_row("OPEN-ONE", "SKU-1", 1, "1-1"),
                self.one_piece_row("OPEN-MANY", "SKU-2", 2, "2-1"),
            ]
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path)
            originals = [path.read_bytes() for path in (source_path, sender_path)]
            private_error = "synthetic private shell failure"
            with patch(
                "modules.file_paste.converter.os.startfile",
                side_effect=OSError(private_error),
                create=True,
            ) as open_folder:
                result = UploadConverter().convert(source_path, output_dir, open_after=True,
                                                   sender_source_path=sender_path)
            open_folder.assert_called_once_with(Path(result["output_dir"]))
            self.assertFalse(result["output_opened"])
            self.assertTrue(result["output_open_warning"])
            self.assertNotIn(private_error, result["output_open_warning"])
            self.assertEqual(result["row_count"], 2)
            self.assertEqual(result["phone_merge_count"], 2)
            self.assertEqual(result["file_count"], 3)
            output_paths = [Path(path) for path in result["output_paths"]]
            self.assertEqual(set(Path(result["output_dir"]).iterdir()), set(output_paths))
            references = [set(self.output_references(path)) for path in output_paths]
            self.assertEqual(references, [{"OPEN-ONE"}, {"OPEN-MANY"}, {"OPEN-ONE", "OPEN-MANY"}])
            self.assertEqual(originals, [path.read_bytes() for path in (source_path, sender_path)])

    def test_output_folder_safety_guard_error_still_stops_and_cleans_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            output_dir = Path(temp_dir) / "output"
            row = self.one_piece_row("OPEN-BLOCKED", "SKU-1", 1, "1-1")
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, [row])
            sender_path = self.create_sender_source_for(source_path)
            with patch(
                "modules.file_paste.converter.os.startfile",
                side_effect=RuntimeError("synthetic blocked launch"),
                create=True,
            ) as open_folder:
                with self.assertRaisesRegex(RuntimeError, "synthetic blocked launch"):
                    UploadConverter().convert(source_path, output_dir, open_after=True,
                                              sender_source_path=sender_path)
            open_folder.assert_called_once()
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_sender_source_rejects_duplicate_required_headers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            rows = [self.one_piece_row("REF-1", "SKU-1", 1, "1-1")]
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, rows)
            sender_path = Path(temp_dir) / "duplicate-header.xlsx"
            self.create_workbook(
                sender_path,
                YAMATO_SENDER_HEADERS + ["ご依頼主電話番号"],
                [self.sender_row(rows[0])],
            )

            with self.assertRaisesRegex(ConversionError, "必需表头重复"):
                UploadConverter().convert(
                    source_path,
                    output_dir,
                    open_after=False,
                    sender_source_path=sender_path,
                )

            self.assertFalse(output_dir.exists())

    def test_sender_source_rejects_numeric_order_keys_or_recipient_phones(self):
        cases = [
            ({"参考单号": 123456789}, "订单键必须按文本保存"),
            ({"收件电话": 9012345678}, "收件电话不是文本"),
        ]
        for overrides, message in cases:
            with self.subTest(overrides=overrides), tempfile.TemporaryDirectory() as temp_dir:
                source_path = Path(temp_dir) / "one-piece.xlsx"
                output_dir = Path(temp_dir) / "output"
                row = {
                    **self.one_piece_row("REF-1", "SKU-1", 1, "1-1"),
                    **overrides,
                }
                headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
                self.create_workbook(source_path, headers, [row])
                sender_path = self.create_sender_source_for(
                    source_path,
                    [self.sender_row(row)],
                )

                with self.assertRaisesRegex(ConversionError, message):
                    UploadConverter().convert(
                        source_path,
                        output_dir,
                        open_after=False,
                        sender_source_path=sender_path,
                    )

                self.assertEqual(list(output_dir.iterdir()), [])

    def test_marker_rejects_invalid_components(self):
        with self.assertRaisesRegex(ConversionError, "REF-BAD"):
            make_pdf_label_marker("1/2", "12029", "REF-BAD")

    def test_marker_rejects_a_value_over_fifty_characters(self):
        with self.assertRaisesRegex(ConversionError, "REF-LONG"):
            make_pdf_label_marker("1" * 45, "12029", "REF-LONG")

    def test_one_piece_sorts_sku_quantity_groups_before_shelf_order(self):
        result, values, _ = self.convert_and_load_one_piece([
            self.one_piece_row("MULTI-LATE", "sku-a,sku-b", "*1+*1", "9-1"),
            self.one_piece_row("ONE-LATE", "sku-c", 1, "8-1"),
            self.one_piece_row("MANY-LATE", "sku-d", 3, "7-1"),
            self.one_piece_row("MULTI-EARLY", "sku-e,sku-f", "*1+*1", "1-1"),
            self.one_piece_row("ONE-EARLY", "sku-g", 1, "2-1"),
            self.one_piece_row("MANY-EARLY", "sku-h", 3, "3-1"),
            self.one_piece_row("MULTI-INVALID", "sku-i,sku-j", 5, "0-1"),
        ])

        self.assertEqual(
            [row[0] for row in values[1:3]],
            [
                "ONE-EARLY",
                "ONE-LATE",
            ],
        )
        self.assertEqual(result["file_count"], 3)
        self.assertEqual(
            [Path(path).name for path in result["output_paths"]],
            [
                "01_SKU×1_第1份_2条.xlsx",
                "02_SKU×N和多SKU_第1份_5条.xlsx",
                "03_完整成品表_第1份_7条.xlsx",
            ],
        )
        self.assertEqual(result["quantity_issue_count"], 1)

    def test_one_piece_moves_complete_sku_overflow_items_from_ad_to_ac(self):
        sku_one = "a" * 20
        sku_two = "b" * 20
        sku_three = "c" * 20
        result, values, _ = self.convert_and_load_one_piece([
            self.one_piece_row(
                "OVERFLOW",
                f"{sku_one},{sku_two},{sku_three}",
                "*1+*1+*1",
                "1-1",
            ),
        ])

        self.assertEqual(values[1][28], f"{sku_three}*1")
        self.assertEqual(values[1][29], f"{sku_one}*1,{sku_two}*1")
        self.assertLessEqual(len(values[1][29]), 50)
        self.assertEqual(result["quantity_issue_count"], 0)

    def test_one_piece_moves_a_single_overlong_sku_item_to_ac(self):
        long_sku = "x" * 51
        _, values, _ = self.convert_and_load_one_piece([
            self.one_piece_row("LONG-SKU", long_sku, 1, "1-1"),
        ])

        self.assertEqual(values[1][28], f"{long_sku}*1")
        self.assertEqual(values[1][27], "LP[1-1/12029]")
        self.assertIsNone(values[1][29])

    def test_blackcat_uses_template_header_sku_and_detail_columns(self):
        result, values, _ = self.convert_and_load_blackcat({
            "单号": "NB-1",
            "收件人电话": "09012345678",
            "收件邮编": "1050011",
            "收件地址": "東京都世田谷区北沢二丁目24-5-101",
            "详细地址": "サンライズマンション 101号室",
            "收件姓名": "王五",
            "发件人电话": "0312345678",
            "sku": "sku-a",
            "明细": "*3",
        })
        template_book, template_sheet = load_upload_template()
        expected_headers = [cell.value for cell in template_sheet[1]]
        template_book.close()

        self.assertEqual(values[0], expected_headers)
        self.assertEqual(len(values[0]), 98)
        self.assertEqual(values[1][0], "NB-1")
        self.assertEqual(values[1][27], "sku-a")
        self.assertEqual(values[1][29], "*3")
        self.assertEqual(result["source_type"], "黑猫新版表格")

    def test_blackcat_keeps_legacy_behavior_for_a_non_order_footer_row(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "blackcat.xlsx"
            headers = NEW_BLACKCAT_HEADERS + ["备注"]
            self.create_workbook(source_path, headers, [
                {
                    "单号": "NB-1",
                    "收件人电话": "09012345678",
                    "收件邮编": "1050011",
                    "收件地址": "東京都港区芝公園1-2-3",
                    "详细地址": "101号室",
                    "收件姓名": "山田太郎",
                    "sku": "sku-a",
                    "明细": "*1",
                    "备注": "宅急便",
                },
                {"备注": "footer"},
            ])

            result = UploadConverter().convert(
                source_path,
                Path(temp_dir) / "output",
                open_after=False,
            )

        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["source_type"], "黑猫新版表格")

    def test_one_piece_writes_zero_for_takkyubin(self):
        result, values, _ = self.convert_and_load_one_piece([
            self.one_piece_row("TAK", "sku-a", 1, "1-1", shipping_method="宅急便"),
        ])

        self.assertEqual(values[1][1], "0")
        self.assertEqual(result["shipment_type_issue_count"], 0)

    def test_unknown_shipment_types_do_not_color_other_rows_and_count_each_order_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            rows = [
                self.one_piece_row("SHIP-UNKNOWN-FIRST", "SKU-1", 1, "1-1", shipping_method="UNKNOWN"),
                self.one_piece_row("SHIP-KNOWN", "SKU-2", 1, "2-1", shipping_method="宅急便"),
                self.one_piece_row("SHIP-UNKNOWN-LAST", "SKU-3", 1, "3-1", shipping_method="UNKNOWN"),
            ]
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path)
            result = UploadConverter().convert(source_path, Path(temp_dir) / "output",
                                               open_after=False, sender_source_path=sender_path)
            self.assertEqual(result["row_count"], 3)
            self.assertEqual(result["phone_merge_count"], 3)
            self.assertEqual(result["file_count"], 2)
            self.assertEqual(result["shipment_type_issue_count"], 2)
            self.assertEqual(result["quantity_issue_count"], 0)
            self.assertEqual(result["quantity_issue_orders"], [])
            self.assertEqual(result["missing_count"], 0)
            self.assertEqual(result["address_overflow_count"], 0)
            expected_order = ["SHIP-UNKNOWN-FIRST", "SHIP-KNOWN", "SHIP-UNKNOWN-LAST"]
            observed_copies = {reference: 0 for reference in expected_order}
            for output_path in result["output_paths"]:
                workbook = load_workbook(output_path)
                try:
                    observed_order = []
                    for cells in workbook.active.iter_rows(min_row=2):
                        reference = cells[0].value
                        if not reference:
                            continue
                        observed_order.append(reference)
                        observed_copies[reference] += 1
                        if reference != "SHIP-KNOWN":
                            self.assertIsNone(cells[1].value)
                            self.assertEqual(color_suffix(cells[1].fill), "F4CCCC")
                        else:
                            self.assertEqual(cells[1].value, "0")
                            self.assertNotEqual(color_suffix(cells[1].fill), "F4CCCC")
                    self.assertEqual(observed_order, expected_order)
                finally:
                    workbook.close()
            self.assertEqual(observed_copies, {reference: 2 for reference in expected_order})

    def test_blackcat_writes_a_for_toukan_remark(self):
        _, values, fills = self.convert_and_load_blackcat({
            "单号": "TOUKAN",
            "收件人电话": "09012345678",
            "收件邮编": "1050011",
            "收件地址": "東京都港区芝公園1-2-3",
            "详细地址": "101号室",
            "收件姓名": "山田太郎",
            "sku": "sku-a",
            "明细": "*1",
            "备注": "7.15黑猫投函 售后补发订单",
        })

        self.assertEqual(values[1][1], "A")
        self.assertNotEqual(fills["B2"], "F4CCCC")

    def test_blackcat_marks_blank_shipment_type(self):
        result, values, fills = self.convert_and_load_blackcat({
            "单号": "UNKNOWN",
            "收件人电话": "09012345678",
            "收件邮编": "1050011",
            "收件地址": "東京都港区芝公園1-2-3",
            "详细地址": "101号室",
            "收件姓名": "山田太郎",
            "sku": "sku-a",
            "明细": "*1",
            "备注": "",
        })

        self.assertIsNone(values[1][1])
        self.assertEqual(fills["B2"], "F4CCCC")
        self.assertEqual(result["shipment_type_issue_count"], 1)

    def test_converter_marks_ambiguous_quantity_without_dropping_order(self):
        result, values, fills = self.convert_and_load_one_piece([
            self.one_piece_row("AMBIGUOUS", "sku-a,sku-b", 5, "1-1"),
        ])

        self.assertEqual(values[1][0], "AMBIGUOUS")
        self.assertIsNone(values[1][29])
        self.assertEqual(result["quantity_issue_count"], 1)
        self.assertEqual(result["quantity_issue_orders"], ["AMBIGUOUS"])
        self.assertEqual(fills["AD2"], color_suffix(MARK_QUANTITY_ISSUE))

    def test_converter_preserves_overlong_address_in_o_and_marks_it(self):
        long_address = "芝公園一丁目1-2-3 " + "VeryLongBuildingName " * 8 + "101号室"
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            rows = [
                self.one_piece_row("LONG", "sku-long", 1, "1-1", long_address),
                self.one_piece_row("NORMAL", "sku-normal", 1, "2-1"),
            ]
            self.create_workbook(source_path, ONE_PIECE_REQUIRED_HEADERS, rows)
            sender_path = self.create_sender_source_for(source_path)
            result = UploadConverter().convert(source_path, Path(temp_dir) / "output",
                                               open_after=False, sender_source_path=sender_path)
            self.assertEqual(result["address_overflow_count"], 1)
            for output_path in result["output_paths"]:
                workbook = load_workbook(output_path)
                try:
                    sheet = workbook.active
                    self.assertEqual(sheet["A2"].value, "LONG")
                    self.assertEqual(sheet["A3"].value, "NORMAL")
                    self.assertTrue(sheet["O2"].value.endswith("101号室"))
                    self.assertEqual(color_suffix(sheet["O2"].fill), color_suffix(MARK_ADDRESS_OVERFLOW))
                    self.assertNotEqual(color_suffix(sheet["O3"].fill), color_suffix(MARK_ADDRESS_OVERFLOW))
                finally:
                    workbook.close()

    def test_converter_reports_actual_read_and_write_row_progress(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [
                self.one_piece_row("PROGRESS-1", "sku-a", 1, "1-1"),
                self.one_piece_row("PROGRESS-2", "sku-b", 1, "2-1"),
                self.one_piece_row("PROGRESS-3", "sku-c", 1, "3-1"),
            ])
            events = []

            result = self.convert(
                source_path,
                Path(temp_dir) / "output",
                open_after=False,
                progress_callback=events.append,
            )

        reading = [event for event in events if event["phase"] == "reading"]
        writing = [event for event in events if event["phase"] == "writing"]
        self.assertEqual(reading[-1]["current"], 3)
        self.assertEqual(reading[-1]["total"], 3)
        self.assertEqual(writing[-1]["current"], result["row_count"])
        self.assertEqual(writing[-1]["total"], result["row_count"])
        self.assertTrue(any(event["phase"] == "saving" for event in events))

    def test_converter_pauses_between_rows_and_resumes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [
                self.one_piece_row("PAUSE-1", "sku-a", 1, "1-1"),
                self.one_piece_row("PAUSE-2", "sku-b", 1, "2-1"),
            ])
            control = ConversionControl()
            first_row_written = threading.Event()
            completed = threading.Event()
            result_box = {}

            def record_progress(event):
                if event["phase"] == "writing" and event["current"] == 1:
                    control.pause()
                    first_row_written.set()

            def convert():
                result_box["result"] = self.convert(
                    source_path,
                    Path(temp_dir) / "output",
                    open_after=False,
                    progress_callback=record_progress,
                    control=control,
                )
                completed.set()

            worker = threading.Thread(target=convert)
            worker.start()
            self.assertTrue(first_row_written.wait(3))
            time.sleep(0.1)
            self.assertFalse(completed.is_set())
            control.resume()
            worker.join(5)

        self.assertTrue(completed.is_set())
        self.assertEqual(result_box["result"]["row_count"], 2)

    def test_converter_discards_output_when_cancelled(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [
                self.one_piece_row("CANCEL-1", "sku-a", 1, "1-1"),
                self.one_piece_row("CANCEL-2", "sku-b", 1, "2-1"),
            ])
            control = ConversionControl()

            def cancel_after_first_row(event):
                if event["phase"] == "writing" and event["current"] == 1:
                    control.cancel()

            with self.assertRaises(ConversionCancelled):
                self.convert(
                    source_path,
                    output_dir,
                    open_after=False,
                    progress_callback=cancel_after_first_row,
                    control=control,
                )

            self.assertEqual(list(output_dir.glob("*.xlsx")), [])

    def test_converter_discards_all_split_files_when_cancelled_after_first_save(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [
                self.one_piece_row("CANCEL-SPLIT-1", "sku-a", 1, "1-1"),
                self.one_piece_row("CANCEL-SPLIT-2", "sku-b", 1, "2-1"),
            ])
            control = ConversionControl()

            def cancel_before_second_save(event):
                if event["phase"] == "writing" and event["current"] == 2:
                    control.cancel()

            with patch("modules.file_paste.converter.MAX_OUTPUT_ROWS", 1):
                with self.assertRaises(ConversionCancelled):
                    self.convert(
                        source_path,
                        output_dir,
                        open_after=False,
                        progress_callback=cancel_before_second_save,
                        control=control,
                    )

            self.assertEqual(list(output_dir.iterdir()), [])

    def test_converter_handles_six_thousand_rows_with_monotonic_write_progress(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "large-one-piece.xlsx"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            rows = [
                self.one_piece_row(f"LARGE-{index}", f"sku-{index}", 1, f"{index}-1")
                for index in range(1, 6001)
            ]
            self.create_workbook(source_path, headers, rows)
            events = []

            result = self.convert(
                source_path,
                Path(temp_dir) / "output",
                open_after=False,
                progress_callback=events.append,
            )

            writing_values = [
                event["current"]
                for event in events
                if event["phase"] == "writing"
            ]
            self.assertEqual(result["row_count"], 6000)
            self.assertEqual(writing_values[-1], 6000)
            self.assertEqual(writing_values, sorted(writing_values))
            self.assertLess(len(writing_values), 130)
            self.assertTrue(Path(result["output_path"]).exists())

    def test_clone_template_row_skips_blank_default_cells(self):
        workbook, sheet = load_upload_template()
        try:
            clone_template_row(sheet, 2, 3)

            self.assertNotIn((3, 1), sheet._cells)
            self.assertEqual(sheet["R3"].value, "様")
            self.assertEqual(sheet["AP3"].value, "01")
        finally:
            workbook.close()

    def test_chunk_records_keeps_999_row_limit(self):
        chunks = chunk_records(list(range(1200)), MAX_OUTPUT_ROWS)

        self.assertEqual([len(chunk) for chunk in chunks], [999, 201])

    def test_split_records_separates_sku_one_from_sku_many_or_multi(self):
        sku_one, sku_many_or_multi, complete = split_records_by_sku_kind([
            {"sku": "SKU-ONE", "quantity": 1},
            {"sku": "SKU-MANY", "quantity": 3},
            {"sku": "SKU-A,SKU-B", "quantity": "*1+*1"},
            {"sku": "SKU-UNKNOWN", "quantity": "bad"},
        ])

        self.assertEqual([record["sku"] for record in sku_one], ["SKU-ONE"])
        self.assertEqual(
            [record["sku"] for record in sku_many_or_multi],
            ["SKU-MANY", "SKU-A,SKU-B", "SKU-UNKNOWN"],
        )
        self.assertEqual([record["sku"] for record in complete], [
            "SKU-ONE", "SKU-MANY", "SKU-A,SKU-B", "SKU-UNKNOWN",
        ])

    def test_converter_creates_sku_one_sku_many_and_complete_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [
                self.one_piece_row("ONE-1", "sku-one-1", 1, "1-1"),
                self.one_piece_row("MANY-1", "sku-many-1", 3, "3-1"),
                self.one_piece_row("MULTI-1", "sku-a,sku-b", "*1+*1", "5-1"),
            ])

            with patch("modules.file_paste.converter.MAX_OUTPUT_ROWS", 3):
                result = self.convert(
                    source_path,
                    Path(temp_dir) / "output",
                    open_after=False,
                )

            self.assertEqual(
                [Path(path).name for path in result["output_paths"]],
                [
                    "01_SKU×1_第1份_1条.xlsx",
                    "02_SKU×N和多SKU_第1份_2条.xlsx",
                    "03_完整成品表_第1份_3条.xlsx",
                ],
            )
            self.assertTrue(Path(result["output_dir"]).is_dir())
            self.assertEqual(self.output_references(result["output_paths"][0]), ["ONE-1"])
            self.assertEqual(self.output_references(result["output_paths"][1]), ["MANY-1", "MULTI-1"])
            self.assertEqual(self.output_references(result["output_paths"][2]), ["ONE-1", "MANY-1", "MULTI-1"])

    def test_converter_rejects_a_source_with_no_valid_orders(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "empty-one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [])

            with self.assertRaisesRegex(ValueError, "没有可生成的有效订单"):
                self.convert(source_path, output_dir, open_after=False)

            self.assertEqual(list(output_dir.iterdir()), [])

    def test_converter_discards_all_split_files_when_later_save_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "one-piece.xlsx"
            output_dir = Path(temp_dir) / "output"
            headers = ONE_PIECE_HEADERS + ["数量", "货架", "运输方式", "客户编号"]
            self.create_workbook(source_path, headers, [
                self.one_piece_row("SAVE-FAIL-1", "sku-a", 1, "1-1"),
                self.one_piece_row("SAVE-FAIL-2", "sku-b", 1, "2-1"),
            ])
            original_save = Workbook.save
            save_count = 0

            def fail_second_save(workbook, path):
                nonlocal save_count
                save_count += 1
                if save_count == 2:
                    raise OSError("模拟保存失败")
                return original_save(workbook, path)

            with patch("modules.file_paste.converter.MAX_OUTPUT_ROWS", 1):
                with patch.object(Workbook, "save", fail_second_save):
                    with self.assertRaisesRegex(OSError, "模拟保存失败"):
                        self.convert(source_path, output_dir, open_after=False)

            self.assertEqual(list(output_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
