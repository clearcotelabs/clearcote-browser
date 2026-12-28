"""launch() keeps one profile and new_context() returns that context: a proxy given there must not
be dropped, or the site sees this machine's own IP."""
import pytest

import clearcote


class Context:
    pages = []


def launched(monkeypatch, **kw):
    context = Context()
    monkeypatch.setattr(clearcote, "_launch_on_throwaway_profile", lambda prefix, kwargs: context)
    return context, clearcote.launch(cloud=False, docker=False, **kw)


@pytest.mark.parametrize("launch_kw", [{}, {"proxy": {"server": "http://other.test:8080"}}])
def test_another_proxy_is_refused(monkeypatch, launch_kw):
    _, browser = launched(monkeypatch, **launch_kw)
    with pytest.raises(ValueError, match=r"launch\(proxy=") as e:
        browser.new_context(proxy={"server": "http://user:hunter2@p.test:8080"})
    assert "hunter2" not in str(e.value)


def test_another_login_is_another_exit(monkeypatch):
    _, browser = launched(monkeypatch, proxy={"server": "http://p.test:8080", "username": "session-1", "password": "x"})
    with pytest.raises(ValueError):
        browser.new_context(proxy={"server": "http://p.test:8080", "username": "session-2", "password": "x"})


@pytest.mark.parametrize("same", [
    {"server": "http://p.test:8080", "username": "u", "password": "a@b"},
    {"server": "P.test:8080", "username": "u", "password": "a@b"},
    {"server": "http://u:a%40b@p.test:8080"},
])
def test_the_launch_proxy_again_is_fine(monkeypatch, same):
    context, browser = launched(monkeypatch, proxy={"server": "http://p.test:8080", "username": "u", "password": "a@b"})
    assert browser.new_context(proxy=same) is context


def test_no_proxy_still_returns_the_context(monkeypatch):
    context, browser = launched(monkeypatch, proxy={"server": "http://p.test:8080"})
    assert browser.new_context() is context
    assert browser.new_context(proxy=None, locale="nl-NL") is context


def test_default_port_and_unreadable_server(monkeypatch):
    context, browser = launched(monkeypatch, proxy={"server": "http://p.test"})
    assert browser.new_context(proxy={"server": "p.test:80"}) is context
    with pytest.raises(ValueError, match="clearcote"):
        browser.new_context(proxy={"server": "http://p.test:notaport"})


# -- separate contexts: WebRTC carries the launch's address into every one of them --

class Browser:
    def new_context(self, **kw):
        return ("context", kw)

    def new_page(self, **kw):
        return ("page", kw)


PROXY = {"server": "http://user:hunter2@p.test:8080"}


@pytest.mark.parametrize("method", ["new_context", "new_page"])
def test_own_ip_refuses_a_context_proxy(method):
    browser = Browser()
    clearcote._install_context_proxy_guard(browser, [True])
    with pytest.raises(ValueError, match="proxy_per_context=True") as e:
        getattr(browser, method)(proxy=PROXY)
    assert "hunter2" not in str(e.value)
    assert getattr(browser, method)(locale="nl-NL")[1] == {"locale": "nl-NL"}


def test_nothing_is_refused_when_webrtc_shows_no_own_ip():
    browser = Browser()
    clearcote._install_context_proxy_guard(browser, [])
    assert browser.new_context(proxy=PROXY)[1] == {"proxy": PROXY}


def test_async_guard():
    import asyncio

    from clearcote import async_api

    class Async:
        async def new_context(self, **kw):
            return kw

        async def new_page(self, **kw):
            return kw

    async def go():
        browser = Async()
        async_api._install_context_proxy_guard(browser, [True])
        for method in (browser.new_context, browser.new_page):
            with pytest.raises(ValueError, match="proxy_per_context=True"):
                await method(proxy=PROXY)
            assert await method() == {}

    asyncio.run(go())


@pytest.mark.parametrize("kw, own_ip, webrtc", [
    ({}, True, True),
    ({"proxy_per_context": True}, False, False),
    ({"webrtc_ip": "203.0.113.9"}, False, True),
    ({"webrtc_ip": "203.0.113.9", "proxy_per_context": True}, False, True),
    ({"proxy": {"server": "http://p.test:8080"}}, False, False),
])
def test_prepare_knows_whose_ip_webrtc_shows(monkeypatch, tmp_path, kw, own_ip, webrtc):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"x")

    def lookup(fp, proxy, mode, quiet=False):
        auto = fp.get("webrtc_ip") is None
        fp.setdefault("webrtc_ip", "198.51.100.7")
        return clearcote.GeoipApplied(None, auto, "198.51.100.7")

    monkeypatch.setattr(clearcote, "apply_geoip_mode", lookup)
    monkeypatch.setattr(clearcote, "_guard", lambda exe: None)
    kwargs = {"executable_path": str(exe), "quiet": True, "fingerprint": "s", "headless": True, **kw}
    seen = clearcote._webrtc_shows_own_ip(kwargs)
    args = clearcote._prepare(kwargs)[1]
    assert bool(seen) is own_ip
    assert any(a.startswith("--webrtc-ip=") for a in args) is webrtc


def test_proxy_per_context_launches_separate_contexts(monkeypatch):
    monkeypatch.setattr(clearcote, "_launch_incognito", lambda kwargs: ("separate", kwargs["proxy_per_context"]))
    assert clearcote.launch(cloud=False, docker=False, proxy_per_context=True) == ("separate", True)


def test_proxy_per_context_refuses_a_saved_profile(tmp_path):
    with pytest.raises(TypeError, match="user_data_dir"):
        clearcote.launch(cloud=False, docker=False, proxy_per_context=True, user_data_dir=str(tmp_path))


def test_proxy_per_context_is_refused_in_docker_by_name():
    from clearcote import _docker
    with pytest.raises(ValueError, match="proxy_per_context"):
        _docker.container_env({"proxy_per_context": True})
