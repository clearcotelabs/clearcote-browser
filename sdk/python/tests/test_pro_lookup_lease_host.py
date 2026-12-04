"""The PRO build lookup asks the licence lease server first and the site when the lease server gives no answer
of its own (2026-12-04: the site's host answered a customer's VPS with a challenge page, and a launch on a
machine with no build installed failed). The kept answer stays keyed on the site's URL, so answers kept by
earlier SDKs still count. Two local fakes of the route stand in for the two hosts; HOME is a temp dir."""
import hashlib
import importlib
import os
import shutil
import socket
import sys

import pytest

from _fake_build import FakeBuildServer

download = importlib.import_module("clearcote.download")
L = importlib.import_module("clearcote._license")

pytestmark = [pytest.mark.skipif(sys.platform == "darwin", reason="the PRO route serves Windows and Linux"),
              pytest.mark.usefixtures("pro_test_key")]


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = tmp_path / "home"
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    for k in ("CLEARCOTE_RELEASE_CHANNEL", "CLEARCOTE_LICENSE_API", "CLEARCOTE_LEASE_API"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(download, "_pro_meta_memo", {})
    monkeypatch.setattr(L, "_primary_down_until", {})
    return h


def hosts(monkeypatch, lease_url, site_url):
    monkeypatch.setattr(L, "DEFAULT_LEASE_API_BASE", lease_url)
    monkeypatch.setattr(L, "DEFAULT_API_BASE", site_url)


def ensure(cache, **kw):
    return download.pro_ensure_binary("cc_lic_lease", cache_dir=cache, quiet=True, **kw)


def free_port_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"  # nothing listens: connection refused


def test_the_lease_server_answers_and_the_site_is_not_asked(home, tmp_path, monkeypatch):
    with FakeBuildServer() as lease, FakeBuildServer() as site:
        hosts(monkeypatch, lease.url, site.url)
        exe = ensure(str(tmp_path / "cache"))
    assert os.path.isfile(exe)
    assert lease.meta_hits == 1 and lease.archive_hits == 1
    assert site.meta_hits == 0 and site.archive_hits == 0


@pytest.mark.parametrize("trouble", ["challenge", "503", "502", "refused"])
def test_no_answer_from_the_lease_server_asks_the_site(home, tmp_path, monkeypatch, trouble):
    with FakeBuildServer() as lease, FakeBuildServer() as site:
        if trouble == "challenge":
            lease.meta_challenge = True
        elif trouble != "refused":
            lease.meta_status = int(trouble)
        hosts(monkeypatch, free_port_url() if trouble == "refused" else lease.url, site.url)
        exe = ensure(str(tmp_path / "cache"))
    assert os.path.isfile(exe)
    assert site.meta_hits == 1 and site.archive_hits == 1
    assert lease.archive_hits == 0


def test_a_licence_verdict_from_the_lease_server_is_checked_with_the_site(home, tmp_path, monkeypatch):
    """The site's verdict is the one that counts: the lease server may run behind it for a moment."""
    with FakeBuildServer() as lease, FakeBuildServer() as site:
        lease.meta_status = 401
        hosts(monkeypatch, lease.url, site.url)
        exe = ensure(str(tmp_path / "cache"))
    assert os.path.isfile(exe) and lease.meta_hits == 1 and site.meta_hits == 1


def test_a_verdict_from_both_is_raised(home, tmp_path, monkeypatch):
    with FakeBuildServer() as lease, FakeBuildServer() as site:
        lease.meta_status = site.meta_status = 401
        hosts(monkeypatch, lease.url, site.url)
        with pytest.raises(RuntimeError, match="not authorized"):
            ensure(str(tmp_path / "cache"))


def test_both_down_names_both_hosts(home, tmp_path, monkeypatch):
    with FakeBuildServer() as lease, FakeBuildServer() as site:
        lease.meta_challenge = site.meta_challenge = True
        hosts(monkeypatch, lease.url, site.url)
        with pytest.raises(RuntimeError) as e:
            ensure(str(tmp_path / "cache"))
    assert lease.url in str(e.value) and site.url in str(e.value)
    assert "no earlier answer names an installed build" in str(e.value)


def test_the_kept_answer_is_keyed_on_the_site_url(home, tmp_path, monkeypatch):
    """An answer an earlier SDK kept (keyed on the site's URL) still serves an installed build."""
    cache = str(tmp_path / "cache")
    with FakeBuildServer() as lease, FakeBuildServer() as site:
        hosts(monkeypatch, lease.url, site.url)
        ensure(cache)
        url = download.pro_download_url(site.url, download.pro_platform_key())
        want = hashlib.sha256(f"cc_lic_lease\n{url}".encode()).hexdigest()[:16]
        assert (home / ".clearcote" / f"pro-meta-{want}.json").is_file()
        # Both hosts now fail: the kept answer launches the installed build.
        lease.meta_challenge = site.meta_challenge = True
        monkeypatch.setattr(download, "_PRO_META_TTL", 0)
        monkeypatch.setattr(download, "_pro_meta_spread", 0.0)
        assert os.path.isfile(ensure(cache))


@pytest.mark.parametrize("how", ["api_base", "CLEARCOTE_LICENSE_API", "CLEARCOTE_LEASE_API"])
def test_an_explicit_base_is_asked_alone(home, tmp_path, monkeypatch, how):
    with FakeBuildServer() as lease, FakeBuildServer() as site, FakeBuildServer() as mine:
        hosts(monkeypatch, lease.url, site.url)
        kw = {}
        if how == "api_base":
            kw["api_base"] = mine.url
        else:
            monkeypatch.setenv(how, mine.url)
        assert os.path.isfile(ensure(str(tmp_path / "cache"), **kw))
        mine.meta_challenge = True
        monkeypatch.setattr(download, "_pro_meta_memo", {})
        shutil.rmtree(str(tmp_path / "cache"), ignore_errors=True)  # no build installed: nothing to fall back on
        with pytest.raises(RuntimeError):
            ensure(str(tmp_path / "cache"), **kw)
    assert mine.meta_hits == 2 and lease.meta_hits == 0 and site.meta_hits == 0
