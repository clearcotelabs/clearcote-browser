"""Launch-time option helpers that are NOT fingerprint switches: unpacked-extension loading and
proxy resolution. Kept pure (input -> switches / cleaned options) so they're unit-testable and
mirror the Node SDK exactly."""

import glob
import json
import os
import re
import sys
import threading
import types
import warnings
from urllib.parse import unquote

_SOCKS5 = re.compile(r"^socks5", re.I)
_SOCKS = re.compile(r"^socks", re.IGNORECASE)
_HTTP_PROXY = re.compile(r"^https?://", re.IGNORECASE)

# Privacy Sandbox + intrusive web APIs a de-Googled stealth build should not expose (a build that
# claims to be de-Googled while still answering document.browsingTopics()/navigator.runAdAuction
# is a self-contradictory, pivotable fingerprint). All are runtime base::Features, so disabling
# needs no rebuild. Verified present in the 149 source.
#
# WebUSB is deliberately NOT in this list. It is not a Privacy Sandbox feature - it is a device
# API that ships alongside Web Serial, WebHID and Web Bluetooth under identical secure-context
# gating. Disabling only WebUSB left navigator.usb absent while serial/hid/bluetooth stayed
# present, a combination no real Chromium produces; measured against stock Chrome on the same
# host, that split was the single flagged difference in the device-API family. Presence leaks
# nothing on its own - the API is permission-gated and enumerates no device without a user
# gesture - so exposing it costs no privacy and removes a hard coherence tell.
PRIVACY_SANDBOX_FEATURES = (
    "BrowsingTopics", "BrowsingTopicsDocumentAPI", "Fledge", "InterestGroupStorage",
    "PrivateAggregationApi", "SharedStorageAPI", "FencedFrames",
)


def merge_feature_flags(args):
    """Chromium honors only the LAST ``--enable-features`` / ``--disable-features`` on the command
    line (they do NOT concatenate), so multiple occurrences clobber each other. Collapse all of each
    into a single flag (order-preserving, de-duped) so defaults from different layers + the user's
    own flags coexist."""
    enabled, disabled, rest = [], [], []
    # --enable-blink-features / --disable-blink-features have the same last-one-wins rule.
    blink_on, blink_off = [], []

    def _names(a):
        return [f.strip() for f in a.split("=", 1)[1].split(",") if f.strip()]

    for a in args:
        if a.startswith("--enable-features="):
            enabled += _names(a)
        elif a.startswith("--disable-features="):
            disabled += _names(a)
        elif a.startswith("--enable-blink-features="):
            blink_on += _names(a)
        elif a.startswith("--disable-blink-features="):
            blink_off += _names(a)
        else:
            rest.append(a)

    def _dedupe(xs):
        seen, out = set(), []
        for x in xs:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out

    if enabled:
        rest.append("--enable-features=" + ",".join(_dedupe(enabled)))
    if disabled:
        rest.append("--disable-features=" + ",".join(_dedupe(disabled)))
    if blink_on:
        rest.append("--enable-blink-features=" + ",".join(_dedupe(blink_on)))
    if blink_off:
        rest.append("--disable-blink-features=" + ",".join(_dedupe(blink_off)))
    return rest


#: Playwright puts its own ``--disable-features`` list on every launch, BEFORE the caller's args, and
#: Chromium keeps only the last ``--disable-features`` on the line -- so the SDK re-emits that list
#: itself, merged into its own single switch, minus PAGE_VISIBLE_PLAYWRIGHT_FEATURES (see
#: playwright_feature_override_args). The list differs between Playwright releases (1.49 also disables
#: LazyFrameLoading and PlzDedicatedWorker; 1.61 drops AcceptCHFrame and adds
#: BoundaryEventDispatchTracksNodeRemoval), so the installed driver's own list is read at launch
#: (installed_playwright_disabled_features); this copy (1.57) is only the fallback.
PLAYWRIGHT_DISABLED_FEATURES = (
    "AcceptCHFrame", "AvoidUnnecessaryBeforeUnloadCheckSync", "DestroyProfileOnBrowserClose",
    "DialMediaRouteProvider", "GlobalMediaControls", "HttpsUpgrades", "LensOverlay", "MediaRouter",
    "PaintHolding", "ThirdPartyStoragePartitioning", "Translate", "AutoDeElevate", "RenderDocument",
    "OptimizationHints",
)

#: Entries of Playwright's list that a web page or server can observe, kept ENABLED as in genuine
#: Chrome (all default on). The rest stay off: they keep Playwright's automation stable
#: (beforeunload, frame tracking, paint timing for screenshots) or only touch browser UI and
#: background services.
#:
#: * ThirdPartyStoragePartitioning: every Chrome since 115 partitions third-party storage, whatever
#:   the user's cookie settings. With it off, a cross-site iframe reads the storage its site wrote as
#:   a top-level page, or -- with third-party cookies blocked, the engine default -- gets a
#:   SecurityError from localStorage. Measured 2026-10-06 (r30, genuine Chrome 154.0.8037.98 on the
#:   same host): genuine gives the iframe an empty partition (null, no error) with third-party
#:   cookies allowed AND blocked; genuine launched with Playwright's defaults reproduces both
#:   clearcote results exactly.
#: * AcceptCHFrame: client hints requested in the TLS/HTTP2 ACCEPT_CH frame reach the server on the
#:   first request.
#: * HttpsUpgrades: an http:// navigation is tried over https first -- the server sees which. Note
#:   for automation: a page.route("http://...") handler can now see the https:// attempt, and an
#:   http-only site pays the upgrade-and-fallback; args=["--disable-features=HttpsUpgrades"] (or
#:   AcceptCHFrame) turns one back off, as the merge keeps the caller's entries.
#: * LazyFrameLoading (Playwright <= 1.49): loading="lazy" iframes load lazily, as the page expects.
#:   It no longer exists in Chromium 154, so re-enabling it is a no-op there (as are 1.49's
#:   PlzDedicatedWorker, AutoExpandDetailsElement and ImprovedCookieControls, which stay listed).
#: * AvoidCorsURLLoaderRestartOnRedirect (Playwright 1.6x, microsoft/playwright#43242): with it off,
#:   a same-origin request inside a cross-site iframe (a challenge widget's XHR POST) goes out with
#:   credentials mode "include", so the server gets Sec-Fetch-Storage-Access: active, which genuine
#:   Chrome never sends there. Measured 2026-10-28 (genuine Chrome 156.0.8078.48, Windows): plain
#:   Chrome omits it; the same binary launched by Playwright 1.64.1, or plain with only this feature
#:   disabled, sends it. Note for automation: Playwright disables it because Chromium 155 aborts a
#:   preflighted cross-origin redirect with net::ERR_ABORTED while page.route() interception is on;
#:   args=["--disable-features=AvoidCorsURLLoaderRestartOnRedirect"] turns it back off.
#: * OptimizationHints: with it off, the built-in AI APIs (LanguageModel, Summarizer,
#:   LanguageDetector) answer availability() "unavailable" at once, where genuine Chrome on desktop
#:   hardware answers "downloadable". Measured 2026-10-29 (genuine Chrome 156.0.8078.73, Windows,
#:   RTX 3070): plain Chrome "downloadable" for all three; launched by Playwright "unavailable"; a
#:   bisect of Playwright's switches pins it to this one feature. On r53 re-enabling it brings
#:   LanguageDetector back; LanguageModel/Summarizer stay "unavailable" for an engine reason.
#: * MediaRouter: with it off, ``new PresentationRequest(["cast:"]).reconnect(id)`` rejects with
#:   "Error joining route: No matching route" where genuine Chrome says "Route not found", and
#:   fingerprint.com's agent reads that message: bot "bad" (chromium_automation). Measured 2026-11-01
#:   (r56, genuine Chrome 156.0.8078.76, Windows): plain Chrome not detected; r56, or plain Chrome,
#:   with only this feature disabled detected every run; r56 with it enabled not detected. A bisect of
#:   Playwright's switches pins it to this one feature. DialMediaRouteProvider (DIAL discovery on the
#:   local network) stays off.
#:
#: Deliberately left off although a page could observe it: BoundaryEventDispatchTracksNodeRemoval
#: (Playwright 1.61, microsoft/playwright#38568), which Playwright's own pointer actions rely on.
PAGE_VISIBLE_PLAYWRIGHT_FEATURES = frozenset(
    {"ThirdPartyStoragePartitioning", "AcceptCHFrame", "HttpsUpgrades", "LazyFrameLoading",
     "AvoidCorsURLLoaderRestartOnRedirect", "OptimizationHints", "MediaRouter"})

_PW_ASSIGN = re.compile(r"\bdisabledFeatures\s*=")
_PW_ARRAY = re.compile(r"^\s*(?:\([^)]*\)\s*=>\s*)?\[(.*?)\]", re.S)
#: A parse must contain one of these to be trusted -- a reshaped source then falls back to the
#: copy instead of silently re-enabling whatever a truncated parse cut off.
_PW_KNOWN = ("MediaRouter", "Translate", "ThirdPartyStoragePartitioning", "DestroyProfileOnBrowserClose")
_PW_LITERAL = re.compile(r"""["'`]--disable-features=([A-Za-z0-9_,]+)["'`]""")
_PW_TERNARY = re.compile(r"""\w+\s*\?\s*["'][^"']*["']\s*:\s*["'][^"']*["']""")
_PW_LINE_COMMENT = re.compile(r"//[^\n]*")
_PW_NAME = re.compile(r"""["']([A-Za-z0-9_]+)["']""")


def parse_playwright_disabled_features(source):
    """The ``--disable-features`` list in a Playwright chromiumSwitches source (1.5x/1.6x array form,
    bundled or not, or the older literal-string form), as a tuple; None when it is not there.
    A conditional entry (``assistantMode ? "AutomationControlled" : ""``) is not part of the default."""
    if not source:
        return None
    names = ()
    assign = _PW_ASSIGN.search(source)
    if assign:
        # strip comments BEFORE looking for the closing bracket: a "]" in a comment must not end it
        tail = _PW_LINE_COMMENT.sub("", source[assign.end():assign.end() + 6000])
        m = _PW_ARRAY.match(tail)
        if m:
            names = tuple(_PW_NAME.findall(_PW_TERNARY.sub("", m.group(1))))
    if not names:
        m = _PW_LITERAL.search(source)
        if m:
            names = tuple(n for n in m.group(1).split(",") if n)
    return names if any(k in names for k in _PW_KNOWN) else None


_SCREENSHOT_SWITCH = "--enable-features=CDPScreenshotNewSurface"
_installed_pw = []  # [(disabled features or None, source mentions CDPScreenshotNewSurface)] once read


def _installed_playwright_switches_source():
    try:
        import os
        import playwright
        lib = os.path.join(os.path.dirname(playwright.__file__), "driver", "package", "lib")
        for rel in (("server", "chromium", "chromiumSwitches.js"), ("coreBundle.js",)):
            path = os.path.join(lib, *rel)
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as handle:
                    return handle.read()
    except Exception:
        pass
    return None


def _installed_playwright():
    if not _installed_pw:
        src = _installed_playwright_switches_source()
        _installed_pw.append((parse_playwright_disabled_features(src),
                              bool(src) and "CDPScreenshotNewSurface" in src))
    return _installed_pw[0]


def installed_playwright_disabled_features():
    """The list the installed Playwright driver puts on a Chromium launch (read once per process),
    or None when it cannot be read."""
    return _installed_playwright()[0]


def playwright_feature_override_args(ignore_default_args=None, playwright_features=None,
                                     screenshot_surface=None):
    """Switches that replace Playwright's own ``--disable-features`` without the page-visible entries.

    Only for launches Playwright starts (launch / launch_persistent_context); serve() and the Docker
    entrypoint start Chromium themselves and never carry Playwright's list. merge_feature_flags then
    folds this into the SDK's single ``--disable-features``, which Playwright places after its own.

    ``playwright_features`` defaults to the installed driver's list (the 1.57 copy when unreadable).
    Nothing is re-emitted for a switch Playwright did not put on the line: ``ignore_default_args=True``
    drops them all, and a list drops exactly the switches it names (Playwright matches exactly, so
    any other value leaves its list in place and it still needs replacing).

    Also re-emits Playwright's ``--enable-features=CDPScreenshotNewSurface`` (unless
    PLAYWRIGHT_LEGACY_SCREENSHOT is set), because the SDK's own ``--enable-features`` -- e.g.
    WebBluetooth for a Windows claim -- would otherwise replace it the same way."""
    if ignore_default_args is True:
        return []
    ignored = list(ignore_default_args) if isinstance(ignore_default_args, (list, tuple)) else []
    features = tuple(playwright_features if playwright_features is not None
                     else (installed_playwright_disabled_features() or PLAYWRIGHT_DISABLED_FEATURES))
    out = []
    if "--disable-features=" + ",".join(features) not in ignored:
        keep = [f for f in features if f not in PAGE_VISIBLE_PLAYWRIGHT_FEATURES]
        if keep:
            out.append("--disable-features=" + ",".join(keep))
    if screenshot_surface is None:
        import os
        screenshot_surface = (_installed_playwright()[1]
                              and not os.environ.get("PLAYWRIGHT_LEGACY_SCREENSHOT"))
    if screenshot_surface and _SCREENSHOT_SWITCH not in ignored:
        out.append(_SCREENSHOT_SWITCH)
    return out


#: Features Google turns OFF in Chrome from its servers (the variations seed), which a build that
#: never fetches a seed keeps ON. Genuine Chrome has them only in the first session of a new profile,
#: before the seed arrives; from the next start on they are gone.
#:
#: Measured 2026-11-21 on genuine Chrome 157.0.8103.79: a fresh profile and Clearcote r61 enumerate
#: the same 16,188 web names; after the seed (studies TopicsDeprecation,
#: AttributionReportingDeprecation, FencedFramesDeprecation) Chrome has 26 fewer --
#: document.browsingTopics, attributionSrc on a/area/img/script,
#: XMLHttpRequest.setAttributionReporting, window.fence, HTMLFencedFrameElement, FencedFrameConfig
#: and the browsing-topics / interest-cohort permissions policies. With this list off, r61 equals
#: that Chrome name for name (0 of 16,162 differ); r62 loses the same 26.
#:
#: Runtime base::Features, so no rebuild; a name a later Chromium has removed is ignored.
CHROME_SEED_DISABLED_FEATURES = (
    "BrowsingTopics", "ConversionMeasurement", "FencedFrames", "FencedFramesAPIChanges",
    "FencedFramesAutomaticBeaconCredentials", "FencedFramesCrossOriginAutomaticBeaconData",
    "FencedFramesCrossOriginEventReporting", "FencedFramesLocalUnpartitionedDataAccess",
    "FencedFramesReportEventHeaderChanges", "FencedFramesSrcPermissionsPolicy",
)


def chrome_seed_args(user_args=()):
    """``--disable-features`` for :data:`CHROME_SEED_DISABLED_FEATURES`, on every launch. A feature
    the caller turns on themselves (``args=["--enable-features=BrowsingTopics"]``) is left out, so
    their switch decides."""
    wanted = set()
    for a in user_args or ():
        if isinstance(a, str) and a.startswith("--enable-features="):
            for f in a[len("--enable-features="):].split(","):
                wanted.add(re.split(r"[:<]", f)[0])
    off = [f for f in CHROME_SEED_DISABLED_FEATURES if f not in wanted]
    return ["--disable-features=" + ",".join(off)] if off else []


#: Web features Google's servers switch ON in Chrome after its first session, which a build that
#: never fetches a seed keeps off. Measured 2026-12-10 on genuine Chrome 159.0.8154.59 on Windows: a
#: brand-new profile has 71 navigator properties and no navigator.globalPrivacyControl; after the seed
#: and a restart, 7 of 7 profiles had 72 and globalPrivacyControl === false. r73 with this switch
#: equalled that Chrome name for name. Chrome 158 was split, and macOS / Linux Chrome are not measured
#: yet, so it goes out only for an engine of 159+ with a Windows claim.
CHROME_SEED_ENABLED_BLINK_FEATURES = ("GlobalPrivacyControl",)
CHROME_SEED_ENABLED_MIN_MAJOR = 159
CHROME_SEED_ENABLED_PLATFORMS = ("windows",)


def engine_major_from_exe(exe):
    """The Chromium major of the engine at ``exe``, or None when it cannot be told: a Windows build
    keeps ``<version>.manifest`` (or a ``<version>`` folder) next to chrome.exe; otherwise the SDK's
    cache folder names it (``pro-159.0.8154.59-r73``)."""
    if not exe:
        return None
    try:
        for n in os.listdir(os.path.dirname(exe)):
            m = re.match(r"^(\d{2,3})\.\d+\.\d+\.\d+(?:\.manifest)?$", n)
            if m:
                return int(m.group(1))
    except OSError:
        pass
    m = re.search(r"(?:^|[\\/])pro-(\d{2,3})\.\d+\.\d+\.\d+", str(exe))
    return int(m.group(1)) if m else None


def chrome_seed_enable_args(engine_major, platform, user_args=()):
    """``--enable-blink-features`` for :data:`CHROME_SEED_ENABLED_BLINK_FEATURES`: only with a known
    engine of 159 or newer and a claimed platform measured for it. A feature the caller's own args
    name, in ``--enable-blink-features`` or ``--disable-blink-features``, is left to them."""
    if not engine_major or engine_major < CHROME_SEED_ENABLED_MIN_MAJOR:
        return []
    if not platform or str(platform).lower() not in CHROME_SEED_ENABLED_PLATFORMS:
        return []
    named = set()
    for a in user_args or ():
        if isinstance(a, str):
            m = re.match(r"^--(?:enable|disable)-blink-features=(.*)$", a)
            if m:
                named.update(f.strip() for f in m.group(1).split(","))
    on = [f for f in CHROME_SEED_ENABLED_BLINK_FEATURES if f not in named]
    return ["--enable-blink-features=" + ",".join(on)] if on else []


def privacy_sandbox_args():
    """Disable Privacy Sandbox + intrusive APIs (runtime, no rebuild)."""
    return ["--disable-features=" + ",".join(PRIVACY_SANDBOX_FEATURES)]


# PRO r54+: the engine carries HTTP/3 through the SOCKS5 UDP relay. The switch is meant to turn that off, but
# measured 2026-12-09: on r72 and r73 (12-10, 6 of 6 runs) it changed nothing and pages still used HTTP/3 through the relay. --disable-quic does turn QUIC off.
QUIC_RELAY_SWITCH = "disable-socks5-udp-quic"


def quic_args(proxy, socks5_udp=False, exe=None):
    """Behind a proxy, real Chrome cannot use QUIC/HTTP3 — a SOCKS5/HTTP proxy carries only TCP, so
    Chrome falls back to TCP for proxied requests. Disable QUIC when a proxy is configured so no
    HTTP/3 UDP is even attempted: coherent with proxied Chrome, and a belt-and-suspenders guarantee
    that no UDP egresses *around* the proxy (the #9 leak). No proxy -> leave QUIC on (real Chrome
    uses it, so disabling it everywhere would itself be a tell).

    Exception (PRO r54+): with ``socks5_udp=True`` and a ``socks5://`` proxy, an engine that carries
    QUIC through the proxy's UDP relay (it implements ``--disable-socks5-udp-quic``) keeps QUIC on, so
    HTTP/3 sites load over HTTP/3 from the proxy's exit. The proxy resolves the site's name; nothing
    goes around it. To keep h2 there, pass ``args=["--disable-quic"]``: on r72,
    ``--disable-socks5-udp-quic`` itself changed nothing (measured 2026-12-09, pages still used
    HTTP/3), and on r73 neither (2026-12-10, 6 of 6 runs)."""
    if not (isinstance(proxy, dict) and proxy.get("server")):
        return []
    if socks5_udp is True and _SOCKS5.match((proxy.get("server") or "").strip()) and exe \
            and engine_supports_switch(exe, QUIC_RELAY_SWITCH):
        return []
    return ["--disable-quic"]


_SOCKS5_URL = re.compile(r"^(socks5h?://)([^/?#]*)(.*)$", re.I | re.DOTALL)


def _lookup_ipv4(host):
    import socket
    return socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]


def relay_proxy_by_ip(proxy, socks5_udp, quiet=False, lookup=_lookup_ipv4):
    """With ``socks5_udp=True`` and a ``socks5://`` proxy given by host name, the same proxy with that
    name looked up to an IPv4 address. The engine relays UDP (WebRTC, and HTTP/3 on PRO r54+) only
    through a proxy given as an IP address: it opens the UDP association without a host lookup of its
    own, so a provider gateway given by name was never relayed. Looked up once here, every connection
    of this browser (TCP and UDP) goes to the same address. Anything else is returned unchanged, and so
    is a name that does not resolve (with a warning: UDP is then not relayed, as before)."""
    if socks5_udp is not True or not isinstance(proxy, dict):
        return proxy
    m = _SOCKS5_URL.match((proxy.get("server") or "").strip())
    if not m:
        return proxy
    userinfo, _, hostport = m.group(2).rpartition("@")
    if hostport.startswith("["):  # an IPv6 literal
        return proxy
    host = hostport.split(":", 1)[0]
    try:
        import ipaddress
        ipaddress.ip_address(host)
        return proxy
    except ValueError:
        pass
    if not host:
        return proxy
    try:
        ip = lookup(host)
    except Exception as e:  # noqa: BLE001 -- any failure keeps the name
        if not quiet and not os.environ.get("CLEARCOTE_NO_WARN"):
            warnings.warn("clearcote: socks5_udp: could not look up the proxy host %s (%s); UDP is relayed only "
                          "through a proxy given as an IP address, so it is not relayed on this launch." % (host, e),
                          stacklevel=3)
        return proxy
    at = userinfo + "@" if m.group(2).find("@") >= 0 else ""
    return {**proxy, "server": m.group(1) + at + ip + hostport[len(host):] + m.group(3)}


_SOCKS5_REPLIES = {1: "general failure", 2: "not allowed by the proxy's rules", 3: "network unreachable",
                   4: "host unreachable", 5: "connection refused", 6: "TTL expired", 7: "command not supported",
                   8: "address type not supported"}


def socks5_udp_refused(proxy, timeout=6.0):
    """Asks a ``socks5://`` proxy for a UDP association (RFC 1928 section 7) and reads its answer: the reason
    when the proxy refuses the ASSOCIATE command, ``None`` otherwise. Only a clear refusal counts: no
    answer, a network error, or a login the proxy rejects (a launch problem of its own) all return ``None``."""
    import socket
    if not isinstance(proxy, dict):
        return None
    m = re.match(r"^socks5h?://(?:([^@/?#]*)@)?([^/?#]+)", (proxy.get("server") or "").strip(), re.I)
    if not m:
        return None
    hostport = m.group(2)
    v6 = re.match(r"^\[([^\]]+)\](?::(\d+))?$", hostport)
    if v6:
        host, port = v6.group(1), int(v6.group(2) or 1080)
    else:
        host, _, p = hostport.rpartition(":") if ":" in hostport else (hostport, "", "")
        port = int(p) if p else 1080
    url_user, _, url_pass = (m.group(1) or "").partition(":")
    user = proxy.get("username") if proxy.get("username") is not None else unquote(url_user)
    password = proxy.get("password") if proxy.get("password") is not None else unquote(url_pass)

    def read(s, n):
        b = b""
        while len(b) < n:
            chunk = s.recv(n - len(b))
            if not chunk:
                raise OSError("closed")
            b += chunk
        return b
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.sendall(bytes([5, 2, 0, 2]) if (user or password) else bytes([5, 1, 0]))
            method = read(s, 2)[1]
            if method == 2:
                u, pw = (user or "").encode(), (password or "").encode()
                s.sendall(bytes([1, len(u)]) + u + bytes([len(pw)]) + pw)
                if read(s, 2)[1] != 0:
                    return None
            elif method != 0:
                return None
            s.sendall(bytes([5, 3, 0, 1, 0, 0, 0, 0, 0, 0]))
            rep = read(s, 2)[1]
    except (OSError, ValueError):
        return None
    return None if rep == 0 else "reply %d, %s" % (rep, _SOCKS5_REPLIES.get(rep, "unknown"))


def udp_relay_or_fallback(proxy, socks5_udp, quiet=False, probe=socks5_udp_refused):
    """With ``socks5_udp=True`` and a ``socks5://`` proxy, whether this launch keeps the UDP relay. The proxy
    is asked for a UDP association before the browser starts; a proxy that refuses it (common among cheap
    residential pools) gets no relay, with a warning, so the browser runs as without ``socks5_udp`` (WebRTC's
    public address filled in, HTTP/3 off) instead of with a relay that closes every UDP socket at once.
    Asking first also pins a sticky session to its UDP-capable exit before geoip looks the exit up:
    residential vendors move the session at its first association (CR-LYJSFW)."""
    if socks5_udp is not True or not isinstance(proxy, dict) or \
            not re.match(r"^socks5h?://", (proxy.get("server") or "").strip(), re.I):
        return socks5_udp
    refused = probe(proxy)
    if not refused:
        return True
    if not quiet and not os.environ.get("CLEARCOTE_NO_WARN"):
        warnings.warn("clearcote: socks5_udp: the proxy refused a UDP association (%s), so UDP is not relayed on this "
                      "launch: WebRTC and HTTP/3 behave as without socks5_udp. Use a proxy plan that carries UDP."
                      % refused, stacklevel=3)
    return False


def socks5_udp_args(socks5_udp, proxy):
    """Carry WebRTC's UDP through the SOCKS5 proxy with UDP ASSOCIATE (RFC 1928 section 7) instead
    of letting it egress on the host's own path.

    This is the transport ``webrtc_default_deny_args`` asks for. That default sets
    ``disable_non_proxied_udp``, which on stock Chromium means "no UDP at all" because stock
    Chromium cannot proxy a datagram -- so peer connections that genuinely need UDP simply fail.
    With this option the engine opens a UDP association through the proxy and relays every datagram
    over it, so UDP works AND still leaves from the proxy's address. The two compose: measured
    against the proxy's own log, the association is established with the deny policy in force, so
    enabling this does not require weakening the policy.

    Emitted only for a ``socks5://`` proxy. UDP ASSOCIATE is a SOCKS5 command -- SOCKS4 has no
    equivalent and an HTTP proxy carries only TCP -- so with any other scheme the switch would be
    accepted and silently do nothing, which is worse than not sending it.

    Needs a PRO engine 151 r17+; older binaries ignore the switch."""
    if socks5_udp is not True:
        return []
    server = ((proxy or {}).get("server") or "").strip() if isinstance(proxy, dict) else ""
    return ["--socks5-udp"] if _SOCKS5.match(server) else []


#: Platforms whose stable Chrome ships Web Bluetooth. Chromium's runtime_enabled_features.json5
#: gives WebBluetooth status "stable" on Win/Mac/Android/ChromeOS/iOS and lets Linux fall through to
#: "default": "experimental"; content_features.cc declares kWebBluetooth FEATURE_DISABLED_BY_DEFAULT.
WEB_BLUETOOTH_PLATFORMS = frozenset({"windows", "macos", "mac", "android", "chromeos"})


def web_bluetooth_args(claimed_platform=None):
    """Switch to make ``navigator.bluetooth`` match the platform the page is TOLD it is.

    Web Bluetooth is compiled into the engine but its *default* follows the build platform (see
    WEB_BLUETOOTH_PLATFORMS). So the same persona is a tell in opposite directions depending on
    which build you happen to be running, and neither direction is what the page should see:

    * A Linux build serving a WINDOWS (or macOS/Android) persona reports navigator.usb, serial and
      hid but NOT navigator.bluetooth - a combination no real Windows Chrome produces.
    * A Windows build serving a LINUX claim reports navigator.bluetooth, which genuine Chrome on
      Linux does not have. Measured 2026-10-04 against genuine Chrome 154 on Linux:
      ``'bluetooth' in navigator`` is false, and false again for our own engine launched without
      the SDK; ours answered ``getAvailability() === false``, i.e. "API present, no adapter", which
      genuine Linux Chrome cannot produce at all.

    Hence the switch is derived from the CLAIM alone and the host is never consulted: whichever way
    the build's default falls, one of these two switches lands the page on the right answer, and the
    one that agrees with the default is a no-op. Reading ``sys.platform`` here was the original bug,
    and reading it to decide whether to bother was the half-fix: skipping the disable off Linux left
    a Windows host serving a Linux persona exposing the API (measured on the r30 Windows build).
    ``claimed_platform`` defaults to the host's own name, which keeps a bare call conservative.

    Verified against Chromium 150's bluetooth.idl: getDevices() is gated on WebBluetoothGetDevices
    and requestLEScan()/onadvertisementreceived on WebBluetoothScanning, both "experimental", so
    real stable Chrome exposes exactly {constructor, getAvailability, requestDevice} - which is what
    the enable switch produces. getAvailability() resolves false and requestDevice() rejects
    NotFoundError on a machine with no adapter, matching a real desktop without Bluetooth hardware.
    """
    if claimed_platform is None:
        from ._fingerprint import host_persona_platform
        claimed_platform = host_persona_platform()
    if str(claimed_platform).strip().lower() in WEB_BLUETOOTH_PLATFORMS:
        return ["--enable-features=WebBluetooth"]
    return ["--disable-features=WebBluetooth"]


#: Chromium's feature name for FedCM, the browser's own "Sign in with ..." prompt.
FEDCM_FEATURE = "FedCm"


def fedcm_args(user_args=None):
    """FedCM back on, as in stock Chrome.

    The de-Googled base the engine is built on switches the ``FedCm`` feature off. A page's passive
    ``navigator.credentials.get({identity})`` then fetches nothing from the identity provider and
    the console says "FedCM was disabled in flags." Page JavaScript cannot tell (the same rejection
    as a dismissed prompt), but the provider's server can: stock Chrome fetches
    /.well-known/web-identity, the config, the accounts and the client metadata, and the engine
    fetched none of them, on every profile and every site. Measured 2026-11-28 on r68 against
    Chrome 158 with a local identity provider: with this switch the engine matched stock in
    9 steps x 3 runs.

    ``FedCm`` is Chromium's own feature name, so there is nothing to gate on the engine.

    Nothing when the caller's own args switch the feature off (``--disable-features=FedCm``): the
    caller's switch wins. Measured on r68, that switch makes the call reject at once with
    NotSupportedError ("FedCM is not supported."), which no stock Chrome does, so it is not a way
    to look like a Chrome whose user blocked "Third-party sign-in"."""
    prefix = "--disable-features="
    for a in user_args or ():
        if isinstance(a, str) and a.startswith(prefix):
            if FEDCM_FEATURE in [f.strip() for f in a[len(prefix):].split(",")]:
                return []
    return ["--enable-features=" + FEDCM_FEATURE]


def webrtc_default_deny_args(args, webrtc_ip=None):
    """Default WebRTC to disable_non_proxied_udp, so no UDP can egress around the proxy.

    This used to be skipped whenever ``webrtc_ip`` was set, on the theory that the engine's srflx
    fabrication already covered WebRTC. It does not -- the two defend different things:

      * fabrication rewrites what the browser *reports*, which beats a page reading the candidate;
      * this policy stops UDP *leaving the machine*, which beats a server watching where packets
        arrive from.

    A page that sets ``iceTransportPolicy: "relay"`` forces the browser to talk to its own TURN
    server. TURN prefers UDP and an HTTP/SOCKS proxy carries only TCP, so that UDP left on the
    host's own path and the TURN server read the real public address straight off the packet -- no
    candidate involved, so fabricating one changed nothing. Reported by a customer whose session was
    flagged for location spoofing with an otherwise perfectly coherent persona.

    Worse, ``geoip=True`` sets ``webrtc_ip`` for you, so the more carefully a caller configured for
    coherence the more likely they had silently lost this. Now only an explicit policy from the
    caller suppresses it.

    Note this is a real trade-off, not a free win: denying non-proxied UDP means peer connections
    that genuinely need UDP will not establish. Callers who need working WebRTC through a proxy want
    a transport that actually carries UDP (SOCKS5 with UDP ASSOCIATE, or a full tunnel) and can set
    their own policy to opt out. ``webrtc_ip`` is accepted and ignored, for call-site compatibility.
    """
    if any(a.startswith("--webrtc-ip-handling-policy") or a.startswith("--force-webrtc-ip-handling-policy")
           for a in args):
        return []
    return ["--webrtc-ip-handling-policy=disable_non_proxied_udp"]


def extension_args(paths):
    """Switches to load unpacked extensions. Chromium needs BOTH --load-extension=<dirs> and
    --disable-extensions-except=<dirs> (the latter keeps the listed extensions enabled while
    everything else stays off). ``paths`` is a list of unpacked-extension directories."""
    if not paths:
        return []
    joined = ",".join(str(p) for p in paths)
    return ["--load-extension=" + joined, "--disable-extensions-except=" + joined]


def portable_args(portable_profile=False, encryption_key=None):
    """Switches that keep the cookie encryption key with the PROFILE rather than the OS keystore,
    so the whole user data directory can be copied to another machine and still decrypt.

    ``encryption_key`` derives the key from a caller-supplied secret and writes nothing to disk --
    prefer it when the profile is synced to shared storage. ``portable_profile`` generates a key and
    stores it in the profile, which is convenient but means the cookie database is effectively
    unencrypted at rest (inherent to portability, not a flaw in it)."""
    if encryption_key:
        return ["--profile-encryption-key=" + str(encryption_key)]
    if portable_profile:
        return ["--portable-profile"]
    return []


_SWITCH_CACHE = {}


def macos_framework_binary(exe):
    """For a macOS bundle executable (``X.app/Contents/MacOS/X``), the framework binary that holds
    the engine (``X.app/Contents/Frameworks/X Framework.framework/Versions/Current/X Framework``);
    None for anything else. The executable itself is a small launcher with no switch strings."""
    import os
    macos_dir = os.path.dirname(str(exe or ""))
    contents = os.path.dirname(macos_dir)
    if os.path.basename(macos_dir) != "MacOS" or os.path.basename(contents) != "Contents":
        return None
    frameworks = os.path.join(contents, "Frameworks")
    try:
        names = sorted(n for n in os.listdir(frameworks) if n.endswith(" Framework.framework"))
    except OSError:
        return None
    for fw in names:
        stem = fw[: -len(".framework")]
        for rel in (("Versions", "Current", stem), (stem,)):
            path = os.path.join(frameworks, fw, *rel)
            if os.path.isfile(path):
                return path
    return None


def engine_supports_switch(exe, name):
    """Whether the engine binary that will run implements the command-line switch ``name``.

    Chromium switch names are NUL-terminated C-string literals in the binary, so a NUL-delimited
    search for ``name`` is a capability probe that cannot collide with header names (HPACK's
    ``proxy-authenticate`` is not ``\\0proxy-auth\\0``). On Windows the switches live in
    ``chrome.dll`` next to the launcher, on macOS in the bundle's framework (macos_framework_binary);
    elsewhere in the executable itself. Cached per
    (path, size, mtime). Any failure answers False, which selects the legacy (Playwright) path —
    slower, never silently broken.

    WHERE A NAME WAS FOUND IS REMEMBERED (:data:`switch_positions`). A launch asks for about seven names,
    and each search used to read the binary from its start: the names sit together near the end of a
    290 MB chrome.dll, so one launch read about 1.8 GB (measured on r60: 7 probes, 1.2 of the 3.0 s a
    first launch took). Now a name found before is checked where it was found (its bytes are read again,
    so the answer never comes from the file of positions alone), and a new name is searched from just
    before the names already found, then in the rest of the file. A name the binary lacks still costs
    one full read, as before.
    """
    try:
        exe = str(exe or "")
        if not exe:
            return False
        path = exe
        if sys.platform.startswith("win"):
            dll = os.path.join(os.path.dirname(exe), "chrome.dll")
            if os.path.exists(dll):
                path = dll
        else:
            path = macos_framework_binary(exe) or exe
        st = os.stat(path)
        key = (path, name, st.st_size, int(st.st_mtime))
        if key in _SWITCH_CACHE:
            return _SWITCH_CACHE[key]
        needle = b"\x00" + name.encode("ascii") + b"\x00"
        # Positions are kept for real engine binaries only: a small file is read whole in no time.
        known = _known_positions(path, st.st_size, st.st_mtime) if st.st_size >= switch_positions.min_size else None
        at = -1
        with open(path, "rb") as fh:
            before = known["at"].get(name) if known else None
            if before is not None and _needle_at(fh, needle, before, st.st_size):
                at = before
            else:
                start = _search_start(known["at"], st.st_size) if known else 0
                at = _find_in_file(fh, needle, start, st.st_size)
                if at < 0 and start > 0:
                    at = _find_in_file(fh, needle, 0, min(st.st_size, start + len(needle) - 1))
        if known is not None and at >= 0 and known["at"].get(name) != at:
            known["at"][name] = at
            _save_positions(known)
        _SWITCH_CACHE[key] = at >= 0
        return at >= 0
    except Exception:  # noqa: BLE001
        return False


_PROBE_CHUNK = 8 * 1024 * 1024

# Where the probe keeps the offsets of the names it found, per binary (path, size, mtime in seconds; the Node SDK
# reads and writes the same file). Offsets of switch names only, nothing secret: no answer is taken from
# it without reading the binary at that offset, and a missing, stale or damaged file only makes a probe search
# again. ``min_size``: binaries below it are not remembered (tests use small stand-ins, and searching them costs
# nothing). ``look_back``: how far before the first known name a search for a new one starts. ``max_files``:
# binaries remembered at once; the oldest entry goes first. Tests change these; nothing else does.
switch_positions = types.SimpleNamespace(
    file=lambda: os.path.join(os.path.expanduser("~"), ".clearcote", "engine-switches.json"),
    min_size=2 * _PROBE_CHUNK,
    look_back=4 * _PROBE_CHUNK,
    max_files=8,
)

_POSITIONS_BY_FILE = {}  # key -> {"key": key, "at": {name: offset}}


def reset_switch_probe():
    """Tests: forget every probe answer and position held in memory (the file stays)."""
    _SWITCH_CACHE.clear()
    _POSITIONS_BY_FILE.clear()


def _read_positions_file():
    try:
        with open(switch_positions.file(), encoding="utf-8") as fh:
            files = json.load(fh).get("files")
        if isinstance(files, dict):
            return files
    except Exception:  # noqa: BLE001 -- none yet, or unreadable: search again
        pass
    return {}


def _known_positions(path, size, mtime):
    """The offsets known for this binary: from memory, else from the positions file (read once per binary)."""
    key = "%s|%d|%d" % (os.path.abspath(path), size, int(mtime))
    known = _POSITIONS_BY_FILE.get(key)
    if known is None:
        known = {"key": key, "at": {}}
        stored = _read_positions_file().get(key)
        if isinstance(stored, dict):
            for name, off in stored.items():
                if isinstance(off, int) and not isinstance(off, bool) and 0 <= off < size:
                    known["at"][name] = off
        _POSITIONS_BY_FILE[key] = known
    return known


def _save_positions(known):
    """Best effort: written whole to a temporary file and renamed into place; a failure only costs a later
    search."""
    tmp = None
    try:
        path = switch_positions.file()
        files = _read_positions_file()
        files.pop(known["key"], None)
        files[known["key"]] = dict(known["at"])  # last = newest
        for old in list(files)[:max(0, len(files) - switch_positions.max_files)]:
            del files[old]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"v": 1, "files": files}, fh, separators=(",", ":"))
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 -- read-only home, a concurrent writer on Windows: nothing depends on it
        try:
            if tmp:
                os.remove(tmp)
        except OSError:
            pass  # nothing was written


def _needle_at(fh, needle, offset, size):
    """Whether the bytes at ``offset`` are ``needle``."""
    if offset < 0 or offset + len(needle) > size:
        return False
    fh.seek(offset)
    return fh.read(len(needle)) == needle


def _search_start(at, size):
    """Where a search for a new name starts: ``look_back`` before the first name already found, on a chunk
    boundary."""
    if not at:
        return 0
    first = min(at.values())
    if not 0 <= first < size:
        return 0
    return max(0, (first - switch_positions.look_back) // _PROBE_CHUNK * _PROBE_CHUNK)


def _find_in_file(fh, needle, start, end):
    """The offset of the first ``needle`` that lies wholly in [start, end), or -1."""
    keep = len(needle) - 1
    tail = b""  # the last bytes of the previous read
    pos = start
    fh.seek(start)
    while pos < end:
        chunk = fh.read(min(_PROBE_CHUNK, end - pos))
        if not chunk:
            break
        view = tail + chunk
        i = view.find(needle)
        if i != -1:
            return pos - len(tail) + i
        pos += len(chunk)
        tail = view[-keep:] if keep else b""
    return -1


# Options that only exist from a given engine revision. An unknown switch is ignored by Chromium,
# so an older engine launches fine -- but silently, which is worse than a warning.
# A string literal only engines from 154 r37 carry: the persona schema-4 GPU pool's Intel Arc row. Pool tables are
# frozen with their schema (3 keeps r36's rows, which name this chip "Arc(TM) Pro"), so the literal stays in every
# later engine, and engine_supports_switch's NUL-delimited search finds it like a switch name.
SCHEMA4_ENGINE_MARKER = "ANGLE (Intel, Intel(R) Arc(TM) Graphics (0x00007D55) Direct3D11 vs_5_0 ps_5_0, D3D11)"

# (option, the value it matters at or None for "truthy", the switch or literal the engine must carry, label).
# Each schema arrived with an engine: 2 with 151 r19 (--fingerprint-schema itself), 3 with 154 r36 (which also
# introduced --block-third-party-cookies), 4 with 154 r37, 5 with 155 r45 and 7 with the persona service (156 r51,
# which answers --cc-persona-host-facts). An engine knows nothing of a schema past its own newest and derives that one
# instead, silently. r45 left no marker, so 5 is only caught on engines before r37.
_ENGINE_OPTION_SWITCHES = (
    ("persona_schema", "2", "fingerprint-schema", "persona_schema=2 (engine r19+)"),
    ("persona_schema", "3", "block-third-party-cookies", "persona_schema=3 (engine 154 r36+)"),
    ("persona_schema", "4", SCHEMA4_ENGINE_MARKER, "persona_schema=4 (engine 154 r37+)"),
    ("persona_schema", "5", SCHEMA4_ENGINE_MARKER, "persona_schema=5 (engine 155 r45+)"),
    ("persona_schema", "7", "cc-persona-host-facts", "persona_schema=7 (engine 156 r51+)"),
    # 8 is drawn by the persona service (gen-156-s8b, 2026-11-23); any engine that takes its persona from it serves it.
    ("persona_schema", "8", "cc-persona-host-facts", "persona_schema=8 (engine 156 r51+)"),
    # 9 likewise (gen-156-s9b, 2026-12-10).
    ("persona_schema", "9", "cc-persona-host-facts", "persona_schema=9 (engine 156 r51+)"),
    # 10 likewise (2026-12-22).
    ("persona_schema", "10", "cc-persona-host-facts", "persona_schema=10 (engine 156 r51+)"),
    ("real_gpu_host", None, "fingerprint-gpu-backend-real", "real_gpu_host (engine r19+)"),
)


def warn_unsupported_engine_options(exe, fp, proxy, quiet=False):
    """Warn once per launch for each option the resolved engine cannot honour. Never raises.

    Silenced by ``quiet=True`` or ``CLEARCOTE_NO_WARN``, like the coherence warnings."""
    import os
    if quiet or os.environ.get("CLEARCOTE_NO_WARN"):
        return
    try:
        for key, at, switch, label in _ENGINE_OPTION_SWITCHES:
            v = (fp or {}).get(key)
            # persona_schema matters at one value per row; real_gpu_host when truthy (note True == 1 in
            # Python, so the two are tested separately rather than through one membership check)
            wanted = (str(v) == at) if at is not None else bool(v)
            if not wanted:
                continue
            if not engine_supports_switch(exe, switch):
                what = ("is not supported by this engine build, which derives its own newest identity model instead"
                        if key == "persona_schema" and at != "2" else
                        "is not supported by this engine build and is ignored")
                warnings.warn(f"clearcote: {label} {what}; upgrade the engine to use it.", stacklevel=3)
        server, username, password = proxy_credentials(proxy) if isinstance(proxy, dict) else ("", "", "")
        has_creds = bool(username or password)
        if server and has_creds and _SOCKS.match(server) and not engine_supports_switch(exe, "socks5-credentials"):
            warnings.warn("clearcote: this engine build cannot authenticate to a SOCKS5 proxy "
                          "(needs r17+); the proxy will reject the connection.", stacklevel=3)
    except Exception:  # noqa: BLE001
        pass


_URL_AUTHORITY = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)([^/?#]*)(.*)$", re.DOTALL)


def proxy_credentials(proxy):
    """``(server, username, password)`` for a Playwright proxy dict, ``server`` without userinfo.

    ``socks5://user:pass@host:1080`` is the shape most proxy providers hand out, so credentials
    written into the URL count exactly like the ``username``/``password`` keys (which win when both
    are given, as in ``to_proxy_spec``). Userinfo is percent-decoded, like a browser reads it, and
    split at the LAST '@' of the authority, like a URL parser, so an unescaped '@' in a password
    survives."""
    raw = (proxy.get("server") or "").strip()
    server, url_user, url_pass = raw, "", ""
    m = _URL_AUTHORITY.match(raw)
    if m and "@" in m.group(2):
        info, _, hostport = m.group(2).rpartition("@")
        user, sep, pw = info.partition(":")
        url_user, url_pass = unquote(user), unquote(pw) if sep else ""
        server = m.group(1) + hostport + m.group(3)
    return server, proxy.get("username") or url_user, proxy.get("password") or url_pass


def resolve_proxy(proxy, engine_supports_proxy_auth=False):
    """Return ``(extra_args, proxy_for_playwright)`` for a Playwright proxy descriptor.

    Playwright rejects credentials in its proxy descriptor for SOCKS schemes, so a
    ``socks5://user:pass@host:port`` proxy (the most common residential-proxy shape) makes
    ``launch()`` fail outright. Route such a proxy through the ``--proxy-server`` engine switch so
    the launch proceeds, and drop it from the Playwright options.

    The credentials are forwarded to the engine as ``--socks5-credentials``: clearcote implements
    RFC 1929 username/password authentication, which stock Chromium does not, so no local relay is
    needed.

    An ``http://`` / ``https://`` proxy WITH credentials takes the same route, via ``--proxy-auth``:
    the engine answers the proxy's 407 itself (clearcote r19+). Handing the credentials to
    Playwright instead makes its driver enable Fetch interception and ``Network.setCacheDisabled``
    for the whole context -- every request then bypasses the cache and carries the interception's
    side effects, a transport tell that has nothing to do with the persona. Proxies without
    credentials are left to Playwright unchanged.

    Credentials count wherever they were written (see ``proxy_credentials``). Reading only the
    keys used to hand a ``socks5://user:pass@host`` proxy to Playwright, which rebuilds the server
    as scheme://host:port: the browser then offered the proxy no authentication at all."""
    if not isinstance(proxy, dict):
        return [], proxy
    server, username, password = proxy_credentials(proxy)
    has_creds = bool(username or password)
    # http(s) credentials go to the engine only when it implements --proxy-auth (r19+). Older
    # engines keep Playwright's handling: it works, at the cost of the interception side effects.
    http_to_engine = bool(_HTTP_PROXY.match(server)) and engine_supports_proxy_auth
    if server and has_creds and (_SOCKS.match(server) or http_to_engine):
        # `server` has no userinfo; the engine takes it via its own switch. Userinfo left in
        # --proxy-server is rejected by Chromium's proxy parser and the entry is dropped: every
        # request then fails with ERR_NO_SUPPORTED_PROXIES (measured on r27) -- never emit it.
        creds = "%s:%s" % (username, password)
        switch = "--socks5-credentials=" if _SOCKS.match(server) else "--proxy-auth="
        args = ["--proxy-server=" + server, switch + creds]
        bypass = (proxy.get("bypass") or "").strip()
        if bypass:
            args.append("--proxy-bypass-list=" + bypass)
        # drop the proxy from Playwright: it would reject a credentialed SOCKS descriptor, and for
        # http(s) it would turn on interception + cache-disable for the credentials we now own
        return args, None
    # Left to Playwright. It drops userinfo from the server, so credentials written there are
    # handed over as the keys it reads (an http proxy on an engine without --proxy-auth).
    if server != (proxy.get("server") or "").strip():
        out = {**proxy, "server": server}
        if username:
            out["username"] = username
        if password:
            out["password"] = password
        return [], out
    return [], proxy


# -- GPU launch defaults ------------------------------------------------------------------------

# Playwright launch defaults the SDK removes.
#
# ``--enable-automation`` keeps the engine's AutomationControlled feature off.
# ``--enable-unsafe-swiftshader`` is added by Playwright (1.49+) to every Chromium launch; it lets
# WebGL fall back to SwiftShader software rendering, which real Chrome no longer does for WebGL.
# Stripping it on its own is NOT safe: measured on a GPU-less Linux host, a HEADED launch then has no
# WebGL at all. It is only removed together with gpu_blocklist_args(), which restores WebGL through
# the normal GPU path. A caller's own ``ignore_default_args`` always wins.
# ``--hide-scrollbars`` is added by Playwright to every HEADLESS launch; with it the page measures
# 0 px scrollbars, while genuine Chrome shows 15 px on Windows -- headed OR plain ``--headless=new``
# (measured on Chrome 154). Stripping it only restores Chrome's own default; it is a no-op headed.
# ``--disable-popup-blocking`` is added by Playwright to every launch; with it a page script's
# ``window.open`` without a user gesture opens a popup, while genuine Chrome blocks it (measured
# 2026-10-28: real Chrome 155/156 without the switch blocked, r53 with it opened). Stripping it restores
# Chrome's blocker; popups opened by a click or from ``page.evaluate`` (a user gesture) still open.
# ``--disable-ipc-flooding-protection`` is added by Playwright to every launch; with it all 300 of 300 rapid
# ``history.replaceState()`` calls take effect, where genuine Chrome ignores those past 200 within 10 s, which a
# page can count (measured 2026-11-02: r56 through the SDK 300/300 every run; r56 without the switch 200, as
# plain Chrome; plain Chrome with the switch 300). Note for automation: a script that changes the URL more than
# 200 times in 10 s now sees the extra calls ignored, as in Chrome; ``args=["--disable-ipc-flooding-protection"]``
# turns the protection back off.
# ``--use-angle`` (bare, no value) is added by Playwright 1.51 and older to every HEADLESS launch on macOS (a
# workaround for Chromium bug 1407025); the engine reads it as an empty ANGLE backend and starts the GPU
# process with --use-gl=disabled, so the page gets NO WebGL (measured 2026-12-10 on an M2 Pro: r67 and r73
# macOS, playwright-core 1.49.1, getContext('webgl') null; stripped, ANGLE Metal as the persona claims; the
# Python driver 1.65 and playwright-core 1.52+ never add it). Only the bare form is listed, so a
# ``--use-angle=<backend>`` from the SDK or the caller is untouched, and it is a no-op elsewhere.
DEFAULT_IGNORED_ARGS = ("--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle")


def gpu_blocklist_args(headed, platform=None, user_args=()):
    """``--ignore-gpu-blocklist`` for headed launches and for every launch on Windows.

    Headed on a host without a usable GPU (a VPS under Xvfb), Chromium's blocklist disables WebGL
    outright once the SwiftShader fallback flag is gone; this flag lets WebGL run anyway. On Windows
    the blocklist also refuses WebGPU on the Microsoft Basic Render Driver found on GPU-less VMs.
    Headless Linux already renders WebGL through SwiftShader regardless (measured), so nothing is
    added there. Not added when the caller already passes it."""
    platform = sys.platform if platform is None else platform
    if not headed and not str(platform).startswith("win"):
        return []
    if "--ignore-gpu-blocklist" in (user_args or ()):
        return []
    return ["--ignore-gpu-blocklist"]


MOCK_KEYCHAIN_SWITCH = "--use-mock-keychain"


def macos_keychain_args(platform=None, user_args=()):
    """``--use-mock-keychain`` on macOS: the native build is unsigned, so Chromium asks for the
    "Chromium Safe Storage" keychain item on every launch. Denying is harmless, but the prompt blocks an
    unattended run. Nothing elsewhere, and nothing when the caller already passes it."""
    platform = sys.platform if platform is None else platform
    if platform != "darwin" or MOCK_KEYCHAIN_SWITCH in (user_args or ()):
        return []
    return [MOCK_KEYCHAIN_SWITCH]


def x_display_available(environ=None):
    """Whether ``DISPLAY`` names an X server this process can reach.

    ANGLE's OpenGL backend opens an X display even for a headless browser: measured on a GPU-less
    Linux host, ``--use-angle=gl`` without one leaves WebGL disabled ("Could not open the default X
    display"); with one (an Xvfb) it renders through Mesa. A local ``:N`` display is checked for its
    socket; a ``host:N`` display cannot be probed cheaply, so it is trusted."""
    env = os.environ if environ is None else environ
    disp = (env.get("DISPLAY") or "").strip()
    if not disp:
        return False
    if disp.startswith(":"):
        num = disp[1:].split(".")[0]
        return num.isdigit() and os.path.exists("/tmp/.X11-unix/X" + num)
    return True


# Library directories searched for Mesa's EGL (Debian/Ubuntu multiarch, Fedora/RHEL lib64, Arch).
EGL_LIB_DIRS = (
    "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
    "/usr/lib64", "/lib64", "/usr/lib", "/lib",
)


def mesa_egl_available(lib_dirs=EGL_LIB_DIRS):
    """Whether Mesa can render WebGL over EGL with no X display (``--use-angle=gl-egl``).

    Measured on a GPU-less Linux host: with no display, ``gl-egl`` renders through
    Mesa's llvmpipe with the same limits as the X display path (16384 textures, 1024 vertex uniform
    vectors), and genuine Chrome on that path reports the same. It needs the system ``libEGL.so.1``,
    Mesa's EGL vendor library and a software rasterizer driver. Without libEGL the browser has no WebGL
    at all, not even the SwiftShader fallback, so this answers True only when all three are present."""
    def has(name):
        return any(os.path.exists(os.path.join(d, name)) for d in lib_dirs)

    if not (has("libEGL.so.1") and has("libEGL_mesa.so.0")):
        return False
    return has("dri/swrast_dri.so") or has("dri/kms_swrast_dri.so") or any(
        glob.glob(os.path.join(d, "libgallium-*.so")) for d in lib_dirs)


def egl_library_available(lib_dirs=EGL_LIB_DIRS, environ=None):
    """Whether the system ``libEGL.so.1`` is here, of any vendor (Mesa, NVIDIA), also through LD_LIBRARY_PATH."""
    env = os.environ if environ is None else environ
    dirs = [d for d in (env.get("LD_LIBRARY_PATH") or "").split(":") if d] + list(lib_dirs)
    return any(os.path.exists(os.path.join(d, "libEGL.so.1")) for d in dirs)


WEBGL_FALLBACK_WARNING = (
    "this machine has no EGL library (libEGL.so.1) and no X display, so a Linux persona cannot render WebGL "
    "through Mesa and pages would get no WebGL at all. WebGL runs on SwiftShader instead, whose limits differ from "
    "a real Linux Chrome's. Install Mesa's EGL for a closer match (Debian/Ubuntu: apt-get install -y libegl1), or "
    "run under Xvfb.")


def gpu_backend_args(claimed_platform, headed, platform=None, user_args=(), environ=None, mesa_egl=None,
                     egl_library=None, quiet=False):
    """The ANGLE backend whose WebGL surface matches the platform the page is TOLD it is, on a Linux host.

    A persona's renderer string names a GPU and an API; the limits, the API suffix and the extension
    list the page reads next to it come from whichever backend actually renders (the engine only ever
    lowers limits). Measured 2026-10-06 and 2026-10-08 on a GPU-less Linux host against real captures:

    * A **Windows** claim names Direct3D11. ANGLE's OpenGL backend (Mesa) clamps
      MAX_VERTEX_UNIFORM_VECTORS to 1024 -- no real Direct3D11 Intel machine reports that (0 of 129
      captures; they report 4096) -- and translates shaders to GLSL. SwiftShader reports 4096, and
      the HLSL shader dialect (see shader_dialect) makes its translations match. So a Windows claim
      gets ``--use-angle=swiftshader-webgl``, the engine's own headless default.
    * A **Linux** claim names Mesa. Real Linux Chrome shows the ``OpenGL ES 3.2`` form of the
      renderer string four to one over desktop ``OpenGL 4.x`` (63 vs 16 decontaminated captures,
      SC 180), and Mesa over EGL (``--use-angle=gl-egl``) reproduces that form, its extension set
      (an exact match for 60 of 63 captures) and its limits -- with or without an X display, headed
      or headless (measured under Xvfb). So a Linux claim gets ``gl-egl`` whenever the host has
      Mesa's EGL (mesa_egl_available), in BOTH modes, so headless and headed show one WebGL surface.
      Without EGL but with an X display, ``--use-angle=gl`` (desktop GL, the rarer real form).
    * A Linux claim with no display and no ``libEGL.so.1`` at all had NO WebGL context (measured
      2026-12-30, headless on Debian 12: Playwright's install-deps does not add libegl1). It gets
      ``--use-angle=swiftshader-webgl``, which renders there, and a warning once per process that names
      the package. A libEGL without Mesa's vendor library (an NVIDIA driver) is left to the engine, so a
      real GPU is never swapped for software.
    * Mesa needs ``--ignore-gpu-blocklist`` on a GPU-less host or Chromium disables WebGL outright.
      Headed launches already carry it (gpu_blocklist_args); headless ones get it here. That holds
      for a caller's OWN ``--use-angle=`` / ``--use-gl=`` too: measured, a headless launch with the
      caller's ``gl-egl`` or ``gl`` and no blocklist override had NO WebGL context at all, a louder
      tell than any backend. Their backend choice is kept; only the override is added.

    ``claimed_platform`` None (pass-through: no persona) adds nothing, nor does any host other than
    Linux. ``mesa_egl`` and ``egl_library`` None probe this host; tests pass True/False."""
    platform = sys.platform if platform is None else platform
    if claimed_platform is None or not str(platform).startswith("linux"):
        return []
    user = list(user_args or ())
    blocklist = [] if (headed or "--ignore-gpu-blocklist" in user) else ["--ignore-gpu-blocklist"]
    if any(a.startswith(("--use-angle=", "--use-gl=")) for a in user):
        return blocklist  # the caller chose the backend; Mesa still needs the blocklist override
    claim = str(claimed_platform).strip().lower()
    if claim == "windows":
        return ["--use-angle=swiftshader-webgl"]
    if claim == "linux":
        if mesa_egl_available() if mesa_egl is None else mesa_egl:
            backend = "--use-angle=gl-egl"
        elif x_display_available(environ):
            backend = "--use-angle=gl"
        elif egl_library_available(environ=environ) if egl_library is None else egl_library:
            return []  # another vendor's EGL: the engine picks its own backend
        else:
            from ._warnings import warn_once
            warn_once("webgl-no-egl", WEBGL_FALLBACK_WARNING, quiet)
            return ["--use-angle=swiftshader-webgl"]
        return [backend] + blocklist
    return []


# -- software WebGPU under a desktop claim (155 r47+) --------------------------------------------

# What the engine's pro-r47-04 patch needs to let a software WebGPU adapter wear the persona: Chromium's
# own WebGPU-on-SwiftShader opt-ins. Playwright adds the last one itself (and the SDK strips it again,
# DEFAULT_IGNORED_ARGS), so it may already be on the line.
SOFTWARE_WEBGPU_ARGS = ("--use-webgpu-adapter=swiftshader", "--enable-unsafe-webgpu", "--enable-unsafe-swiftshader")
SOFTWARE_WEBGPU_SWITCH = "fingerprint-software-webgpu"  # the marker switch engine r48 introduces
SOFTWARE_WEBGPU_MIN_REVISION = 47  # pro-r47-04: the first engine whose software adapter wears the persona
_PRO_REVISION = re.compile(r"-r(\d+)(?!\d)")


def engine_revision(exe):
    """The PRO revision of the engine at ``exe``, read from its path, or None when the path does not
    carry one. An auto-downloaded engine lives in a directory named after its tag
    (``pro-155.0.8059.39-r47``); a binary the caller named by any other path answers None, and the
    engine's own switches decide (engine_supports_switch)."""
    found = None
    for part in re.split(r"[\\/]+", str(exe or "")):
        m = _PRO_REVISION.search(part)
        if m:
            found = int(m.group(1))  # the deepest component wins
    return found


def playwright_keeps_unsafe_swiftshader(ignore_default_args):
    """Whether Playwright's own ``--enable-unsafe-swiftshader`` reaches the command line. It does unless
    the launch ignores it: the SDK's default strip (``ignore_default_args`` unset -> DEFAULT_IGNORED_ARGS),
    ``ignore_default_args=True`` (every default dropped) or a caller's list that names it."""
    if ignore_default_args is None or ignore_default_args is True:
        return False
    return "--enable-unsafe-swiftshader" not in list(ignore_default_args)


def software_webgpu_args(exe, claimed_platform, platform=None, present=()):
    """The switches that give a Windows or macOS claim on a Linux host a WebGPU adapter in the persona's
    name, on an engine that can dress one (pro-r47-04, engine r47+).

    Without that patch the same three switches expose a raw SwiftShader adapter (``isFallbackAdapter``
    true, architecture "swiftshader") under the persona's NVIDIA/Intel renderer string, which is worse
    than no adapter at all, so they are gated: the engine's revision from its path
    (:func:`engine_revision`) at or past 47, or the marker switch the r48 engine carries
    (``--fingerprint-software-webgpu``, engine_supports_switch). ``present`` lists the switches already
    on the line (the caller's, the SDK's and Playwright's own ``--enable-unsafe-swiftshader`` when it is
    kept); none is added twice. A Linux claim renders through Mesa (gpu_backend_args) and a pass-through
    launch has no persona: nothing for either, nor on any host but Linux."""
    platform = sys.platform if platform is None else platform
    if claimed_platform is None or not str(platform).startswith("linux"):
        return []
    if str(claimed_platform).strip().lower() not in ("windows", "macos"):
        return []
    rev = engine_revision(exe)
    if not ((rev is not None and rev >= SOFTWARE_WEBGPU_MIN_REVISION)
            or engine_supports_switch(exe, SOFTWARE_WEBGPU_SWITCH)):
        return []
    have = set(present or ())
    return [a for a in SOFTWARE_WEBGPU_ARGS if a not in have]


# -- new engine switches (152 r22+) -------------------------------------------------------------

# Switches introduced in engine 152 r22 or later, with what the caller asked for. Gated per binary;
# the engine each one needs is in GATED_ENGINE_SWITCH_MINIMUM (152 r22 when not listed).
GATED_ENGINE_SWITCHES = {
    "--fingerprint-passthrough": 'fingerprint="off" (pass-through debug mode)',
    "--disable-fingerprint-voices": "fingerprint_voices=False",
    "--transparent-proxy": "transparent_proxy=True",
    # r60: one canvas/WebGL noise seed per profile. Warned, not quiet: an older engine would keep
    # per-site noise, the opposite of what was asked.
    "--fingerprint-noise-per-profile": "noise_per_profile=True",
    # r70: WebGL readback noise off on its own. Warned: an older engine would keep the WebGL noise.
    "--disable-webgl-noise": "webgl_noise=False",
}

# The engine a GATED_ENGINE_SWITCHES entry needs, named in its warning, when it is not 152 r22.
GATED_ENGINE_SWITCH_MINIMUM = {
    "--fingerprint-noise-per-profile": "r60",
    "--disable-webgl-noise": "r70",
}

# Third-party cookie switches, dropped WITHOUT a warning on an engine that lacks them. Every launch
# sends one (cookies are allowed unless allow_third_party_cookies=False), so a warning would fire on
# every launch of an older build, and dropping them keeps that build's own behaviour: an engine
# before 152 r22 cannot allow them, and one before 154 r36 blocks by default, which is what the
# block switch asks for anyway.
QUIET_GATED_ENGINE_SWITCHES = (
    "--allow-third-party-cookies", "--block-third-party-cookies",
    # r57 noise style: an older engine already noises flat areas and has no read margin, so dropping
    # them keeps exactly what was asked for or what that engine does.
    "--fingerprint-noise-flat-areas", "--fingerprint-webgl-no-read-margin",
)


def gate_engine_switches(exe, args, quiet=False):
    """Drop any 152 r22+ switch (r60+ for noise_per_profile, r70+ for webgl_noise) the engine that will run does not
    implement, with a warning.

    Chromium ignores unknown switches silently, so an older engine would launch without the feature
    and without saying so. Detection is the same NUL-delimited literal probe as
    :func:`engine_supports_switch`. Returns ``(args, warnings)``; the warnings are emitted through
    :mod:`warnings` unless ``quiet``."""
    out, notes = [], []
    # A pass-through launch sends --disable-fingerprint-voices itself (PASSTHROUGH_HOST_SWITCHES): an engine
    # without it drops it with no warning, which would name an option the caller never set. Both switches
    # arrived with 152 r22, so that engine already gets the warning about pass-through.
    passthrough = "--fingerprint-passthrough" in args
    for a in args:
        name = str(a).split("=", 1)[0]
        if name in QUIET_GATED_ENGINE_SWITCHES:
            if engine_supports_switch(exe, name[2:]):
                out.append(a)
            continue
        what = GATED_ENGINE_SWITCHES.get(name)
        if what is None or engine_supports_switch(exe, name[2:]):
            out.append(a)
            continue
        if name == "--disable-fingerprint-voices" and passthrough:
            continue
        minimum = GATED_ENGINE_SWITCH_MINIMUM.get(name, "152 r22")
        notes.append(f"clearcote: {what} needs engine {minimum} or newer; this engine ignores it, "
                     "so it was not applied.")
    if not quiet:
        for n in notes:
            warnings.warn(n, stacklevel=3)
    return out, notes


def engine_extras_args(allow_third_party_cookies=None, transparent_proxy=None, proxy=None, quiet=False):
    """Launch switches for the non-fingerprint engine options.

    Third-party cookies are allowed, as in stock Chrome, unless ``allow_third_party_cookies=False``.
    The engine allows them on its own from 154 r36; 152 r22 to r35 block by default and allow only
    with ``--allow-third-party-cookies``, so that switch goes on every launch that does not block,
    and ``False`` sends ``--block-third-party-cookies`` (154 r36+; older builds already block).
    ``transparent_proxy=True`` removes what an origin or page can observe about the proxy (the
    ``Proxy-Connection`` header on plain-HTTP requests, and proxy-shaped DNS/connect/TLS timing); it
    is only meaningful with a proxy, so without one it is dropped with a note."""
    args = []
    args.append("--block-third-party-cookies" if allow_third_party_cookies is False
                else "--allow-third-party-cookies")
    if transparent_proxy is True:
        server = (proxy or {}).get("server") if isinstance(proxy, dict) else proxy
        if server:
            args.append("--transparent-proxy")
        elif not quiet:
            warnings.warn("clearcote: transparentProxy has no effect without a proxy; ignored.",
                          stacklevel=3)
    return args


# -- stock DevTools Runtime behaviour (engine r32+) -----------------------------------------------

# The engine holds back part of what V8 reports to a DevTools client (patch 110), so with Playwright
# set_content() times out, page.on("console") / page.on("pageerror") receive nothing, and expose_function() /
# expose_binding() stop working after a navigation. Engine r32 (patch 1043) restores stock Chromium for these
# with this switch. Off by default: pages can observe some of the restored Runtime behaviour.
STOCK_RUNTIME_SWITCH = "--disable-runtime-suppression"
STOCK_RUNTIME_ENV = "CLEARCOTE_STOCK_RUNTIME"
_STOCK_RUNTIME_ON = ("1", "true", "yes", "on")


def _option_on(value, env):
    """An on/off SDK option: an explicit value wins; None follows the environment variable ``env`` (on for
    1/true/yes/on, off otherwise)."""
    if value is None:
        return os.environ.get(env, "").strip().lower() in _STOCK_RUNTIME_ON
    if isinstance(value, str):  # "0"/"false" from a config file must not mean on
        return value.strip().lower() in _STOCK_RUNTIME_ON
    return bool(value)


def stock_runtime_wanted(value=None):
    """The ``stock_runtime`` option: an explicit value wins; None follows ``CLEARCOTE_STOCK_RUNTIME`` (on for
    1/true/yes/on, off otherwise)."""
    return _option_on(value, STOCK_RUNTIME_ENV)


def stock_runtime_args(exe, enabled=None, user_args=(), quiet=False):
    """``[--disable-runtime-suppression]`` when ``stock_runtime`` is on and the engine that will run has the
    switch; else nothing. It is a normal browser argument, not a persona switch (_personaenv leaves it on the
    command line). An engine without it (r31, open builds) would ignore it without a word, so it is not passed
    and the SDK says so once per process (quiet and CLEARCOTE_NO_WARN silence it without using it up). A caller
    who already put it in ``args`` gets it once."""
    if not stock_runtime_wanted(enabled):
        return []
    if not engine_supports_switch(exe, STOCK_RUNTIME_SWITCH[2:]):
        from ._warnings import warn_once
        warn_once("stock-runtime-unsupported",
                  "stock_runtime (CLEARCOTE_STOCK_RUNTIME) is on, but this engine does not support it (it needs an "
                  "engine from r32 on), so the browser starts without it.", quiet)
        return []
    return [] if STOCK_RUNTIME_SWITCH in (user_args or ()) else [STOCK_RUNTIME_SWITCH]


def webrtc_direct_stun_args(exe, eligible, user_args=()):
    """Engine r54+ (pro-r54-06): ``[--webrtc-direct-stun]`` for a launch with no proxy whose WebRTC IP is this
    machine's own (see ``direct_stun_eligible``). The browser then sends real STUN binding requests instead of
    fabricating the server-reflexive candidate, so a page's own STUN server sees the request the candidate
    came from, as with stock Chrome. The engine re-checks that no proxy is set; a proxy in the caller's own
    args skips it here too. Older engines never get the switch."""
    if not eligible or any(str(a).startswith(("--proxy-server", "--proxy-pac-url")) for a in (user_args or ())):
        return []
    return ["--webrtc-direct-stun"] if engine_supports_switch(exe, "webrtc-direct-stun") else []


def warn_stock_runtime_cloud(enabled=None, quiet=False):
    """A cloud browser does not take ``stock_runtime``: say so once per process when it is on."""
    if stock_runtime_wanted(enabled):
        from ._warnings import warn_once
        warn_once("stock-runtime-cloud",
                  "stock_runtime (CLEARCOTE_STOCK_RUNTIME) only applies to local and Docker launches; a cloud "
                  "browser does not take it, so it was not applied.", quiet)


# -- Runtime.addBinding bindings across navigations (engine r54+) ----------------------------------

# Patch 110 also keeps Runtime.addBinding bindings out of documents created after the binding was added, so with
# Playwright expose_function() / expose_binding() fail after page.goto() or a reload (clearcote-browser#43). Engine
# r54 (pro-r54-04) restores only that with this switch and leaves the rest of the suppression on. Off by default. A
# binding exists only when the client adds one, so a launch that adds none looks the same to a page; one that does
# shows the page that binding's global (Playwright: __playwright__binding__), as stock Chrome does. stock_runtime
# already includes it.
RUNTIME_BINDINGS_SWITCH = "--enable-runtime-bindings"
RUNTIME_BINDINGS_ENV = "CLEARCOTE_RUNTIME_BINDINGS"


def runtime_bindings_wanted(value=None):
    """The ``runtime_bindings`` option: an explicit value wins; None follows ``CLEARCOTE_RUNTIME_BINDINGS``."""
    return _option_on(value, RUNTIME_BINDINGS_ENV)


def runtime_bindings_args(exe, enabled=None, present=(), quiet=False):
    """``[--enable-runtime-bindings]`` when ``runtime_bindings`` is on and the engine that will run has the switch;
    else nothing. ``present`` is the command line so far (the SDK's and the caller's): with stock_runtime's switch on
    it the bindings are already restored, and a switch the caller wrote is not added twice. An engine without it
    would ignore it without a word, so it is not passed and the SDK says so once per process."""
    if not runtime_bindings_wanted(enabled):
        return []
    present = [str(a) for a in (present or ())]
    if STOCK_RUNTIME_SWITCH in present:
        return []
    if not engine_supports_switch(exe, RUNTIME_BINDINGS_SWITCH[2:]):
        from ._warnings import warn_once
        warn_once("runtime-bindings-unsupported",
                  "runtime_bindings (CLEARCOTE_RUNTIME_BINDINGS) is on, but this engine does not support it (it needs "
                  "an engine from r54 on), so expose_function() and expose_binding() stop working after a "
                  "navigation. stock_runtime=True (engine r32+) also restores them.", quiet)
        return []
    return [] if RUNTIME_BINDINGS_SWITCH in present else [RUNTIME_BINDINGS_SWITCH]


def warn_runtime_bindings_cloud(enabled=None, quiet=False):
    """A cloud browser does not take ``runtime_bindings``: say so once per process when it is on."""
    if runtime_bindings_wanted(enabled):
        from ._warnings import warn_once
        warn_once("runtime-bindings-cloud",
                  "runtime_bindings (CLEARCOTE_RUNTIME_BINDINGS) only applies to local and Docker launches; a cloud "
                  "browser does not take it, so it was not applied.", quiet)


def serve_needs_no_sandbox(platform=None, uid=None, args=()):
    """serve() as root on Linux needs --no-sandbox (unless the caller already passed it).

    Chromium refuses to start as root without it, and serve spawns the binary itself, so
    Playwright's own --no-sandbox is missing: ``clearcote serve`` in a root container just timed out."""
    platform = sys.platform if platform is None else platform
    return str(platform).startswith("linux") and uid == 0 and "--no-sandbox" not in (args or ())


#: What Chromium prints when its Linux sandbox cannot start: the setuid helper is not root-owned
#: 4755 ("The SUID sandbox helper binary was found, but is not configured correctly"), there is no
#: sandbox at all ("No usable sandbox!"), or the namespace sandbox was refused ("Failed to move to
#: new namespace", "unshare(CLONE_NEWUSER)" errors).
_SANDBOX_FAILURE = re.compile(r"sandbox|namespace", re.IGNORECASE)


def serve_sandbox_retry(platform=None, args=(), stderr_tail=""):
    """True when a served browser that EXITED before its CDP endpoint came up should get one more
    start with --no-sandbox: Linux, the caller did not pass --no-sandbox, and the browser's last
    output names Chromium's sandbox.

    serve_needs_no_sandbox covers root. A normal user hits the same wall where the namespace
    sandbox cannot start and the setuid helper next to a user-space download is not root-owned
    4755: in Docker under the default seccomp profile (the Hermes Agent image runs as user
    ``hermes``), or on a host with unprivileged user namespaces switched off (Ubuntu 24's AppArmor
    rule). Chromium aborts at once, and serve() used to report a timeout. Only a failed start is
    retried, so a host where the sandbox works keeps it, Clearcote's own Docker image with its
    seccomp profile among them."""
    platform = sys.platform if platform is None else platform
    return (str(platform).startswith("linux") and "--no-sandbox" not in (args or ())
            and bool(_SANDBOX_FAILURE.search(stderr_tail or "")))


def serve_infobar_args(headless, args=()):
    """The switch that keeps the engine's "unsupported command-line flag" warning bar off a served
    browser.

    Any flag on Chromium's list raises it, --no-sandbox among them (which serve adds as root on
    Linux), and it lands on the first tab: 56px off that tab's innerHeight, a frame (outer - inner)
    no other tab and no real Chrome has. launch() never shows it: Playwright starts that browser
    without a startup window, and passes --disable-infobars to a persistent context.

    - Headless: --disable-infobars, the same switch. Chromium honours it only in headless, where it
      suppresses infobars and nothing else, so every headless serve gets it.
    - Headed: Chromium ignores --disable-infobars. The one switch that drops the warning is
      --test-type, which also turns on test-harness behaviour (chrome.test in extension pages, no
      component extensions with background pages, no OS integration for installed web apps), none
      of it visible to a page. So only with --no-sandbox, the flag root on Linux cannot run without,
      and bare: --test-type=webdriver would also waive Payment Request's user-interaction check."""
    def has(switch):
        return any(a == switch or str(a).startswith(switch + "=") for a in (args or ()))
    if headless:
        return [] if has("--disable-infobars") else ["--disable-infobars"]
    return ["--test-type"] if has("--no-sandbox") and not has("--test-type") else []
