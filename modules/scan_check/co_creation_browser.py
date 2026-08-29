"""Read the currently visible Co-creation order list without changing it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from core.path_manager import PathManager


CO_CREATION_URL = "http://www.qs-co-creation.com/admin_hwc/index.php?lanx="


class CoCreationPageReadError(RuntimeError):
    """The operator needs to complete a safe, visible browser step first."""


@dataclass(frozen=True)
class CoCreationNavigationResult:
    reached_pending_shipping: bool


@dataclass(frozen=True)
class CoCreationPageSnapshot:
    records: tuple[dict[str, str], ...]
    visible_dates: tuple[str, ...]
    table_found: bool = False
    current_page: int | None = None
    total_pages: int | None = None
    total_records: int | None = None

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
        raw_pagination = payload.get("pagination", {})
        pagination = raw_pagination if isinstance(raw_pagination, Mapping) else {}
        return cls(
            tuple(records),
            visible_dates,
            bool(payload.get("table_found")) or bool(records),
            _positive_int_or_none(pagination.get("current_page")),
            _positive_int_or_none(pagination.get("total_pages")),
            _nonnegative_int_or_none(pagination.get("total_records")),
        )


class CoCreationBrowserSession:
    """A visible Edge session dedicated to the read-only scan source.

    The browser never fills or submits query forms, downloads files, or changes
    orders.  The operator signs in and runs any desired page query themselves;
    this adapter only navigates to the list and reads all pages of that result.
    """

    def __init__(self, *, url: str = CO_CREATION_URL, profile_dir: Path | None = None):
        self.url = url
        self.profile_dir = profile_dir or (
            PathManager.app_data_dir() / "scan-check-co-creation-edge-profile"
        )
        self._playwright = None
        self._context = None
        self._page = None
        self.last_read_page_count = 0

    @property
    def is_open(self) -> bool:
        return self._context is not None

    def open(self) -> CoCreationNavigationResult:
        """Open the site and safely try to reach the pending-shipment list."""
        if self._context is not None:
            try:
                if self._context.pages:
                    self._page = self._context.pages[-1]
                    self._page.bring_to_front()
                    return self.navigate_to_pending_shipping()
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
            return self.navigate_to_pending_shipping()
        except Exception as error:
            self.close()
            raise CoCreationPageReadError(
                "无法打开共创网站。请确认此电脑已安装 Microsoft Edge，网络可访问该网站后重试。"
            ) from error

    def navigate_to_pending_shipping(self) -> CoCreationNavigationResult:
        """Only navigate to the order list without changing its query."""
        if self._context is None or self._page is None or self.url != CO_CREATION_URL:
            return CoCreationNavigationResult(False)

        parent_expanded = False
        pending_shipping_clicked = False
        for _ in range(30):
            table_frame = self._find_order_table_frame()
            if table_frame is not None:
                return CoCreationNavigationResult(True)
            for frame in self._page.frames:
                if pending_shipping_clicked:
                    break
                try:
                    action = frame.evaluate(
                        _CLICK_PENDING_SHIPPING_MENU_SCRIPT,
                        {"allow_parent": not parent_expanded},
                    )
                except Exception:
                    continue
                if action == "pending_shipping_clicked":
                    pending_shipping_clicked = True
                    break
                if action == "drop_ship_expanded":
                    parent_expanded = True
            if parent_expanded and not pending_shipping_clicked:
                # Let the submenu appear before checking its exact navigation label.
                self._page.wait_for_timeout(200)
            self._page.wait_for_timeout(200)
        return CoCreationNavigationResult(False)

    def _find_order_table_frame(self):
        for frame in self._page.frames:
            try:
                snapshot = CoCreationPageSnapshot.from_payload(
                    frame.evaluate(_READ_VISIBLE_TABLES_SCRIPT)
                )
            except Exception:
                continue
            if snapshot.table_found:
                return frame
        return None

    def read_current_query(self) -> list[dict[str, str]]:
        """Read every page of the operator's current query result.

        The only browser interaction is clicking the pagination control labelled
        "下一页".  It never changes an order, submits a form, or downloads data.
        """
        if self._context is None or self._page is None:
            raise CoCreationPageReadError("请先点击“打开共创待发货页”，登录并查询订单。")
        self.last_read_page_count = 0
        try:
            frame, snapshot = self._read_current_snapshot()
        except Exception as error:
            if isinstance(error, CoCreationPageReadError):
                raise
            raise CoCreationPageReadError(
                "无法读取当前共创页面。请保持共创订单列表页面打开后重试。"
            ) from error

        current_page, total_pages = snapshot.current_page, snapshot.total_pages
        if current_page is None or total_pages is None:
            raise CoCreationPageReadError(
                "未识别共创订单列表的分页信息。为避免遗漏订单，请确认页面底部显示"
                "“总计…分为…页当前第…页”后重试。"
            )
        if current_page != 1:
            raise CoCreationPageReadError(
                "请先在共创订单列表切换到“第一页”，再读取全部订单。"
            )
        if total_pages > 50:
            raise CoCreationPageReadError(
                "共创返回的页数异常，已停止读取以避免误操作。请在共创页缩小当前查询结果后重试。"
            )

        records = list(snapshot.records)
        for expected_page in range(2, total_pages + 1):
            self._click_next_page(frame)
            frame, next_snapshot = self._wait_for_page(expected_page)
            if next_snapshot.total_pages != total_pages:
                raise CoCreationPageReadError(
                    "读取期间共创订单页数发生变化，已停止导入以避免遗漏或重复。"
                )
            records.extend(next_snapshot.records)

        self.last_read_page_count = total_pages
        return records

    def _read_current_snapshot(self):
        candidates = [
            (frame, CoCreationPageSnapshot.from_payload(frame.evaluate(_READ_VISIBLE_TABLES_SCRIPT)))
            for frame in self._page.frames
        ]
        snapshot = select_current_query_snapshot(
            candidate_snapshot for _, candidate_snapshot in candidates
        )
        for frame, candidate_snapshot in candidates:
            if candidate_snapshot is snapshot:
                return frame, candidate_snapshot
        raise CoCreationPageReadError("未找到可读取的共创待发货订单表。")

    def _click_next_page(self, frame) -> None:
        clicked = bool(frame.evaluate(_CLICK_NEXT_PAGE_SCRIPT))
        if not clicked:
            raise CoCreationPageReadError(
                "未找到可用的“下一页”分页按钮，已停止读取以避免漏读订单。"
            )

    def _wait_for_page(self, expected_page: int):
        for _ in range(30):
            self._page.wait_for_timeout(200)
            frame, snapshot = self._read_current_snapshot()
            if snapshot.current_page == expected_page:
                return frame, snapshot
        raise CoCreationPageReadError(
            f"点击下一页后未切换到第 {expected_page} 页，已停止读取以避免重复导入。"
        )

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


def select_current_query_snapshot(
    snapshots: Iterable[CoCreationPageSnapshot],
) -> CoCreationPageSnapshot:
    """Choose the readable order table without imposing a date range."""
    matching_tables = [snapshot for snapshot in snapshots if snapshot.table_found]
    if matching_tables:
        return max(
            matching_tables,
            key=lambda snapshot: (
                snapshot.current_page is not None and snapshot.total_pages is not None,
                len(snapshot.records),
            ),
        )
    raise CoCreationPageReadError(
        "未找到可读取的共创待发货订单表。请在共创页完成任意需要的查询，"
        "确认结果位于第一页后再读取。"
    )


def select_current_query_records(
    snapshots: Iterable[CoCreationPageSnapshot],
) -> list[dict[str, str]]:
    """Compatibility helper for callers that only need the current page rows."""
    return list(select_current_query_snapshot(snapshots).records)


def _positive_int_or_none(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _nonnegative_int_or_none(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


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
  const result = { records: [], visible_dates: [], table_found: false, pagination: {} };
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
    result.table_found = true;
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
  const pageText = clean(document.body.innerText || document.body.textContent);
  const pageMatch = pageText.match(/总计\s*(\d+)\s*个记录\s*分为\s*(\d+)\s*页\s*当前第\s*(\d+)\s*页/);
  if (pageMatch) {
    result.pagination = {
      total_records: Number(pageMatch[1]),
      total_pages: Number(pageMatch[2]),
      current_page: Number(pageMatch[3])
    };
  }
  result.visible_dates = Array.from(new Set(result.visible_dates));
  return result;
}
"""

_CLICK_NEXT_PAGE_SCRIPT = r"""
() => {
  const clean = (value) => String(value || '').replace(/\s+/g, '').trim();
  const isVisible = (element) => {
    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  };
  const isDisabled = (element) => element.disabled === true
    || element.getAttribute('aria-disabled') === 'true'
    || /(^|\s)(disabled|disable)(\s|$)/i.test(String(element.className || ''));
  const elements = Array.from(document.querySelectorAll('a, button, input[type="button"], input[type="submit"]'));
  const next = elements.find((element) => {
    const label = clean(element.innerText || element.value || element.textContent);
    return isVisible(element) && (label === '下一页' || label === '下页' || label === 'next');
  });
  if (!next || isDisabled(next)) return false;
  next.click();
  return true;
}
"""
_CLICK_PENDING_SHIPPING_MENU_SCRIPT = r"""
(options) => {
  const clean = (value) => String(value || '').replace(/\s+/g, '').trim();
  const isVisible = (element) => {
    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  };
  const clickable = Array.from(document.querySelectorAll('a, button, [role="menuitem"], [onclick]'));
  const clickExact = (label) => {
    const element = clickable.find((candidate) =>
      isVisible(candidate) && clean(candidate.innerText || candidate.textContent || candidate.title) === label
    );
    if (!element) return false;
    element.click();
    return true;
  };
  // These are navigation labels only.  No business-action labels are considered.
  if (clickExact('待发货订单')) return 'pending_shipping_clicked';
  if (options && options.allow_parent && clickExact('代发订单')) return 'drop_ship_expanded';
  return 'not_found';
}
"""
