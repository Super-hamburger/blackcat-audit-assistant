"""Copy the Yamato template and add each order's shelf from the one-piece table.

The template is the main table and its layout must not change. Only 品名２ is
edited: the shelf goes first and the text that was already there follows it. The
shelf is LP[shelf/customer] for single-piece orders and the plain shelf otherwise.
The LP marker is what label printing reads back from the printed label.
"""
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import unicodedata

from openpyxl import load_workbook

from modules.file_paste.converter import (
    ConversionError, canonical_reference, is_strict_single_sku, make_pdf_label_marker, norm,
)
from modules.shelf_fill.patcher import PatchError, patch_column

TEMPLATE, ORDERS = "template", "orders"
ROLE_NAMES = {TEMPLATE: "黑猫模板", ORDERS: "一件代发表"}
TEMPLATE_HEADERS = {"reference": "お客様管理番号", "item2": "品名2"}
ORDER_HEADERS = {"reference": "参考单号", "shelf": "货架", "customer_id": "客户编号", "sku": "SKU", "quantity": "数量"}
ITEM_LIMIT = 50  # half-width characters, as the template header says


class FillError(Exception):
    """A problem with the files as a whole, explained for the user."""


@dataclass
class Plan:
    template: Path
    orders: Path
    good: dict = field(default_factory=dict)  # template row -> new 品名２ text
    problems: list = field(default_factory=list)  # (template row, reference, reason)
    extra_orders: int = 0  # orders that are not in the template

    @property
    def total(self):
        return len(self.good) + len(self.problems)


def _header(value):
    return "".join(unicodedata.normalize("NFKC", norm(value)).split())


def _find(headers, wanted, exact):
    found = {}
    for key, name in wanted.items():
        columns = [i for i, text in enumerate(headers) if (text == name if exact else text.startswith(name))]
        if len(columns) != 1:
            return None
        found[key] = columns[0]
    return found


def _read(path):
    """Return (role, columns, data rows as (row number, values))."""
    path = Path(path)
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        raise FillError(f"{path.name} 不是 xlsx 格式，请用 Excel 另存为 xlsx 再放进来")
    book = None
    try:
        book = load_workbook(path, data_only=True, read_only=True)
        sheet = book.worksheets[0]
        sheet.reset_dimensions()  # exported files sometimes declare a wrong size
        rows = [(number, values) for number, values in enumerate(sheet.iter_rows(values_only=True), start=1)
                if number == 1 or any(norm(value) for value in values)]
    except PermissionError as error:
        raise FillError(f"{path.name} 正被占用，请先在 Excel 里关闭它") from error
    except Exception as error:
        raise FillError(f"{path.name} 打不开，文件可能已损坏或加了密码") from error
    finally:
        if book:
            book.close()
    headers = [_header(value) for value in rows[0][1]] if rows else []
    template = _find(headers, TEMPLATE_HEADERS, exact=False)
    orders = _find(headers, ORDER_HEADERS, exact=True)
    if bool(template) == bool(orders):
        raise FillError(f"{path.name} 认不出来，需要黑猫宅急便模板或一件代发表")
    return (TEMPLATE, template, rows[1:]) if template else (ORDERS, orders, rows[1:])


def identify(path):
    """Return (role, number of orders)."""
    role, _columns, rows = _read(path)
    return role, len(rows)


def _cell(values, column):
    return norm(values[column]) if column < len(values) else ""


def _load_orders(path):
    role, columns, rows = _read(path)
    if role != ORDERS:
        raise FillError("缺少一件代发表")
    orders, conflicts = {}, set()
    for _number, values in rows:
        record = {key: _cell(values, column) for key, column in columns.items()}
        key = canonical_reference(record["reference"])
        if not key:
            continue
        if key in orders and orders[key] != record:
            conflicts.add(key)
        orders[key] = record
    return orders, conflicts


def _shelf_text(record):
    """Shelf marker for one order; raises ConversionError with a reason."""
    if not record["shelf"]:
        raise ConversionError("一件代发表里没有货架")
    if not is_strict_single_sku(record):
        return record["shelf"]
    if not (record["customer_id"].isascii() and record["customer_id"].isdigit()):
        raise ConversionError("客户编号为空或不是数字")
    try:
        return make_pdf_label_marker(record["shelf"], record["customer_id"], record["reference"])
    except ConversionError as error:
        raise ConversionError("货架里有不能用的符号，或者太长") from error


def _width(text):
    return sum(2 if unicodedata.east_asian_width(char) in "FWA" else 1 for char in text)


def make_plan(template, orders):
    plan = Plan(Path(template), Path(orders))
    role, columns, rows = _read(template)
    if role != TEMPLATE:
        raise FillError("缺少黑猫模板")
    if not rows:
        raise FillError("黑猫模板里没有订单")
    records, conflicts = _load_orders(orders)
    used = set()
    for number, values in rows:
        reference = _cell(values, columns["reference"])
        key = canonical_reference(reference)
        reason = ""
        if not key:
            reason = "模板里没有订单号"
        elif key not in records:
            reason = "一件代发表里没有这个订单"
        elif key in conflicts:
            reason = "一件代发表里有重复订单，内容不一样"
        used.add(key)
        if not reason:
            try:
                text = f"{_shelf_text(records[key])} {_cell(values, columns['item2'])}".strip()
                if _width(text) > ITEM_LIMIT:
                    raise ConversionError(f"品名２放不下货架，超过 {ITEM_LIMIT} 个字符")
            except ConversionError as error:
                reason = str(error)
        if reason:
            plan.problems.append((number, reference, reason))
            continue
        plan.good[number] = text
    plan.extra_orders = len(set(records) - used)
    if not used & set(records):
        raise FillError("两份表没有一个订单能对上，请检查是不是选错了文件")
    return plan


def _keep_rows(sheet, keep):
    """Keep the header and the given rows, in order, with their formatting."""
    targets = {1: 1} | {source: target for target, source in enumerate(keep, start=2)}
    heights = {targets[row]: size.height for row, size in sheet.row_dimensions.items() if row in targets}
    cells = {}
    for (row, column), cell in sheet._cells.items():
        if row in targets:
            cell.row = targets[row]
            cells[cell.row, column] = cell
    sheet._cells = cells  # far faster than copying 98 columns cell by cell
    for row, size in sheet.row_dimensions.items():
        size.height = heights.get(row)


def _set_text(cell, value):
    cell.value = value or None
    if value:
        cell.data_type = "s"  # never let a value starting with "=" become a formula


def _save(book, path):
    temporary = path.with_name(f".{path.stem}.{os.getpid()}.tmp.xlsx")
    try:
        book.save(temporary)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_upload_table(plan, path):
    """Patch a copy of the template, then read it back to prove nothing else changed."""
    _role, columns, before = _read(plan.template)
    temporary = path.with_name(f".{path.stem}.{os.getpid()}.tmp.xlsx")
    try:
        patch_column(plan.template, temporary, columns["item2"] + 1, plan.good)
        expected = []
        for row, values in before:
            if row in plan.good:
                values = [norm(value) for value in values]
                values += [""] * (columns["item2"] + 1 - len(values))
                values[columns["item2"]] = plan.good[row]
                expected.append(values)
        written = [[norm(value) for value in values] for _row, values in _read(temporary)[2]]
        if written != expected:
            raise PatchError("the written table does not match")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def generate(plan, output_dir=None):
    """Write the filled table, plus a second file when some orders have problems."""
    if make_plan(plan.template, plan.orders) != plan:
        raise FillError("文件刚刚被改过，请重新放入")
    if not plan.good:
        raise FillError("没有可以生成的订单")
    folder = Path(output_dir) if output_dir else plan.template.parent
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    result = {"output": folder / f"{plan.template.stem}_已补货架_{stamp}.xlsx", "problem_output": None}
    written = []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if plan.problems:
            book = load_workbook(plan.template)
            sheet = book.worksheets[0]
            reason_column = sheet.max_column + 1
            _set_text(sheet.cell(1, reason_column), "问题")
            for row, _reference, reason in plan.problems:
                _set_text(sheet.cell(row, reason_column), reason)
            _keep_rows(sheet, [row for row, _reference, _reason in plan.problems])
            result["problem_output"] = folder / f"{plan.template.stem}_问题订单_{stamp}.xlsx"
            _save(book, result["problem_output"])
            written.append(result["problem_output"])
        _write_upload_table(plan, result["output"])
    except (PatchError, ValueError) as error:
        for path in written:
            path.unlink(missing_ok=True)
        raise FillError("这份模板的保存方式和平时不一样，没有生成，请把模板发给开发者") from error
    except OSError as error:
        for path in written:
            path.unlink(missing_ok=True)
        raise FillError(f"保存不了，请检查文件夹能不能写入：{folder}") from error
    return result
