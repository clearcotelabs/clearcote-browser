"""launch() on an Intel Mac: run the Clearcote Docker image and connect to it.

The native macOS builds (the PRO build and the open macOS pin) are Apple Silicon only. Rather than fail
on an Intel Mac, ``launch()`` starts the
published Clearcote image (``teamflatearth/clearcote:sdk-<this SDK's version>``, a linux/amd64 image
that Docker Desktop runs on Intel and Apple silicon alike), waits for its CDP endpoint, connects to it
with Playwright and returns the same Playwright ``Browser`` a local launch returns. ``close()``
disconnects and stops the container; nothing is left running.

When it applies:
  * ``docker=False`` (or ``CLEARCOTE_DOCKER=0``) turns it off: launch() runs a local binary, which on
    macOS means the native build (Apple Silicon: PRO with a licence key, the open pin without) or
    ``executable_path=``.
  * ``docker=True`` (or ``CLEARCOTE_DOCKER=1``) turns it on on any OS that has Docker.
  * Unset: on for an Intel Mac, unless the caller named a binary (``executable_path`` /
    CLEARCOTE_BINARY). An Apple Silicon Mac runs a native build instead: PRO with a licence key, the
    open macOS pin (Chromium 150, v0.1.0-pre.24) without.
  * ``CLEARCOTE_TEST_ONLY_ASSUME_MACOS=1`` makes this module treat the host as macOS. It exists so the
    real Docker path can be exercised end to end on a Linux or Windows machine; it is not an option.

The container is configured through the image's own CC_* environment variables (docker/serve.py), so
only the options the image understands are accepted; anything else raises ValueError naming it.
Values travel in the docker CLI's environment (``-e NAME`` without a value), never on its command
line. The licence key and the proxy URL are not passed as variables at all: they are copied into the
container as a file serve.py reads once and deletes, so `docker inspect` does not show them (anyone who
can reach the Docker daemon can still read a running container's files and memory). The CDP port is
published on 127.0.0.1 only: it is full control of the browser.

What an image understands is read from its serve-protocol label before a container is created. An image
older than sdk-0.40.0 has none: it gets the key and proxy as plain variables, with a warning. Whatever the
image, launch() checks the container's log once the browser answers and refuses -- stopping and removing
the container -- unless it runs the licensed engine when a key was given and the proxy when one was given.

Nothing outlives its owner: the container is created with --rm, stops itself once no CDP client has been
connected for 30 s after its CDP first answers (CLEARCOTE_DOCKER_IDLE_EXIT), and the next launch removes
any whose owner process is certainly gone (sweep_stale). close() stops it at once and returns once Docker
has removed it (waiting up to 15 s for that).

Chrome's sandbox: an image of serve protocol 3 runs Chrome with its sandbox when the container allows the
user, PID and network namespaces the sandbox makes, and Docker's default seccomp profile does not. Such an
image is started with --security-opt seccomp=docker-seccomp.json (shipped in this package: Docker's default
profile of moby/profiles seccomp v0.2.3 plus those two calls; docker/seccomp.json in the repository) on an
x86_64 Docker. An older image is not, since its Chrome runs with --no-sandbox whatever it gets, and neither is
a Docker on another CPU, where the image runs emulated (seccomp_args). A Docker that refuses the profile, at
create or at start, gets the container again without it.
"""
from __future__ import annotations

import atexit
import collections
import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import uuid

DEFAULT_REPOSITORY = "teamflatearth/clearcote"
TEST_ONLY_ASSUME_MACOS = "CLEARCOTE_TEST_ONLY_ASSUME_MACOS"
LABEL = "com.clearcotelabs.sdk-launch=1"
# Who started a container (see "who owns a container" below): sweep_stale() removes the ones whose owner
# process is certainly gone. The host name is for people reading `docker ps`; the token decides.
OWNER_HOST_LABEL = "com.clearcotelabs.owner-host"
OWNER_TOKEN_LABEL = "com.clearcotelabs.owner-token"
# The largest pid an owner record can name: no system has larger ones, and os.kill() raises OverflowError
# (not an OSError) beyond it.
PID_MAX = 2 ** 31 - 1
# The image's serve protocol (docker/serve.py's SERVE_PROTOCOL, carried as this image label). 2: takes
# CC_SECRETS_FILE and CC_IDLE_EXIT_SECONDS and logs a serve-state line. An image without the label is older.
PROTOCOL_LABEL = "com.clearcotelabs.serve-protocol"
SERVE_PROTOCOL = 2
FIRST_PROTOCOL_TAG = "sdk-0.40.0"  # the first published image that speaks it
# A container stops itself once no CDP client has been connected for this long (serve.py's
# CC_IDLE_EXIT_SECONDS). CLEARCOTE_DOCKER_IDLE_EXIT overrides it; 0 turns it off.
DEFAULT_IDLE_EXIT_S = 30
DEFAULT_CACHE_VOLUME = "clearcote-cache"
# The licence key and the proxy URL (it may carry a password) reach the container as this file, copied in
# with `docker cp` and deleted by serve.py once read, not as -e variables `docker inspect` would show.
SECRET_ENV = ("CLEARCOTE_LICENSE_KEY", "CC_PROXY")
SECRETS_FILE = "/tmp/clearcote-secrets.json"
IMAGE_UID = 10001  # the image's user (cc)
# An image of this serve protocol runs Chrome's sandbox when the container allows it, so it is started with this
# seccomp profile: Docker's default plus the namespace calls the sandbox makes (docker/seccomp.json).
SANDBOX_PROTOCOL = 3
# An image of this serve protocol fills an unset CC_WEBRTC_IP from the egress itself (docker/webrtc_ip.py), as geoip
# does here, and takes CC_WEBRTC_IP=off to leave it unset: what this side passes when its own geoip is off. An older
# image would put "off" on chrome's line as an address, so it never gets it.
WEBRTC_IP_PROTOCOL = 4
SECCOMP_PROFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docker-seccomp.json")
_SECCOMP_REFUSED = re.compile(r"seccomp", re.I)
_X86_64 = ("x86_64", "amd64")  # the daemon architectures that run the linux/amd64 image natively
_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")
# The image starts a virtual display, Chromium and (with a licence) fetches the licensed engine on its
# first run: well past Playwright's 30 s connect default, so the wait for CDP gets its own budget.
_READY_TIMEOUT_S = 180.0
_CONNECT_TIMEOUT_MS = 120_000

INSTALL_URL = "https://docs.docker.com/desktop/setup/install/mac-install/"
_OFF_HINT = ("To launch without Docker, pass docker=False (or set CLEARCOTE_DOCKER=0) and executable_path= "
             "a compatible Clearcote binary.")


class DockerUnavailableError(RuntimeError):
    """launch() needs Docker on this host (a Mac without the native PRO build) and it is missing or
    not running."""


# ── option mapping: launch() keyword -> the image's CC_* variable ──────────────────────────────────
_STR_ENV = {
    "fingerprint": "CC_FINGERPRINT", "platform": "CC_PLATFORM", "platform_version": "CC_PLATFORM_VERSION",
    "brand": "CC_BRAND", "brand_version": "CC_BRAND_VERSION", "gpu_vendor": "CC_GPU_VENDOR",
    "gpu_renderer": "CC_GPU_RENDERER", "timezone": "CC_TIMEZONE", "accept_language": "CC_ACCEPT_LANGUAGE",
    "webrtc_ip": "CC_WEBRTC_IP", "webrtc_mdns": "CC_WEBRTC_MDNS", "tls_profile": "CC_TLS_PROFILE",
    "version": "CC_VERSION",
}
_INT_ENV = {
    "hardware_concurrency": "CC_HARDWARE_CONCURRENCY", "device_memory": "CC_DEVICE_MEMORY",
    "color_depth": "CC_COLOR_DEPTH", "max_touch_points": "CC_MAX_TOUCH_POINTS",
    "storage_quota": "CC_STORAGE_QUOTA",
}
_FLOAT_ENV = {"device_pixel_ratio": "CC_DEVICE_PIXEL_RATIO"}
_BOOL_ENV = {
    "light_stealth": "CC_LIGHT_STEALTH", "disable_gpu_fingerprint": "CC_DISABLE_GPU_FINGERPRINT",
    "fingerprint_noise": "CC_FINGERPRINT_NOISE", "canvas_noise": "CC_CANVAS_NOISE",
    "gpu_string_spoof": "CC_GPU_STRING_SPOOF",
    "flat_area_noise": "CC_FLAT_AREA_NOISE", "webgl_read_margin": "CC_WEBGL_READ_MARGIN",
    "webgl_noise": "CC_WEBGL_NOISE",
    "noise_per_profile": "CC_NOISE_PER_PROFILE",
}
# Handled specially below, or on this side of the connection.
_SPECIAL = ("location", "fingerprint_profile", "headless", "proxy", "args", "license_key", "license_api_base",
            "persona_env", "stock_runtime", "runtime_bindings", "geoip")
SDK_SIDE = ("timeout", "slow_mo", "humanize", "show_cursor", "quiet", "docker", "docker_image",
            "ephemeral_profile")
ACCEPTED = tuple(_STR_ENV) + tuple(_INT_ENV) + tuple(_FLOAT_ENV) + tuple(_BOOL_ENV) + _SPECIAL + SDK_SIDE


def host_is_macos() -> bool:
    return sys.platform == "darwin" or os.environ.get(TEST_ONLY_ASSUME_MACOS, "").strip() == "1"


def docker_requested(docker=None, kwargs=None) -> bool:
    """Whether this launch runs in the Clearcote Docker image (see the module docstring)."""
    if docker is not None:
        if isinstance(docker, str):  # "0"/"false" from a config file must not mean on
            return docker.strip().lower() in _TRUTHY
        return bool(docker)
    if (kwargs or {}).get("executable_path"):
        return False  # the caller named a binary: theirs to run
    env = os.environ.get("CLEARCOTE_DOCKER", "").strip().lower()
    if env in _FALSY:
        return False
    if env in _TRUTHY:
        return True
    if os.environ.get("CLEARCOTE_BINARY"):
        return False
    if not host_is_macos():
        return False
    # An Apple Silicon Mac runs a native build: the PRO one with a licence key, the open macOS pin
    # (release._MACOS) without. Neither has an Intel build, so an Intel Mac keeps the image.
    return not native_macos_host()


def native_macos_host() -> bool:
    """Whether this host runs a native macOS build: a real Apple Silicon Mac (not the test-only
    assume-macOS switch, which exists to exercise the Docker path)."""
    from .release import native_macos_supported

    return native_macos_supported(sys.platform)


def default_image() -> str:
    from . import __version__
    return os.environ.get("CLEARCOTE_DOCKER_IMAGE") or f"{DEFAULT_REPOSITORY}:sdk-{__version__}"


def _proxy_url(proxy) -> str:
    if isinstance(proxy, str):
        return proxy
    if not isinstance(proxy, dict) or not proxy.get("server"):
        raise ValueError("proxy must be a URL or {'server': ..., 'username': ..., 'password': ...}")
    server = str(proxy["server"])
    scheme, sep, rest = server.partition("://")
    if not sep:
        scheme, rest = "http", server
    user, pw = proxy.get("username"), proxy.get("password")
    if user or pw:
        from urllib.parse import quote
        rest = f"{quote(str(user or ''), safe='')}:{quote(str(pw or ''), safe='')}@{rest}"
    return f"{scheme}://{rest}"


# What geoip fills, and the container takes as CC_TIMEZONE / CC_ACCEPT_LANGUAGE / CC_LOCATION / CC_WEBRTC_IP.
GEOIP_FILLED = ("timezone", "accept_language", "location", "webrtc_ip")


def apply_geoip_before_start(kwargs: dict, quiet=False) -> dict:
    """geoip on the Docker path (on by default, as a native launch): resolve the egress region HERE,
    before any container starts, and hand the container what it filled (timezone, accept_language,
    location, webrtc_ip -> the CC_* variables of the same name). The same
    :func:`clearcote.apply_geoip_mode` as a native launch, so ``geoip=True`` fails closed the same
    way (GeoipError and no container when the region is unresolvable; an explicit timezone AND
    accept_language warn and launch) and the default warns and starts the container unfilled. With
    geoip off the container's entrypoint builds the persona as a native launch does: Accept-Language
    defaults to en-US and the timezone follows its primary tag (en-US -> America/New_York; see
    _fingerprint._default_timezone). Pops ``geoip`` from ``kwargs`` and returns it."""
    from . import apply_geoip_mode, drop_auto_webrtc_ip
    from ._fingerprint import is_fingerprint_passthrough
    from ._license import resolve_license_key
    from .geoip import geoip_mode
    # for pass-through (fingerprint="off") only the WebRTC IP
    mode = geoip_mode(kwargs.pop("geoip", None), passthrough=is_fingerprint_passthrough(kwargs.get("fingerprint")))
    if mode == "off":
        return kwargs
    fp = {k: kwargs[k] for k in GEOIP_FILLED if kwargs.get(k) is not None}
    applied = apply_geoip_mode(fp, kwargs.get("proxy"), mode, quiet=quiet)
    # the container has no SOCKS5 UDP relay: behind a proxy a looked-up WebRTC IP is dropped (see drop_auto_webrtc_ip)
    drop_auto_webrtc_ip(fp, applied, kwargs.get("proxy"), bool(resolve_license_key(kwargs.get("license_key"))),
                        None, bool(kwargs.get("quiet")))
    kwargs.update(fp)
    return kwargs


def webrtc_ip_off_env(protocol: int, geoip_off: bool, env: dict, proxied: bool = False) -> dict:
    """``{"CC_WEBRTC_IP": "off"}`` when no WebRTC IP was given and either geoip is off or the container goes through
    a proxy, for an image that would otherwise fill it from the egress itself (WEBRTC_IP_PROTOCOL): geoip=False means
    no lookup and no filled-in WebRTC IP, in the container as in a launch here; and behind a proxy the container has
    no UDP relay, so a WebRTC IP at the exit would be one no packet comes from (see drop_auto_webrtc_ip). Else
    nothing."""
    if protocol >= WEBRTC_IP_PROTOCOL and (geoip_off or proxied) and "CC_WEBRTC_IP" not in env:
        return {"CC_WEBRTC_IP": "off"}
    return {}


def container_env(kwargs: dict) -> dict:
    """The CC_* (and licence) variables the image is started with, from launch()'s keywords. Raises
    ValueError naming the first option the image cannot take."""
    # widevine=False: the opt-out of the licensed LOCAL default; the container has no default to turn off, so it is
    # accepted and dropped (widevine=True is still refused).
    unknown = sorted(k for k, v in kwargs.items() if k not in ACCEPTED and v is not None
                     and not (k == "widevine" and v is False) and not (k == "real_computer" and v is False))
    if unknown:
        raise ValueError(
            f"{unknown[0]} is not available when launch() runs Clearcote in Docker (there is no native "
            f"macOS build here). The container takes: {', '.join(sorted(set(ACCEPTED) - set(SDK_SIDE)))}. "
            + _OFF_HINT)
    env = {}
    for k, name in _STR_ENV.items():
        if kwargs.get(k) is not None:
            if isinstance(kwargs[k], bool):
                raise ValueError(f"{k}={kwargs[k]!r} is not available when launch() runs Clearcote in Docker")
            env[name] = str(kwargs[k])
    for k, name in _INT_ENV.items():
        if kwargs.get(k) is not None:
            env[name] = str(int(kwargs[k]))
    for k, name in _FLOAT_ENV.items():
        if kwargs.get(k) is not None:
            env[name] = repr(float(kwargs[k]))
    for k, name in _BOOL_ENV.items():
        if kwargs.get(k) is not None:
            env[name] = "1" if kwargs[k] else "0"  # False is a value (canvas_noise=False turns it off)
    loc = kwargs.get("location")
    if loc is not None:
        env["CC_LOCATION"] = loc if isinstance(loc, str) else ",".join(str(x) for x in loc)
    prof = kwargs.get("fingerprint_profile")
    if prof is not None:
        if isinstance(prof, dict):
            env["CC_FINGERPRINT_PROFILE"] = json.dumps(prof, separators=(",", ":"))
        elif isinstance(prof, str) and os.path.isfile(prof):  # a path on THIS machine: send its content
            with open(prof, encoding="utf-8") as fh:
                env["CC_FINGERPRINT_PROFILE"] = fh.read()
        else:
            env["CC_FINGERPRINT_PROFILE"] = str(prof)
    if kwargs.get("headless") is True:  # unset or False: the image's default, headed on its own display
        env["CC_HEADLESS"] = "1"
    if kwargs.get("proxy"):
        env["CC_PROXY"] = _proxy_url(kwargs["proxy"])
    args = list(kwargs.get("args") or [])
    if args:
        bad = [a for a in args if not str(a) or any(c.isspace() for c in str(a))]
        if bad:
            raise ValueError(f"args {bad[0]!r}: an argument with whitespace cannot be passed to the Docker image")
    # stock_runtime (engine r32+) goes in with the other engine switches; the image's entrypoint keeps it only on
    # an engine that has it, as a launch here does (docker/serve.py).
    from ._launchopts import STOCK_RUNTIME_SWITCH, stock_runtime_wanted
    if stock_runtime_wanted(kwargs.get("stock_runtime")) and STOCK_RUNTIME_SWITCH not in [str(a) for a in args]:
        args.append(STOCK_RUNTIME_SWITCH)
    # runtime_bindings (engine r54+) the same way; the entrypoint drops it where stock_runtime already restores it.
    from ._launchopts import RUNTIME_BINDINGS_SWITCH, runtime_bindings_wanted
    if runtime_bindings_wanted(kwargs.get("runtime_bindings")) and RUNTIME_BINDINGS_SWITCH not in [str(a) for a in args]:
        args.append(RUNTIME_BINDINGS_SWITCH)
    if args:
        env["CC_EXTRA_ARGS"] = " ".join(str(a) for a in args)
    from ._license import resolve_license_key
    key = resolve_license_key(kwargs.get("license_key"))  # as a local launch: option > env > saved key
    if key:
        env["CLEARCOTE_LICENSE_KEY"] = key
    if kwargs.get("license_api_base"):
        env["CLEARCOTE_LICENSE_API"] = str(kwargs["license_api_base"])
    if kwargs.get("persona_env") is not None:
        # Engine patch 1021 (_personaenv.py): the image's entrypoint takes the persona off its chrome's command
        # line by itself, on an engine that has the switch, and reads the same opt-out a launch here does.
        env["CLEARCOTE_PERSONA_ENV"] = "1" if kwargs["persona_env"] else "0"
    return env


# ── the docker CLI ─────────────────────────────────────────────────────────────────────────────────

def _docker_cli():
    """The docker executable, or None. A seam: tests replace it."""
    return shutil.which("docker")


def _run(argv, env=None, timeout=120.0, input=None):
    """Run the docker CLI -> (returncode, stdout, stderr). ``input`` (bytes) goes to its stdin. A seam:
    tests replace it."""
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, input=input,
                           env=None if env is None else {**os.environ, **env})
    except subprocess.TimeoutExpired:
        return 124, "", f"`{' '.join(argv[:2])}` timed out after {timeout:.0f} s"
    except OSError as e:
        return 127, "", str(e)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _first_line(text):
    return next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")


def docker_info() -> tuple:
    """(the docker executable, the daemon's CPU architecture as `docker info` reports it: "x86_64", "aarch64", or
    "" when it does not say), from one `docker info` (it takes about a second on Docker Desktop), or
    DockerUnavailableError saying what to do."""
    exe = _docker_cli()
    if not exe:
        raise DockerUnavailableError(
            "Clearcote has no native macOS build here (that needs a licence key and an Apple Silicon Mac), so on macOS launch() runs it in Docker, but the "
            f"`docker` command was not found. Install Docker Desktop ({INSTALL_URL}), start it, and try "
            "again. " + _OFF_HINT)
    code, out, err = _run([exe, "info", "--format", "{{.ServerVersion}} {{.Architecture}}"], timeout=30)
    if code != 0:
        raise DockerUnavailableError(
            "Clearcote has no native macOS build here (that needs a licence key and an Apple Silicon Mac), so on macOS launch() runs it in Docker, but Docker is "
            f"not running (`docker info`: {_first_line(err) or f'exit {code}'}). Start Docker Desktop and "
            "try again. " + _OFF_HINT)
    parts = (out or "").split()
    return exe, parts[1] if len(parts) > 1 else ""


def check_docker() -> str:
    """The docker executable, or DockerUnavailableError saying what to do."""
    return docker_info()[0]


_WARNED = set()  # the warnings this process has given once already


def _warn_once(key, message, quiet):
    if not quiet and key not in _WARNED:
        _WARNED.add(key)
        sys.stderr.write(message + "\n")
        sys.stderr.flush()


def idle_exit_seconds() -> int:
    """How long a launched container waits with no CDP client before it stops itself:
    CLEARCOTE_DOCKER_IDLE_EXIT (seconds, 0 = never), default DEFAULT_IDLE_EXIT_S."""
    raw = os.environ.get("CLEARCOTE_DOCKER_IDLE_EXIT", "").strip()
    if not raw:
        return DEFAULT_IDLE_EXIT_S
    try:
        return max(0, int(raw))
    except ValueError:
        raise ValueError(f"CLEARCOTE_DOCKER_IDLE_EXIT={raw!r} is not a whole number of seconds") from None


def cache_volume() -> str:
    """The named volume a licensed container keeps its engine in (shared by every launch, so it is
    downloaded once): CLEARCOTE_DOCKER_CACHE_VOLUME, default clearcote-cache."""
    return os.environ.get("CLEARCOTE_DOCKER_CACHE_VOLUME", "").strip() or DEFAULT_CACHE_VOLUME


def _pid_alive(pid) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = ctypes.c_ulong()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ── who owns a container ───────────────────────────────────────────────────────────────────────────
# A container carries a random per-process token (OWNER_TOKEN_LABEL); the owner writes a record under
# ~/.clearcote/docker-owners/<token>.json saying which process it is: pid, a start marker that changes when
# the pid is reused, its host name and (Linux) its PID namespace and boot id. A sweeper only judges a record
# it can verify completely: one in its own home, written on this host, from this boot and PID namespace --
# every one of those fields as this process would write it, so a record written on another OS into a shared
# home (no namespace or boot id), in a container given the Docker socket (another namespace), next to
# Windows in WSL2, or on another machine is left alone, and so is a pid that is not a positive 32-bit
# number. When in doubt, nothing is removed: the container's idle exit still stops it. The record format is
# shared by the Python, Node and .NET SDKs, so any of them can sweep any other's containers.

def _read_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _boot_id():
    return _read_text("/proc/sys/kernel/random/boot_id")


def _pid_namespace():
    try:
        return os.readlink("/proc/self/ns/pid")
    except (OSError, AttributeError, NotImplementedError):
        return None


# `ps -o lstart=` prints local time, in the locale's words. Pinned, so an owner and a sweeper that run with
# different TZ / LANG settings (or one script that changes TZ between launches) read the same string for
# the same process. Without it a sweeper in another time zone took a live owner for a reused pid.
PS_ENV = {"TZ": "UTC0", "LC_ALL": "C"}


def _ps_start(pid):
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
                           env={**os.environ, **PS_ENV})
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = " ".join((r.stdout or "").split())
    return "ps-utc:" + out if r.returncode == 0 and out else None


def process_start(pid):
    """A marker that differs once ``pid`` belongs to another process (it was reused), or None when it
    cannot be read here. Linux: the start time from /proc; Windows: the creation time; elsewhere (macOS):
    ``ps -o lstart=`` in UTC and the C locale. The same strings in all three SDKs."""
    stat = _read_text(f"/proc/{pid}/stat")
    if stat:
        try:
            return "linux:" + stat[stat.rindex(")") + 2:].split()[19]
        except (ValueError, IndexError):
            return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            return "win:%d" % ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            kernel32.CloseHandle(handle)
    return _ps_start(pid)


def _owners_dir():
    return os.path.join(os.path.expanduser("~"), ".clearcote", "docker-owners")


_OWNER = {"token": None}
_OWNER_LOCK = threading.Lock()


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def owner_token() -> str:
    """This process's owner token, recording it (once) under ~/.clearcote/docker-owners/."""
    with _OWNER_LOCK:
        if _OWNER["token"]:
            return _OWNER["token"]
        token = uuid.uuid4().hex
        record = {"token": token, "pid": os.getpid(), "start": process_start(os.getpid()),
                  "pidns": _pid_namespace(), "boot": _boot_id(), "host": socket.gethostname(), "sdk": "python"}
        path = os.path.join(_owners_dir(), token + ".json")
        try:
            os.makedirs(_owners_dir(), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            atexit.register(_remove_quietly, path)
        except OSError:
            pass  # no record: other launches leave its containers alone, and idle exit still ends them
        _OWNER["token"] = token
        return token


def _here():
    """The fields an owner record from this process would carry besides its pid and start marker."""
    return {"host": socket.gethostname(), "boot": _boot_id(), "pidns": _pid_namespace()}


def _marker_kind(marker):
    return marker.split(":", 1)[0] if isinstance(marker, str) and ":" in marker else None


def owner_alive(record):
    """True or False for the owner a record describes, or None when that cannot be told for certain here:
    a record whose host, boot id or PID namespace is not exactly what this process would record (missing
    ones included), or whose pid is not a positive 32-bit integer (PID_MAX at most). A pid that is alive with
    a start marker of the same kind but another value was reused (False); one whose marker cannot be compared
    counts as alive."""
    here = _here()
    host = record.get("host")
    if not here["host"] or not isinstance(host, str) or host.lower() != here["host"].lower():
        return None
    if record.get("boot") != here["boot"] or record.get("pidns") != here["pidns"]:
        return None
    pid = record.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid <= PID_MAX:
        return None
    if not _pid_alive(pid):
        return False
    start = record.get("start")
    if start:
        now = process_start(pid)
        if now and _marker_kind(now) == _marker_kind(start) and now != start:
            return False  # the pid now belongs to another process
    return True


def _load_record(path):
    try:
        with open(path, encoding="utf-8") as fh:
            rec = json.load(fh)
        return rec if isinstance(rec, dict) else None
    except (OSError, ValueError):
        return None


def sweep_stale(exe) -> list:
    """Stop and remove containers an earlier launch left behind whose owner process is certainly gone
    (killed, crashed): their token's record is in this home, verifiably from this host, boot and PID
    namespace (owner_alive), and its process no longer exists. They would stop on their own after the idle period; this frees their licence
    seat now. Anything else -- live owners, owners in another namespace or on another machine, containers
    without a token -- is left alone. Returns the ids removed."""
    fmt = '{{.ID}}\t{{.Label "%s"}}' % OWNER_TOKEN_LABEL
    code, out, _err = _run([exe, "ps", "-a", "--filter", f"label={LABEL}", "--format", fmt], timeout=30)
    stale, dead = [], set()
    for line in (out or "").splitlines() if code == 0 else []:
        parts = line.strip().split("\t")
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{32}", parts[1]):
            continue  # no owner token (an older SDK): not ours to judge
        path = os.path.join(_owners_dir(), parts[1] + ".json")
        rec = _load_record(path)
        if rec is not None and owner_alive(rec) is False:
            stale.append(parts[0])
            dead.add(path)
    if stale:
        _run([exe, "stop", "--time", "10", *stale], timeout=120)
        _run([exe, "rm", "-f", "-v", *stale], timeout=60)
    try:  # the records of owners that are certainly gone
        for name in os.listdir(_owners_dir()):
            path = os.path.join(_owners_dir(), name)
            rec = _load_record(path) if name.endswith(".json") else None
            if path in dead or (rec is not None and owner_alive(rec) is False):
                _remove_quietly(path)
    except OSError:
        pass
    return stale


_LIVE: dict = {}  # container id -> docker executable, for the exit-time sweep
_LIVE_LOCK = threading.Lock()
# How long _remove waits for the container to be gone, and how often it looks.
_GONE_WAIT_S = 15.0
_GONE_POLL_S = 0.25


def _wait_gone(exe, cid):
    """Wait, for up to _GONE_WAIT_S, until `docker ps -a` no longer lists the container. False only when it
    is still listed once the wait is up; a docker CLI that does not answer ends the wait. Never raises."""
    deadline = time.monotonic() + _GONE_WAIT_S
    while True:
        code, out, _err = _run([exe, "ps", "-a", "-q", "--no-trunc", "--filter", f"id={cid}"],
                               timeout=max(deadline - time.monotonic(), 1.0))
        if code != 0 or not out.strip():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_GONE_POLL_S)


def _remove(exe, cid, wait=True):
    # stop first: SIGTERM lets the image release a licence seat. The container was created with --rm, so
    # stopping it removes it and its anonymous volume (the image declares VOLUME /opt/xdg-cache: ~0.5 GB);
    # rm -f -v is for a container that did not go away. A named volume is never removed.
    _run([exe, "stop", "--time", "10", cid], timeout=60)
    _run([exe, "rm", "-f", "-v", cid], timeout=60)
    # The daemon's own --rm removal starts once the container has stopped and runs on after `docker stop`
    # returns; `docker rm` meanwhile answers "removal ... already in progress" at once. Wait for it to
    # finish, so that close() returning means the container is gone. A container still there after the
    # wait (its removal failed: Docker marks it Dead) gets one more rm -f -v, which takes the volume too.
    if wait and not _wait_gone(exe, cid):
        _run([exe, "rm", "-f", "-v", cid], timeout=60)
    with _LIVE_LOCK:
        _LIVE.pop(cid, None)


@atexit.register
def _sweep():
    with _LIVE_LOCK:
        live = list(_LIVE.items())
    for cid, exe in live:
        _remove(exe, cid, wait=False)  # exiting: the daemon finishes the removal without us


_MARK = re.compile(r"\[clearcote\] (serve-state |engine: |proxy: )")


class _LogTail:
    """``docker logs --follow`` of a starting container, kept in memory: the container is created with
    --rm, so once it has stopped its logs cannot be asked for any more. The lines saying what the
    entrypoint applied (serve-state, engine, proxy) are kept apart, whatever Chrome logs after them."""

    def __init__(self, exe, cid):
        self._lines = collections.deque(maxlen=40)
        self.marks = []
        try:
            self._proc = subprocess.Popen([exe, "logs", "--follow", cid], stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        except OSError:
            self._proc = None
            return
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        for raw in iter(self._proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            self._lines.append(line)
            if _MARK.search(line):
                self.marks.append(line)

    def text(self, wait=3.0):
        if self._proc is not None:
            self._thread.join(wait)  # the container is gone: the follower ends with its last line
        return "\n".join(self._lines)

    def wait_marks(self, pattern, wait=10.0):
        """The applied-settings lines, once one matching ``pattern`` is among them (or ``wait`` is up)."""
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not any(re.search(pattern, m) for m in self.marks):
            time.sleep(0.05)
        return list(self.marks)

    def stop(self):
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(5)
            except subprocess.TimeoutExpired:
                self._proc.kill()


def _follow_logs(exe, cid):
    """A seam: tests replace it."""
    return _LogTail(exe, cid)


def _published_port(exe, cid) -> int:
    code, out, err = _run([exe, "port", cid, "9222/tcp"], timeout=30)
    for line in (out or "").splitlines():
        host, _, port = line.strip().rpartition(":")
        if port.isdigit():
            return int(port)
    raise RuntimeError(f"could not read the container's published CDP port ({_first_line(err) or out!r})")


def _cdp_ready(port, timeout=2.0) -> bool:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/json/version")
        res = conn.getresponse()
        body = res.read()
        return res.status == 200 and b"webSocketDebuggerUrl" in body
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _wait_ready(exe, cid, port, deadline_s, logs, sleep=time.sleep):
    deadline = time.monotonic() + deadline_s
    while True:
        if _cdp_ready(port):
            return
        code, out, _err = _run([exe, "inspect", "-f", "{{.State.Running}}", cid], timeout=30)
        if code != 0 or out.strip() != "true":  # stopped (and, with --rm, already gone)
            raise RuntimeError("the Clearcote container stopped before its browser came up:\n"
                               + (logs.text().strip() or "(it left no log)"))
        if time.monotonic() >= deadline:
            raise TimeoutError(f"the Clearcote container's CDP endpoint did not answer within {deadline_s:.0f} s")
        sleep(0.25)


_VOLUME_INIT_RACE = re.compile(r"volumes/[^/\s]+/_data\S*: (?:file exists|no such file)", re.I)
# A tag that is not there: Docker 29 says `failed to resolve reference "docker.io/...:tag": ...: not found`;
# older ones `manifest unknown` / `manifest for ... not found`. Docker 29 reports a registry it cannot reach
# with the same "failed to resolve reference" opening, so that phrase alone proves nothing: the network
# wordings are looked for first.
_NOT_PUBLISHED = re.compile(r"manifest unknown|manifest for .* not found|not found: manifest|pull access denied|"
                            r"repository does not exist|: not found\s*$", re.I | re.M)
_REGISTRY_UNREACHABLE = re.compile(r"dial tcp|no such host|i/o timeout|connection refused|connection reset|"
                                   r"network is unreachable|no route to host|TLS handshake timeout|"
                                   r"context deadline exceeded|failed to do request|Client\.Timeout|"
                                   r"temporary failure in name resolution|server misbehaving", re.I)


def _image_failed(image, code, err, what="docker pull"):
    detail = (err or "").strip() or f"exit {code}"
    if _REGISTRY_UNREACHABLE.search(detail):
        return RuntimeError(f"could not download the Clearcote image {image}: the registry did not answer "
                            f"({_first_line(detail)}). Check this machine's network (and any proxy Docker "
                            "itself needs), or set CLEARCOTE_DOCKER_IMAGE / docker_image= to an image that is "
                            f"already here (`docker images {DEFAULT_REPOSITORY}`).")
    if _NOT_PUBLISHED.search(detail):
        if image == f"{DEFAULT_REPOSITORY}:sdk-{_sdk_version()}":
            why = ("Each image is published a few minutes after its SDK release (it is built from the PyPI "
                   "package of the same version), so a brand-new SDK can be ahead of its image: try again in a "
                   f"few minutes. To launch meanwhile, set CLEARCOTE_DOCKER_IMAGE to an earlier tag of "
                   f"{DEFAULT_REPOSITORY} ({DEFAULT_REPOSITORY}:latest is the newest published one). An image "
                   f"older than {FIRST_PROTOCOL_TAG} still works, but the licence key and the proxy reach it as "
                   "container variables that `docker inspect` shows, and it does not stop on its own if this "
                   "program dies; launch() says so when that happens.")
        else:
            why = "Check the name, or unset CLEARCOTE_DOCKER_IMAGE / docker_image= to use the default."
        return RuntimeError(f"the Clearcote image {image} is not available ({_first_line(detail)}). {why}")
    return RuntimeError(f"`{what} {image}` failed: {detail}\n(set CLEARCOTE_DOCKER_IMAGE or docker_image= "
                        "to use another image)")


def _sdk_version():
    from . import __version__
    return __version__


def image_protocol(exe, image, quiet=False) -> int:
    """The serve protocol ``image`` speaks (its PROTOCOL_LABEL; 0 for an image without it), pulling the
    image first when it is not here. Known before a container exists, so the settings a container gets
    are always ones its entrypoint understands."""
    fmt = "{{json .Config.Labels}}"
    code, out, _err = _run([exe, "image", "inspect", "--format", fmt, image], timeout=60)
    if code != 0:
        if not quiet:
            sys.stderr.write(f"[clearcote] downloading the Clearcote Docker image {image}\n")
            sys.stderr.flush()
        code, _o, err = _run([exe, "pull", "--platform", "linux/amd64", image], timeout=1800)
        if code != 0:
            raise _image_failed(image, code, err)
        code, out, err = _run([exe, "image", "inspect", "--format", fmt, image], timeout=60)
        if code != 0:
            raise _image_failed(image, code, err, "docker image inspect")
    try:
        labels = json.loads((out or "").strip() or "null") or {}
        return int(str(labels.get(PROTOCOL_LABEL, "0")).strip() or 0)
    except (ValueError, AttributeError):
        return 0


def _proxy_host_port(url):
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url if "://" in str(url) else f"http://{url}")
        return (u.hostname or "").lower(), u.port
    except ValueError:
        return None, None


def _proxy_login(url):
    """(scheme, whether the proxy URL carries a username or password, whether they are percent-escaped)."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url if "://" in str(url) else f"http://{url}")
        info = u.netloc.rpartition("@")[0]
        return (u.scheme or "http").lower(), bool(u.username or u.password), "%" in info
    except ValueError:
        return "http", "@" in str(url), "%" in str(url)


def legacy_proxy_refusal(image, proxy_url, licensed):
    """Why an image older than FIRST_PROTOCOL_TAG cannot take this proxy, or None. Its entrypoint drops the
    password of an http(s) proxy (Chrome is then challenged and nothing answers: every request fails), and
    hands a SOCKS5 password to an engine switch only the licensed engine has -- as written in the URL, without
    decoding it, so a username or password with characters that have to be escaped there arrives wrong."""
    if not proxy_url:
        return None
    scheme, creds, escaped = _proxy_login(proxy_url)
    if not creds or (scheme.startswith("socks5") and licensed and not escaped):
        return None
    what = ("an HTTP proxy that needs a password" if scheme.startswith("http") else
            "a SOCKS5 proxy that needs a password without a licence key (its open engine cannot log in)"
            if not licensed else
            "a SOCKS5 proxy that needs a password with characters a URL has to escape (it would send them "
            "escaped)")
    return (f"the Clearcote image {image} predates {FIRST_PROTOCOL_TAG} and cannot use {what}: every request "
            f"through it would fail. Use {DEFAULT_REPOSITORY}:{FIRST_PROTOCOL_TAG} or newer (the default image "
            "is), or a proxy that does not need a password.")


def verify_applied(marks, protocol, expect) -> list:
    """What the container did not apply that was asked for (empty when all is well), from the lines its
    entrypoint logged: serve-state (protocol 2) or, for an older image, its engine and proxy lines.
    ``expect``: {"licensed": bool, "proxy": url or None}."""
    problems = []
    state = None
    if protocol >= 2:
        for line in marks:
            if "serve-state " in line:
                try:
                    state = json.loads(line.split("serve-state ", 1)[1])
                except ValueError:
                    state = None
        if not isinstance(state, dict):
            return ["it did not report what it applied (no serve-state line)"]
        engine, proxy = state.get("engine"), state.get("proxy")
    else:
        engine_line = next((m for m in marks if "] engine: " in m), "")
        engine = "licensed" if "(licensed)" in engine_line and "/pro-" in engine_line else (
            "open" if engine_line else None)
        proxy = next((m.split("] proxy: ", 1)[1].strip() for m in marks if "] proxy: " in m), None)
    if expect.get("licensed") and engine != "licensed":
        problems.append("a licence key was given, but it runs the open engine" if engine else
                        "a licence key was given, but it did not say which engine it runs")
    if expect.get("proxy"):
        want = _proxy_host_port(expect["proxy"])
        got = _proxy_host_port(proxy) if proxy else (None, None)
        if not proxy or got[0] != want[0] or (want[1] and got[1] and want[1] != got[1]):
            problems.append("a proxy was given, but it did not apply it (its traffic would leave from the "
                            "container's own address)" if not proxy else
                            f"it applied a different proxy ({proxy})")
        elif protocol >= 2 and _proxy_login(expect["proxy"])[1] and state.get("proxy_auth") not in ("engine", "relay"):
            problems.append("the proxy needs a password, but it did not say it can log in to it (every request "
                            "through it would fail)")
    return problems


def secrets_tar(secrets: dict) -> bytes:
    """A tar holding SECRETS_FILE's JSON, owned by the image's user (uid 10001) and readable by it only,
    for ``docker cp -``: serve.py reads it once and deletes it."""
    data = json.dumps(secrets).encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        info = tarfile.TarInfo(os.path.basename(SECRETS_FILE))
        info.size, info.mode, info.uid, info.gid, info.mtime = len(data), 0o600, IMAGE_UID, IMAGE_UID, int(time.time())
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _ProfileRefused(Exception):
    """Docker would not run the container with the seccomp profile: at `docker create`, or at `docker start`,
    which is where Docker 29 first loads it (a profile its runtime cannot apply, a kernel without seccomp)."""


def seccomp_args(protocol, arch) -> list:
    """The docker create options that let Chrome's sandbox run in an image of ``protocol`` on a daemon of CPU
    ``arch``: the seccomp profile for an image that uses it (SANDBOX_PROTOCOL), nothing for an older one, whose
    Chrome runs with --no-sandbox anyway and so keeps Docker's stricter default.

    Nothing either on a daemon that is not x86_64. The image is linux/amd64, so there it runs emulated (Docker
    Desktop on Apple silicon: aarch64). Under qemu the namespace calls fail and the container falls back; under
    Rosetta they may succeed while Chrome's x86_64 seccomp-bpf filter meets the emulator's own syscalls, and tabs
    could crash instead. Untested: run the live sandbox tests on Apple silicon with Rosetta on and with it off
    before passing the profile there."""
    if protocol >= SANDBOX_PROTOCOL and arch in _X86_64 and os.path.isfile(SECCOMP_PROFILE):
        return ["--security-opt", f"seccomp={SECCOMP_PROFILE}"]
    return []


def _create_started(exe, argv, env, secrets, image, profile):
    """`docker create` (again while Docker's own volume initialisation races), the secrets copied in, `docker
    start` -> the running container's id. Leaves nothing behind when it raises; raises _ProfileRefused when the
    seccomp options ``profile`` (in ``argv``) are what Docker refused, at create or at start."""
    for attempt in range(4):
        code, out, err = _run(argv, env=env, timeout=1800)
        # Two launches creating their first container on a NEW shared volume at once collide in Docker's
        # own volume initialisation ("failed to mkdir .../volumes/<name>/_data/...: file exists"); the
        # loser succeeds a moment later, once the volume has been filled.
        if code == 0 or attempt == 3 or not _VOLUME_INIT_RACE.search(err or ""):
            break
        time.sleep(1.0 + attempt)
    cid = (out or "").strip().splitlines()[-1] if (out or "").strip() else ""
    if code != 0 or not cid:
        if profile and _SECCOMP_REFUSED.search(err or ""):
            raise _ProfileRefused(_first_line(err))
        raise _image_failed(image, code, err, "docker create")
    with _LIVE_LOCK:
        _LIVE[cid] = exe
    try:
        if secrets:
            code, _o, err = _run([exe, "cp", "-", f"{cid}:{os.path.dirname(SECRETS_FILE)}"], timeout=60,
                                 input=secrets_tar(secrets))
            if code != 0:
                raise RuntimeError(f"could not copy the licence/proxy settings into the container: {_first_line(err)}")
        code, _o, err = _run([exe, "start", cid], timeout=120)
        if code != 0 and profile and _SECCOMP_REFUSED.search(err or ""):
            raise _ProfileRefused(_first_line(err))
        if code != 0:
            raise RuntimeError(f"`docker start` failed: {(err or '').strip() or f'exit {code}'}")
    except BaseException:
        _remove(exe, cid)
        raise
    return cid


def start_container(kwargs: dict, quiet=False) -> dict:
    """Start the image and wait for its CDP endpoint -> {"id", "image", "endpoint", "serve_protocol",
    "exe"}. Nothing is left running when this raises.

    What the image does with its settings is known first (image_protocol). An image of this SDK's protocol
    gets --rm, an idle exit (it stops once no CDP client has been connected for idle_exit_seconds(),
    counted from when its CDP answers) and the licence key and proxy URL as a file copied in, not as -e
    variables `docker inspect` would show. An older image gets plain variables -- they still work -- and a
    warning that they are visible and that it will not stop on its own -- and is refused, before it starts, a
    proxy password it cannot answer (legacy_proxy_refusal). Either way, once the browser answers, the
    container's own log must show the licensed engine when a key was given and the proxy when one was given,
    logged in to when it needs a password (verify_applied); otherwise it is stopped and removed and launch()
    raises: a browser on the open engine, one sending traffic direct, or one whose every request the proxy
    turns away is never handed back in their place. The container
    carries this process's owner token for sweep_stale()."""
    from ._fingerprint import is_fingerprint_passthrough
    from .geoip import geoip_mode
    geoip_off = geoip_mode(kwargs.get("geoip"),
                           passthrough=is_fingerprint_passthrough(kwargs.get("fingerprint"))) == "off"
    apply_geoip_before_start(kwargs, quiet)  # geoip (default on): the region first; GeoipError starts nothing
    env = container_env(kwargs)
    idle = idle_exit_seconds()
    exe, arch = docker_info()
    sweep_stale(exe)
    image = kwargs.get("docker_image") or default_image()
    protocol = image_protocol(exe, image, quiet)
    env.update(webrtc_ip_off_env(protocol, geoip_off, env, "CC_PROXY" in env))
    secrets = {k: env.pop(k) for k in SECRET_ENV if k in env}
    expect = {"licensed": "CLEARCOTE_LICENSE_KEY" in secrets, "proxy": secrets.get("CC_PROXY")}
    if protocol >= SERVE_PROTOCOL:
        if idle:
            env["CC_IDLE_EXIT_SECONDS"] = str(idle)
        if secrets:
            env["CC_SECRETS_FILE"] = SECRETS_FILE
    else:
        refusal = legacy_proxy_refusal(image, expect["proxy"], expect["licensed"])
        if refusal:
            raise RuntimeError(refusal)
        if not quiet:
            sys.stderr.write(
                f"[clearcote] warning: the image {image} predates {FIRST_PROTOCOL_TAG}: "
                + ("its licence key and proxy are passed as container variables, which `docker inspect` "
                   "shows, and " if secrets else "")
                + "it will not stop on its own if this program dies (close() still stops it). Use "
                f"{DEFAULT_REPOSITORY}:{FIRST_PROTOCOL_TAG} or newer.\n")
            sys.stderr.flush()
        env.update(secrets)  # plain variables: names on the command line, values in the CLI's environment
        secrets = {}
    argv = [exe, "create", "--rm", "--platform", "linux/amd64", "--shm-size", "1g", "-p", "127.0.0.1::9222",
            "--label", LABEL, "--label", f"{OWNER_HOST_LABEL}={socket.gethostname()}",
            "--label", f"{OWNER_TOKEN_LABEL}={owner_token()}"]
    seccomp = seccomp_args(protocol, arch)
    if protocol >= SANDBOX_PROTOCOL and not arch:
        _warn_once("arch", "[clearcote] warning: `docker info` did not say which CPU Docker runs on, so the "
                   "container runs Chrome without its sandbox.", quiet)
    argv += seccomp
    for name in sorted(env):
        argv += ["-e", name]  # the value comes from the CLI's environment, never its command line
    if expect["licensed"]:  # the licensed engine is fetched once into this volume
        argv += ["-v", f"{cache_volume()}:/opt/xdg-cache"]
    argv.append(image)
    if not quiet:
        sys.stderr.write(f"[clearcote] no native macOS build here (it needs a licence key and Apple Silicon): starting the Clearcote Docker image {image}\n")
        sys.stderr.flush()
    try:
        cid = _create_started(exe, argv, env, secrets, image, seccomp)
    except _ProfileRefused as refused:
        # A Docker that cannot use the seccomp profile: the container again, without it. Its Chrome then runs with
        # --no-sandbox, as it did before the profile existed.
        if not quiet:
            sys.stderr.write(f"[clearcote] warning: Docker refused the seccomp profile ({refused}); the container "
                             "runs Chrome without its sandbox.\n")
            sys.stderr.flush()
        cid = _create_started(exe, [a for a in argv if a not in seccomp], env, secrets, image, [])
    logs = None
    try:
        logs = _follow_logs(exe, cid)
        port = _published_port(exe, cid)
        timeout_ms = kwargs.get("timeout")
        _wait_ready(exe, cid, port, _READY_TIMEOUT_S if not timeout_ms else max(timeout_ms / 1000.0, 1.0), logs)
        if protocol >= SERVE_PROTOCOL or expect["licensed"] or expect["proxy"]:
            wanted = r"serve-state " if protocol >= SERVE_PROTOCOL else (
                r"\] proxy: " if expect["proxy"] else r"\] engine: ")
            problems = verify_applied(logs.wait_marks(wanted), protocol, expect)
        else:
            problems = []
        if problems:
            raise RuntimeError(f"the Clearcote container ({image}) did not apply what launch() asked for: "
                               + "; ".join(problems) + ". It was stopped and removed.")
    except BaseException:
        _remove(exe, cid)
        raise
    finally:
        if logs is not None:
            logs.stop()
    return {"id": cid, "image": image, "endpoint": f"http://127.0.0.1:{port}", "serve_protocol": protocol, "exe": exe}


def _connect_options(kwargs):
    connect = {"timeout": _CONNECT_TIMEOUT_MS}
    connect.update({k: kwargs[k] for k in ("timeout", "slow_mo") if kwargs.get(k) is not None})
    return connect


def _info(container):
    return {k: container[k] for k in ("id", "image", "endpoint", "serve_protocol")}


def _warn_request_api_unproxied(kwargs):
    """The browser in the container uses the proxy; Playwright's request API runs here, over CDP, with no
    proxy of its own (_reqproxy.py), so it connects from this machine."""
    if kwargs.get("proxy"):
        from ._reqproxy import warn_request_api
        warn_request_api("clearcote: with docker, context.request / page.request do not use the proxy and connect "
                         "from this machine's IP; make API calls inside the page (page.evaluate(\"fetch(...)\")) "
                         "instead.", kwargs.get("quiet", False))


def launch_docker(kwargs: dict):
    """``clearcote.launch()`` on macOS (see the module docstring): the Playwright Browser of a Clearcote
    container. ``close()`` disconnects and stops the container."""
    from . import _install_headed_viewport, _playwright
    from ._colorscheme import install_color_scheme_default_connected
    from ._humanize import install_humanize, install_humanize_on_context

    container = start_container(kwargs, quiet=kwargs.get("quiet", False))
    _warn_request_api_unproxied(kwargs)
    disconnect = None
    try:
        browser = _playwright().chromium.connect_over_cdp(container["endpoint"], **_connect_options(kwargs))
        disconnect = browser.close
        browser.docker_container = _info(container)

        def close(*args, **kw):
            try:
                return disconnect(*args, **kw)
            finally:
                _remove(container["exe"], container["id"])

        browser.close = close
        # The window is real (on the image's virtual display, sized to the persona's screen): an
        # emulated 1280x720 viewport on top of it is the impossible-window tell a local launch avoids.
        _install_headed_viewport(browser)
        # Playwright emulates prefers-color-scheme: light in every context it manages, a connected one
        # included: measured (2026-10-21, fingerprint audit), every persona seed reported light through
        # Docker while the same engine launched natively reports dark on about one seed in three. The
        # same default as the native launch, here without its engine gate: an engine too old to decide
        # the scheme from the persona shows the container's (light) host theme either way.
        install_color_scheme_default_connected(browser)
        seed = kwargs.get("fingerprint")
        humanize, show_cursor = kwargs.get("humanize", False), kwargs.get("show_cursor", False)
        for ctx in browser.contexts:
            install_humanize_on_context(ctx, humanize, show_cursor, browser, seed)
        install_humanize(browser, humanize, show_cursor, seed=seed)
        return browser
    except BaseException:
        if disconnect is not None:
            try:
                disconnect()
            except Exception:  # noqa: BLE001, S110 -- the setup error is the one worth raising
                pass
        _remove(container["exe"], container["id"])
        raise


async def launch_docker_async(kwargs: dict):
    """Async twin of :func:`launch_docker` (``clearcote.async_api.launch()`` on macOS)."""
    import asyncio

    from ._colorscheme import install_color_scheme_default_connected_async
    from ._humanize_async import install_humanize, install_humanize_on_context
    from .async_api import _bind_driver, _install_headed_viewport, _start_driver

    container = await asyncio.to_thread(start_container, kwargs, kwargs.get("quiet", False))
    _warn_request_api_unproxied(kwargs)
    pw = disconnect = None
    try:
        pw = await _start_driver()
        browser = await pw.chromium.connect_over_cdp(container["endpoint"], **_connect_options(kwargs))
        disconnect = browser.close
        _bind_driver(browser, pw)  # close() also stops this browser's own Playwright driver
        browser.docker_container = _info(container)
        orig_close = browser.close

        async def close(*args, **kw):
            try:
                return await orig_close(*args, **kw)
            finally:
                await asyncio.to_thread(_remove, container["exe"], container["id"])

        browser.close = close
        _install_headed_viewport(browser)
        await install_color_scheme_default_connected_async(browser)  # see launch_docker
        seed = kwargs.get("fingerprint")
        humanize, show_cursor = kwargs.get("humanize", False), kwargs.get("show_cursor", False)
        for ctx in browser.contexts:
            await install_humanize_on_context(ctx, humanize, show_cursor, browser, seed)
        await install_humanize(browser, humanize, show_cursor, seed=seed)
        return browser
    except BaseException:
        for step in (disconnect, pw.stop if pw is not None else None):
            try:
                if step is not None:
                    await step()
            except Exception:  # noqa: BLE001, S110
                pass
        await asyncio.to_thread(_remove, container["exe"], container["id"])
        raise
