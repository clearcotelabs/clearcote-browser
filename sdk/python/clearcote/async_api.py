"""Clearcote — async Playwright drop-in (Python).

    import asyncio
    from clearcote.async_api import launch

    async def main():
        browser = await launch(fingerprint="seed-123", platform="windows")
        page = await browser.new_page()
        await page.goto("https://abrahamjuliot.github.io/creepjs/")
        await browser.close()

    asyncio.run(main())

Same API + options as ``clearcote.launch`` (fingerprint/persona/proxy/geoip/profile/canvas-bridge —
everything maps to the same engine switches), but returns Playwright **async** objects so it works
inside an asyncio event loop, where the sync API raises
``It looks like you are using Playwright Sync API inside the asyncio loop``.

Each launched browser/context owns its Playwright driver and stops it on ``close()``.

``launch(cloud=True)`` (or ``CLEARCOTE_CLOUD=1``) returns the same async ``Browser`` connected to a
hosted session instead; :class:`AsyncCloud` is the asyncio client for the rest of the hosted API.
"""

import asyncio
import os
import sys
import tempfile
import time

from . import (  # shared sync helpers
    _headed_no_viewport, _headless_geometry_kwargs, _prepare, _acquire_lease_from_kwargs,
    _is_win_launch_race, _is_stale_token_refusal, _with_geometry_args, _profile_dir_remover,
    _browser_process_files, _drop_cloud_credentials, _release_launch_token, _FIT, _call_geometry,
    _start_request_route, _close_route_with,
)
from . import _refuse_context_proxy, _webrtc_shows_own_ip
from ._reqproxy import close_on_failure
from .cloud import AsyncCloud, CloudError, CloudTimeoutError, cloud_requested, launch_cloud_async, launch_cloud_firefox_async, verify_webhook
from ._docker import docker_requested, launch_docker_async
from ._launchopts import DEFAULT_IGNORED_ARGS
from ._httpcache import refuse_without_profile, with_http_cache_async
from ._geometry import apply_headless_geometry, place_window_async
from ._license import inject_run_token
from ._fonts import apply_font_env, check_font_dirs
from ._shaderdialect import apply_shader_dialect
from . import _persona  # r51+: server-side personas (the signed persona token)
from . import _firefox, _personaenv
from ._colorscheme import (default_color_scheme, engine_decides_color_scheme,
                           install_color_scheme_default_async)
from ._humanize_async import install_humanize, install_humanize_on_context
from ._hzoptions import ClearcoteStrictError, HumanizeOptions  # noqa: F401  (re-exported)
from ._agent import run_agent_task_async
from ._profile import Profile, list_profiles, load_profile
from ._render_async import check_render_coherence
from .download import ensure_binary, warm_files
from .geoip import GeoipError, resolve_geo, resolve_geo_detailed  # noqa: F401  (re-exported)
from .release import RELEASE

from . import __version__ as __version__  # re-export the package version

from ._hold import press_and_hold_async as press_and_hold
from ._challenge import IsolatedEvaluateError  # noqa: F401  (re-exported)
from ._challenge import isolated_evaluate_async as isolated_evaluate
from ._challenge import wait_for_challenge_async as wait_for_challenge

__all__ = [
    "HumanizeOptions",
    "ClearcoteStrictError",
    "launch",
    "press_and_hold",
    "isolated_evaluate",
    "wait_for_challenge",
    "IsolatedEvaluateError",
    "launch_persistent_context",
    "launch_agent",
    "executable_path",
    "download",
    "run_agent_task",
    "resolve_geo",
    "Profile",
    "list_profiles",
    "load_profile",
    "check_render_coherence",
    "AsyncCloud",
    "CloudError",
    "CloudTimeoutError",
    "verify_webhook",
    "RELEASE",
    "__version__",
]


def _prepare_releasing(kwargs, lease):
    """_prepare (looked up at call time, so tests can patch it), releasing the lease handle if it
    raises (e.g. GeoipError before any browser starts)."""
    try:
        return _prepare(kwargs)
    except BaseException:
        if lease:
            try:
                lease.stop()
            except Exception:  # noqa: BLE001
                pass
        raise


async def executable_path(executable_path=None, cache_dir=None, quiet=False, auto_update=None,
                          version=None, license_key=None, license_api_base=None,
                          release_channel=None):
    """Resolve the Clearcote chrome.exe path (download/verify if needed). Runs the blocking
    resolve in a thread so it never stalls the event loop."""
    from . import executable_path as _sync_executable_path
    return await asyncio.to_thread(
        _sync_executable_path, executable_path, cache_dir, quiet, auto_update, version,
        license_key, license_api_base, release_channel)


async def download(cache_dir=None, quiet=False, auto_update=None, version=None, license_key=None,
                   license_api_base=None, release_channel=None):
    """Pre-fetch + verify the Clearcote binary without launching (off-loop). Returns the path."""
    if version is None and license_key is None and license_api_base is None and release_channel is None:
        return await asyncio.to_thread(
            ensure_binary, cache_dir=cache_dir, quiet=quiet, auto_update=auto_update)
    from . import download as _sync_download
    return await asyncio.to_thread(
        _sync_download, cache_dir, quiet, auto_update, version, license_key, license_api_base,
        release_channel)


def _bind_driver(closable, pw):
    """Stop the owned Playwright driver when this browser/context is closed."""
    orig_close = closable.close

    async def close(*args, **kwargs):
        try:
            return await orig_close(*args, **kwargs)
        finally:
            try:
                await pw.stop()
            except Exception:  # noqa: BLE001
                pass

    closable.close = close


def _install_headed_viewport(browser):
    """Default a headed browser's new pages/contexts to no_viewport (async)."""
    orig_new_page, orig_new_context = browser.new_page, browser.new_context

    async def new_page(**kw):
        if "viewport" not in kw and "no_viewport" not in kw:
            kw["no_viewport"] = True
        return await orig_new_page(**kw)

    async def new_context(**kw):
        if "viewport" not in kw and "no_viewport" not in kw:
            kw["no_viewport"] = True
        return await orig_new_context(**kw)

    browser.new_page, browser.new_context = new_page, new_context


async def _install_window_fixup(container, args, geom=_FIT):
    """Async mirror of the sync ``_install_window_fixup``: the geometry plan's window step (the
    work-area fit, or an r39+ persona window's position reconcile), once, on the first page."""
    done = []

    async def fit(page):
        if done:
            return page
        done.append(True)
        await place_window_async(page, args, geom)
        return page

    pages = getattr(container, "pages", None)
    if pages:
        await fit(pages[0])
        return
    orig_new_page = container.new_page

    async def new_page(**kw):
        return await fit(await orig_new_page(**kw))

    container.new_page = new_page


def _install_headless_geometry(browser, args=None, geom=None):
    """Default a headless browser's new pages/contexts to ``no_viewport`` plus the window step per
    new window (async mirror of the sync installer). Any per-call geometry option keeps the caller
    in control of the viewport."""
    orig_new_page, orig_new_context = browser.new_page, browser.new_context

    def _merge(kw):
        if not any(k in kw for k in ("viewport", "no_viewport", "screen")):
            kw["no_viewport"] = True
        return kw

    async def new_page(**kw):
        kw = _merge(kw)
        page = await orig_new_page(**kw)
        await place_window_async(page, args, _call_geometry(geom, kw))
        return page

    async def new_context(**kw):
        kw = _merge(kw)
        context = await orig_new_context(**kw)
        await _install_window_fixup(context, args, _call_geometry(geom, kw))
        return context

    browser.new_page, browser.new_context = new_page, new_context


def _install_context_proxy_guard(browser, own_ip):
    """Async mirror of the sync guard: no context with its own proxy while WebRTC shows this machine's IP."""
    if not own_ip:
        return
    orig_new_page, orig_new_context = browser.new_page, browser.new_context

    async def new_page(**kw):
        _refuse_context_proxy(kw)
        return await orig_new_page(**kw)

    async def new_context(**kw):
        _refuse_context_proxy(kw)
        return await orig_new_context(**kw)

    browser.new_page, browser.new_context = new_page, new_context


async def _start_driver():
    from playwright.async_api import async_playwright
    from ._pwevents import quiet_driver
    with quiet_driver():
        return await async_playwright().start()


async def _launch_attempt_async(do_launch, exe):
    """Async twin of the sync ``_launch_attempt``."""
    started = time.time()
    try:
        return await do_launch(exe)
    except Exception as exc:  # noqa: BLE001
        if _is_win_launch_race(exc):
            from ._winlaunch import remove_failed_launch_dirs
            await asyncio.to_thread(remove_failed_launch_dirs, exc, started)
        raise


async def _win_av_retry_async(do_launch, exe):
    """Async mirror of the sync ``_win_av_retry``: launch from this build's recovered copy when
    one exists, else probe the cached exe (suspended CreateProcess) with re-scan + back-off and
    launch it once the probe passes, else copy the build once to ``~/.clearcote/recovered/`` and
    launch from there. See _winlaunch for why a cached build can refuse to start in place.
    Pass-through on non-Windows.

    Without this the async API launched the engine directly and surfaced the raw
    'spawn UNKNOWN' (the sync API has had this workaround; the async API did not)."""
    if sys.platform != "win32":
        return await do_launch(exe)
    from . import _winlaunch

    ready = await asyncio.to_thread(_winlaunch.recovered_exe, exe)
    if ready:
        return await _launch_attempt_async(do_launch, ready)
    for i in range(3):
        failure = await asyncio.to_thread(_winlaunch.spawn_error, exe)
        if failure is None or not _winlaunch.is_sxs_error(failure):
            try:
                return await _launch_attempt_async(do_launch, exe)
            except Exception as exc:  # noqa: BLE001
                if not _is_win_launch_race(exc):
                    raise
        await asyncio.to_thread(warm_files, os.path.dirname(exe))
        await asyncio.sleep(0.8 * (i + 1))
    copy = await asyncio.to_thread(_winlaunch.make_recovered_copy, exe, warm_files)
    return await _launch_attempt_async(do_launch, copy)


async def _retry_on_stale_run_token_async(lease, pw_kwargs, launch_token, start):
    """Async twin of the sync ``_retry_on_stale_run_token``: if the engine refuses the run-token as older
    than one it has accepted on this machine, mint a fresh one (off the event loop) and launch once more."""
    try:
        return await start()
    except Exception as exc:  # noqa: BLE001
        refresh = getattr(lease, "refresh_token", None)
        if refresh is None or not _is_stale_token_refusal(exc) or not await asyncio.to_thread(refresh):
            raise
        inject_run_token(pw_kwargs, lease.token, launch_token[0] if launch_token else None)
        return await start()


async def _retry_on_stale_host_vendor_async(exe, persona_args, pw_kwargs, lease, start):
    """Async twin of the sync ``_retry_on_stale_host_vendor``: a persona the engine refuses as "generated for
    another host GPU vendor" is fetched again for the GPU it named (off the event loop), then one more launch."""
    try:
        return await start()
    except Exception as exc:  # noqa: BLE001
        if not await asyncio.to_thread(_persona.heal_stale_host_vendor, exe, persona_args, pw_kwargs, lease, exc):
            raise
        return await start()


async def launch(cloud=None, **kwargs):
    """Launch Clearcote and return a Playwright **async** ``Browser``. Same kwargs as the sync
    ``clearcote.launch`` (fingerprint, platform, brand, gpu_*, timezone, accept_language, proxy,
    geoip, profile, canvas_bridge, humanize, ... + any Playwright launch option).

    ``cloud=True`` (or ``CLEARCOTE_CLOUD=1`` with ``cloud`` unset) connects to a hosted session
    instead, exactly like the sync ``launch(cloud=True)``. On macOS it runs the native PRO build
    when licensed on Apple Silicon, else the Clearcote Docker image, as the sync ``launch()`` does
    (``docker=True`` / ``docker=False`` force the choice).

    ``browser="firefox"`` starts the Firefox-based build, as the sync ``launch()`` does.

    For a proxy per context (``browser.new_context(proxy=...)``) launch with ``proxy_per_context=True``:
    WebRTC then gives no address. Without it such a call raises, because WebRTC would show this machine's
    own IP in that context too."""
    firefox = _firefox.wants_firefox(kwargs)
    if cloud_requested(cloud):
        if firefox:
            return await launch_cloud_firefox_async(cloud, kwargs)
        return await launch_cloud_async(cloud, kwargs)
    if firefox:
        return await _firefox.launch_async(kwargs)
    _drop_cloud_credentials(kwargs)
    docker, docker_image = kwargs.pop("docker", None), kwargs.pop("docker_image", None)
    if docker_requested(docker, kwargs):  # an Intel Mac (no native macOS build): the Docker image
        return await launch_docker_async({**kwargs, "docker_image": docker_image})
    refuse_without_profile(kwargs, "The async launch() has none: use async_api.launch_persistent_context() "
                                   "(a fresh directory per run keeps the profile new)")
    return await _launch_incognito(kwargs)


async def _launch_incognito(kwargs):
    gpu_check_quiet = bool(kwargs.get("quiet"))  # read before _prepare pops it (_persona GPU guard)
    # this launch is incognito: no profile to seed a CRLSet into (launch_persistent_context has one)
    if kwargs.pop("crlset", None) not in (None, False):
        print("clearcote: crlset: the async launch() has no profile to seed a CRLSet into; use "
              "launch_persistent_context(). Launching without one", file=sys.stderr)
    kwargs.pop("crlset_timeout", None)
    kwargs["_cc_noise_dir"] = (None, False)  # no folder: a new profile (_noisemode.py)
    # seed reflects the merged/effective fingerprint (profile-aware) -> stable motor persona
    shader_dialect = kwargs.pop("shader_dialect", None)  # popped before _prepare: not a PW option
    persona_env = kwargs.pop("persona_env", None)  # 1021 env mode (_personaenv.py): not a PW option
    font_dirs = check_font_dirs(kwargs.pop("font_dirs", None))  # Linux fontconfig dirs; a typo raises before the lease
    lease = await asyncio.to_thread(_acquire_lease_from_kwargs, kwargs)  # opt-in; None in free mode
    own_ip = _webrtc_shows_own_ip(kwargs)
    exe, args, pw_kwargs, humanize, show_cursor, seed = await asyncio.to_thread(
        _prepare_releasing, kwargs, lease)
    launch_token = lease.bind_launch() if lease else None  # (file, release) or None; r23+ opt-in
    if lease:  # inject CLEARCOTE_RUN_TOKEN (+ the r23+ opt-in token FILE) so the gate lets it launch
        inject_run_token(pw_kwargs, lease.token, launch_token[0])
    await asyncio.to_thread(apply_font_env, exe, pw_kwargs, args, font_dirs)  # Linux: bundled font clones (mirror sync)
    apply_shader_dialect(shader_dialect, pw_kwargs, args)  # after fonts: that helper rebuilds the env
    headed = _headed_no_viewport(pw_kwargs)  # launch() takes no viewport kwarg -> wrap new_page/context
    # Headless: the display switches go on the command line, no_viewport rides on
    # new_page/new_context (see _geometry).
    geom = None if headed else _headless_geometry_kwargs(pw_kwargs, seed, args, exe)
    persona_args = _with_geometry_args(args, geom)
    launch_args = await asyncio.to_thread(_persona.apply_to_pw_kwargs, exe, persona_args, pw_kwargs, lease, quiet=gpu_check_quiet)  # r51+ persona token
    launch_args = _personaenv.apply_to_pw_kwargs(exe, launch_args, pw_kwargs, persona_env)
    # Credentials moved to the engine: Playwright's request API gets a local credential-less forwarder
    # instead of no proxy at all (_reqproxy.py, mirror sync).
    pw = await _start_driver()
    req_route = _start_request_route(pw_kwargs)
    try:
        with close_on_failure(req_route):
            browser = await _retry_on_stale_host_vendor_async(exe, persona_args, pw_kwargs, lease, lambda: (
                _retry_on_stale_run_token_async(lease, pw_kwargs, launch_token, lambda: _win_av_retry_async(
                    lambda e: pw.chromium.launch(executable_path=e, args=launch_args, **pw_kwargs), exe))))
    except BaseException:
        if lease:
            lease.stop()
        _release_launch_token(launch_token)  # a shared paid lease keeps it otherwise (see the sync helper)
        await pw.stop()
        raise
    _bind_driver(browser, pw)
    _close_route_with(browser, "disconnected", req_route)
    if lease:  # release the concurrency slot + remove the run-token file when the browser closes
        def _on_disconnect(_b=None, _lease=lease, _lt=launch_token):
            _lease.stop()
            _lt[1]()
        browser.on("disconnected", _on_disconnect)
    if headed:
        _install_headed_viewport(browser)
    elif geom:
        _install_headless_geometry(browser, args, geom)
    if await asyncio.to_thread(engine_decides_color_scheme, exe):  # r32+ (mirror sync)
        install_color_scheme_default_async(browser)
    await install_humanize(browser, humanize, show_cursor, seed=seed)
    _install_context_proxy_guard(browser, own_ip)
    return browser


async def launch_persistent_context(user_data_dir=None, cloud=None, **kwargs):
    """Launch Clearcote with a persistent profile dir; returns a Playwright **async**
    ``BrowserContext`` (cookies/storage persist in ``user_data_dir``).

    Widevine: on by default for a licensed launch on an r32+ engine, opt-in (``widevine=True``) for a
    free one; ``widevine=False`` or CLEARCOTE_WIDEVINE=0 turns it off (see the sync
    ``launch_persistent_context``).

    ``cloud=True`` with ``profile="name"``: the context of a hosted session on that cloud profile
    (see the sync ``launch_persistent_context``)."""
    firefox = _firefox.wants_firefox(kwargs)
    if cloud_requested(cloud):
        if firefox:
            raise ValueError(_firefox.NO_CLOUD_PROFILE)
        return await launch_cloud_async(cloud, kwargs, persistent=True, user_data_dir=user_data_dir)
    if user_data_dir is None:
        raise TypeError("launch_persistent_context() needs a user_data_dir "
                        "(or cloud=True with profile=\"name\" for a cloud profile)")
    if firefox:
        return await _firefox.launch_persistent_async(user_data_dir, kwargs)
    _drop_cloud_credentials(kwargs)
    return await with_http_cache_async(kwargs, lambda: _launch_persistent_context_local(user_data_dir, kwargs), "close")


async def _launch_persistent_context_local(user_data_dir, kwargs):
    gpu_check_quiet = bool(kwargs.get("quiet"))  # read before _prepare pops it (_persona GPU guard)
    # Whether the folder already held a profile, before the seeding below writes into it (_noisemode.py).
    from ._noisemode import has_chrome_data
    kwargs["_cc_noise_dir"] = (user_data_dir, has_chrome_data(user_data_dir))
    # Automation strip before the Widevine helper (it appends --disable-component-update rather than
    # clobbering ['--enable-automation']) — mirrors the sync path.
    kwargs.setdefault("ignore_default_args", list(DEFAULT_IGNORED_ARGS))
    # Widevine asked for: seed this profile too (as the sync path). The licensed default and the
    # --widevine-cdm-path switch come from _prepare, off the event loop.
    from ._widevine import apply_widevine_launch, widevine_mode
    if widevine_mode(kwargs.get("widevine"), licensed=False) == "explicit":
        await asyncio.to_thread(apply_widevine_launch, user_data_dir, kwargs, kwargs.get("quiet", False))
    # Autofill on where the profile never set it (as the sync path; _autofillpref)
    from ._autofillpref import apply_autofill_prefs
    apply_autofill_prefs(user_data_dir, quiet=kwargs.get("quiet", False))
    # CRLSet (opt-in, see the sync path): seed + un-suppress off the event loop (it may fetch); wait below
    from ._crlset import apply_crlset_launch
    crlset_plan = await asyncio.to_thread(apply_crlset_launch, user_data_dir, kwargs, kwargs.get("quiet", False))
    # seed reflects the merged/effective fingerprint (profile-aware) -> stable motor persona
    shader_dialect = kwargs.pop("shader_dialect", None)  # popped before _prepare: not a PW option
    persona_env = kwargs.pop("persona_env", None)  # 1021 env mode (_personaenv.py): not a PW option
    font_dirs = check_font_dirs(kwargs.pop("font_dirs", None))  # Linux fontconfig dirs; a typo raises before the lease
    lease = await asyncio.to_thread(_acquire_lease_from_kwargs, kwargs)  # opt-in; None in free mode
    exe, args, pw_kwargs, humanize, show_cursor, seed = await asyncio.to_thread(
        _prepare_releasing, kwargs, lease)
    launch_token = lease.bind_launch() if lease else None  # (file, release) or None; r23+ opt-in
    if lease:  # inject CLEARCOTE_RUN_TOKEN (+ the r23+ opt-in token FILE) so the gate lets it launch
        inject_run_token(pw_kwargs, lease.token, launch_token[0])
    await asyncio.to_thread(apply_font_env, exe, pw_kwargs, args, font_dirs)  # Linux: bundled font clones (mirror sync)
    apply_shader_dialect(shader_dialect, pw_kwargs, args)  # after fonts: that helper rebuilds the env
    geom = None
    if _headed_no_viewport(pw_kwargs):  # no_viewport IS a valid persistent-context option
        pw_kwargs["no_viewport"] = True
    else:  # headless: persona owns screen -> fit the window; no persona -> set the display too
        geom = apply_headless_geometry(pw_kwargs, seed, args, exe=exe)
    if await asyncio.to_thread(engine_decides_color_scheme, exe):  # r32+ (mirror sync)
        default_color_scheme(pw_kwargs)
    persona_args = _with_geometry_args(args, geom)  # carries --widevine-cdm-path when on (see _prepare)
    launch_args = await asyncio.to_thread(_persona.apply_to_pw_kwargs, exe, persona_args, pw_kwargs, lease, quiet=gpu_check_quiet)  # r51+ persona token
    launch_args = _personaenv.apply_to_pw_kwargs(exe, launch_args, pw_kwargs, persona_env)
    if crlset_plan:  # the readiness probe's port must bypass a launch proxy, so its server starts first
        launch_args = launch_args + crlset_plan.before_launch(pw_kwargs)
    # As launch(): the request API reaches the proxy through a local forwarder (_reqproxy.py), started after
    # the CRLSet probe (the forwarder is a proxy the browser never uses).
    pw = await _start_driver()
    req_route = _start_request_route(pw_kwargs)
    try:
        with close_on_failure(req_route):
            context = await _retry_on_stale_host_vendor_async(exe, persona_args, pw_kwargs, lease, lambda: (
                _retry_on_stale_run_token_async(lease, pw_kwargs, launch_token, lambda: _win_av_retry_async(
                    lambda e: pw.chromium.launch_persistent_context(
                        user_data_dir, executable_path=e, args=launch_args, **pw_kwargs), exe))))
    except BaseException:
        if lease:
            lease.stop()
        _release_launch_token(launch_token)  # a shared paid lease keeps it otherwise (see the sync helper)
        if crlset_plan:
            crlset_plan.close()
        await pw.stop()
        raise
    _bind_driver(context, pw)
    _close_route_with(context, "close", req_route)
    if lease:  # release the concurrency slot + remove the run-token file when the context closes
        def _on_close(_c=None, _lease=lease, _lt=launch_token):
            _lease.stop()
            _lt[1]()
        context.on("close", _on_close)
    if crlset_plan:  # before anything touches the first tab: it must stay idle on about:blank
        await crlset_plan.wait_async(context)
    if geom:
        await _install_window_fixup(context, args, geom)
    await install_humanize_on_context(context, humanize, show_cursor, seed=seed)
    return context


async def launch_agent(user_data_dir=None, **kwargs):
    """Launch Clearcote ready for the in-browser AI agent; returns a Playwright **async**
    ``BrowserContext``. Set ``agent_llm_key`` (+ optional ``agent_model``), then drive a page with
    ``run_agent_task``. Uses a persistent context (the Actor framework needs a regular profile): a
    fresh temp ``user_data_dir``, deleted when the context closes, unless you pass one to keep."""
    if user_data_dir is not None:
        # the agent drives the LOCAL engine's Actor framework: never a cloud browser
        return await launch_persistent_context(user_data_dir, cloud=False, **kwargs)
    # The sync path's throwaway-profile handling, async: removed once the browser has exited --
    # after close(), or when it went away by itself -- and at interpreter exit; and at once when the
    # launch fails (it used to leak one directory per failed launch). Never on the bare "close"
    # event: that fires while the browser is still writing the profile (see the sync
    # _install_ephemeral_profile_cleanup).
    udd = tempfile.mkdtemp(prefix="clearcote-agent-")
    try:
        context = await launch_persistent_context(udd, cloud=False, **kwargs)
    except BaseException:
        await asyncio.to_thread(_profile_dir_remover(udd, *_browser_process_files(udd)))
        raise
    remove = _profile_dir_remover(udd, *_browser_process_files(udd))
    closing = False
    orig_close = context.close

    async def close(*args, **kw):
        nonlocal closing
        closing = True
        try:
            return await orig_close(*args, **kw)
        finally:
            await asyncio.to_thread(remove)  # waits and retries with sleeps: off the event loop

    async def _on_close(*_a):
        if not closing:
            await asyncio.to_thread(remove)

    context.close = close
    context.on("close", _on_close)
    return context


async def run_agent_task(page, goal, model=None, max_steps=None, plan_json=None):
    """Run an autonomous AI-agent task against an async ``page`` (see the sync ``run_agent_task``).
    The browser must have been launched with ``agent_llm_key``."""
    return await run_agent_task_async(page, goal, model=model, max_steps=max_steps, plan_json=plan_json)
