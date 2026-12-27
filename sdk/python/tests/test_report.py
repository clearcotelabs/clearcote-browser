"""`clearcote report`: what one visit records, and what never reaches the file (mirrors sdk/node/test/report.test.ts)."""
import json

from clearcote import _commands, _report


class FakeRequest:
    def __init__(self, frame, nav):
        self.frame, self._nav = frame, nav

    def is_navigation_request(self):
        return self._nav


class FakeResponse:
    def __init__(self, url, status, frame, nav=True):
        self.url, self.status, self.request = url, status, FakeRequest(frame, nav)


class FakeLocator:
    def inner_text(self, timeout=None):
        return "  Access   denied\n\nReference #18.abc  "


class FakePage:
    """A page that shows a check for the first two samples and then the real page."""

    def __init__(self, states, responses=()):
        self.main_frame = object()
        self._states, self._i, self._responses, self._handlers = states, 0, responses, []
        self.calls = []

    def on(self, name, fn):
        self._handlers.append(fn)

    def goto(self, url, **kw):
        self.calls.append(("goto", url))
        for r in self._responses:
            for h in self._handlers:
                h(FakeResponse(r[0], r[1], self.main_frame if r[2] else object(), nav=r[2]))

    def _state(self):
        return self._states[min(self._i, len(self._states) - 1)]

    def title(self):
        return self._state()["title"]

    @property
    def url(self):
        return self._state()["url"]

    def content(self):
        return self._state()["html"]

    @property
    def frames(self):
        return [type("F", (), {"url": u})() for u in self._state().get("frames", [])]

    def locator(self, sel):
        return FakeLocator()

    def screenshot(self, **kw):
        return b"\xff\xd8jpeg"

    def evaluate(self, *a, **k):
        raise AssertionError("the report must not run a script in the page's own world")

    def wait_for_function(self, *a, **k):
        raise AssertionError("the report must not run a script in the page's own world")


CHECK = '<html><script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=1"></script></html>'
REAL = '<html><body>shop</body></html>'


def clock():
    t = {"now": 0.0}
    return t, (lambda: t["now"])


def run_visit(page, monkeypatch, wait=3.0):
    t, now = clock()
    monkeypatch.setattr("clearcote._challenge.isolated_evaluate", lambda p, fn, arg=None: {"webdriver": False})

    def sleep(s):
        t["now"] += s
        page._i += 1

    return _report.visit(page, "https://user:pw@shop.test/p?id=7&token=SECRET#x", wait_sec=wait, sleep=sleep, now=now)


def test_strip_url_drops_credentials_query_and_fragment():
    assert _report.strip_url("https://u:p@a.test/x/y?token=1#f") == "https://a.test/x/y"
    assert _report.safe_target("https://u:p@a.test/x?q=1") == "https://a.test/x?q=1"
    assert _report.safe_target("https://u:p@ss@a.test/x?q=1") == "https://a.test/x?q=1"
    assert _report.safe_target("https://a.test?mail=me@b.test") == "https://a.test?mail=me@b.test"


def test_the_login_of_an_address_stays_out_of_an_error_message(monkeypatch):
    page = FakePage([{"title": "", "url": "about:blank", "html": ""}])

    def goto(url, **kw):
        raise RuntimeError("Page.goto: net::ERR_FAILED at https://user:pw@shop.test/p")

    page.goto = goto
    part, _shot = run_visit(page, monkeypatch, wait=1.0)
    assert part["error"] == "Page.goto: net::ERR_FAILED at https://shop.test/p"


def test_checks_are_named_by_where_they_load_from():
    assert _report.checks_in(["https://www.google.com/recaptcha/api2/anchor?k=1"]) == ["google.com/recaptcha"]
    assert _report.checks_in(["https://x.test/a", "<script src='https://js.hcaptcha.com/1/api.js'>"]) == ["hcaptcha.com"]
    assert _report.checks_in(["https://example.com/"]) == []
    assert _report.full_page_check(CHECK) and not _report.full_page_check(REAL)


def test_a_visit_records_the_documents_the_timeline_and_the_end_state(monkeypatch):
    page = FakePage(
        [{"title": "Just a moment...", "url": "https://shop.test/p?id=7", "html": CHECK,
          "frames": ["https://challenges.cloudflare.com/cdn-cgi/x"]},
         {"title": "Just a moment...", "url": "https://shop.test/p?id=7", "html": CHECK},
         {"title": "Shop", "url": "https://shop.test/p?id=7&s=abc", "html": REAL}],
        responses=[("https://shop.test/p?id=7&token=SECRET", 403, True), ("https://shop.test/p?id=7", 200, True),
                   ("https://shop.test/app.js?v=2", 200, False)])
    part, shot = run_visit(page, monkeypatch)
    assert part["ok"] is True
    assert part["documents"] == [{"status": 403, "url": "https://shop.test/p"}, {"status": 200, "url": "https://shop.test/p"}]
    assert [s["title"] for s in part["timeline"]] == ["Just a moment...", "Shop"]   # unchanged samples collapse
    assert part["timeline"][0]["fullPageCheck"] is True and part["fullPageCheckAtEnd"] is False
    assert part["checksSeen"] == ["challenges.cloudflare.com"] and part["finalUrl"] == "https://shop.test/p"
    assert part["text"] == "Access denied Reference #18.abc" and part["browser"] == {"webdriver": False}
    assert shot["type"] == "image/jpeg" and shot["base64"]
    assert "SECRET" not in json.dumps(part) and "pw@" not in json.dumps(part)


def test_a_failed_navigation_is_recorded_and_the_page_is_still_described(monkeypatch):
    page = FakePage([{"title": "", "url": "about:blank", "html": ""}])

    def boom(url, **kw):
        raise RuntimeError("net::ERR_PROXY_CONNECTION_FAILED at https://shop.test\nCall log: ...")

    page.goto = boom
    part, _shot = run_visit(page, monkeypatch, wait=1.0)
    assert part["ok"] is False and part["error"].startswith("net::ERR_PROXY_CONNECTION_FAILED")
    assert part["timeline"] and part["checksSeen"] == []


def test_run_report_passes_the_options_and_writes_no_proxy_credentials(monkeypatch):
    seen = {}
    page = FakePage([{"title": "Shop", "url": "https://shop.test/", "html": REAL}])
    monkeypatch.setattr("clearcote._challenge.isolated_evaluate", lambda p, fn, arg=None: {})
    monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None, raising=False)

    class Browser:
        def new_page(self):
            return page

        def close(self):
            seen["closed"] = True

    def launch(**kw):
        seen["kw"] = kw
        return Browser()

    proxy = {"server": "http://gw.test:8080", "username": "USER", "password": "PASSWORD"}
    r = _report.run_report("https://shop.test/", launch, lambda: {"sdk": {"version": "x"}}, headless=False, proxy=proxy,
                           proxy_label="http://gw.test:8080", fingerprint="user-1", platform="windows", wait_sec=0,
                           note="my script clicks Login next")
    assert seen["kw"] == {"headless": False, "quiet": True, "cloud": False, "proxy": proxy, "fingerprint": "user-1",
                          "platform": "windows"} and seen["closed"]
    assert r["schema"] == 1 and r["options"]["proxy"] == "http://gw.test:8080" and r["note"].startswith("my script")
    text = json.dumps(r)
    assert "PASSWORD" not in text and "USER" not in text


def test_a_browser_that_does_not_start_still_gives_a_report():
    def launch(**kw):
        raise RuntimeError("no binary installed")

    r = _report.run_report("https://shop.test/", launch, lambda: {"sdk": {}}, wait_sec=0)
    assert r["visit"] == {"ok": False, "error": "the browser did not start: no binary installed"} and "screenshot" not in r
    assert any("FAILED" in line for line in _report.report_lines(r, "x.json"))


def test_the_command_is_documented_and_refuses_a_bare_host():
    assert "clearcote report <url>" in _commands.usage() and "REPORT FLAGS" in _commands.usage()
    assert "--no-screenshot" in _commands.command_usage("report")
    assert _commands.main(["report", "shop.test"]) == 2


def test_the_summary_lines_match_the_node_sdk():
    r = _report.build_report("https://shop.test/p", {"headless": True}, {}, {
        "ok": True, "seconds": 22, "documents": [{"status": 403, "url": "a"}, {"status": 200, "url": "a"}], "title": "Shop",
        "fullPageCheckAtEnd": False, "checksSeen": ["google.com/recaptcha"],
        "timeline": [{"t": 0.3}, {"t": 5}]}, None)
    assert _report.report_lines(r, "C:/x.json")[:8] == [
        "Page            https://shop.test/p",
        "Document        403 -> 200",
        "Title at end    Shop",
        "Watched         22.0 s, the page changed 1 time(s) after loading",
        "Full-page check not showing at the end",
        "Checks seen     google.com/recaptcha",
        "Picture         not included",
        "Written to      C:/x.json",
    ]


def test_errors_lose_query_strings_and_paths_lose_the_home_directory():
    e = RuntimeError("Page.goto: net::ERR_FAILED at https://u:p@shop.test/login?session=SECRET&x=1\nCall log:")
    assert _report.clean_error(e) == "Page.goto: net::ERR_FAILED at https://shop.test/login"
    info = {"binary": {"path": "C:\\Users\\Jane Doe\\AppData\\clearcote\\chrome.exe", "cached": [{"path": "c:/users/jane doe/x"}]},
            "n": 3}
    out = _report.scrub_home(info, home="C:\\Users\\Jane Doe")
    assert out == {"binary": {"path": "~\\AppData\\clearcote\\chrome.exe", "cached": [{"path": "~/x"}]}, "n": 3}
    assert _report.scrub_home({"p": "/home/jane/.cache/x", "q": "/HOME/JANE"}, home="/home/jane") == {"p": "~/.cache/x", "q": "/HOME/JANE"}
    assert _report.scrub_home({"p": "/x"}, home="/") == {"p": "/x"}


def test_a_line_the_console_cannot_show_is_printed_with_placeholders(monkeypatch):
    import io

    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict"))
    _commands._out("Title at end    \u767b\u5f55 ok")
    import sys
    sys.stdout.flush()
    assert raw.getvalue().decode("cp1252").strip() == "Title at end    ?? ok"


def test_an_output_directory_that_does_not_exist_is_refused_before_the_visit(tmp_path, monkeypatch):
    def launch(**kw):
        raise AssertionError("the browser must not start")

    monkeypatch.setattr("clearcote.launch", launch)
    assert _commands.main(["report", "https://shop.test/", "-o", str(tmp_path / "missing" / "x.json")]) == 2
