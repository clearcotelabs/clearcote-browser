"""Server-side personas (engine r51+): fetch the signed persona token for a launch and hand it to the engine.

From r51 the engine derives no persona of its own. The launcher asks the persona service for one -- with the
run token it just leased, the persona switches it is about to launch with (the *selector*) and the one fact of
this machine the generator needs (the host GPU vendor) -- and passes the signed answer to the browser in
``CLEARCOTE_PERSONA_TOKEN``, next to ``CLEARCOTE_RUN_TOKEN``. Every launch gets one, persona or not: a selector
without a seed yields the persona the engine computed for seed 0 up to r50, so a launch with no fingerprint
behaves exactly as before. The engine checks the token's signature and that it was issued to this licence and
lease for exactly these switches on this machine; it refuses to start without one.

Engines before r51 ignore the variable and keep deriving personas themselves, so this module does nothing for
them (``engine_wants_persona_token``), and the SDK keeps working with either.

A captured profile (``fingerprint_profile``) no longer rides on the command line: its exact JSON text goes to
the service, which hashes it, generates from it and names the hash in the token's selector; the launch carries
``--fingerprint-profile-sha256=<hash>`` so the engine can bind the two. The 24,000-byte argv limit on profiles
is gone with it.

The selector list below mirrors the engine's (``components/ungoogled/persona_token.cc``) and the service's
(``services/cc-persona/src/selector.mjs``): a switch added to one must be added to the others.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time

from ._license import STALE_TOKEN_REFUSAL, LicenseError, _user_agent
from ._net import proxied_request

TOKEN_ENV = "CLEARCOTE_PERSONA_TOKEN"
TOKEN_GZ_ENV = "CLEARCOTE_PERSONA_TOKEN_GZ"
API_ENV = "CLEARCOTE_PERSONA_API"  # comma-separated base URLs; tests and self-hosting
MARKER_SWITCH = "cc-persona-host-facts"  # only an r51+ engine implements it
DEFAULT_HOSTS = ("https://persona.clearcotelabs.com", "https://persona-us.clearcotelabs.com")
# Over this many bytes the token goes gzip + base64 in TOKEN_GZ_ENV (a Windows environment variable holds
# at most 32,767 characters; a macOS persona lists 180 voices).
ENV_INLINE_LIMIT = 30000
REQUEST_TIMEOUT = 8.0
SKEW_SEC = 60

SELECTOR_SWITCHES = frozenset((
    "fingerprint", "fingerprint-platform", "fingerprint-brand", "fingerprint-brand-version",
    "fingerprint-schema", "fingerprint-gpu-vendor", "fingerprint-gpu-renderer", "fingerprint-gpu-draw",
    "fingerprint-gpu-backend-real", "fingerprint-hardware-concurrency", "fingerprint-device-pixel-ratio",
    "fingerprint-color-scheme", "fingerprint-reduced-motion", "fingerprint-webauthn", "fingerprint-bluetooth",
    "fingerprint-webgpu-vendor", "fingerprint-webgpu-architecture", "disable-gpu-string-spoof",
    "disable-gpu-fingerprint", "disable-fingerprint-voices", "canvas-bridge-url", "fingerprint-profile-id",
    "fingerprint-profile-sha256",
))
# The switches the engine's host-GPU-vendor detection reads; the host-facts run carries exactly these.
HOST_FACT_SWITCHES = frozenset((
    "headless", "disable-gpu", "enable-gpu", "use-gl", "use-angle", "use-adapter-luid", "canvas-bridge-url",
    "fingerprint-gpu-host-vendor",
))
PROFILE_SWITCH = "fingerprint-profile"
PROFILE_SHA_SWITCH = "fingerprint-profile-sha256"

_LOCK = threading.Lock()
_TOKENS: dict[str, tuple[str, float]] = {}   # cache key -> (token, exp)
_HOST_FACTS: dict[tuple, dict] = {}


class PersonaServiceError(LicenseError):
    """The persona service refused the launch or could not be reached."""


def _switch(arg):
    if not isinstance(arg, str) or not arg.startswith("--") or len(arg) == 2:
        return None
    name, _sep, value = arg[2:].partition("=")
    return (name, value) if name else None


def engine_wants_persona_token(exe, supports=None) -> bool:
    """Whether ``exe`` is an r51+ engine, which starts only with a persona token."""
    if supports is None:
        from ._launchopts import engine_supports_switch as supports
    return bool(supports(exe, MARKER_SWITCH))


def selector_from_args(args):
    """``(sel, profile_json, args)``: the selector the generator reads from ``args`` (last value wins, as
    Chromium keeps the last copy), the captured profile's exact JSON text when ``--fingerprint-profile`` is
    present, and ``args`` with that switch removed and ``--fingerprint-profile-sha256`` added in its place."""
    sel: dict[str, str] = {}
    profile_json = None
    out = []
    for arg in args:
        s = _switch(arg)
        if s and s[0] == PROFILE_SWITCH:
            raw = base64.b64decode(s[1])
            try:
                raw = gzip.decompress(raw)
            except (OSError, EOFError):
                pass  # an uncompressed profile
            profile_json = raw.decode("utf-8")
            continue
        if s and s[0] in SELECTOR_SWITCHES:
            sel[s[0]] = "1" if s[0] == "canvas-bridge-url" else s[1]
        out.append(arg)
    if profile_json is not None:
        sel.pop(PROFILE_SHA_SWITCH, None)
        out = [a for a in out if not (_switch(a) and _switch(a)[0] == PROFILE_SHA_SWITCH)]
        sha = hashlib.sha256(profile_json.encode("utf-8")).hexdigest()
        sel[PROFILE_SHA_SWITCH] = sha
        out.append(f"--{PROFILE_SHA_SWITCH}={sha}")
    return sel, profile_json, out


def describe_probe(stdout, stderr, returncode):
    """The probe's stdout, or a ``RuntimeError`` saying why there is none. The engine prints a refusal (no lease, a
    FREE token without its file, the clock set back) on stderr only: reading stdout alone turned every one of those
    into "list index out of range"."""
    if returncode == 0 and (stdout or "").strip():
        return stdout
    lines = [line for line in (stderr or "").strip().splitlines() if line.strip()]
    said = re.sub(r"^\[clearcote\]\s*", "", lines[-1].strip()) if lines else ""
    if returncode is not None and returncode < 0:
        why = f"it was stopped by signal {-returncode}"
    elif returncode != 0:
        why = f"it exited with code {returncode}"
    else:
        why = "it exited without output"
    raise RuntimeError(f"{why}: {said[:300]}" if said else why)


def _win_spawn_race(exc):
    """Windows could not start the process: "side-by-side configuration is incorrect" (ERROR_SXS_CANT_GEN_ACTCTX)."""
    m = str(exc).lower()
    return getattr(exc, "winerror", None) == 14001 or "side-by-side" in m or "side by side" in m


def _spawn_probe(exe, run):
    """``run(exe)`` with the launch's recovery (``_win_av_retry``): the probe runs before the launch on the same
    binary, so without it a build Windows will not start in place failed the probe on every launch and the launch's
    own recovery was never reached. From this build's recovered copy when one exists; else in place, then once from
    a new recovered copy."""
    if sys.platform != "win32":
        return run(exe)
    from ._winlaunch import make_recovered_copy, recovered_exe
    from .download import warm_files
    ready = recovered_exe(exe)
    if ready:
        try:
            return run(ready)
        except OSError as e:
            if not _win_spawn_race(e):
                raise
    try:
        return run(exe)
    except OSError as e:
        if not _win_spawn_race(e):
            raise
        first = e
    try:
        copy = make_recovered_copy(exe, warm_files)
    except OSError:
        raise first from None  # the copy failed (disk full, locked files): report the first failure
    return run(copy)


def _run_probe(cmd, env):
    def run(exe):
        return subprocess.run([exe, *cmd[1:]], env=env, capture_output=True, text=True, errors="replace", timeout=30)
    try:
        r = _spawn_probe(cmd[0], run)
    except subprocess.TimeoutExpired:
        raise RuntimeError("it did not answer within 30 s") from None
    except OSError as e:
        raise RuntimeError(f"it could not be started: {e}") from None
    return describe_probe(r.stdout, r.stderr, r.returncode)


def _facts_key(exe, args):
    relevant = tuple(sorted(a for a in args if _switch(a) and _switch(a)[0] in HOST_FACT_SWITCHES))
    try:
        st = os.stat(exe)
        return (os.path.abspath(exe), st.st_size, int(st.st_mtime), relevant), relevant
    except OSError:
        return (str(exe), 0, 0, relevant), relevant


def host_facts(exe, args, run_token, runner=None, env=None):
    """The facts of this machine the generator needs, as the engine itself reports them for a launch with
    these switches: ``chrome --cc-persona-host-facts`` prints ``{"gpu_vendor": ...}`` and exits. Cached per
    (binary, the switches that influence the answer) for the life of this process only.

    Up to 0.70.0 the answer was also kept on disk (``persona-host-facts.json``) and never checked again. The
    vendor is that of the adapter Windows lists first, which changes with a driver install or a Remote Desktop
    session; a saved "none" on a machine that now renders on NVIDIA then failed every launch with "generated for
    another host GPU vendor". The probe takes about 0.1 s, so each process asks once."""
    key, relevant = _facts_key(exe, args)
    with _LOCK:
        if key in _HOST_FACTS:
            return dict(_HOST_FACTS[key])
    if runner is None:
        runner = _run_probe
    # The launch's own env, run-token FILE included: the engine refuses a FREE token without the file, so a probe
    # given only CLEARCOTE_RUN_TOKEN died and every free launch failed before its persona was fetched (0.63.0/0.63.1).
    env = dict(os.environ if env is None else env)
    env["CLEARCOTE_RUN_TOKEN"] = run_token  # the probe runs after the licence gate, like every launch
    env.pop(TOKEN_ENV, None)
    env.pop(TOKEN_GZ_ENV, None)
    try:
        text = runner([exe, f"--{MARKER_SWITCH}", *relevant], env)
        facts = json.loads(text.strip().splitlines()[-1])
        if not isinstance(facts.get("gpu_vendor"), str):
            raise ValueError("no gpu_vendor")
    except Exception as e:  # noqa: BLE001
        raise PersonaServiceError(f"the engine did not report its host facts ({e})") from None
    facts = {"gpu_vendor": facts["gpu_vendor"]}
    with _LOCK:
        _HOST_FACTS[key] = facts
    return dict(facts)


# The engine's refusal when the persona was generated for another GPU vendor than the one it renders on
# (pro-r51-02 Bind): "generated for another host GPU vendor (<token's>, this machine: <engine's>)". The second
# value is exactly what the probe reports ("none" for no hardware GPU), so it can stand in for a new probe.
_STALE_VENDOR = re.compile(r"generated for another host GPU vendor \(([^,()]*), this machine: ([A-Za-z0-9_.-]+)\)")


def stale_host_vendor(exc):
    """``(token's vendor, this machine's vendor)`` when ``exc`` is the engine refusing a persona generated for
    another host GPU vendor, else None."""
    m = _STALE_VENDOR.search(str(exc))
    return (m.group(1), m.group(2)) if m else None


def heal_stale_host_vendor(exe, args, pw_kwargs, lease, exc, **kw):
    """After a launch the engine refused for "another host GPU vendor": take the vendor the engine named as this
    machine's, fetch a persona token for it into ``pw_kwargs["env"]`` and return True so the caller launches once
    more. ``args`` are the launch's args as they were BEFORE :func:`apply_to_pw_kwargs` (a profile still on them).
    False when ``exc`` is anything else."""
    stale = stale_host_vendor(exc)
    if not stale:
        return False
    was, now = stale
    key, _ = _facts_key(exe, args)
    with _LOCK:
        _HOST_FACTS[key] = {"gpu_vendor": now}
    sys.stderr.write(f"clearcote: the GPU this machine renders on changed ({was} -> {now}); "
                     "fetched a persona for it and launching once more\n")
    apply_to_pw_kwargs(exe, args, pw_kwargs, lease, **kw)
    return True


def persona_hosts():
    raw = os.environ.get(API_ENV, "").strip()
    if raw:
        return tuple(h.strip().rstrip("/") for h in raw.split(",") if h.strip())
    return DEFAULT_HOSTS


def fetch_persona_token(run_token, sel, host, profile_json=None, proxy=None, hosts=None, timeout=REQUEST_TIMEOUT):
    """POST the request to the first persona host that answers; ``(token, exp)``. Raises PersonaServiceError
    with the service's reason, or with every host's failure when none answered."""
    body = {"token": run_token, "sel": sel, "host": host}
    if profile_json is not None:
        body["profile_json"] = profile_json
    payload = json.dumps(body)
    failures = []
    for base in hosts or persona_hosts():
        try:
            res = proxied_request(f"{base}/v1/persona", method="POST",
                                  headers={"content-type": "application/json", "User-Agent": _user_agent()},
                                  body=payload, timeout=timeout, proxy=proxy)
        except Exception as e:  # noqa: BLE001 -- network: try the next host
            failures.append(f"{base}: {e}")
            continue
        try:
            answer = res.json()
        except ValueError:
            answer = {}
        if res.ok and isinstance(answer, dict) and isinstance(answer.get("persona_token"), str):
            return answer["persona_token"], float(answer.get("exp") or 0)
        reason = answer.get("error") if isinstance(answer, dict) else None
        reason = reason or f"HTTP {res.status}"
        if res.status in (401, 403, 429) or 400 <= res.status < 500:
            raise PersonaServiceError(f"the persona service refused this launch: {reason}")
        failures.append(f"{base}: {reason}")
    raise PersonaServiceError("no persona service answered (" + "; ".join(failures) + "). The engine cannot "
                              "start without a persona; check outbound HTTPS to persona.clearcotelabs.com.")


def _lease_fields(lease):
    ml = getattr(lease, "_ml", None)
    lease_id = getattr(lease, "lease_id", None) or getattr(ml, "lease_id", None)
    proxy = getattr(lease, "_proxy", None) or getattr(ml, "_proxy", None)
    return lease_id, proxy


def _cache_key(lease_id, sel, host):
    return hashlib.sha256(json.dumps([lease_id, sel, host], sort_keys=True).encode()).hexdigest()


def persona_token_for(lease, sel, host, profile_json=None, fetch=None):
    """A valid persona token for this lease + selector + host, from the cache or the service."""
    lease_id, proxy = _lease_fields(lease)
    key = _cache_key(lease_id, sel, host)
    now = time.time()
    with _LOCK:
        hit = _TOKENS.get(key)
        if hit and hit[1] > now + SKEW_SEC:
            return hit[0]
    fetch = fetch or fetch_persona_token
    token, exp = fetch(lease.token, sel, host, profile_json=profile_json, proxy=proxy)
    with _LOCK:
        _TOKENS[key] = (token, exp)
    return token


def inject_persona_token(env: dict, token: str) -> dict:
    """Put the token in ``env`` the way the engine reads it (gzip + base64 when long)."""
    env.pop(TOKEN_ENV, None)
    env.pop(TOKEN_GZ_ENV, None)
    if len(token) > ENV_INLINE_LIMIT:
        env[TOKEN_GZ_ENV] = base64.b64encode(gzip.compress(token.encode("ascii"), 9)).decode("ascii")
    else:
        env[TOKEN_ENV] = token
    return env


class _EnvLease:
    """A run token the CALLER put in the environment (``CLEARCOTE_RUN_TOKEN`` or ``_FILE``), as a lease: a
    launcher that mints its own run tokens (the hosted gateway does) gets a persona token too."""

    def __init__(self, token):
        self.token = token
        try:
            body = token.split(".")[0]
            body += "=" * (-len(body) % 4)
            self.lease_id = json.loads(base64.urlsafe_b64decode(body.encode()).decode("utf-8")).get("lease")
        except Exception:  # noqa: BLE001 -- junk token: still fetch, the service refuses it
            self.lease_id = None


def _lease_from_env(env):
    e = os.environ if env is None else env
    token = (e.get("CLEARCOTE_RUN_TOKEN") or "").strip()
    if not token and e.get("CLEARCOTE_RUN_TOKEN_FILE"):
        try:
            with open(e["CLEARCOTE_RUN_TOKEN_FILE"], encoding="utf-8") as f:
                token = f.read().strip()
        except OSError:
            token = ""
    return _EnvLease(token) if token else None


# ── GPU vendor guard ─────────────────────────────────────────────────────────────────────────────────────────────
#
# Sites can send a seed, run seeded arithmetic on the GPU and compare what the computing GPU's class (its vendor and
# graphics backend, e.g. NVIDIA on Direct3D 11) returns with the WebGL renderer the page declares. A persona that names
# another vendor than the GPU that really computes ("the card that computes is not the declared graphics card"), or a
# graphics card's name over a software renderer (SwiftShader / WARP on Remote Desktop, a VM or a VPS), is caught by
# that check whatever the strings say. The engine matches the persona to this machine's vendor by itself on NVIDIA and
# Intel hosts; explicit gpu_vendor / gpu_renderer, an imported profile, an AMD host or a software-rendering host can
# still end up with another vendor. After the persona token is fetched, the GPU it declares (the token's payload is
# the generator's own output) is compared with the vendor the engine reports for this machine at this launch (read
# fresh every process, see host_facts), and a mismatch is said once per process. CLEARCOTE_NO_GPU_HOST_CHECK=1
# silences it (as do quiet and CLEARCOTE_NO_WARN). Mirrors persona.ts.

GPU_CHECK_ENV = "CLEARCOTE_NO_GPU_HOST_CHECK"
# Launches whose page does not show the persona's GPU strings, or whose WebGL does not render on this machine's
# default adapter: the check has nothing to compare.
_GPU_CHECK_SKIP_SWITCHES = frozenset((
    "canvas-bridge-url", "use-adapter-luid", "disable-gpu-string-spoof", "disable-gpu-fingerprint",
    "fingerprint-passthrough",
))
_HARDWARE_MAKERS = frozenset(("nvidia", "intel", "amd", "apple", "qualcomm", "arm"))
_HOST_VENDOR_NAMES = {"nvidia": "NVIDIA", "intel": "Intel", "amd": "AMD"}
_MAKER_NAMES = {"nvidia": "NVIDIA", "intel": "Intel", "amd": "AMD", "apple": "Apple", "qualcomm": "Qualcomm",
                "arm": "ARM"}
_PY_NAMES = {"vendor": "gpu_vendor", "renderer": "gpu_renderer", "spoof": "gpu_string_spoof=False"}


def persona_gpu_from_token(token):
    """``{"vendor", "renderer"}`` the persona token declares (its payload ``p`` is the generator's codec JSON), or
    None."""
    try:
        body = str(token).split(".")[0]
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8"))
        p = ((payload or {}).get("p") or {}).get("persona") or {}
        renderer = p.get("webgl_renderer")
        if not isinstance(renderer, str) or not renderer:
            return None
        vendor = p.get("webgl_vendor")
        return {"vendor": vendor if isinstance(vendor, str) else "", "renderer": renderer}
    except Exception:  # noqa: BLE001 -- a token this SDK cannot read is no mismatch
        return None


def gpu_source(sel, profile_json):
    """Where the persona's GPU comes from: ``"options"`` (gpu_vendor / gpu_renderer), ``"profile"`` (an imported
    profile carrying WebGL strings, or a library profile id) or ``"engine"`` (the engine's own rule)."""
    if "fingerprint-gpu-vendor" in sel or "fingerprint-gpu-renderer" in sel:
        return "options"
    if "fingerprint-profile-id" in sel:
        return "profile"
    if profile_json is not None:
        try:
            dbg = ((json.loads(profile_json).get("webgl") or {}).get("webgl1") or {}).get("debug") or {}
            if isinstance(dbg.get("UNMASKED_VENDOR_WEBGL"), str) or isinstance(dbg.get("UNMASKED_RENDERER_WEBGL"), str):
                return "profile"
        except Exception:  # noqa: BLE001 -- not JSON: the engine refuses it anyway
            pass
    return "engine"


def gpu_host_mismatch(persona, host, args, source, names=None):
    """``{"code", "message"}`` when the GPU a persona declares is not the one this machine renders on, else None.
    ``host["gpu_vendor"]`` is the engine's answer for this launch: "nvidia", "intel", "amd", or "none" (no hardware
    adapter WebGL renders on: software rendering, a virtual adapter, Linux headless). ``args`` are the launch's
    switches (a canvas bridge, an adapter chosen by LUID or the real GPU strings skip the check)."""
    from ._fingerprint import gpu_maker
    names = names or _PY_NAMES
    if not persona:
        return None
    if any((_switch(a) or ("", ""))[0] in _GPU_CHECK_SKIP_SWITCHES for a in args):
        return None
    maker = gpu_maker(persona["renderer"]) or gpu_maker(persona["vendor"])
    if maker not in _HARDWARE_MAKERS:
        return None  # a software or unknown renderer claims no card
    hv = str(host.get("gpu_vendor") or "").lower()
    claim = '%s GPU ("%s")' % (_MAKER_NAMES[maker], persona["renderer"])
    why = ("Sites that send a seed and run GPU arithmetic compare the card that computes with the declared graphics "
           "card, and report the graphics as spoofed whatever the strings say.")
    off = " Set %s=1 to silence this." % GPU_CHECK_ENV
    if source == "options":
        fix = ("Remove %s / %s (the persona then claims this machine's vendor), or set them to this machine's GPU."
               % (names["vendor"], names["renderer"]))
        frm = "%s / %s declare" % (names["vendor"], names["renderer"])
    elif source == "profile":
        fix = "Use a profile captured on a machine with the same GPU vendor as this one."
        frm = "the imported profile declares"
    else:
        fix = ("This engine's persona pool has no matching GPU for this vendor yet: set %s and %s to this machine's "
               "GPU (what WebGL reports with %s)." % (names["vendor"], names["renderer"], names["spoof"]))
        frm = "the persona declares"
    if hv == "none":
        return {"code": "gpu-software-host:%s" % maker,
                "message": "this machine renders WebGL in software (no NVIDIA, Intel or AMD adapter: Remote Desktop, a "
                           "VM or a VPS, or Linux headless without a GPU), but %s a %s. Sites that run GPU arithmetic "
                           "see a software renderer under a graphics card's name. Run on a machine with a GPU, use the "
                           "canvas bridge, or pass %s to show the real renderer.%s"
                           % (frm, claim, names["spoof"], off)}
    if hv not in _HOST_VENDOR_NAMES or hv == maker:
        return None
    return {"code": "gpu-vendor-host:%s:%s" % (maker, hv),
            "message": "%s a %s, but this machine renders on %s. %s %s%s"
                       % (frm, claim, _HOST_VENDOR_NAMES[hv], why, fix, off)}


def warn_gpu_host_mismatch(token, host, args, sel, profile_json, quiet=False):
    """Say a :func:`gpu_host_mismatch` once per process, unless quiet, CLEARCOTE_NO_WARN or
    CLEARCOTE_NO_GPU_HOST_CHECK."""
    if quiet or os.environ.get("CLEARCOTE_NO_WARN"):
        return
    if str(os.environ.get(GPU_CHECK_ENV) or "").strip().lower() in ("1", "true", "yes", "on"):
        return
    m = gpu_host_mismatch(persona_gpu_from_token(token), host, args, gpu_source(sel, profile_json))
    if m:
        from ._warnings import warn_once
        warn_once(m["code"], m["message"], quiet)


def apply(exe, args, env, lease, supports=None, runner=None, fetch=None, now=None, quiet=False):
    """``(args, env)`` for a launch of ``exe``: on an r51+ engine with a lease (the SDK's, or a run token the caller
    put in the environment), the launch gets its persona token (and a profile moves off the command line); otherwise
    both come back unchanged."""
    args = list(args or [])
    if lease is None or not getattr(lease, "token", None):
        lease = _lease_from_env(env)
    if lease is None or not engine_wants_persona_token(exe, supports):
        return args, env
    # A clock far off makes the engine refuse the token whatever the key: say so before the probe fails on it.
    from ._clockcheck import assert_clock_for
    assert_clock_for(lease.token, "licence token", now)
    sel, profile_json, args = selector_from_args(args)
    # The probe runs the engine with the run-token, so it meets the engine's stale-token guard before the launch
    # does: another process launching with a newer token in between makes the engine refuse this one. The launch
    # retries that (_retry_on_stale_run_token); the probe must too, or a seeded launch dies here.
    refreshed = False
    try:
        facts = host_facts(exe, args, lease.token, runner=runner, env=env)
    except PersonaServiceError as e:
        refresh = getattr(lease, "refresh_token", None)
        if STALE_TOKEN_REFUSAL not in str(e) or refresh is None or not refresh() or not lease.token:
            raise
        refreshed = True
        facts = host_facts(exe, args, lease.token, runner=runner, env=env)
    token = persona_token_for(lease, sel, facts, profile_json=profile_json, fetch=fetch)
    assert_clock_for(token, "persona token", now)
    warn_gpu_host_mismatch(token, facts, args, sel, profile_json, quiet)
    env = dict(os.environ if env is None else env)
    if refreshed and "CLEARCOTE_RUN_TOKEN" in env:
        env["CLEARCOTE_RUN_TOKEN"] = lease.token  # the launch env still holds the refused token: hand it the new one
    return args, inject_persona_token(env, token)


def apply_to_pw_kwargs(exe, args, pw_kwargs, lease, **kw):
    """:func:`apply` for a Playwright launch: returns the args and updates ``pw_kwargs["env"]`` in place."""
    new_args, env = apply(exe, args, pw_kwargs.get("env"), lease, **kw)
    if env is not None:
        pw_kwargs["env"] = env
    return new_args


def clear_caches():
    with _LOCK:
        _TOKENS.clear()
        _HOST_FACTS.clear()
