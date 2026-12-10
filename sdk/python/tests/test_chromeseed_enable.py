"""What Google's seed switches ON in Chrome 159 (2026-12-10): navigator.globalPrivacyControl on 7 of 7
used Windows profiles. Sent for a 159+ engine with a Windows claim, as the Node SDK and the profile
manager do."""
import os

from clearcote._launchopts import (
    chrome_seed_enable_args,
    engine_major_from_exe,
    merge_feature_flags,
)

GPC = "--enable-blink-features=GlobalPrivacyControl"


def test_only_159_plus_windows():
    assert chrome_seed_enable_args(159, "windows") == [GPC]
    assert chrome_seed_enable_args(161, "Windows") == [GPC]
    assert chrome_seed_enable_args(158, "windows") == []
    assert chrome_seed_enable_args(None, "windows") == []
    for p in ("macos", "linux", "android", None):
        assert chrome_seed_enable_args(159, p) == []


def test_caller_args_decide():
    assert chrome_seed_enable_args(159, "windows", [GPC]) == []
    assert chrome_seed_enable_args(159, "windows", ["--disable-blink-features=Foo, GlobalPrivacyControl"]) == []
    assert chrome_seed_enable_args(159, "windows", ["--enable-blink-features=Foo"]) == [GPC]


def test_merge_blink_features():
    assert merge_feature_flags([GPC, "--lang=fi", "--enable-blink-features=Foo,GlobalPrivacyControl"]) == [
        "--lang=fi", "--enable-blink-features=GlobalPrivacyControl,Foo"]
    assert merge_feature_flags(["--disable-blink-features=A", "--disable-blink-features=B"]) == ["--disable-blink-features=A,B"]


def test_engine_major_from_exe(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    (a / "chrome.exe").write_bytes(b"")
    (a / "159.0.8154.59.manifest").write_bytes(b"")
    assert engine_major_from_exe(str(a / "chrome.exe")) == 159
    b = tmp_path / "pro-158.0.8127.36-r72" / "browser"
    b.mkdir(parents=True)
    assert engine_major_from_exe(str(b / "chrome.exe")) == 158
    c = tmp_path / "v0.1.0-pre.26" / "browser"
    c.mkdir(parents=True)
    assert engine_major_from_exe(os.path.join(str(c), "chrome")) is None
    assert engine_major_from_exe(None) is None
