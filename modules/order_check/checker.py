"""The release rule: a parcel may leave only when its outbound number and SKU both match.

Scan the number first, then the SKU. Anything unexpected blocks, and an unknown
number also forgets the previous order, so its SKU can never release that order.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import unicodedata

from modules.scan_check.co_creation_source import filter_single_item_pending_orders

KEEP_DAYS = 14
REASONS = {  # wording of the shared filter -> what the operator needs to know
    "多条商品": "这一单有多种商品", "数量不是 1": "这一单不止 1 件", "状态不是": "这一单不是待发货",
    "SKU 为空": "网站上没有这一单的 SKU",
}


class CheckError(Exception):
    """A problem explained for the user."""


@dataclass(frozen=True)
class Order:
    number: str
    sku: str
    added: str = ""


@dataclass(frozen=True)
class Result:
    state: str  # sku, pass, block or hold; also the name of the sound
    text: str
    number: str = ""
    sku: str = ""
    scanned: str = ""  # the wrong SKU, when that is the problem


def clean(code):
    """Scanner input without spaces, width differences or the barcode's a...a frame."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(code or ""))).upper()
    framed = re.fullmatch(r"[A-D](\d{10,14})[A-D]", text)
    if framed:
        return framed.group(1)
    return text.replace("-", "") if re.fullmatch(r"\d{4}-\d{4}-\d{4}", text) else text


def split_orders(records):
    """(single-piece orders, {number: why it cannot be checked here}) from website or Excel rows."""
    rows = []
    for record in records:
        row = dict(record)
        if re.search(r"[,，、+\n]", str(row.get("SKU") or "")):
            row["SKU"] = "多种\n商品"  # several SKUs exported into one cell
        rows.append(row)
    batch = filter_single_item_pending_orders(rows)
    orders = {clean(row.order_number): Order(clean(row.order_number), row.sku.strip(), row.added_at)
              for row in batch.accepted_rows}
    excluded = {}
    for item in batch.excluded_orders:
        number = clean(item["order_number"])
        if number and not number.startswith("#"):
            excluded[number] = next((text for key, text in REASONS.items() if key in item["reason"]), item["reason"])
    return orders, excluded


class Checker:
    def __init__(self, path):
        self.path = Path(path)
        self.source, self.orders, self.excluded = "", {}, {}
        self.done, self.marked = {}, set()  # {number: time it was released}
        self.wrong = {}  # {number: the wrong SKU that was scanned for it last}
        self.blocked = 0
        self.current = None
        self._restore()

    # ---- counts -------------------------------------------------------
    @property
    def total(self):
        return len(self.orders)

    @property
    def released(self):
        return sum(number in self.done for number in self.orders)

    def waiting(self):
        return [order for number, order in self.orders.items() if number not in self.done]

    def status(self, number):
        """Why an order has not been released yet."""
        return "已标记" if number in self.marked else "SKU 不对" if number in self.wrong else "没扫"

    def released_by_day(self):
        days = {}
        for moment in self.done.values():
            days[moment[:10]] = days.get(moment[:10], 0) + 1
        return dict(sorted(days.items(), reverse=True))

    # ---- orders -------------------------------------------------------
    def load(self, records, source):
        """Replace the order list. Released orders stay released; vanished orders are gone."""
        orders, excluded = split_orders(records)
        if not orders and not excluded:
            raise CheckError("没有读到订单")
        self.orders, self.excluded, self.source = orders, excluded, source
        self.marked &= set(orders)
        self.wrong = {number: sku for number, sku in self.wrong.items() if number in orders}
        self.blocked, self.current = 0, None
        self.save()

    # ---- scanning -----------------------------------------------------
    def scan(self, raw):
        code, shown = clean(raw), str(raw or "").strip()
        if not code:
            return None
        if self.current and code == clean(self.current.sku):
            return self._release()
        if code in self.orders:
            order = self.orders[code]
            if code in self.done:
                self.current = None
                return Result("hold", "这一单已经放行过", code, order.sku)
            self.current = order
            return Result("sku", "请扫 SKU", code, order.sku)
        if code in self.excluded:
            self.current = None
            return self._block(f"拦截，{self.excluded[code]}", code)
        if re.fullmatch(r"\d{10,}", code):
            self.current = None
            return self._block("找不到这个单号", code)
        if self.current:
            self.wrong[self.current.number] = shown
            try:
                self.save()
            except OSError:
                pass  # only the reason in the list is lost, the parcel stays blocked
            return self._block("停！SKU 不对", self.current.number, self.current.sku, shown)
        return self._block("请先扫单号", scanned=shown)

    def _block(self, text, number="", sku="", scanned=""):
        self.blocked += 1
        return Result("block", text, number, sku, scanned)

    def _release(self):
        order = self.current
        self.done[order.number] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            self.save()
        except OSError:
            del self.done[order.number]  # unsaved, it could be sent twice after a restart
            return self._block("没能保存，先别发这一单", order.number, order.sku)
        self.marked.discard(order.number)
        self.wrong.pop(order.number, None)
        self.current = None
        return Result("pass", "放行", order.number, order.sku)

    def mark(self):
        """Put the current order aside; it can still be released later."""
        order, self.current = self.current, None
        if not order:
            return None
        self.marked.add(order.number)
        self.save()
        return Result("hold", "已标记，先别发", order.number, order.sku)

    # ---- storage ------------------------------------------------------
    def save(self):
        oldest = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
        self.done = {number: moment for number, moment in self.done.items() if moment[:10] >= oldest or number in self.orders}
        data = {"source": self.source, "orders": [[o.number, o.sku, o.added] for o in self.orders.values()],
                "excluded": self.excluded, "done": self.done, "marked": sorted(self.marked), "wrong": self.wrong}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.path)

    def _restore(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.orders = {number: Order(number, sku, added) for number, sku, added in data["orders"]}
            self.excluded, self.done = dict(data["excluded"]), dict(data["done"])
            self.marked, self.source = set(data["marked"]), str(data["source"])
            self.wrong = dict(data.get("wrong", {}))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Keep the damaged file for inspection instead of overwriting it.
            self.orders, self.excluded, self.done, self.marked, self.source, self.wrong = {}, {}, {}, set(), "", {}
            os.replace(self.path, self.path.with_name(f"{self.path.stem}_损坏_{datetime.now():%Y%m%d_%H%M%S}.json"))


def export_waiting(checker, folder):
    """Write the orders that have not been released to an Excel file and return its path."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    path = Path(folder) / f"未放行订单_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "未放行订单"
    sheet.append(["出库单号", "SKU", "状态", "扫到的 SKU", "添加时间"])
    for order in checker.waiting():
        sheet.append([order.number, order.sku, checker.status(order.number), checker.wrong.get(order.number, ""), order.added])
    for row in sheet.iter_rows():
        for cell in row:  # text keeps long numbers whole and never becomes a formula
            cell.data_type, cell.number_format = "s", "@"
            cell.font = Font(bold=cell.row == 1)
    for column, width in zip("ABCDE", (18, 26, 12, 26, 22)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes, sheet.auto_filter.ref = "A2", sheet.dimensions
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        book.save(path)
    except OSError as error:
        raise CheckError(f"保存不了，请检查文件夹能不能写入：{folder}") from error
    return path


def read_excel(path):
    """Rows of the website's order export, in the form split_orders expects."""
    from openpyxl import load_workbook
    path = Path(path)
    try:
        book = load_workbook(path, data_only=True, read_only=True)
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows = list(sheet.iter_rows(values_only=True))
        book.close()
    except Exception as error:
        raise CheckError(f"{path.name} 打不开，请用网站“导出订单”得到的 xlsx") from error
    headers = [str(value or "").strip() for value in rows[0]] if rows else []
    if not {"出库单号", "SKU", "数量", "状态"} <= set(headers):
        raise CheckError(f"{path.name} 里没有出库单号、SKU、数量和状态这几列")
    return [dict(zip(headers, row)) for row in rows[1:] if any(row)]
