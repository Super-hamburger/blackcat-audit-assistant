from collections import deque
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from core.modules.module_contract import ModuleResult
from modules.scan_check.state_store import ScanCheckStateStore


PENDING_REASONS = ("改发投函", "改发宅急便", "无 SKU", "SKU 被遮挡")
STATE_SCHEMA_VERSION = 1
STATE_KEY_SEPARATOR = "\u001f"


def normalize_code(value):
    text = "" if value is None else str(value)
    return re.sub(r"\s+", "", text).upper()


def display_value(value):
    if value is None:
        return ""
    text = str(value).strip()
    if text.endswith(".0"):
        return text[:-2]
    return text


@dataclass
class ScanItem:
    order_number: str
    sku: str
    product_name: str = ""
    quantity: int = 1
    scanned: int = 0
    row_number: int = 0

    @property
    def status(self):
        if self.scanned >= self.quantity:
            return "已完成"
        if self.scanned > 0:
            return "进行中"
        return "未开始"

    def to_dict(self):
        return {
            "order_number": self.order_number,
            "sku": self.sku,
            "product_name": self.product_name,
            "quantity": self.quantity,
            "scanned": self.scanned,
            "row_number": self.row_number,
        }


@dataclass
class ScanWave:
    wave_id: str
    name: str
    source_path: str
    imported_at: str
    orders: dict
    source_headers: list
    eligible_rows: list
    pending_row_indexes_by_key: dict
    matched_row_indexes: set


@dataclass
class PendingOrder:
    wave_id: str
    wave_name: str
    order_key: str
    order_number: str
    reason: str
    marked_at: str


@dataclass
class ScanCheckService:
    state_store: ScanCheckStateStore = field(default_factory=ScanCheckStateStore)
    waves: dict = field(default_factory=dict)
    current_wave_id: str = ""
    current_order: str = ""
    active: bool = False
    paused: bool = False
    total_scans: int = 0
    passed: int = 0
    failed: int = 0
    recent_logs: list = field(default_factory=list)
    pending_order_records: dict = field(default_factory=dict)
    last_persist_error: str = ""
    started_at: float = 0.0
    _selection_order_key: str = ""
    _selection_wave_ids: list = field(default_factory=list)

    order_aliases = ("出库单号", "出库单", "订单号", "单号", "参考单号", "发货单号", "order", "order no")
    sku_aliases = ("sku", "商品编码", "品番", "条码", "货号", "商品sku", "商品sku编码")
    qty_aliases = ("数量", "出库数量", "发货数量", "qty", "quantity", "件数")
    name_aliases = ("商品名称", "品名", "商品名", "名称", "product", "name")

    def __post_init__(self):
        self._restore_state()

    @property
    def loaded(self):
        return bool(self.waves)

    @property
    def source_path(self):
        wave = self._display_wave()
        return wave.source_path if wave else ""

    @property
    def orders(self):
        wave = self._display_wave()
        return wave.orders if wave else {}

    @property
    def source_headers(self):
        wave = self._display_wave()
        return wave.source_headers if wave else []

    @property
    def eligible_rows(self):
        wave = self._display_wave()
        return wave.eligible_rows if wave else []

    @property
    def pending_row_indexes_by_key(self):
        wave = self._display_wave()
        return wave.pending_row_indexes_by_key if wave else {}

    @property
    def matched_row_indexes(self):
        wave = self._display_wave()
        return wave.matched_row_indexes if wave else set()

    def load_excel(self, path, wave_name=None):
        from openpyxl import load_workbook

        source = Path(path)
        if not source.exists():
            raise FileNotFoundError(f"Excel 文件不存在：{source}")

        workbook = load_workbook(source, read_only=True, data_only=True)
        try:
            sheet = workbook.active
            rows = list(sheet.iter_rows(values_only=True))
        finally:
            workbook.close()
        if not rows:
            raise ValueError("Excel 文件为空。")

        header_index, headers = self._detect_header(rows)
        columns = self._detect_columns(headers)
        if columns["order"] is None or columns["sku"] is None:
            raise ValueError("未识别到出库单号列或 SKU 列，请检查 Excel 表头。")

        orders = {}
        source_headers = list(rows[header_index])
        eligible_rows = []
        pending_row_indexes_by_key = {}
        data_rows = rows[header_index + 1 :]
        source_column_count = max([len(source_headers), *(len(row) for row in data_rows)])
        source_headers.extend([None] * (source_column_count - len(source_headers)))
        for row_offset, row in enumerate(data_rows, start=header_index + 2):
            order = display_value(self._cell(row, columns["order"]))
            sku = display_value(self._cell(row, columns["sku"]))
            if not order or not sku:
                continue

            quantity = self._parse_quantity(self._cell(row, columns["qty"])) if columns["qty"] is not None else 1
            if quantity != 1:
                continue
            name = display_value(self._cell(row, columns["name"])) if columns["name"] is not None else ""
            order_key = normalize_code(order)
            sku_key = normalize_code(sku)
            if not order_key or not sku_key:
                continue

            source_row = list(row) + [None] * (source_column_count - len(row))
            source_row_index = len(eligible_rows)
            eligible_rows.append(source_row)
            pending_row_indexes_by_key.setdefault((order_key, sku_key), deque()).append(source_row_index)

            if order_key not in orders:
                orders[order_key] = {
                    "order_number": order,
                    "items": {},
                    "row_numbers": [],
                }
            orders[order_key]["row_numbers"].append(row_offset)

            items = orders[order_key]["items"]
            if sku_key not in items:
                items[sku_key] = ScanItem(
                    order_number=order,
                    sku=sku,
                    product_name=name,
                    quantity=quantity,
                    row_number=row_offset,
                )
            else:
                items[sku_key].quantity += quantity
                if not items[sku_key].product_name and name:
                    items[sku_key].product_name = name

        if not orders:
            raise ValueError("Excel 中没有可用的出库单号和 SKU 数据。")

        imported_at = datetime.now().astimezone().isoformat(timespec="seconds")
        wave_id = f"{imported_at}-{uuid4().hex[:8]}"
        wave = ScanWave(
            wave_id=wave_id,
            name=str(wave_name).strip() if wave_name is not None and str(wave_name).strip() else source.name,
            source_path=str(source),
            imported_at=imported_at,
            orders=orders,
            source_headers=source_headers,
            eligible_rows=eligible_rows,
            pending_row_indexes_by_key=pending_row_indexes_by_key,
            matched_row_indexes=set(),
        )

        self.waves[wave_id] = wave
        self.current_wave_id = wave_id
        self.current_order = ""
        self._clear_wave_selection()
        self.active = False
        self.paused = False
        self._append_log("", "", f"已导入波次：{wave.name}")
        self._persist()
        return self.summary()

    def start(self):
        if not self.loaded:
            return self._state("error", "请先导入 Excel。")
        self.active = True
        self.paused = False
        if not self.started_at:
            self.started_at = time.time()
        return self._state("started", "验单中，请扫描出库单号或 SKU。")

    def pause(self):
        if not self.loaded:
            return self._state("error", "请先导入 Excel。")
        self.paused = not self.paused
        if self.paused:
            return self._state("paused", "已暂停扫码验单。")
        self.active = True
        return self._state("resumed", "已继续扫码验单。")

    def scan(self, raw_code):
        code = normalize_code(raw_code)
        shown_code = str(raw_code or "").strip()
        if not self.loaded:
            return self._fail(shown_code, "", "未导入 Excel", count_scan=False)
        if not self.active:
            return self._fail(shown_code, "", "请先点击开始验单", count_scan=False)
        if self.paused:
            return self._fail(shown_code, "", "当前已暂停", count_scan=False)
        if not code:
            return self._fail("", "", "扫码内容为空", count_scan=False)

        candidate_wave_ids = [wave.wave_id for wave in self.waves.values() if code in wave.orders]
        if len(candidate_wave_ids) == 1:
            return self._select_order(candidate_wave_ids[0], code)
        if len(candidate_wave_ids) > 1:
            self.current_wave_id = ""
            self.current_order = ""
            self._selection_order_key = code
            self._selection_wave_ids = candidate_wave_ids
            choices = [self._wave_choice(self.waves[wave_id], code) for wave_id in candidate_wave_ids]
            return self._state(
                "wave_selection_required",
                "该出库单号存在于多个波次，请选择波次。",
                wave_choices=choices,
            )

        return self._confirm_item(code, shown_code, count_scan=True)

    def select_wave_for_current_order(self, wave_id):
        if not self._selection_order_key or wave_id not in self._selection_wave_ids:
            result = self._state("error", "所选波次不在当前出库单的候选范围内。")
            result["result"] = "block"
            return result
        return self._select_order(wave_id, self._selection_order_key)

    def select_wave(self, wave_id):
        wave = self.waves.get(wave_id)
        if not wave:
            result = self._state("error", "所选波次不存在。")
            result["result"] = "block"
            return result
        self.current_wave_id = wave_id
        self.current_order = ""
        self._clear_wave_selection()
        return self._state("wave_selected", f"已切换波次：{wave.name}。")

    def cancel_wave_selection(self):
        self.current_wave_id = ""
        self.current_order = ""
        self._clear_wave_selection()
        return self._state("wave_selection_cancelled", "重复单号：请先选择正确波次。")

    def confirm_current_item(self, sku):
        shown_sku = str(sku or "").strip()
        if not self.loaded:
            return self._fail(shown_sku, "", "未导入 Excel", count_scan=False)
        if not self.active:
            return self._fail(shown_sku, "", "请先点击开始验单", count_scan=False)
        if self.paused:
            return self._fail(shown_sku, "", "当前已暂停", count_scan=False)
        return self._confirm_item(normalize_code(sku), shown_sku, count_scan=False)

    def mark_current_order_pending(self, reason):
        if reason not in PENDING_REASONS:
            result = self._state("error", "待处理原因无效。")
            result["result"] = "block"
            return result
        wave = self._current_wave()
        if not wave or not self.current_order or self.current_order not in wave.orders:
            result = self._state("error", "请先选择出库单。")
            result["result"] = "block"
            return result

        order = wave.orders[self.current_order]
        record = PendingOrder(
            wave_id=wave.wave_id,
            wave_name=wave.name,
            order_key=self.current_order,
            order_number=order["order_number"],
            reason=reason,
            marked_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        self.pending_order_records[self._pending_key(wave.wave_id, self.current_order)] = record
        self._append_log(order["order_number"], "", f"标记待处理：{reason}")
        self._persist()
        return self._state("pending", f"已标记待处理，不可放行：{reason}。")

    def pending_orders(self):
        records = sorted(
            self.pending_order_records.values(),
            key=lambda record: record.marked_at,
            reverse=True,
        )
        result = []
        for record in records:
            wave = self.waves.get(record.wave_id)
            order = wave.orders.get(record.order_key) if wave else None
            result.append({
                "wave_id": record.wave_id,
                "wave_name": record.wave_name,
                "order_number": record.order_number,
                "reason": record.reason,
                "marked_at": record.marked_at,
                "sku_progress": self._order_progress(order),
            })
        return result

    def export_pending_orders(self, output_path):
        output = Path(output_path)
        if output.suffix.lower() != ".xlsx":
            output = output.with_suffix(".xlsx")
        output.parent.mkdir(parents=True, exist_ok=True)

        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "待处理订单"
        sheet.append(["波次", "出库单号", "原因", "标记时间", "SKU 进度"])
        for record in self.pending_orders():
            sheet.append([
                record["wave_name"],
                record["order_number"],
                record["reason"],
                record["marked_at"],
                record["sku_progress"],
            ])
        workbook.save(output)
        workbook.close()
        return str(output)

    def clear_all_data(self):
        try:
            self.state_store.clear()
        except OSError as error:
            self.last_persist_error = f"本机验单状态清空失败：{error}"
            result = self._state("error", self.last_persist_error)
            result["result"] = "block"
            return result
        self._reset_memory()
        return self.summary()

    def current_items(self):
        wave = self._current_wave()
        if not wave or not self.current_order or self.current_order not in wave.orders:
            return []
        return list(wave.orders[self.current_order]["items"].values())

    def current_order_number(self):
        wave = self._current_wave()
        if not wave or not self.current_order or self.current_order not in wave.orders:
            return ""
        return wave.orders[self.current_order]["order_number"]

    def progress_percent(self):
        total = sum(len(wave.eligible_rows) for wave in self.waves.values())
        matched = sum(len(wave.matched_row_indexes) for wave in self.waves.values())
        return int(round(matched * 100 / total)) if total else 0

    def summary(self):
        order_count = sum(len(wave.orders) for wave in self.waves.values())
        item_count = sum(len(order["items"]) for wave in self.waves.values() for order in wave.orders.values())
        total_quantity = sum(
            item.quantity
            for wave in self.waves.values()
            for order in wave.orders.values()
            for item in order["items"].values()
        )
        matched_count = sum(len(wave.matched_row_indexes) for wave in self.waves.values())
        matchable_count = sum(len(wave.eligible_rows) for wave in self.waves.values())
        pass_rate = (self.passed / self.total_scans * 100) if self.total_scans else 0
        current_wave = self._current_wave()
        return {
            "loaded": self.loaded,
            "active": self.active,
            "paused": self.paused,
            "source_path": self.source_path,
            "order_count": order_count,
            "item_count": item_count,
            "total_quantity": total_quantity,
            "waves": [self._wave_summary(wave) for wave in self.waves.values()],
            "wave_count": len(self.waves),
            "current_wave_id": current_wave.wave_id if current_wave else "",
            "current_wave_name": current_wave.name if current_wave else "",
            "current_order": self.current_order_number(),
            "current_order_key": self.current_order,
            "total_scans": self.total_scans,
            "local_scan_count": self.total_scans,
            "passed": self.passed,
            "failed": self.failed,
            "pass_rate": pass_rate,
            "matched_count": matched_count,
            "matchable_count": matchable_count,
            "progress_percent": self.progress_percent(),
            "unmatched_row_count": matchable_count - matched_count,
            "direct_release_order_count": self._direct_release_order_count(),
            "pending_order_count": len(self.pending_order_records),
            "recent_logs": self.recent_logs[:50],
            "last_persist_error": self.last_persist_error,
        }

    def unmatched_source_rows(self):
        wave = self._display_wave()
        if not wave:
            return []
        return [
            row
            for index, row in enumerate(wave.eligible_rows)
            if index not in wave.matched_row_indexes
        ]

    def export_unmatched_source_rows(self, output_path):
        output = Path(output_path)
        if output.suffix.lower() != ".xlsx":
            output = output.with_suffix(".xlsx")
        output.parent.mkdir(parents=True, exist_ok=True)

        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "未匹配源数据"
        sheet.append(self.source_headers)
        for row in self.unmatched_source_rows():
            sheet.append(row)
        workbook.save(output)
        workbook.close()
        return str(output)

    def _confirm_item(self, sku_key, shown_sku, count_scan):
        wave = self._current_wave()
        if not wave or not self.current_order:
            return self._fail(shown_sku, "", "请先扫描出库单号", count_scan=count_scan)
        order = wave.orders.get(self.current_order)
        if not order:
            self.current_order = ""
            return self._fail(shown_sku, "", "当前出库单不存在", count_scan=count_scan)

        item = order["items"].get(sku_key)
        if not item:
            return self._fail(order["order_number"], shown_sku, "SKU 不属于当前出库单", count_scan=count_scan)
        if item.scanned >= item.quantity:
            return self._fail(
                order["order_number"],
                item.sku,
                "该 SKU 已扫够数量",
                count_scan=count_scan,
                product_name=item.product_name,
            )

        pending_indexes = wave.pending_row_indexes_by_key.get((self.current_order, sku_key))
        if not pending_indexes:
            return self._fail(
                order["order_number"],
                item.sku,
                "该 SKU 已扫够数量",
                count_scan=count_scan,
                product_name=item.product_name,
            )

        item.scanned += 1
        wave.matched_row_indexes.add(pending_indexes.popleft())
        if count_scan:
            self.total_scans += 1
            self.passed += 1
        action = "匹配成功" if count_scan else "人工确认成功"
        self._append_log(order["order_number"], item.sku, action)
        self._persist()
        remaining_count = sum(
            max(order_item.quantity - order_item.scanned, 0)
            for order_item in order["items"].values()
        )
        is_pending = self._pending_key(wave.wave_id, self.current_order) in self.pending_order_records
        if is_pending:
            status = "pending"
            message = "已标记待处理，不可放行。"
        elif remaining_count:
            status = "matched"
            message = f"{action}，仍有 {remaining_count} 件待确认。"
        else:
            status = "matched"
            message = f"{action}，可以放行。"
        result = self._state(status, message, sku_key=sku_key)
        result["result"] = "pass"
        result["release_ready"] = not is_pending and remaining_count == 0
        return result

    def _select_order(self, wave_id, order_key):
        wave = self.waves.get(wave_id)
        if not wave or order_key not in wave.orders:
            result = self._state("error", "所选波次中不存在该出库单。")
            result["result"] = "block"
            return result
        self.current_wave_id = wave_id
        self.current_order = order_key
        self._clear_wave_selection()
        self._append_log(wave.orders[order_key]["order_number"], "", f"选中出库单（{wave.name}）")
        return self._state("order_selected", "已选中出库单。")

    def _state(self, status, message, sku_key=None, wave_choices=None):
        wave = self._current_wave()
        order_number = self.current_order_number()
        sku = ""
        product_name = ""
        if wave and self.current_order in wave.orders and sku_key in wave.orders[self.current_order]["items"]:
            item = wave.orders[self.current_order]["items"][sku_key]
            sku = item.sku
            product_name = item.product_name
        result = {
            "result": "neutral",
            "status": status,
            "message": message,
            "order_number": order_number,
            "sku": sku,
            "product_name": product_name,
            "time": time.strftime("%H:%M:%S"),
            "summary": self.summary(),
            "items": [item.to_dict() | {"status": item.status} for item in self.current_items()],
        }
        if wave_choices is not None:
            result["wave_choices"] = wave_choices
        return result

    def _fail(self, order_number, sku, reason, count_scan=True, product_name=""):
        if count_scan:
            self.total_scans += 1
            self.failed += 1
            self._persist()
        result = self._state("blocked", reason)
        result["result"] = "block"
        result["order_number"] = order_number or result.get("order_number", "")
        result["sku"] = sku
        result["product_name"] = product_name
        result["message"] = reason
        return result

    def _append_log(self, order_number, sku, result):
        self.recent_logs.insert(0, {
            "time": time.strftime("%H:%M:%S"),
            "order_number": order_number,
            "sku": sku,
            "result": result,
        })
        self.recent_logs = self.recent_logs[:100]

    def _display_wave(self):
        return self._current_wave() or (next(reversed(self.waves.values())) if self.waves else None)

    def _current_wave(self):
        return self.waves.get(self.current_wave_id)

    def _clear_wave_selection(self):
        self._selection_order_key = ""
        self._selection_wave_ids = []

    def _wave_choice(self, wave, order_key):
        return {
            "wave_id": wave.wave_id,
            "name": wave.name,
            "source_path": wave.source_path,
            "order_number": wave.orders[order_key]["order_number"],
        }

    def _wave_summary(self, wave):
        pending_order_count = 0
        completed_order_count = 0
        for order_key, order in wave.orders.items():
            if self._pending_key(wave.wave_id, order_key) in self.pending_order_records:
                pending_order_count += 1
                continue
            if all(item.scanned >= item.quantity for item in order["items"].values()):
                completed_order_count += 1
        return {
            "wave_id": wave.wave_id,
            "name": wave.name,
            "source_path": wave.source_path,
            "imported_at": wave.imported_at,
            "order_count": len(wave.orders),
            "completed_order_count": completed_order_count,
            "pending_order_count": pending_order_count,
            "matched_count": len(wave.matched_row_indexes),
            "matchable_count": len(wave.eligible_rows),
        }

    def _order_progress(self, order):
        if not order:
            return "0/0"
        items = order["items"].values()
        return f"{sum(item.scanned for item in items)}/{sum(item.quantity for item in items)}"

    def _direct_release_order_count(self):
        count = 0
        for wave in self.waves.values():
            for order_key, order in wave.orders.items():
                if self._pending_key(wave.wave_id, order_key) in self.pending_order_records:
                    continue
                if all(item.scanned >= item.quantity for item in order["items"].values()):
                    count += 1
        return count

    def _pending_key(self, wave_id, order_key):
        return f"{wave_id}{STATE_KEY_SEPARATOR}{order_key}"

    def _persist(self):
        try:
            self.state_store.save(self._serialize_state())
            self.last_persist_error = ""
        except OSError as error:
            self.last_persist_error = f"本机验单状态保存失败：{error}"

    def _serialize_state(self):
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "waves": [self._serialize_wave(wave) for wave in self.waves.values()],
            "pending_orders": [record.__dict__.copy() for record in self.pending_order_records.values()],
            "recent_logs": self.recent_logs[:100],
            "total_scans": self.total_scans,
            "passed": self.passed,
            "failed": self.failed,
        }

    def _serialize_wave(self, wave):
        orders = {}
        for order_key, order in wave.orders.items():
            orders[order_key] = {
                "order_number": order["order_number"],
                "row_numbers": list(order["row_numbers"]),
                "items": {sku_key: item.to_dict() for sku_key, item in order["items"].items()},
            }
        pending_indexes = {
            f"{order_key}{STATE_KEY_SEPARATOR}{sku_key}": list(indexes)
            for (order_key, sku_key), indexes in wave.pending_row_indexes_by_key.items()
        }
        return {
            "wave_id": wave.wave_id,
            "name": wave.name,
            "source_path": wave.source_path,
            "imported_at": wave.imported_at,
            "orders": orders,
            "source_headers": wave.source_headers,
            "eligible_rows": wave.eligible_rows,
            "pending_row_indexes_by_key": pending_indexes,
            "matched_row_indexes": sorted(wave.matched_row_indexes),
        }

    def _restore_state(self):
        payload = self.state_store.load()
        if not payload or payload.get("schema_version") != STATE_SCHEMA_VERSION:
            return
        try:
            restored_waves = {}
            for wave_data in payload.get("waves", []):
                wave = self._restore_wave(wave_data)
                restored_waves[wave.wave_id] = wave
            restored_pending = {}
            for record_data in payload.get("pending_orders", []):
                record = PendingOrder(**record_data)
                if record.wave_id in restored_waves:
                    restored_pending[self._pending_key(record.wave_id, record.order_key)] = record
            restored_total_scans = int(payload.get("total_scans", 0) or 0)
            restored_passed = int(payload.get("passed", 0) or 0)
            restored_failed = int(payload.get("failed", 0) or 0)
        except (KeyError, TypeError, ValueError):
            return

        self.waves = restored_waves
        self.pending_order_records = restored_pending
        logs = payload.get("recent_logs", [])
        self.recent_logs = list(logs[:100]) if isinstance(logs, list) else []
        self.current_wave_id = ""
        self.current_order = ""
        self.active = False
        self.paused = False
        self.started_at = 0.0
        self.total_scans = restored_total_scans
        self.passed = restored_passed
        self.failed = restored_failed

    def _restore_wave(self, data):
        orders = {}
        for order_key, order_data in data["orders"].items():
            orders[order_key] = {
                "order_number": order_data["order_number"],
                "row_numbers": list(order_data.get("row_numbers", [])),
                "items": {
                    sku_key: ScanItem(**item_data)
                    for sku_key, item_data in order_data["items"].items()
                },
            }
        pending_indexes = {}
        for encoded_key, indexes in data.get("pending_row_indexes_by_key", {}).items():
            order_key, sku_key = encoded_key.split(STATE_KEY_SEPARATOR, 1)
            pending_indexes[(order_key, sku_key)] = deque(indexes)
        return ScanWave(
            wave_id=data["wave_id"],
            name=data["name"],
            source_path=data["source_path"],
            imported_at=data["imported_at"],
            orders=orders,
            source_headers=list(data.get("source_headers", [])),
            eligible_rows=[list(row) for row in data.get("eligible_rows", [])],
            pending_row_indexes_by_key=pending_indexes,
            matched_row_indexes=set(data.get("matched_row_indexes", [])),
        )

    def _reset_memory(self):
        self.waves = {}
        self.pending_order_records = {}
        self.current_wave_id = ""
        self.current_order = ""
        self.active = False
        self.paused = False
        self.total_scans = 0
        self.passed = 0
        self.failed = 0
        self.recent_logs = []
        self.last_persist_error = ""
        self.started_at = 0.0
        self._clear_wave_selection()

    def _detect_header(self, rows):
        best_index = 0
        best_score = -1
        best_headers = []
        for index, row in enumerate(rows[:15]):
            headers = [display_value(value) for value in row]
            score = 0
            for header in headers:
                key = normalize_code(header)
                if self._matches(key, self.order_aliases):
                    score += 3
                if self._matches(key, self.sku_aliases):
                    score += 3
                if self._matches(key, self.qty_aliases):
                    score += 1
                if self._matches(key, self.name_aliases):
                    score += 1
            if score > best_score:
                best_index = index
                best_score = score
                best_headers = headers
        return best_index, best_headers

    def _detect_columns(self, headers):
        return {
            "order": self._find_column(headers, self.order_aliases),
            "sku": self._find_column(headers, self.sku_aliases),
            "qty": self._find_column(headers, self.qty_aliases),
            "name": self._find_column(headers, self.name_aliases),
        }

    def _find_column(self, headers, aliases):
        for index, header in enumerate(headers):
            if self._matches(normalize_code(header), aliases):
                return index
        return None

    def _matches(self, header_key, aliases):
        if not header_key:
            return False
        alias_keys = [normalize_code(alias) for alias in aliases]
        return any(alias in header_key or header_key in alias for alias in alias_keys)

    def _cell(self, row, index):
        if index is None or index >= len(row):
            return None
        return row[index]

    def _parse_quantity(self, value):
        try:
            number = float(str(value).strip())
            return int(number) if number.is_integer() else number
        except (TypeError, ValueError):
            return None


def run(context):
    context = context or {}
    action = context.get("action")
    service = context.get("service")
    if action == "create_service":
        return ModuleResult(ok=True, message="scan_check service created.", data={"service": ScanCheckService()})
    if not isinstance(service, ScanCheckService):
        return ModuleResult(ok=False, message="scan_check module requires a ScanCheckService instance.", data={})
    if action == "load_excel":
        return ModuleResult(
            ok=True,
            message="Excel loaded.",
            data=service.load_excel(context.get("excel_path", ""), context.get("wave_name")),
        )
    if action == "start":
        return ModuleResult(ok=True, message="Scan check started.", data=service.start())
    if action == "pause":
        return ModuleResult(ok=True, message="Scan check pause toggled.", data=service.pause())
    if action == "scan":
        return ModuleResult(ok=True, message="Code scanned.", data=service.scan(context.get("code", "")))
    return ModuleResult(
        ok=False,
        message="Unsupported scan_check action.",
        data={"module": "scan_check", "expected_actions": ["create_service", "load_excel", "start", "pause", "scan"]},
    )
