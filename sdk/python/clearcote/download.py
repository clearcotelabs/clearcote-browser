"""Resolve the Clearcote browser binary: download a release, verify it, extract it to a
per-version cache, and return the chrome.exe path.

Two modes:
  * pinned (default)    — download the exact release baked into this SDK (release.py) and verify
                          its zip + chrome.exe against the SHA-256 hashes there. The hash IS the
                          trust anchor: you audit it once, in the package you installed.
  * auto_update (opt-in)— resolve the NEWEST GitHub release at runtime, verify the zip against
                          that release's published SHA256SUMS.txt, and — when a ``gpg`` binary is
                          available — verify SHA256SUMS.txt.asc against the pinned signing-key
                          fingerprint. Stay current without bumping the SDK. Falls back to the
                          pinned release if GitHub is unreachable.
A hash mismatch (either mode) is always a hard failure and the partial file is removed.

Uses only the standard library (urllib + hashlib + zipfile); GPG verification is best-effort and
only runs if a ``gpg`` executable is on PATH.
"""

import contextlib
import datetime
import email.utils
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import socket
import subprocess  # noqa: S404
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile

from ._promanifest import ProManifestError, verify_pro_manifest
from .release import PLATFORMS, RELEASE, REPO, SIGNING_KEY_FPR, open_platform_key, platform_release, pro_platform_key


def _log(quiet, msg):
    if not quiet:
        sys.stderr.write(f"[clearcote] {msg}\n")
        sys.stderr.flush()


def _auto_update_requested(opt):
    if opt is not None:
        return bool(opt)
    return os.environ.get("CLEARCOTE_AUTO_UPDATE") in ("1", "true")


def _cache_root():
    env = os.environ.get("CLEARCOTE_CACHE")
    if env:
        return env
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        return os.path.join(base, "clearcote", "Cache")
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~/Library/Caches"), "clearcote")
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "clearcote")


def default_cache_root():
    """Per-OS cache root for downloaded browsers (CLEARCOTE_CACHE overrides)."""
    return _cache_root()


def _app_binary(dirpath, name):
    """``<X>.app/Contents/MacOS/<name>`` at the top of ``dirpath`` (or one folder down), else None.

    The macOS build is a bundle: the executable is ``Chromium.app/Contents/MacOS/Chromium``, and the
    same tree holds ``Chromium Framework`` and the ``Chromium Helper*`` apps. Looking for the bundle's
    own executable first means a name search can never land on one of those."""
    try:
        tops = sorted(os.listdir(dirpath))
    except OSError:
        return None
    for parent in [dirpath] + [os.path.join(dirpath, t) for t in tops if not t.endswith(".app")]:
        try:
            entries = tops if parent == dirpath else sorted(os.listdir(parent))
        except OSError:
            continue
        for entry in entries:
            if entry.endswith(".app"):
                exe = os.path.join(parent, entry, "Contents", "MacOS", name)
                if os.path.isfile(exe):
                    return exe
    return None


def _find(dirpath, name):
    app = _app_binary(dirpath, name)
    if app:
        return app
    name = name.lower()
    for root, dirs, files in os.walk(dirpath):
        # never descend into a macOS framework: it holds the helper apps, never the browser itself
        dirs[:] = [d for d in dirs if not d.endswith(".framework")]
        for f in files:
            if f.lower() == name:
                return os.path.join(root, f)
    return None


MANIFEST = ".manifest.json"

# Files Chromium cannot start without. A tree missing any of these does not fail at launch with a
# usable error — it CHECK-crashes inside the browser process before Playwright can attach, e.g. a
# missing icudtl.dat dies with "Invalid file descriptor to ICU data received" / "Check failed:
# result" and exit code 0xC0000003. Cheap to stat, so this list is checked on EVERY resolve; the
# full manifest (below) is checked once per process.
CRITICAL_FILES = {
    "win32": ["chrome.exe", "chrome.dll", "chrome_elf.dll", "icudtl.dat",
              "snapshot_blob.bin", "resources.pak"],
    # The macOS builds (PRO and the open pin) are a Chromium.app bundle: the payload sits inside the framework, reached
    # through its Versions/Current symlink (which the ditto extraction keeps).
    "darwin": ["Chromium.app/Contents/MacOS/Chromium", "Chromium.app/Contents/Info.plist",
               "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/Current/"
               "Chromium Framework"],
    "other": ["icudtl.dat", "snapshot_blob.bin", "resources.pak"],
}

_scanned = set()  # browser dirs whose full manifest already verified in this process


def _critical_names():
    return CRITICAL_FILES[sys.platform if sys.platform in ("win32", "darwin") else "other"]


def _write_manifest(base, browser_dir):
    """Snapshot every extracted file's size next to the tree, so a LATER launch can tell a healthy
    install from one that antivirus, a full disk, or an interrupted copy has since eaten."""
    files = {}
    for root, _dirs, names in os.walk(browser_dir):
        for name in names:
            path = os.path.join(root, name)
            try:
                files[os.path.relpath(path, browser_dir).replace("\\", "/")] = os.path.getsize(path)
            except OSError:
                pass
    # Written to a temporary file and renamed into place, so no reader ever sees half a manifest.
    tmp = os.path.join(base, f"{MANIFEST}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"files": files}, f)
        for attempt in range(10):
            try:
                os.replace(tmp, os.path.join(base, MANIFEST))
                return
            except PermissionError:  # Windows: a reader has the old one open this instant
                if os.name != "nt" or attempt == 9:
                    raise
                time.sleep(0.05)
    except OSError:  # a manifest is an optimisation, never a reason to fail an install
        with contextlib.suppress(OSError):
            os.remove(tmp)


def _check_names(browser_dir, names, sizes=None):
    """Return a list of "<file> — <problem>" strings for missing / truncated entries."""
    problems = []
    for name in names:
        path = os.path.join(browser_dir, name.replace("/", os.sep))
        try:
            got = os.path.getsize(path)
        except OSError:
            problems.append(f"{name} — missing")
            continue
        want = (sizes or {}).get(name)
        if want is not None and got != want:
            problems.append(f"{name} — {got:,} bytes, expected {want:,}")
        elif want is None and got == 0:
            problems.append(f"{name} — empty (0 bytes)")
    return problems


def verify_install(browser_dir, base=None, full=None, integrity=None):
    """Check an extracted browser tree and return a list of problems ([] when healthy).

    Always checks CRITICAL_FILES (a few stats). When ``base`` holds a manifest written at install
    time, also checks every recorded file's exact size — once per process per tree by default,
    since a full tree is ~700 files; pass ``full=True`` to force it."""
    hashes = (integrity or {}).get("hashes")  # not a Chrome build: these files, by hash, instead of Chrome's list
    problems = [] if hashes else _check_names(browser_dir, _critical_names())
    if problems:
        return problems
    for name, want in (hashes or {}).items():
        path = _find(browser_dir, name)
        if not path or _sha256_file(path).lower() != want.lower():
            problems.append(f"{name} — " + ("SHA-256 mismatch" if path else "missing"))
    if problems:
        return problems

    # Protected-code hashes are deliberately never memoised. The manifest catches damaged files;
    # these authoritative release hashes catch same-size edits before every managed launch.
    if integrity and integrity.get("binary_sha256") and not hashes:
        binary = _find(browser_dir, integrity["binary"])
        if not binary:
            problems.append(f'{integrity["binary"]} — missing')
        elif _sha256_file(binary).lower() != integrity["binary_sha256"].lower():
            problems.append(f'{integrity["binary"]} — SHA-256 mismatch')
    if integrity and integrity.get("chrome_dll_sha256") and sys.platform == "win32":
        dll = _find(browser_dir, "chrome.dll")
        if not dll:
            problems.append("chrome.dll — missing")
        elif _sha256_file(dll).lower() != integrity["chrome_dll_sha256"].lower():
            problems.append("chrome.dll — SHA-256 mismatch")
    if problems:
        return problems

    manifest = os.path.join(base or os.path.dirname(browser_dir), MANIFEST)
    key = os.path.normcase(os.path.abspath(browser_dir))
    if full is False or (full is None and key in _scanned) or not os.path.exists(manifest):
        return problems
    try:
        with open(manifest, encoding="utf-8") as f:
            sizes = (json.load(f) or {}).get("files") or {}
    except (OSError, ValueError):
        return problems
    problems = _check_names(browser_dir, list(sizes), sizes)
    if not problems:
        _scanned.add(key)
    return problems


def broken_install_error(browser_dir, problems, repairable=True):
    """The message a user actually needs when the tree is damaged: what is wrong, and how to fix
    it — instead of the browser CHECK-crashing during startup with an ICU stack trace."""
    shown = "\n".join(f"    {p}" for p in problems[:8])
    more = f"\n    ... and {len(problems) - 8} more" if len(problems) > 8 else ""
    fix = (
        f"Delete the folder and let Clearcote re-download it:\n"
        f"    {os.path.dirname(browser_dir)}\n"
        if repairable else
        "Re-create this browser directory from a complete copy (or unset CLEARCOTE_BINARY /\n"
        "executable_path and let Clearcote download and verify its own build).\n"
    )
    return RuntimeError(
        f"Clearcote browser install is incomplete or corrupted:\n    {browser_dir}\n"
        f"{shown}{more}\n\n"
        f"The browser cannot start without these files — it would crash during startup with an\n"
        f"ICU / 'Check failed' error before Playwright can attach.\n\n"
        f"{fix}\n"
        "Common causes: antivirus quarantined a file, the disk filled up mid-install, or the\n"
        "directory was copied by something that did not finish (e.g. a bundled app copying it out\n"
        "of a PyInstaller temp dir). Excluding the Clearcote cache directory from real-time\n"
        "antivirus scanning prevents a repeat."
    )


def check_install(exe):
    """Validate the tree around a caller-supplied binary (``executable_path`` / ``CLEARCOTE_BINARY``
    — e.g. a browser bundled into a packaged app). Raises with a clear message when it is damaged.

    Deliberately lenient about LAYOUT, strict about COMPLETENESS: a caller may point at something
    that is not a flat Chromium tree at all (installed Google Chrome keeps its DLLs in a versioned
    subfolder), and refusing to launch that would be a false alarm. So the check only engages once
    the directory looks flat — at least one non-binary payload file sits next to the exe — and then
    every other payload file is required. That is exactly the damaged-copy case: most of the tree
    present, one or two files eaten."""
    if not exe or not os.path.exists(exe):
        return  # the launcher reports a missing binary better than we can
    browser_dir = os.path.dirname(os.path.abspath(exe))
    payload = [n for n in _critical_names() if not n.lower().startswith("chrome.ex")]
    if not any(os.path.exists(os.path.join(browser_dir, n)) for n in payload):
        return  # not a flat Chromium tree (or not ours) — nothing we can meaningfully assert
    problems = verify_install(browser_dir)
    if problems:
        raise broken_install_error(browser_dir, problems, repairable=False)


def _cached(base, binary, quiet=False, repair=True, full=None, integrity=None):
    """The cached chrome path for an install base, or None when absent or damaged.

    A damaged tree returns None so the caller re-downloads: the ``.verified`` marker only records
    that the archive hashed correctly AT INSTALL TIME, and the files can be eaten afterwards (the
    binary itself too: antivirus quarantine, or browser/ deleted by hand).
    ``repair`` also moves the damaged tree out of the way; pass False when not holding the install
    lock, so only the process that will re-install touches it. ``full`` as for verify_install."""
    if not os.path.exists(os.path.join(base, ".verified")):
        return None
    browser_dir = os.path.join(base, "browser")
    cached = _find(browser_dir, binary)
    problems = verify_install(browser_dir, base, full, integrity) if cached else [f"{binary} — missing"]
    if problems:
        if not repair:
            return None
        _log(quiet, f"cached browser is damaged ({problems[0]}) — re-downloading")
        # Moved aside first: if a running browser still holds its files, this stops here with "close it",
        # with the tree still marked, instead of leaving an unmarked tree that no later install can move.
        _move_aside(base, browser_dir)
        for marker in (".verified", MANIFEST):
            try:
                os.remove(os.path.join(base, marker))
            except OSError:
                pass
        return None
    return cached


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _launch_integrity(rel):
    if not rel.get("exe_sha256"):
        return None
    return {
        "binary": rel.get("binary", "chrome.exe"),
        "binary_sha256": rel["exe_sha256"],
        "chrome_dll_sha256": rel.get("chrome_dll_sha256"),
        **({"hashes": rel["binaries"]} if rel.get("binaries") else {}),
    }


def warm_files(dirpath):
    """Read every file in ``dirpath`` once so on-access antivirus finishes scanning the
    freshly-extracted, unsigned binaries BEFORE the browser is launched.

    Windows-only concern: launching a just-extracted ``chrome.exe`` can race the real-time AV
    scan of ``chrome_elf.dll`` (the SxS assembly member the exe's manifest depends on). If the DLL
    is still locked / being scanned at launch, Windows reports "spawn UNKNOWN" / "side-by-side
    configuration is incorrect" AND caches that negative activation context against the path, so
    every later launch from that path keeps failing. Forcing a sequential read here makes the AV
    scan happen up front and closes the race. Cheap, best-effort, and safe to call anywhere."""
    for root, _dirs, files in os.walk(dirpath):
        for name in files:
            try:
                with open(os.path.join(root, name), "rb") as fh:
                    while fh.read(1 << 20):
                        pass
            except OSError:
                pass


def _http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "clearcote-sdk"})
    # timeout is the socket idle timeout (max wait per read), so a stalled connection fails fast
    # instead of hanging first-run launch forever. 30s for small API/text fetches.
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        return resp.read()


def _download_user_agent():
    """Sent on the archive download, so a server log can tell which SDK fetched a build (it used to say
    "clearcote-sdk"). Resolved per call: this module is imported before the package sets __version__."""
    try:
        from . import __version__
    except ImportError:
        __version__ = "unknown"
    return f"clearcote-sdk/{__version__} (python)"


class DownloadHttpError(RuntimeError):
    """An archive download the server refused; ``retry_after_sec`` is its Retry-After, when it sent one."""

    def __init__(self, message, status, retry_after_sec=None):
        super().__init__(message)
        self.status = status
        self.retry_after_sec = retry_after_sec


def _retry_after_seconds(value, now=None):
    """Seconds from a Retry-After header (delta-seconds or an HTTP date); None when absent or unreadable.
    ``now`` is epoch seconds."""
    v = str(value or "").strip()
    if not v:
        return None
    if re.fullmatch(r"\d+", v):
        return int(v)
    try:
        at = email.utils.parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        return None
    if at is None:
        return None
    if at.tzinfo is None:  # "-0000" and obsolete zones: RFC 9110 dates are always GMT
        at = at.replace(tzinfo=datetime.timezone.utc)
    return max(0, math.ceil(at.timestamp() - (time.time() if now is None else now)))


def _download(url, dest, expected_size, quiet):
    """Stream the download to dest, hashing as we go; return the hex digest."""
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": _download_user_agent()})
    # 60s socket idle timeout: aborts a stalled stream (no bytes for 60s) without capping the
    # total time of the large (~242 MB) binary download, since the timeout resets each read.
    try:
        resp = urllib.request.urlopen(req, timeout=60)  # noqa: S310
    except urllib.error.HTTPError as e:
        retry = _retry_after_seconds(e.headers.get("Retry-After") if e.headers else None)
        e.close()
        raise DownloadHttpError(f"Clearcote download failed: HTTP {e.code} {e.reason} for {url}",
                                e.code, retry) from None
    with resp, open(dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or expected_size or 0)
        seen = 0
        last = -1
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            h.update(chunk)
            seen += len(chunk)
            if not quiet and total:
                pct = int(seen * 100 / total)
                if pct != last and pct % 5 == 0:
                    last = pct
                    sys.stderr.write(
                        f"\r[clearcote] downloading {pct}% "
                        f"({seen // 10**6}/{total // 10**6} MB)"
                    )
                    sys.stderr.flush()
    if not quiet:
        sys.stderr.write("\n")
        sys.stderr.flush()
    return h.hexdigest()


def _parse_sums(text, asset_name, binary):
    """Pull the archive + inner-binary hashes out of a SHA256SUMS.txt body. ``binary`` is the label the
    inner binary has there: the pin's ``sums_binary`` ("linux-arm64-chrome") or its file name."""
    out = {}
    for raw in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+[*]?(.+)$", raw.strip())
        if not m:
            continue
        base = re.split(r"[\\/]", m.group(2))[-1]
        if base == asset_name:
            out["archive"] = m.group(1).lower()
        elif base == binary:
            out["bin"] = m.group(1).lower()
    return out


def _resolve_latest(quiet):
    """Resolve the newest non-draft GitHub release with THIS platform's asset + SHA256SUMS.txt.

    Returns a release dict (with ``unpinned=True`` and ``asc_url``/``key_url``) or None.
    """
    pin = platform_release()
    if pin is None:  # unsupported OS -> nothing to auto-resolve
        return None
    glob, binary = pin["asset_glob"], pin["binary"]
    asset_re = re.compile(rf"^clearcote-.*-{re.escape(glob)}\.(?:zip|tar\.xz)$")
    ver_re = re.compile(rf"^clearcote-(.+)-{re.escape(glob)}\.(?:zip|tar\.xz)$")
    try:
        data = json.loads(_http_get(f"https://api.github.com/repos/{REPO}/releases?per_page=30"))
    except Exception as exc:  # noqa: BLE001
        _log(quiet, f"auto-update: couldn't reach GitHub ({exc}); using pinned {RELEASE['tag']}")
        return None
    # Skip drafts AND prereleases: a prerelease can be a one-platform build (pre.24 macOS, pre.26 Linux
    # arm64) that also re-ships the other platforms' archives; auto-update must not move everyone to it.
    releases = sorted(
        (r for r in data if r and not r.get("draft") and not r.get("prerelease")),
        key=lambda r: r.get("published_at") or "",
        reverse=True,
    )
    for r in releases:
        assets = r.get("assets") or []
        asset = next((a for a in assets if asset_re.match(a["name"])), None)
        sums_asset = next((a for a in assets if a["name"] == "SHA256SUMS.txt"), None)
        if not asset or not sums_asset:
            continue
        try:
            parsed = _parse_sums(
                _http_get(sums_asset["browser_download_url"]).decode("utf-8", "replace"),
                asset["name"], pin.get("sums_binary", binary))
        except Exception:  # noqa: BLE001
            continue
        if not parsed.get("archive"):
            continue
        m = ver_re.match(asset["name"])
        asc = next((a for a in assets if a["name"] == "SHA256SUMS.txt.asc"), None)
        key = next((a for a in assets if a["name"] == "clearcote-signing-key.asc"), None)
        return {
            "tag": r["tag_name"],
            "version": m.group(1) if m else r["tag_name"],
            "asset": asset["name"],
            "url": asset["browser_download_url"],
            "sha256": parsed["archive"],
            "exe_sha256": parsed.get("bin", ""),
            "size": asset.get("size") or 0,
            "os": pin["os"],
            "archive": pin["archive"],
            "binary": binary,
            "unpinned": True,
            "asc_url": asc["browser_download_url"] if asc else None,
            "key_url": key["browser_download_url"] if key else None,
        }
    return None


def _has_gpg():
    try:
        return subprocess.run(["gpg", "--version"], capture_output=True).returncode == 0  # noqa: S603,S607
    except Exception:  # noqa: BLE001
        return False


def _validsig_by(status_out, fpr):
    """True when gpg --status-fd output has a VALIDSIG made by ``fpr`` (signing subkey or primary key).

    Decided on the status line, not the exit code: gpg can exit non-zero over agent noise on a good
    signature, and a published key file holding a second key must not be able to sign for us.
    """
    want = fpr.upper()
    for ln in (status_out or "").splitlines():
        parts = ln.split()
        if len(parts) >= 3 and parts[0] == "[GNUPG:]" and parts[1] == "VALIDSIG":
            if parts[2].upper() == want or parts[-1].upper() == want:
                return True
    return False


def _gpg_verify(rel, sums_body, quiet):
    """Best-effort: import the published key into a throwaway keyring, confirm its fingerprint
    matches the pinned one, then verify SHA256SUMS.txt.asc. Returns "ok" | "skipped" | "failed".
    """
    if not rel.get("asc_url") or not rel.get("key_url"):
        return "skipped"
    if not _has_gpg():
        _log(quiet, "auto-update: gpg not found — skipping signature check (zip is still SHA-256-verified)")
        return "skipped"
    home = tempfile.mkdtemp(prefix="ccgpg-")
    key_path = os.path.join(home, "key.asc")
    sums_path = os.path.join(home, "SHA256SUMS.txt")
    asc_path = os.path.join(home, "SHA256SUMS.txt.asc")

    def gpg(*args):
        # Run inside the keyring folder with relative names: Git for Windows' newer gpg (2.4) reads "C:\..." as
        # a relative path, so a full Windows path finds no keyring and every release looks badly signed.
        return subprocess.run(  # noqa: S603,S607
            ["gpg", "--homedir", ".", "--batch", *args], capture_output=True, text=True, cwd=home
        )

    try:
        # Bytes, never text mode: on Windows text mode turns LF into CRLF and the signature no longer matches.
        with open(sums_path, "wb") as f:
            f.write(sums_body.encode("utf-8"))
        with open(key_path, "wb") as f:
            f.write(_http_get(rel["key_url"]))
        with open(asc_path, "wb") as f:
            f.write(_http_get(rel["asc_url"]))
        # The import's exit code is not used: Git for Windows' gpg exits 2 ("can't connect to the agent")
        # on a throwaway --homedir even though the key IS imported. The fingerprint check below decides.
        gpg("--import", "key.asc")
        shown = gpg("--with-colons", "--fingerprint")
        fprs = [ln.split(":")[9] for ln in shown.stdout.splitlines() if ln.startswith("fpr:")]
        if SIGNING_KEY_FPR not in fprs:
            _log(quiet, f"auto-update: signing key fingerprint mismatch (expected {SIGNING_KEY_FPR})")
            return "failed"
        verified = gpg("--status-fd", "1", "--verify", "SHA256SUMS.txt.asc", "SHA256SUMS.txt")
        return "ok" if _validsig_by(verified.stdout, SIGNING_KEY_FPR) else "failed"
    except Exception:  # noqa: BLE001
        return "failed"
    finally:
        shutil.rmtree(home, ignore_errors=True)


# Install lock. One protocol, the same in Python (download.py), Node (download.ts) and .NET
# (Download.cs) -- change all three together. Any mix of processes installing one build into
# <cache>/<tag> takes turns:
#  1. The lock is the file <tag>/.install-lock, created with O_CREAT|O_EXCL (atomic on every OS and in
#     all three languages; Node has no flock). It holds JSON: pid, start, host, boot, pidns, nonce, sdk,
#     created. "start" is the process start time where the SDK can read it ("linux:" from /proc; "win:"
#     the creation time, Python and .NET), else null; "created" is when the lock was written (ms, Unix).
#  2. The holder touches the file (mtime) every 5 s while it works, from a thread of its own.
#  3. Waiters poll every 0.25 s. A record from this machine (same host, boot id and PID namespace) is stale
#     when its pid is dead, when that pid now belongs to a newer process (another start time; on Windows
#     created after the lock), or -- only without a boot id (Windows, macOS) -- when it was written before
#     the machine last started. A pid confirmed to be the holder is never stale, however old its heartbeat.
#     When that cannot be confirmed, and for any other lock: stale once it (mtime + content) has not changed
#     for 120 s by the waiter's own clock -- 10 s when not valid JSON or its mtime is over 15 min old -- so
#     clocks that disagree do not matter. A stale lock is broken while holding <tag>/.install-lock.break
#     (also O_EXCL; a breaker unchanged for 30 s by the waiter's own clock is removed): if the lock is still
#     exactly what was judged stale, delete it; then delete the breaker.
#  4. The holder re-checks the cache and uses a verified build if one is there now; a tree marked
#     .verified that fails the check (files or the binary gone) is moved aside by the holder and only then
#     unmarked -- if its files are in use, the install stops at once ("close it and try again"). Otherwise
#     it downloads and extracts into <tag>/.tmp-<nonce>/. Then, only while the lock is still its own: it
#     uses a tree that appeared meanwhile and passes the full check, else moves browser/ aside
#     (<tag>/.trash-*; after taking over a holder not confirmed dead, it waits within the install wait while
#     that tree is still in use), moves its tree to <tag>/browser, checks the lock and writes .manifest.json
#     (temporary file, then rename), checks the lock once more and only then writes .verified. A tree that
#     passes the check is never moved or written over by an install. Leftovers (.tmp-*, .trash-*, a breaker
#     unchanged throughout the install) are swept.
#  5. Release deletes the lock only while it still holds our nonce. Waiting gives up after 30 min with an
#     error that names the holder (pid, host) and the lock file.
INSTALL_LOCK = ".install-lock"
_LOCK_POLL = 0.25
_LOCK_HEARTBEAT = 5.0
_LOCK_STALE = 120.0
_LOCK_UNREADABLE = 10.0
_LOCK_ANCIENT = 15 * 60.0
_LOCK_BREAKER_STALE = 30.0
_IN_USE_POLL = 1.0
_BOOT_MARGIN_MS = 5 * 60_000  # the clock can still be corrected in the first minutes after a start
_REUSE_MARGIN_MS = 2_000
INSTALL_WAIT = 30 * 60.0


def _boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def _pid_namespace():
    try:
        return os.readlink("/proc/self/ns/pid")
    except (OSError, AttributeError, NotImplementedError, ValueError):
        return None


def _boot_time_ms():
    """When this machine last started (ms, Unix time), or None."""
    try:
        if os.name == "nt":
            import ctypes
            ticks = ctypes.windll.kernel32.GetTickCount64
            ticks.restype = ctypes.c_uint64
            return time.time() * 1000 - ticks()
        with open("/proc/stat", encoding="utf-8") as f:
            for line in f:
                if line.startswith("btime "):
                    return int(line.split()[1]) * 1000
    except (OSError, AttributeError, ValueError):
        pass
    return None


def _process_start(pid):
    """A marker that differs once ``pid`` belongs to another process: "linux:<start ticks>" from /proc, or
    "win:<creation time, ms Unix>" on Windows; None when it cannot be read."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return None
            ft = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            return f"win:{(ft - 116444736000000000) // 10000}"
        finally:
            kernel32.CloseHandle(handle)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            stat = f.read()
    except OSError:
        return None
    fields = stat[stat.rfind(")") + 2:].split()
    return f"linux:{fields[19]}" if len(fields) > 19 else None


def _pid_alive(pid):
    if not 0 < pid < 2**31:
        return False
    if os.name == "nt":  # os.kill(pid, 0) would TERMINATE the process on Windows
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
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_lock(path):
    """(state, record, mtime, raw bytes); state is "gone", "busy" (cannot be read right now), "ok" or "invalid"."""
    try:
        mtime = os.stat(path).st_mtime
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return "gone", None, None, None
    except OSError:
        return "busy", None, None, None
    try:
        rec = json.loads(raw.decode("utf-8"))
    except ValueError:
        return "invalid", None, mtime, raw
    return ("ok", rec, mtime, raw) if isinstance(rec, dict) else ("invalid", None, mtime, raw)


def _from_here(rec):
    """The record is from this machine (same host, boot id and PID namespace) and names a usable pid."""
    pid, host = rec.get("pid"), rec.get("host")
    return (isinstance(host, str) and host.lower() == socket.gethostname().lower()
            and rec.get("boot") == _boot_id() and rec.get("pidns") == _pid_namespace()
            and isinstance(pid, int) and not isinstance(pid, bool) and 0 < pid < 2**31)


def _owner_state(rec):
    """For a record from this machine: "gone", "alive" (certainly still the holder) or "unknown"."""
    created = rec.get("created")
    created = created if isinstance(created, (int, float)) and not isinstance(created, bool) else None
    boot = _boot_time_ms()
    if rec.get("boot") is None and created is not None and boot is not None and created < boot - _BOOT_MARGIN_MS:
        return "gone"  # written before this machine last started (a boot id, where there is one, tells that)
    if not _pid_alive(rec["pid"]):
        return "gone"
    now = _process_start(rec["pid"])
    start = rec.get("start") if isinstance(rec.get("start"), str) else None
    if now and now.startswith("linux:"):
        if start and start.startswith("linux:"):
            return "alive" if now == start else "gone"
        return "unknown"
    if now and now.startswith("win:"):
        ref = int(start[4:]) if start and start.startswith("win:") and start[4:].isdigit() else created
        if ref is None:
            return "unknown"
        return "gone" if int(now[4:]) > ref + _REUSE_MARGIN_MS else "alive"  # a newer process has the pid
    return "unknown"


def _lock_stale(rec, mtime, unchanged_for):
    """``unchanged_for``: how long the lock has stayed exactly as it is, by this process's own clock."""
    if rec is not None and _from_here(rec):
        state = _owner_state(rec)
        if state != "unknown":
            return state == "gone"
    quick = rec is None or time.time() - mtime > _LOCK_ANCIENT
    return unchanged_for >= (min(_LOCK_STALE, _LOCK_UNREADABLE) if quick else _LOCK_STALE)


def _file_key(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime, st.st_size


def _clear_stale_breaker(breaker, watch):
    """A breaker is held for milliseconds: one that stays exactly the same for the breaker window, by this
    process's own clock, was left by a process that died holding it. Its timestamp alone proves nothing."""
    key, now = _file_key(breaker), time.monotonic()
    if key is None or key != watch.get("key"):
        watch["key"], watch["at"] = key, now
    elif now - watch["at"] >= _LOCK_BREAKER_STALE:
        with contextlib.suppress(OSError):
            os.remove(breaker)
        watch["key"] = None


def _break_stale_lock(path, judged, watch):
    """Delete the lock if it is still exactly ``judged`` (state, mtime, raw), under the breaker file.
    True when the lock is gone afterwards."""
    breaker = path + ".break"
    try:
        os.close(os.open(breaker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    except OSError:
        _clear_stale_breaker(breaker, watch)
        return False
    try:
        state, _rec, mtime, raw = _read_lock(path)
        if (state, mtime, raw) == judged:
            os.remove(path)
            return True
        return state == "gone"
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            os.remove(breaker)


_SDK_NAMES = {"python": "Python", "node": "Node", "dotnet": ".NET"}


def _lock_holder(rec):
    if not rec or not rec.get("pid"):
        return "a process that left no details"
    sdk = _SDK_NAMES.get(rec.get("sdk"), str(rec.get("sdk") or "unknown"))
    return f"process {rec.get('pid')} on {rec.get('host') or 'an unknown machine'} (Clearcote {sdk} SDK)"


def _wait_words(seconds):
    n, unit = (max(1, round(seconds)), "second") if seconds < 120 else (round(seconds / 60), "minute")
    return f"{n} {unit}{'' if n == 1 else 's'}"


class _HeldLock:
    """The install lock while this process holds it: heartbeat thread, ownership check, release."""

    def __init__(self, path, nonce, took_over=False):
        self.path, self.nonce = path, nonce
        self.took_over = took_over  # from a holder that was not confirmed dead (it may still hold its files)
        self._lost = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._beat_loop, name="clearcote-install-lock", daemon=True)
        self._thread.start()

    def held(self):
        """False once the lock file no longer carries our nonce (another process took the lock over)."""
        if self._lost:
            return False
        state, rec, _, _ = _read_lock(self.path)
        if state != "busy" and (rec or {}).get("nonce") != self.nonce:
            self._lost = True
        return not self._lost

    def beat(self):
        if self.held():
            with contextlib.suppress(OSError):
                os.utime(self.path, None)

    def _beat_loop(self):
        while not self._stop.wait(_LOCK_HEARTBEAT):
            self.beat()

    def release(self):
        self._stop.set()
        self._thread.join(5)
        for _ in range(40):  # another process may be reading the file this instant (Windows refuses the delete)
            state, rec, _, _ = _read_lock(self.path)
            if state == "gone" or (state != "busy" and (rec or {}).get("nonce") != self.nonce):
                return
            if state == "ok":
                try:
                    os.remove(self.path)
                    return
                except FileNotFoundError:
                    return
                except OSError:
                    pass
            time.sleep(0.05)


def _acquire_install_lock(base, timeout=None, quiet=True):
    """Wait for, then take, the install lock of build directory ``base`` (see the protocol above)."""
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, INSTALL_LOCK)
    nonce = uuid.uuid4().hex
    body = json.dumps({"pid": os.getpid(), "start": _process_start(os.getpid()), "host": socket.gethostname(),
                       "boot": _boot_id(), "pidns": _pid_namespace(), "nonce": nonce, "sdk": "python",
                       "created": int(time.time() * 1000)}).encode("utf-8")
    wait = INSTALL_WAIT if timeout is None else timeout
    deadline = time.monotonic() + wait
    told = False
    refused = 0
    seen, seen_at = None, 0.0  # the lock as last read, and since when (our clock) it has looked like that
    breaker_watch = {}
    took_over = False
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o644)
        except FileExistsError:
            fd = None
        except PermissionError:  # Windows: the previous lock file is still being deleted
            if os.name != "nt":
                raise
            fd = None
            refused += 1
        if fd is not None:
            try:
                os.write(fd, body)
            except OSError:
                os.close(fd)
                with contextlib.suppress(OSError):
                    os.remove(path)
                raise
            os.close(fd)
            return _HeldLock(path, nonce, took_over)
        took_over = False
        state, rec, mtime, raw = _read_lock(path)
        if state != "gone":
            refused = 0
        elif refused > 40:  # no lock file, yet we may not create one: not a race, a real error
            raise PermissionError(f"Clearcote cannot create {path}: permission denied")
        now = time.monotonic()
        if (state, mtime, raw) != seen:
            seen, seen_at = (state, mtime, raw), now
        if (state in ("ok", "invalid") and _lock_stale(rec, mtime, now - seen_at)
                and _break_stale_lock(path, seen, breaker_watch)):
            _log(quiet, f"removed an abandoned install lock ({_lock_holder(rec)})")
            took_over = not (rec is not None and _from_here(rec) and _owner_state(rec) == "gone")
            continue
        if now >= deadline:
            here = _owner_state(rec) if state == "ok" and _from_here(rec) else None
            note = {"alive": ", which is still running",
                    "unknown": "; that process number may now belong to another program"}.get(here, "")
            raise RuntimeError(
                f"Gave up after {_wait_words(wait)} waiting for another program to finish installing the "
                f"Clearcote browser in\n    {base}\n"
                f"The other installer is {_lock_holder(rec)}{note}. If no Clearcote program is installing "
                f"this build, delete this file and try again:\n    {path}")
        if not told and state == "ok":
            _log(quiet, f"another program is installing this browser build ({_lock_holder(rec)}); waiting for it")
            told = True
        time.sleep(_LOCK_POLL)


@contextlib.contextmanager
def _install_lock(base, quiet=True, timeout=None):
    """One installer per build directory at a time, across processes, SDKs and containers that share a
    cache volume (the macOS Docker launch mounts one named volume into every licensed container). Without
    it, two first launches both downloaded into ``base`` and one deleted files the other was running."""
    lock = _acquire_install_lock(base, timeout, quiet)
    try:
        yield lock
    finally:
        lock.release()


class _LockLost(Exception):
    """Another process judged our install lock stale and took over."""


def _remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)


def _rename_dir(src, dst):
    for attempt in range(10):
        try:
            os.rename(src, dst)
            return
        except PermissionError:  # Windows: a scanner can hold a file in the fresh tree for a moment
            if os.name != "nt" or attempt == 9:
                raise
            time.sleep(0.2)


class _InUse(RuntimeError):
    """A tree that must be moved aside is in use (Windows will not move a folder whose files are open)."""


def _move_aside(base, browser_dir):
    """Move a tree that must be replaced out of the way, then delete it if nothing is using it."""
    trash = os.path.join(base, ".trash-" + uuid.uuid4().hex[:12])
    try:
        _rename_dir(browser_dir, trash)
    except FileNotFoundError:
        return
    except OSError as e:
        raise _InUse(
            f"Clearcote cannot replace the browser files in\n    {browser_dir}\n"
            f"because another program is still using them ({e}).\n"
            "Close every program that uses this Clearcote browser, then try again.") from None
    _remove_tree(trash)  # what is still in use stays until the next install sweeps it


def _move_aside_when_free(base, browser_dir, lock, quiet):
    """Move an unverified browser/ aside. After taking over a holder that was not confirmed dead (it was
    suspended), its half-installed tree can stay in use until it resumes and finds the lock gone: wait for
    that, within the install wait, instead of failing. In any other case an in-use tree fails at once."""
    deadline = time.monotonic() + INSTALL_WAIT
    told = False
    while True:
        try:
            _move_aside(base, browser_dir)
            return
        except _InUse:
            if lock is None or not lock.took_over or time.monotonic() >= deadline:
                raise
            if not lock.held():
                raise _LockLost() from None
            if not told:
                _log(quiet, f"waiting for the installer that lost the lock to let go of {browser_dir}")
                told = True
            time.sleep(_IN_USE_POLL)


def _sweep_leftovers(base, asset=None, breaker_seen=None):
    """Remove what an install that stopped part-way left behind. Only called by the lock holder.

    Returns the breaker file's state now (and when, by this process's clock). Given its state at the start
    of the install, removes a breaker that has not changed since, once that is the breaker window or more:
    one left by a process killed while it broke a stale lock."""
    with contextlib.suppress(OSError):
        for name in os.listdir(base):
            if name == ".incoming" or name.startswith((".tmp-", ".trash-")):
                _remove_tree(os.path.join(base, name))
            elif name.startswith(MANIFEST + ".tmp-"):
                os.remove(os.path.join(base, name))
    breaker = os.path.join(base, INSTALL_LOCK + ".break")
    key, now = _file_key(breaker), time.monotonic()
    if breaker_seen and key is not None and key == breaker_seen[0] and now - breaker_seen[1] >= _LOCK_BREAKER_STALE:
        with contextlib.suppress(OSError):
            os.remove(breaker)
    if asset:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(base, asset))  # where earlier versions downloaded the archive
    return key, now


def _fetch_and_verify(rel, base, quiet):
    """Download + verify a resolved release into ``base``; return the extracted chrome.exe path.

    Holds ``base``'s install lock: a second process that missed the cache at the same moment waits, then
    uses the tree the first one finished instead of downloading over it."""
    binary = rel.get("binary", "chrome.exe")
    for _ in range(3):
        with _install_lock(base, quiet) as lock:
            cached = _cached(base, binary, quiet, integrity=_launch_integrity(rel))
            if cached:
                _log(quiet, f"installed by another process meanwhile: {cached}")
                return cached
            try:
                return _fetch_and_verify_unlocked(rel, base, quiet, lock)
            except _LockLost:
                pass
            except Exception:
                if lock.held():
                    raise
            _log(quiet, "another process took over or changed this install; checking again")
    raise RuntimeError(f"Clearcote could not install {rel['tag']}: other processes kept taking over the install in {base}")


def _fetch_and_verify_unlocked(rel, base, quiet, lock=None):
    """Download + verify a resolved release into ``base``; return the extracted chrome.exe path.

    The caller holds the install lock (``lock``). Everything is written under ``base/.tmp-<nonce>``
    first, and the finished tree is moved into place only while the lock is still ours."""
    os.makedirs(base, exist_ok=True)
    breaker_seen = _sweep_leftovers(base, rel["asset"])
    tmp = os.path.join(base, ".tmp-" + (lock.nonce if lock else uuid.uuid4().hex))
    os.makedirs(tmp)
    try:
        return _install_into(rel, base, tmp, quiet, lock, breaker_seen)
    finally:
        _remove_tree(tmp)


def _install_into(rel, base, tmp, quiet, lock, breaker_seen=None):
    browser_dir = os.path.join(base, "browser")
    zip_path = os.path.join(tmp, rel["asset"])

    tail = ", latest" if rel.get("unpinned") else ""
    _log(quiet, f"fetching Clearcote {rel['version']} ({rel['tag']}{tail}, "
                f"~{(rel.get('size') or 0) // 10**6} MB)")
    got = _download(rel["url"], zip_path, rel.get("size"), quiet)

    _log(quiet, "verifying SHA-256")
    if got.lower() != rel["sha256"].lower():
        try:
            os.remove(zip_path)
        except OSError:
            pass
        raise RuntimeError(
            "Clearcote archive SHA-256 mismatch — refusing to use it.\n"
            f"  expected {rel['sha256']}\n  got      {got}"
        )

    # For an auto-resolved (un-pinned) release, also confirm authenticity via the signed checksum file.
    if rel.get("unpinned") and rel.get("asc_url"):
        try:
            sums_body = _http_get(
                f"https://github.com/{REPO}/releases/download/{rel['tag']}/SHA256SUMS.txt"
            ).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            sums_body = ""
        if sums_body:
            verdict = _gpg_verify(rel, sums_body, quiet)
            if verdict == "failed":
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
                raise RuntimeError(
                    f"Clearcote {rel['tag']}: GPG signature verification FAILED against the pinned "
                    f"key {SIGNING_KEY_FPR} — refusing to use it."
                )
            if verdict == "ok":
                _log(quiet, f"auto-update: GPG signature OK (key {SIGNING_KEY_FPR})")

    _log(quiet, "extracting")
    # Extract next to the target, then move the finished tree into place, so `browser/` only ever
    # appears once fully written (no partial tree a concurrent launch could pick up), and — on
    # Windows — we can force an on-access AV scan of the finished tree before any launch (below).
    incoming = os.path.join(tmp, "browser")
    _extract(rel, zip_path, incoming)
    with contextlib.suppress(OSError):
        os.remove(zip_path)  # reclaim disk; keep only the extracted tree

    binary = rel.get("binary", "chrome.exe")
    exe = _find(incoming, binary)
    if not exe:
        raise RuntimeError(f"Clearcote archive verified but {binary} was not found inside it.")

    if rel.get("exe_sha256"):
        exe_hash = _sha256_file(exe)
        if exe_hash.lower() != rel["exe_sha256"].lower():
            raise RuntimeError(
                f"Clearcote {binary} SHA-256 mismatch — refusing to use it.\n"
                f"  expected {rel['exe_sha256']}\n  got      {exe_hash}"
            )

    if sys.platform != "win32":
        # Make the launcher executable (tar preserves 0755, but be defensive) + a best-effort setuid
        # on the sandbox helper. The setuid bit only takes effect if chrome-sandbox is root-owned; in
        # containers/non-root, pass --no-sandbox (see docs). We never require root here.
        try:
            os.chmod(exe, 0o755)
        except OSError:
            pass
        sandbox = os.path.join(os.path.dirname(exe), "chrome-sandbox")
        if os.path.exists(sandbox):
            try:
                os.chmod(sandbox, 0o4755)
            except OSError:
                pass

    # Move the tree into place only while the lock is still ours, and never over a tree that passes the full
    # check: one that appeared since the cache check (another installer finished it) may already be running,
    # so use it. One marked verified that fails the check is damaged, and moved aside (we hold the lock).
    if lock is not None:
        lock.beat()
        if not lock.held():
            raise _LockLost()
    done = _cached(base, binary, quiet, repair=True, full=True, integrity=_launch_integrity(rel))
    if done:
        _log(quiet, f"installed by another process meanwhile: {done}")
        return done
    if os.path.exists(os.path.join(base, ".verified")):
        raise _LockLost()  # marked verified meanwhile by another process: start over under the lock
    with contextlib.suppress(OSError):
        os.remove(os.path.join(base, MANIFEST))
    if os.path.lexists(browser_dir):
        _move_aside_when_free(base, browser_dir, lock, quiet)  # not verified: an install that stopped part-way
    _rename_dir(incoming, browser_dir)
    exe = os.path.join(browser_dir, os.path.relpath(exe, incoming))

    if sys.platform == "win32":
        # Pre-scan the whole tree so real-time AV finishes with the freshly-extracted binaries
        # before the first launch — closes the chrome_elf.dll scan race that otherwise poisons the
        # path (see warm_files). One-time cost on install; later cached launches skip it.
        warm_files(browser_dir)

    # Record the finished tree BEFORE the .verified marker, so a launch never sees "verified" with
    # no manifest to check it against -- and only while the lock is still ours, so a late manifest never
    # lands on a tree the new holder is putting in place.
    if lock is not None and not lock.held():
        raise _LockLost()
    _write_manifest(base, browser_dir)
    # Mark it verified only while the lock is still ours: a process that took the lock over meanwhile
    # then finds an unverified tree it may replace, not a verified one it must leave alone.
    if lock is not None and not lock.held():
        raise _LockLost()
    with open(os.path.join(base, ".verified"), "w", encoding="utf-8") as f:
        f.write(rel["sha256"] + "\n")
    _sweep_leftovers(base, breaker_seen=breaker_seen)
    _log(quiet, f"ready: {exe}")
    return exe


def _plat_key():
    """Catalog platform key for this OS (matches the /download/pro `platform` param): "windows",
    "linux", "macos" (Apple Silicon; raises on an Intel Mac), or None."""
    return pro_platform_key()


def _extract(rel, archive_path, dest):
    """Unpack a downloaded archive into ``dest``.

    On macOS the zip holds a ``Chromium.app`` bundle, which needs its symlinks
    (``Versions/Current``, ``Resources``, ...) and exec bits; Python's zipfile keeps neither, so it
    is unpacked with ``ditto`` (``unzip`` if that is missing) and the quarantine attribute cleared:
    the build is unsigned, and Gatekeeper refuses a quarantined bundle."""
    if rel["asset"].endswith(".tar.xz") or rel.get("archive") == "tar.xz":
        import tarfile
        with tarfile.open(archive_path) as t:
            t.extractall(dest)
        return
    if sys.platform == "darwin":
        os.makedirs(dest, exist_ok=True)
        for argv in (["/usr/bin/ditto", "-x", "-k", archive_path, dest],
                     ["/usr/bin/unzip", "-q", "-o", archive_path, "-d", dest]):
            try:
                done = subprocess.run(argv, capture_output=True, text=True)  # noqa: S603
            except OSError:
                continue  # that tool is not on this Mac: try the next one
            if done.returncode != 0:
                raise RuntimeError(f"Clearcote could not unpack {rel['asset']} with {argv[0]}: "
                                   f"{(done.stderr or done.stdout or '').strip()[:300]}")
            _clear_quarantine(dest)
            return
        raise RuntimeError("Clearcote needs /usr/bin/ditto or /usr/bin/unzip to unpack the macOS build.")
    with zipfile.ZipFile(archive_path) as z:
        z.extractall(dest)


def _clear_quarantine(dest):
    """Best-effort: drop com.apple.quarantine from every bundle under ``dest``."""
    try:
        apps = [os.path.join(dest, n) for n in os.listdir(dest) if n.endswith(".app")] or [dest]
    except OSError:
        return
    for app in apps:
        with contextlib.suppress(OSError):
            subprocess.run(["/usr/bin/xattr", "-dr", "com.apple.quarantine", app],  # noqa: S603
                           capture_output=True)


def _ver_key(v):
    """Sortable tuple from a version string, e.g. '150.0.7871.115' -> (150, 0, 7871, 115)."""
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:4])


# ── One request per machine ──────────────────────────────────────────────────
# The site's host (Vercel) answers a burst of requests from one address with a 403 challenge page and keeps
# challenging that address for minutes (a customer starting ~25 browsers 1-2 s apart was cut off for 3-4
# minutes; with a PRO licence that failed the launches). Every launch that needs the catalog or the PRO answer
# and finds none kept first takes ~/.clearcote/<name>.lock: the process holding it asks the site, the others
# wait (at most _FLIGHT_WAIT seconds) for the answer it keeps. When the holder's request failed (it leaves
# <name>.failed), the others do not ask again for _FLIGHT_FAILED_QUIET seconds and use their fall-back.
_FLIGHT_WAIT = 45.0
_FLIGHT_STALE = 60.0  # a lock this old belongs to a process that died while asking: taken over
_FLIGHT_FAILED_QUIET = 30.0


class _PeerFailed(Exception):
    """Another process on this machine just asked and failed: do not ask again right now."""


def _flight_take(lock_path):
    """True when this process took the lock, False while another process holds a live one. A lock that
    can't be made (read-only home) is no reason to fail: True, and this process just asks."""
    for _ in range(3):
        try:
            os.makedirs(os.path.dirname(lock_path), exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(lock_path)
            except OSError:
                continue  # just released: try again
            if abs(age) < _FLIGHT_STALE:  # just made can read a hair ahead of this clock: live
                return False
            with contextlib.suppress(OSError):
                os.remove(lock_path)
            continue
        except OSError:
            return True
        with contextlib.suppress(OSError):
            os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        return True
    return True


def _recently_failed(failed_path):
    try:
        age = time.time() - os.path.getmtime(failed_path)
    except OSError:
        return False
    return abs(age) < _FLIGHT_FAILED_QUIET


def _single_flight(name, read_kept, ask, transient=lambda exc: True):
    """``read_kept()`` when an answer is kept, else ``ask()`` from at most one process on this machine at a
    time; raises _PeerFailed when another process asked within _FLIGHT_FAILED_QUIET seconds and failed with an
    error ``transient`` accepts (a licence verdict is not one: each process hears it for itself)."""
    import random

    base = os.path.join(str(pathlib.Path.home()), ".clearcote", name)
    lock_path, failed_path = base + ".lock", base + ".failed"
    deadline = time.monotonic() + _FLIGHT_WAIT
    while True:
        if _flight_take(lock_path):
            try:
                kept = read_kept()  # a peer may have finished between the caller's look and the lock
                if kept is not None:
                    return kept
                if _recently_failed(failed_path):
                    raise _PeerFailed(name)
                try:
                    got = ask()
                except Exception as exc:
                    if transient(exc):
                        with contextlib.suppress(OSError), open(failed_path, "w", encoding="ascii"):
                            pass
                    raise
                with contextlib.suppress(OSError):
                    os.remove(failed_path)
                return got
            finally:
                with contextlib.suppress(OSError):
                    os.remove(lock_path)
        kept = read_kept()
        if kept is not None:
            return kept
        if time.monotonic() >= deadline:
            return ask()  # the holder is stuck: ask anyway
        time.sleep(0.2 + random.uniform(0, 0.3))  # noqa: S311 (timing spread, not a secret)


# ── Version catalog cache ────────────────────────────────────────────────────
# The catalog answer is kept in this process and in ~/.clearcote/catalog.json as {at, url, catalog} (`at` in
# epoch seconds), so many launches from one machine ask the site once per _CATALOG_TTL and not once each. A
# burst of requests from one address is answered by the site's host with a 403 challenge page (25 browsers
# started together were enough), which used to end in the bundled snapshot.
_CATALOG_TTL = 600  # seconds a kept answer is used without asking again
# Each process adds its own 0-300 s, so processes started together do not all ask again at the same moment:
# the first one to refresh the file serves the rest.
_CATALOG_TTL_SPREAD = 300
# A kept answer this old is still preferred over the bundled snapshot when the catalog can't be reached.
_CATALOG_STALE_MAX = 7 * 86400
_catalog_memo = {}  # file path -> {"at": epoch seconds, "url": ..., "catalog": the parsed answer}
_catalog_spread = None


def _catalog_path():
    return os.path.join(str(pathlib.Path.home()), ".clearcote", "catalog.json")


def _catalog_ttl():
    global _catalog_spread
    if _catalog_spread is None:
        import random

        _catalog_spread = random.uniform(0, _CATALOG_TTL_SPREAD)  # noqa: S311 (timing spread, not a secret)
    return _CATALOG_TTL + _catalog_spread


def _catalog_entry_age(entry, url):
    """Seconds since a ``{at, url, catalog}`` entry for this URL was kept, or None when it is not usable
    (unreadable, another URL, no builds, or a time ahead of this clock: no proof of age)."""
    try:
        age = time.time() - float(entry["at"])
        catalog = entry["catalog"]
        if entry.get("url") != url or not (isinstance(catalog, dict) and catalog.get("builds")):
            return None
    except (TypeError, KeyError, ValueError, AttributeError):
        return None
    return age if age >= 0 else None


def _kept_catalog(url, max_age):
    """The catalog kept for ``url`` when younger than ``max_age`` seconds (this process first, then the file
    another process may have written), or None."""
    path = _catalog_path()
    entry = _catalog_memo.get(path)
    age = _catalog_entry_age(entry, url)
    if age is None or age >= max_age:
        try:
            with open(path, encoding="utf-8") as f:
                entry = json.load(f)
        except (OSError, ValueError):
            return None  # missing or corrupt: a miss
        age = _catalog_entry_age(entry, url)
        if age is None or age >= max_age:
            return None
        _catalog_memo[path] = entry
    return entry["catalog"]


def _keep_catalog(url, catalog):
    entry = {"at": time.time(), "url": url, "catalog": catalog}
    path = _catalog_path()
    _catalog_memo[path] = entry
    try:
        _replace_json(path, entry)
    except OSError:
        pass  # this process still has it


def _fetch_catalog(quiet=False):
    """The public version catalog (source of truth for which majors exist + each build's tier).

    An answer is reused for about 10-15 minutes, by this process and others on the machine. When the live
    catalog is unreachable, the last kept answer (up to a week old) is used; without one, the bundled snapshot."""
    from .release import CATALOG_FALLBACK, CATALOG_URL

    kept = _kept_catalog(CATALOG_URL, _catalog_ttl())
    if kept is not None:
        return kept

    def ask():
        data = json.loads(_http_get(CATALOG_URL).decode("utf-8"))
        if not (isinstance(data, dict) and data.get("builds")):
            raise ValueError("the catalog answer names no builds")
        _keep_catalog(CATALOG_URL, data)
        return data

    try:
        return _single_flight("catalog", lambda: _kept_catalog(CATALOG_URL, _catalog_ttl()), ask)
    except _PeerFailed:
        exc = "another launch on this machine just failed to reach it"
        stale = _kept_catalog(CATALOG_URL, _CATALOG_STALE_MAX)
        if stale is not None:
            return stale  # said once, by the launch that failed
        _log(quiet, f"version catalog unreachable ({exc}); using the bundled snapshot")
        return CATALOG_FALLBACK
    except Exception as exc:  # noqa: BLE001
        stale = _kept_catalog(CATALOG_URL, _CATALOG_STALE_MAX)
        if stale is not None:
            _log(quiet, f"version catalog unreachable ({exc}); using the last answer kept on this machine")
            return stale
        _log(quiet, f"version catalog unreachable ({exc}); using the bundled snapshot")
        return CATALOG_FALLBACK


def _catalog_available(catalog, plat):
    return ", ".join(
        f"{b.get('version')} ({b.get('tier', 'free')})"
        for b in catalog.get("builds", [])
        if plat in (b.get("platforms") or {})
    ) or "none"


def is_pro_revision_selector(selector):
    """True when the selector pins a specific PRO REBUILD, e.g. "r7" or "150.0.7871.114-r7".

    Revisions are the same Chromium version rebuilt, so they never appear in the public version
    catalog — resolve_version would reject them. They are PRO-only (the free build has no
    revisions). The download route (which knows PRO_CATALOG_JSON) does the real resolution; the
    SDK just recognises the shape and routes straight to the licensed PRO download."""
    return bool(re.search(r"(?:^|-)r\d+$", str(selector or "").strip(), re.IGNORECASE))


def _with_pinned_open_build(builds, free_plat):
    """``builds`` plus this SDK's pinned open build, when the catalog lists only the PRO build of that major.

    For keyless callers only: without it version="158" says "PRO build" although the default launch runs the
    open 158. With a licence key the catalog is used as it is, so version="158" stays the PRO build."""
    pin = PLATFORMS[{"windows": "win32", "macos": "darwin"}.get(free_plat, free_plat)]
    major = int(pin["version"].split(".")[0])
    same = [b for b in builds if b.get("major") == major]
    if not same or any(b.get("tier", "free") == "free" for b in same):
        return builds
    return builds + [{"major": major, "version": pin["version"], "tier": "free", "tag": pin["tag"],
                      "platforms": {free_plat: pin}}]


def resolve_version(selector, has_license=False, quiet=False, catalog=None):
    """Resolve a version selector against the public catalog, VALIDATING that it exists (and is
    reachable) BEFORE any download, so a bad request fails fast with a helpful message instead of
    getting stuck.

    ``selector`` may be a bare major ("150"), an exact version ("150.0.7871.115"), or "latest".
    Returns ``("free", rel_dict)`` (download via ``_fetch_and_verify``) or ``("pro", version_str)``
    (download via ``pro_ensure_binary(version=...)``). Raises ``ValueError`` when the version does
    not exist for this OS, or when it is a PRO build and ``has_license`` is False.
    """
    plat = _plat_key()
    if plat is None:
        raise RuntimeError("Clearcote ships Windows x64, Linux x64/arm64 and macOS arm64 only.")
    # The free builds are looked up under the open key ("linux-arm64" on a Linux arm64 host), the PRO
    # builds under the PRO key, which has no arm64 variant.
    free_plat = open_platform_key()

    def key(b):
        return plat if b.get("tier", "free") == "pro" else free_plat

    catalog = catalog or _fetch_catalog(quiet)  # a given catalog (the bundled one): no network
    builds = [b for b in catalog.get("builds", []) if key(b) in (b.get("platforms") or {})]
    if not has_license:
        builds = _with_pinned_open_build(builds, free_plat)
    sel = str(selector or "").strip()

    if sel.lower() in ("latest", "newest"):
        # newest build the caller can actually use (free always; pro only when licensed)
        cands = [b for b in builds if b.get("tier", "free") == "free" or has_license]
    elif re.fullmatch(r"\d+", sel):  # bare major -> newest of that major
        cands = [b for b in builds if str(b.get("major")) == sel]
    else:  # exact version
        cands = [b for b in builds if b.get("version") == sel]

    if not cands:
        raise ValueError(
            f"No Clearcote build matches version {selector!r} for {free_plat}. "
            f"Available: {_catalog_available(catalog, free_plat)}."
        )
    pick = max(cands, key=lambda b: _ver_key(b.get("version", "0")))
    tier = pick.get("tier", "free")

    if tier == "pro" and not has_license:
        free = [b["version"] for b in builds if b.get("tier", "free") == "free"]
        raise ValueError(
            f"Clearcote {pick['version']} is a PRO build and isn't public yet — set a license key "
            f"(CLEARCOTE_LICENSE_KEY, or pass license_key=...) to use it.\n"
            f"  Free versions you can use without a key: {', '.join(free) or 'none'}."
        )
    if tier == "pro":
        return ("pro", pick["version"])

    p = pick["platforms"][free_plat]
    if not p.get("url") or not p.get("sha256"):
        raise ValueError(
            f"Clearcote {pick['version']} is marked free but the catalog has no download for {free_plat}."
        )
    rel = {
        # a platform entry names its own release when it ships from another tag than the build
        "tag": p.get("tag") or pick.get("tag") or f"v-{pick['version']}",
        "version": pick["version"],
        "asset": p["asset"],
        "url": p["url"],
        "sha256": p["sha256"],
        "exe_sha256": p.get("exe_sha256"),
        "size": p.get("size"),
        "archive": p.get("archive"),
        "binary": p.get("binary", "chrome"),
        "unpinned": False,  # catalog sha256 is the trust anchor -> sha256-only verify, like a pin
    }
    return ("free", rel)


def resolved_engine_version(selector, has_license=False, quiet=True):
    """Best-effort: the browser build this launch will actually run, as a version string, for
    lease TELEMETRY only. Never raises (a launch must never fail over telemetry).

    An exact "X.Y.Z.W" selector is returned as-is (no network). A bare major / "latest" / None is
    resolved against the public catalog — None maps to the newest build the caller can use, which
    is the same default the binary path picks (newest free, or newest pro when licensed). Any
    failure (catalog unreachable, unknown selector) falls back to the pinned ``RELEASE`` version."""
    try:
        sel = str(selector or "").strip()
        if re.fullmatch(r"\d+(?:\.\d+){3}", sel):  # exact build -> no catalog round-trip
            return sel
        if is_pro_revision_selector(sel):
            # "150.0.7871.114-r7" -> the version; bare "r7" -> the pinned baseline version.
            m = re.match(r"^(\d+(?:\.\d+){3})-r\d+$", sel, re.IGNORECASE)
            return m.group(1) if m else str(RELEASE["version"])
        kind, payload = resolve_version(sel or "latest", has_license=has_license, quiet=quiet)
        return payload if kind == "pro" else payload.get("version")
    except Exception:  # noqa: BLE001
        return str(RELEASE["version"])


def ensure_binary(cache_dir=None, quiet=False, auto_update=None):
    """Ensure the Clearcote binary is present and verified; return the chrome.exe path.

    Cached per release tag, so later calls are instant. Set ``auto_update=True`` (or the env var
    ``CLEARCOTE_AUTO_UPDATE=1``) to resolve and download the latest GitHub release instead of the
    version pinned into this SDK.
    """
    cache_root = cache_dir or _cache_root()

    if platform_release() is None:
        # Fail before downloading a build that cannot run here (this used to fetch the ~245 MB
        # Windows zip on a Mac, then refuse it).
        hint = ("The macOS builds are Apple Silicon only: on an Intel Mac use the Docker image "
                "(docker=True). " if sys.platform == "darwin" else "")
        raise RuntimeError(
            f"The free Clearcote build ships Windows x64, Linux x64/arm64 and macOS arm64 binaries — there is "
            f"none for this {sys.platform!r} machine. {hint}Or pass executable_path=... to a "
            f"compatible binary.")

    rel = None
    if _auto_update_requested(auto_update):
        latest = _resolve_latest(quiet)
        if latest and latest["tag"] == RELEASE["tag"]:
            rel = dict(RELEASE, unpinned=False)  # newest IS pinned — use the audited baked-in hashes
        else:
            rel = latest or dict(RELEASE, unpinned=False)
    else:
        rel = dict(RELEASE, unpinned=False)

    base = os.path.join(cache_root, rel["tag"])
    cached = _cached(base, rel.get("binary", "chrome.exe"), quiet, repair=False,
                     integrity=_launch_integrity(rel))
    if cached:
        return cached
    return _fetch_and_verify(rel, base, quiet)


RELEASE_CHANNELS = ("stable", "preview")


def resolve_release_channel(explicit=None, env=None):
    """Resolve the PRO release channel: explicit option > CLEARCOTE_RELEASE_CHANNEL > "stable".

    Unknown values raise ValueError, so a typo never silently selects a different build."""
    env = os.environ if env is None else env
    source = explicit if explicit is not None else env.get("CLEARCOTE_RELEASE_CHANNEL")
    raw = str(source or "").strip().lower()
    if not raw or raw == "stable":
        return "stable"
    if raw == "preview":
        return "preview"
    raise ValueError(f"Unknown release channel '{source}'. Use \"stable\" or \"preview\".")


def pro_download_url(base_url, plat, version=None, channel="stable"):
    """The PRO download URL for a platform, version selector and channel."""
    import urllib.parse

    url = f"{str(base_url).rstrip('/')}/api/v1/download/pro?platform={plat}"
    if version:  # request a specific PRO major/version; server returns the newest match
        url += f"&version={urllib.parse.quote(str(version), safe='')}"
    # An exact pin overrides the channel on the server; sending it anyway lets the server report
    # which channel resolved. Omitted for stable so older servers see an unchanged request.
    if channel == "preview":
        url += "&channel=preview"
    return url


def list_cached_builds(cache_dir=None):
    """Verified browser builds already in the cache, newest first (by directory mtime).

    Returns ``[{"tag": ..., "path": ...}]``. Never downloads and never deletes: unlike the resolve
    path, a damaged entry is simply left out of the list."""
    root = cache_dir or _cache_root()
    if not os.path.isdir(root):
        return []
    binary = {"win32": "chrome.exe", "darwin": "Chromium"}.get(sys.platform, "chrome")
    out = []
    for name in os.listdir(root):
        base = os.path.join(root, name)
        if not os.path.isdir(base) or not os.path.exists(os.path.join(base, ".verified")):
            continue
        browser_dir = os.path.join(base, "browser")
        exe = _find(browser_dir, binary) if os.path.isdir(browser_dir) else None
        if not exe:
            continue
        out.append((os.path.getmtime(base), name, exe))
    out.sort(key=lambda t: t[0], reverse=True)
    return [{"tag": name, "path": exe} for _m, name, exe in out]


# How long (seconds) a PRO download answer is reused, by this process and others on the machine, for the
# build it names while that build is installed and passes its check: one request less per launch.
_PRO_META_TTL = 600
# Each process adds its own 0-300 s (as the catalog does), so processes started together do not all ask again
# at the same moment.
_PRO_META_TTL_SPREAD = 300
# When the site can't give an answer (its host's challenge page, a 5xx, a 429, no connection), an answer this
# old is still used for the build it names while that build is installed and passes its check. A licence
# verdict (the route's own JSON 401/403/...) is never overridden: the lease checkout at launch enforces it too.
_PRO_META_STALE_MAX = 7 * 86400
_pro_meta_memo = {}  # cache key -> {"at": epoch seconds, "meta": the parsed answer}
_pro_meta_spread = None


def _pro_meta_ttl():
    global _pro_meta_spread
    if _pro_meta_spread is None:
        import random

        _pro_meta_spread = random.uniform(0, _PRO_META_TTL_SPREAD)  # noqa: S311 (timing spread, not a secret)
    return _PRO_META_TTL + _pro_meta_spread


class _ProSiteBusy(RuntimeError):
    """The PRO answer could not be had for a reason that is not a licence verdict."""


def _is_licence_verdict(status, headers, body):
    """The route's own refusal (JSON) for a client error, not the host's challenge page or a server error."""
    if status in (408, 425, 429) or status >= 500:
        return False
    if headers is not None and headers.get("x-vercel-mitigated"):
        return False
    try:
        return isinstance(json.loads(body), dict)
    except ValueError:
        return False


def _pro_meta_key(license_key, url):
    """Keeps licences, platforms, version pins and channels apart: the key and the full request URL."""
    return hashlib.sha256(f"{license_key}\n{url}".encode("utf-8")).hexdigest()[:16]


def _pro_meta_path(cache_key):
    return os.path.join(str(pathlib.Path.home()), ".clearcote", f"pro-meta-{cache_key}.json")


def _fresh_pro_meta(entry, max_age=None):
    """The answer in a ``{at, meta}`` entry younger than ``max_age`` (default: this process's TTL), else None
    (an unreadable entry too)."""
    try:
        age = time.time() - float(entry["at"])
        meta = entry["meta"]
    except (TypeError, KeyError, ValueError):
        return None
    limit = _pro_meta_ttl() if max_age is None else max_age
    return meta if isinstance(meta, dict) and 0 <= age < limit else None


def _kept_pro_meta(cache_key, max_age=None):
    """The PRO download answer an earlier call kept for this key + request (this process first, then the
    file another process may have written), or None."""
    meta = _fresh_pro_meta(_pro_meta_memo.get(cache_key), max_age)
    if meta is not None:
        return meta
    try:
        with open(_pro_meta_path(cache_key), encoding="utf-8") as f:
            return _fresh_pro_meta(json.load(f), max_age)
    except (OSError, ValueError):
        return None  # missing or corrupt: a miss


def _replace_json(path, entry):
    """Write ``entry`` to ``path`` whole, then rename it into place: another process reading it mid-write
    sees the old content or the new, never a truncated file. Raises OSError."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entry, f)
        for _ in range(10):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: a reader has the file open for a moment
                time.sleep(0.02)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _keep_pro_meta(cache_key, meta):
    entry = {"at": time.time(), "meta": meta}
    _pro_meta_memo[cache_key] = entry
    try:
        # A truncated file would read as a miss and spend a download call.
        _replace_json(_pro_meta_path(cache_key), entry)
    except OSError:
        pass  # this process still has it


# ── PRO download backoff + fall-back to an installed build ──────────────────────────────────────────
# A new release used to break every launch that could not download it: the SDK asked for "latest", found
# it missing from the cache, and raised on any failed download -- a 429 from the per-licence download
# budget included -- while an older build sat verified on disk. A caller that relaunches on failure then
# hit the route in a tight loop (CR 2026-10-24: one licence, 4,048 attempts in a day).
# Now a failed download of a newer build launches the newest installed build of the same Chromium major
# (unless the caller pinned an exact revision), and the failure is remembered in
# <cache>/.download-backoff-<tag>.json until the server's Retry-After (429) or for 5 minutes (anything
# else), so the launches in between skip the attempt. Without an installed build to fall back on, a 429
# backoff fails the launch at once with the time it ends instead of asking again.
# ``until`` is epoch MILLISECONDS, as the Node SDK writes it: all three SDKs share the file.
_DOWNLOAD_BACKOFF_SEC = 300
_DOWNLOAD_BACKOFF_MAX_SEC = 86_400

# The site's own advice on a 429, kept short here; the route's error text has the full sentence.
_PRO_CACHE_HINT = ("Keep the downloaded build: point CLEARCOTE_CACHE at a directory that survives restarts, "
                   "so each machine downloads a new build once instead of on every start.")


def _now_ms():
    return int(time.time() * 1000)


def _iso_ms(ms):
    """Epoch milliseconds as the Node SDK prints them: 2026-10-24T10:00:00.000Z."""
    at = datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _backoff_path(cache_root, tag):
    return os.path.join(cache_root, f".download-backoff-{re.sub(r'[^A-Za-z0-9_.-]', '_', tag)}.json")


def _read_download_backoff(cache_root, tag, now_ms=None):
    """The pending backoff for a tag as ``{until, status, reason}``; None when none, expired, or unreadable."""
    now_ms = _now_ms() if now_ms is None else now_ms
    try:
        with open(_backoff_path(cache_root, tag), encoding="utf-8") as f:
            d = json.load(f)
        until = d["until"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if isinstance(until, bool) or not isinstance(until, (int, float)) or until <= now_ms:
        return None
    # A deadline further out than the cap is no proof of anything (a clock jumped, a hand-edited file).
    if until - now_ms > _DOWNLOAD_BACKOFF_MAX_SEC * 1000:
        return None
    status = d.get("status")
    return {"until": until, "status": status if isinstance(status, int) and not isinstance(status, bool) else None,
            "reason": str(d.get("reason") or "")}


def _write_download_backoff(cache_root, tag, seconds, status, reason):
    """Best-effort, like the metadata cache: a backoff file is never a reason to fail a launch."""
    entry = {"until": _now_ms() + int(min(max(seconds, 1), _DOWNLOAD_BACKOFF_MAX_SEC) * 1000),
             "status": status, "reason": reason}
    try:
        _replace_json(_backoff_path(cache_root, tag), entry)
    except OSError:
        pass


def _clear_download_backoff(cache_root, tag):
    try:
        os.remove(_backoff_path(cache_root, tag))
    except OSError:
        pass


def _parse_pro_tag(tag):
    """"pro-155.0.8059.39-r48" -> ("155.0.8059.39", 48); None for anything else."""
    m = re.fullmatch(r"pro-(\d+(?:\.\d+){3})-r(\d+)", str(tag or ""))
    return (m.group(1), int(m.group(2))) if m else None


def _pro_fallback_build(cache_root, rel, selector, quiet=False):
    """The newest installed, intact PRO build that may stand in for ``rel``: same Chromium major (same exact
    version when the caller asked for one), never ``rel`` itself, highest revision first. Returns
    ``{"tag", "path"}`` or None."""
    parsed = _parse_pro_tag(rel["tag"])
    want = (parsed[0] if parsed else "") or str(rel.get("version") or "")
    major = want.split(".")[0]
    exact = bool(re.fullmatch(r"\d+(?:\.\d+){3}", str(selector or "").strip()))
    if not major or not os.path.isdir(cache_root):
        return None
    candidates = []
    for name in os.listdir(cache_root):
        if name == rel["tag"] or not os.path.isdir(os.path.join(cache_root, name)):
            continue
        t = _parse_pro_tag(name)
        if not t or t[0].split(".")[0] != major or (exact and t[0] != want):
            continue
        candidates.append((t[1], name))
    for _rev, name in sorted(candidates, reverse=True):
        # No repair: this process is not installing that build, so it never touches its tree.
        exe = _cached(os.path.join(cache_root, name), rel.get("binary") or "chrome.exe", quiet, repair=False)
        if exe:
            return {"tag": name, "path": exe}
    return None


def _pro_release(meta, plat):
    """The release record for a PRO download answer; raises when the answer names no usable build."""
    if (not meta.get("url") or not meta.get("sha256") or not meta.get("exe_sha256")
            or (plat == "windows" and not meta.get("chrome_dll_sha256"))):
        raise RuntimeError(
            f"Clearcote PRO build is not currently available for {plat} "
            "(the server returned no download).")
    return {
        "tag": meta.get("tag") or f"pro-{meta.get('version', '')}",
        "version": meta.get("version", ""),
        "url": meta["url"],
        "sha256": meta["sha256"],
        "exe_sha256": meta.get("exe_sha256"),
        "chrome_dll_sha256": meta.get("chrome_dll_sha256"),
        "asset": meta["asset"],
        "archive": meta.get("archive"),
        "binary": meta.get("binary") or {"windows": "chrome.exe", "macos": "Chromium"}.get(plat, "chrome"),
        "size": meta.get("size"),
        "unpinned": False,  # pinned -> sha256-only verify (no GPG), like the free pin
    }


def _pro_pins(selector):
    """``(want_revision, want_version)`` for a PRO version selector: the revision ("r68") and the exact
    version ("158.0.8127.36") it pins, each None when the selector does not pin one. "158", "latest" and
    None pin neither; "r68" the revision; "158.0.8127.36-r68" (also with a "pro-" prefix) both."""
    sel = str(selector or "").strip()
    rev = re.search(r"(?:^|-)(r\d+)$", sel, re.IGNORECASE)
    rest = re.sub(r"^pro-", "", sel[:rev.start()] if rev else sel, flags=re.IGNORECASE)
    return (rev.group(1).lower() if rev else None,
            rest if re.fullmatch(r"\d+(?:\.\d+){3}", rest) else None)


def _log_resolved_channel(meta, channel, plat, quiet):
    resolved = meta.get("resolved_channel")
    if channel == "preview" and resolved and resolved != "preview":
        _log(quiet, f"release channel: preview requested, no newer preview for {plat} -> "
                    f"{resolved} {meta.get('tag') or ''}".strip())


def pro_ensure_binary(license_key, api_base=None, cache_dir=None, quiet=False, version=None,
                      release_channel=None, pinned=None):
    """Download + verify the PRO (license-gated) browser and return its chrome path.

    The PRO build is not on a public releases page: the SDK asks the site for it via
    ``GET /api/v1/download/pro`` with the license key, gets back an unguessable blob
    URL + sha256, then reuses the SAME verify+extract path as the free binary
    (``_fetch_and_verify``, sha256-only — no GPG). Cached per PRO tag. Raises on any
    failure — a licensed caller must get the PRO build, never a silent free fall-back.
    One exception: when the download of a build that is not installed fails, the newest installed
    PRO build of the same Chromium major is launched instead (with a warning on stderr), unless
    ``version`` pins an exact revision; the failure pauses that download for a while (see
    _read_download_backoff).

    Every answer must carry a release manifest signed by a key pinned in release.py
    (``verify_pro_manifest``, docs/PRO-RELEASE-MANIFEST.md). A fresh answer is checked before anything is
    downloaded, and a failure raises ProManifestError. A kept answer is checked every time before it is
    used to launch an installed build: its file is writable by the user, so one that fails counts as no
    answer, and the site is asked. A revision or exact version the caller pinned must be the one signed
    (see _pro_pins). ``pinned`` is the selector the caller wrote, for when ``version`` is what the catalog
    made of it: the route is asked for ``version``, the manifest is held to ``pinned`` (default: ``version``).

    The answer is kept for _PRO_META_TTL seconds (in this process and in
    ``~/.clearcote/pro-meta-<hash>.json``) and reused only while the build it names is installed and
    passes the same check as below, protected-code hashes included. A download always asks again.

    ``release_channel="preview"`` (or CLEARCOTE_RELEASE_CHANNEL=preview) gets the newest build for
    this platform, preview or stable. An exact version pin overrides the channel.
    """
    from ._license import _lease_bases

    # Asked on the licence lease server first and on the site when that gives no answer of its own (no
    # connection, a gateway status, a challenge page): the site's host answered some VPS addresses with a
    # challenge page, which stopped the launch on a machine with no build installed yet. A base set
    # explicitly (``api_base``, CLEARCOTE_LICENSE_API, CLEARCOTE_LEASE_API) is asked alone, as for the leases.
    primary, fallback = _lease_bases(api_base)
    # The site's URL keys the kept answer, whichever host gave it: answers kept by earlier SDKs still count.
    base_url = (fallback or primary).rstrip("/")
    where = f"{primary} and {fallback}" if fallback else primary
    plat = pro_platform_key()  # raises on an Intel Mac: the macOS build is Apple Silicon only
    if plat is None:
        raise RuntimeError("Clearcote PRO ships Windows x64, Linux x64 and macOS arm64 only.")

    channel = resolve_release_channel(release_channel)
    url = pro_download_url(base_url, plat, version, channel)
    root = cache_dir or _cache_root()
    meta_key = _pro_meta_key(license_key, url)
    want_revision, want_version = _pro_pins(version if pinned is None else pinned)

    def signed(m):
        """``m`` once its signed release manifest checked out for this request; raises ProManifestError."""
        verify_pro_manifest(m, plat, want_revision, want_version)
        return m

    def installed(m):
        """The chrome path of the build ``m`` names when it is installed and passes its check, else None.
        Raises ProManifestError when ``m`` names a build and its signed manifest does not check out."""
        try:
            r = _pro_release(m, plat)
        except (RuntimeError, KeyError, TypeError):
            return None
        if not r:
            return None
        signed(m)  # the hashes the launch check below uses must be the signed ones
        return _cached(os.path.join(root, r["tag"]), r["binary"], quiet, repair=False,
                       integrity=_launch_integrity(r))

    # Taken before the first look: an answer a peer keeps after this moment counts as fresh for this call.
    asked_at = time.time()
    meta = _kept_pro_meta(meta_key)
    if meta is not None:
        # Never used to download (its signed URL may have expired): only for a build already installed.
        try:
            cached = installed(meta)
        except ProManifestError:
            cached = None  # a kept answer that fails its manifest check is no answer: the site is asked
        if cached:
            _log_resolved_channel(meta, channel, plat, quiet)
            return cached

    # Named with the SDK version (clearcote-sdk-python/<v>): since 156-r51 a build can need a minimum
    # client (the persona token), and the route holds back a client that names no version.
    from ._license import _user_agent

    def ask_at(b):
        """The answer of the host at ``b``; raises _ProSiteBusy when that host gave none of its own."""
        req = urllib.request.Request(pro_download_url(b, plat, version, channel),
                                     headers={"Authorization": f"Bearer {license_key}", "User-Agent": _user_agent()})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
                got = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if _is_licence_verdict(e.code, e.headers, body):
                raise RuntimeError(
                    f"Clearcote PRO download not authorized (HTTP {e.code}): {body[:200]}\n"
                    "Check your license key and that your plan is active.") from None
            what = "a challenge page from the site's host" if e.headers.get("x-vercel-mitigated") else body[:120]
            raise _ProSiteBusy(f"HTTP {e.code}: {what}") from None
        except (OSError, ValueError) as e:  # URLError, a timeout, a reset, an answer that is not JSON
            raise _ProSiteBusy(str(e) or type(e).__name__) from None
        if not isinstance(got, dict):
            raise _ProSiteBusy("the answer is not a JSON object")
        return got

    def ask():
        if fallback:
            from ._license import _with_fallback

            # Anything but a JSON answer from the lease server (also its licence verdict) is asked of the site
            # once more: the site's answer is the one that counts.
            got = _with_fallback(primary, fallback, "pro-meta", ask_at, lambda _got: False)
        else:
            got = ask_at(primary)
        try:
            _pro_release(got, plat)
        except (RuntimeError, KeyError, TypeError):
            return got  # "nothing published" is not kept: asked again next time (and raised below)
        # Checked before it is kept and before any archive byte is asked for. A failure is raised as it
        # is: no fall-back to an unsigned answer, and nothing is kept.
        _keep_pro_meta(meta_key, signed(got))
        return got

    def peer_answer():
        """An answer a peer kept while this call waited, when its manifest checks out too (it is read from
        the same user-writable file); else None, and this call asks for itself."""
        m = _kept_pro_meta(meta_key, time.time() - asked_at)
        try:
            return m if m is None else signed(m)
        except ProManifestError:
            return None

    try:
        # Only an answer a peer got while this call waited counts: a download always follows a fresh answer.
        meta = _single_flight(f"pro-meta-{meta_key}", peer_answer, ask,
                              transient=lambda exc: isinstance(exc, _ProSiteBusy))
    except (_ProSiteBusy, _PeerFailed) as e:
        why = "another launch on this machine just failed to reach it" if isinstance(e, _PeerFailed) else str(e)
        stale = _kept_pro_meta(meta_key, _PRO_META_STALE_MAX)
        # A stale answer whose manifest fails is never launched from: its ProManifestError is the error.
        cached = installed(stale) if stale is not None else None
        if cached:
            if not isinstance(e, _PeerFailed):  # said once per failure, by the launch that asked
                sys.stderr.write(f"[clearcote] the PRO build lookup at {where} failed ({why}); launching the "
                                 "installed build the last answer named.\n")
                sys.stderr.flush()
            return cached
        raise RuntimeError(
            f"Clearcote PRO: the build lookup at {where} failed ({why}) and no earlier answer names an "
            "installed build. Try again in a few minutes; if it keeps failing, contact support.") from None

    _log_resolved_channel(meta, channel, plat, quiet)
    if meta.get("notice"):
        # The route served an older build than the current one because this SDK is too old for it.
        _log(quiet, str(meta["notice"]))
    rel = _pro_release(meta, plat)
    signed(meta)  # checked on both ways here already (ask, peer_answer); nothing below runs without it
    dst = os.path.join(root, rel["tag"])
    cached = _cached(dst, rel["binary"], quiet, repair=False, integrity=_launch_integrity(rel))
    if cached:
        return cached

    # An exact revision ("r48", "pro-…-r48") is a pin: the caller gets that build or an error, never another.
    may_fall_back = not is_pro_revision_selector(version)

    def fallback():
        return _pro_fallback_build(root, rel, version, quiet) if may_fall_back else None

    def stand_in(fb, why, until):
        # Always said, even when quiet: the caller asked for one build and is getting another.
        sys.stderr.write(f"[clearcote] {rel['tag']} is not installed and {why}; launching the installed "
                         f"{fb['tag']} instead (the download is tried again after {_iso_ms(until)}).\n")
        sys.stderr.flush()
        return fb["path"]

    pending = _read_download_backoff(root, rel["tag"])
    if pending:
        fb = fallback()
        if fb:
            return stand_in(fb, f"its download is paused ({pending['reason']})", pending["until"])
        if pending["status"] == 429:
            raise RuntimeError(
                f"Clearcote PRO {rel['tag']} is not installed and its download is paused until "
                f"{_iso_ms(pending['until'])} ({pending['reason']}). {_PRO_CACHE_HINT}")
    try:
        exe = _fetch_and_verify(rel, dst, quiet)
    except Exception as e:
        fb = fallback()
        status = e.status if isinstance(e, DownloadHttpError) else None
        reason = f"HTTP {status}" if status is not None else (str(e) or type(e).__name__).split("\n")[0][:120]
        if status == 429:
            retry = e.retry_after_sec
            _write_download_backoff(root, rel["tag"], 60 if retry is None else retry, 429,
                                    "download limit reached (HTTP 429)")
        elif fb:
            _write_download_backoff(root, rel["tag"], _DOWNLOAD_BACKOFF_SEC, status, f"download failed: {reason}")
        pause = _read_download_backoff(root, rel["tag"])
        if fb:
            until = pause["until"] if pause else _now_ms() + _DOWNLOAD_BACKOFF_SEC * 1000
            return stand_in(fb, f"its download failed ({reason})", until)
        if status == 429:
            raise DownloadHttpError(f"{e}\n{_PRO_CACHE_HINT}", 429, e.retry_after_sec) from e
        raise
    _clear_download_backoff(root, rel["tag"])
    return exe
