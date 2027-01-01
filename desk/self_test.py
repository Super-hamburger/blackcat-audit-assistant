"""Checks that a packaged copy really works: BlackCatAuditAssistant.exe --self-test --self-test-output report.json"""
import json
from pathlib import Path
import tempfile
import traceback


def _check_files():
    from core.resource_manager import ResourceManager
    from desk.sounds import SOUNDS
    from desk.updates import app_version
    resources = ResourceManager()
    missing = [str(path) for path in [resources.icon("blackcat_desk.ico"), *(resources.asset("sounds", "desk", f"{name}.wav") for name in SOUNDS)]
               if not path.exists()]
    assert not missing, missing
    return app_version()


def _check_shelf_fill(folder):
    from openpyxl import Workbook, load_workbook
    from modules.shelf_fill.filler import generate, make_plan
    paths = []
    for name, rows in (("template", [["お客様管理番号", "品名１", "品名２"], ["T-1", "sku-a", "*1"]]),
                       ("orders", [["参考单号", "SKU", "数量", "货架", "客户编号"], ["T-1", "sku-a", "1", "1-2", "10001"]])):
        book = Workbook()
        for row in rows:
            book.active.append(row)
        paths.append(folder / f"{name}.xlsx")
        book.save(paths[-1])
    output = generate(make_plan(*paths), folder)["output"]
    text = load_workbook(output).active["C2"].value
    assert text == "LP[1-2/10001] *1", text
    return text


def _pdf(folder, pages):
    import fitz
    with fitz.open() as document:
        for lines in pages:
            page = document.new_page(width=327, height=562)
            for index, line in enumerate(lines):
                page.insert_text((40, 60 + 20 * index), line)
        document.save(folder / "labels.pdf")
    return str(folder / "labels.pdf")


def _check_label_sort(folder):
    from modules.label_sort.sorter import DEFAULT_POSITION, KINDS, read_labels, write_group
    source = _pdf(folder, [[f"LP[{shelf}/10001] *1", f"a40000000000{n}a"] for n, shelf in enumerate(("10-1", "2-1"))])
    batch = read_labels([source])
    files = write_group(batch, "10001", False, folder / "sorted", (), {kind: DEFAULT_POSITION for kind in KINDS})
    shelves = [label.shelf for label in batch.groups["10001"]]
    assert shelves == ["2-1", "10-1"] and len(files) == 1, shelves
    return shelves


def _check_compress(folder):
    from modules.label_compress.processor import LabelProcessor
    source = _pdf(folder, [[f"Tracking number: {412357689012 + n * 7919}"] for n in range(3)])
    result = LabelProcessor([source], str(folder / "zip"), batch_size=2, auto_zip=True, open_output=False, min_run_seconds=0).run()
    zips = len(list(Path(result["output_dir"]).glob("zip/*.zip")))
    assert result["success"] and zips == 2, (result.get("success"), zips)
    return zips


def _check_browser(folder):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.set_content("<p>ok</p>")
        text = page.inner_text("p")
        browser.close()
    assert text == "ok", text
    return text


def _check_scan(folder):
    from modules.order_check.checker import Checker
    checker = Checker(folder / "scan.json")
    checker.load([{"出库单号": "400000000001", "SKU": "sku-a", "数量": "1", "状态": "待发货"}], "test")
    states = [checker.scan(code).state for code in ("400000000001", "sku-b", "sku-a")]
    assert states == ["sku", "block", "pass"], states
    return states


def run(output=None):
    checks = []
    with tempfile.TemporaryDirectory(prefix="blackcat_self_test_", ignore_cleanup_errors=True) as root:
        for name, check in (("files", lambda _folder: _check_files()), ("file paste", _check_shelf_fill), ("label sort", _check_label_sort),
                            ("label compress", _check_compress), ("browser", _check_browser), ("scan check", _check_scan)):
            folder = Path(root) / name
            folder.mkdir()
            try:
                checks.append({"name": name, "ok": True, "message": str(check(folder))})
            except Exception:
                checks.append({"name": name, "ok": False, "message": traceback.format_exc()})
    report = {"ok": all(check["ok"] for check in checks), "checks": checks}
    if output:
        Path(output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1
