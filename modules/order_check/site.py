"""Read the pending orders of a date range from the 共创 website. Read only.

The user signs in by hand in the Edge window that opens. This then opens the
待发货 list by its own address, fills in the two dates, presses 查询 and turns
pages. Inside the site's start page several lists with the same columns can be
open at once (pb=2 is 待打包), so the list is never looked for through the menus.
"""
import json
import re
import time
from urllib.parse import parse_qsl, urlparse

from core.path_manager import PathManager
from modules.scan_check.co_creation_browser import (
    _READ_VISIBLE_TABLES_SCRIPT, CO_CREATION_URL, CoCreationBrowserSession,
    CoCreationPageReadError, CoCreationPageSnapshot,
)

LIST_URL = "http://www.qs-co-creation.com/admin_hwc/hwc_deliver.php?act=list&pb=3"

_VISIBLE = r"""
  const visible = (e) => { const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
"""
_LOGIN_SCRIPT = "() => {" + _VISIBLE + """
  return document.readyState !== 'complete' || [...document.querySelectorAll('input[type=password]')].some(visible); }"""
# The result replaces the table without reloading the page, so the old one is marked.
_QUERY_SCRIPT = "([start, end]) => {" + _VISIBLE + r"""
  const label = (e) => String(e.innerText || e.value || e.textContent || '').replace(/\s+/g, '');
  const dates = ['#start_date', '#end_date'].map((name) => document.querySelector(name));
  const buttons = [...document.querySelectorAll('button, a, input[type="button"], input[type="submit"]')]
    .filter((e) => visible(e) && label(e) === '查询');
  if (!dates[0] || !dates[1] || buttons.length !== 1) return false;
  [start, end].forEach((value, i) => {
    dates[i].value = value;
    ['input', 'change'].forEach((name) => dates[i].dispatchEvent(new Event(name, { bubbles: true })));
  });
  document.querySelectorAll('table').forEach((table) => { table.__deskOld = true; });
  buttons[0].click();
  return true;
}
"""
_ANSWERED_SCRIPT = r"""
([start, end]) => {
  const value = (name) => (document.querySelector(name) || {}).value;
  const fresh = [...document.querySelectorAll('table')].some((table) =>
    !table.__deskOld && [...table.rows].some((row) => [...row.cells].some((cell) => cell.textContent.includes('出库单号'))));
  return fresh && value('#start_date') === start && value('#end_date') === end;
}
"""


class SiteError(Exception):
    """A problem explained for the user."""


def _reason(error):
    """The browser's own error, so a screenshot is enough to find the cause."""
    text = str(error).strip().splitlines()
    code = re.search(r"ERR_[A-Z_]+", str(error))
    known = {"ERR_NAME_NOT_RESOLVED": "，请检查网络", "ERR_INTERNET_DISCONNECTED": "，电脑没有联网",
             "ERR_CONNECTION_TIMED_OUT": "，网站没有回应，请稍后再试"}
    if code:
        return f"{known.get(code.group(0), '')}（{code.group(0)}）"
    return f"（{text[0][:120]}）" if text else ""


class SiteSession(CoCreationBrowserSession):
    headless = False
    crashed = False
    answer_limits = (30, 60, 90)  # seconds to wait for a query before opening the list again

    def __init__(self):
        super().__init__(profile_dir=PathManager.app_data_dir() / "desk-co-creation-profile")

    def prepare(self, context):
        """Hook for tests, which answer every request themselves."""

    def _allow_http(self):
        """Turn off "always use https" in this window's own profile.

        The site only works over http: its https certificate is for another name.
        Edge would switch to https by itself and then block the page. The user's
        normal Edge has a different profile and is not affected.
        """
        path = self.profile_dir / "Default" / "Preferences"
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = {}
        if settings.get("https_only_mode_enabled") is not False:
            settings["https_only_mode_enabled"] = False
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")

    def open(self):
        from playwright.sync_api import sync_playwright
        try:
            self._allow_http()
            self._playwright = sync_playwright().start()
            self._context = self._playwright.chromium.launch_persistent_context(
                str(self.profile_dir), channel="msedge", headless=self.headless, accept_downloads=False, no_viewport=True)
            self.prepare(self._context)
            self._page = self._context.pages[-1] if self._context.pages else self._context.new_page()
            self.crashed = False
            self._page.on("crash", lambda *_page: setattr(self, "crashed", True))
            self._running, self._answered = set(), []
            self._page.on("request", lambda request: self._is_query(request) and self._running.add(request))
            self._page.on("requestfailed", lambda request: self._running.discard(request))
            self._page.on("requestfinished", self._on_finished)
        except Exception as error:
            self.close()
            raise SiteError(f"Edge 没能启动{_reason(error)}") from error
        try:
            self._page.goto(CO_CREATION_URL, wait_until="domcontentloaded")
        except Exception as error:
            self.close()
            raise SiteError(f"共创网站打不开{_reason(error)}") from error

    def read_orders(self, start, end, say=lambda text: None, stopped=lambda: False, login_seconds=600):
        """All rows between two ISO dates. Waits while the user signs in."""
        try:
            if self._context is None or self._page is None or self._page.is_closed() or self.crashed:
                self.close()
                say("正在打开共创网站")
                self.open()
            self._open_list(say, stopped, login_seconds)
            snapshot = self._query(start, end, say, stopped)
            if not snapshot.records:
                raise SiteError("网站上这段日期没有待发货订单")
            say(f"正在读取，共 {snapshot.total_pages or 1} 页")
            records = self.read_current_query()
        except CoCreationPageReadError as error:
            raise SiteError(str(error)) from error
        except SiteError:
            raise
        except Exception as error:
            closed = self._page is None or self._page.is_closed()
            self.close()
            raise SiteError("共创网站的窗口被关掉了，请重新读取" if closed else "读取网站时中断了，请再试一次") from error
        # The site must have applied the dates; anything else would check the wrong orders.
        if any(not start <= row["添加时间"][:10] <= end for row in records if row.get("添加时间")):
            raise SiteError("网站没有按选的日期查询，请再试一次，或改用网站导出的 Excel")
        expected = snapshot.total_records
        numbers = {row["出库单号"] for row in records}
        if expected is not None and expected not in (len(numbers), len(records)):
            raise SiteError(f"网站显示 {expected} 单，只读到 {len(numbers)} 单，没有导入，请再试一次")
        return records

    def _needs_login(self):
        """True while a password box is shown or a page is still loading."""
        for frame in self._page.frames:
            try:
                if frame.evaluate(_LOGIN_SCRIPT):
                    return True
            except Exception:
                return True  # the frame is being replaced
        return False

    def _open_list(self, say, stopped, login_seconds):
        """Wait until the user has signed in, then open the 待发货 list itself."""
        end, calm, tries, asked = time.monotonic() + login_seconds, 0, 0, False
        while True:
            if stopped():
                raise SiteError("已取消读取")
            if self.crashed:
                raise SiteError("网页崩溃了，请重新读取")
            if time.monotonic() > end:
                raise SiteError("等了很久还没登录，请重新读取")
            if self._needs_login():
                calm = 0
                if not asked and self._page.locator("input[type=password]").count():
                    self._page.bring_to_front()
                    say("请在打开的 Edge 窗口里登录，登录后会自动继续")
                    asked = True
            else:
                calm += 1
            if calm >= 2:  # signed in, and not in the middle of signing in
                if tries == 3:
                    raise SiteError("登录后打不开待发货订单页，请确认这个账号能看到待发货订单")
                say("正在打开待发货订单")
                self._page.goto(LIST_URL, wait_until="domcontentloaded")
                if "pb=3" in self._page.url and self._page.locator("#start_date").count():
                    return
                tries, calm = tries + 1, 0
            self._page.wait_for_timeout(400)

    @staticmethod
    def _is_query(request):
        return "is_ajax=1" in request.url

    def _on_finished(self, request):
        if request in self._running:
            self._running.discard(request)
            self._answered.append(request)

    def _query(self, start, end, say, stopped):
        """Ask for the chosen days; open the list again when the site does not answer."""
        for attempt, limit in enumerate(self.answer_limits):
            if attempt:
                say(f"网站一直没有反应，正在自动重试（第 {attempt + 1} 次）")
                self._running.clear()  # opening the list again drops the unanswered query
                self._page.goto(LIST_URL, wait_until="domcontentloaded")
            # The page may load its own list first. Asking at the same time can get lost.
            self._wait(lambda: self._page.evaluate("document.readyState === 'complete'") and not self._running, 20, stopped)
            if not attempt:
                say("正在查询订单")
            self._answered.clear()
            if not self._page.evaluate(_QUERY_SCRIPT, [start, end]):
                raise SiteError("网站页面和以前不一样，找不到日期或“查询”按钮。请改用网站导出的 Excel")
            if self._wait(lambda: self._got_answer(start, end), limit, stopped):
                return CoCreationPageSnapshot.from_payload(self._page.evaluate(_READ_VISIBLE_TABLES_SCRIPT))
        raise SiteError("网站一直没有返回查询结果，请稍后再试，或改用网站导出的 Excel")

    def _got_answer(self, start, end):
        """True once the site has answered the query for exactly these days and shows it."""
        ours = any({("start_date", start), ("end_date", end)} <= set(parse_qsl(request.post_data or ""))
                   for request in self._answered)
        return ours and self._page.evaluate(_ANSWERED_SCRIPT, [start, end])

    def _wait(self, condition, seconds, stopped):
        finish = time.monotonic() + seconds
        while time.monotonic() < finish:
            if stopped():
                raise SiteError("已取消读取")
            if self.crashed:
                raise SiteError("网页崩溃了，请重新读取")
            if condition():
                return True
            self._page.wait_for_timeout(200)
        return False

    def _wait_for_page(self, expected_page):
        finish = time.monotonic() + 90  # the site can be slow with 300 orders per page
        while time.monotonic() < finish:
            self._page.wait_for_timeout(200)
            frame, snapshot = self._read_current_snapshot()
            if snapshot.current_page == expected_page:
                return frame, snapshot
        raise SiteError(f"网站没有翻到第 {expected_page} 页，没有导入，请再试一次")

    def describe(self):
        """Where the window is, for the log. No order data and no address parameters."""
        try:
            parts = []
            for frame in self._page.frames:
                url = urlparse(frame.url)
                wanted = "&".join(f"{key}={value}" for key, value in parse_qsl(url.query) if key in ("act", "pb"))
                boxes = frame.locator("input[type=password]").count(), frame.locator("#start_date").count()
                parts.append(f"{url.path}?{wanted} 密码框{boxes[0]} 日期框{boxes[1]}")
            return "；".join(parts)
        except Exception:
            return "窗口已关闭"
