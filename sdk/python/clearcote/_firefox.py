"""``launch(browser="firefox")``: the Firefox-based Clearcote, for Pro licences, on Windows x64.

It shares the package, the licence key and the seat count with the Chrome build and nothing else: its own
download, its own fingerprint request, and Playwright's Firefox client. The fingerprint is chosen by
Clearcote's service; this module asks for it, adds what depends on the connection (time zone, language,
location, WebRTC address) and starts the browser.

Every option is either honoured or refused by name. None is dropped silently, because most of the Chrome
options change what a site sees. The launch also stops when the fingerprint service does not answer: a
browser without a fingerprint would show this machine's own values.
"""
import hashlib
import importlib
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request
import uuid

from ._license import LicenseError, _lease_bases, _user_agent, acquire_lease
from ._net import proxied_request, to_proxy_spec
from ._persona import DEFAULT_HOSTS, REQUEST_TIMEOUT, PersonaServiceError, _lease_fields
from ._promanifest import ProManifestError, verify_pro_manifest

dl = importlib.import_module("clearcote.download")  # the module: `clearcote.download` is also a function

PRODUCT = "clearcote-firefox"
PERSONA_PATH = "/v1/firefox/persona"
PERSONA_API_ENV = "CLEARCOTE_FIREFOX_PERSONA_API"  # comma-separated base URLs; tests and self-hosting
BINARY_ENV = "CLEARCOTE_FIREFOX_BINARY"
CONFIG_ENV = "CLEARCOTE_CONFIG_"
MIN_PLAYWRIGHT = (1, 49)
NO_CLOUD_PROFILE = ("clearcote: cloud profiles are for the Chrome build. With browser=\"firefox\" use launch(cloud=True, browser=\"firefox\") and "
                    "keep the cookies yourself with context.storage_state().")

SDK_OPTIONS = frozenset((
    "fingerprint", "platform", "gpu_vendor", "timezone", "accept_language", "location", "webrtc_ip", "geoip",
    "humanize", "show_cursor", "proxy", "headless", "quiet", "version", "cache_dir", "executable_path",
    "license_key", "license_api_base", "license_fallback", "license_through_proxy",
))
PLAYWRIGHT_OPTIONS = frozenset((
    "timeout", "slow_mo", "env", "downloads_path", "traces_dir", "artifacts_dir", "firefox_user_prefs",
    "handle_sigint", "handle_sigterm", "handle_sighup",
))
# What launch_persistent_context() may also take: options of its one context that say nothing about the computer.
CONTEXT_OPTIONS = frozenset((
    "accept_downloads", "base_url", "bypass_csp", "client_certificates", "color_scheme", "contrast", "extra_http_headers",
    "forced_colors", "http_credentials", "ignore_https_errors", "java_script_enabled", "no_viewport", "offline",
    "permissions", "record_har_content", "record_har_mode", "record_har_omit_content", "record_har_path",
    "record_har_url_filter", "record_video_dir", "record_video_size", "reduced_motion", "service_workers",
    "strict_selectors", "viewport",
))
# Switching these off asks for what Firefox does anyway.
OFF_IS_FINE = frozenset(("widevine", "crlset", "docker", "proxy_per_context"))
WHY_NOT = {
    "args": "these are Chrome switches; use firefox_user_prefs for Firefox preferences",
    "ignore_default_args": "these are Chrome switches",
    "channel": "it picks a Chrome channel",
    "widevine": "the Firefox build has no Widevine",
    "user_data_dir": "use launch_persistent_context(user_data_dir, browser=\"firefox\")",
    "profile": "cloud profiles are for the Chrome build; use launch_persistent_context(user_data_dir, browser=\"firefox\")",
    "user_agent": "the fingerprint sets it",
    "locale": "use accept_language",
    "timezone_id": "use timezone",
    "geolocation": "use location",
    "screen": "the fingerprint sets it",
    "device_scale_factor": "the fingerprint sets it",
    "has_touch": "the fingerprint sets it",
    "is_mobile": "the fingerprint is a desktop computer",
    "proxy_per_context": "pass the proxy to launch(), with one launch() per proxy",
    "docker": "the Docker image has the Chrome build",
    "offline_key": "there is no offline bundle for Firefox",
    "fingerprint_profile": "captured profiles describe Chrome",
}

_SEED = re.compile(r"[\x21-\x7e]{1,128}")
_LANG = re.compile(r"([A-Za-z]{2,3})(?:-([A-Za-z]{2}))?")


def wants_firefox(kwargs):
    """Take ``browser`` out of ``kwargs``; True for Firefox, False for Chrome (the default)."""
    browser = kwargs.pop("browser", None)
    if browser in (None, "chrome"):
        return False
    if browser == "firefox":
        return True
    raise ValueError(f"clearcote: browser must be 'chrome' or 'firefox', not {browser!r}")


# ── Options ─────────────────────────────────────────────────────────────────────────────────────────

def check_options(kwargs, persistent=False):
    """Raise for every option Firefox cannot honour, all named in one message."""
    known = SDK_OPTIONS | PLAYWRIGHT_OPTIONS | (CONTEXT_OPTIONS if persistent else frozenset())
    bad = [k for k, v in kwargs.items()
           if k not in known and v is not None
           and not (v is False and k in OFF_IS_FINE)]
    if bad:
        said = "; ".join(f"{k} ({WHY_NOT[k]})" if k in WHY_NOT else k for k in sorted(bad))
        raise ValueError(f"clearcote: browser=\"firefox\" does not support: {said}.")
    platform = kwargs.get("platform")
    if platform not in (None, "windows"):
        raise ValueError(f"clearcote: browser=\"firefox\" only has platform=\"windows\", not {platform!r}.")
    if kwargs.get("humanize") not in (None, True, False):
        raise ValueError("clearcote: browser=\"firefox\" takes humanize=True or False, no detailed options.")
    if kwargs.get("fingerprint") in (False, "off"):
        raise ValueError("clearcote: browser=\"firefox\" always has a fingerprint; fingerprint=\"off\" is for Chrome.")
    gpu = kwargs.get("gpu_vendor")
    if gpu is not None and str(gpu).lower() not in ("nvidia", "amd", "intel"):
        raise ValueError(f"clearcote: browser=\"firefox\" takes gpu_vendor nvidia, amd or intel, not {gpu!r}.")


def check_playwright(version=None):
    if version is None:
        from importlib.metadata import PackageNotFoundError, version as installed
        try:
            version = installed("playwright")
        except PackageNotFoundError:
            return  # starting Playwright says what to install
    found = tuple(int(n) for n in re.findall(r"\d+", version)[:2])
    if found < MIN_PLAYWRIGHT:
        raise RuntimeError(f"clearcote: browser=\"firefox\" needs Playwright {MIN_PLAYWRIGHT[0]}.{MIN_PLAYWRIGHT[1]} or "
                           f"newer, and {version} is installed. Run: pip install -U playwright")


def proxy_for_playwright(proxy):
    """Playwright's proxy dict, from a URL string or a dict. Raises for one Firefox cannot use."""
    spec = to_proxy_spec(proxy)
    if spec is None:
        if proxy:
            raise ValueError("clearcote: the proxy has no server.")
        return None
    scheme = spec["server"].split(":", 1)[0]
    if scheme == "socks5h":
        spec["server"] = "socks5" + spec["server"][len("socks5h"):]
    elif scheme not in ("http", "https", "socks4", "socks5"):
        raise ValueError(f"clearcote: browser=\"firefox\" does not support a {scheme}:// proxy.")
    if scheme.startswith("socks") and spec.get("username"):
        raise ValueError("clearcote: browser=\"firefox\" cannot log in to a SOCKS proxy. Use the provider's HTTP proxy "
                         "address, or a SOCKS proxy that allows this machine's address without a login.")
    if isinstance(proxy, dict) and proxy.get("bypass"):
        spec["bypass"] = proxy["bypass"]
    return spec


def split_language(value):
    """``("de", "DE", "de-DE,en-US" or None)`` for an accept_language value: the first tag decides the browser's
    own language; the whole list is kept only when there is more than one."""
    from ._fingerprint import clean_accept_language
    from .geoip import COUNTRY_LANG

    tags = clean_accept_language(value or "en-US").split(",")
    m = _LANG.fullmatch(tags[0])
    if not m:
        raise ValueError(f"clearcote: browser=\"firefox\" needs accept_language like \"de-DE\", not {value!r}.")
    language, region = m.group(1).lower(), (m.group(2) or "").upper()
    if not region:
        # "de" -> de-DE. The browser needs a region; the country table names the usual one.
        full = next((t for t in COUNTRY_LANG.values() if t.split("-")[0] == language), None)
        if not full:
            raise ValueError(f"clearcote: accept_language {value!r} needs a region with browser=\"firefox\", like \"de-DE\".")
        region = full.split("-")[1]
    return language, region, (", ".join(tags) if len(tags) > 1 else None)


def split_location(value):
    """Playwright's geolocation dict from "latitude,longitude[,accuracy in metres]". A looked-up position is that of a
    town, so without an accuracy it says 5 km; Playwright's own default of 0 is one no device reports."""
    try:
        parts = value.split(",") if isinstance(value, str) else list(value)
        numbers = [float(p) for p in parts]
        ok = len(numbers) in (2, 3) and abs(numbers[0]) <= 90 and abs(numbers[1]) <= 180
    except (TypeError, ValueError):
        ok = False
    if not ok:
        raise ValueError(f"clearcote: location must be \"latitude,longitude\", not {value!r}.")
    return {"latitude": numbers[0], "longitude": numbers[1], "accuracy": numbers[2] if len(numbers) == 3 else 5000}


def connection_config(opts, proxy, quiet):
    """``(config, prefs, lang, geolocation)``: what depends on the connection rather than on the fingerprint.

    With a proxy the lookup must succeed (unless geoip is off or the caller gave the values): this machine's own
    clock behind a proxy elsewhere is the mismatch a site looks for first."""
    from . import apply_geoip_mode
    from .geoip import geoip_mode

    fp = {k: opts.get(k) for k in ("timezone", "accept_language", "location", "webrtc_ip")}
    asked_ip = fp["webrtc_ip"]
    mode = geoip_mode(opts.get("geoip"))
    if mode == "auto" and proxy:
        mode = "strict"
    apply_geoip_mode(fp, proxy, mode, quiet=quiet)

    language, region, languages = split_language(fp["accept_language"])
    config = {"locale:language": language, "locale:region": region}
    if languages:
        config["locale:all"] = languages
    if fp["timezone"]:
        config["timezone"] = fp["timezone"]
    # The looked-up address is never used here. Without a proxy WebRTC shows the real one, which fits; behind a proxy
    # the preference below keeps WebRTC from sending anything around it, and pages get no address at all.
    if asked_ip:
        config["webrtc:ipv6" if ":" in asked_ip else "webrtc:ipv4"] = asked_ip
    # Not proxy_only_if_behind_proxy: that looks at the page's own address, and an empty frame a site makes has none, so
    # WebRTC in it told the site the real address.
    prefs = {"media.peerconnection.ice.proxy_only": True} if proxy else {}
    # The position goes to the pages through Playwright, not through the browser's own setting: that one answers every
    # site without the permission question, and starts Windows' location service, which then asks the user.
    return config, prefs, f"{language}-{region}", split_location(fp["location"]) if fp["location"] else None


def _main_screen_adapter():
    """The name of the graphics card the main screen is on, which is the one a browser draws with."""
    import ctypes
    from ctypes import wintypes

    class Device(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("name", wintypes.WCHAR * 32), ("text", wintypes.WCHAR * 128),
                    ("flags", wintypes.DWORD), ("id", wintypes.WCHAR * 128), ("key", wintypes.WCHAR * 128)]

    for i in range(32):
        d = Device(cb=ctypes.sizeof(Device))
        if not ctypes.windll.user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            break
        if d.flags & 4:  # DISPLAY_DEVICE_PRIMARY_DEVICE
            return [d.text]
    return []


def host_gpu(adapters=None):
    """The brand of this machine's graphics card: pixels drawn by the real card then fit the card's name."""
    from ._profilelib import gpu_vendor_class

    if adapters is None:
        adapters = _main_screen_adapter()
    return next((v for v in map(gpu_vendor_class, adapters) if v in ("nvidia", "amd", "intel")), "none")


# ── The browser ─────────────────────────────────────────────────────────────────────────────────────

def _release(meta):
    """The install record for a download answer whose signed manifest checks out."""
    verify_pro_manifest(meta, "windows", product=PRODUCT)
    return {"tag": f"firefox-{meta['version']}-{meta['revision']}", "version": meta["version"], "url": meta["url"],
            "sha256": meta["sha256"], "exe_sha256": meta["exe_sha256"], "binaries": meta["binaries"],
            "asset": os.path.basename(str(meta["asset"])), "archive": "zip", "binary": meta["binary"],
            "size": meta["size"]}


def _ask_site(bases, license_key, query):
    """The download answer of the first base that gives one. A licence refusal comes back as a LicenseError."""
    failure = None
    for base in bases:
        req = urllib.request.Request(f"{base.rstrip('/')}/api/v1/download/firefox?{query}",
                                     headers={"Authorization": f"Bearer {license_key}", "User-Agent": _user_agent()})
        try:
            with urllib.request.urlopen(req, timeout=30) as res:  # noqa: S310
                answer = json.loads(res.read().decode("utf-8"))
            if isinstance(answer, dict):
                return answer
            failure = ConnectionError("the answer is not a JSON object")
        except urllib.error.HTTPError as e:
            try:
                said = json.loads(e.read().decode("utf-8", "replace"))
            except ValueError:
                said = None
            if isinstance(said, dict) and said.get("error") and e.code < 500 and e.code != 429:
                failure = LicenseError(f"clearcote: no Firefox download: {said['error']}", said.get("code"), e.code)
            else:
                failure = ConnectionError(f"HTTP {e.code}")
        except (OSError, ValueError) as e:
            failure = ConnectionError(str(e) or type(e).__name__)
    raise failure


def ensure_binary(license_key, api_base=None, cache_dir=None, quiet=False, version=None):
    """The path of the installed Firefox build, downloaded and checked first when needed.

    An answer is kept for some minutes, as for the Chrome build, and is only good for a build that is installed. Its
    signed manifest and the hashes of the program files are checked on every launch."""
    from urllib.parse import urlencode

    primary, fallback = _lease_bases(api_base)
    bases = [b for b in (primary, fallback) if b]
    query = urlencode({"platform": "windows", **({"version": version} if version else {})})
    key = dl._pro_meta_key(license_key, f"{bases[-1]}/firefox?{query}")
    root = cache_dir or dl._cache_root()

    def installed(rel):
        return dl._cached(os.path.join(root, rel["tag"]), rel["binary"], quiet, repair=False,
                          integrity=dl._launch_integrity(rel))

    def from_kept(max_age=None):
        meta = dl._kept_pro_meta(key, max_age)
        try:
            return installed(_release(meta)) if meta else None
        except (ProManifestError, KeyError, TypeError):
            return None  # the file is writable by the user: one that fails its check is no answer

    exe = from_kept()
    if exe:
        return exe
    try:
        meta = _ask_site(bases, license_key, query)
    except ConnectionError as e:
        exe = from_kept(dl._PRO_META_STALE_MAX)
        if exe:
            dl._log(quiet, f"the Firefox build lookup failed ({e}); launching the installed build")
            return exe
        raise RuntimeError(f"clearcote: the Firefox build lookup failed ({e}) and no build is installed. "
                           "Try again in a few minutes.") from None
    rel = _release(meta)
    dl._keep_pro_meta(key, meta)
    return installed(rel) or dl._fetch_and_verify(rel, os.path.join(root, rel["tag"]), quiet)


def build_version(exe):
    """The Firefox version ("162.0") of the build at ``exe``, from the application.ini next to it."""
    ini = os.path.join(os.path.dirname(os.path.abspath(exe)), "application.ini")
    try:
        with open(ini, encoding="utf-8") as f:
            return re.search(r"^Version=(\d+\.\d+)", f.read(), re.MULTILINE).group(1)
    except (OSError, AttributeError):
        raise RuntimeError(f"clearcote: {exe} is not a Clearcote Firefox build (no readable application.ini next "
                           "to it).") from None


# ── The fingerprint ─────────────────────────────────────────────────────────────────────────────────

def seed_for(fingerprint):
    """The text the service gets: as given when it can be, else a hash of it. A new one when there is none."""
    if fingerprint is None or fingerprint == "":
        return uuid.uuid4().hex
    text = str(fingerprint)
    return text if _SEED.fullmatch(text) else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pool_path(seed):
    # One small file per seed, so launches at the same time cannot lose each other's entry.
    name = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    return os.path.join(str(pathlib.Path.home()), ".clearcote", "firefox-pools", name + ".json")


def _saved_pool(seed):
    try:
        with open(_pool_path(seed), encoding="utf-8") as f:
            pool = json.load(f)["pool"]
        return pool if isinstance(pool, str) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ── Saved profiles ──────────────────────────────────────────────────────────────────────────────────

PROFILE_FILE = "clearcote-firefox.json"  # in the profile folder: which fingerprint the cookies in it belong to


def open_profile(user_data_dir, fingerprint):
    """``(folder, kept)``: the profile folder, made when new, and what it remembers ({} when new)."""
    folder = os.path.abspath(os.path.expanduser(os.fspath(user_data_dir)))
    try:
        with open(os.path.join(folder, PROFILE_FILE), encoding="utf-8") as f:
            kept = json.load(f)
        if not (isinstance(kept, dict) and _SEED.fullmatch(str(kept.get("seed"))) and isinstance(kept.get("pool"), str)):
            raise ValueError
    except FileNotFoundError:
        kept = {}
        if os.path.exists(os.path.join(folder, "Local State")) or os.path.isdir(os.path.join(folder, "Default")):
            raise ValueError(f"clearcote: {folder} is a Chrome profile. Use another folder for browser=\"firefox\".") from None
    except ValueError:
        # Never guess: a new fingerprint on old cookies is what a saved profile must prevent.
        raise RuntimeError(f"clearcote: {os.path.join(folder, PROFILE_FILE)} is damaged, so the profile's fingerprint is not "
                           "known. Put the file back, or use a new folder.") from None
    if kept and fingerprint not in (None, "") and seed_for(fingerprint) != kept["seed"]:
        raise ValueError(f"clearcote: the profile in {folder} was made with another fingerprint. Leave fingerprint out to "
                         "use the profile's own, or use a new folder.")
    os.makedirs(folder, exist_ok=True)
    return folder, kept


def persona_hosts():
    raw = os.environ.get(PERSONA_API_ENV, "")
    return tuple(h.strip().rstrip("/") for h in raw.split(",") if h.strip()) or DEFAULT_HOSTS


def _usable(answer, version):
    """Whether the answer is a complete fingerprint for this browser version."""
    try:
        config, view = answer["config"], answer["viewport"]
        return (f"Firefox/{version.split('.')[0]}." in config["navigator.userAgent"]
                and all(isinstance(view[k], int) and view[k] > 0 for k in ("width", "height"))
                and isinstance(answer["prefs"], dict) and isinstance(answer["pool"], str))
    except (KeyError, TypeError):
        return False


def fetch_persona(run_token, seed, version, lang, gpu, pool=None, proxy=None):
    """The fingerprint for ``seed`` from the first host that answers; raises PersonaServiceError otherwise."""
    body = {"token": run_token, "seed": seed, "os": "windows", "version": version, "lang": lang, "gpu": gpu}
    if pool:
        body["pool"] = pool
    failures = []
    for host in persona_hosts():
        try:
            res = proxied_request(host + PERSONA_PATH, method="POST", body=json.dumps(body), proxy=proxy,
                                  headers={"content-type": "application/json", "User-Agent": _user_agent()},
                                  timeout=REQUEST_TIMEOUT)
        except Exception as e:  # noqa: BLE001 -- network: try the next host
            failures.append(f"{host}: {e}")
            continue
        try:
            answer = res.json()
        except ValueError:
            answer = None
        said = answer if isinstance(answer, dict) else {}
        if res.ok and _usable(answer, version):
            return answer
        if 400 <= res.status < 500 and said.get("error"):
            raise PersonaServiceError(f"clearcote: the fingerprint service refused this launch: {said['error']}",
                                      said.get("code"), res.status)
        failures.append(f"{host}: " + ("an unusable answer" if res.ok else f"HTTP {res.status}"))
    raise PersonaServiceError("clearcote: no fingerprint service answered (" + "; ".join(failures) + "). Firefox is not "
                              "started without a fingerprint.")


# ── The launch ──────────────────────────────────────────────────────────────────────────────────────

def config_env(config, base=None):
    """The browser's environment: the settings as JSON, cut into numbered pieces, and no Clearcote secrets."""
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if not k.upper().startswith((CONFIG_ENV, "CLEARCOTE_RUN_TOKEN"))
           and k.upper() not in ("CLEARCOTE_LICENSE_KEY", "CLEARCOTE_API_KEY", "CLEARCOTE_OFFLINE_KEY")}
    text = json.dumps(config, separators=(",", ":"))  # ASCII only, so a piece never ends inside a character
    size = 2047 if sys.platform == "win32" else 32767
    for i in range(0, len(text), size):
        env[f"{CONFIG_ENV}{i // size + 1}"] = text[i:i + size]
    return env


class Plan:
    """Everything a launch needs: ``options`` for Playwright, the licence slot and the page size."""

    def __init__(self, options, lease, viewport, proxy, place=None):
        self.options, self.lease, self.viewport, self.proxy, self.place = options, lease, viewport, proxy, place

    def release(self):
        try:
            self.lease.stop()
        except Exception:  # noqa: BLE001
            pass

    def page_options(self, kw):
        """The options of a new_page()/new_context() call, with the fingerprint's page size and the connection's
        position filled in. A site still gets the position only with permissions=["geolocation"], as in any browser."""
        from . import _proxy_identity
        kw = dict(kw)
        if kw.get("proxy") is not None and _proxy_identity(kw["proxy"]) != _proxy_identity(self.proxy):
            raise ValueError("clearcote: with browser=\"firefox\" the proxy belongs to launch(), because the time zone, "
                             "language and WebRTC address follow it. Use one launch(proxy=...) per proxy.")
        kw.pop("proxy", None)  # the browser already uses it
        if not kw.get("no_viewport"):
            kw.setdefault("viewport", dict(self.viewport))
        if self.place:
            kw.setdefault("geolocation", dict(self.place))
        return kw


def prepare(kwargs, user_data_dir=None):
    """Turn ``launch(browser="firefox", ...)``'s options into a :class:`Plan`. Holds a licence slot on return.
    With ``user_data_dir`` the options are those of a saved profile's one context."""
    from . import __version__, _explicit_license_key, _license_fallback_option, resolve_license_key

    opts = {k: v for k, v in kwargs.items() if k not in ("api_key", "api_url")}  # only ever for the cloud
    persistent = user_data_dir is not None
    check_options(opts, persistent)
    if sys.platform != "win32":
        raise RuntimeError("clearcote: browser=\"firefox\" is only available on Windows x64 for now.")
    check_playwright()
    proxy = proxy_for_playwright(opts.get("proxy"))
    if proxy and opts.get("webrtc_ip"):
        raise ValueError("clearcote: browser=\"firefox\" gives no WebRTC address behind a proxy, so webrtc_ip has no effect "
                         "there. Leave it out.")
    quiet = bool(opts.get("quiet"))
    fall_back = _license_fallback_option(opts)
    key = resolve_license_key(opts.get("license_key")) if fall_back else _explicit_license_key(opts.get("license_key"))
    if not key:
        raise LicenseError("clearcote: browser=\"firefox\" is part of Clearcote Pro. Set CLEARCOTE_LICENSE_KEY or pass "
                           "license_key=...", "FIREFOX_NEEDS_PRO")
    api_base = opts.get("license_api_base")

    exe = opts.get("executable_path") or os.environ.get(BINARY_ENV)
    if exe:
        if not os.path.isfile(exe):
            raise RuntimeError(f"clearcote: there is no Firefox build at {exe}")
        exe = str(exe)
    else:
        exe = ensure_binary(key, api_base, opts.get("cache_dir"), quiet, opts.get("version"))
    version = build_version(exe)
    folder, kept = open_profile(user_data_dir, opts.get("fingerprint")) if persistent else (None, {})
    config, prefs, lang, place = connection_config(opts, proxy, quiet)
    gpu = str(opts.get("gpu_vendor") or kept.get("gpu") or host_gpu()).lower()
    if kept and gpu != kept.get("gpu", gpu):
        raise ValueError(f"clearcote: the profile in {folder} was made with gpu_vendor {kept['gpu']}, which cannot change.")
    seed = kept.get("seed") or seed_for(opts.get("fingerprint"))
    fixed = opts.get("fingerprint") not in (None, "")

    lease = acquire_lease(license_key=key, api_base=api_base, sdk_version=__version__, quiet=quiet,
                          engine_version=f"firefox-{version}", proxy=proxy,
                          license_through_proxy=opts.get("license_through_proxy"))
    try:
        pool = kept.get("pool") or (_saved_pool(seed) if fixed else None)
        persona = fetch_persona(lease.token, seed, version, lang, gpu, pool, _lease_fields(lease)[1])
        if fixed and not pool:
            # Kept so that a newer set of values at the service never changes this fingerprint. It must be kept:
            # a fingerprint that quietly changes later is worse than an error now.
            dl._replace_json(_pool_path(seed), {"pool": persona["pool"]})
        if persistent and not kept:
            dl._replace_json(os.path.join(folder, PROFILE_FILE), {"v": 1, "seed": seed, "pool": persona["pool"], "gpu": gpu})
        config = {**persona["config"], **config}
        config["humanize"] = opts.get("humanize") is not False  # on unless the caller says no
        config["showcursor"] = bool(opts.get("show_cursor"))    # the browser draws its marker unless told not to
        headless = opts.get("headless") is not False
        # A visible window is 13 px wider and up to 7 px taller around the same page than a hidden one.
        view = persona["viewport"]
        view = {"width": view["width"], "height": view["height"]} if headless else {
            "width": view["width"] - 13, "height": view["height"] - 7}
        options = {k: v for k, v in opts.items() if k in PLAYWRIGHT_OPTIONS and v is not None}
        options.update(executable_path=exe, headless=headless, env=config_env(config, opts.get("env")),
                       firefox_user_prefs={**persona["prefs"], **(opts.get("firefox_user_prefs") or {}), **prefs})
        if proxy:
            options["proxy"] = proxy
        plan = Plan(options, lease, view, proxy, place)
        if persistent:
            chosen = {k: v for k, v in opts.items() if k in CONTEXT_OPTIONS and v is not None}
            options.update(plan.page_options(chosen), user_data_dir=folder)
        return plan
    except BaseException:
        lease.stop()
        raise


def launch(kwargs):
    from . import _playwright

    plan = prepare(kwargs)
    try:
        browser = _playwright().firefox.launch(**plan.options)
    except BaseException:
        plan.release()
        raise
    browser.on("disconnected", lambda *_: plan.release())
    new_page, new_context = browser.new_page, browser.new_context
    browser.new_page = lambda **kw: new_page(**plan.page_options(kw))
    browser.new_context = lambda **kw: new_context(**plan.page_options(kw))
    return browser


def launch_persistent(user_data_dir, kwargs):
    from . import _playwright

    plan = prepare(kwargs, user_data_dir)
    try:
        context = _playwright().firefox.launch_persistent_context(**plan.options)
    except BaseException:
        plan.release()
        raise
    context.on("close", lambda *_: plan.release())
    return context


async def launch_persistent_async(user_data_dir, kwargs):
    import asyncio

    from .async_api import _bind_driver, _start_driver

    plan = await asyncio.to_thread(prepare, kwargs, user_data_dir)
    pw = None
    try:
        pw = await _start_driver()
        context = await pw.firefox.launch_persistent_context(**plan.options)
    except BaseException:
        plan.release()
        if pw:
            await pw.stop()
        raise
    _bind_driver(context, pw)
    context.on("close", lambda *_: plan.release())
    return context


async def launch_async(kwargs):
    import asyncio

    from .async_api import _bind_driver, _start_driver

    plan = await asyncio.to_thread(prepare, kwargs)
    pw = None
    try:
        pw = await _start_driver()
        browser = await pw.firefox.launch(**plan.options)
    except BaseException:
        plan.release()
        if pw:
            await pw.stop()
        raise
    _bind_driver(browser, pw)
    browser.on("disconnected", lambda *_: plan.release())
    new_page, new_context = browser.new_page, browser.new_context

    async def page(**kw):
        return await new_page(**plan.page_options(kw))

    async def context(**kw):
        return await new_context(**plan.page_options(kw))

    browser.new_page, browser.new_context = page, context
    return browser
