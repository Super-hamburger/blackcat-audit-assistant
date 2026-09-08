import json
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.scan_check.module import run as run_scan_check
from modules.file_paste.converter import recipient_names_match


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
APP_SPEC = importlib.util.spec_from_file_location("blackcat_app_entry", APP_PATH)
app = importlib.util.module_from_spec(APP_SPEC)
APP_SPEC.loader.exec_module(app)


class AppSelfTestTest(unittest.TestCase):
    def test_scan_check_health_check_has_no_state_file_side_effect(self):
        with tempfile.TemporaryDirectory() as root:
            runtime_dir = Path(root) / "runtime"
            state_path = runtime_dir / "scan_check_state.json"
            with patch(
                "modules.scan_check.state_store.PathManager.runtime_data_dir",
                return_value=runtime_dir,
            ):
                result = run_scan_check({"action": "health_check"})

            self.assertTrue(result.ok)
            self.assertEqual(result.data, {"module": "scan_check", "healthy": True})
            self.assertFalse(state_path.exists())

    def test_self_test_rejects_a_broken_truncated_recipient_path(self):
        def match_with_missing_codec(primary, sender):
            if primary != sender:
                raise LookupError("Simulated missing CP932 codec in packaged runtime")
            return recipient_names_match(primary, sender)

        with tempfile.TemporaryDirectory() as root:
            output_path = Path(root) / "self-test.json"
            with patch(
                "modules.file_paste.converter.recipient_names_match",
                side_effect=match_with_missing_codec,
            ):
                exit_code = app.run_self_test(output_path)
            report = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(exit_code, 1)
            self.assertFalse(report["ok"])
            failed_checks = [check for check in report["checks"] if not check["ok"]]
            self.assertTrue(any("CP932" in check["message"] for check in failed_checks))

    def test_self_test_discovers_and_health_checks_scan_check_module(self):
        with tempfile.TemporaryDirectory() as root:
            output_path = Path(root) / "self-test.json"

            exit_code = app.run_self_test(output_path)

            self.assertEqual(exit_code, 0)
            report = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertTrue(report["ok"])
            checks = {check["name"]: check for check in report["checks"]}
            self.assertIn("scan_check", checks["discover business modules"]["message"])
            self.assertIn("execute scan_check entry", checks)
            self.assertTrue(checks["execute scan_check entry"]["ok"])
            self.assertIn("health", checks["execute scan_check entry"]["message"].lower())


if __name__ == "__main__":
    unittest.main()
