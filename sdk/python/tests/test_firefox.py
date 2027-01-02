"""launch(browser="firefox"): what is refused, what is asked of the services, and what the browser is started with.

No real browser and no network: the download route, the archive and the fingerprint service are local stand-ins."""
import hashlib
import io
import json
import os
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import clearcote
from clearcote import _firefox as fx
from clearcote import async_api
from clearcote._license import LicenseError
from clearcote._persona import PersonaServiceError
from clearcote._promanifest import ProManifestError
from clearcote.geoip import GeoipError

from _manifest_signer import KEY_ID, sign_manifest

KEY = "cc_lic_test"
FILES = {"clearcote/clearcote.exe": b"exe", "clearcote/xul.dll": b"xul",
         "clearcote/application.ini": b"[App]\nName=Clearcote\nVersion=162.0\n"}
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


class Site:
    """The download route, the archive and the fingerprint service."""

    def __init__(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in FILES.items():
                z.writestr(name, data)
        self.archive, self.served = buf.getvalue(), None
        self.meta_over, self.signed_over, self.refusal = {}, {}, None
        self.persona_refusal, self.persona_over = None, {}
        self.asked, self.downloads, self.personas = [], 0, []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, status, body, kind="application/json"):
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/a.zip":
                    site.downloads += 1
                    return self.answer(200, site.served or site.archive, "application/zip")
                site.asked.append((self.path, self.headers.get("authorization")))
                self.answer(*(site.refusal or (200, site.meta())))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                site.personas.append((self.path, body))
                self.answer(*(site.persona_refusal or (200, {**site.persona(), **site.persona_over})))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def meta(self):
        binaries = {"clearcote.exe": sha(b"exe"), "xul.dll": sha(b"xul")}
        meta = {"product": "clearcote-firefox", "version": "162.0", "revision": "r1", "tag": "../../evil",
                "platform": "windows", "asset": "clearcote-firefox.zip", "archive": "zip", "binary": "clearcote.exe",
                "url": f"{self.url}/a.zip", "sha256": sha(self.archive), "exe_sha256": binaries["clearcote.exe"],
                "binaries": binaries, "size": len(self.archive), "source": "https://example.com/source"}
        signed = {"v": 1, "key": KEY_ID, "product": meta["product"], "version": "162.0", "revision": "r1",
                  "platform": "windows", "archive": {"sha256": meta["sha256"], "size": meta["size"]},
                  "binaries": binaries, **self.signed_over}
        return {**meta, "manifest": sign_manifest(signed), **self.meta_over}

    def persona(self):
        return {"config": {"navigator.userAgent": "Mozilla/5.0 (Windows NT 10.0; rv:162.0) Gecko/20100101 Firefox/162.0"},
                "viewport": {"width": 1920, "height": 955}, "prefs": {"network.cookie.cookieBehavior": 5},
                "pool": "2027-01", "exp": 0}


class Lease:
    lease_id, token, _proxy = "l1", "run-token", None

    def __init__(self):
        self.stops = 0

    def stop(self):
        self.stops += 1


@pytest.fixture
def site(monkeypatch, tmp_path, pro_test_key):
    s = Site()
    s.leases = []

    def acquire(**kw):
        s.lease_kw = kw
        s.leases.append(Lease())
        return s.leases[-1]

    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("CLEARCOTE_LICENSE_KEY", fx.BINARY_ENV, "CLEARCOTE_CLOUD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(fx.PERSONA_API_ENV, s.url)
    monkeypatch.setattr(fx.sys, "platform", "win32")
    monkeypatch.setattr(fx, "check_playwright", lambda: None)
    monkeypatch.setattr(fx, "host_gpu", lambda: "intel")
    monkeypatch.setattr(fx, "acquire_lease", acquire)
    monkeypatch.setattr(fx.dl, "_pro_meta_memo", {})
    s.base = {"license_key": KEY, "license_api_base": s.url, "cache_dir": str(tmp_path / "cache"), "quiet": True}
    s.home = tmp_path
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


def config_of(plan):
    env = plan.options["env"]
    return json.loads("".join(env[f"CLEARCOTE_CONFIG_{i}"] for i in range(1, 1 + sum(
        k.startswith("CLEARCOTE_CONFIG_") for k in env))))


# ── choosing the browser ────────────────────────────────────────────────────────────────────────────

def test_chrome_stays_the_default_and_never_reaches_the_firefox_code(monkeypatch):
    seen = []
    monkeypatch.setattr(fx, "launch", lambda kw: pytest.fail("Firefox was launched"))
    monkeypatch.setattr(clearcote, "_launch_on_throwaway_profile", lambda prefix, kw: seen.append(dict(kw)) or
                        type("C", (), {})())
    clearcote.launch(docker=False)
    clearcote.launch(docker=False, browser="chrome")
    clearcote.launch(docker=False, browser=None)
    assert seen == [{}, {}, {}]  # `browser` is not passed on to Playwright


def test_an_unknown_browser_is_refused():
    with pytest.raises(ValueError, match="'chrome' or 'firefox'"):
        clearcote.launch(browser="safari")


async def test_cloud_firefox_asks_for_it_and_ends_the_session_it_cannot_join(monkeypatch):
    from _fake_cloud import API_KEY, start_fake_cloud, stop_fake_cloud

    api = start_fake_cloud()
    api.connect_url = "ws://127.0.0.1:9/v1/connect/x"  # nobody there: the session must not be left running
    try:
        opts = dict(cloud=True, browser="firefox", api_key=API_KEY, api_url=api.url, timeout=3000, fingerprint="a", humanize=False,
                    accept_language="de-DE", widevine=False, proxy=None)
        with pytest.raises(Exception, match="(?i)connect|ECONNREFUSED"):
            await async_api.launch(**opts)
        create, stop = api.requests("POST")[0], api.requests("DELETE")
        assert create["body"] == {"browser": "firefox", "fingerprint": "a", "humanize": False, "locale": "de-DE"}
        assert len(stop) == 1
    finally:
        stop_fake_cloud(api)


def test_cloud_firefox_refuses_what_only_the_sdk_can_know():
    for bad, name in (({"show_cursor": True}, "show_cursor"), ({"humanize": {"preset": "careful"}}, "humanize"), ({"args": ["--x"]}, "args")):
        with pytest.raises(ValueError, match=name):
            clearcote.launch(cloud=True, browser="firefox", api_key="k", api_url="http://127.0.0.1:9", **bad)


async def test_cloud_profiles_are_for_chrome():
    with pytest.raises(ValueError, match="cloud"):
        clearcote.launch_persistent_context(cloud=True, browser="firefox")
    with pytest.raises(ValueError, match="cloud"):
        await async_api.launch_persistent_context(cloud=True, browser="firefox")


# ── refused options ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("option, value", [
    ("widevine", True), ("args", ["--x"]), ("brand", "Edge"), ("http_cache_dir", "x"), ("user_data_dir", "x"),
    ("platform", "macos"), ("fingerprint", "off"), ("humanize", {"speed": 2}), ("gpu_vendor", "apple"),
    ("gpu_string_spoof", False), ("not_an_option", 1), ("proxy_per_context", True), ("offline_key", "x"),
])
def test_an_option_firefox_cannot_honour_is_named_before_anything_is_asked(site, option, value):
    with pytest.raises(ValueError, match=option):
        fx.prepare({**site.base, option: value})
    assert not site.asked and not site.leases


def test_options_that_ask_for_nothing_are_accepted(site):
    fx.prepare({**site.base, "widevine": False, "args": None, "docker": False, "api_key": "k"})


@pytest.mark.parametrize("proxy, why", [("socks5://u:p@h:1", "log in"), ("ftp://h:1", "ftp"), ({"username": "u"}, "server")])
def test_a_proxy_firefox_cannot_use_is_refused(site, proxy, why):
    with pytest.raises(ValueError, match=why):
        fx.prepare({**site.base, "proxy": proxy})
    assert not site.leases


def test_other_systems_no_key_and_an_old_playwright(site, monkeypatch):
    with pytest.raises(LicenseError, match="Pro"):
        fx.prepare({**site.base, "license_key": None})
    monkeypatch.setenv("CLEARCOTE_LICENSE_KEY", KEY)
    with pytest.raises(LicenseError, match="Pro"):
        fx.prepare({**site.base, "license_key": None, "license_fallback": False})
    monkeypatch.setattr(fx.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="Windows"):
        fx.prepare(dict(site.base))


def test_playwright_versions():
    fn = fx.check_playwright
    fn("1.49.0"), fn("1.66.1"), fn("2.0")
    with pytest.raises(RuntimeError, match="1.49"):
        fn("1.48.2")


# ── the download ────────────────────────────────────────────────────────────────────────────────────

def test_it_downloads_once_and_reuses_the_install(site):
    plan = fx.prepare(dict(site.base))
    exe = plan.options["executable_path"]
    assert os.path.relpath(exe, site.base["cache_dir"]).split(os.sep)[0] == "firefox-162.0-r1"  # not the answer's tag
    assert site.asked == [("/api/v1/download/firefox?platform=windows", f"Bearer {KEY}")]
    assert site.lease_kw["engine_version"] == "firefox-162.0"
    fx.prepare(dict(site.base))
    assert len(site.asked) == 1 and site.downloads == 1


def test_a_changed_program_file_is_replaced(site):
    exe = fx.prepare(dict(site.base)).options["executable_path"]
    with open(os.path.join(os.path.dirname(exe), "xul.dll"), "wb") as f:
        f.write(b"bad")
    fx.prepare(dict(site.base))
    assert site.downloads == 2
    with open(os.path.join(os.path.dirname(exe), "xul.dll"), "rb") as f:
        assert f.read() == b"xul"


def test_an_installed_build_still_starts_when_the_site_is_down(site, monkeypatch):
    fx.prepare(dict(site.base))
    monkeypatch.setattr(fx.dl, "_pro_meta_ttl", lambda: 0)
    site.refusal = (503, {"error": "down"})
    fx.prepare(dict(site.base))
    site.refusal = (403, {"error": "Firefox is part of Clearcote Pro.", "code": "FIREFOX_NEEDS_PRO"})
    with pytest.raises(LicenseError) as e:  # a refusal is not an outage
        fx.prepare(dict(site.base))
    assert e.value.code == "FIREFOX_NEEDS_PRO"


@pytest.mark.parametrize("signed, meta, reason", [
    ({"product": "clearcote-pro"}, {}, "product"),
    ({}, {"binaries": {"clearcote.exe": sha(b"exe"), "xul.dll": "0" * 64}}, "binary"),
    ({}, {"binaries": {"clearcote.exe": sha(b"exe")}}, "binary"),
    ({}, {"sha256": "0" * 64}, "archive"),
    ({}, {"manifest": ""}, "missing"),
])
def test_an_answer_that_is_not_what_was_signed_downloads_nothing(site, signed, meta, reason):
    site.signed_over, site.meta_over = signed, meta
    with pytest.raises(ProManifestError) as e:
        fx.prepare(dict(site.base))
    assert e.value.reason == reason and not site.downloads and not site.leases


def test_another_archive_than_the_signed_one_is_refused(site):
    site.served = b"x" * len(site.archive)
    with pytest.raises(RuntimeError, match="SHA-256"):
        fx.prepare(dict(site.base))


# ── the fingerprint ─────────────────────────────────────────────────────────────────────────────────

def test_the_request_and_what_the_browser_is_started_with(site, monkeypatch):
    monkeypatch.setenv("CLEARCOTE_CONFIG_9", "stale")
    monkeypatch.setenv("CLEARCOTE_LICENSE_KEY", KEY)
    plan = fx.prepare({**site.base, "fingerprint": "me", "accept_language": "de-DE", "timezone": "Europe/Berlin",
                       "location": "52.5,13.4", "humanize": True, "timeout": 5000})
    assert site.personas == [("/v1/firefox/persona", {"token": "run-token", "seed": "me", "os": "windows",
                              "version": "162.0", "lang": "de-DE", "gpu": "intel"})]
    config = config_of(plan)
    assert config["locale:language"] == "de" and config["locale:region"] == "DE"
    assert config["timezone"] == "Europe/Berlin" and config["humanize"]
    assert config["showcursor"] is False  # the browser draws its marker unless told not to
    assert plan.page_options({})["geolocation"] == {"latitude": 52.5, "longitude": 13.4, "accuracy": 5000}
    assert not any(k.startswith("geolocation") for k in config)  # that setting skips the permission question
    assert "Firefox/162" in config["navigator.userAgent"] and not any(k.startswith("webrtc") for k in config)
    assert "CLEARCOTE_LICENSE_KEY" not in plan.options["env"] and "CLEARCOTE_CONFIG_9" not in plan.options["env"]
    assert plan.options["firefox_user_prefs"] == {"network.cookie.cookieBehavior": 5}
    assert plan.options["timeout"] == 5000 and plan.options["headless"] is True


@pytest.mark.parametrize("asked, humanize, marker", [
    ({}, True, False), ({"humanize": None, "show_cursor": None}, True, False),
    ({"humanize": False}, False, False), ({"show_cursor": True}, True, True),
])
def test_mouse_moves_like_a_person_and_shows_no_marker_by_default(site, asked, humanize, marker):
    config = config_of(fx.prepare({**site.base, "fingerprint": "me", **asked}))
    assert (config["humanize"], config["showcursor"]) == (humanize, marker)


def test_a_saved_fingerprint_keeps_its_set_of_values_and_a_random_one_is_not_saved(site):
    fx.prepare({**site.base, "fingerprint": "me"})
    site.persona_over = {"pool": "2027-06"}
    fx.prepare({**site.base, "fingerprint": "me"})
    fx.prepare({**site.base, "fingerprint": "other"})
    fx.prepare(dict(site.base)), fx.prepare(dict(site.base))
    asked = [b for _, b in site.personas]
    assert [b.get("pool") for b in asked] == [None, "2027-01", None, None, None]
    assert asked[3]["seed"] != asked[4]["seed"]
    assert len(os.listdir(site.home / ".clearcote" / "firefox-pools")) == 2


@pytest.mark.parametrize("refusal, over, why", [
    ((403, {"error": "licence revoked"}), {}, "licence revoked"),
    ((500, {"error": "x"}), {}, "HTTP 500"),
    ((404, b"<html>"), {}, "HTTP 404"),
    (None, {"config": {}}, "unusable"),
    (None, {"viewport": None}, "unusable"),
    (None, {"config": {"navigator.userAgent": "Firefox/161.0"}}, "unusable"),
])
def test_no_usable_fingerprint_means_no_launch_and_the_seat_is_given_back(site, refusal, over, why):
    site.persona_refusal, site.persona_over = refusal, over
    with pytest.raises(PersonaServiceError, match=why):
        fx.prepare(dict(site.base))
    assert site.leases[0].stops == 1


def test_seeds():
    assert fx.seed_for("abc") == "abc" and fx.seed_for(7) == "7"
    assert fx.seed_for("with space") == fx.seed_for("with space") == sha(b"with space")
    assert len(fx.seed_for("x" * 500)) == 64


def test_host_gpu():
    assert fx.host_gpu(["Microsoft Basic Display Adapter", "NVIDIA GeForce RTX 4070"]) == "nvidia"
    assert fx.host_gpu(["Microsoft Remote Display Adapter"]) == "none"


# ── the connection ──────────────────────────────────────────────────────────────────────────────────

GEO = {"ip": "203.0.113.7", "country": "FR", "timezone": "Europe/Paris", "accept_language": "fr-FR",
       "location": "48.85,2.35"}


def test_behind_a_proxy_its_region_is_used_and_webrtc_stays_behind_it(site, monkeypatch):
    monkeypatch.delenv("CLEARCOTE_GEOIP", raising=False)
    monkeypatch.setattr(clearcote, "resolve_geo_detailed", lambda *a, **k: (dict(GEO), None, 1))
    monkeypatch.setattr(clearcote, "warn_on_egress_drift", lambda *a, **k: None)
    plan = fx.prepare({**site.base, "proxy": "http://u:p%40@h:8080"})
    config = config_of(plan)
    assert (config["timezone"], config["locale:region"]) == ("Europe/Paris", "FR")
    assert not any(k.startswith("webrtc") for k in config)
    assert plan.options["firefox_user_prefs"]["media.peerconnection.ice.proxy_only"] is True
    assert plan.options["proxy"] == {"server": "http://h:8080", "username": "u", "password": "p@"}
    # the caller cannot switch that protection off by accident
    plan = fx.prepare({**site.base, "proxy": "http://h:1", "firefox_user_prefs": {
        "media.peerconnection.ice.proxy_only": False, "a": 1}})
    assert plan.options["firefox_user_prefs"]["media.peerconnection.ice.proxy_only"] is True
    assert plan.options["firefox_user_prefs"]["a"] == 1


def test_webrtc_ip_is_used_without_a_proxy_and_refused_with_one(site):
    assert config_of(fx.prepare({**site.base, "webrtc_ip": "203.0.113.9"}))["webrtc:ipv4"] == "203.0.113.9"
    assert config_of(fx.prepare({**site.base, "webrtc_ip": "2001:db8::1"}))["webrtc:ipv6"] == "2001:db8::1"
    with pytest.raises(ValueError, match="webrtc_ip"):
        fx.prepare({**site.base, "proxy": "http://h:1", "webrtc_ip": "203.0.113.9"})


def test_a_failed_lookup_stops_a_launch_with_a_proxy_only(site, monkeypatch):
    monkeypatch.delenv("CLEARCOTE_GEOIP", raising=False)
    monkeypatch.setattr(clearcote, "resolve_geo_detailed", lambda *a, **k: (None, "no answer", 1))
    clearcote._reset_direct_geo_cache()
    with pytest.raises(GeoipError):
        fx.prepare({**site.base, "proxy": "http://h:1"})
    assert not site.leases
    fx.prepare(dict(site.base))
    fx.prepare({**site.base, "proxy": "http://h:1", "geoip": False})


def test_languages_and_locations():
    assert fx.split_location("1,2,30") == {"latitude": 1, "longitude": 2, "accuracy": 30}
    assert fx.split_language("de-DE") == ("de", "DE", None)
    assert fx.split_language("de") == ("de", "DE", None)
    assert fx.split_language("fr-FR,fr;q=0.9") == ("fr", "FR", "fr-FR, fr")
    assert fx.split_language(None) == ("en", "US", None)
    for bad in ("xx", "zh-Hant-TW", "*"):
        with pytest.raises(ValueError):
            fx.split_language(bad)
    for bad in ("1", "91,0", "a,b", 5):
        with pytest.raises(ValueError):
            fx.split_location(bad)


def test_long_settings_are_cut_into_pieces(monkeypatch):
    monkeypatch.setattr(fx.sys, "platform", "win32")
    config = {"voices": ["Zoë " * 3000]}
    env = fx.config_env(config, {})
    assert max(map(len, env.values())) <= 2047
    assert json.loads("".join(env[f"CLEARCOTE_CONFIG_{i + 1}"] for i in range(len(env)))) == config


# ── pages ───────────────────────────────────────────────────────────────────────────────────────────

def test_page_size_and_proxy_of_pages():
    plan = fx.Plan({}, Lease(), {"width": 1920, "height": 955}, {"server": "http://h:1"})
    assert plan.page_options({})["viewport"] == {"width": 1920, "height": 955}
    assert plan.page_options({"viewport": {"width": 5, "height": 5}})["viewport"]["width"] == 5
    assert "viewport" not in plan.page_options({"no_viewport": True})
    assert "proxy" not in plan.page_options({"proxy": {"server": "http://h:1"}})
    with pytest.raises(ValueError, match="launch"):
        plan.page_options({"proxy": {"server": "http://other:1"}})


def test_a_visible_window_gets_a_smaller_page(site):
    assert fx.prepare({**site.base, "headless": False}).viewport == {"width": 1907, "height": 948}


class FakeBrowser:
    def __init__(self):
        self.calls, self.on_close = [], None

    def on(self, event, fn):
        assert event == "disconnected"
        self.on_close = fn


def test_launch_wires_pages_and_gives_the_seat_back(site, monkeypatch):
    browser = FakeBrowser()
    browser.new_page = browser.new_context = lambda **kw: browser.calls.append(kw)
    fake = type("P", (), {"firefox": type("F", (), {"launch": staticmethod(lambda **kw: browser)})})
    monkeypatch.setattr(clearcote, "_playwright", lambda: fake)
    got = clearcote.launch(browser="firefox", **site.base)
    got.new_page(), got.new_context(locale="x")
    assert all(c["viewport"] == {"width": 1920, "height": 955} for c in browser.calls)
    assert site.leases[0].stops == 0
    browser.on_close(browser)
    assert site.leases[0].stops == 1

    def fail(**kw):
        raise OSError("no")
    fake.firefox.launch = staticmethod(fail)
    with pytest.raises(OSError):
        clearcote.launch(browser="firefox", **site.base)
    assert site.leases[1].stops == 1


# ── saved profiles ──────────────────────────────────────────────────────────────────────────────────

def test_a_saved_profile_keeps_its_fingerprint(site, tmp_path, monkeypatch):
    folder = tmp_path / "mine"
    first = fx.prepare({**site.base, "permissions": ["geolocation"]}, folder)
    assert first.options["user_data_dir"] == str(folder) and first.options["permissions"] == ["geolocation"]
    assert first.options["viewport"] == {"width": 1920, "height": 955}
    kept = json.loads((folder / fx.PROFILE_FILE).read_text())
    assert kept["gpu"] == "intel" and kept["pool"]
    monkeypatch.setattr(fx, "host_gpu", lambda: "nvidia")  # moved to another computer
    asked = []
    real = fx.fetch_persona
    monkeypatch.setattr(fx, "fetch_persona", lambda *a: asked.append(a) or real(*a))
    fx.prepare(dict(site.base), folder)
    assert (asked[0][1], asked[0][4], asked[0][5]) == (kept["seed"], "intel", kept["pool"])
    assert json.loads((folder / fx.PROFILE_FILE).read_text()) == kept


def test_a_saved_profile_refuses_what_would_change_it(site, tmp_path):
    folder = tmp_path / "mine"
    fx.prepare({**site.base, "fingerprint": "a"}, folder)
    fx.prepare({**site.base, "fingerprint": "a"}, folder)
    leases = len(site.leases)
    for over, why in (({"fingerprint": "b"}, "another fingerprint"), ({"gpu_vendor": "amd"}, "cannot change"),
                      ({"user_agent": "x"}, "user_agent"), ({"locale": "de-DE"}, "accept_language")):
        with pytest.raises(ValueError, match=why):
            fx.prepare({**site.base, **over}, folder)
    (folder / fx.PROFILE_FILE).write_text("{")
    with pytest.raises(RuntimeError, match="damaged"):
        fx.prepare(dict(site.base), folder)
    chrome = tmp_path / "chrome"
    (chrome / "Default").mkdir(parents=True)
    with pytest.raises(ValueError, match="Chrome profile"):
        fx.prepare(dict(site.base), chrome)
    assert len(site.leases) == leases  # refused before a seat is taken


def test_a_failed_first_start_leaves_no_fingerprint_behind(site, tmp_path, monkeypatch):
    def refuse(*a):
        raise fx.PersonaServiceError("no")
    monkeypatch.setattr(fx, "fetch_persona", refuse)
    with pytest.raises(fx.PersonaServiceError):
        fx.prepare(dict(site.base), tmp_path / "mine")
    assert not (tmp_path / "mine" / fx.PROFILE_FILE).exists() and site.leases[0].stops == 1


def test_launch_persistent_context_gives_the_seat_back(site, tmp_path, monkeypatch):
    class Context:
        def on(self, event, fn):
            assert event == "close"
            self.closed = fn
    context = Context()
    fake = type("P", (), {"firefox": type("F", (), {"launch_persistent_context": staticmethod(lambda **kw: context)})})
    monkeypatch.setattr(clearcote, "_playwright", lambda: fake)
    assert clearcote.launch_persistent_context(tmp_path / "p", browser="firefox", **site.base) is context
    assert site.leases[0].stops == 0
    context.closed(context)
    assert site.leases[0].stops == 1
