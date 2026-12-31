"""Human-like mouse and typing: on in every local browser the server starts, whatever started it, and off with
CLEARCOTE_HUMANIZE=0. A plain Playwright click is one mousemove; a plain fill presses no key."""
import asyncio
import json
import os
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from clearcote_mcp import server as S

real_browser = pytest.mark.skipif(os.environ.get("CLEARCOTE_MCP_BROWSER_TESTS") != "1",
                                  reason="drives a real Clearcote browser; set CLEARCOTE_MCP_BROWSER_TESTS=1")
HTML = """<!doctype html><title>t</title><body style="margin:0">
<label style="position:absolute;left:300px;top:200px">Name <input id="n"></label>
<textarea id="long" style="position:absolute;left:300px;top:320px"></textarea>
<button id="b" style="position:absolute;left:600px;top:450px" onclick="clicks++">Go</button>
<button id="pop" style="position:absolute;left:100px;top:450px" onclick="window.open('/popup')">Pop</button>
<script>var moves = 0, keys = 0, clicks = 0;
addEventListener('mousemove', () => moves++); addEventListener('keydown', () => keys++);</script>"""
TEXT = "tea for two"


@pytest.fixture
def state(monkeypatch):
    for name, value in {"_lock": None, "_browser": None, "_visible": None, "_closed": None, "_news": None,
                        "_place": None}.items():
        monkeypatch.setattr(S, name, value)
    for name in ("CLEARCOTE_HUMANIZE", "CLEARCOTE_CLOUD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLEARCOTE_HEADLESS", "1")
    monkeypatch.setenv("CLEARCOTE_ALLOW_PRIVATE_EGRESS", "1")
    S._logins.clear()
    yield
    S._logins.clear()


@pytest.fixture
def site():
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(HTML.encode())

        def log_message(self, *_a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://localhost:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("value,on", [(None, True), ("", True), ("1", True), ("0", False), ("false", False), ("Off", False)])
@pytest.mark.parametrize("cloud", [False, True])
def test_on_by_default_for_the_local_browser_only(state, monkeypatch, value, on, cloud):
    if value is not None:
        monkeypatch.setenv("CLEARCOTE_HUMANIZE", value)
    monkeypatch.setenv("CLEARCOTE_CLOUD", "1" if cloud else "0")
    made = {}

    class Browser:
        def __init__(self, persona, **options):
            made.update(options)

        async def start(self):
            pass
    monkeypatch.setattr(S, "ClearcoteBrowser", Browser)
    asyncio.run(S._launch())
    assert made["humanize"] is (on and not cloud)


def test_no_install_file_turns_geoip_off():
    """An installer hands its default to the server, and the SDK takes 0 or false as "off"."""
    root = pathlib.Path(__file__).parents[1]
    entry = json.loads((root / "server.json").read_text(encoding="utf-8"))
    for package in entry["packages"]:
        by_name = {v["name"]: v for v in package["environmentVariables"]}
        assert "default" not in by_name["CLEARCOTE_GEOIP"] and "default" not in by_name["CLEARCOTE_HUMANIZE"]
    bundle = json.loads((root / "mcpb" / "manifest.json").read_text(encoding="utf-8"))
    assert bundle["user_config"]["geoip"]["default"] == ""


async def acts_like_a_person(browser, field="#n"):
    """Click and fill with the server's own methods; what the page saw."""
    before = await browser.evaluate("[moves, keys, clicks]")
    await browser.click("#b")
    await browser.fill(field, TEXT)
    after = await browser.evaluate("[moves, keys, clicks, document.getElementById('n').value]")
    moves, keys, clicks = (a - b for a, b in zip(after["result"], before["result"]))
    assert clicks == 1 and after["result"][3] == TEXT
    return moves > 10 and keys >= len(TEXT)


@real_browser
def test_every_way_the_browser_starts(state, site):
    async def run():
        try:
            browser = await S._b()
            await browser.navigate(site)
            assert await acts_like_a_person(browser), "first start"
            await browser.press("Tab")
            await browser.new_tab(site)
            assert await acts_like_a_person(browser, "Name"), "new tab, field by its label"
            await browser.fill("#long", "word " * 100)
            assert (await browser.evaluate("document.getElementById('long').value.length"))["result"] == 500

            async with browser._ctx.expect_page() as opened:
                await browser.click("#pop")
            browser._page = await opened.value
            await browser._page.wait_for_load_state()
            assert await acts_like_a_person(browser), "popup"

            await S._take_login({"site": "example.com", "cookies": [], "storage": {}, "shared_at": 0})
            assert S._browser is browser and await acts_like_a_person(browser), "with a shared login"

            await browser.close()  # it ended: the next call starts another
            browser = await S._b()
            await browser.navigate(site)
            assert await acts_like_a_person(browser), "after a restart"
        finally:
            await S._browser.close()
    asyncio.run(run())


@real_browser
@pytest.mark.skipif(os.name != "nt" and not os.environ.get("DISPLAY"), reason="needs a screen")
def test_after_show_browser(state, site):
    async def run():
        try:
            await (await S._b()).navigate(site)
            for visible in (True, False):
                assert (await S._set_window(visible))["restarted"]
                assert await acts_like_a_person(S._browser), f"visible={visible}"
        finally:
            await S._browser.close()
    asyncio.run(run())


@real_browser
def test_off(state, site, monkeypatch):
    monkeypatch.setenv("CLEARCOTE_HUMANIZE", "0")

    async def run():
        browser = await S._b()
        try:
            await browser.navigate(site)
            assert not await acts_like_a_person(browser)
        finally:
            await browser.close()
    asyncio.run(run())
