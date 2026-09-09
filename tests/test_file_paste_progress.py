import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openpyxl import Workbook, load_workbook
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QProgressBar, QPushButton

from core.modules.module_registry import ModuleRegistry
from modules.file_paste.converter import (
    ConversionCancelled,
    ConversionControl,
    ConversionError,
    ONE_PIECE_REQUIRED_HEADERS,
    YAMATO_SENDER_HEADERS,
)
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

    def test_real_phone_validation_reaches_error_dialog_without_recording_success(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            sender_path = Path(temp_dir) / "sender.xlsx"
            output_dir = Path(temp_dir) / "output"
            invalid_phone = "0800000000000001"
            main_row = {
                "参考单号": "TEST-UI-PHONE",
                "SKU": "TEST-SKU",
                "收件人": "検証用氏名",
                "收件电话": invalid_phone,
                "州": "東京都",
                "城市": "港区",
                "地址": "検証用住所",
                "收件邮编": "1050011",
                "数量": 1,
                "货架": "1-1",
                "运输方式": "宅急便",
                "客户编号": "12029",
            }
            sender_row = {
                "お客様管理番号(内部ID)": main_row["参考单号"],
                "お届け先電話番号": invalid_phone,
                "お届け先郵便番号": main_row["收件邮编"],
                "お届け先名": main_row["收件人"],
                "ご依頼主電話番号": "08000000001",
            }
            for path, headers, row, blank_rows in (
                (source_path, ONE_PIECE_REQUIRED_HEADERS, main_row, 2),
                (sender_path, YAMATO_SENDER_HEADERS, sender_row, 0),
            ):
                workbook = Workbook()
                try:
                    sheet = workbook.active
                    sheet.append(headers)
                    for _ in range(blank_rows):
                        sheet.append([None] * len(headers))
                    sheet.append([row[header] for header in headers])
                    workbook.save(path)
                finally:
                    workbook.close()

            window = SimpleNamespace(
                excel_progress_dialog=None,
                excel_progress_bar=None,
                excel_progress_status=None,
                excel_pause_button=None,
                excel_cancel_button=None,
                excel_generate_button=Mock(),
                excel_conversion_cancelled=False,
                excel_pending_error=None,
                excel_pending_result=None,
                add_excel_log=Mock(),
                play_error_sound=Mock(),
                handle_excel_conversion_success=Mock(),
                data_manager=Mock(),
                refresh_dashboard=Mock(),
                refresh_statistics=Mock(),
            )
            window.finish_excel_progress = (
                lambda: main_window.MainWindow.finish_excel_progress(window)
            )
            window.close_excel_progress_and_report = (
                lambda: main_window.MainWindow.close_excel_progress_and_report(window)
            )
            worker = main_window.ExcelConversionWorker(ModuleRegistry(), {
                "source_path": str(source_path),
                "sender_source_path": str(sender_path),
                "output_dir": str(output_dir),
                "open_after": False,
            })
            results = []
            errors = []
            worker.finished.connect(results.append)
            worker.failed.connect(errors.append)
            worker.failed.connect(
                lambda error: main_window.MainWindow.on_excel_conversion_failed(window, error)
            )

            with (
                patch.object(
                    main_window.QTimer,
                    "singleShot",
                    side_effect=lambda delay, callback: callback(),
                ),
                patch.object(main_window, "show_warning") as warning,
            ):
                worker.run()

            self.assertEqual(results, [])
            self.assertEqual(len(errors), 1)
            error = errors[0]
            self.assertIn("收件电话格式不正确 1 单", error)
            self.assertIn("主表第 4 行（收件电话）", error)
            self.assertIn("辅助表第 2 行（お届け先電話番号）", error)
            self.assertNotIn("收件电话不一致", error)
            self.assertNotIn(invalid_phone, error)
            self.assertNotIn(main_row["收件人"], error)
            self.assertNotIn(main_row["地址"], error)
            warning.assert_called_once_with(window, "提示", error)
            window.add_excel_log.assert_called_once_with(
                "ERROR", f"黑猫上传表生成失败: {error}"
            )
            window.excel_generate_button.setEnabled.assert_called_once_with(True)
            self.assertIsNone(window.excel_pending_error)
            window.handle_excel_conversion_success.assert_not_called()
            window.data_manager.add_record.assert_not_called()
            window.refresh_dashboard.assert_not_called()
            window.refresh_statistics.assert_not_called()
            self.assertTrue(output_dir.is_dir())
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_real_worker_normalizes_valid_twelve_digit_phone_roles_and_records_success(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "main.xlsx"
            sender_path = Path(temp_dir) / "sender.xlsx"
            output_dir = Path(temp_dir) / "output"
            main_row = {
                "参考单号": "TEST-UI-B2-PHONE",
                "SKU": "TEST-SKU",
                "收件人": "検証用氏名",
                "收件电话": "０８０-００００-００００１",
                "州": "東京都",
                "城市": "港区",
                "地址": "検証用住所",
                "收件邮编": "１０５－００１１",
                "数量": 1,
                "货架": "1-1",
                "运输方式": "宅急便",
                "客户编号": "12029",
            }
            sender_row = {
                "お客様管理番号(内部ID)": main_row["参考单号"],
                "お届け先電話番号": "080000000001",
                "お届け先郵便番号": "1050011",
                "お届け先名": main_row["收件人"],
                "ご依頼主電話番号": "０１２-３４５６-７８９０１",
            }
            for path, headers, row in (
                (source_path, ONE_PIECE_REQUIRED_HEADERS, main_row),
                (sender_path, YAMATO_SENDER_HEADERS, sender_row),
            ):
                workbook = Workbook()
                try:
                    workbook.active.append(headers)
                    workbook.active.append([row[header] for header in headers])
                    workbook.save(path)
                finally:
                    workbook.close()
            original_bytes = {
                path: path.read_bytes() for path in (source_path, sender_path)
            }
            window = SimpleNamespace(
                data_manager=Mock(),
                excel_input=Mock(),
                excel_sender_input=Mock(),
                excel_output_input=Mock(),
                add_excel_log=Mock(),
                refresh_dashboard=Mock(),
                refresh_statistics=Mock(),
                play_done_sound=Mock(),
            )
            window.excel_input.text.return_value = str(source_path)
            window.excel_sender_input.text.return_value = str(sender_path)
            worker = main_window.ExcelConversionWorker(ModuleRegistry(), {
                "source_path": str(source_path),
                "sender_source_path": str(sender_path),
                "output_dir": str(output_dir),
                "open_after": False,
            })
            results = []
            errors = []
            worker.finished.connect(results.append)
            worker.failed.connect(errors.append)
            worker.finished.connect(
                lambda result: main_window.MainWindow.handle_excel_conversion_success(
                    window, result
                )
            )

            with patch.object(main_window, "show_info") as info:
                worker.run()

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 1)
            result = results[0]
            self.assertEqual(result["row_count"], 1)
            self.assertEqual(result["phone_merge_count"], 1)
            self.assertGreater(len(result["output_paths"]), 0)
            for output_path in result["output_paths"]:
                workbook = load_workbook(output_path, data_only=True)
                try:
                    sheet = workbook.active
                    for coordinate, expected in (
                        ("I2", "080000000001"),
                        ("T2", "012345678901"),
                        ("K2", "1050011"),
                    ):
                        self.assertEqual(sheet[coordinate].value, expected)
                        self.assertEqual(sheet[coordinate].data_type, "s")
                    self.assertEqual(sheet["A2"].value, main_row["参考单号"])
                    self.assertEqual(sheet["AB2"].value, "LP[1-1/12029]")
                finally:
                    workbook.close()
            for path, before in original_bytes.items():
                self.assertEqual(path.read_bytes(), before)
            window.data_manager.add_record.assert_called_once()
            record = window.data_manager.add_record.call_args.args[0]
            self.assertEqual(record["type"], "文件粘贴")
            self.assertEqual((record["total"], record["success"], record["failed"]), (1, 1, 0))
            window.refresh_dashboard.assert_called_once_with()
            window.refresh_statistics.assert_called_once_with()
            info.assert_called_once()
            self.assertIn("逐单匹配客服号码：1 单", info.call_args.args[2])
            self.assertNotIn("已自动打开输出文件夹", info.call_args.args[2])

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
            "shipment_type_issue_count": 2,
            "phone_merge_count": 1200,
        })

        self.assertIn("生成文件：2 份", message)
        self.assertIn("输出文件夹：C:/temp/黑猫上传表_20260716_120000", message)
        self.assertIn("01_单SKU_第1份_999条.xlsx", message)
        self.assertIn("逐单匹配客服号码：1200 单", message)
        self.assertIn("红色标记字段为空：0 行", message)
        self.assertIn("运输方式待确认：2 行", message)
        self.assertIn("已自动打开输出文件夹", message)

    def test_success_message_reports_folder_open_warning_without_false_open_claim(self):
        warning = "无法自动打开输出文件夹，请手动打开。"
        output_dir = "C:/temp/synthetic-output"
        message = main_window.file_paste_success_message({
            "output_dir": output_dir,
            "output_paths": [f"{output_dir}/upload.xlsx"],
            "row_count": 2,
            "output_opened": False,
            "output_open_warning": warning,
        })

        self.assertIn("黑猫上传表生成完成", message)
        self.assertIn(f"输出文件夹：{output_dir}", message)
        self.assertIn(warning, message)
        self.assertNotIn("已自动打开输出文件夹", message)

    def test_success_message_does_not_claim_open_when_open_after_is_disabled(self):
        message = main_window.file_paste_success_message({
            "output_dir": "C:/temp/synthetic-output",
            "output_paths": ["C:/temp/synthetic-output/upload.xlsx"],
            "row_count": 2,
            "output_opened": False,
        })

        self.assertIn("可在上述输出文件夹中查看生成文件", message)
        self.assertIn("运输方式待确认：0 行", message)
        self.assertNotIn("已自动打开输出文件夹", message)

    def test_folder_open_warning_preserves_success_records_and_statistics(self):
        from core.data_manager import DataManager

        application_before = QApplication.instance()
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            with patch("core.data_manager.PathManager.data_dir", return_value=data_dir):
                manager = DataManager(data_dir)
                for record_type, total, success in (
                    ("扫码核对", 3, 2), ("面单打印", 5, 4),
                ):
                    manager.add_record({
                        "type": record_type,
                        "source": "synthetic-source",
                        "output": "synthetic-old-output",
                        "total": total,
                        "success": success,
                        "failed": total - success,
                        "elapsed": 1,
                    })
                previous_records = manager.get_records()
                manager.add_file_template(
                    "Synthetic preserved template", "合成模板",
                    Path(temp_dir) / "synthetic-template.xlsx",
                )
                templates_before = manager.templates_path.read_bytes()

                window = SimpleNamespace(
                    data_manager=manager,
                    excel_input=Mock(),
                    excel_sender_input=Mock(),
                    excel_output_input=Mock(),
                    stats_detail_text=Mock(),
                    home_recent_table=Mock(),
                    add_excel_log=Mock(),
                    play_done_sound=Mock(),
                )
                window.excel_input.text.return_value = str(Path(temp_dir) / "main.xlsx")
                window.excel_sender_input.text.return_value = str(Path(temp_dir) / "sender.xlsx")
                card_labels = {}
                for name in (
                    "home_today", "home_month", "home_fast", "stats_today",
                    "stats_month", "stats_all", "stats_fast",
                ):
                    label = Mock()
                    label.objectName.return_value = "InfoValue"
                    card = Mock()
                    card.findChildren.return_value = [label]
                    setattr(window, f"{name}_card", card)
                    card_labels[name] = label
                window.set_info_card_value = (
                    lambda card, value: main_window.MainWindow.set_info_card_value(
                        window, card, value
                    )
                )
                window.refresh_dashboard = Mock(
                    side_effect=lambda: main_window.MainWindow.refresh_dashboard(window)
                )
                window.refresh_statistics = Mock(
                    side_effect=lambda: main_window.MainWindow.refresh_statistics(window)
                )
                output_dir = Path(temp_dir) / "synthetic-output"
                warning = "无法自动打开输出文件夹，请手动打开。"
                result = {
                    "output_path": str(output_dir / "upload.xlsx"),
                    "output_dir": str(output_dir),
                    "output_paths": [str(output_dir / "upload.xlsx")],
                    "file_count": 1,
                    "row_count": 2,
                    "phone_merge_count": 2,
                    "source_type": "一件代发表格",
                    "output_opened": False,
                    "output_open_warning": warning,
                }

                with patch.object(main_window, "show_info") as info:
                    main_window.MainWindow.handle_excel_conversion_success(window, result)

                reopened = DataManager(data_dir)
                records = reopened.get_records()
                self.assertEqual(records[1:], previous_records)
                self.assertEqual(len(records), 3)
                self.assertEqual(records[0]["type"], "文件粘贴")
                self.assertEqual(records[0]["total"], 2)
                self.assertEqual(records[0]["success"], 2)
                self.assertEqual(records[0]["failed"], 0)
                self.assertEqual(records[0]["output"], result["output_dir"])
                self.assertEqual(
                    records[0]["source"], window.excel_input.text()
                    + " | 客服号码辅助表: " + window.excel_sender_input.text(),
                )
                stats = reopened.get_stats()["all"]
                self.assertEqual(
                    (stats["tasks"], stats["total"], stats["success"], stats["failed"]),
                    (3, 10, 8, 2),
                )
                self.assertEqual(manager.templates_path.read_bytes(), templates_before)
                window.refresh_dashboard.assert_called_once_with()
                window.refresh_statistics.assert_called_once_with()
                card_labels["stats_all"].setText.assert_called_once_with("10")
                self.assertIn(
                    "累计成功：8，失败：2",
                    window.stats_detail_text.setText.call_args.args[0],
                )
                window.home_recent_table.setRowCount.assert_called_once_with(3)
                window.excel_output_input.setText.assert_called_once_with(str(output_dir))
                window.play_done_sound.assert_called_once_with()
                info.assert_called_once()
                self.assertEqual(info.call_args.args[:2], (window, "完成"))
                message = info.call_args.args[2]
                self.assertIn(warning, message)
                self.assertIn(str(output_dir), message)
                self.assertNotIn("已自动打开输出文件夹", message)
                self.assertEqual(
                    {path.name for path in data_dir.iterdir()},
                    {"records.json", "templates.json"},
                )
        self.assertIs(QApplication.instance(), application_before)


if __name__ == "__main__":
    unittest.main()
