"""Launch behaviour (mirrors sdk/node/test/parity-launch.test.ts): GPU defaults,
new engine-switch gating, pass-through, voices, third-party cookies, transparent proxy, release
channel, serve as root."""
import os
import sys
import warnings

import pytest

import clearcote
from clearcote._fingerprint import FINGERPRINT_KEYS, fingerprint_args, is_fingerprint_passthrough
from clearcote._launchopts import (
    DEFAULT_IGNORED_ARGS,
    GATED_ENGINE_SWITCHES,
    QUIET_GATED_ENGINE_SWITCHES,
    _SWITCH_CACHE,
    engine_extras_args,
    gate_engine_switches,
    gpu_backend_args,
    gpu_blocklist_args,
    mesa_egl_available,
    serve_infobar_args,
    x_display_available,
    serve_needs_no_sandbox,
    serve_sandbox_retry,
)
from clearcote.download import pro_download_url, resolve_release_channel


@pytest.fixture(autouse=True)
def _clear_switch_cache():
    _SWITCH_CACHE.clear()
    yield
    _SWITCH_CACHE.clear()


def fake_engine(tmp_path, switches):
    """A fake engine binary containing exactly these NUL-delimited switch literals."""
    body = b"MZ\0padding\0" + b"".join(b"\0" + s.encode("latin-1") + b"\0" for s in switches) + b"\0end"
    exe = tmp_path / ("chrome.exe" if sys.platform == "win32" else "chrome")
    exe.write_bytes(body)
    if sys.platform == "win32":
        (tmp_path / "chrome.dll").write_bytes(body)
    return str(exe)


# -- GPU launch defaults (#1 + #2) -------------------------------------------------------------

def test_strips_playwright_automation_and_swiftshader_defaults():
    assert list(DEFAULT_IGNORED_ARGS) == ["--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle"]


def test_ignore_gpu_blocklist_when_headed_on_any_os():
    assert gpu_blocklist_args(True, "linux") == ["--ignore-gpu-blocklist"]
    assert gpu_blocklist_args(True, "win32") == ["--ignore-gpu-blocklist"]


def test_ignore_gpu_blocklist_on_windows_even_headless():
    assert gpu_blocklist_args(False, "win32") == ["--ignore-gpu-blocklist"]


def test_nothing_for_headless_linux():
    assert gpu_blocklist_args(False, "linux") == []


def test_never_duplicates_caller_flag():
    assert gpu_blocklist_args(True, "linux", ["--ignore-gpu-blocklist"]) == []


# -- GPU backend per claimed platform (Linux host) -----------------------------------------------

def _xsock(monkeypatch, present):
    real = os.path.exists
    monkeypatch.setattr(os.path, "exists", lambda p: present if str(p).startswith("/tmp/.X11-unix/X") else real(p))


def test_windows_claim_on_linux_gets_swiftshader_headed_and_headless():
    # ANGLE's GL backend clamps vertex uniform vectors to 1024 under a Direct3D11 label; SwiftShader gives 4096
    assert gpu_backend_args("windows", True, "linux") == ["--use-angle=swiftshader-webgl"]
    assert gpu_backend_args("windows", False, "linux") == ["--use-angle=swiftshader-webgl"]


def test_linux_claim_prefers_mesa_over_egl_in_both_modes_else_over_the_display(monkeypatch):
    # Real Linux Chrome shows the "OpenGL ES 3.2" (EGL) form 4:1 over desktop GL, and gl-egl renders headed
    # under Xvfb too (SC 180), so the same backend serves both modes: one WebGL surface, headless or headed.
    _xsock(monkeypatch, True)
    for env in ({"DISPLAY": ":99"}, {}):
        assert gpu_backend_args("linux", False, "linux", environ=env, mesa_egl=True) == [
            "--use-angle=gl-egl", "--ignore-gpu-blocklist"]
        assert gpu_backend_args("linux", True, "linux", environ=env, mesa_egl=True) == [
            "--use-angle=gl-egl"]  # headed: gpu_blocklist_args already carries the override
    # no EGL: a reachable display still gives Mesa (desktop GL, the rarer real form)
    assert gpu_backend_args("linux", False, "linux", environ={"DISPLAY": ":99"}, mesa_egl=False) == [
        "--use-angle=gl", "--ignore-gpu-blocklist"]
    assert gpu_backend_args("linux", True, "linux", environ={"DISPLAY": ":99"}, mesa_egl=False) == ["--use-angle=gl"]
    _xsock(monkeypatch, False)
    for env in ({"DISPLAY": ":99"}, {}):  # a dead local display, or none at all
        assert gpu_backend_args("linux", False, "linux", environ=env, mesa_egl=True) == [
            "--use-angle=gl-egl", "--ignore-gpu-blocklist"]
        assert gpu_backend_args("linux", False, "linux", environ=env, mesa_egl=False, egl_library=True) == []  # NVIDIA's EGL
        assert gpu_backend_args("linux", True, "linux", environ=env, mesa_egl=False, egl_library=True) == []


def test_linux_claim_without_egl_or_display_falls_back_and_says_so_once(monkeypatch, capsys):
    # measured 2026-12-30: with no switch here the page has no WebGL context at all
    from clearcote import _warnings
    _xsock(monkeypatch, False)
    monkeypatch.delenv("CLEARCOTE_NO_WARN", raising=False)
    monkeypatch.setattr(_warnings, "_seen_notes", set())
    bare = dict(environ={}, mesa_egl=False, egl_library=False)
    fallback = ["--use-angle=swiftshader-webgl"]
    assert gpu_backend_args("linux", False, "linux", quiet=True, **bare) == fallback
    assert capsys.readouterr().err == ""  # quiet neither prints it nor uses it up
    assert gpu_backend_args("linux", False, "linux", **bare) == fallback
    err = capsys.readouterr().err
    assert err.startswith("clearcote: warning: ") and "apt-get install -y libegl1" in err
    assert gpu_backend_args("linux", False, "linux", **bare) == fallback
    assert capsys.readouterr().err == ""
    # nothing to warn about: a Windows claim, the caller's own backend, Mesa present, no persona, another host
    monkeypatch.setattr(_warnings, "_seen_notes", set())
    gpu_backend_args("windows", False, "linux", **bare)
    assert gpu_backend_args("linux", False, "linux", ["--use-angle=vulkan"], **bare) == ["--ignore-gpu-blocklist"]
    gpu_backend_args("linux", False, "linux", environ={}, mesa_egl=True, egl_library=True)
    assert gpu_backend_args(None, False, "linux", **bare) == []
    assert gpu_backend_args("linux", False, "win32", **bare) == []
    assert capsys.readouterr().err == ""


def test_egl_library_available(tmp_path):
    from clearcote._launchopts import egl_library_available
    (tmp_path / "libEGL.so.1").write_bytes(b"")
    empty = [str(tmp_path / "missing")]
    assert egl_library_available([str(tmp_path)], {})
    assert not egl_library_available(empty, {})
    assert egl_library_available(empty, {"LD_LIBRARY_PATH": "/nowhere:%s" % tmp_path}) or os.name == "nt"  # a drive colon splits


def test_backend_choice_never_overrides_the_caller_or_other_hosts(monkeypatch):
    _xsock(monkeypatch, True)
    env = {"DISPLAY": ":99"}
    assert gpu_backend_args("windows", True, "linux", ["--use-angle=vulkan"]) == []
    # a caller's own backend is kept; headless on a GPU-less host it still needs the blocklist override
    # (measured: without it a headless launch with the caller's gl-egl or gl had no WebGL context at all)
    assert gpu_backend_args("linux", False, "linux", ["--use-gl=egl"], environ=env) == ["--ignore-gpu-blocklist"]
    assert gpu_backend_args("linux", False, "linux", ["--use-angle=gl-egl"], environ={}, mesa_egl=True) == [
        "--ignore-gpu-blocklist"]
    assert gpu_backend_args("linux", False, "linux", ["--use-angle=gl", "--ignore-gpu-blocklist"], environ=env) == []
    assert gpu_backend_args("linux", True, "linux", ["--use-angle=gl"], environ=env) == []  # headed has it already
    assert gpu_backend_args("linux", False, "linux", ["--ignore-gpu-blocklist"], environ=env, mesa_egl=False) == [
        "--use-angle=gl"]
    assert gpu_backend_args("linux", False, "linux", ["--use-angle=swiftshader"], environ={}, mesa_egl=True) == [
        "--ignore-gpu-blocklist"]
    assert gpu_backend_args("linux", False, "linux", ["--ignore-gpu-blocklist"], environ={}, mesa_egl=True) == [
        "--use-angle=gl-egl"]
    assert gpu_backend_args("windows", False, "linux", environ={}, mesa_egl=True) == ["--use-angle=swiftshader-webgl"]
    assert gpu_backend_args("windows", True, "win32") == []
    assert gpu_backend_args("windows", True, "darwin") == []
    assert gpu_backend_args(None, False, "linux", environ=env) == []        # pass-through: no persona
    assert gpu_backend_args("android", False, "linux", environ=env) == []


def test_x_display_available(monkeypatch):
    _xsock(monkeypatch, True)
    assert x_display_available({"DISPLAY": ":1.0"}) is True
    assert x_display_available({"DISPLAY": "remotehost:0"}) is True
    assert x_display_available({"DISPLAY": ""}) is False
    assert x_display_available({"DISPLAY": ":abc"}) is False


def _libs(root, *names):
    for n in names:
        p = root / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
    return [str(root)]


def test_mesa_egl_needs_libegl_the_mesa_vendor_and_a_software_rasterizer(tmp_path):
    full = ("libEGL.so.1", "libEGL_mesa.so.0", "dri/swrast_dri.so")
    assert mesa_egl_available(_libs(tmp_path / "debian", *full)) is True
    assert mesa_egl_available(_libs(tmp_path / "kms", "libEGL.so.1", "libEGL_mesa.so.0", "dri/kms_swrast_dri.so")) is True
    # Mesa 24.2+ keeps its drivers in libgallium-<version>.so
    assert mesa_egl_available(_libs(tmp_path / "gallium", "libEGL.so.1", "libEGL_mesa.so.0", "libgallium-24.2.8.so")) is True
    # libEGL alone (the slim image before libegl1 shipped it: no WebGL at all under gl-egl), no vendor, no driver
    assert mesa_egl_available(_libs(tmp_path / "nolib", "libEGL_mesa.so.0", "dri/swrast_dri.so")) is False
    assert mesa_egl_available(_libs(tmp_path / "novendor", "libEGL.so.1", "dri/swrast_dri.so")) is False
    assert mesa_egl_available(_libs(tmp_path / "nodriver", "libEGL.so.1", "libEGL_mesa.so.0")) is False
    # the pieces may sit in different directories (multiarch dir + /usr/lib)
    split = _libs(tmp_path / "a", "libEGL.so.1") + _libs(tmp_path / "b", "libEGL_mesa.so.0", "dri/swrast_dri.so")
    assert mesa_egl_available(split) is True
    assert mesa_egl_available([str(tmp_path / "missing")]) is False


# -- gate_engine_switches -----------------------------------------------------------------------

ALL = list(GATED_ENGINE_SWITCHES)


def test_gate_keeps_every_switch_on_new_engine(tmp_path):
    exe = fake_engine(tmp_path, [s[2:] for s in ALL])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        args, notes = gate_engine_switches(exe, ["--foo"] + ALL, quiet=False)
    assert args == ["--foo"] + ALL
    assert notes == []
    assert not caught


def test_gate_drops_r57_noise_style_switches_quietly_on_old_engine(tmp_path):
    both = ["--fingerprint-noise-flat-areas", "--fingerprint-webgl-no-read-margin"]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        args, notes = gate_engine_switches(fake_engine(tmp_path, ["proxy-auth"]), ["--foo", *both], quiet=False)
    assert args == ["--foo"] and notes == [] and not caught
    args, _ = gate_engine_switches(fake_engine(tmp_path, [s[2:] for s in both]), both, quiet=False)
    assert args == both


def test_gate_drops_each_unsupported_switch_with_warning(tmp_path):
    exe = fake_engine(tmp_path, ["proxy-auth"])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        args, notes = gate_engine_switches(exe, [
            "--foo=1", "--transparent-proxy", "--disable-fingerprint-voices"], quiet=False)
    assert args == ["--foo=1"]
    assert len(notes) == 2
    assert len(caught) == 2
    assert "transparent_proxy=True needs engine 152 r22 or newer; this engine ignores it, so it was not applied." in "\n".join(notes)
    assert "fingerprint_voices=False needs engine 152 r22" in "\n".join(notes)


def test_gate_passthrough_on_an_older_engine_warns_once_for_it(tmp_path):
    # ...and not for the voices switch a pass-through launch brings along
    exe = fake_engine(tmp_path, ["proxy-auth"])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        args, notes = gate_engine_switches(exe, [
            "--foo=1", "--transparent-proxy",
            "--disable-fingerprint-voices", "--fingerprint-passthrough"], quiet=False)
    assert args == ["--foo=1"]
    assert len(notes) == 2
    assert len(caught) == 2
    assert "transparent_proxy=True needs engine 152 r22" in "\n".join(notes)
    assert 'fingerprint="off" (pass-through debug mode) needs engine 152 r22' in "\n".join(notes)


def test_gate_drops_third_party_cookie_switches_without_warning(tmp_path):
    # Every launch carries one of them, so a warning would fire on every launch of an old build.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        old, notes = gate_engine_switches(fake_engine(tmp_path, ["proxy-auth"]), [
            "--foo", "--allow-third-party-cookies", "--block-third-party-cookies"], quiet=False)
    assert old == ["--foo"] and notes == [] and not caught
    # r22..r35 know allow but not block (they block by default, so dropping block keeps its meaning).
    r35, _ = gate_engine_switches(fake_engine(tmp_path, ["allow-third-party-cookies"]), [
        "--allow-third-party-cookies", "--block-third-party-cookies"], quiet=True)
    assert r35 == ["--allow-third-party-cookies"]
    r36, _ = gate_engine_switches(fake_engine(tmp_path, ["allow-third-party-cookies", "block-third-party-cookies"]),
                                  ["--block-third-party-cookies"], quiet=True)
    assert r36 == ["--block-third-party-cookies"]


def test_gate_drops_noise_per_profile_with_r60_warning(tmp_path):
    old = fake_engine(tmp_path, ["fingerprint-noise-flat-areas", "transparent-proxy"])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        args, notes = gate_engine_switches(old, [
            "--foo", "--fingerprint-noise-per-profile", "--fingerprint-noise-flat-areas"], quiet=False)
    assert args == ["--foo", "--fingerprint-noise-flat-areas"]
    assert notes == ["clearcote: noise_per_profile=True needs engine r60 or newer; this engine ignores it, "
                     "so it was not applied."]
    assert len(caught) == 1
    # The 152 r22 switches keep their own wording.
    _, notes = gate_engine_switches(fake_engine(tmp_path, []), ["--transparent-proxy"], quiet=True)
    assert "needs engine 152 r22 or newer" in notes[0]
    args, notes = gate_engine_switches(fake_engine(tmp_path, ["fingerprint-noise-per-profile"]),
                                       ["--fingerprint-noise-per-profile"], quiet=False)
    assert args == ["--fingerprint-noise-per-profile"] and notes == []


def test_gate_drops_webgl_noise_before_r70_with_a_warning_naming_r70(tmp_path):
    with pytest.warns(UserWarning) as rec:
        args, notes = gate_engine_switches(fake_engine(tmp_path, ["disable-canvas-noise"]),
                                           ["--foo", "--disable-webgl-noise", "--disable-canvas-noise"], quiet=False)
    assert args == ["--foo", "--disable-canvas-noise"]
    assert notes == ["clearcote: webgl_noise=False needs engine r70 or newer; this engine ignores it, so it was not applied."]
    assert len(rec) == 1
    args, notes = gate_engine_switches(fake_engine(tmp_path, ["disable-webgl-noise"]), ["--disable-webgl-noise"], quiet=False)
    assert args == ["--disable-webgl-noise"] and notes == []


def test_gate_silent_under_quiet_but_reports(tmp_path):
    exe = fake_engine(tmp_path, [])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        args, notes = gate_engine_switches(exe, ["--transparent-proxy"], quiet=True)
    assert args == []
    assert len(notes) == 1
    assert not caught


def test_gate_does_not_mistake_longer_literal(tmp_path):
    exe = fake_engine(tmp_path, ["allow-third-party-cookies-extra", "xtransparent-proxy"])
    args, _ = gate_engine_switches(exe, ["--allow-third-party-cookies", "--transparent-proxy"], quiet=True)
    assert args == []


# -- engine_extras_args -------------------------------------------------------------------------

def test_third_party_cookies_allowed_unless_false():
    assert engine_extras_args() == ["--allow-third-party-cookies"]
    assert engine_extras_args(allow_third_party_cookies=True) == ["--allow-third-party-cookies"]
    assert engine_extras_args(allow_third_party_cookies=False) == ["--block-third-party-cookies"]


def test_transparent_proxy_needs_a_proxy():
    assert "--transparent-proxy" in engine_extras_args(transparent_proxy=True, proxy={"server": "http://p:8080"})
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert "--transparent-proxy" not in engine_extras_args(transparent_proxy=True, proxy=None)
    assert any("no effect without a proxy" in str(w.message) for w in caught)


# -- pass-through ---------------------------------------------------------------------------------

@pytest.mark.parametrize("v", ["off", "OFF", " off ", "Off", False])
def test_recognises_passthrough(v):
    assert is_fingerprint_passthrough(v) is True


# Only "off" / False: 0, "0", "no", "false", "disable(d)" are ordinary seeds, so an identity keyed by
# such a value never silently loses its persona.
@pytest.mark.parametrize("v", ["seed-1", "offline", "0x1", "", 1, 0, "0", "no", "false", "disable",
                               "disabled", None, True])
def test_not_passthrough(v):
    assert is_fingerprint_passthrough(v) is False


def test_passthrough_emits_no_persona_switches():
    args = fingerprint_args({"fingerprint": "off", "platform": "windows", "brand": "Edge",
                             "gpu_vendor": "X", "light_stealth": True})
    # the two switches that show the host's own GPU and voices are not persona switches (see test_passthrough.py)
    assert args == ["--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices"]
    assert not any(a.startswith("--fingerprint=") for a in args)


def test_passthrough_keeps_only_explicit_locale_network():
    assert fingerprint_args({"fingerprint": "off", "timezone": "Europe/Berlin",
                             "accept_language": "de-DE,de;q=0.9", "webrtc_ip": "1.2.3.4"}) == [
        "--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices",
        "--timezone=Europe/Berlin", "--accept-lang=de-DE,de", "--lang=de", "--webrtc-ip=1.2.3.4"]


def test_passthrough_adds_no_coherence_defaults():
    joined = " ".join(fingerprint_args({"fingerprint": "off"}))
    for s in ("accept-lang", "timezone", "fingerprint-platform", "fingerprint-brand"):
        assert s not in joined


# -- fingerprint_voices -------------------------------------------------------------------------

def test_fingerprint_voices_is_a_fingerprint_key():
    assert "fingerprint_voices" in FINGERPRINT_KEYS


def test_fingerprint_voices_false_emits_switch():
    assert "--disable-fingerprint-voices" in fingerprint_args({"fingerprint": "s", "fingerprint_voices": False})
    assert "--disable-fingerprint-voices" not in fingerprint_args({"fingerprint": "s", "fingerprint_voices": True})
    assert "--disable-fingerprint-voices" not in fingerprint_args({"fingerprint": "s"})


# -- release channel (#5) -----------------------------------------------------------------------

def test_release_channel_resolution():
    assert resolve_release_channel(None, {}) == "stable"
    assert resolve_release_channel(None, {"CLEARCOTE_RELEASE_CHANNEL": "preview"}) == "preview"
    assert resolve_release_channel("stable", {"CLEARCOTE_RELEASE_CHANNEL": "preview"}) == "stable"
    assert resolve_release_channel(" Preview ", {}) == "preview"
    with pytest.raises(ValueError, match="Unknown release channel 'beta'"):
        resolve_release_channel("beta", {})


def test_pro_download_url_channel_only_for_preview():
    assert pro_download_url("https://x.test/", "linux") == "https://x.test/api/v1/download/pro?platform=linux"
    assert pro_download_url("https://x.test", "windows", "152", "stable") == \
        "https://x.test/api/v1/download/pro?platform=windows&version=152"
    assert pro_download_url("https://x.test", "windows", "152.0.7977.82-r21", "preview") == \
        "https://x.test/api/v1/download/pro?platform=windows&version=152.0.7977.82-r21&channel=preview"


def test_pro_ensure_binary_sends_channel(monkeypatch):
    import json
    import urllib.request

    from clearcote import download as _unused  # noqa: F401
    dl = sys.modules["clearcote.download"]
    seen = []

    class Resp:
        def __init__(self, body):
            self._b = body

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return Resp(json.dumps({"tag": "pro-x", "url": None}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="not currently available"):
        dl.pro_ensure_binary("k", api_base="https://x.test", release_channel="preview")
    with pytest.raises(RuntimeError):
        dl.pro_ensure_binary("k", api_base="https://x.test")
    assert seen == ["https://x.test/api/v1/download/pro?platform=linux&channel=preview",
                    "https://x.test/api/v1/download/pro?platform=linux"]


# -- serve as root (#9) -------------------------------------------------------------------------

def test_serve_needs_no_sandbox():
    assert serve_needs_no_sandbox("linux", 0, []) is True
    assert serve_needs_no_sandbox("linux", 1000, []) is False
    assert serve_needs_no_sandbox("linux", 0, ["--no-sandbox"]) is False
    assert serve_needs_no_sandbox("win32", None, []) is False


SUID_ABORT = ("[61:61:FATAL:setuid_sandbox_host.cc(166)] The SUID sandbox helper binary was found, but is not "
              "configured correctly. Rather than run without sandboxing I'm aborting now.")


def test_serve_sandbox_retry():
    # A normal user whose sandbox cannot start (Docker's default seccomp profile, user namespaces off).
    assert serve_sandbox_retry("linux", [], SUID_ABORT) is True
    assert serve_sandbox_retry("linux", [], "No usable sandbox! Update your kernel") is True
    assert serve_sandbox_retry("linux", [], "Failed to move to new namespace: errno = 1") is True
    # Anything else that kills the browser is reported, not retried.
    assert serve_sandbox_retry("linux", [], "error while loading shared libraries: libnss3.so") is False
    assert serve_sandbox_retry("linux", [], "") is False
    # The caller's own --no-sandbox, and other systems, never retry.
    assert serve_sandbox_retry("linux", ["--no-sandbox"], SUID_ABORT) is False
    assert serve_sandbox_retry("win32", [], SUID_ABORT) is False
    assert serve_sandbox_retry("darwin", [], SUID_ABORT) is False


# -- serve: the "unsupported command-line flag" infobar ------------------------------------------

def test_serve_infobar_args_headless_always_disables_infobars_once():
    assert serve_infobar_args(True, []) == ["--disable-infobars"]
    assert serve_infobar_args(True, ["--no-sandbox"]) == ["--disable-infobars"]
    assert serve_infobar_args(True, ["--disable-infobars"]) == []


def test_serve_infobar_args_headed_test_type_only_with_no_sandbox_and_once():
    assert serve_infobar_args(False, []) == []
    assert serve_infobar_args(False, ["--ignore-certificate-errors"]) == []
    assert serve_infobar_args(False, ["--no-sandbox"]) == ["--test-type"]
    assert serve_infobar_args(False, ["--no-sandbox", "--test-type=browser"]) == []


@pytest.fixture
def served_line(monkeypatch, tmp_path):
    """serve() up to a stand-in browser process: the engine command line it spawns."""
    import clearcote._geometry as _geometry
    import clearcote._serve as _serve
    home = tmp_path / "home"
    home.mkdir()
    for k in ("HOME", "USERPROFILE"):  # no licence on this machine may select PRO or take a lease
        monkeypatch.setenv(k, str(home))
    for k in ("CLEARCOTE_LICENSE_KEY", "CLEARCOTE_BINARY"):
        monkeypatch.delenv(k, raising=False)
    exe = fake_engine(tmp_path, NEW)
    monkeypatch.setattr(clearcote, "_resolve_binary", lambda *a, **k: exe)
    monkeypatch.setattr(clearcote, "_guard", lambda exe: None)
    monkeypatch.setattr(_geometry, "fit_served_window", lambda *a, **k: None)
    monkeypatch.setattr(_serve.urllib.request, "urlopen", lambda *a, **k: None)  # the endpoint is "up"
    lines = []

    class Proc:
        pid = 4242

        def __init__(self, cmd, **_kw):
            lines.append(cmd)

        def poll(self):
            return None

        def terminate(self):
            pass

        def kill(self):  # close() falls back to it when a browser outlives terminate()
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(_serve.subprocess, "Popen", Proc)

    def run(**kwargs):
        clearcote.serve(quiet=True, user_data_dir=str(tmp_path / "udd"), **kwargs).close()
        return lines[-1]
    return run


def test_serve_headless_puts_disable_infobars_on_the_engine_command_line(served_line):
    for args in ([], ["--no-sandbox"]):
        line = served_line(args=args)
        assert line.count("--disable-infobars") == 1, line
        assert not any(a.startswith("--test-type") for a in line), line


def test_serve_headed_puts_test_type_on_the_command_line_only_with_no_sandbox(served_line):
    # As root on Linux serve() adds --no-sandbox itself, and --test-type comes with it.
    as_root = serve_needs_no_sandbox(sys.platform, getattr(os, "getuid", lambda: None)(), [])
    line = served_line(headless=False)
    assert line.count("--test-type") == (1 if as_root else 0), line
    assert "--disable-infobars" not in line, line
    assert served_line(headless=False, args=["--no-sandbox"]).count("--test-type") == 1


@pytest.fixture
def served_attempts(monkeypatch, tmp_path):
    """serve() against stand-in browsers that each exit at once with the given stderr (None: one that
    runs and answers on its CDP endpoint). Returns run(*behaviours) -> (spawned command lines, error)."""
    import io as _io
    import clearcote._geometry as _geometry
    import clearcote._launchopts as _launchopts
    import clearcote._serve as _serve
    home = tmp_path / "home"
    home.mkdir()
    for k in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(k, str(home))
    for k in ("CLEARCOTE_LICENSE_KEY", "CLEARCOTE_BINARY"):
        monkeypatch.delenv(k, raising=False)
    exe = fake_engine(tmp_path, NEW)
    monkeypatch.setattr(clearcote, "_resolve_binary", lambda *a, **k: exe)
    monkeypatch.setattr(clearcote, "_guard", lambda exe: None)
    monkeypatch.setattr(_geometry, "fit_served_window", lambda *a, **k: None)
    monkeypatch.setattr(_serve.urllib.request, "urlopen", lambda *a, **k: None)  # a running browser answers
    # A normal user on a Linux host, whatever runs the suite.
    monkeypatch.setattr(_launchopts, "serve_needs_no_sandbox", lambda *a, **k: False)
    real_retry = _launchopts.serve_sandbox_retry
    monkeypatch.setattr(_launchopts, "serve_sandbox_retry", lambda _p, args, tail: real_retry("linux", args, tail))
    lines, plan = [], []

    class Proc:
        pid = 4242

        def __init__(self, cmd, **_kw):
            browser = any(str(c).startswith("--remote-debugging-port=") for c in cmd)
            if browser:  # serve() also runs the binary for probes: only the browser starts are scripted
                lines.append(cmd)
            self._stderr = plan.pop(0) if browser else None
            self.returncode = None if self._stderr is None else 1
            self.stderr = _io.BytesIO((self._stderr or "").encode())

        def poll(self):
            return self.returncode

        def terminate(self):
            pass

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(_serve.subprocess, "Popen", Proc)

    def run(*behaviours):
        plan[:] = list(behaviours)
        try:
            clearcote.serve(quiet=True, user_data_dir=str(tmp_path / "udd"), ready_timeout=5).close()
            return lines, None
        except RuntimeError as exc:
            return lines, str(exc)
    return run


def test_serve_retries_without_the_sandbox_when_it_cannot_start(served_attempts):
    lines, error = served_attempts(SUID_ABORT, None)
    assert error is None
    assert len(lines) == 2
    assert "--no-sandbox" not in lines[0] and lines[1].count("--no-sandbox") == 1
    # Headless: the infobar switch stays exactly once on the second command line too.
    assert lines[1].count("--disable-infobars") == 1


def test_serve_reports_the_browser_exit_instead_of_a_timeout(served_attempts):
    lines, error = served_attempts("chrome: error while loading shared libraries: libnss3.so")
    assert len(lines) == 1  # not a sandbox failure: no second start
    assert "exited with code 1" in error and "libnss3.so" in error and "did not come up" not in error


def test_serve_gives_up_when_the_retry_fails_too(served_attempts):
    lines, error = served_attempts(SUID_ABORT, "Trace/breakpoint trap")
    assert len(lines) == 2
    assert "exited with code 1" in error and "Trace/breakpoint trap" in error


# -- end to end through _prepare (the real arg assembly both launch paths and serve use) ----------

@pytest.fixture
def prepared(monkeypatch, tmp_path):
    # The WebGL backend choice reads the host (X display, Mesa's EGL) and has its own tests above;
    # keep these end-to-end ones the same on every host. A test can patch either back on.
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr("clearcote._launchopts.mesa_egl_available", lambda *a, **k: False)

    def run(switches, **kwargs):
        exe = fake_engine(tmp_path, switches)
        monkeypatch.setattr(clearcote, "_resolve_binary", lambda *a, **k: exe)
        monkeypatch.setattr(clearcote, "_guard", lambda exe: None)
        kwargs.setdefault("quiet", True)
        return clearcote._prepare(dict(kwargs))
    return run


# A 154 r36+ engine: every gated switch, both cookie switches, proxy auth.
NEW = [s[2:] for s in ALL] + [s[2:] for s in QUIET_GATED_ENGINE_SWITCHES] + ["proxy-auth"]


def test_prepare_defaults_ignore_args_and_gpu_blocklist(prepared):
    _exe, args, pw, *_ = prepared(NEW, headless=True)
    assert pw["ignore_default_args"] == ["--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle"]
    assert ("--ignore-gpu-blocklist" in args) == (sys.platform == "win32")
    _exe, args, pw, *_ = prepared(NEW, headless=False)
    assert "--ignore-gpu-blocklist" in args


def test_prepare_callers_ignore_default_args_win(prepared):
    _exe, _args, pw, *_ = prepared(NEW, ignore_default_args=["--enable-automation"])
    assert pw["ignore_default_args"] == ["--enable-automation"]


def test_prepare_serve_headed_flag(prepared, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    _exe, args, *_ = prepared(NEW, _cc_headed=True)
    assert "--ignore-gpu-blocklist" in args
    _exe, args, *_ = prepared(NEW, _cc_headed=False)
    assert "--ignore-gpu-blocklist" not in args


def test_prepare_headless_linux_claim_renders_through_mesa_egl_without_a_display(prepared, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("clearcote._launchopts.mesa_egl_available", lambda *a, **k: True)
    _exe, args, *_ = prepared(NEW, headless=True, platform="linux")
    assert "--use-angle=gl-egl" in args and "--ignore-gpu-blocklist" in args
    _exe, args, *_ = prepared(NEW, headless=True, platform="windows")
    assert "--use-angle=swiftshader-webgl" in args and "--use-angle=gl-egl" not in args
    _exe, args, *_ = prepared(NEW, headless=True, fingerprint="off")  # pass-through: no persona to match
    assert not any(a.startswith("--use-angle=") for a in args)


def test_prepare_passthrough_and_extras_on_new_engine(prepared):
    _exe, args, pw, *_ = prepared(NEW, fingerprint="off", platform="macos", fingerprint_voices=False,
                                  allow_third_party_cookies=True, transparent_proxy=True,
                                  proxy={"server": "http://127.0.0.1:3128"}, license_through_proxy=True,
                                  release_channel="preview")
    assert "--fingerprint-passthrough" in args
    assert not any(a.startswith("--fingerprint=") or a.startswith("--fingerprint-platform") for a in args)
    assert "--allow-third-party-cookies" in args and "--transparent-proxy" in args
    for leaked in ("allow_third_party_cookies", "transparent_proxy", "license_through_proxy", "release_channel"):
        assert leaked not in pw


def test_prepare_old_engine_drops_new_switches(prepared):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _exe, args, *_ = prepared(["proxy-auth"], fingerprint="off", fingerprint_voices=False,
                                  allow_third_party_cookies=True, quiet=False)
    assert not any(a in args for a in ALL)
    # passthrough only: the cookie switch is dropped quietly (it is sent on every launch now)
    assert sum("needs engine 152 r22" in str(w.message) for w in caught) == 1


def test_prepare_passthrough_skips_auto_profile(prepared, monkeypatch):
    called = []
    monkeypatch.setattr(clearcote, "_apply_auto_profile", lambda *a, **k: called.append(1))
    prepared(NEW, fingerprint="off", profile="auto")
    assert called == []


def test_launch_persistent_context_default_ignore_args(monkeypatch, tmp_path):
    captured = {}

    class Ctx:
        pages = []

        def on(self, *a):
            pass

    class Chromium:
        def launch_persistent_context(self, udd, **kw):
            captured.update(kw)
            return Ctx()

    class PW:
        chromium = Chromium()

    monkeypatch.setattr(clearcote, "_playwright", lambda: PW())
    monkeypatch.setattr(clearcote, "install_humanize_on_context", lambda *a, **k: None)
    monkeypatch.setattr(clearcote, "_prepare",
                        lambda kw: ("chrome", [], dict(kw), False, False, None))
    monkeypatch.setattr(clearcote, "apply_headless_geometry", lambda *a, **k: None)
    clearcote.launch_persistent_context(str(tmp_path / "udd"), quiet=True)  # it seeds the profile: not the cwd
    assert captured["ignore_default_args"] == ["--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle"]


async def test_async_launch_persistent_context_default_ignore_args(monkeypatch, tmp_path):
    from clearcote import async_api
    seen = {}

    def fake_prepare(kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(async_api, "_prepare", fake_prepare)
    with pytest.raises(RuntimeError, match="stop here"):
        await async_api.launch_persistent_context(str(tmp_path / "udd"), quiet=True)
    assert seen["ignore_default_args"] == ["--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle"]


def test_release_channel_reaches_every_pro_download_path(monkeypatch):
    dl = sys.modules["clearcote.download"]
    seen = []
    monkeypatch.delenv("CLEARCOTE_BINARY", raising=False)
    monkeypatch.delenv("CLEARCOTE_BROWSER_VERSION", raising=False)
    monkeypatch.setattr(dl, "pro_ensure_binary",
                        lambda key, **kw: seen.append((kw.get("version"), kw.get("release_channel"))) or "exe")
    monkeypatch.setattr(dl, "resolve_version", lambda sel, has_license=False, quiet=False: ("pro", "152"))
    pro = ("cc_lic_x", None)
    clearcote._resolve_binary(None, pro=pro, release_channel="preview")                   # pinned PRO
    clearcote._resolve_binary(None, pro=pro, version="r22", release_channel="preview")    # revision pin
    clearcote._resolve_binary(None, pro=pro, version="152", release_channel="preview")    # catalog pin
    assert seen == [(None, "preview"), ("r22", "preview"), ("152", "preview")]
    with pytest.raises(ValueError, match="Unknown release channel"):
        clearcote._resolve_binary(None, pro=pro, version="152", release_channel="beta")


# -- Playwright's --disable-features (2026-10-06) ------------------------------------------------
# Playwright disables ThirdPartyStoragePartitioning. Measured on r30 vs genuine Chrome 154: a
# cross-site iframe then read the top-level site's storage, or got a SecurityError from localStorage
# with third-party cookies blocked -- genuine gives it an empty partition either way.

def _enabled_features(args):
    out = []
    for a in args:
        if a.startswith("--enable-features="):
            out += a.split("=", 1)[1].split(",")
    return out


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_launch_enables_fedcm_as_stock_chrome_has_it(prepared, platform):
    _exe, args, _pw, *_ = prepared(NEW, fingerprint="s1", platform=platform, headless=True)
    assert len([a for a in args if a.startswith("--enable-features=")]) == 1
    assert "FedCm" in _enabled_features(args)


def test_launch_leaves_fedcm_off_when_the_caller_disables_it(prepared):
    _exe, args, _pw, *_ = prepared(NEW, fingerprint="s1", platform="windows", headless=True,
                                   args=["--disable-features=FedCm"])
    assert "FedCm" not in _enabled_features(args)
    assert "FedCm" in _only_disable_features(args)


def _only_disable_features(args):
    found = [a for a in args if a.startswith("--disable-features=")]
    assert len(found) == 1, found
    return found[0].split("=", 1)[1].split(",")


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_launch_replaces_playwrights_list_without_partitioning(prepared, platform):
    _exe, args, _pw, *_ = prepared(NEW, fingerprint="s1", platform=platform, headless=True)
    feats = _only_disable_features(args)
    for f in ("ThirdPartyStoragePartitioning", "AcceptCHFrame", "HttpsUpgrades"):
        assert f not in feats, f  # what a page or a server can observe stays as in genuine Chrome
    # Playwright's stability/UI entries stay off on every claim (a Linux claim used to drop them all,
    # because its own --disable-features=WebBluetooth replaced Playwright's whole list). Which entries
    # Playwright disables varies by release (1.63 dropped RenderDocument): check the installed one's.
    from clearcote._launchopts import (PAGE_VISIBLE_PLAYWRIGHT_FEATURES, PLAYWRIGHT_DISABLED_FEATURES,
                                       installed_playwright_disabled_features)
    playwrights = installed_playwright_disabled_features() or PLAYWRIGHT_DISABLED_FEATURES
    kept = [f for f in playwrights if f not in PAGE_VISIBLE_PLAYWRIGHT_FEATURES]
    assert "PaintHolding" in kept
    assert "MediaRouter" not in feats
    for f in kept:
        assert f in feats, f
    assert ("WebBluetooth" in feats) == (platform == "linux")


def test_cors_restart_feature_is_re_enabled():
    # Off, a same-origin request in a cross-site iframe sends Sec-Fetch-Storage-Access: active, which
    # genuine Chrome omits (measured 2026-10-28 on Chrome 156 launched plainly vs by Playwright 1.64.1).
    from clearcote._launchopts import playwright_feature_override_args
    args = playwright_feature_override_args(
        playwright_features=("PaintHolding", "AvoidCorsURLLoaderRestartOnRedirect", "Translate"),
        screenshot_surface=False)
    assert args == ["--disable-features=PaintHolding,Translate"]


def test_optimization_hints_is_re_enabled():
    # Off, the built-in AI APIs answer availability() "unavailable", where genuine Chrome answers
    # "downloadable" (measured 2026-10-29 on Chrome 156 launched plainly vs by Playwright).
    from clearcote._launchopts import playwright_feature_override_args
    args = playwright_feature_override_args(
        playwright_features=("PaintHolding", "OptimizationHints", "Translate"),
        screenshot_surface=False)
    assert args == ["--disable-features=PaintHolding,Translate"]


def test_media_router_is_re_enabled():
    # Off, PresentationRequest(["cast:"]).reconnect() rejects "Error joining route: No matching route"
    # where genuine Chrome says "Route not found"; fingerprint.com reports bot "bad" (chromium_automation)
    # (measured 2026-11-01 on r56 and Chrome 156).
    from clearcote._launchopts import playwright_feature_override_args
    args = playwright_feature_override_args(
        playwright_features=("DialMediaRouteProvider", "MediaRouter", "Translate"),
        screenshot_surface=False)
    assert args == ["--disable-features=DialMediaRouteProvider,Translate"]


def test_the_users_own_disable_features_are_kept(prepared):
    _exe, args, _pw, *_ = prepared(NEW, fingerprint="s1", headless=True,
                                   args=["--disable-features=Foo,ThirdPartyStoragePartitioning"])
    feats = _only_disable_features(args)
    assert "Foo" in feats and "ThirdPartyStoragePartitioning" in feats  # asked for explicitly


def test_no_copy_of_playwrights_list_when_the_caller_dropped_it(prepared):
    from clearcote._launchopts import PLAYWRIGHT_DISABLED_FEATURES, installed_playwright_disabled_features
    exact = "--disable-features=" + ",".join(installed_playwright_disabled_features()
                                              or PLAYWRIGHT_DISABLED_FEATURES)
    for ignore in (True, [exact]):
        _exe, args, _pw, *_ = prepared(NEW, headless=True, ignore_default_args=ignore)
        assert not any("PaintHolding" in a for a in args), args
    # a different --disable-features value does NOT remove Playwright's list (exact match only)
    _exe, args, _pw, *_ = prepared(NEW, headless=True, ignore_default_args=["--disable-features=X"])
    assert "PaintHolding" in _only_disable_features(args)


def test_serve_never_carries_playwrights_list(served_line):
    line = served_line()
    assert not any("HttpsUpgrades" in a or "ThirdPartyStoragePartitioning" in a for a in line), line


def test_prepare_software_webgpu_only_on_an_engine_that_dresses_the_adapter(prepared, monkeypatch):
    # The fake engine's path carries no PRO revision, so the r48 marker switch is what admits it.
    monkeypatch.setattr(sys, "platform", "linux")
    three = ["--use-webgpu-adapter=swiftshader", "--enable-unsafe-webgpu", "--enable-unsafe-swiftshader"]
    _exe, args, *_ = prepared(NEW + ["fingerprint-software-webgpu"], headless=True, platform="windows")
    assert [a for a in args if a in three] == three
    _exe, args, *_ = prepared(NEW + ["fingerprint-software-webgpu"], headless=True, platform="macos")
    assert [a for a in args if a in three] == three
    _exe, args, *_ = prepared(NEW, headless=True, platform="windows")  # r46 and older: nothing
    assert not any(a in three for a in args)
    _exe, args, *_ = prepared(NEW + ["fingerprint-software-webgpu"], headless=True, platform="linux")
    assert not any(a in three for a in args)
    _exe, args, *_ = prepared(NEW + ["fingerprint-software-webgpu"], headless=True, fingerprint="off")
    assert not any(a in three for a in args)
    # A caller's ignore_default_args that keeps Playwright's own --enable-unsafe-swiftshader: not added again
    _exe, args, *_ = prepared(NEW + ["fingerprint-software-webgpu"], headless=True, platform="windows",
                              ignore_default_args=["--enable-automation"])
    assert [a for a in args if a in three] == three[:2]
    _exe, args, *_ = prepared(NEW + ["fingerprint-software-webgpu"], headless=True, platform="windows",
                              args=["--enable-unsafe-webgpu"])
    assert args.count("--enable-unsafe-webgpu") == 1 and "--use-webgpu-adapter=swiftshader" in args
