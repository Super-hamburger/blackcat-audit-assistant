import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
from PySide6.QtWidgets import QApplication, QMessageBox

from core.utils.path_manager import PathManager
from desk.pages import finished_count
from desk.sounds import effective_volume
from desk.window import DeskWindow
from modules.label_compress.pdf_engine import PdfEngine
from tests.desk_window import dispose


def make_pdf(path, numbers):
    with fitz.open() as document:
        for number in numbers:
            page = document.new_page()
            if number:
                page.insert_text((60, 90), f"tracking {number[:4]}-{number[4:8]}-{number[8:]}")
        document.save(path)
    return str(path)


def numbers(start, count):
    return [str(412300000000 + start * 7919 + i * 7919) for i in range(count)]


class DeskZipTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        base = patch.object(PathManager, "writable_base_dir", staticmethod(lambda: self.root))
        base.start()
        self.addCleanup(base.stop)
        self.window = DeskWindow()
        self.window.settings.update(open_output=False, volume=0, alarm_when_muted=False)
        self.addCleanup(self.close_window)
        self.page = self.window.zip
        self.page.output.set_folder(self.root / "out")

    def close_window(self):
        self.page.task.cancel()
        self.wait(lambda: not self.page.busy)
        self.settle_thread()
        dispose(self.window)

    def settle_thread(self):
        end = time.time() + .2
        while time.time() < end:
            self.app.processEvents()

    def wait(self, condition, seconds=20):
        end = time.time() + seconds
        while not condition() and time.time() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(condition())

    def run_files(self, *files, batch=3):
        self.page.batch.setValue(batch)
        self.page.add_files(list(files))
        self.page.on_go()
        self.wait(lambda: not self.page.busy)

    def test_splits_names_and_zips_like_before(self):
        labels = numbers(0, 7)
        first = make_pdf(self.root / "a.pdf", labels[:4])
        second = make_pdf(self.root / "b.pdf", labels[4:])
        self.run_files(first, second)
        self.assertEqual("done", self.page.state)
        out = Path(self.page.output_dir)
        self.assertEqual([labels[:3], labels[3:6], labels[6:]],
                         [sorted(p.stem for p in (out / f"batch_{i:03d}").iterdir()) for i in (1, 2, 3)])
        with zipfile.ZipFile(out / "zip" / "batch_001.zip") as archive:
            self.assertEqual({f"batch_001/{n}.pdf" for n in labels[:3]}, set(archive.namelist()))
        self.assertEqual(3, self.page.grid.count())
        self.assertEqual("7", self.page.number.text())
        self.assertEqual(7, finished_count(self.window.data.get_records(), "面单压缩", time.strftime("%Y")))

    def test_finished_files_are_selected_in_explorer(self):
        self.window.settings["open_output"] = True
        with patch("desk.zip_page.reveal", return_value=True) as reveal:
            self.run_files(make_pdf(self.root / "a.pdf", numbers(0, 7)))
            self.assertEqual(["batch_001.zip", "batch_002.zip", "batch_003.zip"], [p.name for p in reveal.call_args.args[0]])
            self.window.settings["auto_zip"] = False
            self.settle_thread()
            time.sleep(1)  # the run folder is named by the second
            self.run_files(make_pdf(self.root / "b.pdf", numbers(50, 4)))
            self.assertEqual(["batch_001", "batch_002"], [p.name for p in reveal.call_args.args[0]])
            self.assertEqual(2, reveal.call_count)

    def test_output_folder_default_choice_and_bad_folder(self):
        with patch.object(PathManager, "desktop_dir", staticmethod(lambda: self.root / "桌面")):
            window = DeskWindow()
            self.addCleanup(dispose, window)
            window.zip.output.edit.clear()  # an empty field means the default
            for day in ("2027-01-01", "2027-01-02"):  # left open overnight
                with patch("desk.output.time.strftime", return_value=day):
                    for field in (window.zip.output, window.paste.folder_field):
                        self.assertEqual(self.root / "桌面" / day, field.folder())
                        self.assertTrue((self.root / "桌面" / day).is_dir())
            self.assertFalse(window.settings.get("paste_output_dir"))
            window.paste.folder_field.set_folder(self.root / "mine")
            self.assertEqual(self.root / "mine", window.paste.folder_field.folder())
            self.assertEqual(str(self.root / "out"), self.window.settings["zip_output_dir"])
        blocked = self.root / "file.txt"
        blocked.write_text("x")
        self.page.output.set_folder(blocked / "sub")
        self.page.add_files([make_pdf(self.root / "a.pdf", numbers(0, 1))])
        self.page.on_go()
        self.assertEqual("ready", self.page.state)
        self.assertIn("换一个位置", self.page.notice_text.text())

    def test_duplicate_number_stops_and_explains(self):
        label = numbers(0, 1)[0]
        self.run_files(make_pdf(self.root / "dup.pdf", [label, label]))
        self.assertEqual("failed", self.page.state)
        self.assertIn(label, self.page.notice_text.text())
        self.assertFalse((Path(self.page.output_dir) / "zip").exists())
        self.assertEqual("面单压缩失败", self.window.data.get_records()[0]["type"])

    def test_unreadable_label_stops_and_names_the_page(self):
        self.run_files(make_pdf(self.root / "blank.pdf", [*numbers(0, 1), None]))
        self.assertEqual("failed", self.page.state)
        self.assertIn("blank.pdf 第 2 页", self.page.notice_text.text())
        self.assertTrue(list((Path(self.page.output_dir) / "unrecognized_pages").iterdir()))

    def test_stop_then_run_again(self):
        self.page.add_files([make_pdf(self.root / "long.pdf", numbers(0, 60))])
        read = PdfEngine.extract_text

        def slowly(engine, page):
            time.sleep(.03)
            return read(engine, page)

        with patch.object(PdfEngine, "extract_text", slowly):
            self.page.on_go()
            self.wait(lambda: self.page.number.text() != "0")
            self.page.on_go()
            self.assertEqual("stopping", self.page.state)
            self.wait(lambda: not self.page.busy)
        self.assertEqual("stopped", self.page.state)
        self.settle_thread()
        self.page.on_go()
        self.wait(lambda: not self.page.busy)
        self.assertEqual("done", self.page.state)

    def test_bad_and_repeated_files_are_refused(self):
        good = make_pdf(self.root / "good.pdf", numbers(0, 2))
        broken = self.root / "broken.pdf"
        broken.write_bytes(b"not a pdf")
        self.page.add_files([good, good, str(broken), str(self.root / "x.xlsx")])
        self.assertEqual(1, len(self.page.files))
        for text in ("good.pdf 已经在列表里", "broken.pdf 打不开", "x.xlsx 不是 PDF"):
            self.assertIn(text, self.page.notice_text.text())

    def test_next_batch_starts_with_an_empty_list(self):
        self.run_files(make_pdf(self.root / "one.pdf", numbers(0, 2)))
        self.page.add_files([make_pdf(self.root / "two.pdf", numbers(9, 3))])
        self.assertEqual(["two.pdf"], [Path(p).name for p, _n in self.page.files])

    def test_close_while_running_stops_first(self):
        self.window.show()
        self.page.add_files([make_pdf(self.root / "long.pdf", numbers(0, 80))])
        self.page.on_go()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.window.close()
        self.assertTrue(self.window.isVisible())
        self.wait(lambda: not self.window.isVisible())
        self.assertEqual("stopped", self.page.state)

    def test_old_settings_are_imported_but_not_changed(self):
        data = PathManager.data_dir()
        (data / "settings_desk.json").unlink()
        old = '{"batch_size": 55, "theme": "Ocean Blue"}'
        (data / "settings.json").write_text(old, encoding="utf-8")
        window = DeskWindow()
        self.addCleanup(dispose, window)
        self.assertEqual(55, window.zip.batch.value())
        window.zip.batch.setValue(56)
        self.assertEqual(old, (data / "settings.json").read_text(encoding="utf-8"))

    def test_alarm_ignores_mute_only_when_asked(self):
        self.assertEqual(35, effective_volume("block", {"volume": 0}))
        self.assertEqual(0, effective_volume("block", {"volume": 0, "alarm_when_muted": False}))
        self.assertEqual(0, effective_volume("click", {"volume": 80}))


if __name__ == "__main__":
    unittest.main()
