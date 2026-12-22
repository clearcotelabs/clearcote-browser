"""A new Windows profile on a Windows host shows the Microsoft fonts the PC has (_hostfonts.py).
Same cases as sdk/node/test/hostfonts.test.ts and HostFontsTests.cs."""
import json
import os

import pytest

from clearcote._fontpersona import WINDOWS11_FACES
from clearcote._hostfonts import (FULL_FONTS, FULL_WINDOWS11_FONTS, WINDOWS_FONTS, add_host_fonts, read_host_fonts,
                                  resolve_host_fonts, windows_font_list)
from clearcote._noisemode import PROFILE_STATE_FILE, resolve_noise_per_profile
from clearcote._schemamode import resolve_persona_schema
from clearcote._touchmode import resolve_no_persona_touch

WIN = dict(fingerprint="seed-1", platform="windows")


def _ask(fp, d, args=None, host="win32"):
    return resolve_host_fonts(dict(fp), d, args=args, quiet=True, host_platform=host)


def _launch(fp, d, args=None):
    """One launch, in the order _prepare resolves things."""
    on = _ask(fp, d, args)
    resolve_no_persona_touch(dict(fp), d, args=args, quiet=True)
    resolve_noise_per_profile(None, d, supports=lambda e: True, quiet=True)
    resolve_persona_schema(fp.get("persona_schema"), d, args=args, supports=lambda e: True, quiet=True)
    return on


def _state(d):
    with open(os.path.join(d, PROFILE_STATE_FILE), encoding="utf-8") as f:
        return json.load(f)


def _used_by_chrome(d):
    open(os.path.join(d, "Local State"), "w").write("{}")
    os.makedirs(os.path.join(d, "Default"), exist_ok=True)
    return str(d)


def test_new_folder_is_marked_and_keeps_its_fonts(tmp_path):
    d = str(tmp_path / "new")
    assert _launch(WIN, d) is True
    assert _state(d) == {"hostFonts": True, "hostFontsFull": True, "noPersonaTouch": True, "noise": "per-profile", "schema": "10"}
    _used_by_chrome(d)
    assert _launch(WIN, d) is True


@pytest.mark.parametrize("state", [None, {"schema": "9"}, {"noise": "per-profile", "schema": "9", "noPersonaTouch": True}])
def test_a_folder_with_a_history_is_left_alone(tmp_path, state):
    d = _used_by_chrome(tmp_path)
    if state is not None:
        (tmp_path / PROFILE_STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    assert _launch(WIN, d) is False
    assert _launch(WIN, d) is False
    assert read_host_fonts(d) is False


def test_a_launch_without_a_folder_is_new():
    assert _ask(WIN, None) is True


@pytest.mark.parametrize("fp,args", [(dict(WIN, persona_schema=9), None), (WIN, ["--fingerprint-schema=7"])])
def test_a_pinned_schema_keeps_the_earlier_fonts(tmp_path, fp, args):
    assert _ask(fp, None, args) is False
    d = str(tmp_path)
    assert _launch(fp, d, args) is False
    assert _launch(WIN, d) is False  # and the folder stays as it was made


@pytest.mark.parametrize("fp,args,host", [
    (dict(platform="windows"), None, "win32"),
    (dict(fingerprint=" ", platform="windows"), None, "win32"),
    (dict(fingerprint="off"), None, "win32"),
    (dict(WIN, platform="linux"), None, "win32"),
    (dict(WIN, platform="android"), None, "win32"),
    (dict(WIN, light_stealth=True), None, "win32"),
    (dict(WIN, fingerprint_profile={"fonts": {"detected": ["Mine"]}}), None, "win32"),
    (WIN, ["--fingerprint-profile=x"], "win32"),
    (WIN, None, "linux"),
    (WIN, None, "darwin"),
])
def test_left_alone(fp, args, host):
    assert _ask(fp, None, args, host) is False


def test_seed_0_is_a_seed():
    assert _ask(dict(fingerprint=0, platform="windows"), None) is True


def test_the_list():
    assert len(set(WINDOWS_FONTS)) == len(WINDOWS_FONTS) == 224
    assert "Segoe UI Variable" not in WINDOWS_FONTS
    assert {"Agency FB", "Century Gothic", "MS Outlook", "Calibri", "Leelawadee", "Microsoft Uighur"} <= set(WINDOWS_FONTS)
    first = [*WINDOWS_FONTS, *WINDOWS11_FACES]
    for v in (None, "", "19.0.0"):
        assert windows_font_list(v, full=False) == first
        assert windows_font_list(v) == [*first, *FULL_FONTS, *FULL_WINDOWS11_FONTS]
    assert windows_font_list("10.0.0", full=False) == list(WINDOWS_FONTS)
    assert windows_font_list("10.0.0") == [*WINDOWS_FONTS, *FULL_FONTS]
    full = [f.lower() for f in windows_font_list()]
    assert len(set(full)) == len(full) == 242
    # What genuine Chrome showed and the first list hid on the same PC (2026-12-17).
    assert {"sans serif collection", "nirmala text", "simsun-extg", "mingliu_mscs-extb", "細明體_mscs-extb"} <= set(full)


def _fonts(d):
    fp = dict(WIN)
    add_host_fonts(fp, d)
    return fp["fingerprint_profile"]["fonts"]["detected"]


def test_a_folder_from_the_first_list_keeps_it(tmp_path):
    """SDK 0.75 and 0.76 marked a new folder hostFonts only: its fonts must not change under the user."""
    d = _used_by_chrome(tmp_path)
    (tmp_path / PROFILE_STATE_FILE).write_text('{"hostFonts": true, "noise": "per-profile", "schema": "9"}', encoding="utf-8")
    assert _launch(WIN, d) is True
    assert "hostFontsFull" not in _state(d)
    assert _fonts(d) == windows_font_list(full=False)
    new = str(tmp_path / "new")
    assert _launch(WIN, new) is True
    assert _fonts(new) == _fonts(None) == windows_font_list()


def test_add_keeps_the_families_a_local_profile_gave():
    fp = dict(WIN, fingerprint_profile={"fonts": {"detected": ["Myriad Pro", "arial"]}})
    add_host_fonts(fp)
    got = fp["fingerprint_profile"]["fonts"]["detected"]
    assert got[:2] == ["Myriad Pro", "arial"] and "Arial" not in got and "Agency FB" in got


def test_a_launch_sends_the_list_and_warns_as_before(tmp_path, monkeypatch, capsys):
    """Through the real launch path: the engine gets the list; no "unreachable fonts" or "no local profiles" line."""
    import clearcote
    import clearcote._hostfonts as hf
    import clearcote._profileauto as pa
    monkeypatch.setattr(pa, "DEFAULT_LOCAL_DIR", str(tmp_path / "none"))
    monkeypatch.setattr(hf.sys, "platform", "win32")
    seen = {}
    real = clearcote.fingerprint_args
    monkeypatch.setattr(clearcote, "fingerprint_args", lambda fp: seen.update(fp) or real(fp))

    class _Stop(Exception):
        pass

    def emit(opts, *a, **k):
        seen["warned_with"] = opts
        raise _Stop

    monkeypatch.setattr(clearcote, "emit_coherence_warnings", emit)
    exe = tmp_path / "chrome"
    exe.write_bytes(b"\x7fELF\x00fingerprint-passthrough\x00")
    with pytest.raises(_Stop):
        clearcote.launch_persistent_context(str(tmp_path / "p"), executable_path=str(exe), platform="windows",
                                            fingerprint="17", headless=True)
    assert seen["fingerprint_profile"] == {"fonts": {"detected": windows_font_list()}}
    assert seen["warned_with"]["fingerprint_profile"] is None and seen["warned_with"]["_font_reach"] is None
    assert "no local profile corpus" not in capsys.readouterr().err
