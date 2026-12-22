import json
import os
import sys

import pytest

from clearcote._fingerprint import fingerprint_args
from clearcote._noisemode import PROFILE_STATE_FILE, resolve_noise_per_profile
from clearcote._schemamode import resolve_persona_schema
from clearcote._touchmode import is_new_profile_folder, read_no_persona_touch, resolve_no_persona_touch

WIN = dict(fingerprint="seed-1", platform="windows")


def _state(d):
    with open(os.path.join(d, PROFILE_STATE_FILE), encoding="utf-8") as f:
        return json.load(f)


def _write_state(d, s):
    with open(os.path.join(d, PROFILE_STATE_FILE), "w", encoding="utf-8") as f:
        json.dump(s, f)


def _chrome_profile(d):
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "Local State"), "w").write("{}")
    os.makedirs(os.path.join(d, "Default"), exist_ok=True)
    return str(d)


def _launch_args(fp, d, args=None):
    """What a launch from this folder would send, in the order _prepare resolves things."""
    o = dict(fp)
    had = None if d is None else bool(os.path.isdir(d) and ({"Local State", "Default"} & set(os.listdir(d))))
    if resolve_no_persona_touch(o, d, args=args, quiet=True, had_chrome_data=had):
        o["max_touch_points"] = 0
    o["noise_per_profile"] = resolve_noise_per_profile(None, d, supports=lambda e: True, quiet=True)
    ps = resolve_persona_schema(None, d, args=args, supports=lambda e: True, quiet=True)
    if ps is not None:
        o["persona_schema"] = ps
    return [a for a in fingerprint_args(o) if a.startswith("--fingerprint-max-touch-points=")]


def test_new_folder_is_marked_and_a_windows_seed_gets_0_touch_points(tmp_path):
    d = str(tmp_path)
    assert _launch_args(WIN, d) == ["--fingerprint-max-touch-points=0"]
    assert _state(d) == {"noPersonaTouch": True, "noise": "per-profile", "schema": "10"}
    _chrome_profile(d)  # after the browser's first run
    assert _launch_args(WIN, d) == ["--fingerprint-max-touch-points=0"]


def test_folder_that_does_not_exist_yet_is_created_and_marked(tmp_path):
    d = str(tmp_path / "new-profile")
    assert resolve_no_persona_touch(WIN, d, quiet=True) is True
    assert read_no_persona_touch(d) is True


def test_host_platform_is_the_claim_when_none_is_given(tmp_path):
    assert resolve_no_persona_touch(dict(fingerprint="s"), str(tmp_path), quiet=True) is (sys.platform == "win32")
    assert read_no_persona_touch(str(tmp_path)) is True


def test_existing_folders_are_never_marked_and_launch_as_before(tmp_path):
    made8 = _chrome_profile(str(tmp_path / "made8"))
    _write_state(made8, {"noise": "per-profile", "schema": "8"})
    before070 = _chrome_profile(str(tmp_path / "before070"))
    made9_no_chrome = str(tmp_path / "made9")  # SDK 0.72.5 wrote its state, the browser never ran
    os.makedirs(made9_no_chrome)
    _write_state(made9_no_chrome, {"noise": "per-profile", "schema": "9"})
    noise_only = str(tmp_path / "noise")  # SDK 0.70.5
    os.makedirs(noise_only)
    _write_state(noise_only, {"noise": "per-site"})
    for d in (made8, before070, made9_no_chrome, noise_only):
        assert is_new_profile_folder(d) is False
        assert _launch_args(WIN, d) == []
        assert read_no_persona_touch(d) is False
        assert _launch_args(WIN, d) == []
    assert _state(made8) == {"noise": "per-profile", "schema": "8"}


def test_had_chrome_data_from_before_the_launch_wins(tmp_path):
    """_prepare passes whether the folder held Chrome data before this launch touched it."""
    assert resolve_no_persona_touch(WIN, str(tmp_path), quiet=True, had_chrome_data=True) is False
    assert read_no_persona_touch(str(tmp_path)) is False


def test_no_folder_is_left_alone():
    assert resolve_no_persona_touch(WIN, None, quiet=True) is False
    assert _launch_args(WIN, None) == []


def test_the_callers_touch_wins(tmp_path):
    d = str(tmp_path)
    assert _launch_args(dict(WIN, max_touch_points=5), d) == ["--fingerprint-max-touch-points=5"]
    assert read_no_persona_touch(d) is True  # marked anyway: a later launch without it gets 0
    assert resolve_no_persona_touch(dict(WIN, real_computer=True), d, quiet=True) is False
    assert resolve_no_persona_touch(dict(WIN, real_computer={"touch": True}), d, quiet=True) is False
    assert resolve_no_persona_touch(dict(WIN, real_computer={"screen": True}), d, quiet=True) is True
    assert resolve_no_persona_touch(WIN, d, args=["--fingerprint-max-touch-points=10"], quiet=True) is False
    assert resolve_no_persona_touch(WIN, d, quiet=True) is True


def test_only_a_windows_claim_with_a_seed_persona(tmp_path):
    d = str(tmp_path)
    resolve_no_persona_touch(WIN, d, quiet=True)
    for platform in ("macos", "linux", "android"):
        assert resolve_no_persona_touch(dict(WIN, platform=platform), d, quiet=True) is False
    assert resolve_no_persona_touch(dict(platform="windows"), d, quiet=True) is False
    assert resolve_no_persona_touch(dict(WIN, fingerprint_profile="p.json"), d, quiet=True) is False
    assert resolve_no_persona_touch(dict(WIN, light_stealth=True), d, quiet=True) is False
    assert resolve_no_persona_touch(dict(WIN, platform=" Windows "), d, quiet=True) is True


def test_passthrough_is_left_alone_and_writes_nothing(tmp_path):
    assert resolve_no_persona_touch(dict(fingerprint="off", platform="windows"), str(tmp_path), quiet=True) is False
    assert not os.path.exists(os.path.join(str(tmp_path), PROFILE_STATE_FILE))


def test_keeps_other_keys(tmp_path):
    _write_state(str(tmp_path), {"other": 1})
    assert resolve_no_persona_touch(WIN, str(tmp_path), quiet=True) is True
    assert _state(str(tmp_path)) == {"other": 1, "noPersonaTouch": True}


def test_prepare_sends_0_for_a_new_folder_only(tmp_path, monkeypatch):
    """_prepare asks before the noise mode and schema, and leaves launches without a folder alone."""
    import clearcote
    monkeypatch.setattr(clearcote, "resolve_noise_per_profile", lambda req, d, **k: None)
    monkeypatch.setattr(clearcote, "resolve_persona_schema", lambda req, d, **k: None)
    seen = {}

    def fake_args(fp):
        seen["touch"] = fp.get("max_touch_points")
        raise RuntimeError("stop")

    monkeypatch.setattr(clearcote, "fingerprint_args", fake_args)
    monkeypatch.setattr(clearcote, "_resolve_binary", lambda *a, **k: "chrome")
    monkeypatch.setattr(clearcote, "_guard", lambda exe: None)
    old = _chrome_profile(str(tmp_path / "old"))
    new = str(tmp_path / "new")
    for kw, want in ((dict(_cc_noise_dir=(new, False)), 0), (dict(_cc_noise_dir=(old, True)), None),
                     (dict(_cc_noise_dir=(None, False)), None), ({}, None)):
        with pytest.raises(RuntimeError):
            clearcote._prepare(dict(fingerprint="s1", platform="windows", geoip=False, quiet=True, **kw))
        assert seen["touch"] == want
