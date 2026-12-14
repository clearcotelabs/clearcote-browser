"""Map Clearcote fingerprint kwargs to Chromium command-line switches.

Switch names mirror components/ungoogled/ungoogled_switches.cc
(see patches/000-fingerprint-switches.patch).
"""

import base64
import gzip
import hashlib
import json
import os
import re
import sys

from ._angle_device_id import capture_for_engine
from ._languages import resolve_languages

# kwargs accepted by launch()/launch_persistent_context() that are fingerprint options
# (everything else is passed straight through to Playwright).
FINGERPRINT_KEYS = (
    "fingerprint",
    # False keeps the host machine's real speech-synthesis voices under a persona instead of the
    # persona's voice table (engine 152 r22+).
    "fingerprint_voices",
    "platform",
    "platform_version",
    "brand",
    "brand_version",
    "gpu_vendor",
    "gpu_renderer",
    "hardware_concurrency",
    # clearcote-light-stealth: individual native metadata overrides (no persona machinery).
    "device_memory",
    "screen_width",
    "screen_height",
    "avail_width",
    "avail_height",
    "color_depth",
    "device_pixel_ratio",
    "max_touch_points",
    # real_computer: this computer's screen / touch / display language (_realcomputer.py); consumed by the SDK.
    "real_computer",
    "light_stealth",
    "location",
    "timezone",
    "accept_language",
    "webrtc_ip",
    "webrtc_mdns",
    "disable_gpu_fingerprint",
    "fingerprint_noise",
    # The two INDEPENDENT halves of the bundles above (engine >= Chromium 150 r12).
    "gpu_string_spoof",
    "canvas_noise",
    # r70: WebGL readback noise off on its own (canvas 2D noise stays).
    "webgl_noise",
    # r57 noise style: flat-area noise (r56 style) and the WebGL partial-read margin.
    "flat_area_noise",
    "webgl_read_margin",
    # r60: one canvas/WebGL noise seed per profile instead of per site.
    "noise_per_profile",
    "fingerprint_profile",
    "storage_quota",
    "canvas_bridge",
    "tls_profile",
    # Persona schema version: which derivation a seed gets. Unset = the engine's current default (4 from
    # 154 r37, 3 on r36, 2 on 153 r29 to 154 r35). Pin one to keep identities across upgrades: 1 = the
    # frozen original derivation; 2 = tier-coupled screen/GPU class + RAM-sized heap limit; 3 = schema 2
    # plus a GPU model drawn from a per-vendor pool (154 r36); 4 = schema 3 with the pool re-drawn from
    # real Windows Chrome traffic and Intel or AMD integrated graphics on a host without a GPU vendor
    # (154 r37). A seed's identity under a given schema never changes.
    "persona_schema",
    # Declare that this host renders with a real GPU (or a canvas bridge backs the pixels), so a
    # schema-2 persona may claim a discrete GPU class. Off by default: on a software rasteriser the
    # persona stays on the iGPU claim whatever its tier.
    "real_gpu_host",
)

# kwarg -> switch name (without leading "--"). disable_gpu_fingerprint is a boolean flag,
# handled separately below.
_FLAGS = {
    "fingerprint": "fingerprint",
    "persona_schema": "fingerprint-schema",
    "platform": "fingerprint-platform",
    "platform_version": "fingerprint-platform-version",
    "brand": "fingerprint-brand",
    "brand_version": "fingerprint-brand-version",
    "gpu_vendor": "fingerprint-gpu-vendor",
    "gpu_renderer": "fingerprint-gpu-renderer",
    "hardware_concurrency": "fingerprint-hardware-concurrency",
    # clearcote-light-stealth: direct native-override switches (flag > persona > real).
    "device_memory": "fingerprint-device-memory",
    "screen_width": "fingerprint-screen-width",
    "screen_height": "fingerprint-screen-height",
    "avail_width": "fingerprint-avail-width",
    "avail_height": "fingerprint-avail-height",
    "color_depth": "fingerprint-color-depth",
    "device_pixel_ratio": "fingerprint-device-pixel-ratio",
    "max_touch_points": "fingerprint-max-touch-points",
    "location": "fingerprint-location",
    "timezone": "timezone",
    "webrtc_ip": "webrtc-ip",
    # navigator.storage.estimate().quota in MEGABYTES (a tiny/ephemeral quota reads as a test
    # machine / incognito; set a realistic on-disk value, e.g. 250000 for ~244 GB).
    "storage_quota": "fingerprint-storage-quota",
    # Direct metadata overrides (the "light" path): each beats the persona, which beats the real
    # host value. Emitted whenever the value is not None -- including 0, which is a real value for
    # max_touch_points (a non-touch desktop) rather than "unset".
}


def is_fingerprint_passthrough(value):
    """True when ``fingerprint`` asks for PASS-THROUGH debug mode: the string "off" (trimmed, any
    case) or the boolean False. Anything else -- including 0, "0", "no", "false" -- is an ordinary
    seed, so an existing identity keyed by such a value never silently loses its persona.

    Pass-through runs the browser with NO persona, so a caller can tell whether a problem comes from
    the spoofing or from their environment. The SDK never sends ``--fingerprint=off`` itself: an
    engine older than 152 r22 would read "off" as an ordinary seed and build a persona from it, the
    opposite of what was asked."""
    if value is False:
        return True
    if not isinstance(value, str):
        return False
    return value.strip().lower() == "off"


# What a pass-through launch sends besides --fingerprint-passthrough, so the page reads the host's own GPU
# (WebGL strings and parameters, the WebGPU adapter) and the host's own speech voices. From engine r51 every
# launch carries a persona token, pass-through included (a selector with no seed gets the default persona),
# and the engine serves that persona's GPU and voice list unless these two switches say otherwise: measured
# on r60, a Windows host with an RTX 3070 answered "GTX 1660 ... OpenGL 4.5.0" and no voices without them.
# Both are selector switches, so the token is issued for them. The GPU switch is in every engine; the voices
# switch is gated like fingerprint_voices=False (see gate_engine_switches).
PASSTHROUGH_HOST_SWITCHES = ("--disable-gpu-fingerprint", "--disable-fingerprint-voices")


def without_caller_repeats(fp_args, user_args):
    """``fp_args`` without the :data:`PASSTHROUGH_HOST_SWITCHES` the caller already passed in their own
    ``args``: a switch goes on the command line once."""
    own = {str(a).split("=", 1)[0] for a in (user_args or [])}
    return [a for a in fp_args if not (a in PASSTHROUGH_HOST_SWITCHES and a in own)]


def clean_accept_language(value):
    """Normalize an Accept-Language value for Chromium's ``--accept-lang``: a plain comma-separated
    tag list with NO ``;q=`` weights or spaces (Chromium adds the q-weights to the header itself; a
    ``;`` in the switch value trips a DCHECK and crashes the renderer)."""
    tags = [t.split(";")[0].strip() for t in str(value).split(",")]
    return ",".join(t for t in tags if t)


def encode_profile(value):
    """Encode a captured clearcote-profile for the ``--fingerprint-profile`` switch.

    ``value`` may be a path to a ``.json`` file, a ``dict``, or a JSON string. The profile is
    gzip+base64 encoded so the full capture (≈40 KB) stays well within Chromium's command-line
    length limit (gzip ~6x). The engine base64-decodes + gunzips + parses it and overrides the
    seed-derived persona with the imported values."""
    if isinstance(value, dict):
        raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
    elif isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    elif isinstance(value, str) and os.path.isfile(value):
        with open(value, "rb") as handle:
            raw = handle.read()
    else:
        raw = str(value).encode("utf-8")  # assume a JSON string
    # A capture from Chrome up to 117 has no device id in its WebGL renderer, a string 156 cannot print:
    # add the one real captures of that card print (_angle_device_id.py). The caller's dict is not touched.
    raw = capture_for_engine(raw)
    return base64.b64encode(gzip.compress(raw, 9)).decode("ascii")


def profile_hardware(value):
    """An imported profile's own thread count and memory (top-level ``hardware_concurrency`` /
    ``device_memory``) as ``{"hardware_concurrency": int, "device_memory": number}``, keys present only when the
    profile has them (path / dict / JSON string). A profile applied WITHOUT a ``fingerprint`` seed
    (``profile="auto"``, a profile on its own, light_stealth) needs them as explicit switches: the persona service
    puts them in the persona, but the engine applies a persona's hardware_concurrency / device_memory only when the
    launch has a --fingerprint seed, so a profile-only launch reported the REAL machine's values (measured
    2026-10-31 with r54: a 24-thread 8 GB profile showed 16 / 16 on a 16-thread 16 GB PC)."""
    try:
        if isinstance(value, dict):
            obj = value
        elif isinstance(value, (bytes, bytearray)):
            obj = json.loads(value)
        elif isinstance(value, str) and os.path.isfile(value):
            with open(value, encoding="utf-8") as handle:
                obj = json.load(handle)
        else:
            obj = json.loads(value)
    except (ValueError, OSError):
        return {}
    if not isinstance(obj, dict):
        return {}
    out = {}
    hc = obj.get("hardware_concurrency")
    if isinstance(hc, int) and not isinstance(hc, bool) and hc > 0:
        out["hardware_concurrency"] = hc
    dm = obj.get("device_memory")
    if isinstance(dm, (int, float)) and not isinstance(dm, bool) and dm > 0:
        out["device_memory"] = dm
    return out


def _profile_accept_language(value):
    """Best-effort: derive an Accept-Language from an imported profile's navigator.languages
    (path / dict / JSON string), so an imported identity keeps the donor's language order."""
    try:
        if isinstance(value, dict):
            obj = value
        elif isinstance(value, (bytes, bytearray)):
            obj = json.loads(value)
        elif isinstance(value, str) and os.path.isfile(value):
            with open(value, encoding="utf-8") as handle:
                obj = json.load(handle)
        else:
            obj = json.loads(value)
    except (ValueError, OSError):
        return None
    langs = (obj.get("navigator") or {}).get("languages") if isinstance(obj, dict) else None
    if isinstance(langs, list) and langs:
        return ",".join(str(tag) for tag in langs)
    return None


def _major_from_version(value):
    """Parse the leading integer (the major) out of a version string like '120.0.6099.109' -> 120.
    Returns None if there's no leading integer."""
    if value is None:
        return None
    head = str(value).strip().split(".")[0]
    return int(head) if head.isdigit() else None


def resolve_tls_profile(value, opts):
    """Resolve the ``tls_profile`` option to a concrete ``--fingerprint-tls-profile`` value, or None.

    Keeps the TLS ClientHello coherent with the persona's *claimed* Chromium major (the network layer
    follows the UA instead of always emitting the build's native TLS):

    - ``"match-persona"`` / ``"auto"`` (default): follow the persona's claimed Chrome major, taken
      from ``brand_version``. With no ``brand_version`` set, the persona claims the browser's native
      version, so this returns ``None`` (native TLS — already coherent).
    - ``None`` / ``""`` / ``"native"`` / ``"off"``: ``None`` (native TLS, no switch).
    - ``"chrome-<major>"`` or an int/str major (e.g. ``120``): pinned to that major.

    Any unrecognized value resolves to ``None`` — the engine never breaks the handshake on a bad
    value, and neither do we. Chromium-core only (Chrome/Edge/Brave/Opera share the ClientHello; the
    brand differs only in headers/UA-CH, not TLS), so the resolved value is always ``chrome-<major>``.
    """
    if value in (None, "", "native", "off"):
        return None
    if value in ("match-persona", "auto"):
        major = _major_from_version(opts.get("brand_version"))
        return f"chrome-{major}" if major else None
    if isinstance(value, int):
        return f"chrome-{value}"
    text = str(value).strip().lower()
    if text.startswith("chrome-") and text[len("chrome-"):].isdigit():
        return text
    if text.isdigit():
        return f"chrome-{text}"
    return None


# Primary Accept-Language tag -> a plausible IANA timezone, so the default persona's timezone is
# coherent with its locale instead of leaking the host's (often UTC on servers/containers). Not
# geo-truth — set geoip=True (resolve the proxy exit-IP) or an explicit timezone= for accuracy.
_LOCALE_TZ = {
    "en-US": "America/New_York", "en-CA": "America/Toronto", "en-GB": "Europe/London",
    "en-AU": "Australia/Sydney", "en-NZ": "Pacific/Auckland", "en-IE": "Europe/Dublin",
    "de-DE": "Europe/Berlin", "de-AT": "Europe/Vienna", "fr-FR": "Europe/Paris",
    "es-ES": "Europe/Madrid", "es-MX": "America/Mexico_City", "it-IT": "Europe/Rome",
    "nl-NL": "Europe/Amsterdam", "pt-BR": "America/Sao_Paulo", "pt-PT": "Europe/Lisbon",
    "pl-PL": "Europe/Warsaw", "sv-SE": "Europe/Stockholm", "ja-JP": "Asia/Tokyo",
    "ko-KR": "Asia/Seoul", "zh-CN": "Asia/Shanghai", "zh-TW": "Asia/Taipei",
    "ru-RU": "Europe/Moscow", "tr-TR": "Europe/Istanbul", "ar-SA": "Asia/Riyadh",
    "hi-IN": "Asia/Kolkata", "id-ID": "Asia/Jakarta",
    "en-IN": "Asia/Kolkata", "en-ZA": "Africa/Johannesburg", "en-SG": "Asia/Singapore",
    "en-PH": "Asia/Manila", "fil-PH": "Asia/Manila", "de-CH": "Europe/Zurich",
    "fr-CH": "Europe/Zurich", "it-CH": "Europe/Zurich", "fr-CA": "America/Toronto",
    "fr-BE": "Europe/Brussels", "nl-BE": "Europe/Brussels", "es-AR": "America/Argentina/Buenos_Aires",
    "es-CL": "America/Santiago", "es-CO": "America/Bogota", "es-US": "America/Los_Angeles",
    "uk-UA": "Europe/Kyiv", "nb-NO": "Europe/Oslo", "da-DK": "Europe/Copenhagen",
    "fi-FI": "Europe/Helsinki", "cs-CZ": "Europe/Prague", "ro-RO": "Europe/Bucharest",
    "hu-HU": "Europe/Budapest", "el-GR": "Europe/Athens", "he-IL": "Asia/Jerusalem",
    "ar-AE": "Asia/Dubai", "ar-EG": "Africa/Cairo", "zh-HK": "Asia/Hong_Kong",
    "zh-SG": "Asia/Singapore", "th-TH": "Asia/Bangkok", "vi-VN": "Asia/Ho_Chi_Minh",
    "ms-MY": "Asia/Kuala_Lumpur", "bg-BG": "Europe/Sofia", "hr-HR": "Europe/Zagreb",
    "sk-SK": "Europe/Bratislava", "sl-SI": "Europe/Ljubljana", "sr-RS": "Europe/Belgrade",
    "lt-LT": "Europe/Vilnius", "lv-LV": "Europe/Riga", "et-EE": "Europe/Tallinn",
    "ca-ES": "Europe/Madrid", "es-419": "America/Mexico_City",
}


def _default_timezone(primary_lang):
    """A plausible IANA timezone for a primary Accept-Language tag (``en-US`` -> ``America/New_York``),
    so the default persona's timezone is coherent with its locale rather than leaking the host's UTC.
    Falls back by language subtag, then to America/New_York (matching the en-US Accept-Language default)."""
    if not primary_lang:
        return None
    tag = primary_lang.strip().replace("_", "-")
    parts = tag.split("-")
    if len(parts) >= 2 and len(parts[-1]) == 2:
        tag = parts[0].lower() + "-" + parts[-1].upper()  # de-at / de_AT / zh-Hant-TW -> de-AT / zh-TW
    if tag in _LOCALE_TZ:
        return _LOCALE_TZ[tag]
    lang = tag.split("-")[0].lower()
    for key, tz in _LOCALE_TZ.items():
        if key.lower().startswith(lang + "-"):
            return tz
    return "America/New_York"


# Coherent Windows-plausible desktop/laptop metadata bundles:
# (screen_w, screen_h, avail_w, avail_h, dpr, color_depth, device_memory_gb, hw_concurrency).
# screen_* are LOGICAL (CSS) px; avail_h subtracts a ~40px taskbar; dpr matches the
# scaling that produces that logical size; all mouse-only desktops (max_touch=0).
_LIGHT_STEALTH_PROFILES = (
    (1920, 1080, 1920, 1040, 1.0, 24, 8, 8),     # FHD desktop
    (1920, 1080, 1920, 1040, 1.0, 24, 16, 12),   # FHD desktop, mid
    (1920, 1080, 1920, 1040, 1.0, 24, 16, 16),   # FHD desktop, high
    (2560, 1440, 2560, 1400, 1.0, 24, 16, 16),   # QHD desktop
    (2560, 1440, 2560, 1400, 1.5, 24, 16, 12),   # 4K @150% -> logical QHD
    (1536, 864, 1536, 824, 1.25, 24, 8, 8),      # FHD laptop @125%
    (1536, 864, 1536, 824, 1.25, 24, 16, 12),    # FHD laptop @125%, mid
    (1366, 768, 1366, 728, 1.0, 24, 8, 4),       # HD laptop
    (1366, 768, 1366, 728, 1.0, 24, 4, 4),       # HD laptop, budget
    (1440, 900, 1440, 860, 1.0, 24, 8, 8),       # 16:10 laptop
    (1600, 900, 1600, 860, 1.0, 24, 8, 8),       # HD+ desktop
    (1680, 1050, 1680, 1010, 1.0, 24, 8, 8),     # 16:10 desktop
    (1920, 1200, 1920, 1160, 1.0, 24, 16, 12),   # 16:10 FHD+ desktop
    (3840, 2160, 3840, 2120, 1.0, 24, 32, 16),   # 4K native @100%
)


def _light_stealth_row(seed):
    key = str(seed if seed not in (None, "") else "clearcote-light-stealth")
    h = int(hashlib.sha256(key.encode("utf-8")).hexdigest(), 16)
    return _LIGHT_STEALTH_PROFILES[h % len(_LIGHT_STEALTH_PROFILES)]


def _light_stealth_screen(seed):
    """The display of the same ``light_stealth`` row ``_light_stealth_values`` draws its DPR from, so
    a seed's screen and device_pixel_ratio stay a pair (1536x864 comes with 1.25: a 1080p laptop at
    125%). Never spoofed through the ``--fingerprint-screen-*`` switches: ``serve()`` makes it the
    headless display itself, which the page, media queries and the window all agree on."""
    sw, sh, aw, ah = _light_stealth_row(seed)[:4]
    return {"width": sw, "height": sh, "avail_width": aw, "avail_height": ah}


def _light_stealth_values(seed):
    """Deterministic, coherent metadata bundle applied via the NATIVE override switches only
    (never --fingerprint), so the persona machinery / farble hooks that strict anti-bots detect
    stay dormant and rendering surfaces (canvas / WebGL / audio / fonts) stay at the real host
    values -- which is what passes.

    Spoofs ONLY the metadata axes that survive strict anti-bot checks: hardware_concurrency,
    device_memory, color_depth, device_pixel_ratio, max_touch_points. It deliberately does NOT
    spoof screen / avail dimensions -- a faked screen size cannot be reconciled with the real
    window/render surface and is a reliable block trigger -- so screen stays REAL by default.
    Opt into a screen spoof by passing screen_width=/screen_height=/avail_width=/avail_height=
    explicitly. Without a persona it stays coherent only when it equals the host's real display in
    CSS px at the reported device_pixel_ratio (physical px / DPR). With a seed (fingerprint=) or a
    fingerprint_profile, leave the screen unset: the persona already carries a coherent one, and up
    to PRO r35 and on the free builds the CSS device-width/device-height media features keep the
    persona's size, so an override makes screen.width and matchMedia disagree."""
    _sw, _sh, _aw, _ah, dpr, depth, mem, hw = _light_stealth_row(seed)
    # Present the browser's REAL version -- do NOT spoof brand_version. A Chrome-major lie moves
    # the UA-CH version AND (via tls_profile="match-persona") the TLS ClientHello off the genuine
    # binary, while the binary's real JS/engine surface still reflects its true version -- another
    # coherence tell strict anti-bots block. Callers can still pass brand_version= to opt into it.
    return {
        "device_pixel_ratio": dpr, "color_depth": depth, "device_memory": mem,
        "hardware_concurrency": hw, "max_touch_points": 0,
        "brand": "chrome",
    }


def host_persona_platform():
    """The persona platform name for the machine we are running on."""
    return {"win32": "windows", "linux": "linux", "darwin": "macos"}.get(sys.platform, "windows")


def persona_platform(opts):
    """The platform this launch CLAIMS to be: the explicit persona platform, else the host's own.

    Pass-through sends no persona switches at all, so the engine presents the real host OS; every
    other mode (seeded, profile, light_stealth, bare) ends up with --fingerprint-platform set, either
    from the caller or from the host default in fingerprint_args.

    Switches that depend on what the page will BELIEVE -- rather than on what the host is -- have to
    read this and not sys.platform. See web_bluetooth_args.
    """
    if is_fingerprint_passthrough(opts.get("fingerprint")):
        return host_persona_platform()
    claimed = opts.get("platform")
    return str(claimed).strip().lower() if claimed else host_persona_platform()


# -- GPU vendor ---------------------------------------------------------------------------------
_GPU_MAKER_NAMES = {"intel": "Intel", "nvidia": "NVIDIA", "amd": "AMD", "apple": "Apple", "qualcomm": "Qualcomm",
                    "arm": "ARM", "microsoft": "Microsoft", "google": "Google"}


def gpu_maker(s):
    """The GPU maker a vendor or renderer string names ("intel", "nvidia", "amd", ...), or None. An ANGLE renderer
    ("ANGLE (AMD, AMD Radeon(TM) Graphics ...)") and a Chrome vendor ("Google Inc. (Intel)") name it first."""
    m = re.match(r"^ANGLE \(([^,]+),", s) or re.match(r"^Google Inc\. \((.+)\)$", s.strip())
    t = (m.group(1) if m else s).strip().lower()
    if t in ("google inc.", "webkit"):   # older Chrome's bare vendor and the masked one name no maker
        return None
    if "nvidia" in t:
        return "nvidia"
    if re.search(r"\bamd\b|advanced micro|\bati\b|radeon", t):
        return "amd"
    if "intel" in t:
        return "intel"
    if "apple" in t:
        return "apple"
    if re.search(r"qualcomm|adreno", t):
        return "qualcomm"
    if re.search(r"\barm\b|mali", t):
        return "arm"
    if "microsoft" in t:
        return "microsoft"
    if re.search(r"google|swiftshader", t):
        return "google"
    return None


def gpu_vendor_for(vendor, renderer=None, platform=None):
    """The UNMASKED_VENDOR_WEBGL string to send for ``gpu_vendor``. Chrome reports "Google Inc. (<maker>)" ("Google
    Inc. (Intel Inc.)" for an Intel Mac); a short name ("intel", "NVIDIA", "Intel Inc.") went out verbatim, a string
    no Chrome reports (measured 2026-10-28, SC 295), so it is rewritten to Chrome's form. A string that names no known
    maker goes out as given. Raises ValueError when ``renderer`` names another maker: a page reads both, and "intel"
    next to an AMD renderer is a contradiction no real machine shows."""
    maker = gpu_maker(vendor)
    rmaker = gpu_maker(renderer) if renderer else None
    if maker and rmaker and maker != rmaker:
        raise ValueError("gpu_vendor %r names %s but gpu_renderer names %s (%r): a page reads both, and a real "
                         "machine never reports two makers. Pass a matching pair."
                         % (vendor, _GPU_MAKER_NAMES[maker], _GPU_MAKER_NAMES[rmaker], renderer))
    if not maker or re.match(r"^Google Inc\. \(.+\)$", vendor.strip()):
        return vendor
    name = "Intel Inc." if maker == "intel" and platform == "macos" else _GPU_MAKER_NAMES[maker]
    return "Google Inc. (%s)" % name


def fingerprint_args(opts):
    """Build the Chromium switches for a dict of fingerprint options."""
    args = []
    opts = dict(opts)  # clearcote-light-stealth: never mutate the caller's fp dict
    if is_fingerprint_passthrough(opts.get("fingerprint")):
        # Pass-through: no persona switches at all -- not even the platform/brand/accept-language
        # defaults the SDK normally adds for coherence. Only what the caller set explicitly for locale
        # and network survives, mirroring the engine, which keeps timezone / accept-lang / webrtc-ip
        # in this mode. --fingerprint-passthrough also makes a 152 r22+ engine strip persona switches
        # passed in `args`. PASSTHROUGH_HOST_SWITCHES: an r51+ engine still gets a persona token, and
        # serves its GPU and voices unless told to show the host's.
        args.append("--fingerprint-passthrough")
        args.extend(PASSTHROUGH_HOST_SWITCHES)
        if opts.get("timezone"):
            args.append(f"--timezone={opts['timezone']}")
        if opts.get("accept_language"):
            accept, ui_locale = resolve_languages(clean_accept_language(opts["accept_language"]))
            args.append(f"--accept-lang={accept}")
            if ui_locale:
                args.append(f"--lang={ui_locale}")
        if opts.get("webrtc_ip"):
            args.append(f"--webrtc-ip={opts['webrtc_ip']}")
        return args
    if opts.get("fingerprint_profile") and (not opts.get("fingerprint") or opts.get("light_stealth")):
        # A profile with no seed: its own threads and memory go out as switches (see profile_hardware), before
        # the light_stealth preset so a captured device's values win over the seed's preset. A caller's own wins.
        for _k, _v in profile_hardware(opts["fingerprint_profile"]).items():
            if opts.get(_k) in (None, ""):
                opts[_k] = _v
    if opts.get("light_stealth"):
        # Fill in a coherent metadata bundle via native override switches. setdefault
        # semantics: an explicit caller kwarg (e.g. device_memory=16) wins over the preset.
        for _k, _v in _light_stealth_values(opts.get("fingerprint")).items():
            if opts.get(_k) in (None, ""):
                opts[_k] = _v
        # CRITICAL: never emit --fingerprint, so CurrentPersona()/farble never engage;
        # every value then takes the C++ flag > real path (no persona machinery).
        opts.pop("fingerprint", None)
        # Size the REAL window to fit the spoofed screen so inner <= outer <= avail <=
        # screen (window.outer*/screenX/Y stay coherent). Emitted in base args -> a
        # user-supplied --window-size still wins (merged after these).
        try:
            args.append("--window-size={},{}".format(int(opts["avail_width"]), int(opts["avail_height"])))
        except (KeyError, TypeError, ValueError):
            pass
    if opts.get("gpu_vendor"):
        opts["gpu_vendor"] = gpu_vendor_for(str(opts["gpu_vendor"]), opts.get("gpu_renderer"),
                                            opts.get("platform") or host_persona_platform())
    for key, flag in _FLAGS.items():
        value = opts.get(key)
        if value is not None and value != "":
            args.append(f"--{flag}={value}")
    # A touchscreen also means touch feature detection ('ontouchstart' in window / document), which
    # Chromium turns on from the host's digitizer -- absent on a server or a mouse-only desktop, so a
    # touch persona without it was a contradiction real Chrome never shows (SESSION-CONTEXT/233).
    # Chromium's own switch flips it; an r43+ engine also derives it from the persona (pro-r43-20).
    # 0 is a real "no touch" and leaves the stock value.
    try:
        if int(opts.get("max_touch_points") or 0) > 0:
            args.append("--touch-events=enabled")
    except (TypeError, ValueError):
        pass
    # Only "off" is meaningful: concealment ON is both the Chromium default and real Chrome's
    # behaviour, so there is nothing to emit for "on".
    #
    # This uses Chromium's OWN feature flag rather than a clearcote switch. The mDNS responder is
    # created in PeerConnectionDependencyFactory behind kWebRtcHideLocalIpsWithMdns; disabling the
    # feature means no responder is built and host candidates are signalled as raw IPs. Verified
    # end-to-end: with the flag, host candidates come back as 192.168.x.x; without it, <uuid>.local.
    # merge_feature_flags folds this into any other --disable-features value.
    if str(opts.get("webrtc_mdns") or "").lower() == "off":
        args.append("--disable-features=WebRtcHideLocalIpsWithMdns")
    # Default the persona platform to the HOST OS, so it's coherent with the binary the SDK ships for
    # this machine (Windows binary -> windows persona, Linux binary -> linux persona) rather than a
    # seed-derived OS that could vary. Override explicitly via platform="windows"/"linux"/"macos".
    if not opts.get("platform"):
        args.append(f"--fingerprint-platform={host_persona_platform()}")
    # clearcote presents as Google Chrome (its UA string says "Chrome/<v>"), so default the
    # UA-CH brand to "chrome" — otherwise navigator.userAgentData advertises only "Chromium",
    # a UA/UA-CH mismatch some bot detectors flag. Override via brand="edge" etc.
    if not opts.get("brand"):
        args.append("--fingerprint-brand=chrome")
    accept_language = opts.get("accept_language")
    if not accept_language and opts.get("fingerprint_profile"):
        accept_language = _profile_accept_language(opts["fingerprint_profile"])
    if not accept_language:
        # Always send a coherent Accept-Language. Without --accept-lang Chromium falls back to the
        # build/OS locale, which can leak a language that mismatches the proxy's country/timezone
        # (e.g. en-GB on a US IP) — a geo-inconsistency tell. en-US,en is the common Chrome default;
        # set accept_language (or geoip) to match the proxy region.
        accept_language = "en-US"
    clean_lang = clean_accept_language(accept_language)
    # One tag is an OS locale and becomes Chrome's own default list for it (de-AT ->
    # de-DE,de,en-US,en); a list is kept as given. See _languages.resolve_languages.
    accept, ui_locale = resolve_languages(clean_lang)
    args.append(f"--accept-lang={accept}")
    # Also pin the UI locale (--lang), which Chrome resolves the way it resolves the OS locale and
    # which drives Intl.DateTimeFormat / NumberFormat / Collator (main thread AND workers). Without
    # it, Chromium falls back to the build/OS locale (e.g. en-GB on an en-US persona) -- a
    # locale-incoherence tell. Genuine Chrome's Intl is the UI locale: "de", not "de-DE".
    if ui_locale:
        args.append(f"--lang={ui_locale}")
    # The timezone default keys off the caller's own first tag: de-AT -> Europe/Vienna.
    primary_lang = clean_lang.split(",")[0]
    # Default the timezone to one coherent with the persona locale when none is set (and geoip didn't
    # resolve one), so a server/container run doesn't leak the host's UTC (a datacenter tell) while
    # navigator.language says e.g. en-US. geoip=True or an explicit timezone= override this.
    if not opts.get("timezone"):
        default_tz = _default_timezone(primary_lang)
        if default_tz:
            args.append(f"--timezone={default_tz}")
    # disable_gpu_fingerprint=True presents the machine's REAL GPU instead of a spoofed one: WebGL
    # UNMASKED_VENDOR/RENDERER, the getParameter table, and the canvas/WebGL render all report the
    # genuine host backend. The most coherent setting vs strict tampering classifiers — the GPU
    # string and the rendered pixels match, so there's no GPU spoof to catch. Composes with
    # fingerprint_profile (the profile still supplies screen/fonts/audio/hardware, but the real host
    # GPU is kept, not the profile's GPU which the host can't render); pair with fingerprint_noise=
    # False so the readback isn't perturbed. Trade-off: personas on one machine share the GPU/canvas
    # identity (linkable) — best for single-identity/per-host use.
    if opts.get("disable_gpu_fingerprint"):
        args.append("--disable-gpu-fingerprint")
    # fingerprint_noise=False turns OFF the per-eTLD+1 farbling noise (canvas and WebGL readback;
    # audio and client rects never get noise) so those surfaces return natural, unperturbed values — useful when a site's
    # anti-bot ML scores the noise pattern as "tampered". Identity spoofs
    # (UA/screen/GPU/persona) stay on. Default (unset/True) keeps the noise.
    if opts.get("fingerprint_noise") is False:
        args.append("--disable-fingerprint-noise")
    # gpu_string_spoof=False reports the machine's REAL WebGL UNMASKED_VENDOR/RENDERER and changes
    # NOTHING else: the getParameter limit table, the supported-extension list,
    # getShaderPrecisionFormat and the WebGL readPixels farble all stay on the persona. It is the
    # GPU-STRING half of disable_gpu_fingerprint on its own -- for hosts that rasterise in software,
    # where claiming silicon the machine cannot render like is the weaker trade. Known gap:
    # navigator.gpu still follows the wide flag, so with this switch alone WebGPU keeps describing
    # the persona GPU while WebGL reports the real one. disable_gpu_fingerprint=True implies this
    # (and reverts the rest too), so passing both is redundant, not contradictory.
    # Default (unset/True) keeps the spoofed string. Requires engine >= 150 r12; inert on older.
    if opts.get("gpu_string_spoof") is False:
        args.append("--disable-gpu-string-spoof")
    # canvas_noise=False turns OFF the per-eTLD+1 farble on CANVAS 2D readback only: getImageData,
    # and toDataURL of a 2D canvas. WebGL readPixels, a WebGL canvas's toDataURL and every other
    # farbled surface keep their current behaviour -- unlike fingerprint_noise=False, which is the
    # process-wide off switch for all of them. Default (unset/True) keeps the noise.
    # Known gap: canvas.toBlob()/OffscreenCanvas.convertToBlob() are gated by NEITHER switch.
    # Requires engine >= 150 r12; inert on older builds.
    if opts.get("canvas_noise") is False:
        args.append("--disable-canvas-noise")
    # webgl_noise=False turns OFF the noise on WebGL readback only: readPixels (also into a pixel-pack
    # buffer), a WebGL canvas's toDataURL/toBlob, and a WebGL canvas copied into a 2D canvas. Those then
    # return what the graphics card rendered. Canvas 2D noise stays -- the other half of
    # canvas_noise=False; both off equals fingerprint_noise=False. Default (unset/True) keeps the noise.
    # Needs engine r70; on an older engine gate_engine_switches drops it WITH a warning, since that
    # engine would quietly keep the WebGL noise.
    if opts.get("webgl_noise") is False:
        args.append("--disable-webgl-noise")
    # flat_area_noise=True restores the r56 noise style: flat areas inside a canvas/WebGL read are
    # noised too. From engine r57 the default leaves a pixel alone when one of its four neighbours
    # has the same colour, so a solid shape reads back exactly as drawn (checkers that hash one,
    # such as PixelScan, otherwise report masking). One switch for every exit, so reads still agree.
    if opts.get("flat_area_noise") is True:
        args.append("--fingerprint-noise-flat-areas")
    # webgl_read_margin=False skips the extra one-pixel margin read-back of a partial WebGL
    # readPixels (r57+), so 1-2 edge pixels of a partial read can differ from a full read.
    if opts.get("webgl_read_margin") is False:
        args.append("--fingerprint-webgl-no-read-margin")
    # noise_per_profile=True gives canvas and WebGL noise ONE seed per profile instead of one per
    # site (eTLD+1), on every farbled exit (getImageData, toDataURL/toBlob/convertToBlob, WebGL
    # readPixels), so a profile gives the same canvas/WebGL result on every site. Unset (0.70.5+): the
    # SDK sets it per folder before this runs (True for a new profile, False for one made earlier;
    # _noisemode.py). No effect with the noise off (fingerprint_noise=False). Needs engine r60; on an older
    # engine gate_engine_switches drops it WITH a warning, since that engine would quietly keep
    # per-site noise.
    if opts.get("noise_per_profile") is True:
        args.append("--fingerprint-noise-per-profile")
    # fingerprint_voices=False keeps the host's own speech voices under a persona (engine 152 r22+).
    if opts.get("fingerprint_voices") is False:
        args.append("--disable-fingerprint-voices")
    # real_gpu_host=True: the engine may honour a schema-2 persona's discrete-GPU draw. Without it
    # (or a canvas bridge) the persona claims the index-0 iGPU regardless of tier, because a GPU
    # string the host's pixels cannot back is the stronger tell. Inert on schema 1.
    if opts.get("real_gpu_host"):
        args.append("--fingerprint-gpu-backend-real")
    # fingerprint_profile imports a real captured fingerprint (path/dict/JSON) — see
    # tools/fingerprint-collect. Its fields override the seed-derived persona; absent fields
    # fall back to the seed, so partial profiles stay coherent.
    profile = opts.get("fingerprint_profile")
    if profile:
        args.append(f"--fingerprint-profile={encode_profile(profile)}")
    # canvas_bridge forwards canvas/WebGL readbacks to a remote real-GPU host. Passed as a dict:
    # {"url": "ws://host:port", "auth": "user:secret", "mode": "off|all|allow|deny",
    #  "allow": [...eTLD+1], "deny": [...eTLD+1], "fallback": "block|local"}. Enabling it (url set)
    # requires --no-sandbox (the bridge opens its socket from the renderer). Latency note: a
    # synchronous readback is a network round-trip on the renderer thread; the engine prefetches+
    # caches deferred/animated reads, and fallback="local" serves a cold miss locally instead of
    # stalling. Use mode to restrict bridging to origins where canvas coherence is actually scored.
    cb = opts.get("canvas_bridge")
    if cb and cb.get("url"):
        args.append(f"--canvas-bridge-url={cb['url']}")
        if cb.get("auth"):
            args.append(f"--canvas-bridge-auth={cb['auth']}")
        if cb.get("mode"):
            args.append(f"--canvas-bridge-mode={cb['mode']}")
        if cb.get("allow"):
            args.append("--canvas-bridge-allow=" + ",".join(cb["allow"]))
        if cb.get("deny"):
            args.append("--canvas-bridge-deny=" + ",".join(cb["deny"]))
        if cb.get("fallback"):
            args.append(f"--canvas-bridge-fallback={cb['fallback']}")
        if "--no-sandbox" not in args:
            args.append("--no-sandbox")
    # tls_profile keeps the TLS ClientHello coherent with the persona's claimed Chrome version
    # (the network layer follows the UA). Default "match-persona" follows brand_version; an explicit
    # "chrome-<major>" pins it; "native"/off/unset leaves the build's native TLS. Only the
    # version-variant ClientHello fields (post-quantum key-share group, ALPS codepoint) change —
    # cipher list, version bounds, and per-connection extension permutation stay real-Chrome.
    tls_switch = resolve_tls_profile(opts.get("tls_profile", "match-persona"), opts)
    if tls_switch:
        args.append(f"--fingerprint-tls-profile={tls_switch}")
    # platform="android" is a best-effort MOBILE persona (Android UA + Sec-CH-UA-Mobile, touch,
    # pointer:coarse, mobile screen/DPR, Mali/Adreno WebGL, plugins=0, mobile viewport). The mobile
    # viewport needs a phone-sized window (Chromium's ~500px min width floor still applies); auto-set
    # one — a caller-supplied --window-size (in args) overrides it. On a desktop engine the GPU
    # render + fine geometry stay desktop (documented residual tells); pair with canvas_bridge.
    if opts.get("platform") == "android":
        args.append("--window-size=412,915")
    return args
