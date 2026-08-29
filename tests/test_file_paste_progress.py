import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QProgressBar, QPushButton

from modules.file_paste.converter import ConversionCancelled, ConversionControl, ConversionError
from ui import main_window


class FilePasteProgressTest(unittest.TestCase):
    @staticmethod
    def progress_window():
        QApplication.instance() or QApplication([])
        window = type("ProgressWindow", (), {})()
        window.excel_progress_bar = QProgressBar()
        window.excel_progress_status = QLabel()
        window.excel_pause_button = QPushButton()
        window.excel_cancel_button = QPushButton()
        window.excel_conversion_control = ConversionControl()
        window.close_excel_progress_and_report = lambda: None
        return window

    def test_background_worker_returns_the_module_result(self):
        expected = {"output_path": "C:/temp/output.xlsx"}

        class Registry:
            def run(self, module_id, context):
                self.module_id = module_id
                self.context = context
                return type("Result", (), {"ok": True, "data": expected, "message": ""})()

        registry = Registry()
        worker = main_window.ExcelConversionWorker(registry, {"source_path": "source.xlsx"})
        results = []
        errors = []
        worker.finished.connect(results.append)
        worker.failed.connect(errors.append)

        worker.run()

        self.assertEqual(registry.module_id, "file_paste")
        self.assertEqual(results, [expected])
        self.assertEqual(errors, [])

    def test_background_worker_forwards_conversion_progress(self):
        expected = {"output_path": "C:/temp/output.xlsx"}

        class Registry:
            def run(self, module_id, context):
                context["progress_callback"]({
                    "phase": "reading",
                    "message": "正在读取数据（1/1）",
                    "current": 1,
                    "total": 1,
                    "indeterminate": False,
                })
                return type("Result", (), {"ok": True, "data": expected, "message": ""})()

        worker = main_window.ExcelConversionWorker(Registry(), {"source_path": "source.xlsx"})
        progress_events = []
        worker.progress.connect(progress_events.append)

        worker.run()

        self.assertEqual(len(progress_events), 1)
        self.assertEqual(progress_events[0]["phase"], "reading")
        self.assertEqual(progress_events[0]["current"], 1)

    def test_background_worker_reports_a_cancelled_conversion_without_error(self):
        class Registry:
            def run(self, module_id, context):
                raise ConversionCancelled()

        worker = main_window.ExcelConversionWorker(Registry(), {"source_path": "source.xlsx"})
        cancelled = []
        errors = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.failed.connect(errors.append)

        worker.run()

        self.assertEqual(cancelled, [True])
        self.assertEqual(errors, [])

    def test_real_progress_uses_rows_and_busy_bar_for_save(self):
        window = self.progress_window()

        main_window.MainWindow.on_excel_conversion_progress(window, {
            "phase": "writing",
            "message": "正在写入上传表（12/60）",
            "current": 12,
            "total": 60,
            "indeterminate": False,
        })

        self.assertEqual(window.excel_progress_bar.maximum(), 60)
        self.assertEqual(window.excel_progress_bar.value(), 12)
        self.assertEqual(window.excel_progress_status.text(), "正在写入上传表（12/60）")

        main_window.MainWindow.on_excel_conversion_progress(window, {
            "phase": "saving",
            "message": "正在保存上传表...",
            "indeterminate": True,
        })

        self.assertEqual(window.excel_progress_bar.maximum(), 0)
        self.assertEqual(window.excel_progress_status.text(), "正在保存上传表...")

    def test_pause_continue_and_cancel_control_conversion(self):
        window = self.progress_window()

        main_window.MainWindow.toggle_excel_conversion_pause(window)
        self.assertTrue(window.excel_conversion_control.paused)
        self.assertEqual(window.excel_pause_button.text(), "继续")

        main_window.MainWindow.toggle_excel_conversion_pause(window)
        self.assertFalse(window.excel_conversion_control.paused)
        self.assertEqual(window.excel_pause_button.text(), "暂停")

        main_window.MainWindow.cancel_excel_conversion(window)
        self.assertTrue(window.excel_conversion_control.cancelled)
        self.assertFalse(window.excel_pause_button.isEnabled())
        self.assertFalse(window.excel_cancel_button.isEnabled())
        self.assertIn("正在结束", window.excel_progress_status.text())

    def test_cancelled_task_does_not_show_a_false_completed_progress(self):
        window = self.progress_window()
        window.excel_progress_bar.setRange(0, 60)
        window.excel_progress_bar.setValue(12)
        window.excel_conversion_cancelled = True
        window.excel_pending_error = None

        with patch.object(main_window.QTimer, "singleShot"):
            main_window.MainWindow.finish_excel_progress(window)

        self.assertEqual(window.excel_progress_bar.maximum(), 60)
        self.assertEqual(window.excel_progress_bar.value(), 12)
        self.assertIn("任务已结束", window.excel_progress_status.text())

    def test_main_window_initializes_without_a_synthetic_excel_progress_timer(self):
        app = QApplication.instance() or QApplication([])
        window = main_window.MainWindow()
        try:
            self.assertFalse(hasattr(window, "excel_progress_timer"))
            self.assertTrue(hasattr(window, "excel_sender_input"))
            self.assertIn("客服号码", window.excel_sender_input.placeholderText())
        finally:
            window.close()
            app.processEvents()

    def test_module_forwards_the_sender_source_path(self):
        from modules.file_paste import module as file_paste_module

        expected = {"output_path": "C:/temp/output.xlsx"}
        with patch(
            "modules.file_paste.converter.UploadConverter.convert",
            return_value=expected,
        ) as convert:
            result = file_paste_module.run({
                "source_path": "one-piece.xlsx",
                "sender_source_path": "sender.xlsx",
                "output_dir": "C:/temp/output",
                "open_after": False,
            })

        self.assertTrue(result.ok)
        self.assertEqual(result.data, expected)
        self.assertEqual(convert.call_args.kwargs["sender_source_path"], "sender.xlsx")

    def test_generate_action_forwards_both_selected_files(self):
        QApplication.instance() or QApplication([])
        window = type("FilePasteWindow", (), {})()
        window.excel_input = QLineEdit("C:/temp/one-piece.xlsx")
        window.excel_sender_input = QLineEdit("C:/temp/sender.xlsx")
        window.excel_output_dir_input = QLineEdit("C:/temp/output")
        window.play_click_sound = lambda: None
        window.play_error_sound = lambda: None
        window.add_excel_log = lambda *args: None
        window.apply_file_paste_selection = lambda selection: (
            main_window.MainWindow.apply_file_paste_selection(window, selection)
        )
        calls = []
        window.start_excel_conversion = lambda *args: calls.append(args)

        selection = {
            "source_path": "C:/temp/one-piece.xlsx",
            "sender_source_path": "C:/temp/sender.xlsx",
            "source_type": "一件代发表格",
        }
        with patch(
            "modules.file_paste.converter.resolve_file_paste_sources",
            return_value=selection,
        ):
            main_window.MainWindow.convert_upload_excel(window)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "C:/temp/one-piece.xlsx")
        self.assertEqual(calls[0][1], main_window.Path("C:/temp/output"))
        self.assertEqual(calls[0][2], "C:/temp/sender.xlsx")

    def test_selecting_a_new_main_file_clears_the_previous_sender_file(self):
        QApplication.instance() or QApplication([])
        window = type("FilePasteWindow", (), {})()
        window.excel_input = QLineEdit("C:/temp/old-main.xlsx")
        window.excel_sender_input = QLineEdit("C:/temp/old-sender.xlsx")
        window.excel_source = "C:/temp/old-main.xlsx"
        window.excel_sender_source = "C:/temp/old-sender.xlsx"
        window.play_click_sound = lambda: None
        window.play_import_sound = lambda: None
        logs = []
        window.add_excel_log = lambda level, message: logs.append((level, message))
        window.clear_sender_excel = lambda **kwargs: main_window.MainWindow.clear_sender_excel(
            window,
            **kwargs,
        )

        with patch.object(
            main_window.QFileDialog,
            "getOpenFileName",
            return_value=("C:/temp/new-main.xlsx", ""),
        ):
            main_window.MainWindow.select_upload_excel(window)

        self.assertEqual(window.excel_input.text(), "C:/temp/new-main.xlsx")
        self.assertEqual(window.excel_sender_input.text(), "")
        self.assertEqual(window.excel_sender_source, "")
        self.assertTrue(any("原客服号码辅助表已清空" in message for _, message in logs))

    def test_same_main_and_sender_file_is_logged_and_not_started(self):
        QApplication.instance() or QApplication([])
        window = type("FilePasteWindow", (), {})()
        window.excel_input = QLineEdit("C:/temp/same.xlsx")
        window.excel_sender_input = QLineEdit("C:/temp/same.xlsx")
        window.excel_output_dir_input = QLineEdit("C:/temp/output")
        window.play_click_sound = lambda: None
        window.play_error_sound = lambda: None
        calls = []
        logs = []
        window.start_excel_conversion = lambda *args: calls.append(args)
        window.add_excel_log = lambda level, message: logs.append((level, message))

        with (
            patch.object(main_window, "show_warning") as warning,
            patch(
                "modules.file_paste.converter.resolve_file_paste_sources",
                side_effect=ConversionError("不能重复选择同一份 Excel。"),
            ),
        ):
            main_window.MainWindow.convert_upload_excel(window)

        self.assertEqual(calls, [])
        self.assertTrue(any(level == "ERROR" for level, _ in logs))
        warning.assert_called_once()

    def test_multi_select_auto_assigns_reversed_main_and_sender_files(self):
        QApplication.instance() or QApplication([])
        window = type("FilePasteWindow", (), {})()
        window.excel_input = QLineEdit()
        window.excel_sender_input = QLineEdit()
        window.excel_source = ""
        window.excel_sender_source = ""
        window.play_click_sound = lambda: None
        window.play_import_sound = lambda: None
        window.play_error_sound = lambda: None
        logs = []
        window.add_excel_log = lambda level, message: logs.append((level, message))
        window.apply_file_paste_selection = lambda selection: (
            main_window.MainWindow.apply_file_paste_selection(window, selection)
        )
        selection = {
            "source_path": "C:/temp/one-piece.xlsx",
            "sender_source_path": "C:/temp/sender.xlsx",
            "source_type": "一件代发表格",
        }

        with (
            patch.object(
                main_window.QFileDialog,
                "getOpenFileNames",
                return_value=(["C:/temp/sender.xlsx", "C:/temp/one-piece.xlsx"], ""),
            ),
            patch(
                "modules.file_paste.converter.resolve_file_paste_sources",
                return_value=selection,
            ) as resolve,
        ):
            main_window.MainWindow.select_excel_files(window)

        resolve.assert_called_once_with(
            ["C:/temp/sender.xlsx", "C:/temp/one-piece.xlsx"]
        )
        self.assertEqual(window.excel_input.text(), "C:/temp/one-piece.xlsx")
        self.assertEqual(window.excel_sender_input.text(), "C:/temp/sender.xlsx")
        self.assertTrue(any("已自动识别" in message for _, message in logs))

    def test_failed_multi_select_keeps_the_previous_valid_selection(self):
        QApplication.instance() or QApplication([])
        window = type("FilePasteWindow", (), {})()
        window.excel_input = QLineEdit("C:/temp/old-main.xlsx")
        window.excel_sender_input = QLineEdit("C:/temp/old-sender.xlsx")
        window.excel_source = "C:/temp/old-main.xlsx"
        window.excel_sender_source = "C:/temp/old-sender.xlsx"
        window.play_click_sound = lambda: None
        window.play_import_sound = lambda: None
        window.play_error_sound = lambda: None
        logs = []
        window.add_excel_log = lambda level, message: logs.append((level, message))

        with (
            patch.object(
                main_window.QFileDialog,
                "getOpenFileNames",
                return_value=(["C:/temp/wrong-one.xlsx", "C:/temp/wrong-two.xlsx"], ""),
            ),
            patch(
                "modules.file_paste.converter.resolve_file_paste_sources",
                side_effect=ConversionError("所选 Excel 组合不正确。"),
            ),
            patch.object(main_window, "show_warning") as warning,
        ):
            main_window.MainWindow.select_excel_files(window)

        self.assertEqual(window.excel_input.text(), "C:/temp/old-main.xlsx")
        self.assertEqual(window.excel_sender_input.text(), "C:/temp/old-sender.xlsx")
        self.assertEqual(window.excel_source, "C:/temp/old-main.xlsx")
        self.assertEqual(window.excel_sender_source, "C:/temp/old-sender.xlsx")
        self.assertTrue(any(level == "ERROR" for level, _ in logs))
        warning.assert_called_once()

    def test_failed_conversion_reenables_generate_button_and_logs_error(self):
        QApplication.instance() or QApplication([])
        window = type("FilePasteWindow", (), {})()
        window.excel_progress_dialog = None
        window.excel_progress_bar = None
        window.excel_progress_status = None
        window.excel_pause_button = None
        window.excel_cancel_button = None
        window.excel_generate_button = QPushButton()
        window.excel_generate_button.setEnabled(False)
        window.excel_conversion_cancelled = False
        window.excel_pending_error = "模拟匹配失败"
        logs = []
        window.add_excel_log = lambda level, message: logs.append((level, message))
        window.play_error_sound = lambda: None

        with patch.object(main_window, "show_warning") as warning:
            main_window.MainWindow.close_excel_progress_and_report(window)

        self.assertTrue(window.excel_generate_button.isEnabled())
        self.assertIsNone(window.excel_pending_error)
        self.assertTrue(any(level == "ERROR" for level, _ in logs))
        warning.assert_called_once_with(window, "提示", "模拟匹配失败")

    def test_progress_dialog_ignores_escape_rejection(self):
        app = QApplication.instance() or QApplication([])
        dialog = main_window.ExcelProgressDialog()
        dialog.show()
        app.processEvents()

        dialog.reject()

        self.assertTrue(dialog.isVisible())
        dialog.close()

    def test_quit_from_tray_cancels_active_conversion_before_quitting(self):
        control = ConversionControl()

        class Thread:
            @staticmethod
            def isRunning():
                return True

        window = type("TrayWindow", (), {})()
        window.excel_conversion_thread = Thread()
        window.excel_conversion_control = control
        window.excel_pause_button = None
        window.excel_cancel_button = None
        window.excel_progress_status = None
        window.excel_quit_after_cancellation = False

        with patch.object(main_window.QApplication, "quit") as application_quit:
            main_window.MainWindow.quit_from_tray(window)

        self.assertTrue(control.cancelled)
        self.assertTrue(window.excel_quit_after_cancellation)
        application_quit.assert_not_called()

    def test_thread_cleanup_finishes_a_pending_tray_quit(self):
        window = type("TrayWindow", (), {})()
        window.excel_conversion_worker = object()
        window.excel_conversion_thread = object()
        window.excel_quit_after_cancellation = True
        completed = []
        window.finish_application_quit = lambda: completed.append(True)

        main_window.MainWindow.clear_excel_conversion_worker(window)

        self.assertIsNone(window.excel_conversion_worker)
        self.assertIsNone(window.excel_conversion_thread)
        self.assertEqual(completed, [True])

    def test_success_message_describes_output_folder_and_file_count(self):
        message = main_window.file_paste_success_message({
            "output_dir": "C:/temp/黑猫上传表_20260716_120000",
            "output_paths": [
                "C:/temp/01_单SKU_第1份_999条.xlsx",
                "C:/temp/02_多SKU_第1份_201条.xlsx",
            ],
            "file_count": 2,
            "row_count": 1200,
            "source_type": "一件代发表格",
            "split_count": 0,
            "missing_count": 0,
            "address_overflow_count": 0,
            "quantity_issue_count": 0,
            "phone_merge_count": 1200,
        })

        self.assertIn("生成文件：2 份", message)
        self.assertIn("输出文件夹：C:/temp/黑猫上传表_20260716_120000", message)
        self.assertIn("01_单SKU_第1份_999条.xlsx", message)
        self.assertIn("逐单匹配客服号码：1200 单", message)
        self.assertIn("已自动打开输出文件夹", message)


if __name__ == "__main__":
    unittest.main()
