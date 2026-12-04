"""auto_update's GPG check (2026-12-04): publishing v0.1.0-pre.26 (a Linux arm64 prerelease that re-ships the
x64 and Windows archives) moved every auto_update install onto the signature check for the first time, and
it failed on every Windows host with Git for Windows' gpg on PATH: SHA256SUMS.txt was written in text mode
(LF -> CRLF, BAD signature) and `gpg --import` exits 2 on a throwaway --homedir ("can't connect to the
agent") although the key is imported. Uses the real pre.26 SHA256SUMS.txt + .asc + key from
sdk/testdata/gpg_pre26; the gpg tests run only where a gpg binary is on PATH."""
import importlib
import json
import os

import pytest

download = importlib.import_module("clearcote.download")  # the module: `clearcote.download` is also a function

DATA = os.path.join(os.path.dirname(__file__), "..", "..", "testdata", "gpg_pre26")
FPR = "CA96F185F96A693AEDB3AC1FCB00D851B7A86B0F"
BASE = "https://example.invalid/pre26/"

needs_gpg = pytest.mark.skipif(not download._has_gpg(), reason="no gpg binary on PATH")


def _read(name):
    with open(os.path.join(DATA, name), "rb") as f:
        return f.read()


@pytest.fixture
def served(monkeypatch):
    files = {BASE + n: _read(n) for n in ("SHA256SUMS.txt.asc", "clearcote-signing-key.asc")}
    monkeypatch.setattr(download, "_http_get", lambda url, *a, **k: files[url])
    return {"asc_url": BASE + "SHA256SUMS.txt.asc", "key_url": BASE + "clearcote-signing-key.asc"}


def test_validsig_by_matches_signing_or_primary_fingerprint():
    line = f"[GNUPG:] VALIDSIG {FPR} 2026-12-04 1796379208 0 4 0 22 8 00 {FPR}"
    assert download._validsig_by("[GNUPG:] GOODSIG CB00D851B7A86B0F x\n" + line + "\n", FPR)
    assert download._validsig_by(line.replace(FPR, "AA" * 20, 1), FPR)  # signed by a subkey of the pinned key
    assert download._validsig_by(line.replace(FPR, FPR.lower()), FPR)  # fingerprint case does not matter


def test_validsig_by_rejects_other_keys_and_bad_signatures():
    other = "BB" * 20
    assert not download._validsig_by(f"[GNUPG:] VALIDSIG {other} 2026-12-04 1 0 4 0 22 8 00 {other}", FPR)
    assert not download._validsig_by("[GNUPG:] BADSIG CB00D851B7A86B0F clearcoat release signing", FPR)
    assert not download._validsig_by("", FPR)
    assert not download._validsig_by(None, FPR)


@needs_gpg
def test_real_pre26_signature_verifies(served):
    body = _read("SHA256SUMS.txt").decode("utf-8")
    assert "\r" not in body
    assert download._gpg_verify(served, body, True) == "ok"


@needs_gpg
def test_tampered_sums_fail(served):
    body = _read("SHA256SUMS.txt").decode("utf-8")
    tampered = body.replace(body[:64], "0" * 64, 1)
    assert download._gpg_verify(served, tampered, True) == "failed"


@needs_gpg
def test_wrong_key_fails(monkeypatch, served):
    monkeypatch.setattr(download, "SIGNING_KEY_FPR", "BB" * 20)
    assert download._gpg_verify(served, _read("SHA256SUMS.txt").decode("utf-8"), True) == "failed"


def _rel(tag, published, prerelease, glob):
    asset = f"clearcote-151.0.7922.108-{glob}.tar.xz"
    return {
        "tag_name": tag, "published_at": published, "draft": False, "prerelease": prerelease,
        "assets": [
            {"name": asset, "browser_download_url": f"{BASE}{tag}/{asset}", "size": 1},
            {"name": "SHA256SUMS.txt", "browser_download_url": f"{BASE}{tag}/SHA256SUMS.txt"},
            {"name": "SHA256SUMS.txt.asc", "browser_download_url": f"{BASE}{tag}/SHA256SUMS.txt.asc"},
            {"name": "clearcote-signing-key.asc", "browser_download_url": f"{BASE}{tag}/clearcote-signing-key.asc"},
        ],
    }


def test_resolve_latest_skips_prereleases(monkeypatch):
    pin = download.platform_release()
    if pin is None:
        pytest.skip("no open build for this platform")
    glob = pin["asset_glob"]
    label = pin.get("sums_binary", pin["binary"])
    asset = f"clearcote-151.0.7922.108-{glob}.tar.xz"
    sums = f"{'a' * 64}  {asset}\n{'b' * 64}  {label}\n".encode()
    listing = [
        _rel("v0.1.0-pre.26", "2026-12-04T10:33:45Z", True, glob),
        _rel("v0.1.0-pre.25", "2026-10-28T13:42:05Z", False, glob),
    ]

    def fake_get(url, *a, **k):
        return json.dumps(listing).encode() if "api.github.com" in url else sums

    monkeypatch.setattr(download, "_http_get", fake_get)
    got = download._resolve_latest(True)
    assert got is not None and got["tag"] == "v0.1.0-pre.25"
