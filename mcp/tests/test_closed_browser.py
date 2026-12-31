"""A browser that ends by itself (its window was closed, a crash): nothing of a login stays on disk, and the next call
goes on where it was."""
import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from clearcote_mcp import _facade
from clearcote_mcp import server as S

real_browser = pytest.mark.skipif(os.environ.get("CLEARCOTE_MCP_BROWSER_TESTS") != "1",
                                  reason="drives a real Clearcote browser; set CLEARCOTE_MCP_BROWSER_TESTS=1")


@pytest.fixture
def temp(tmp_path, monkeypatch):
    folder = tmp_path / "temp"
    folder.mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setattr(tempfile, "tempdir", None)
    yield folder
    tempfile.tempdir = None


@pytest.fixture
def state(monkeypatch):
    for name, value in {"_lock": None, "_browser": None, "_visible": None, "_closed": None, "_news": None}.items():
        monkeypatch.setattr(S, name, value)
    monkeypatch.setenv("CLEARCOTE_HEADLESS", "1")
    monkeypatch.setenv("CLEARCOTE_ALLOW_PRIVATE_EGRESS", "1")
    S._logins.clear()
    yield
    S._logins.clear()


@pytest.fixture
def site():
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            data = b"cookie: " + (self.headers.get("Cookie") or "none").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://localhost:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def profile(temp, name, marked=True):
    folder = temp / name
    (folder / "Default").mkdir(parents=True)
    (folder / "Default" / "Cookies").write_text("x")
    if marked:
        _facade._mark_profile(str(folder))
    return folder


def test_only_this_servers_own_leftovers_are_deleted(temp):
    left = profile(temp, "clearcote-serve-left")
    others = [profile(temp, "clearcote-serve-other", marked=False), profile(temp, "my-profile")]
    assert _facade.sweep_leftovers() == 1
    assert not left.exists() and all(f.exists() for f in others)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps a lock file: see the test on a real browser")
def test_a_profile_in_use_stays(temp):
    mine, elsewhere, dead = (profile(temp, "clearcote-serve-" + n) for n in ("mine", "elsewhere", "dead"))
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    host = _facade.socket.gethostname()
    for folder, lock in ((mine, f"{host}-{os.getpid()}"), (elsewhere, "another-host-1"), (dead, f"{host}-{ended.pid}")):
        os.symlink(lock, folder / "SingletonLock")
    assert _facade.sweep_leftovers() == 1
    assert mine.exists() and elsewhere.exists() and not dead.exists()


@pytest.mark.parametrize("headless, prewarm, starts", [("0", None, False), ("0", "1", True), ("1", None, True), ("1", "0", False)])
def test_a_chat_does_not_open_an_empty_window(state, temp, monkeypatch, headless, prewarm, starts):
    started = []

    async def b():
        started.append(1)
    monkeypatch.setattr(S, "_b", b)
    monkeypatch.setattr(S._link, "load_pairings", lambda: [])
    monkeypatch.setenv("CLEARCOTE_HEADLESS", headless)
    monkeypatch.delenv("CLEARCOTE_MCP_PREWARM", raising=False)
    if prewarm:
        monkeypatch.setenv("CLEARCOTE_MCP_PREWARM", prewarm)

    async def go():
        async with S.mcp.settings.lifespan(S.mcp):
            await asyncio.sleep(0.05)
    asyncio.run(go())
    assert bool(started) is starts


async def until(check, seconds=25):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "too late"
        await asyncio.sleep(0.1)


@real_browser
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["killed", "tabs closed"])
async def test_a_browser_that_ends_leaves_no_login_and_the_next_goes_on(state, temp, site, how):
    login = {"site": "localhost", "storage": {}, "shared_at": 1,
             "cookies": [{"name": "sid", "value": "mine", "domain": "localhost", "path": "/", "expires": time.time() + 9e5}]}
    try:
        await S._take_login(login)
        assert (await S.navigate(site + "/one"))["status"] == "ok"
        assert (await S.new_tab(site + "/two"))["status"] == "ok"
        first = S._browser
        folder = first._srv.user_data_dir
        assert os.path.dirname(folder) == str(temp)
        assert _facade.sweep_leftovers() == 0 and os.path.isdir(folder)  # in use
        if how == "killed":
            first._srv.process.kill()
        else:  # what a closing window does
            await asyncio.gather(*(p.close() for p in list(first._ctx.pages)))
            assert not first.is_healthy()
        if how == "killed":
            await until(lambda: S._browser is None)
            assert not os.path.exists(folder)      # at once, not at the next call
        page = await S.read_page(format="text")
        assert page["url"] == site + "/two" and "sid=mine" in page["text"] and "started again" in page["browser_restarted"]
        assert not os.path.exists(folder)
        tabs = await S.list_tabs()
        assert [t["url"] for t in tabs["tabs"]] == [site + "/one", site + "/two"] and "browser_restarted" not in tabs
    finally:
        if S._browser:
            await S._browser.close()


@real_browser
@pytest.mark.asyncio
async def test_the_current_tab_closed_by_hand_is_not_the_end(state, temp, site):
    try:
        await S.navigate(site + "/one")
        await S.new_tab(site + "/two")
        await S._browser._page.close()
        page = await S.current_page()
        assert page["url"] == site + "/one" and "browser_restarted" not in page
        assert (await S.close_tab(0))["status"] == "ok"  # the last tab, by the agent: an empty one takes its place
        assert (await S.current_page())["url"] == "about:blank" and S._browser.is_healthy()
    finally:
        await S._browser.close()
