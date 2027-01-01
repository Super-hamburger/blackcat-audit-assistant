import os
import re
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill
from PySide6.QtWidgets import QApplication

from core.utils.path_manager import PathManager
from desk.window import DeskWindow
from tests.desk_window import dispose
from modules.label_printing.processor import parse_pdf_label_marker
from modules.shelf_fill.filler import FillError, ORDERS, TEMPLATE, generate, identify, make_plan

TEMPLATE_HEADERS = ["お客様管理番号(内部ID)", "送り状種類", "お届け先電話番号", "お届け先住所", "品名コード１",
                    "品名１(明细半角50字符以内)", "品名コード２", "品名２(明细超过半角50字符部分放这列)", "運賃管理番号"]
ORDER_HEADERS = ["序号", "客户编号", "参考单号", "SKU", "数量", "货架"]
ITEM2 = 8


def template_row(reference, item2="*1"):
    return [reference, "A", "09000000000", "見本県見本市1-2-345", None, "sku-a", None, item2, "01"]


def order_row(reference, shelf="31-1-2-3", customer="10001", sku="sku-a", quantity="1"):
    return ["1", customer, reference, sku, quantity, shelf]


class FilesCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def book(self, name, headers, rows):
        book = Workbook()
        book.active.append(headers)
        for row in rows:
            book.active.append(row)
        if headers is TEMPLATE_HEADERS:
            for number in range(2, len(rows) + 2):
                book.active.cell(number, 1).fill = PatternFill("solid", fgColor=f"FF00{number:02d}00")
        book.save(self.root / name)
        return self.root / name

    def files(self, template_rows, order_rows):
        return self.book("模板.xlsx", TEMPLATE_HEADERS, template_rows), self.book("代发.xlsx", ORDER_HEADERS, order_rows)

    @staticmethod
    def values(path):
        return [list(row) for row in load_workbook(path).worksheets[0].iter_rows(values_only=True)]



class ShelfFillTest(FilesCase):
    def test_only_item_name_two_changes(self):
        template, orders = self.files([template_row("E-2"), template_row("E-1", None)],
                                      [order_row("E-1", "5-1"), order_row("E-2")])
        before = template.read_bytes(), orders.read_bytes()
        result = generate(make_plan(template, orders))
        expected = self.values(template)
        expected[1][ITEM2 - 1] = "LP[31-1-2-3/10001] *1"
        expected[2][ITEM2 - 1] = "LP[5-1/10001]"
        self.assertEqual(expected, self.values(result["output"]))
        self.assertIsNone(result["problem_output"])
        self.assertEqual(before, (template.read_bytes(), orders.read_bytes()))
        self.assertEqual(3, len(list(self.root.iterdir())))

    def shared(self, path, empty="EMPTY"):
        """Store texts the way the exporting system does: in a shared string table."""
        with zipfile.ZipFile(path) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        texts = []

        def move(match):
            texts.append("" if match.group(2) == empty else match.group(2))
            return f'<c r="{match.group(1)}" t="s"><v>{len(texts) - 1}</v></c>'

        sheet = parts["xl/worksheets/sheet1.xml"].decode()
        sheet = re.sub(r'<c r="(\w+)"(?: s="\d+")? t="inlineStr"><is><t>(.*?)</t></is></c>', move, sheet)
        parts["xl/worksheets/sheet1.xml"] = sheet.encode()
        parts["xl/sharedStrings.xml"] = (
            f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(texts)}" uniqueCount="{len(texts)}">'
            + "".join(f"<si><t>{text}</t></si>" for text in texts) + "</sst>").encode()
        kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings"
        rels = "xl/_rels/workbook.xml.rels"
        parts[rels] = parts[rels].replace(b"</Relationships>", f'<Relationship Id="rId99" Type="{kind}" Target="sharedStrings.xml"/></Relationships>'.encode())
        types = "[Content_Types].xml"
        parts[types] = parts[types].replace(b"</Types>", b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>')
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in parts.items():
                archive.writestr(name, data)

    def test_every_other_part_of_the_file_stays_the_same(self):
        rows = [template_row("E-1"), template_row("E-2"), template_row("E-3", None)]
        rows[0][4] = rows[2][6] = "EMPTY"
        template, orders = self.files(rows, [order_row("E-1"), order_row("E-3")])
        self.shared(template)
        result = generate(make_plan(template, orders))
        with zipfile.ZipFile(template) as old, zipfile.ZipFile(result["output"]) as new:
            self.assertEqual(old.namelist(), new.namelist())
            changed = {name for name in old.namelist() if old.read(name) != new.read(name)}
            self.assertEqual({"xl/worksheets/sheet1.xml", "xl/sharedStrings.xml"}, changed)
            self.assertNotIn(b"inlineStr", new.read("xl/worksheets/sheet1.xml"))
            self.assertIn(b'uniqueCount="%d"' % new.read("xl/sharedStrings.xml").count(b"<si>"), new.read("xl/sharedStrings.xml"))
        table = self.values(result["output"])
        self.assertEqual(["E-1", "E-3"], [row[0] for row in table[1:]])
        self.assertEqual(["LP[31-1-2-3/10001] *1", "LP[31-1-2-3/10001]"], [row[ITEM2 - 1] for row in table[1:]])

    def test_special_characters_survive(self):
        template, orders = self.files([template_row("E-1", "a&b<c>*1")], [order_row("E-1")])
        self.shared(orders, empty=None)
        self.assertEqual("LP[31-1-2-3/10001] a&b<c>*1",
                         self.values(generate(make_plan(template, orders))["output"])[1][ITEM2 - 1])

    def test_marker_can_be_read_by_label_printing(self):
        template, orders = self.files([template_row("E-1")], [order_row("E-1")])
        text = make_plan(template, orders).good[2]
        self.assertEqual(("31-1-2-3", "10001"), parse_pdf_label_marker(text, 1))

    def test_several_pieces_get_the_plain_shelf(self):
        template, orders = self.files([template_row("E-1", "*2")], [order_row("E-1", quantity="2")])
        self.assertEqual({2: "31-1-2-3 *2"}, make_plan(template, orders).good)

    def test_problem_orders_go_to_their_own_file(self):
        template, orders = self.files(
            [template_row("E-1"), template_row("E-2"), template_row("E-3"), template_row("E-4", "x" * 45),
             template_row(None), template_row("E-5"), template_row("E-6"), template_row("E-7")],
            [order_row("E-1"), order_row("E-3", shelf=None), order_row("E-4"), order_row("E-5"),
             order_row("E-6", customer=None), order_row("E-7"), order_row("E-7", "9-9"), order_row("E-8")])
        plan = make_plan(template, orders)
        self.assertEqual([2, 7], list(plan.good))
        self.assertEqual(
            [(3, "一件代发表里没有这个订单"), (4, "一件代发表里没有货架"), (5, "品名２放不下货架，超过 50 个字符"),
             (6, "模板里没有订单号"), (8, "客户编号为空或不是数字"), (9, "一件代发表里有重复订单，内容不一样")],
            [(row, reason) for row, _reference, reason in plan.problems])
        self.assertEqual(1, plan.extra_orders)
        result = generate(plan)
        good, bad = self.values(result["output"]), self.values(result["problem_output"])
        self.assertEqual(["E-1", "E-5"], [row[0] for row in good[1:]])
        self.assertEqual(TEMPLATE_HEADERS, good[0])
        self.assertEqual(self.values(template)[2], bad[1][:-1])
        self.assertEqual("一件代发表里没有这个订单", bad[1][-1])
        sheet = load_workbook(result["output"]).worksheets[0]
        self.assertEqual("FF000700", sheet.cell(3, 1).fill.fgColor.rgb)

    def test_wrong_files_are_explained(self):
        template, orders = self.files([template_row("E-1")], [order_row("X-1")])
        self.assertEqual((TEMPLATE, 1), identify(template))
        self.assertEqual((ORDERS, 1), identify(orders))
        with self.assertRaisesRegex(FillError, "没有一个订单能对上"):
            make_plan(template, orders)
        with self.assertRaisesRegex(FillError, "认不出来"):
            identify(self.book("别的.xlsx", ["a", "b"], [[1, 2]]))

    def test_changed_file_is_not_generated_from_old_results(self):
        template, orders = self.files([template_row("E-1")], [order_row("E-1")])
        plan = make_plan(template, orders)
        self.book("代发.xlsx", ORDER_HEADERS, [order_row("E-1", "7-7")])
        with self.assertRaisesRegex(FillError, "重新放入"):
            generate(plan)


class PastePageTest(FilesCase):
    def setUp(self):
        super().setUp()
        self.app = QApplication.instance() or QApplication([])
        home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(home.cleanup)
        base = patch.object(PathManager, "writable_base_dir", staticmethod(lambda: Path(home.name)))
        base.start()
        self.addCleanup(base.stop)
        self.window = DeskWindow()
        self.window.settings.update(open_output=False, volume=0, alarm_when_muted=False)
        self.addCleanup(dispose, self.window)
        self.page = self.window.paste
        self.page.folder_field.set_folder(self.root / "out")

    def wait(self):
        end = time.time() + 20
        while self.page.busy and time.time() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertFalse(self.page.busy)

    def test_add_one_by_one_then_generate(self):
        template, orders = self.files([template_row("E-1"), template_row("E-2")], [order_row("E-1")])
        self.page.add_files([str(orders)])
        self.wait()
        self.assertEqual("还差黑猫模板", self.page.message.text())
        self.page.add_files([str(template)])
        self.wait()
        self.assertEqual("生成 1 单", self.page.go.text())
        self.window.settings["paste_stop_on_problem"] = True
        self.page.refresh()
        self.assertFalse(self.page.go.isEnabled())
        self.window.settings["paste_stop_on_problem"] = False
        self.page.refresh()
        self.window.settings["open_output"] = True
        with patch("desk.paste_page.reveal") as reveal:
            self.page.on_go()
            self.wait()
        reveal.assert_called_once_with([self.page.output])
        self.assertEqual(self.root / "out", self.page.output.parent)
        self.assertTrue(self.page.output.exists())
        record = self.window.data.get_records()[0]
        self.assertEqual(("文件粘贴", 2, 1, 1), tuple(record[k] for k in ("type", "total", "success", "failed")))

    def test_mismatch_keeps_files_and_shows_reason(self):
        self.page.add_files([str(path) for path in self.files([template_row("E-1")], [order_row("X-1")])])
        self.wait()
        self.assertIn("没有一个订单能对上", self.page.message.text())
        self.assertEqual("模板.xlsx", self.page.slots[TEMPLATE].name)
        self.assertEqual("选择 Excel", self.page.go.text())


if __name__ == "__main__":
    unittest.main()
