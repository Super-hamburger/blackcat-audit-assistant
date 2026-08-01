from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable, Mapping


SOURCE_HEADERS = [
    "出库单号",
    "SKU",
    "数量",
    "商品名称",
    "运输方式",
    "状态",
    "添加时间",
]


@dataclass(frozen=True)
class CoCreationSourceRow:
    order_number: str
    sku: str
    quantity: int
    product_name: str
    shipping_method: str
    status: str
    added_at: str
    source_row_number: int

    def to_source_row(self) -> list[str | int]:
        return [
            self.order_number,
            self.sku,
            self.quantity,
            self.product_name,
            self.shipping_method,
            self.status,
            self.added_at,
        ]


@dataclass(frozen=True)
class CoCreationImportBatch:
    accepted_rows: tuple[CoCreationSourceRow, ...]
    excluded_orders: tuple[dict[str, str], ...]


def filter_single_item_pending_orders(
    records: Iterable[Mapping[str, object]],
) -> CoCreationImportBatch:
    """Keep only one-row, quantity-one, pending orders from a read-only page."""

    grouped: dict[str, list[CoCreationSourceRow | dict[str, str]]] = {}
    continued_order_number = ""
    for row_number, record in enumerate(records, start=1):
        if not isinstance(record, Mapping):
            grouped.setdefault(f"#ROW-{row_number}", []).append(
                {"reason": "网站订单行不是可读取对象", "row_number": str(row_number)}
            )
            continue

        explicit_order_number = _display(
            _value(record, "出库单号", "出库单", "outbound_no", "outbound_number")
        )
        sku = _display(_value(record, "SKU", "sku", "商品编码", "品番", "条码"))
        status = _display(_value(record, "状态", "status"))
        quantity_value = _value(record, "数量", "quantity", "qty", "出库数量", "发货数量")
        if explicit_order_number:
            continued_order_number = explicit_order_number
        order_number = explicit_order_number
        if not order_number and continued_order_number and (sku or status or quantity_value):
            order_number = continued_order_number
        key = _normalize(order_number) or f"#ROW-{row_number}"
        reason = _row_rejection_reason(order_number, sku, quantity_value, status)
        if reason:
            grouped.setdefault(key, []).append(
                {
                    "order_number": order_number,
                    "reason": reason,
                    "row_number": str(row_number),
                }
            )
            continue
        grouped.setdefault(key, []).append(
            CoCreationSourceRow(
                order_number=order_number,
                sku=sku,
                quantity=1,
                product_name=_display(_value(record, "商品名称", "商品名", "品名", "product_name")),
                shipping_method=_display(_value(record, "运输方式", "配送方式", "shipping_method")),
                status=status,
                added_at=_display(_value(record, "添加时间", "创建时间", "added_at", "created_at")),
                source_row_number=row_number,
            )
        )

    accepted: list[CoCreationSourceRow] = []
    excluded: list[dict[str, str]] = []
    for key, entries in grouped.items():
        order_number = next(
            (
                entry.order_number
                for entry in entries
                if isinstance(entry, CoCreationSourceRow)
            ),
            next(
                (
                    str(entry.get("order_number", "") or "")
                    for entry in entries
                    if isinstance(entry, dict)
                ),
                "",
            ),
        )
        if len(entries) != 1:
            excluded.append(
                {
                    "order_number": order_number or key,
                    "reason": "同一出库单含多条商品记录，仅处理单件订单",
                }
            )
            continue
        entry = entries[0]
        if isinstance(entry, CoCreationSourceRow):
            accepted.append(entry)
        else:
            excluded.append(
                {
                    "order_number": order_number or key,
                    "reason": str(entry.get("reason", "网站订单行不符合单件验单规则")),
                }
            )

    return CoCreationImportBatch(tuple(accepted), tuple(excluded))


def _value(record: Mapping[str, object], *keys: str) -> object:
    normalized = {_normalize_header(key): value for key, value in record.items()}
    for key in keys:
        if key in record:
            return record[key]
        value = normalized.get(_normalize_header(key))
        if value is not None:
            return value
    return ""


def _normalize_header(value: object) -> str:
    return re.sub(r"[\s_\-]+", "", str(value or "")).lower()


def _normalize(value: object) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _display(value: object) -> str:
    text = str(value or "").strip()
    return text[:-2] if text.endswith(".0") else text


def _row_rejection_reason(
    order_number: str,
    sku: str,
    quantity_value: object,
    status: str,
) -> str:
    if not order_number or re.fullmatch(r"\d+", order_number) is None:
        return "出库单号不是纯数字"
    if not sku:
        return "SKU 为空"
    if "\n" in sku or "\r" in sku:
        return "SKU 单元格包含多条商品记录，仅处理单件订单"
    if _quantity(quantity_value) != 1:
        return "数量不是 1，仅处理单件订单"
    if status != "待发货":
        return "订单状态不是待发货"
    return ""


def _quantity(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        decimal = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not decimal.is_finite() or decimal != decimal.to_integral_value():
        return None
    return int(decimal)
