from collections import deque
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from core.modules.module_contract import ModuleResult
from modules.scan_check.co_creation_source import (
    SOURCE_HEADERS as CO_CREATION_SOURCE_HEADERS,
    filter_single_item_pending_orders,
)
from modules.scan_check.state_store import ScanCheckStateStore


PENDING_REASONS = ("改发投函", "改发宅急便", "无 SKU", "SKU 被遮挡")
STATE_SCHEMA_VERSION = 1
STATE_KEY_SEPARATOR = "\u001f"
PERSISTENCE_LOCKED_MESSAGE = "保存失败，请先重试保存或清空数据。"
SAFETY_RETRY_ALLOWED_WHEN_RELEASE_ELIGIBLE_KEY = (
    "_safety_retry_allowed_when_release_eligible"
)
PERSISTENCE_EXCEPTIONS = (
    OSError,
    UnicodeError,
    ValueError,
    TypeError,
    AttributeError,
)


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
    source_kind: str = "excel"
    excluded_orders: list = field(default_factory=list)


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
    persist_failed: bool = False
    started_at: float = 0.0
    _selection_order_key: str = ""
    _selection_wave_ids: list = field(default_factory=list)
    _safety_snapshot_trusted: bool = False
    _persist_failure_reason: str = ""

    order_aliases = ("出库单号", "出库单", "订单号", "单号", "参考单号", "发货单号", "order", "order no")
    sku_aliases = ("sku", "商品编码", "品番", "条码", "货号", "商品sku", "商品sku编码")
    qty_aliases = ("数量", "出库数量", "发货数量", "qty", "quantity", "件数")
    name_aliases = ("商品名称", "品名", "商品名", "名称", "product", "name")

    def __post_init__(self):
        self._restore_state()
        self._restore_safety_lock()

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
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked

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

        existing_order_keys = self._existing_order_keys()
        duplicate_order_keys = set()
        duplicate_row_count = 0
        orders = {}
        source_headers = list(rows[header_index])
        eligible_rows = []
        pending_row_indexes_by_key = {}
        data_rows = rows[header_index + 1 :]
        source_column_count = max([len(source_headers), *(len(row) for row in data_rows)])
        source_headers.extend([None] * (source_column_count - len(source_headers)))
        continued_order = ""
        for row_offset, row in enumerate(data_rows, start=header_index + 2):
            explicit_order = display_value(self._cell(row, columns["order"]))
            if explicit_order:
                continued_order = explicit_order
            order = explicit_order or continued_order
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
            if order_key in existing_order_keys:
                duplicate_order_keys.add(order_key)
                duplicate_row_count += 1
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

        if not orders and duplicate_order_keys:
            return self._summary_with_import_result(
                source_kind="excel",
                ignored_duplicate_order_count=len(duplicate_order_keys),
                ignored_duplicate_row_count=duplicate_row_count,
            )
        if not orders:
            raise ValueError("Excel 中没有可用的出库单号和 SKU 数据。")

        imported_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        wave_token = uuid4().hex[:8]
        wave_id = f"{imported_at}-{wave_token}"
        default_wave_name = f"{source.name} · {imported_at} · {wave_token}"
        wave = ScanWave(
            wave_id=wave_id,
            name=(
                str(wave_name).strip()
                if wave_name is not None and str(wave_name).strip()
                else default_wave_name
            ),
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
        self._persist("新增 Excel 波次")
        return self._summary_with_import_result(
            source_kind="excel",
            wave=wave,
            ignored_duplicate_order_count=len(duplicate_order_keys),
            ignored_duplicate_row_count=duplicate_row_count,
        )

    def load_co_creation_rows(self, records):
        """Create a local scan wave from a read-only Co-creation page snapshot.

        The source adapter may only supply rows already visible in the operator's
        browser.  This service still applies the single-item rule itself so a
        page change can never silently include multi-item orders.
        """
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked

        batch = filter_single_item_pending_orders(records)
        if not batch.accepted_rows:
            raise ValueError("共创当前查询结果没有可用的单件待发货订单。")

        existing_order_keys = self._existing_order_keys()
        duplicate_order_keys = set()
        duplicate_row_count = 0
        orders = {}
        eligible_rows = []
        pending_row_indexes_by_key = {}
        for source_row in batch.accepted_rows:
            order_key = normalize_code(source_row.order_number)
            sku_key = normalize_code(source_row.sku)
            if not order_key or not sku_key:
                raise ValueError("共创读取到的单件订单缺少出库单号或 SKU。")
            if order_key in existing_order_keys:
                duplicate_order_keys.add(order_key)
                duplicate_row_count += 1
                continue
            source_row_index = len(eligible_rows)
            eligible_rows.append(source_row.to_source_row())
            pending_row_indexes_by_key[(order_key, sku_key)] = deque([source_row_index])
            orders[order_key] = {
                "order_number": source_row.order_number,
                "items": {
                    sku_key: ScanItem(
                        order_number=source_row.order_number,
                        sku=source_row.sku,
                        product_name=source_row.product_name,
                        quantity=1,
                        row_number=source_row.source_row_number,
                    )
                },
                "row_numbers": [source_row.source_row_number],
            }

        if not orders:
            return self._summary_with_import_result(
                source_kind="co_creation",
                ignored_duplicate_order_count=len(duplicate_order_keys),
                ignored_duplicate_row_count=duplicate_row_count,
                excluded_order_count=len(batch.excluded_orders),
            )

        imported_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        wave_token = uuid4().hex[:8]
        wave = ScanWave(
            wave_id=f"{imported_at}-{wave_token}",
            name=f"共创待发货订单（当前查询结果）· {wave_token}",
            source_path="共创网站（只读）· 当前查询结果",
            imported_at=imported_at,
            orders=orders,
            source_headers=list(CO_CREATION_SOURCE_HEADERS),
            eligible_rows=eligible_rows,
            pending_row_indexes_by_key=pending_row_indexes_by_key,
            matched_row_indexes=set(),
            source_kind="co_creation",
            excluded_orders=[dict(item) for item in batch.excluded_orders],
        )
        self.waves[wave.wave_id] = wave
        self.current_wave_id = wave.wave_id
        self.current_order = ""
        self._clear_wave_selection()
        self.active = False
        self.paused = False
        self._append_log("", "", f"已读取共创单件波次：{wave.name}")
        self._persist("读取共创待发货订单")
        return self._summary_with_import_result(
            source_kind="co_creation",
            wave=wave,
            ignored_duplicate_order_count=len(duplicate_order_keys),
            ignored_duplicate_row_count=duplicate_row_count,
            excluded_order_count=len(batch.excluded_orders),
        )

    def start(self):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        if not self.loaded:
            return self._state("error", "请先读取共创或导入 Excel。")
        self.active = True
        self.paused = False
        if not self.started_at:
            self.started_at = time.time()
        return self._state("started", "验单中，请扫描出库单号或 SKU。")

    def pause(self):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        if not self.loaded:
            return self._state("error", "请先读取共创或导入 Excel。")
        self.paused = not self.paused
        if self.paused:
            return self._state("paused", "已暂停扫码验单。")
        self.active = True
        return self._state("resumed", "已继续扫码验单。")

    def scan(self, raw_code):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        code = normalize_code(raw_code)
        shown_code = str(raw_code or "").strip()
        if not self.loaded:
            return self._fail(shown_code, "", "未读取数据源", count_scan=False)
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
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        if not self._selection_order_key or wave_id not in self._selection_wave_ids:
            result = self._state("error", "所选波次不在当前出库单的候选范围内。")
            result["result"] = "block"
            return result
        return self._select_order(wave_id, self._selection_order_key)

    def select_wave(self, wave_id):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        wave = self.waves.get(wave_id)
        if not wave:
            result = self._state("error", "所选波次不存在。")
            result["result"] = "block"
            return result
        self.current_wave_id = wave_id
        self.current_order = ""
        self._clear_wave_selection()
        self._persist("选择波次")
        return self._state("wave_selected", f"已切换波次：{wave.name}。")

    def cancel_wave_selection(self):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        self.current_wave_id = ""
        self.current_order = ""
        self._clear_wave_selection()
        self._persist("取消波次选择")
        return self._state("wave_selection_cancelled", "重复单号：请先选择正确波次。")

    def confirm_current_item(self, sku):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
        shown_sku = str(sku or "").strip()
        if not self.loaded:
            return self._fail(shown_sku, "", "未读取数据源", count_scan=False)
        if not self.active:
            return self._fail(shown_sku, "", "请先点击开始验单", count_scan=False)
        if self.paused:
            return self._fail(shown_sku, "", "当前已暂停", count_scan=False)
        return self._confirm_item(normalize_code(sku), shown_sku, count_scan=False)

    def mark_current_order_pending(self, reason):
        blocked = self._blocked_persist_mutation()
        if blocked:
            return blocked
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
        self._append_log(order["order_number"], "", f"标记订单：{reason}")
        self._persist(
            f"标记订单：{reason}",
            retry_allowed_when_release_eligible=True,
        )
        return self._marked_order_state(wave, self.current_order, reason)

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
                "release_status": "可放行" if self._order_is_complete(order) else "待确认",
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
        sheet.title = "已标记订单"
        sheet.append(["波次", "出库单号", "原因", "标记时间", "SKU 进度", "放行状态"])
        for record in self.pending_orders():
            sheet.append([
                record["wave_name"],
                record["order_number"],
                record["reason"],
                record["marked_at"],
                record["sku_progress"],
                record["release_status"],
            ])
        workbook.save(output)
        workbook.close()
        return str(output)

    def clear_all_data(self):
        transition_reason = "本机验单状态清空失败：无法确认清空流程已安全完成。"
        if not self._set_persist_failure(transition_reason):
            return self._clear_failure_result()
        try:
            self.state_store.clear()
        except PERSISTENCE_EXCEPTIONS as error:
            self._set_persist_failure(f"本机验单状态清空失败：{error}")
            return self._clear_failure_result()
        try:
            self.state_store.clear_safety_lock()
        except PERSISTENCE_EXCEPTIONS as error:
            self._set_persist_failure(
                "本机验单主状态已清空，但不可放行安全锁清除失败："
                f"{error}；内存数据和安全锁快照仍保留，重启后继续阻断。"
            )
            return self._clear_failure_result()
        self._reset_memory()
        return self.summary()

    def retry_persist_state(self):
        if not self.persist_failed:
            return self._state("persist_healthy", "本机验单状态无需重试保存。")
        if not self._safety_snapshot_trusted:
            self.last_persist_error = (
                "本机验单不可放行安全锁无法可信恢复，禁止用旧主状态覆盖；"
                "请清空验单数据后重新导入。"
            )
            return self._state("persist_failed", self.last_persist_error)
        if not self._persist("明确重试保存", allow_unlock=True):
            return self._state("persist_failed", self.last_persist_error)
        return self._state(
            "persist_recovered",
            "本机验单状态已完整保存，不可放行安全锁已解除。",
        )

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
        percent = int(round(matched * 100 / total)) if total else 0
        return max(0, min(percent, 100))

    def summary(self):
        order_count = sum(len(wave.orders) for wave in self.waves.values())
        item_count = sum(len(order["items"]) for wave in self.waves.values() for order in wave.orders.values())
        total_quantity = sum(
            item.quantity
            for wave in self.waves.values()
            for order in wave.orders.values()
            for item in order["items"].values()
        )
        raw_matched_count = sum(len(wave.matched_row_indexes) for wave in self.waves.values())
        matchable_count = sum(len(wave.eligible_rows) for wave in self.waves.values())
        excluded_order_count = sum(len(wave.excluded_orders) for wave in self.waves.values())
        matched_count = max(0, min(raw_matched_count, matchable_count))
        total_scans = max(int(self.total_scans), 0)
        passed = max(0, min(int(self.passed), total_scans))
        failed = max(0, min(int(self.failed), total_scans - passed))
        pass_rate = (passed / total_scans * 100) if total_scans else 0
        pass_rate = max(0.0, min(pass_rate, 100.0))
        current_wave = self._current_wave()
        current_order_status, current_order_pending_reason = self._current_order_status()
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
            "total_scans": total_scans,
            "local_scan_count": total_scans,
            "passed": passed,
            "failed": failed,
            "pass_rate": pass_rate,
            "matched_count": matched_count,
            "matchable_count": matchable_count,
            "progress_percent": self.progress_percent(),
            "unmatched_row_count": matchable_count - matched_count,
            "excluded_order_count": excluded_order_count,
            "direct_release_order_count": self._direct_release_order_count(),
            "pending_order_count": len(self.pending_order_records),
            "current_order_status": current_order_status,
            "current_order_pending_reason": current_order_pending_reason,
            "recent_logs": self.recent_logs[:50],
            "last_persist_error": self.last_persist_error,
            "persist_failed": self.persist_failed,
        }

    def _existing_order_keys(self):
        return {
            order_key
            for wave in self.waves.values()
            for order_key in wave.orders
        }

    def _summary_with_import_result(
        self,
        *,
        source_kind,
        wave=None,
        ignored_duplicate_order_count=0,
        ignored_duplicate_row_count=0,
        excluded_order_count=0,
    ):
        summary = self.summary()
        imported_order_count = len(wave.orders) if wave else 0
        imported_sku_count = (
            sum(len(order["items"]) for order in wave.orders.values())
            if wave
            else 0
        )
        imported_row_count = len(wave.eligible_rows) if wave else 0
        duplicate_order_count = max(int(ignored_duplicate_order_count), 0)
        duplicate_row_count = max(int(ignored_duplicate_row_count), 0)
        if wave is None:
            status = "duplicate_only"
        elif duplicate_order_count:
            status = "partial"
        else:
            status = "created"
        summary["import_result"] = {
            "source_kind": source_kind,
            "status": status,
            "wave_created": wave is not None,
            "wave_id": wave.wave_id if wave else "",
            "created_wave_id": wave.wave_id if wave else "",
            "source_order_count": imported_order_count + duplicate_order_count,
            "imported_order_count": imported_order_count,
            "imported_sku_count": imported_sku_count,
            "imported_row_count": imported_row_count,
            "ignored_duplicate_order_count": duplicate_order_count,
            "ignored_duplicate_row_count": duplicate_row_count,
            "excluded_order_count": max(int(excluded_order_count), 0),
        }
        return summary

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
        self._persist(f"{action}：{item.sku}")
        remaining_count = sum(
            max(order_item.quantity - order_item.scanned, 0)
            for order_item in order["items"].values()
        )
        pending_record = self.pending_order_records.get(
            self._pending_key(wave.wave_id, self.current_order)
        )
        if pending_record:
            if remaining_count:
                status = "marked_incomplete"
                message = (
                    f"{action}，已标记：{pending_record.reason}，"
                    f"仍有 {remaining_count} 件待确认。"
                )
            else:
                status = "marked_release_ready"
                message = f"{action}，已标记：{pending_record.reason}，可以放行。"
        elif remaining_count:
            status = "matched"
            message = f"{action}，仍有 {remaining_count} 件待确认。"
        else:
            status = "matched"
            message = f"{action}，可以放行。"
        result = self._state(status, message, sku_key=sku_key)
        if result.get("persist_failed"):
            return result
        result["result"] = "pass"
        result["release_ready"] = remaining_count == 0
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
        self._persist(f"选择出库单：{wave.orders[order_key]['order_number']}")
        pending_record = self.pending_order_records.get(self._pending_key(wave_id, order_key))
        if pending_record:
            return self._marked_order_state(wave, order_key, pending_record.reason)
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
            "persist_failed": self.persist_failed,
        }
        if wave_choices is not None:
            result["wave_choices"] = wave_choices
        if self.persist_failed:
            result.update({
                "result": "block",
                "status": "persist_failed",
                "message": self.last_persist_error,
                "release_ready": False,
            })
        return result

    def _fail(self, order_number, sku, reason, count_scan=True, product_name=""):
        if count_scan:
            self.total_scans += 1
            self.failed += 1
            self._persist("记录扫码拦截")
        result = self._state("blocked", reason)
        if result.get("persist_failed"):
            return result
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
        wave_number = list(self.waves).index(wave.wave_id) + 1
        return {
            "wave_id": wave.wave_id,
            "name": wave.name,
            "source_path": wave.source_path,
            "source_kind": wave.source_kind,
            "imported_at": wave.imported_at,
            "wave_number": wave_number,
            "order_count": len(wave.orders),
            "order_number": wave.orders[order_key]["order_number"],
        }

    def _wave_summary(self, wave):
        pending_order_count = 0
        completed_order_count = 0
        release_ready_order_count = 0
        for order_key, order in wave.orders.items():
            is_marked = self._pending_key(wave.wave_id, order_key) in self.pending_order_records
            if is_marked:
                pending_order_count += 1
            if (
                not self.persist_failed
                and self._order_is_complete(order)
            ):
                release_ready_order_count += 1
                if not is_marked:
                    completed_order_count += 1
        incomplete_order_count = max(
            len(wave.orders) - completed_order_count - pending_order_count,
            0,
        )
        matched_count = max(0, min(len(wave.matched_row_indexes), len(wave.eligible_rows)))
        return {
            "wave_id": wave.wave_id,
            "name": wave.name,
            "source_path": wave.source_path,
            "source_kind": wave.source_kind,
            "imported_at": wave.imported_at,
            "order_count": len(wave.orders),
            "completed_order_count": completed_order_count,
            "release_ready_order_count": release_ready_order_count,
            "pending_order_count": pending_order_count,
            "incomplete_order_count": incomplete_order_count,
            "matched_count": matched_count,
            "matchable_count": len(wave.eligible_rows),
            "excluded_order_count": len(wave.excluded_orders),
        }

    def _current_order_status(self):
        if self.persist_failed:
            return "persist_failed", ""
        wave = self._current_wave()
        if not wave or not self.current_order or self.current_order not in wave.orders:
            return "none", ""
        pending_record = self.pending_order_records.get(
            self._pending_key(wave.wave_id, self.current_order)
        )
        if pending_record:
            if self._order_is_complete(wave.orders[self.current_order]):
                return "marked_release_ready", pending_record.reason
            return "marked_incomplete", pending_record.reason
        order = wave.orders[self.current_order]
        if self._order_is_complete(order):
            return "release_ready", ""
        return "incomplete", ""

    def _order_progress(self, order):
        if not order:
            return "0/0"
        items = order["items"].values()
        return f"{sum(item.scanned for item in items)}/{sum(item.quantity for item in items)}"

    def _order_is_complete(self, order):
        return bool(order) and all(
            item.scanned >= item.quantity for item in order["items"].values()
        )

    def _marked_order_state(self, wave, order_key, reason):
        order = wave.orders[order_key]
        if self._order_is_complete(order):
            result = self._state(
                "marked_release_ready",
                f"已标记：{reason}。SKU 已全部确认，可以放行。",
            )
            if not result.get("persist_failed"):
                result["result"] = "pass"
                result["release_ready"] = True
            return result

        remaining_count = sum(
            max(item.quantity - item.scanned, 0)
            for item in order["items"].values()
        )
        result = self._state(
            "marked_incomplete",
            f"已标记：{reason}。仍可继续确认，尚有 {remaining_count} 件待确认。",
        )
        result["release_ready"] = False
        return result

    def _direct_release_order_count(self):
        if self.persist_failed:
            return 0
        return len(self._release_eligible_order_keys())

    def _release_eligible_order_keys(self):
        release_eligible = set()
        for wave in self.waves.values():
            for order_key, order in wave.orders.items():
                if self._order_is_complete(order):
                    release_eligible.add((wave.wave_id, order_key))
        return release_eligible

    def _pending_key(self, wave_id, order_key):
        return f"{wave_id}{STATE_KEY_SEPARATOR}{order_key}"

    def _blocked_persist_mutation(self):
        if not self.persist_failed:
            return None
        result = self._state("persist_failed", PERSISTENCE_LOCKED_MESSAGE)
        result["message"] = PERSISTENCE_LOCKED_MESSAGE
        return result

    def _persist(
        self,
        action="更新验单状态",
        allow_unlock=False,
        retry_allowed_when_release_eligible=False,
    ):
        if self.persist_failed and not allow_unlock:
            return False
        if self.persist_failed and not self._safety_snapshot_trusted:
            return False

        try:
            state_snapshot = self._serialize_state()
        except PERSISTENCE_EXCEPTIONS as error:
            self._set_persist_failure(
                f"本机验单状态保存失败（{action}）：状态序列化失败：{error}",
                force_untrusted=True,
            )
            return False

        try:
            self.state_store.save(state_snapshot)
        except PERSISTENCE_EXCEPTIONS as error:
            self._set_persist_failure(
                f"本机验单状态保存失败（{action}）：{error}",
                state_snapshot=state_snapshot,
                retry_allowed_when_release_eligible=(
                    retry_allowed_when_release_eligible
                ),
            )
            return False

        if self.persist_failed and allow_unlock:
            try:
                self.state_store.clear_safety_lock()
            except PERSISTENCE_EXCEPTIONS as error:
                self._set_persist_failure(
                    f"本机验单不可放行安全锁清除失败：{error}",
                    state_snapshot=state_snapshot,
                )
                return False
        self.last_persist_error = ""
        self.persist_failed = False
        self._persist_failure_reason = ""
        self._safety_snapshot_trusted = False
        return True

    def _set_persist_failure(
        self,
        reason,
        state_snapshot=None,
        force_untrusted=False,
        retry_allowed_when_release_eligible=False,
    ):
        snapshot_trusted = not (
            self.persist_failed and not self._safety_snapshot_trusted
        ) and not force_untrusted
        failure_reason = str(reason).strip().rstrip("。")
        if "不可放行" not in failure_reason:
            failure_reason += "，当前状态不可放行"
        self.last_persist_error = failure_reason + "。"
        self._persist_failure_reason = self.last_persist_error
        self.persist_failed = True
        self._safety_snapshot_trusted = snapshot_trusted
        try:
            if state_snapshot is not None and not isinstance(state_snapshot, dict):
                raise TypeError("安全锁状态快照必须是对象")
            snapshot = (
                dict(state_snapshot)
                if state_snapshot is not None
                else self._serialize_state()
            )
            if retry_allowed_when_release_eligible:
                snapshot[SAFETY_RETRY_ALLOWED_WHEN_RELEASE_ELIGIBLE_KEY] = True
        except PERSISTENCE_EXCEPTIONS as error:
            snapshot = {}
            snapshot_trusted = False
            self._safety_snapshot_trusted = False
            self.last_persist_error = (
                f"{self.last_persist_error.rstrip('。')}；"
                f"不可放行安全锁快照构造失败：{error}。"
            )
            self._persist_failure_reason = self.last_persist_error
        try:
            self.state_store.save_safety_lock(
                self.last_persist_error,
                snapshot,
                snapshot_trusted=snapshot_trusted,
            )
        except PERSISTENCE_EXCEPTIONS as error:
            self.last_persist_error = (
                f"{self.last_persist_error}；不可放行安全锁写入失败：{error}"
            )
            return False
        return True

    def _restore_safety_lock(self):
        load_lock = getattr(self.state_store, "load_safety_lock", None)
        if not callable(load_lock):
            return
        try:
            payload = load_lock()
        except PERSISTENCE_EXCEPTIONS as error:
            self.persist_failed = True
            self.last_persist_error = f"本机验单不可放行安全锁读取失败：{error}"
            self._persist_failure_reason = self.last_persist_error
            self._safety_snapshot_trusted = False
            return
        if not payload:
            return
        reason = str(payload.get("reason", "") or "未知保存失败")
        created_at = str(payload.get("created_at", "") or "未知时间")
        snapshot_trusted = bool(payload.get("snapshot_trusted"))
        raw_snapshot = payload.get("state_snapshot", {})
        retry_allowed_when_release_eligible = (
            isinstance(raw_snapshot, dict)
            and raw_snapshot.get(SAFETY_RETRY_ALLOWED_WHEN_RELEASE_ELIGIBLE_KEY) is True
        )
        state_snapshot = dict(raw_snapshot) if isinstance(raw_snapshot, dict) else raw_snapshot
        if isinstance(state_snapshot, dict):
            state_snapshot.pop(SAFETY_RETRY_ALLOWED_WHEN_RELEASE_ELIGIBLE_KEY, None)
        if not self._restore_state_payload(state_snapshot):
            self.persist_failed = True
            self.last_persist_error = (
                "本机验单不可放行安全锁快照恢复失败：数据结构不可信；"
                "禁止使用旧主状态放行。"
            )
            self._persist_failure_reason = self.last_persist_error
            self._safety_snapshot_trusted = False
            return
        contains_release_eligible_orders = bool(self._release_eligible_order_keys())
        self.persist_failed = True
        self._persist_failure_reason = reason
        self._safety_snapshot_trusted = (
            snapshot_trusted
            and (
                not contains_release_eligible_orders
                or retry_allowed_when_release_eligible
            )
        )
        self.last_persist_error = (
            "本机验单状态保存失败：检测到跨重启不可放行安全锁。"
            f"原因：{reason}；创建时间：{created_at}。"
        )
        if not snapshot_trusted:
            self.last_persist_error += " 安全锁快照已标记为不可信，禁止重试覆盖旧主状态。"
        elif contains_release_eligible_orders and not retry_allowed_when_release_eligible:
            self.last_persist_error += (
                " 安全锁快照包含可直接放行订单，无法排除后续阻断状态未写入；"
                "已按不可信快照继续阻断，禁止重试覆盖。"
            )

    def _clear_failure_result(self):
        result = self._state("error", self.last_persist_error)
        result.update({
            "status": "error",
            "result": "block",
            "message": self.last_persist_error,
            "persist_failed": True,
            "release_ready": False,
        })
        return result

    def _serialize_state(self):
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "current_wave_id": self.current_wave_id,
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
            "source_kind": wave.source_kind,
            "imported_at": wave.imported_at,
            "orders": orders,
            "source_headers": wave.source_headers,
            "eligible_rows": wave.eligible_rows,
            "pending_row_indexes_by_key": pending_indexes,
            "matched_row_indexes": sorted(wave.matched_row_indexes),
            "excluded_orders": [dict(item) for item in wave.excluded_orders],
        }

    def _restore_state(self):
        payload = self.state_store.load()
        if not payload:
            state_path = getattr(self.state_store, "path", None)
            try:
                state_exists = bool(state_path and Path(state_path).exists())
            except (OSError, TypeError, ValueError):
                state_exists = False
            if state_exists:
                self.last_persist_error = "本机验单状态恢复失败：状态文件损坏，已安全回退到空态。"
            return
        return self._restore_state_payload(payload)

    def _restore_state_payload(self, payload):
        if not isinstance(payload, dict):
            self._reset_memory()
            self.last_persist_error = "本机验单状态恢复失败：数据结构不可信，已安全回退到空态。"
            return False
        if payload.get("schema_version") != STATE_SCHEMA_VERSION:
            self.last_persist_error = "本机验单状态恢复失败：状态版本不受支持，已安全回退到空态。"
            return False
        try:
            wave_payloads = payload.get("waves", [])
            pending_payloads = payload.get("pending_orders", [])
            if not isinstance(wave_payloads, list) or not isinstance(pending_payloads, list):
                raise ValueError("波次或待处理数据结构错误")

            restored_with_repairs = False
            restored_waves = {}
            for wave_data in wave_payloads:
                wave, repaired = self._restore_wave(wave_data)
                if wave.wave_id in restored_waves:
                    raise ValueError("波次编号重复")
                restored_waves[wave.wave_id] = wave
                restored_with_repairs = restored_with_repairs or repaired
            restored_pending = {}
            for record_data in pending_payloads:
                record = self._restore_pending_order(record_data, restored_waves)
                if record is None:
                    raise ValueError("待处理订单记录无效")
                restored_pending[self._pending_key(record.wave_id, record.order_key)] = record

            raw_current_wave_id = payload.get("current_wave_id", "")
            invalid_current_wave = False
            if not isinstance(raw_current_wave_id, str):
                restored_current_wave_id = ""
                invalid_current_wave = True
            elif raw_current_wave_id and raw_current_wave_id not in restored_waves:
                restored_current_wave_id = ""
                invalid_current_wave = True
            else:
                restored_current_wave_id = raw_current_wave_id

            restored_total_scans, repaired = self._restore_nonnegative_int(
                payload.get("total_scans", 0)
            )
            restored_with_repairs = restored_with_repairs or repaired
            restored_passed, repaired = self._restore_nonnegative_int(payload.get("passed", 0))
            restored_with_repairs = restored_with_repairs or repaired
            restored_failed, repaired = self._restore_nonnegative_int(payload.get("failed", 0))
            restored_with_repairs = restored_with_repairs or repaired
            bounded_passed = min(restored_passed, restored_total_scans)
            bounded_failed = min(
                restored_failed,
                max(restored_total_scans - bounded_passed, 0),
            )
            restored_with_repairs = restored_with_repairs or (
                bounded_passed != restored_passed or bounded_failed != restored_failed
            )
            restored_passed = bounded_passed
            restored_failed = bounded_failed
        except (KeyError, TypeError, ValueError, AttributeError):
            self._reset_memory()
            self.last_persist_error = "本机验单状态恢复失败：数据结构不可信，已安全回退到空态。"
            return False

        self.waves = restored_waves
        self.pending_order_records = restored_pending
        logs = payload.get("recent_logs", [])
        if isinstance(logs, list):
            self.recent_logs = [log for log in logs[:100] if isinstance(log, dict)]
            restored_with_repairs = restored_with_repairs or len(self.recent_logs) != len(logs[:100])
        else:
            self.recent_logs = []
            restored_with_repairs = True
        self.current_wave_id = restored_current_wave_id
        self.current_order = ""
        self.active = False
        self.paused = False
        self.started_at = 0.0
        self.total_scans = restored_total_scans
        self.passed = restored_passed
        self.failed = restored_failed
        if invalid_current_wave:
            self.last_persist_error = "本机验单状态中的当前波次无效，已安全清空选择后恢复。"
        elif restored_with_repairs:
            self.last_persist_error = "本机验单状态存在异常字段，已安全修正后恢复。"
        return True

    def _restore_wave(self, data):
        if not isinstance(data, dict):
            raise ValueError("波次数据不是对象")
        wave_id = data.get("wave_id")
        name = data.get("name")
        source_path = data.get("source_path")
        imported_at = data.get("imported_at")
        if not all(isinstance(value, str) and value for value in (wave_id, name, source_path, imported_at)):
            raise ValueError("波次基础字段错误")
        source_kind = data.get("source_kind", "excel")
        if source_kind not in {"excel", "co_creation"}:
            raise ValueError("波次来源类型错误")
        raw_excluded_orders = data.get("excluded_orders", [])
        if not isinstance(raw_excluded_orders, list):
            raise ValueError("已排除订单结构错误")
        excluded_orders = []
        for item in raw_excluded_orders:
            if not isinstance(item, dict):
                raise ValueError("已排除订单不是对象")
            order_number = item.get("order_number")
            reason = item.get("reason")
            if not isinstance(order_number, str) or not order_number or not isinstance(reason, str) or not reason:
                raise ValueError("已排除订单字段错误")
            excluded_orders.append({"order_number": order_number, "reason": reason})

        order_payloads = data.get("orders")
        eligible_row_payloads = data.get("eligible_rows", [])
        if not isinstance(order_payloads, dict) or not order_payloads:
            raise ValueError("波次没有有效订单")
        if not isinstance(eligible_row_payloads, list) or not eligible_row_payloads:
            raise ValueError("波次没有有效源数据")
        if not all(isinstance(row, list) for row in eligible_row_payloads):
            raise ValueError("源数据行结构错误")

        repaired = False
        orders = {}
        for order_key, order_data in order_payloads.items():
            if not isinstance(order_key, str) or not order_key or not isinstance(order_data, dict):
                raise ValueError("订单结构错误")
            order_number = order_data.get("order_number")
            item_payloads = order_data.get("items")
            if (
                not isinstance(order_number, str)
                or normalize_code(order_number) != order_key
                or not isinstance(item_payloads, dict)
                or not item_payloads
            ):
                raise ValueError("订单明细结构错误")
            restored_items = {}
            for sku_key, item_data in item_payloads.items():
                if not isinstance(sku_key, str) or not sku_key or not isinstance(item_data, dict):
                    raise ValueError("SKU 明细结构错误")
                item_order_number = item_data.get("order_number")
                sku = item_data.get("sku")
                quantity = item_data.get("quantity")
                if (
                    not isinstance(item_order_number, str)
                    or normalize_code(item_order_number) != order_key
                    or not isinstance(sku, str)
                    or normalize_code(sku) != sku_key
                    or isinstance(quantity, bool)
                    or not isinstance(quantity, int)
                    or quantity <= 0
                ):
                    raise ValueError("SKU 明细字段错误")
                scanned = item_data.get("scanned", 0)
                if (
                    isinstance(scanned, bool)
                    or not isinstance(scanned, int)
                    or scanned < 0
                    or scanned > quantity
                ):
                    raise ValueError("SKU 确认数量不可信")
                row_number, row_number_repaired = self._restore_nonnegative_int(
                    item_data.get("row_number", 0)
                )
                repaired = repaired or row_number_repaired
                product_name = item_data.get("product_name", "")
                if not isinstance(product_name, str):
                    product_name = str(product_name or "")
                    repaired = True
                restored_items[sku_key] = ScanItem(
                    order_number=item_order_number,
                    sku=sku,
                    product_name=product_name,
                    quantity=quantity,
                    scanned=scanned,
                    row_number=row_number,
                )
            row_numbers = order_data.get("row_numbers", [])
            if not isinstance(row_numbers, list):
                row_numbers = []
                repaired = True
            valid_row_numbers = [
                value for value in row_numbers
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0
            ]
            repaired = repaired or len(valid_row_numbers) != len(row_numbers)
            orders[order_key] = {
                "order_number": order_number,
                "row_numbers": valid_row_numbers,
                "items": restored_items,
            }

        eligible_rows = [list(row) for row in eligible_row_payloads]
        source_headers = data.get("source_headers", [])
        if not isinstance(source_headers, list):
            raise ValueError("源数据表头结构错误")
        source_columns = self._detect_columns(source_headers)
        if source_columns["order"] is None or source_columns["sku"] is None:
            raise ValueError("源数据表头缺少订单号或 SKU")

        source_indexes_by_key = {}
        expected_item_keys = {
            (order_key, sku_key)
            for order_key, order in orders.items()
            for sku_key in order["items"]
        }
        continued_order = ""
        for index, row in enumerate(eligible_rows):
            explicit_order = display_value(self._cell(row, source_columns["order"]))
            if explicit_order:
                continued_order = explicit_order
            source_key = (
                normalize_code(explicit_order or continued_order),
                normalize_code(display_value(self._cell(row, source_columns["sku"]))),
            )
            if source_key not in expected_item_keys:
                raise ValueError("源数据行的订单或 SKU 归属无效")
            source_indexes_by_key.setdefault(source_key, []).append(index)

        for order_key, order in orders.items():
            for sku_key, item in order["items"].items():
                if len(source_indexes_by_key.get((order_key, sku_key), [])) != item.quantity:
                    raise ValueError("订单 SKU 数量与源数据归属不一致")
        total_quantity = sum(
            item.quantity
            for order in orders.values()
            for item in order["items"].values()
        )
        if total_quantity != len(eligible_rows):
            raise ValueError("订单数量与源数据不一致")

        raw_matched_indexes = data.get("matched_row_indexes", [])
        if not isinstance(raw_matched_indexes, list):
            raise ValueError("已匹配索引结构错误")
        matched_indexes = []
        for index in raw_matched_indexes:
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or not 0 <= index < len(eligible_rows)
                or index in matched_indexes
            ):
                raise ValueError("已匹配索引不可信")
            matched_indexes.append(index)
        confirmed_quantity = sum(
            item.scanned
            for order in orders.values()
            for item in order["items"].values()
        )
        if len(matched_indexes) != confirmed_quantity:
            raise ValueError("已匹配索引与确认数量不一致")

        raw_pending_indexes = data.get("pending_row_indexes_by_key", {})
        if not isinstance(raw_pending_indexes, dict):
            raise ValueError("待确认索引结构错误")
        pending_indexes = {}
        used_indexes = set(matched_indexes)
        expected_encoded_keys = {
            f"{order_key}{STATE_KEY_SEPARATOR}{sku_key}"
            for order_key, order in orders.items()
            for sku_key in order["items"]
        }
        if set(raw_pending_indexes) != expected_encoded_keys:
            raise ValueError("待确认索引键集合不一致")
        for order_key, order in orders.items():
            for sku_key, item in order["items"].items():
                encoded_key = f"{order_key}{STATE_KEY_SEPARATOR}{sku_key}"
                indexes = raw_pending_indexes[encoded_key]
                if not isinstance(indexes, list):
                    raise ValueError("待确认索引列表结构错误")
                valid_indexes = []
                for index in indexes:
                    if (
                        isinstance(index, bool)
                        or not isinstance(index, int)
                        or not 0 <= index < len(eligible_rows)
                        or index in used_indexes
                    ):
                        raise ValueError("待确认索引不可信或跨集合重叠")
                    if index not in source_indexes_by_key[(order_key, sku_key)]:
                        raise ValueError("待确认索引的订单或 SKU 归属不一致")
                    valid_indexes.append(index)
                    used_indexes.add(index)
                remaining = item.quantity - item.scanned
                if len(valid_indexes) != remaining:
                    raise ValueError("确认数量与待确认索引不一致")
                expected_matched_indexes = (
                    set(source_indexes_by_key[(order_key, sku_key)]) - set(valid_indexes)
                )
                actual_matched_indexes = set(matched_indexes) & set(
                    source_indexes_by_key[(order_key, sku_key)]
                )
                if (
                    actual_matched_indexes != expected_matched_indexes
                    or len(actual_matched_indexes) != item.scanned
                ):
                    raise ValueError("已匹配索引的订单或 SKU 归属不一致")
                pending_indexes[(order_key, sku_key)] = deque(valid_indexes)
        if used_indexes != set(range(len(eligible_rows))):
            raise ValueError("匹配索引未完整覆盖源数据")

        return ScanWave(
            wave_id=wave_id,
            name=name,
            source_path=source_path,
            imported_at=imported_at,
            orders=orders,
            source_headers=list(source_headers),
            eligible_rows=eligible_rows,
            pending_row_indexes_by_key=pending_indexes,
            matched_row_indexes=set(matched_indexes),
            source_kind=source_kind,
            excluded_orders=excluded_orders,
        ), repaired

    def _restore_pending_order(self, data, restored_waves):
        if not isinstance(data, dict):
            return None
        wave_id = data.get("wave_id")
        order_key = data.get("order_key")
        reason = data.get("reason")
        marked_at = data.get("marked_at")
        wave = restored_waves.get(wave_id) if isinstance(wave_id, str) else None
        if (
            not wave
            or not isinstance(order_key, str)
            or order_key not in wave.orders
            or reason not in PENDING_REASONS
            or not isinstance(marked_at, str)
            or not marked_at
        ):
            return None
        order = wave.orders[order_key]
        return PendingOrder(
            wave_id=wave_id,
            wave_name=wave.name,
            order_key=order_key,
            order_number=order["order_number"],
            reason=reason,
            marked_at=marked_at,
        )

    def _restore_nonnegative_int(self, value):
        if isinstance(value, bool):
            return 0, True
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return 0, True
        bounded = max(number, 0)
        return bounded, bounded != value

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
        self.persist_failed = False
        self._persist_failure_reason = ""
        self._safety_snapshot_trusted = False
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
    if action == "health_check":
        return ModuleResult(
            ok=True,
            message="scan_check health check passed.",
            data={"module": "scan_check", "healthy": True},
        )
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
