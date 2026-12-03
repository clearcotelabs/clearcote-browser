import base64
import gzip
import json

from clearcote import _fingerprint
from clearcote._fingerprint import (
    FINGERPRINT_KEYS,
    clean_accept_language,
    encode_profile,
    fingerprint_args,
)


def test_default_persona_on_windows_host(monkeypatch):
    # On a Windows host the default persona is Windows + Google Chrome; the defaults keep
    # navigator.platform and the UA-CH brand coherent. A coherent Accept-Language is always emitted
    # (en-US,en) and --lang pins the UI/ICU locale so Intl matches navigator.language.
    monkeypatch.setattr(_fingerprint.sys, "platform", "win32")
    assert fingerprint_args({}) == [
        "--fingerprint-platform=windows",
        "--fingerprint-brand=chrome",
        "--accept-lang=en-US,en",
        "--lang=en-US",
        "--timezone=America/New_York",
    ]


def test_default_persona_on_linux_host(monkeypatch):
    # On a Linux host the default persona is Linux — coherent with the Linux binary the SDK ships
    # (its GPU/voices/audio-device values are Linux-native under --fingerprint-platform=linux).
    monkeypatch.setattr(_fingerprint.sys, "platform", "linux")
    assert fingerprint_args({}) == [
        "--fingerprint-platform=linux",
        "--fingerprint-brand=chrome",
        "--accept-lang=en-US,en",
        "--lang=en-US",
        "--timezone=America/New_York",
    ]


def test_lang_derived_from_primary_accept_language():
    # Intl/locale coherence: --lang = the primary Accept-Language tag.
    # --lang is the UI locale Chrome resolves from the first tag (Intl is "fr", not "fr-FR")
    assert "--lang=fr" in fingerprint_args({"accept_language": "fr-FR,fr"})
    assert "--lang=de" in fingerprint_args({"accept_language": "de-DE,de;q=0.7,en;q=0.3"})


def test_default_timezone_is_locale_coherent():
    # A server/container run shouldn't leak the host's UTC while navigator.language says en-US:
    # the default timezone is derived from the persona locale, and geoip / explicit timezone win.
    from clearcote._fingerprint import _default_timezone

    assert _default_timezone("en-US") == "America/New_York"
    assert _default_timezone("de-DE") == "Europe/Berlin"
    assert _default_timezone("ja-JP") == "Asia/Tokyo"
    assert _default_timezone("en-ZA") == "Africa/Johannesburg"
    assert _default_timezone("en-JM") == "America/New_York"  # en-* subtag fallback -> the en default
    assert _default_timezone("xx-YY") == "America/New_York"  # ultimate fallback
    assert "--timezone=Europe/Paris" in fingerprint_args({"accept_language": "fr-FR,fr"})
    # an explicit timezone always wins over the locale default
    tz = [a for a in fingerprint_args({"timezone": "Asia/Dubai"}) if a.startswith("--timezone=")]
    assert tz == ["--timezone=Asia/Dubai"]


def test_maps_every_option():
    args = fingerprint_args({
        "fingerprint": "seed-1",
        "platform": "windows",
        "platform_version": "10.0.0",
        "brand": "Edge",
        "brand_version": "149",
        "gpu_vendor": "Google Inc.",
        "gpu_renderer": "ANGLE (Intel)",
        "hardware_concurrency": 8,
        "location": "40.7,-74.0",
        "timezone": "America/New_York",
        "webrtc_ip": "1.2.3.4",
    })
    for expected in (
        "--fingerprint=seed-1",
        "--fingerprint-platform=windows",
        "--fingerprint-platform-version=10.0.0",
        "--fingerprint-brand=Edge",
        "--fingerprint-brand-version=149",
        "--fingerprint-gpu-vendor=Google Inc.",
        "--fingerprint-gpu-renderer=ANGLE (Intel)",
        "--fingerprint-hardware-concurrency=8",
        "--fingerprint-location=40.7,-74.0",
        "--timezone=America/New_York",
        "--webrtc-ip=1.2.3.4",
    ):
        assert expected in args


def test_tls_profile_match_persona_follows_brand_version():
    # Default tls_profile="match-persona" makes the TLS ClientHello follow the persona's claimed
    # Chrome major (from brand_version). With no brand_version the persona claims the browser's
    # native version, so nothing is emitted (native TLS).
    assert "--fingerprint-tls-profile=chrome-120" in fingerprint_args(
        {"brand_version": "120.0.6099.109"}
    )
    assert not any(
        a.startswith("--fingerprint-tls-profile") for a in fingerprint_args({})
    )


def test_tls_profile_explicit_and_off():
    assert "--fingerprint-tls-profile=chrome-124" in fingerprint_args({"tls_profile": "chrome-124"})
    assert "--fingerprint-tls-profile=chrome-118" in fingerprint_args({"tls_profile": 118})
    for off in ("native", "off"):
        assert not any(
            a.startswith("--fingerprint-tls-profile")
            for a in fingerprint_args({"tls_profile": off, "brand_version": "120"})
        )
    # An unrecognized value resolves to native (never break the handshake).
    assert not any(
        a.startswith("--fingerprint-tls-profile")
        for a in fingerprint_args({"tls_profile": "firefox-121"})
    )


def test_resolve_tls_profile_unit():
    from clearcote._fingerprint import resolve_tls_profile

    assert resolve_tls_profile("match-persona", {"brand_version": "131.0.1"}) == "chrome-131"
    assert resolve_tls_profile("auto", {}) is None
    assert resolve_tls_profile(None, {}) is None
    assert resolve_tls_profile("chrome-120", {}) == "chrome-120"
    assert resolve_tls_profile(125, {}) == "chrome-125"
    assert resolve_tls_profile("off", {"brand_version": "120"}) is None
    assert resolve_tls_profile("garbage", {}) is None


def test_clean_accept_language():
    assert clean_accept_language("en-US, en ;q=0.8, , fr") == "en-US,en,fr"
    assert clean_accept_language("de-DE,de;q=0.7,en;q=0.3") == "de-DE,de,en"
    assert clean_accept_language("") == ""
    assert "--accept-lang=en-US,en" in fingerprint_args({"accept_language": "en-US,en;q=0.9"})


def test_disable_gpu_only_when_true():
    assert "--disable-gpu-fingerprint" in fingerprint_args({"disable_gpu_fingerprint": True})
    assert "--disable-gpu-fingerprint" not in fingerprint_args({"disable_gpu_fingerprint": False})


def test_noise_disabled_only_when_false():
    assert "--disable-fingerprint-noise" in fingerprint_args({"fingerprint_noise": False})
    assert "--disable-fingerprint-noise" not in fingerprint_args({"fingerprint_noise": True})
    assert "--disable-fingerprint-noise" not in fingerprint_args({})


def test_independent_gpu_string_and_canvas_noise_toggles():
    """The r12 halves emit only on an explicit False, and only their own switch.

    The point of these two is that they do strictly LESS than the bundles they were split out
    of, so the test that matters is the negative one: neither may pull in the wide flag, and
    neither may emit the other's.
    """
    assert "--disable-gpu-string-spoof" in fingerprint_args({"gpu_string_spoof": False})
    assert "--disable-gpu-string-spoof" not in fingerprint_args({"gpu_string_spoof": True})
    assert "--disable-gpu-string-spoof" not in fingerprint_args({})

    assert "--disable-canvas-noise" in fingerprint_args({"canvas_noise": False})
    assert "--disable-canvas-noise" not in fingerprint_args({"canvas_noise": True})
    assert "--disable-canvas-noise" not in fingerprint_args({})

    # Independence: neither narrow switch drags in the other, nor either bundle.
    gpu_only = fingerprint_args({"gpu_string_spoof": False})
    assert "--disable-canvas-noise" not in gpu_only
    assert "--disable-gpu-fingerprint" not in gpu_only
    assert "--disable-fingerprint-noise" not in gpu_only

    canvas_only = fingerprint_args({"canvas_noise": False})
    assert "--disable-gpu-string-spoof" not in canvas_only
    assert "--disable-gpu-fingerprint" not in canvas_only
    assert "--disable-fingerprint-noise" not in canvas_only

    # Absence is byte-identical to before the options existed.
    assert fingerprint_args({"gpu_string_spoof": True, "canvas_noise": True}) == fingerprint_args({})


def test_r57_noise_style_options():
    assert "--fingerprint-noise-flat-areas" in fingerprint_args({"flat_area_noise": True})
    assert "--fingerprint-webgl-no-read-margin" in fingerprint_args({"webgl_read_margin": False})
    # True == 1 in Python: only a real True turns flat-area noise on, and the defaults add nothing.
    assert "--fingerprint-noise-flat-areas" not in fingerprint_args({"flat_area_noise": 1})
    assert fingerprint_args({"flat_area_noise": False, "webgl_read_margin": True}) == fingerprint_args({})


def test_webgl_noise_off_is_its_own_switch():
    assert "--disable-webgl-noise" in fingerprint_args({"webgl_noise": False})
    # Only a real False turns it off (0 is not False), and the default adds nothing.
    assert "--disable-webgl-noise" not in fingerprint_args({"webgl_noise": 0})
    assert fingerprint_args({"webgl_noise": True}) == fingerprint_args({})
    # Independent of the canvas half and of the wide switch.
    only = fingerprint_args({"webgl_noise": False})
    assert "--disable-canvas-noise" not in only and "--disable-fingerprint-noise" not in only


def test_noise_per_profile_option():
    assert "--fingerprint-noise-per-profile" in fingerprint_args({"noise_per_profile": True})
    assert "--fingerprint-noise-per-profile" not in fingerprint_args({})
    # Only a real True turns it on (True == 1 in Python).
    assert "--fingerprint-noise-per-profile" not in fingerprint_args({"noise_per_profile": 1})
    assert fingerprint_args({"noise_per_profile": False}) == fingerprint_args({})


def test_skips_empty_and_none():
    args = fingerprint_args({"fingerprint": "", "timezone": None, "gpu_vendor": ""})
    assert not any(a.startswith("--fingerprint=") for a in args)
    assert not any(a.startswith("--fingerprint-gpu-vendor=") for a in args)
    # timezone is special-cased: an unset/empty timezone now falls back to the locale default
    # (no host-UTC leak), rather than being skipped.
    assert "--timezone=America/New_York" in args


def test_profile_roundtrip_dict_and_string():
    profile = {"navigator": {"userAgent": "Mozilla/5.0 …"}, "screen": {"width": 1920}}
    flag = next(a for a in fingerprint_args({"fingerprint_profile": profile}) if a.startswith("--fingerprint-profile="))
    b64 = flag.split("=", 1)[1]
    assert json.loads(gzip.decompress(base64.b64decode(b64))) == profile

    raw = '{"a":1}'
    assert gzip.decompress(base64.b64decode(encode_profile(raw))).decode() == raw


def test_fingerprint_keys_cover_known_options():
    for k in ("fingerprint", "platform", "brand", "timezone", "webrtc_ip",
              "fingerprint_noise", "fingerprint_profile"):
        assert k in FINGERPRINT_KEYS


def test_android_persona_emits_platform_and_phone_window():
    # platform="android" is a best-effort mobile persona; it must forward the platform switch and
    # auto-set a phone window-size (the mobile viewport needs one).
    args = fingerprint_args({"platform": "android"})
    assert "--fingerprint-platform=android" in args
    assert "--window-size=412,915" in args


def test_window_size_only_for_android():
    # desktop personas never get an auto window-size.
    for plat in ("windows", "linux", "macos"):
        assert not any(a.startswith("--window-size") for a in fingerprint_args({"platform": plat}))


def test_persona_schema_is_opt_in_and_real_gpu_host_is_a_flag():
    # Default: no schema switch, so the engine stays on the frozen schema-1 derivation and a seed's
    # identity never moves under an SDK upgrade.
    none = fingerprint_args({"fingerprint": "seed"})
    assert not any(a.startswith("--fingerprint-schema") for a in none)
    assert "--fingerprint-gpu-backend-real" not in none
    v2 = fingerprint_args({"fingerprint": "seed", "persona_schema": 2, "real_gpu_host": True})
    assert "--fingerprint-schema=2" in v2
    assert "--fingerprint-gpu-backend-real" in v2
    assert "--fingerprint-gpu-backend-real" not in fingerprint_args({"persona_schema": 2, "real_gpu_host": False})
    assert "--fingerprint-schema=5" in fingerprint_args({"persona_schema": 5})
    assert "--fingerprint-schema=7" in fingerprint_args({"persona_schema": 7})


# The engine applies a persona's hardware_concurrency / device_memory only with a --fingerprint seed, so a profile
# on its own sends them as switches (measured 2026-10-31 with r54: without them the real machine's values showed).
_DEVICE = {"hardware_concurrency": 24, "device_memory": 8, "screen": {"width": 1920, "height": 1080}}


def _hw(args):
    return [a for a in args if a.startswith(("--fingerprint-hardware-concurrency=", "--fingerprint-device-memory="))]


def test_profile_without_seed_sends_its_threads_and_memory():
    assert _hw(fingerprint_args({"fingerprint_profile": _DEVICE})) == [
        "--fingerprint-hardware-concurrency=24", "--fingerprint-device-memory=8"]
    assert len(_hw(fingerprint_args({"fingerprint_profile": json.dumps(_DEVICE)}))) == 2


def test_profile_with_seed_leaves_them_to_the_persona():
    assert _hw(fingerprint_args({"fingerprint": "user-1", "fingerprint_profile": _DEVICE})) == []


def test_profile_hardware_caller_wins_and_light_stealth_takes_the_device():
    assert _hw(fingerprint_args({"fingerprint_profile": _DEVICE, "hardware_concurrency": 4})) == [
        "--fingerprint-hardware-concurrency=4", "--fingerprint-device-memory=8"]
    assert _hw(fingerprint_args({"fingerprint": "user-1", "light_stealth": True, "fingerprint_profile": _DEVICE})) == [
        "--fingerprint-hardware-concurrency=24", "--fingerprint-device-memory=8"]


def test_profile_hardware_reads_only_sensible_values():
    assert _hw(fingerprint_args({"fingerprint_profile": {"screen": {}}})) == []
    assert _fingerprint.profile_hardware({"hardware_concurrency": "8", "device_memory": -1}) == {}
    assert _fingerprint.profile_hardware({"hardware_concurrency": 2, "device_memory": 0.5}) == {
        "hardware_concurrency": 2, "device_memory": 0.5}
    assert _fingerprint.profile_hardware("not json") == {}
