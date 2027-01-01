"""Runs the website reader in real Edge against a stand-in site. Nothing leaves this computer."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, parse_qsl, urlparse

from core.utils.path_manager import PathManager
from modules.order_check.checker import split_orders
from modules.order_check.site import CO_CREATION_URL, SiteError, SiteSession

LOGIN = """<form method=post action="privilege.php?act=signin"><input name=user><input type=password name=p><button>登录</button></form>"""
# After signing in the site shows its start page: a top menu and lists in frames, one of them the wrong one.
MAIN = """<a id=con_menu4>订单中心</a><iframe id=clearDetail src="hwc_deliver.php?act=list&pb=2"></iframe>"""
# The list answers 查询 and 下一页 in the background, a moment later, by replacing #listDiv.
LIST = """<input type=hidden value="2020-01-01"><form name=searchForm><select><option>添加时间</select>%s
<input type=button value="查询" onclick="ask(1)"><input type=button value="导出订单" onclick="fetch('export')"></form><div id=listDiv>%s</div>
<script>async function ask(p) { const v = (n) => document.querySelector(n).value;
const r = await fetch('hwc_deliver.php?is_ajax=1', {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'},
body: `act=query_order_list&start_date=${v('#start_date')}&end_date=${v('#end_date')}&page=${p}`});
const t = await r.text(); setTimeout(() => { document.querySelector('#listDiv').innerHTML = t; }, 600); }
if (%s) ask(1);</script>"""
DATES = "<input id=start_date value=2027-01-01><input id=end_date value=2027-01-01>"
PER_PAGE = 3


def order_rows(day, count):
    return [dict(number=str(400000001000 + int(day[-2:]) * 100 + i), sku=f"sku{day[-2:]}{i}", day=day) for i in range(count)]


class FakeSite:
    """Same addresses, controls and background answers as the real site."""
    def __init__(self):
        self.signed_in, self.requests, self.ignore_dates, self.dates, self.down = True, [], False, DATES, False
        self.allowed, self.loads_itself, self.lost = True, False, 0
        self.held = []
        self.orders = order_rows("2026-12-31", 2) + order_rows("2027-01-01", 5)

    def answer(self, route):
        url = urlparse(route.request.url)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        page = url.path.rsplit("/", 1)[-1]
        while self.held:  # a browser cancels these when the page is opened again
            self.held.pop().abort()
        self.requests.append((route.request.method, page, query))
        if url.scheme != "http" or self.down:  # like the real site, whose https is broken
            return route.abort("blockedbyclient")
        if query.get("act") == "signin":
            self.signed_in = True
        if page == "privilege.php" and query.get("act") == "login":
            body = LOGIN
        elif not self.signed_in:
            body = "<script>location = 'privilege.php?act=login'</script>"  # a 302 from Playwright breaks the page
        elif page == "hwc_deliver.php" and "is_ajax" in query:
            if self.lost:  # the site never answers this one
                self.lost -= 1
                self.held.append(route)
                return
            asked = dict(parse_qsl(route.request.post_data))
            body = self.table(asked["start_date"], asked["end_date"], int(asked["page"]))
        elif page == "hwc_deliver.php" and (self.allowed or query.get("pb") != "3"):
            body = LIST % (self.dates, self.table("2027-01-01", "2027-01-01", 1), "true" if self.loads_itself else "false")
        else:
            body = MAIN
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=f"<meta charset=utf-8>{body}")

    def table(self, start, end, page):
        found = [o for o in self.orders if self.ignore_dates or start <= o["day"] <= end]
        pages = max(1, -(-len(found) // PER_PAGE))
        cells = ""
        for order in found[(page - 1) * PER_PAGE:page * PER_PAGE]:
            skus = order.get("skus", [order["sku"]])
            for index, sku in enumerate(skus):
                span = f"rowspan={len(skus)}" if len(skus) > 1 else ""
                first = f"<td {span}>{order['number']}</td><td {span}>E-1</td>" if not index else ""
                last = f"<td {span}>待发货</td><td {span}></td><td {span}>{order['day']} 12:22:49</td>" if not index else ""
                cells += f"<tr>{first}<td>{sku}</td><td>1</td>{last}</tr>"
        return f"""<table><tr><th>出库单号<th>参考单号<th>SKU<th>数量<th>状态<th>推送状态<th>添加时间</tr>{cells}</table>
总计 {len(found)} 个记录分为 {pages} 页当前第 {page} 页，每页 <a href="javascript:{f'ask({page + 1})' if page < pages else 'void 0'}">下一页</a>"""


class Session(SiteSession):
    headless = True
    answer_limits = (3, 6)

    def __init__(self, site):
        super().__init__()
        self.site = site

    def prepare(self, context):
        context.route("**/*", self.site.answer)


class SiteSessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        base = patch.object(PathManager, "app_data_dir", staticmethod(lambda: Path(folder.name)))
        base.start()
        cls.addClassCleanup(base.stop)
        cls.session = Session(FakeSite())
        cls.addClassCleanup(cls.session.close)

    def setUp(self):
        self.site = self.session.site
        while self.site.held:
            self.site.held.pop().abort()
        self.site.__init__()
        if self.session._page is not None and not self.session._page.is_closed() and not self.session.crashed:
            self.session._page.goto(CO_CREATION_URL)  # leave the previous test's page

    def read(self, start="2027-01-01", end="2027-01-01", **options):
        options.setdefault("login_seconds", 8)
        return self.session.read_orders(start, end, **options)

    def test_reads_every_page_of_the_chosen_days_and_changes_nothing(self):
        self.site.orders[3]["skus"] = ["one", "two"]
        orders, excluded = split_orders(self.read())
        self.assertEqual(4, len(orders))
        self.assertEqual(["这一单有多种商品"], list(excluded.values()))
        orders, _excluded = split_orders(self.read("2026-12-31", "2027-01-01"))
        self.assertEqual(6, len(orders))
        self.assertFalse([r for r in self.site.requests if r[0] != "GET" and "is_ajax" not in r[2]])
        self.assertFalse([r for r in self.site.requests if r[1] == "export"])

    def test_waits_for_the_answer_instead_of_reading_the_old_list(self):
        rows = self.read("2026-12-31", "2026-12-31")
        self.assertEqual({"2026-12-31"}, {row["添加时间"][:10] for row in rows})
        self.assertEqual(2, len(rows))

    def test_the_list_the_page_loads_by_itself_is_not_taken_for_the_answer(self):
        self.site.loads_itself = True
        rows = self.read("2026-12-31", "2027-01-01")
        self.assertEqual({"2026-12-31", "2027-01-01"}, {row["添加时间"][:10] for row in rows})
        self.assertEqual(7, len(rows))

    def test_asks_again_when_the_site_does_not_answer(self):
        messages = []
        self.site.lost = 1
        self.assertEqual(5, len(self.read(say=messages.append)))
        self.assertEqual(1, sum("自动重试" in text for text in messages))

    def test_gives_up_when_the_site_never_answers(self):
        self.site.lost = 9
        with self.assertRaisesRegex(SiteError, "一直没有返回"):
            self.read()

    def test_waits_for_the_user_to_sign_in(self):
        self.session.close()
        self.site.signed_in = False
        messages = []

        def say(text):
            messages.append(text)
            if "登录" in text:  # the user signs in by hand
                self.session._page.locator("button").click()

        self.assertEqual(5, len(self.read(say=say)))
        self.assertEqual(1, sum("请在打开的 Edge 窗口里登录" in text for text in messages))

    def test_account_without_the_list(self):
        self.site.allowed = False
        with self.assertRaisesRegex(SiteError, "打不开待发货订单页"):
            self.read()
        self.assertIn("日期框0", self.session.describe())

    def test_window_opens_once_when_the_site_is_down(self):
        self.session.close()
        self.site.down = True
        with patch.object(Session, "prepare", autospec=True, side_effect=Session.prepare) as opened:
            with self.assertRaisesRegex(SiteError, "共创网站打不开.*ERR_BLOCKED_BY_CLIENT"):
                self.read()
        self.assertEqual(1, opened.call_count)

    def test_http_setting_keeps_the_rest_of_the_profile(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.session, "profile_dir", Path(folder)):
            path = Path(folder) / "Default" / "Preferences"
            for before in ('{"keep": {"a": 1}}', "broken", None):
                path.unlink(missing_ok=True)
                path.parent.mkdir(exist_ok=True)
                if before:
                    path.write_text(before, encoding="utf-8")
                self.session._allow_http()
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertIs(False, saved.pop("https_only_mode_enabled"))
                self.assertEqual({"keep": {"a": 1}} if before and "keep" in before else {}, saved)

    def test_cancel_while_waiting(self):
        self.session.close()
        self.site.signed_in = False
        with self.assertRaisesRegex(SiteError, "已取消"):
            self.read(stopped=lambda: True)

    def test_refuses_orders_of_other_days(self):
        self.site.ignore_dates = True
        with self.assertRaisesRegex(SiteError, "没有按选的日期"):
            self.read()

    def test_changed_page_and_empty_day_are_explained(self):
        with self.assertRaisesRegex(SiteError, "没有待发货订单"):
            self.read("2026-12-01", "2026-12-01")
        self.site.dates = "<input id=start_date value=2027-01-01>"
        with self.assertRaisesRegex(SiteError, "找不到日期"):
            self.read()

    def test_crashed_page_is_reported_and_opened_again(self):
        self.read()

        def say(text):
            if "待发货" in text:
                try:
                    self.session._page.goto("chrome://crash", timeout=3000)
                except Exception:
                    pass  # the crash itself

        with self.assertRaises(SiteError):
            self.read(say=say)
        self.assertEqual(5, len(self.read()))

    def test_closed_window_can_be_opened_again(self):
        self.read()
        self.session._page.close()
        self.assertEqual(5, len(self.read()))


if __name__ == "__main__":
    unittest.main()
