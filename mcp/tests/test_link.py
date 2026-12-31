"""The local link the browser extension hands a login over (clearcote_mcp/_link.py), over real sockets, and what the
server does with a login. No browser: a stand-in records what it is given."""
import asyncio
import http.client
import json
import os
import socket
import time

import pytest

from clearcote_mcp import _agent as A
from clearcote_mcp import _link as L
from clearcote_mcp import server as S

ORIGIN = "chrome-extension://" + "a" * 32
OTHER = "chrome-extension://" + "b" * 32
CLIENT = "0f" * 16
LOGIN = {"site": "example.com", "storage": [{"origin": "https://app.example.com", "items": {"t": "1"}}],
         "cookies": [{"name": "sid", "value": "v", "domain": "example.com", "path": "/", "hostOnly": True,
                      "secure": True, "httpOnly": True, "sameSite": "lax", "expirationDate": 4102444800.5}]}


@pytest.fixture(autouse=True)
def pairings(tmp_path, monkeypatch):
    path = tmp_path / "home" / "pairings.json"
    monkeypatch.setenv("CLEARCOTE_MCP_EXTENSION_FILE", str(path))
    return path


@pytest.fixture
def link():
    got = {}
    made = L.Link(lambda: {"label": "x", "cloud": False, "logins": list(got)},
                  lambda login: got.update({login["site"]: login}) or {"ok": True}, lambda site: got.pop(site, {}) and {},
                  lambda visible: got.update(visible=visible) or {"visible": visible})
    made.got = got
    yield made
    made.close()


def post(link, path, body, origin=ORIGIN, host=None, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", link.port, timeout=5)
    headers = {"Host": host or f"127.0.0.1:{link.port}"}
    if origin:
        headers["Origin"] = origin
    c.request("POST", path, raw if raw is not None else json.dumps(body), headers)
    r = c.getresponse()
    out = r.status, json.loads(r.read())
    assert r.getheader("Access-Control-Allow-Origin") is None
    c.close()
    return out


def pair(link, origin=ORIGIN):
    code = L.code_key(link.start_pairing())
    status, start = post(link, "/v1/pair/start", {"client": CLIENT}, origin)
    assert status == 200 and start["proof"] == L.sign(code, "server", CLIENT, start["nonce"], str(link.port))
    status, done = post(link, "/v1/pair/finish", {"client": CLIENT, "nonce": start["nonce"],
                                                "proof": L.sign(code, "client", CLIENT, start["nonce"])}, origin)
    assert status == 200
    return done["id"], bytes.fromhex(L.sign(code, "key", CLIENT, start["nonce"]))


def signed(link, pairing, path, data, sign_path=None):
    ident, key = pairing
    status, opened = post(link, "/v1/open", {"id": ident, "client": CLIENT})
    assert status == 200
    assert opened["proof"] == L.sign(key, "server", CLIENT, opened["nonce"], str(link.port), opened["info"])
    payload = json.dumps(data)
    return {"id": ident, "nonce": opened["nonce"], "payload": payload,
            "proof": L.sign(key, "client", opened["nonce"], sign_path or path, payload)}


def test_a_login_arrives_and_leaves(link):
    p = pair(link)
    assert post(link, "/v1/share", signed(link, p, "/v1/share", LOGIN))[0] == 200
    got = link.got["example.com"]
    assert got["cookies"] == [{"name": "sid", "value": "v", "domain": "example.com", "path": "/", "secure": True,
                               "httpOnly": True, "sameSite": "Lax", "expires": 4102444800.5}]
    assert got["storage"] == {"https://app.example.com": {"t": "1"}}
    assert post(link, "/v1/remove", signed(link, p, "/v1/remove", {"site": "example.com"}))[0] == 200
    assert link.got == {}


def test_only_the_extension_on_this_address_gets_an_answer(link):
    p = pair(link)
    body = signed(link, p, "/v1/share", LOGIN)
    for origin in (None, "null", "https://example.com", "chrome-extension://" + "a" * 31, "moz-extension://" + "a" * 32):
        assert post(link, "/v1/share", body, origin)[0] == 403
    assert post(link, "/v1/share", body, host="evil.example:%d" % link.port)[0] == 403
    assert post(link, "/v1/share", body, OTHER)[0] == 401      # another extension, with everything else right
    assert link.got == {}
    assert post(link, "/v1/share", body)[0] == 200             # the refusals did not use it up


def test_a_request_works_once_and_only_as_it_was_signed(link):
    p = pair(link)
    body = signed(link, p, "/v1/share", LOGIN)
    assert post(link, "/v1/share", {**body, "payload": body["payload"].replace('"v"', '"w"')})[0] == 401
    assert post(link, "/v1/remove", body)[0] == 401
    assert post(link, "/v1/share", {**body, "proof": "é"})[0] == 401
    assert post(link, "/v1/share", body)[0] == 200
    assert post(link, "/v1/share", body)[0] == 401
    late = signed(link, p, "/v1/share", LOGIN)
    link._nonces = {n: (at - L.NONCE_SECONDS, why) for n, (at, why) in link._nonces.items()}
    assert post(link, "/v1/share", late)[0] == 401


def test_a_code_is_for_one_extension_and_ten_minutes(link):
    link.open()
    assert post(link, "/v1/pair/start", {"client": CLIENT})[0] == 404          # nobody asked for a code
    code = L.code_key(link.start_pairing())
    start = post(link, "/v1/pair/start", {"client": CLIENT})[1]
    finish = {"client": CLIENT, "nonce": start["nonce"], "proof": L.sign(code, "client", CLIENT, start["nonce"])}
    assert post(link, "/v1/pair/finish", {**finish, "proof": "0" * 64})[0] == 401
    assert post(link, "/v1/pair/finish", finish, OTHER)[0] == 401
    start = post(link, "/v1/pair/start", {"client": CLIENT})[1]
    finish = {"client": CLIENT, "nonce": start["nonce"], "proof": L.sign(code, "client", CLIENT, start["nonce"])}
    assert post(link, "/v1/pair/finish", finish)[0] == 200
    assert post(link, "/v1/pair/finish", finish)[0] == 404
    link.start_pairing()
    link._code = (link._code[0], time.monotonic() - 1)
    assert post(link, "/v1/pair/start", {"client": CLIENT})[0] == 404


def test_disconnect_forgets_the_pairing(link, pairings):
    p = pair(link)
    assert "sid" not in pairings.read_text() and len(L.load_pairings()) == 1
    if os.name == "posix":
        assert pairings.stat().st_mode & 0o077 == 0
    assert post(link, "/v1/disconnect", signed(link, p, "/v1/disconnect", {}))[0] == 200
    assert L.load_pairings() == []
    assert post(link, "/v1/open", {"id": p[0], "client": CLIENT})[0] == 401


@pytest.mark.parametrize("change", [
    {"site": "com"}, {"site": "10.0.0.1"}, {"site": "../x.y"}, {"site": None}, {"cookies": [], "storage": []},
    {"cookies": [{**LOGIN["cookies"][0], "domain": "badexample.com"}]},
    {"cookies": [{**LOGIN["cookies"][0], "domain": ".com"}]}, {"cookies": [{"name": "x"}]}, {"cookies": ["x"]},
    {"storage": [{"origin": "https://example.com.evil.net", "items": {"a": "b"}}]},
    {"storage": [{"origin": "https://example.com@evil.net", "items": {"a": "b"}}]},
    {"storage": [{"origin": "https://example.com", "items": {"a": 1}}]},
])
def test_a_login_is_of_one_site_and_complete(change):
    with pytest.raises(L.Refused):
        L.parse_login({**LOGIN, **change})


def test_bad_bodies_are_refused(link):
    link.open()
    assert post(link, "/v1/open", None, raw="{")[0] == 400
    assert post(link, "/v1/open", None, raw="[]")[0] == 400
    assert post(link, "/v1/nothing", {})[0] == 401
    s = socket.create_connection(("127.0.0.1", link.port), timeout=5)
    s.sendall(f"POST /v1/open HTTP/1.1\r\nHost: 127.0.0.1:{link.port}\r\nOrigin: {ORIGIN}\r\n"
              f"Content-Length: {L.MAX_BODY + 1}\r\n\r\n".encode())
    assert b" 413 " in s.recv(200)
    s.close()


def test_two_servers_take_two_ports(link):
    second = L.Link(dict, dict, dict, dict)
    try:
        assert link.open() != second.open()
        assert link._server.server_address[0] == "127.0.0.1"
    finally:
        second.close()


# ── the server ───────────────────────────────────────────────────────────────
class Browser:
    cloud = False

    def __init__(self):
        self.calls = []

    def is_healthy(self):
        return True

    async def add_login(self, login):
        self.calls.append(("add", login["site"]))
        return {"cookies": 1, "cookies_refused": 0}

    async def remove_login(self, login):
        self.calls.append(("remove", login["site"]))

    async def cookies(self, url=None):
        return {"status": "ok", "cookies": [{"name": "sid", "value": "SECRET", "domain": ".example.com", "path": "/"},
                                            {"name": "o", "value": "plain", "domain": "other.org", "path": "/"}]}

    async def close(self):
        pass


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("CLEARCOTE_MCP_PREWARM", "0")
    monkeypatch.setattr(S, "_lock", None)
    monkeypatch.setattr(S, "_browser", None)
    monkeypatch.setattr(S, "_visible", None)
    monkeypatch.setattr(S, "_client", None)
    monkeypatch.setattr(S, "_place", None)
    monkeypatch.setattr(S, "_closed", None)
    monkeypatch.setattr(S, "_news", None)
    for name in ("CLOUD", "API_KEY", "COUNTRY", "PROXY"):
        monkeypatch.delenv("CLEARCOTE_" + name, raising=False)
    monkeypatch.setattr(S, "_task", "")
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLEARCOTE_MCP_LABEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CLEARCOTE_HEADLESS", raising=False)
    S._logins.clear()
    yield S
    S._logins.clear()


def lifespan():
    return S.mcp.settings.lifespan(S.mcp)


def test_nothing_listens_until_the_extension_is_connected(server):
    async def go():
        async with lifespan():
            assert S._extension.port is None
            r = await S.connect_extension()
            assert r["status"] == "ok" and S._extension.port
            await asyncio.to_thread(pair, S._extension)
        assert S._extension.port is None
        async with lifespan():                      # the next run: connected, so it listens by itself
            assert S._extension.port
    asyncio.run(go())


def test_a_shared_login_reaches_the_browser_and_its_values_stay_hidden(server, monkeypatch):
    async def go():
        async with lifespan():
            await S.connect_extension()
            p = await asyncio.to_thread(pair, S._extension)
            b = Browser()
            monkeypatch.setattr(S, "_browser", b)
            body = await asyncio.to_thread(signed, S._extension, p, "/v1/share", LOGIN)
            status, out = await asyncio.to_thread(post, S._extension, "/v1/share", body)
            assert status == 200 and out["in_browser"] and b.calls == [("add", "example.com")]
            listed = await S.list_shared_logins()
            assert [x["site"] for x in listed["logins"]] == ["example.com"] and "'v'" not in str(listed)
            cookies = str(await S.get_cookies())
            assert "SECRET" not in cookies and "plain" in cookies
            body = await asyncio.to_thread(signed, S._extension, p, "/v1/remove", {"site": "example.com"})
            assert (await asyncio.to_thread(post, S._extension, "/v1/remove", body))[1]["logins"] == []
            assert b.calls[-1] == ("remove", "example.com") and "SECRET" in str(await S.get_cookies())
    asyncio.run(go())


def test_a_login_shared_early_goes_to_the_browser_when_it_starts(server, monkeypatch):
    started = []

    class Late(Browser):
        def __init__(self, *_a, **_kw):
            super().__init__()
            started.append(self)

        async def start(self):
            pass
    monkeypatch.setattr(S, "ClearcoteBrowser", Late)

    async def go():
        async with lifespan():
            assert (await S._take_login(L.parse_login(LOGIN)))["in_browser"] is False
            await S._b()
            assert started[0].calls == [("add", "example.com")]
        assert S._logins == {}
    asyncio.run(go())


def test_a_failed_removal_is_not_reported_as_done(server, monkeypatch):
    class Stuck(Browser):
        async def remove_login(self, login):
            raise RuntimeError("no")
    monkeypatch.setattr(S, "_browser", Stuck())

    async def go():
        S._logins["example.com"] = L.parse_login(LOGIN)
        with pytest.raises(RuntimeError):
            await S._drop_login("example.com")
        assert "example.com" in S._logins
    asyncio.run(go())


# ── show and hide ────────────────────────────────────────────────────────────
def test_the_extension_can_show_and_hide_the_window(link):
    p = pair(link)
    assert post(link, "/v1/window", signed(link, p, "/v1/window", {"visible": True})) == (200, {"visible": True})
    assert link.got == {"visible": True}
    for bad in ({}, {"visible": "yes"}, []):
        assert post(link, "/v1/window", signed(link, p, "/v1/window", bad))[0] == 400


def test_one_agent_is_removed_and_the_others_stay(link):
    p = pair(link)
    link._info = lambda: {"logins": [{"site": s} for s in link.got]}
    other = L.Link(lambda: {"logins": []}, dict, dict, dict)
    try:
        other.open()
        assert post(link, "/v1/share", signed(link, p, "/v1/share", LOGIN))[0] == 200
        assert post(link, "/v1/leave", signed(link, p, "/v1/leave", {}))[0] == 200 and link.got == {}
        assert post(link, "/v1/open", {"id": p[0], "client": CLIENT})[0] == 401     # at once
        time.sleep(1)
        assert link.port is None and post(other, "/v1/open", {"id": p[0], "client": CLIENT})[0] == 200
        pair(link)                                                                  # and back with a new code
        assert link.port
        link.leave()
        link.start_pairing()
        time.sleep(0.8)
        assert link.port
    finally:
        other.close()


@pytest.fixture
def windows(server, monkeypatch):
    made = []

    class Window(Browser):
        broken = False

        def __init__(self, persona, **_kw):
            super().__init__()
            self.headless, self.open = persona["headless"], False
            made.append(self)

        def is_healthy(self):
            return self.open

        async def start(self):
            assert not any(w.open for w in made)  # one at a time: one licence seat, one fixed port
            if Window.broken and not self.headless:
                raise RuntimeError("no display")
            self.open = True

        async def close(self):
            self.open = False

        async def snapshot(self):
            return "state"

        async def restore(self, state):
            self.calls.append(("restore", state))
            return 0

        async def to_front(self):
            self.calls.append("front")
    monkeypatch.setattr(S, "ClearcoteBrowser", Window)
    return made, Window


def test_show_moves_the_work_to_a_visible_browser(windows):
    made, _ = windows

    async def go():
        await S._b()
        assert made[0].headless and not S._link_info()["visible"]
        assert await S.show_browser() == {"status": "ok", "visible": True, "restarted": True, "tabs_not_reloaded": 0}
        assert not made[1].headless and made[1].calls == [("restore", "state"), "front"] and S._link_info()["visible"]
        assert (await S.show_browser())["restarted"] is False and len(made) == 2 and made[1].calls[-1] == "front"
        made[1].open = False                        # the user closed the window: the next one is visible too
        assert not S._link_info()["visible"]
        await S._b()
        assert not made[2].headless
        assert (await S.show_browser(False))["visible"] is False and made[3].headless
    asyncio.run(go())


def test_a_window_that_cannot_open_leaves_the_hidden_browser_working(windows):
    made, kind = windows
    kind.broken = True

    async def go():
        await S._b()
        r = await S.show_browser()
        assert r["status"] == "error" and "no display" in r["error"]
        assert (await S._b()).headless and made[-1].calls == [("restore", "state")] and not S._link_info()["visible"]
    asyncio.run(go())


def test_there_is_no_window_in_cloud_mode(windows, monkeypatch):
    monkeypatch.setenv("CLEARCOTE_CLOUD", "1")
    r = asyncio.run(S.show_browser())
    assert r["status"] == "error" and "cloud" in r["error"] and windows[0] == []


# ── this computer or the cloud ───────────────────────────────────────────────
IN_CLOUD = {**LOGIN, "cloud": True}


def test_the_extension_can_ask_for_the_cloud(link):
    p = pair(link)
    link._place = lambda cloud, country: {"cloud": cloud, "country": country}
    for data in ({"cloud": True, "country": "nl"}, {"cloud": False, "country": None}):
        assert post(link, "/v1/place", signed(link, p, "/v1/place", data)) == (200, data)
    for bad in ({}, [], {"cloud": "yes"}, {"cloud": True, "country": "NL"}, {"cloud": True, "country": "nl\n"}, {"cloud": True, "country": 5}):
        assert post(link, "/v1/place", signed(link, p, "/v1/place", bad))[0] == 400


@pytest.fixture
def places(server, monkeypatch):
    made = []

    class Place(Browser):
        broken = None

        def __init__(self, persona, cloud=False, **_kw):
            super().__init__()
            self.persona, self.cloud, self.open = persona, cloud, False
            made.append(self)

        def is_healthy(self):
            return self.open

        async def start(self):
            if Place.broken:
                raise Place.broken
            self.open = True

        async def close(self):
            self.open = False
    monkeypatch.setattr(S, "ClearcoteBrowser", Place)
    monkeypatch.setenv("CLEARCOTE_API_KEY", "cc_live_x")
    return made, Place


def test_a_move_to_the_cloud_and_back_takes_no_login_along(places):
    made, _ = places

    async def go():
        await S._b()
        await S._take_login(L.parse_login(LOGIN))
        assert await S._set_place(True, "nl") == {"ok": True, "cloud": True, "moved": True}
        home, cloud = made
        assert not home.open and cloud.cloud and cloud.calls == [] and S._logins == {}
        assert cloud.persona["country"] == "nl" and cloud.persona["proxy_session"].startswith("mcp-")
        assert S._link_info()["cloud"] and S._link_info()["country"] == "nl" and "cloud" in S._news
        assert (await S._set_place(True, "nl"))["moved"] is False and len(made) == 2
        await S._take_login(L.parse_login(IN_CLOUD))
        cloud.open = False                           # the session ended: the next one has the same address and the login
        await S._b()
        assert made[2].persona == cloud.persona and made[2].calls == [("add", "example.com")]
        await S._set_place(False, None)
        assert not made[2].open and not made[3].cloud and made[3].calls == [] and S._logins == {}
    asyncio.run(go())


def test_a_login_only_goes_where_its_user_agreed_to(places):
    async def go():
        with pytest.raises(L.Refused, match="has moved"):
            await S._take_login(L.parse_login(IN_CLOUD))
        await S._set_place(True, "nl")
        with pytest.raises(L.Refused, match="has moved"):
            await S._take_login(L.parse_login(LOGIN))
        for site in ("google.com", "google.co.uk", "github.com"):
            login = L.parse_login({"site": site, "cloud": True, "storage": [],
                                   "cookies": [{"name": "a", "value": "b", "domain": site, "path": "/"}]})
            with pytest.raises(L.Refused, match="cannot go to the cloud"):
                await S._take_login(login)
        assert S._logins == {}
    asyncio.run(go())


def test_a_move_that_fails_changes_nothing(places):
    made, kind = places

    async def go():
        await S._b()
        await S._take_login(L.parse_login(LOGIN))
        for broken in (RuntimeError("no credit"), asyncio.CancelledError()):
            kind.broken = broken
            with pytest.raises(L.Refused if isinstance(broken, Exception) else asyncio.CancelledError):
                await S._set_place(True, "nl")
            assert made[0].open and S._browser is made[0] and not S._cloud_mode() and "example.com" in S._logins and S._starting is None
    asyncio.run(go())


def test_the_cloud_needs_a_key_and_a_country(places, monkeypatch):
    async def go():
        with pytest.raises(L.Refused, match="country"):
            await S._set_place(True, None)
        monkeypatch.setenv("CLEARCOTE_CLOUD", "1")   # switched on in the settings, without a country
        with pytest.raises(L.Refused, match="country"):
            await S._take_login(L.parse_login(IN_CLOUD))
        monkeypatch.setenv("CLEARCOTE_COUNTRY", "DE")
        await S._take_login(L.parse_login(IN_CLOUD))
        assert S._cloud_persona_from_env()["country"] == "de"
        monkeypatch.setenv("CLEARCOTE_PROXY", "http://h:1")   # their own address: no country of ours
        assert "country" not in S._cloud_persona_from_env()
        monkeypatch.delenv("CLEARCOTE_API_KEY")
        with pytest.raises(L.Refused, match="API key"):
            await S._set_place(True, "nl")
        assert places[0] == []
    asyncio.run(go())


# ── which agent is it ────────────────────────────────────────────────────────
def test_a_claude_code_chat_goes_by_its_title(server, tmp_path, monkeypatch):
    chat = "0f8fad5b-d9cb-469f-a165-70867728950e"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", chat)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.chdir(tmp_path)
    here = A.folder()
    assert S._link_info()["label"] == here and S._link_info()["app"] == "Claude Code"  # a new chat has no title yet
    file = tmp_path / "projects" / "C--x" / (chat + ".jsonl")
    file.parent.mkdir(parents=True)
    rows = [{"type": "ai-title", "aiTitle": "Made up"}, {"type": "user", "text": '"x-title"'}]
    file.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows) + "{broken -title\"", encoding="utf-8")
    assert S._link_info()["label"] == "Made up"
    with open(file, "a", encoding="utf-8") as fh:       # the user renames the chat: that wins, at once
        fh.write("\n" + json.dumps({"type": "custom-title", "customTitle": "Prijzen\nvergelijken"}) + "\n")
    assert S._link_info()["label"] == "Prijzen vergelijken"
    monkeypatch.setenv("CLEARCOTE_MCP_LABEL", "Mine")
    assert S._link_info()["label"] == "Mine"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "../../secret")
    assert A.chat_title() == ""


def test_other_agents_go_by_task_then_folder_then_app(server, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_client", {"name": "codex-mcp-client", "title": "Codex"})
    monkeypatch.setattr(A.os.path, "expanduser", lambda _p: str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert S._link_info()["label"] == S._link_info()["app"] == "Codex"         # started in the home folder: no name in it
    (tmp_path / "shop").mkdir()
    monkeypatch.chdir(tmp_path / "shop")
    assert S._link_info()["label"] == "shop"
    assert asyncio.run(S.name_task("Compare\u202e flight\n prices " + "x" * 90))["shown_as"].startswith("Compare flight prices xx")
    assert len(S._link_info()["label"]) == 60 and S._link_info()["used_at"]


@pytest.mark.parametrize("client, shown", [({"name": "claude-code"}, "Claude Code"), ({"name": "Visual Studio Code"}, "VS Code"),
                                           ({"name": "new-agent", "title": "New Agent"}, "New Agent"), ({}, ""), (None, "")])
def test_the_app_is_named_as_its_user_knows_it(client, shown, monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    assert A.app_name(client) == shown


@pytest.mark.asyncio
async def test_the_app_is_known_and_answered_before_the_browser_is_up(tmp_path):
    """Over stdio, as an app starts it. Codex gives a server 10 s, so a slow browser must not hold up the answer: here
    the browser "starts" for 30 s."""
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import Implementation
    code = ("import asyncio, sys\nfrom clearcote_mcp import server as S\n"
            "class Slow:\n def __init__(self, *a, **k): pass\n async def start(self): await asyncio.sleep(30)\n"
            " async def close(self): pass\n"
            "S.ClearcoteBrowser = Slow\nS.main()")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLEARCOTE_", "CLAUDE"))}
    env["CLEARCOTE_MCP_EXTENSION_FILE"] = str(tmp_path / "p.json")
    begun = time.monotonic()
    async with stdio_client(StdioServerParameters(command=sys.executable, args=["-c", code], env=env)) as (r, w), \
            ClientSession(r, w, client_info=Implementation(name="codex-mcp-client", version="1")) as c:
        await c.initialize()
        names = [t.name for t in (await c.list_tools()).tools]
        assert "show_browser" in names and time.monotonic() - begun < 9
        shown = json.loads((await c.call_tool("connect_extension", {})).content[0].text)
        assert "name_task" in shown["also"]
        port = next(p for p in L.PORTS if _paired_on(p, shown["code"]))
        info = await asyncio.to_thread(_info_of, port, shown["code"])
        assert info["app"] == "Codex"


class _At:
    def __init__(self, port):
        self.port = port


def _paired_on(port, code):
    try:
        status, start = post(_At(port), "/v1/pair/start", {"client": CLIENT})
    except OSError:
        return False
    return status == 200 and start["proof"] == L.sign(L.code_key(code), "server", CLIENT, start["nonce"], str(port))


def _info_of(port, code):
    link = _At(port)
    link.start_pairing = lambda: code
    ident, _key = pair(link)
    return json.loads(post(link, "/v1/open", {"id": ident, "client": CLIENT})[1]["info"])
