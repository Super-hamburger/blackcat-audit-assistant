"""Read the currently visible Co-creation order list without changing it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Mapping

from core.path_manager import PathManager


CO_CREATION_URL = "http://www.qs-co-creation.com/admin_hwc/index.php?lanx="


class CoCreationPageReadError(RuntimeError):
    """The operator needs to complete a safe, visible browser step first."""


@dataclass(frozen=True)
class CoCreationPageSnapshot:
    records: tuple[dict[str, str], ...]
    visible_dates: tuple[str, ...]

    @classmethod
    def from_payload(cls, payload: object) -> "CoCreationPageSnapshot":
        if not isinstance(payload, Mapping):
            return cls((), ())
        raw_records = payload.get("records", [])
        raw_dates = payload.get("visible_dates", [])
        records: list[dict[str, str]] = []
        if isinstance(raw_records, list):
            for raw_record in raw_records:
                if not isinstance(raw_record, Mapping):
                    continue
                records.append({
                    str(key): str(value or "").strip()
                    for key, value in raw_record.items()
                })
        visible_dates = tuple(
            str(value).strip()
            for value in raw_dates
            if isinstance(value, str) and str(value).strip()
        ) if isinstance(raw_dates, list) else ()
        return cls(tuple(records), visible_dates)


class CoCreationBrowserSession:
    """A visible Edge session dedicated to the read-only scan source.

    The browser never fills forms, clicks page controls, downloads files, or
    changes orders.  The operator signs in and runs the page query themselves;
    this adapter only reads the table that is already visible afterwards.
    """

    def __init__(self, *, url: str = CO_CREATION_URL, profile_dir: Path | None = None):
        self.url = url
        self.profile_dir = profile_dir or (
            PathManager.app_data_dir() / "scan-check-co-creation-edge-profile"
        )
        self._playwright = None
        self._context = None
        self._page = None

    @property
    def is_open(self) -> bool:
        return self._context is not None

    def open(self) -> None:
        """Open the login/list page in a visible, separate Edge profile."""
        if self._context is not None:
            try:
                if self._context.pages:
                    self._page = self._context.pages[-1]
                    self._page.bring_to_front()
                    return
            except Exception:
                self.close()

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise CoCreationPageReadError(
                "缺少共创只读浏览器组件，请重新安装测试版依赖后再试。"
            ) from error

        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self._playwright = sync_playwright().start()
            self._context = self._playwright.chromium.launch_persistent_context(
                str(self.profile_dir),
                channel="msedge",
                headless=False,
                accept_downloads=False,
            )
            self._page = self._context.pages[-1] if self._context.pages else self._context.new_page()
            self._page.goto(self.url, wait_until="domcontentloaded")
            self._page.bring_to_front()
        except Exception as error:
            self.close()
            raise CoCreationPageReadError(
                "无法打开共创网站。请确认此电脑已安装 Microsoft Edge，网络可访问该网站后重试。"
            ) from error

    def read_recent_two_days(self, start_date: date, end_date: date) -> list[dict[str, str]]:
        """Read a table only when the requested date range is visibly selected."""
        if self._context is None or self._page is None:
            raise CoCreationPageReadError("请先点击“打开共创（最近2天）”，登录并查询订单。")
        try:
            snapshots = [
                CoCreationPageSnapshot.from_payload(frame.evaluate(_READ_VISIBLE_TABLES_SCRIPT))
                for frame in self._page.frames
            ]
        except Exception as error:
            raise CoCreationPageReadError(
                "无法读取当前共创页面。请保持共创订单列表页面打开后重试。"
            ) from error
        return select_recent_two_day_records(snapshots, start_date, end_date)

    def close(self) -> None:
        context, playwright = self._context, self._playwright
        self._context = None
        self._page = None
        self._playwright = None
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:
                pass


def select_recent_two_day_records(
    snapshots: Iterable[CoCreationPageSnapshot],
    start_date: date,
    end_date: date,
) -> list[dict[str, str]]:
    """Choose the visible table that proves it is scoped to the requested dates."""
    expected_dates = {start_date.isoformat(), end_date.isoformat()}
    candidates = [
        snapshot
        for snapshot in snapshots
        if expected_dates.issubset(set(snapshot.visible_dates))
    ]
    matching_tables = [snapshot for snapshot in candidates if snapshot.records]
    if matching_tables:
        return list(max(matching_tables, key=lambda snapshot: len(snapshot.records)).records)
    if candidates:
        return []
    raise CoCreationPageReadError(
        "未确认共创页面的日期范围。请在待发货订单页手动选择"
        f" {start_date.isoformat()} 至 {end_date.isoformat()} 并点击查询，再读取。"
    )


_READ_VISIBLE_TABLES_SCRIPT = r"""
() => {
  const clean = (value) => String(value || '')
    .replace(/\u00a0/g, ' ')
    .replace(/[\t\r ]+/g, ' ')
    .trim();
  const normalizeHeader = (value) => clean(value).replace(/[\s_\-]/g, '').toLowerCase();
  const aliases = {
    order: ['出库单号', '出库单', 'outboundno', 'outboundnumber'],
    sku: ['sku', '商品编码', '品番', '条码'],
    quantity: ['数量', '出库数量', '发货数量', 'quantity', 'qty'],
    status: ['状态', 'status'],
    product_name: ['商品名称', '商品名', '品名', 'productname'],
    shipping_method: ['运输方式', '配送方式', 'shippingmethod'],
    added_at: ['添加时间', '创建时间', 'createdat', 'addedat']
  };
  const findColumn = (headers, names) => headers.findIndex((header) =>
    names.some((name) => header === normalizeHeader(name) || header.includes(normalizeHeader(name)))
  );
  const gridFor = (table) => {
    const carry = [];
    return Array.from(table.rows).map((tr) => {
      const values = [];
      for (let column = 0; column < carry.length; column += 1) {
        const pending = carry[column];
        if (!pending) continue;
        values[column] = pending.text;
        pending.rowsLeft -= 1;
        if (pending.rowsLeft <= 0) carry[column] = undefined;
      }
      let column = 0;
      Array.from(tr.cells).forEach((cell) => {
        while (Object.prototype.hasOwnProperty.call(values, column)) column += 1;
        const text = clean(cell.innerText || cell.textContent);
        const columnSpan = Math.max(1, Number(cell.colSpan) || 1);
        const rowSpan = Math.max(1, Number(cell.rowSpan) || 1);
        for (let index = 0; index < columnSpan; index += 1) {
          values[column + index] = text;
          if (rowSpan > 1) carry[column + index] = { text, rowsLeft: rowSpan - 1 };
        }
        column += columnSpan;
      });
      return values;
    });
  };
  const result = { records: [], visible_dates: [] };
  Array.from(document.querySelectorAll('input')).forEach((input) => {
    const value = clean(input.value);
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) result.visible_dates.push(value);
  });
  Array.from(document.querySelectorAll('table')).forEach((table) => {
    if (result.records.length) return;
    const rows = gridFor(table);
    const headerIndex = rows.findIndex((row) =>
      row.some((value) => normalizeHeader(value).includes(normalizeHeader('出库单号')))
    );
    if (headerIndex < 0) return;
    const headers = rows[headerIndex].map(normalizeHeader);
    const columns = Object.fromEntries(Object.entries(aliases).map(([key, names]) => [key, findColumn(headers, names)]));
    if (columns.order < 0 || columns.sku < 0 || columns.quantity < 0 || columns.status < 0) return;
    for (const row of rows.slice(headerIndex + 1)) {
      const orderNumber = clean(row[columns.order]);
      const sku = clean(row[columns.sku]);
      const quantity = clean(row[columns.quantity]);
      const status = clean(row[columns.status]);
      if (!orderNumber && !sku && !quantity && !status) continue;
      result.records.push({
        '出库单号': orderNumber,
        'SKU': sku,
        '数量': quantity,
        '状态': status,
        '商品名称': columns.product_name >= 0 ? clean(row[columns.product_name]) : '',
        '运输方式': columns.shipping_method >= 0 ? clean(row[columns.shipping_method]) : '',
        '添加时间': columns.added_at >= 0 ? clean(row[columns.added_at]) : ''
      });
    }
  });
  result.visible_dates = Array.from(new Set(result.visible_dates));
  return result;
}
"""
