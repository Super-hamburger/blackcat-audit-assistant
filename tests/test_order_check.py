import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.order_check.checker import CheckError, Checker, clean, export_waiting, read_excel


def row(number, sku, quantity="1", status="待发货", added="2027-01-01 12:22:49"):
    return {"出库单号": number, "SKU": sku, "数量": quantity, "状态": status, "添加时间": added}


A, B = "400000001082", "400000001093"
ROWS = [row(A, "01jan20sample01aa"), row(B, "02feb20sample02aa"), row("400000002394", "sample-five", "5"),
        row("400000001126", "sample-one"), row("400000001126", "sample-two"),
        row("400000003672", "123456789"), row("400000001999", "sku-x", status="已发货")]


class CheckerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "check.json"
        self.checker = Checker(self.path)
        self.checker.load(ROWS, "网站 2027-01-01")

    def scan(self, *codes):
        return [self.checker.scan(code).state for code in codes]

    def test_only_single_piece_orders_are_checked(self):
        self.assertEqual([A, B, "400000003672"], list(self.checker.orders))
        self.assertEqual({"400000002394": "这一单不止 1 件", "400000001126": "这一单有多种商品", "400000001999": "这一单不是待发货"},
                         self.checker.excluded)

    def test_release_needs_the_number_and_then_its_sku(self):
        self.assertEqual(["sku", "pass"], self.scan(A, "01jan20sample01aa"))
        self.assertEqual(1, self.checker.released)
        self.assertEqual(["hold", "block"], self.scan(A, "01jan20sample01aa"))

    def test_wrong_sku_blocks_until_the_right_one(self):
        self.assertEqual(["sku", "block", "block", "pass"], self.scan(A, "02feb20sample02aa", "01jan20sample01a", "01JAN20SAMPLE01AA"))
        self.assertEqual(2, self.checker.blocked)

    def test_sku_without_a_number_never_releases(self):
        self.assertEqual(["block"], self.scan("01jan20sample01aa"))
        self.assertEqual(0, self.checker.released)

    def test_an_unusable_number_forgets_the_previous_order(self):
        for number in ("400000000000", "400000002394", "400000001126", "400000001999"):
            with self.subTest(number):
                self.assertEqual(["sku", "block", "block"], self.scan(A, number, "01jan20sample01aa"))
        self.assertEqual(0, self.checker.released)

    def test_scanning_another_number_switches_the_order(self):
        self.assertEqual(["sku", "sku", "block", "pass"], self.scan(A, B, "01jan20sample01aa", "02feb20sample02aa"))
        self.assertEqual([A], [o.number for o in self.checker.waiting() if o.number in (A, B)])

    def test_numeric_sku(self):
        self.assertEqual(["sku", "pass"], self.scan("400000003672", "123456789"))

    def test_scanner_formats(self):
        for text in ("a400000001082a", "4000-0000-1082", " 400000001082\n", "４０００００００１０８２", "A400000001082B"):
            self.assertEqual(A, clean(text))
        self.assertEqual("E-1000001", clean("e-1000001"))

    def test_progress_survives_a_restart_and_a_reload(self):
        self.scan(A, "01jan20sample01aa", B)
        self.checker.mark()
        again = Checker(self.path)
        self.assertEqual((1, {B}, 3), (again.released, again.marked, again.total))
        again.load([ROWS[0], row("400000001130", "new")], "网站")  # B was cancelled on the site
        self.assertEqual((1, set(), 2), (again.released, again.marked, again.total))
        self.assertEqual("找不到这个单号", again.scan(B).text)
        self.assertEqual("hold", again.scan(A).state)

    def test_marked_order_can_be_released_later(self):
        self.scan(A)
        self.assertEqual("hold", self.checker.mark().state)
        self.assertEqual(["block"], self.scan("01jan20sample01aa"))
        self.assertEqual(["sku", "pass"], self.scan(A, "01jan20sample01aa"))
        self.assertEqual(set(), self.checker.marked)

    def test_unsaved_release_is_blocked(self):
        self.scan(A)
        with patch("modules.order_check.checker.os.replace", side_effect=PermissionError):
            result = self.checker.scan("01jan20sample01aa")
        self.assertEqual(("block", 0), (result.state, self.checker.released))

    def test_damaged_progress_file_is_kept(self):
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(0, Checker(self.path).total)
        self.assertEqual(1, len(list(self.path.parent.glob("*损坏*"))))

    def test_old_releases_are_forgotten_after_two_weeks(self):
        self.checker.done["430000000000"] = "2020-01-01 10:00:00"
        self.checker.save()
        self.assertNotIn("430000000000", json.loads(self.path.read_text(encoding="utf-8"))["done"])

    def test_waiting_orders_are_exported_with_the_reason(self):
        from openpyxl import load_workbook
        self.checker.load([*ROWS, row("400000001101", "=SUM(1)")], "test")
        self.scan(A, "01jan20sample01aa", B, "Other-SKU", "400000003672")
        self.checker.mark()
        restarted = Checker(self.path)
        path = export_waiting(restarted, self.path.parent / "new folder")
        sheet = load_workbook(path).active
        self.assertEqual(
            [("出库单号", "SKU", "状态", "扫到的 SKU", "添加时间"),
             (B, "02feb20sample02aa", "SKU 不对", "Other-SKU", "2027-01-01 12:22:49"),
             ("400000003672", "123456789", "已标记", None, "2027-01-01 12:22:49"),
             ("400000001101", "=SUM(1)", "没扫", None, "2027-01-01 12:22:49")], list(sheet.values))
        self.assertEqual("s", sheet["B4"].data_type)
        self.scan(B, "02feb20sample02aa")
        self.assertEqual({}, self.checker.wrong)

    def test_progress_saved_by_the_trial_version_still_loads(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        del data["wrong"]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(3, Checker(self.path).total)

    def test_excel_export(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(["序号", "出库单号", "SKU", "数量", "状态", "添加时间"])
        book.active.append(["1", A, "01jan20sample01aa", "1", "待发货", "2027-01-01 12:00:00"])
        book.active.append(["2", B, "one,two", "1", "待发货", "2027-01-01 12:00:00"])
        path = self.path.parent / "orders.xlsx"
        book.save(path)
        self.checker.load(read_excel(path), "Excel")
        self.assertEqual(([A], {B: "这一单有多种商品"}), (list(self.checker.orders), self.checker.excluded))
        with self.assertRaises(CheckError):
            read_excel(self.path)


if __name__ == "__main__":
    unittest.main()
