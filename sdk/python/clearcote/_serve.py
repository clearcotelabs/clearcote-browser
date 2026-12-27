"""clearcote serve — launch the stealth engine with a RAW CDP endpoint that any existing
automation stack attaches to over ``connect_over_cdp`` **without changing its code**:

    from clearcote import serve
    srv = serve(fingerprint="seed-1", platform="windows")   # returns a Server handle
    # Playwright : p.chromium.connect_over_cdp(srv.cdp_url)
    # Puppeteer  : puppeteer.connect({ browserURL: srv.cdp_url })
    # browser-use / Crawl4AI / Stagehand : point the CDP endpoint at srv.cdp_url
    srv.close()

This is the "drop-in for the whole agent ecosystem" mode: unlike ``launch()`` (which spawns and
*owns* a Playwright browser), ``serve()`` leaves a standing browser you attach to.

WHY IT STAYS STEALTHY (the important part):
  * The binary is launched **directly** — NOT through Playwright/Puppeteer — so the
    ``--enable-automation`` flag those frameworks add is **never present**. That flag is what
    flips ``navigator.webdriver`` and the AutomationControlled tells; without it, webdriver stays
    ``false`` and the persona is intact.
  * Attaching a CDP client later adds **no launch flags** (you can't change flags on a running
    browser), so the persona you served with is exactly what the page sees.
  * The engine's ``Runtime.enable`` neutralization (patch 110) keeps the attached CDP client
    undetectable to the page — the classic "CDP is driving me" leak does not fire.
  * The debug port binds to **loopback** with an **origin allowlist**, so a web page cannot reach
    or hijack it.
Net: an ordinary Chrome to the page, an open CDP channel to your tools.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import socket
import subprocess

from ._autofillpref import apply_autofill_prefs
from . import _persona  # r51+: server-side personas (the signed persona token)
from . import _personaenv
import sys
import collections
import tempfile
import threading
import time
import urllib.request


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _StderrTail:
    """The last lines a served browser wrote to stderr, read on a daemon thread so the pipe never
    fills up and stalls the browser. Memory stays bounded however long the browser runs."""

    def __init__(self, stream, lines=40):
        self._lines = collections.deque(maxlen=lines)
        self._thread = None
        if stream is not None:
            self._thread = threading.Thread(target=self._read, args=(stream,), daemon=True)
            self._thread.start()

    def _read(self, stream):
        try:
            for raw in iter(stream.readline, b""):
                self._lines.append(raw.decode("utf-8", "replace").rstrip()[:400])
        except Exception:  # noqa: BLE001 -- the pipe closed under us: nothing more to read
            pass

    def text(self, wait=2.0):
        """The kept lines; waits up to ``wait`` seconds for a browser that exited to finish writing."""
        if self._thread is not None:
            self._thread.join(wait)
        return "\n".join(line for line in self._lines if line)


def _exit_message(proc, host, port, tail):
    """Why a served browser died before its CDP endpoint came up, with its own last words."""
    last = tail.splitlines()[-8:]
    msg = "clearcote serve: the browser exited with code %s before its CDP endpoint at http://%s:%d came up" % (
        proc.returncode, host, port)
    return msg + (":\n  " + "\n  ".join(last) if last else " (it printed nothing)")


#: Seconds close() gives the browser to exit after SIGTERM before it kills it.
_CLOSE_GRACE = 10.0


def _stop_browser(process, grace):
    """Stop a browser serve() started and wait for it to exit: SIGTERM (TerminateProcess on
    Windows), then SIGKILL once ``grace`` seconds have passed. True once it has exited."""
    for stop, timeout in ((process.terminate, grace), (process.kill, 5.0)):
        try:
            stop()
        except Exception:  # noqa: BLE001 -- already gone
            pass
        try:
            process.wait(timeout=timeout)
            return True
        except Exception:  # noqa: BLE001 -- TimeoutExpired: still running
            pass
    return False


class Server:
    """Handle for a standing clearcote CDP endpoint. Use ``.cdp_url`` with any CDP client.

    close() WAITS FOR THE BROWSER TO EXIT, then removes what it leaves in the temp directory: the
    profile serve() made, and on Linux and macOS the browser's singleton-socket directory
    (org.chromium.Chromium.*), whichever profile it ran on. A browser stopped with a signal never
    removes that directory itself: every serve() + close() left one behind.
    """

    def __init__(self, process, host, port, user_data_dir, own_udd, lease=None, launch_token=None):
        from . import _browser_process_files

        self.process = process
        self.host = host
        self.port = port
        self.user_data_dir = user_data_dir
        self._own_udd = own_udd
        self._lease = lease  # licence handle, released in close(); None in free mode
        self._launch_token = launch_token  # (file, release) for CLEARCOTE_RUN_TOKEN_FILE, or None
        self._closed = False
        # Now, while the browser runs: one that shuts down cleanly unlinks it from the profile.
        self._socket_dir = _browser_process_files(user_data_dir)[1]

    @property
    def cdp_url(self) -> str:
        """The HTTP CDP base — pass to ``connect_over_cdp`` / ``puppeteer.connect({browserURL})``."""
        return "http://%s:%d" % (self.host, self.port)

    @property
    def ws_url(self):
        """The browser-level WebSocket URL (for clients that want ``connect({browserWSEndpoint})``)."""
        try:
            with urllib.request.urlopen(self.cdp_url + "/json/version", timeout=5) as r:
                return json.load(r).get("webSocketDebuggerUrl")
        except Exception:
            return None

    @property
    def pid(self):
        """OS process id of the browser."""
        return getattr(self.process, "pid", None)

    def is_alive(self) -> bool:
        return self.process.poll() is None

    def close(self):
        """Stop the browser and wait for it to exit (SIGTERM, then SIGKILL after 10 s), release the
        licence slot, then remove the temp profile serve() made and the browser's socket directory."""
        if self._closed:
            return
        self._closed = True
        from . import _browser_process_files, _profile_dir_remover

        socket_dir = self._socket_dir or _browser_process_files(self.user_data_dir)[1]
        _stop_browser(self.process, _CLOSE_GRACE)
        if self._lease:
            try:
                self._lease.stop()  # release the concurrency slot back to the plan
            except Exception:  # noqa: BLE001 -- licence teardown must never break shutdown
                pass
        if self._launch_token:
            try:
                self._launch_token[1]()  # remove the run-token file
            except Exception:  # noqa: BLE001 -- best-effort; the file is in a temp dir
                pass
        if self._own_udd:
            # retried while the browser's handles outlive it (Windows); a directory that will not go
            # is left to the interpreter-exit sweep
            _profile_dir_remover(self.user_data_dir, socket_dir=socket_dir)()
        elif socket_dir:
            shutil.rmtree(socket_dir, ignore_errors=True)
        atexit.unregister(self.close)  # one per serve() would otherwise pile up

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()


def serve(port=None, host="127.0.0.1", allow_origins=None, user_data_dir=None,
          headless=True, ready_timeout=30.0, quiet=False, window_size=None, **kwargs):
    from ._httpcache import take_http_cache

    kwargs["quiet"] = quiet  # read by take_http_cache's warning, popped again below
    release = take_http_cache(kwargs)
    kwargs.pop("quiet")
    if release is None:
        return _serve_now(port, host, allow_origins, user_data_dir, headless, ready_timeout, quiet, window_size,
                          **kwargs)
    try:
        srv = _serve_now(port, host, allow_origins, user_data_dir, headless, ready_timeout, quiet, window_size,
                         **kwargs)
    except BaseException:
        release()
        raise
    close = srv.close

    def _close():  # the slot stays held until close() has stopped the browser (or the interpreter exits)
        try:
            close()
        finally:
            release()
    srv.close = _close
    return srv


def _serve_now(port=None, host="127.0.0.1", allow_origins=None, user_data_dir=None,
               headless=True, ready_timeout=30.0, quiet=False, window_size=None, **kwargs):
    """Launch clearcote and expose a raw CDP endpoint; return a :class:`Server`.

    ``port``          bound port (default: a free ephemeral port; pass 9222 for the conventional one).
    ``host``          bind address — keep it loopback (default 127.0.0.1) for stealth + safety.
    ``allow_origins`` CDP ``--remote-allow-origins`` value (default: the loopback origins only). Pass
                      ``"*"`` only for trusted local use.
    ``user_data_dir`` persistent profile dir (default: a fresh temp dir, removed on close).
    ``headless``      run headless (default True; pass False for a visible window).
    ``window_size``   headless: the outer window size, ``{"width", "height"}`` (or a pair) in CSS px,
                      clamped to the display's work area so the window can never be larger than its
                      screen. Default: the whole work area (a maximized window). Ignored when headed,
                      and when ``args`` carries a window or display switch (the caller then owns
                      geometry).
    ``inherit_env``   True (default): the browser inherits this process's whole environment. False: only
                      the variables a browser needs (system paths, home and temp folders, display, locale,
                      fonts; see ``_childenv``), so credentials an embedding application keeps in its
                      environment never reach the browser. The SDK's own variables are added either way.
    ``env``           extra variables for the browser, added over the inherited ones (the SDK's own
                      variables are added after them).
    ``license_fallback`` True (default): with no ``license_key`` / ``offline_key`` the SDK looks for one in
                      CLEARCOTE_LICENSE_KEY / CLEARCOTE_OFFLINE_KEY and ~/.clearcote/license.key. False: only
                      the key passed here counts, so a caller that has none runs the free engine; a run token
                      inherited from the environment is dropped too.
    All other kwargs (fingerprint, platform, proxy, geoip, timezone, ...) are the persona options
    ``launch()`` accepts.
    """
    # Lazy import to avoid a circular import at module load (this module is imported by __init__).
    from . import _acquire_lease_from_kwargs, _prepare_or_release, _win_av_retry
    from ._fonts import check_font_dirs, linux_font_env, linux_locale_env
    from ._geometry import fit_served_window, served_geometry, validate_window_size
    from ._launchopts import serve_infobar_args, serve_needs_no_sandbox, serve_sandbox_retry
    from ._shaderdialect import resolve_shader_dialect, shader_dialect_env
    from ._warnings import emit_warnings, serve_exposure_warnings
    from ._childenv import check_env_options, serve_base_env

    inherit_env = kwargs.pop("inherit_env", True)
    caller_env = kwargs.pop("env", None)  # launch() hands it to Playwright; serve() starts the browser itself
    check_env_options(inherit_env, caller_env)  # before a lease or a temp dir exists
    license_fallback = kwargs.get("license_fallback", True)  # popped by _acquire_lease_from_kwargs
    window_size = validate_window_size(window_size)
    light_stealth = bool(kwargs.get("light_stealth"))

    kwargs.pop("headless", None)  # serve() drives headless directly via --headless=new
    # ...so _prepare cannot see it: tell it explicitly (the GPU-blocklist rule depends on headed).
    # serve launches the binary directly, so Playwright's SwiftShader default is never added here.
    kwargs["_cc_headed"] = not headless
    # ...and never carries Playwright's --disable-features, so _prepare has nothing to replace.
    kwargs["_cc_direct"] = True
    shader_dialect = kwargs.pop("shader_dialect", None)  # an env var for the GPU process, not a switch
    persona_env = kwargs.pop("persona_env", None)  # 1021 env mode (_personaenv.py): not a switch
    resolve_shader_dialect(shader_dialect, [])  # a typo raises here, before a lease or a temp dir exists
    font_dirs = check_font_dirs(kwargs.pop("font_dirs", None))  # Linux fontconfig dirs: likewise
    # License (opt-in, inert in free mode). This MUST run before _prepare: it converts license_key
    # into the _cc_pro tuple _prepare needs to select the gated binary. Without it serve() silently
    # dropped the key and launched the FREE engine for a licensed caller -- and even had it resolved
    # the PRO engine, the gate would have refused to start without CLEARCOTE_RUN_TOKEN below.
    # launch()/launch_persistent_context() and Node's serve() have always done this.
    # One noise per profile for a new folder (or serve's own temp one), the remembered mode for a known one.
    from ._noisemode import has_chrome_data
    kwargs["_cc_noise_dir"] = (user_data_dir, bool(user_data_dir) and has_chrome_data(user_data_dir))
    lease = _acquire_lease_from_kwargs(kwargs)
    # Build the full stealth arg set exactly like launch() does (fingerprint + privacy-sandbox +
    # webrtc leak-proofing + proxy + feature-merge + geoip), then launch the binary ourselves.
    exe, args, pw_kwargs, _humanize, _show, _seed = _prepare_or_release(kwargs, lease)

    port = int(port) if port else _free_port()
    own_udd = user_data_dir is None
    if own_udd:
        user_data_dir = tempfile.mkdtemp(prefix="clearcote-serve-")
    apply_autofill_prefs(user_data_dir, quiet=quiet)  # autofill on where the profile never set it (_autofillpref)
    origins = allow_origins if allow_origins is not None else \
        "http://%s:%d,http://localhost:%d" % (host, port, port)
    # A non-loopback bind or a "*" origin list hands the browser to whoever can reach the port.
    emit_warnings(serve_exposure_warnings(host, origins), quiet=quiet)

    cdp = [
        "--remote-debugging-port=%d" % port,
        "--remote-debugging-address=%s" % host,
        "--remote-allow-origins=%s" % origins,
        "--user-data-dir=%s" % user_data_dir,
    ]
    if headless:
        cdp.append("--headless=new")
    # A Playwright proxy dict can't be applied without Playwright; forward the server as
    # --proxy-server for the direct launch (authed proxies: answer Fetch.authRequired over CDP,
    # or use launch()/launch_persistent_context() which handle proxy auth for you).
    prox = pw_kwargs.get("proxy")
    if isinstance(prox, dict) and prox.get("server"):
        cdp.append("--proxy-server=%s" % prox["server"])
    # Headless geometry for a raw endpoint: the display and window are set browser-wide, since no
    # client's context options or CDP overrides would reach every page (see _geometry).
    geometry = served_geometry(args, _seed, light_stealth=light_stealth, headless=headless, exe=exe,
                               window_size=window_size)

    def finish_cdp(no_sandbox):
        c = cdp + (["--no-sandbox"] if no_sandbox else [])
        # ...and the warning bar that flag (or any of the caller's on Chromium's list) puts on the first tab.
        c.extend(serve_infobar_args(headless, args + c))
        if geometry:
            c.extend(geometry["args"])
        return c

    # Chromium refuses to start as root without --no-sandbox, and serve spawns the binary itself, so
    # Playwright's own --no-sandbox is missing: `clearcote serve` in a root container just timed out.
    as_root = serve_needs_no_sandbox(sys.platform, getattr(os, "getuid", lambda: None)(), args)
    cdp_retry = None if as_root else finish_cdp(True)  # a normal user whose sandbox fails: see below
    cdp = finish_cdp(as_root)

    launch_token = lease.bind_launch() if lease else None  # (file, release) or None; r23+ opt-in
    # The caller's env= last of the base, the SDK's own variables after it (it needs them to launch).
    env = serve_base_env(inherit_env, caller_env, keep_run_token=bool(license_fallback))
    env.update(linux_font_env(exe, font_dirs, args))  # Linux: FONTCONFIG_FILE -> bundled font clones (no-op elsewhere)
    env.update(linux_locale_env(args))  # Linux: UI locale from --lang (no-op elsewhere)
    # Windows claim on a non-Windows host -> HLSL from WEBGL_debug_shaders, as launch() does.
    shader_dialect_env(shader_dialect, args, env)
    if lease and lease.token:
        # The PRO engine's gate reads this once at startup and exits if it is missing or invalid.
        env["CLEARCOTE_RUN_TOKEN"] = lease.token
        if launch_token:
            # A supporting engine (r23+) re-reads this file so revoke/check-in/over-limit stops a
            # running free browser. Older engines ignore it. Additive: the token above is unchanged.
            env["CLEARCOTE_RUN_TOKEN_FILE"] = launch_token[0]

    # Launched DIRECTLY (no automation framework) -> no --enable-automation -> webdriver stays false.
    # Wrap in _win_av_retry so a just-extracted binary survives the Windows SxS/AV first-launch race
    # ("spawn UNKNOWN"), same as launch(): warm + back off + retry, then recover from a fresh copy.
    args, env = _persona.apply(exe, args, env, lease, quiet=quiet)  # r51+: the signed persona token (server-side personas)
    args, env = _personaenv.apply(exe, args, env, persona_env)  # persona off the browser's argv (1021)
    def start(switches):
        p = _win_av_retry(
            lambda e: subprocess.Popen([e] + args + switches, env=env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE),
            exe)
        tail = _StderrTail(getattr(p, "stderr", None))
        deadline = time.time() + ready_timeout
        while time.time() < deadline:
            if p.poll() is not None:
                return p, tail, False
            try:
                urllib.request.urlopen("http://%s:%d/json/version" % (host, port), timeout=1)
                return p, tail, True
            except Exception:
                time.sleep(0.25)
        return p, tail, False

    proc, tail, ready = start(cdp)
    if not ready and proc.poll() is not None and cdp_retry is not None \
            and serve_sandbox_retry(sys.platform, args, tail.text()):
        # A normal user where Chromium's sandbox cannot start (a container under Docker's default
        # seccomp profile, a host with user namespaces off): it aborted at once. Once more without it.
        if not quiet:
            sys.stderr.write(
                "[clearcote] warning: Chromium's sandbox cannot start on this host (no user namespaces, and "
                "the setuid helper is not root-owned); starting the browser again with --no-sandbox.\n")
            sys.stderr.flush()
        proc, tail, ready = start(cdp_retry)
    srv = Server(proc, host, port, user_data_dir, own_udd, lease=lease, launch_token=launch_token)
    if not ready:
        exited = proc.poll() is not None
        message = _exit_message(proc, host, port, tail.text()) if exited else (
            "clearcote serve: CDP endpoint at http://%s:%d did not come up within %.0fs" % (host, port, ready_timeout))
        srv.close()  # the browser, the licence slot, the run-token file and the temp directories
        raise RuntimeError(message)
    atexit.register(srv.close)
    # Before any client attaches: the window onto the work area (and, under a persona, the headless
    # display onto the persona's). Its own connection, closed again; never fails the launch.
    if geometry and geometry.get("fit", True):  # a caller's own --window-position keeps its place
        fit_served_window(srv.ws_url, geometry["persona"], window_size, native=geometry.get("native", False))
    if not quiet:
        sys.stderr.write(
            "[clearcote] CDP endpoint ready: %s\n"
            "            attach any client: connect_over_cdp(%r) / puppeteer.connect({browserURL})\n"
            % (srv.cdp_url, srv.cdp_url))
    return srv


def _parse_proxy(s):
    """Parse ``[scheme://][user:pass@]host:port`` into Playwright's proxy dict."""
    from urllib.parse import urlparse
    u = urlparse(s if "://" in s else "http://" + s)
    server = "%s://%s%s" % (u.scheme or "http", u.hostname or "", ":%d" % u.port if u.port else "")
    d = {"server": server}
    if u.username:
        d["username"] = u.username
    if u.password:
        d["password"] = u.password
    return d


def _cli_main(argv=None):
    """``clearcote-serve`` — start a standing stealth CDP endpoint and block until Ctrl-C.
    Prints the CDP URL to stdout (scriptable); logs go to stderr."""
    import argparse

    ap = argparse.ArgumentParser(
        prog="clearcote-serve",
        description="Launch clearcote with a raw CDP endpoint any Playwright / Puppeteer / "
                    "browser-use / Crawl4AI client attaches to over connect_over_cdp. Stays "
                    "stealthy: launched directly (no --enable-automation), navigator.webdriver=false, "
                    "Runtime.enable neutralized, port bound to loopback with an origin allowlist.")
    ap.add_argument("--port", type=int, default=9222, help="CDP port (default 9222; use 0 for an ephemeral port)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default loopback — keep it local for safety)")
    ap.add_argument("--allow-origins", default=None,
                    help="--remote-allow-origins value (default: the loopback origins only; '*' for trusted local use)")
    ap.add_argument("--headed", action="store_true", help="show a visible window (default: headless)")
    ap.add_argument("--user-data-dir", default=None, help="persistent profile dir (default: a temp dir removed on exit)")
    ap.add_argument("--fingerprint", default=None, help="persona seed (stable identity across launches)")
    ap.add_argument("--platform", default=None, choices=["windows", "linux", "macos", "android"])
    ap.add_argument("--brand", default=None, help="Chrome | Edge | Opera | Vivaldi")
    ap.add_argument("--proxy", default=None, help="proxy, e.g. http://user:pass@host:port")
    ap.add_argument("--timezone", default=None, help="IANA timezone, e.g. America/New_York")
    ap.add_argument("--accept-language", dest="accept_language", default=None, help="e.g. en-US,en")
    ap.add_argument("--geoip", action="store_true",
                    help="fail when the egress region cannot be resolved (geoip is on by default; "
                         "CLEARCOTE_GEOIP=0 turns it off)")
    ap.add_argument("--executable", default=None, help="path to the clearcote chrome binary (optional; auto-downloaded)")
    a = ap.parse_args(argv)

    persona = {}
    for k in ("fingerprint", "platform", "brand", "timezone", "accept_language"):
        v = getattr(a, k)
        if v is not None:
            persona[k] = v
    if a.geoip:
        persona["geoip"] = True
    if a.executable:
        persona["executable_path"] = a.executable
    if a.proxy:
        persona["proxy"] = _parse_proxy(a.proxy)

    srv = serve(port=(a.port or None), host=a.host, allow_origins=a.allow_origins,
                user_data_dir=a.user_data_dir, headless=not a.headed, **persona)
    print(srv.cdp_url, flush=True)  # stdout: just the URL, so callers can capture it
    sys.stderr.write("[clearcote] serving — press Ctrl-C to stop.\n")
    try:
        while srv.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()
    return 0


serve.__doc__ = _serve_now.__doc__
