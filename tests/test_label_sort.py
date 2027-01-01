import os
import random
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from core.utils.path_manager import PathManager
from desk.position_view import load_positions
from desk.window import DeskWindow
from tests.desk_window import dispose
from modules.label_printing.calibration import LabelPrintAdjustment
from modules.label_printing.processor import extract_label_id, parse_pdf_label_marker
from modules.label_sort.sorter import DEFAULT_POSITION, SortError, read_labels, shelf_key, write_group


def page_text(number, shelf="1-1-1-1", customer="10029", kind="宅急便", item=None, sku="sku-a", person="sample"):
    """Same lines as a Yamato label: type, number, recipient, item name 1 and 2."""
    digits = str(400000000000 + number)
    item = f"LP[{shelf}/{customer}] *1" if item is None else item
    return [*(["投函"] if kind == "投函" else []), person, sku, item,
            "-".join((digits[:4], digits[4:8], digits[8:])), f"a{digits}a"]


class FilesCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def pdf(self, name, pages):
        with fitz.open() as document:
            for lines in pages:
                page = document.new_page(width=326, height=561)
                for index, line in enumerate(lines):
                    page.insert_text((30, 40 + index * 20), line, fontname="china-s")
            document.save(self.root / name)
        return self.root / name

    @staticmethod
    def shelves(path):
        with fitz.open(path) as document:
            return [parse_pdf_label_marker(page.get_text(), 1)[0] for page in document]


class LabelSortTest(FilesCase):
    def test_shelves_sort_by_number_not_by_text(self):
        expected = ["2-1-1-1", "2-1-1-10", "2-10-1-1", "9-8-7-6", "10-1", "10-1-1-2", "31-1-2-3", "A-2", "A-10", "B1-1"]
        mixed = expected[:]
        random.Random(4).shuffle(mixed)
        self.assertEqual(expected, sorted(mixed, key=shelf_key))

    def test_groups_by_customer_and_sorts_across_files_and_kinds(self):
        first = self.pdf("takkyubin.pdf", [page_text(1, "10-1-1-1"), page_text(2, "2-1-1-1"), page_text(3, "5-1-1-1", "10030")])
        second = self.pdf("nekopos.pdf", [page_text(4, "9-1-1-1", kind="投函"), page_text(5, "1-9-1-1", kind="投函")])
        batch = read_labels([first, second, first])
        self.assertEqual(["10029", "10030"], list(batch.groups))
        together = write_group(batch, "10029", False, self.root / "out")
        self.assertEqual(["10029_宅急便和投函_4张.pdf"], [path.name for path in together])
        self.assertEqual(["1-9-1-1", "2-1-1-1", "9-1-1-1", "10-1-1-1"], self.shelves(together[0]))
        apart = write_group(batch, "10029", True, self.root / "out", together)
        self.assertEqual([["2-1-1-1", "10-1-1-1"], ["1-9-1-1", "9-1-1-1"]], [self.shelves(path) for path in apart])
        self.assertEqual({path.name for path in apart}, {path.name for path in (self.root / "out").iterdir()})
        self.assertEqual(["10030_宅急便_1张.pdf"], [p.name for p in write_group(batch, "10030", True, self.root / "out")])

    def test_labels_are_copied_unchanged(self):
        source = self.pdf("a.pdf", [page_text(n, f"{n}-1") for n in (3, 1, 2)])
        result = write_group(read_labels([source]), "10029", False, self.root / "out")[0]
        with fitz.open(source) as old, fitz.open(result) as new:
            by_number = {extract_label_id(page.get_text()): page for page in old}
            for page in new:
                before = by_number[extract_label_id(page.get_text())]
                self.assertEqual(before.rect, page.rect)
                self.assertEqual(before.get_pixmap().samples, page.get_pixmap().samples)

    def test_large_batch_keeps_every_label_once_in_order(self):
        generator = random.Random(7)
        shelves = ["-".join(str(generator.randint(1, 30)) for _ in range(4)) for _ in range(300)]
        source = self.pdf("big.pdf", [page_text(n, shelf) for n, shelf in enumerate(shelves)])
        result = write_group(read_labels([source]), "10029", False, self.root)[0]
        self.assertEqual(sorted(shelves, key=lambda s: [int(x) for x in s.split("-")]), self.shelves(result))

    def test_pages_without_a_marker_are_skipped(self):
        batch = read_labels([self.pdf("a.pdf", [page_text(1), page_text(2, item="3-1-1-1 *2")])])
        self.assertEqual((1, 1, []), (batch.count, batch.skipped, batch.warnings))

    def test_warnings(self):
        batch = read_labels([
            self.pdf("a.pdf", [page_text(1), page_text(2), page_text(3, item="*1")]), self.pdf("b.pdf", [page_text(1)])])
        self.assertEqual((2, 0), (batch.count, batch.skipped))
        self.assertEqual(
            ["同一单可能出了两个单号，请核对：a.pdf 第 1 页 和 a.pdf 第 2 页", "有单件订单没印货架，没有放进来：a.pdf 第 3 页",
             "重复的面单只保留一张：b.pdf 第 1 页"], batch.warnings)

    def test_unusable_files_are_explained(self):
        broken = self.root / "broken.pdf"
        broken.write_bytes(b"no")
        for path, reason in ((broken, "打不开"), (self.pdf("empty.pdf", [[]]), "读不出文字"),
                             (self.pdf("cut.pdf", [page_text(1, item="LP[1-1-1")]), "标记不完整")):
            with self.subTest(path.name), self.assertRaisesRegex(SortError, reason):
                read_labels([path])

    def test_changed_file_is_refused(self):
        batch = read_labels([self.pdf("a.pdf", [page_text(1, "1-1"), page_text(2, "2-1")])])
        self.pdf("a.pdf", [page_text(2, "2-1"), page_text(1, "1-1")])
        with self.assertRaisesRegex(SortError, "重新放入"):
            write_group(batch, "10029", False, self.root / "out")
        self.assertEqual([], list((self.root / "out").iterdir()))


class PositionTest(FilesCase):
    def ink(self, path, number=0):
        """Ink borders of a page in tenths of a millimetre: left, top, right, bottom."""
        with fitz.open(path) as document:
            picture = document[number].get_pixmap(dpi=254, colorspace=fitz.csGRAY)
            self.assertEqual((326, 561), tuple(document[number].rect.br))
        width, height, data = picture.width, picture.height, picture.samples
        columns = [x for x in range(width) if min(data[x::width]) < 128]
        rows = [y for y in range(height) if min(data[y * width:(y + 1) * width]) < 128]
        return columns[0], rows[0], columns[-1], rows[-1]

    def written(self, pages, positions, **options):
        source = self.pdf("source.pdf", pages)
        return source, write_group(read_labels([source]), "10029", options.get("split", False), self.root / "out", (), positions)

    def assertMoved(self, expected, before, after):
        for wanted, old, new in zip(expected, before, after):
            self.assertAlmostEqual(wanted, new - old, delta=1)

    def test_default_is_seven_point_nine_to_the_left(self):
        source, files = self.written([page_text(1, kind="宅急便")], {"宅急便": DEFAULT_POSITION})
        self.assertMoved((-79, 0, -79, 0), self.ink(source), self.ink(files[0]))

    def test_each_type_moves_by_its_own_values(self):
        pages = [page_text(1, "1-1"), page_text(2, "2-1", kind="投函")]
        source, files = self.written(pages, {"宅急便": LabelPrintAdjustment(25, -30), "投函": LabelPrintAdjustment()})
        self.assertEqual(["1-1", "2-1"], self.shelves(files[0]))
        self.assertMoved((25, -30, 25, -30), self.ink(source, 0), self.ink(files[0], 0))
        self.assertEqual(self.ink(source, 1), self.ink(files[0], 1))

    def test_scale_keeps_the_centre(self):
        source, files = self.written([page_text(1)], {"宅急便": LabelPrintAdjustment(0, 0, 900)})
        before, after = self.ink(source), self.ink(files[0])
        for old, new, middle in zip(before, after, (575, 990, 575, 990)):
            self.assertAlmostEqual(middle + (old - middle) * .9, new, delta=2)

    def test_hidden_text_beside_the_page_is_ignored(self):
        source = self.pdf("source.pdf", [page_text(1)])
        with fitz.open(source) as document:
            document[0].insert_text((350, 300), "hidden")
            document.saveIncr()
        self.assertEqual(1, len(write_group(read_labels([source]), "10029", False, self.root / "out", (), {"宅急便": DEFAULT_POSITION})))

    def test_content_never_leaves_the_paper(self):
        for position in (LabelPrintAdjustment(-150), LabelPrintAdjustment(0, -150), LabelPrintAdjustment(0, 0, 1500)):
            with self.subTest(position), self.assertRaisesRegex(SortError, "超出纸边"):
                self.written([page_text(1)], {"宅急便": position})
        self.assertEqual([], list((self.root / "out").iterdir()))


class PrintPageTest(FilesCase):
    def setUp(self):
        super().setUp()
        self.app = QApplication.instance() or QApplication([])
        home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(home.cleanup)
        for patcher in (patch.object(PathManager, "writable_base_dir", staticmethod(lambda: Path(home.name))),
                        patch("os.startfile", create=True)):
            self.startfile = patcher.start()
            self.addCleanup(patcher.stop)
        self.window = DeskWindow()
        self.window.settings.update(volume=0, alarm_when_muted=False)
        self.addCleanup(dispose, self.window)
        self.page = self.window.print
        self.files = [str(self.pdf("t.pdf", [page_text(1, "2-1"), page_text(2, "1-1", "10030")])),
                      str(self.pdf("n.pdf", [page_text(3, "1-1", kind="投函")]))]

    def wait(self, page=None):
        page, end = page or self.page, time.time() + 20
        while page.busy and time.time() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertFalse(page.busy)

    def test_each_group_has_its_own_choice(self):
        self.page.add_files(self.files[:1])
        self.wait()
        self.page.add_files(self.files[1:])
        self.wait()
        self.assertEqual(["10029", "10030"], list(self.page.rows))
        row = self.page.rows["10029"]
        row.on_action()
        self.wait()
        self.assertEqual(["10029_宅急便和投函_2张.pdf"], [path.name for path in row.files])
        self.startfile.assert_called_once_with(row.files[0])
        self.assertEqual("生成剩下 1 组", self.page.go.text())
        row.choices.button(1).click()
        self.assertEqual({"10029": True}, self.window.settings["print_split"])
        self.assertEqual("全部生成", self.page.go.text())
        self.page.on_go()
        self.wait()
        self.assertEqual({"10029_宅急便_1张.pdf", "10029_投函_1张.pdf", "10030_宅急便_1张.pdf"},
                         {path.name for path in self.page.folder.iterdir()})
        self.assertEqual("选下一批", self.page.go.text())
        self.assertEqual([1, 2], sorted(r["success"] for r in self.window.data.get_records()))

    def test_position_is_saved_and_makes_old_files_stale(self):
        view = self.page.position
        self.assertEqual({"宅急便": DEFAULT_POSITION, "投函": DEFAULT_POSITION}, view.positions)
        self.page.add_files(self.files)
        self.wait()
        self.page.on_go()
        self.wait()
        self.assertEqual("选下一批", self.page.go.text())
        self.page.show_position()
        view.fields["投函"][0].setValue(-5)
        self.assertEqual("向左 5.0 毫米", view.texts["投函"].text())
        self.page.on_go()
        self.assertEqual("生成剩下 1 组", self.page.go.text())  # 10030 has no 投函 label
        self.page.on_go()
        self.wait()
        self.assertEqual("选下一批", self.page.go.text())
        self.assertEqual(2, len(list(self.page.folder.iterdir())))
        again = DeskWindow()
        self.addCleanup(dispose, again)
        self.assertEqual(-50, again.print.position.positions["投函"].offset_x_tenth_mm)
        self.assertEqual(-79, again.print.position.positions["宅急便"].offset_x_tenth_mm)

    def test_damaged_position_settings_fall_back_to_the_default(self):
        for saved in (None, "x", {"宅急便": {"offset_x_tenth_mm": 9999}}):
            self.assertEqual(DEFAULT_POSITION, load_positions({"label_position": saved})["宅急便"])

    def test_labels_without_shelves_explain_what_to_do(self):
        self.page.add_files([str(self.pdf("plain.pdf", [page_text(1, item="*1")]))])
        self.wait()
        self.assertIn("文件粘贴", self.page.message.text())
        self.assertEqual("选择 PDF", self.page.go.text())

    def test_dropping_on_a_home_tile_opens_that_station(self):
        self.window.show()
        self.app.processEvents()
        home = self.window.home
        centre = home.mapTo(self.window, home.tiles["print"].geometry().center())
        event = SimpleNamespace(
            mimeData=lambda: SimpleNamespace(urls=lambda: [SimpleNamespace(isLocalFile=lambda: True, toLocalFile=lambda: self.files[0])]),
            position=lambda: QPointF(centre), acceptProposedAction=lambda: None)
        self.window.dropEvent(event)
        self.wait()
        self.assertIs(self.page, self.window.stack.currentWidget())
        self.assertEqual(2, self.page.batch.count)


if __name__ == "__main__":
    unittest.main()
