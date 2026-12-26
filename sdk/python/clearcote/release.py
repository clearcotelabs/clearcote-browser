"""Pinned Clearcote releases the SDK downloads and verifies — one pin per platform.

Bumping to a new browser build = updating the platform entry here (and the version in
pyproject.toml). The sha256 is the single trust anchor for the auto-download: if you trust this
package, the hash check guarantees you run exactly the published, signed binary. Published
checksums + GPG signatures live on each release page.
"""

import sys

# Per-platform pin. Each entry is a complete, self-contained pinned release for that OS: the exact
# signed asset + its SHA-256 (the trust anchor) + the inner-binary hash (defence in depth) + how to
# unpack it. Windows and Linux ship from their own release tags.
_WINDOWS = {
    "tag": "v0.1.0-pre.27",
    "version": "158.0.8127.107",
    "asset": "clearcote-158.0.8127.107-windows-x64.zip",
    "url": (
        "https://github.com/clearcotelabs/clearcote-browser/releases/download/"
        "v0.1.0-pre.27/clearcote-158.0.8127.107-windows-x64.zip"
    ),
    # SHA-256 of the archive — verified after download; a mismatch is a hard failure.
    "sha256": "29f76d1b510ab728084f69bff1e0679b3e5ca57a86c4c245c3fc34d7f10d206e",
    # SHA-256 of the inner browser binary — verified after extraction (defence in depth).
    "exe_sha256": "71f3b59840c7bcd7a200d353c7cb2becc78a23842b708d765c7b0aab44fb2e5b",
    "size": 218540814,
    "os": "win32",
    "archive": "zip",
    "binary": "chrome.exe",
    "asset_glob": "windows-x64",
}
_LINUX = {
    "tag": "v0.1.0-pre.27",
    "version": "158.0.8127.107",
    "asset": "clearcote-158.0.8127.107-linux-x64.tar.xz",
    "url": (
        "https://github.com/clearcotelabs/clearcote-browser/releases/download/"
        "v0.1.0-pre.27/clearcote-158.0.8127.107-linux-x64.tar.xz"
    ),
    "sha256": "bc9422798295d663460ad16b51fa8174f4515ef0ac495f12dc2b7e8df378f8f6",
    "exe_sha256": "08acfdef9be586c648fad6b031e8422e2bf675fda6137ec7fd861cc38ea49531",
    "size": 133314664,
    "os": "linux",
    "archive": "tar.xz",
    "binary": "chrome",
    "asset_glob": "linux-x64",
}

# Linux arm64 (aarch64) pins its own tag: the open 151 arm64 build was published in v0.1.0-pre.26, next to
# the same (byte-identical) Windows and Linux x64 files as pre.25. There is no open 158 arm64 build, so this
# host stays on 151 while Windows and Linux x64 run 158. A cache shared by an x64 and an arm64 host (a Docker
# volume, say) keeps the two builds in different <cache>/<tag> folders. The tarball has the x64
# layout (chrome, chrome-sandbox, ...). Its inner binary is also called chrome, so the release's
# SHA256SUMS.txt lists it as "linux-arm64-chrome" (sums_binary): a bare second "chrome" line would be
# ambiguous, and older SDKs match that line by file name, so the label holds no "/" either.
_LINUX_ARM64 = {
    "tag": "v0.1.0-pre.26",
    "version": "151.0.7922.108",
    "asset": "clearcote-151.0.7922.108-linux-arm64.tar.xz",
    "url": (
        "https://github.com/clearcotelabs/clearcote-browser/releases/download/"
        "v0.1.0-pre.26/clearcote-151.0.7922.108-linux-arm64.tar.xz"
    ),
    "sha256": "61a230e24de91128b96587790d6b974a8dfab95b2c8ff3be33023824d844b61d",
    "exe_sha256": "d74add7b5cc397ff65fbb83eee3163e5ac127541faacd8fa5fdcc8f6d0c7e906",
    "size": 117093060,
    "os": "linux",
    "archive": "tar.xz",
    "binary": "chrome",
    "sums_binary": "linux-arm64-chrome",
    "asset_glob": "linux-arm64",
}

# macOS (Apple Silicon) pins its own tag: the open 158 release (pre.27) has no macOS asset, so a Mac
# without a licence key runs the 150 macOS build from v0.1.0-pre.24, behind Windows and Linux.
# It is a Chromium.app bundle, unsigned and not notarized (download.py unpacks it with ditto
# and clears the quarantine flag). exe_sha256 is the bundle's launcher, Contents/MacOS/Chromium; the
# release's SHA256SUMS.txt lists the framework ("Chromium Framework") instead.
_MACOS = {
    "tag": "v0.1.0-pre.24",
    "version": "150.0.7871.114",
    "asset": "clearcote-150.0.7871.114-macos-arm64.zip",
    "url": (
        "https://github.com/clearcotelabs/clearcote-browser/releases/download/"
        "v0.1.0-pre.24/clearcote-150.0.7871.114-macos-arm64.zip"
    ),
    "sha256": "04493686efd16015c383cba7b1e8625e2297c1861944e050d9a2435cd26bb75c",
    "exe_sha256": "71d58dcef6b0a7706954a27c8b82dbdbeb76610beef56ff971c2585328b5b751",
    "size": 228975134,
    "os": "darwin",
    "archive": "zip",
    "binary": "Chromium",
    "asset_glob": "macos-arm64",
}

# Platform key -> pinned release: sys.platform, plus "linux-arm64" for a Linux arm64 (aarch64) host.
# Add an entry to support another OS.
PLATFORMS = {"win32": _WINDOWS, "linux": _LINUX, "linux-arm64": _LINUX_ARM64, "darwin": _MACOS}

# CPU architectures that get the Linux arm64 open build ("aarch64" from platform.machine(), "arm64" on some
# systems). Any other Linux CPU keeps the x64 pin.
LINUX_ARM64_ARCHES = ("aarch64", "arm64")


def linux_arm64_host(plat=None, machine=None):
    """True on a Linux arm64 (aarch64) host, which runs the open linux-arm64 build."""
    plat = plat or sys.platform
    return (plat.startswith("linux")
            and (machine if machine is not None else host_machine()) in LINUX_ARM64_ARCHES)


def platform_release(plat=None, machine=None):
    """The pinned release for the given platform (default: this OS), or None if unsupported.

    The macOS pin is arm64 only, so an Intel Mac (or a Python under Rosetta) gets None, like an
    unsupported OS, and keeps the Docker image. Linux picks the arm64 pin on an aarch64 host and the
    x64 pin otherwise."""
    plat = plat or sys.platform
    if plat == "darwin" and not native_macos_supported(plat, machine):
        return None
    if plat == "linux" and linux_arm64_host(plat, machine):
        return _LINUX_ARM64
    return PLATFORMS.get(plat)


def open_platform_key(plat=None, machine=None):
    """The catalog platform key for the OPEN (free) builds on this host: like pro_platform_key, except
    "linux-arm64" on a Linux arm64 host (the PRO builds have no arm64 key; they keep "linux")."""
    key = pro_platform_key(plat, machine)
    if key == "linux" and linux_arm64_host(plat, machine):
        return "linux-arm64"
    return key


# sys.platform -> the PRO catalog / /download/pro `platform` key. The PRO build is resolved by the site
# at run time, so there is nothing to pin for it. macOS is Apple Silicon only, for PRO and the open pin.
PRO_PLATFORMS = {"win32": "windows", "linux": "linux", "darwin": "macos"}

# CPU architectures the native macOS builds (PRO and the open pin) run on. They are arm64 only; an
# Intel Mac (or a Python running under Rosetta, which reports x86_64) uses the Docker image instead.
MACOS_ARCHES = ("arm64", "aarch64")


def host_machine():
    """This machine's CPU architecture, lower-cased (``platform.machine()``)."""
    import platform

    return (platform.machine() or "").strip().lower()


def pro_platform_key(plat=None, machine=None):
    """The PRO download platform key for an OS ("windows" / "linux" / "macos"), or None if there is
    no PRO build for it. A macOS host that is not Apple Silicon raises: the build exists, just not for
    this CPU, and "unsupported OS" would send the caller looking in the wrong place."""
    plat = plat or sys.platform
    key = next((v for k, v in PRO_PLATFORMS.items() if plat.startswith(k)), None)
    if key == "macos" and (machine if machine is not None else host_machine()) not in MACOS_ARCHES:
        raise RuntimeError(
            "The native macOS Clearcote PRO build is for Apple Silicon (arm64) only; this Mac reports "
            f"{(machine if machine is not None else host_machine()) or 'an unknown CPU'}. Use the Docker "
            "image instead (launch(docker=True)), or run on an Apple Silicon Mac.")
    return key


def native_macos_supported(plat=None, machine=None):
    """True on an Apple Silicon Mac, where the native macOS builds (PRO and the open pin) run."""
    plat = plat or sys.platform
    return plat == "darwin" and (machine if machine is not None else host_machine()) in MACOS_ARCHES


# The pin for the CURRENT platform. Falls back to the Windows entry on an unsupported OS so the
# existing error messaging still has a version to quote. Most code uses this; the download/guard
# paths branch on platform_release() to reject unsupported OSes.
RELEASE = platform_release() or _WINDOWS

# GitHub repo (owner/name) releases come from — used by the opt-in auto-update resolver.
REPO = "clearcotelabs/clearcote-browser"

# Clearcote's release-signing key fingerprint, pinned out-of-band. This NEVER changes between
# releases, so it is the durable trust anchor for auto_update: when a `gpg` binary is available,
# an auto-resolved (un-pinned) release's SHA256SUMS.txt.asc is verified against THIS fingerprint
# before the binary is trusted. (Pinned mode trusts the baked-in sha256 instead.)
SIGNING_KEY_FPR = "CA96F185F96A693AEDB3AC1FCB00D851B7A86B0F"

# Release keys for the signed Pro release manifest (docs/PRO-RELEASE-MANIFEST.md): key id -> the raw 32-byte
# Ed25519 public key, as hex. A Pro build is used only when its manifest verifies under one of these.
# More than one key may be listed, so a new key can ship before it signs anything. Nothing else adds a key or
# skips the check: no environment variable, no option, no file.
PRO_RELEASE_KEYS = {
    "pro-2026a": "5f8ad6af5350ade5d18006ae7443472a09550b68967055146d33ae0006624ff1",
}


# ── Version catalog ──────────────────────────────────────────────────────────
# The catalog is the source of truth for "which browser majors exist and what tier each is". The SDK
# fetches it at runtime so a NEW release becomes switchable (launch(version="150")) without an SDK
# bump. Each build declares a `tier`: FREE builds are public on GitHub and carry their url+sha256; PRO
# builds (license-gated, not yet public) advertise existence ONLY — the SDK validates the request and
# routes the actual download through the authenticated /api/v1/download/pro route. When a PRO major is
# later promoted to public, flip its `tier` to "free" and add the GitHub url — no SDK change needed.
#
# platform keys are "windows"/"linux"/"macos" (matching the /download/pro `platform` param; macOS is
# Apple Silicon only; the open macOS build is the _MACOS pin, not listed here), plus "linux-arm64" for the
# open Linux arm64 builds. A platform entry may carry its own "tag" when it ships from another release than
# the build's tag (the 151 arm64 file is in pre.26, the x64 files in pre.25).
CATALOG_URL = "https://www.clearcotelabs.com/api/v1/versions"

# Offline fallback snapshot — keep in sync with published releases. Lets the SDK still VALIDATE a
# request (and download the free pins) when the live catalog is unreachable. Only list builds that are
# actually DOWNLOADABLE: when a new build (e.g. the 150 PRO) goes live, add it to the live catalog
# (/api/v1/versions) — no SDK republish needed — and to this snapshot on the next SDK release.
CATALOG_FALLBACK = {
    "schema": 1,
    "builds": [
        {
            "major": 149, "version": "149.0.7827.114", "tier": "free", "tag": "v0.1.0-pre.22",
            "platforms": {
                "windows": {
                    "asset": "clearcote-149.0.7827.114-windows-x64.zip",
                    "url": "https://github.com/clearcotelabs/clearcote-browser/releases/download/v0.1.0-pre.22/clearcote-149.0.7827.114-windows-x64.zip",
                    "sha256": "f40c83049aae13d8c0322e9822eeb2d7236fddd5e7915304eb6f0f5f1f79fcb6",
                    "exe_sha256": "09a9f5ed46be45b54babc91872256fcdd5ef61cef6bf65cbec3928cbb38ee17a", "size": 242661515,
                    "archive": "zip", "binary": "chrome.exe",
                },
                "linux": {
                    "asset": "clearcote-149.0.7827.114-linux-x64.tar.xz",
                    "url": "https://github.com/clearcotelabs/clearcote-browser/releases/download/v0.1.0-pre.22/clearcote-149.0.7827.114-linux-x64.tar.xz",
                    "sha256": "6625971f51318acb6adc301fcc18dcf790c3de0ba2b313be7182eff180a8ec53",
                    "exe_sha256": "aea54f3c1b5bfc43b4c42aff00d41df49393575950df7c644cc580f72462db4a", "size": 146834232,
                    "archive": "tar.xz", "binary": "chrome",
                },
            },
        },
        {
            "major": 150, "version": "150.0.7871.114", "tier": "free", "tag": "v0.1.0-pre.23",
            "platforms": {
                "windows": {
                    "asset": "clearcote-150.0.7871.114-windows-x64.zip",
                    "url": "https://github.com/clearcotelabs/clearcote-browser/releases/download/v0.1.0-pre.23/clearcote-150.0.7871.114-windows-x64.zip",
                    "sha256": "93fc03c45b931d8d82f714814318892929f44dd671b0993788332071d53f3135",
                    "exe_sha256": "f49b0d6bc5a08857e34f951ddc456abc643283ae45ff330ee7c2c39cd75b4869", "size": 245936073,
                    "archive": "zip", "binary": "chrome.exe",
                },
                "linux": {
                    "asset": "clearcote-150.0.7871.114-linux-x64.tar.xz",
                    "url": "https://github.com/clearcotelabs/clearcote-browser/releases/download/v0.1.0-pre.23/clearcote-150.0.7871.114-linux-x64.tar.xz",
                    "sha256": "92ebd3de6fbf2c1349d3eb3c210952fcdb8dc9ed35655a35297cd68431fc8ef2",
                    "exe_sha256": "cc192460484b7dcb1de8df3b3b7bea6f78962d560b6347012d9dbedd3f66720d", "size": 149463344,
                    "archive": "tar.xz", "binary": "chrome",
                },
            },
        },
        {
            "major": 151, "version": "151.0.7922.108", "tier": "free", "tag": "v0.1.0-pre.25",
            "platforms": {
                "windows": {
                    "asset": "clearcote-151.0.7922.108-windows-x64.zip",
                    "url": "https://github.com/clearcotelabs/clearcote-browser/releases/download/v0.1.0-pre.25/clearcote-151.0.7922.108-windows-x64.zip",
                    "sha256": "a3e3455c4c2da6187c9224563d99651a0cfd1a2bac5f70c2f9a19366c4c541cd",
                    "exe_sha256": "e9c88e826534200e62b6544144ff3801c63065edb8940ff45e533918322e8dc0", "size": 204317302,
                    "archive": "zip", "binary": "chrome.exe",
                },
                "linux": {
                    "asset": "clearcote-151.0.7922.108-linux-x64.tar.xz",
                    "url": "https://github.com/clearcotelabs/clearcote-browser/releases/download/v0.1.0-pre.25/clearcote-151.0.7922.108-linux-x64.tar.xz",
                    "sha256": "6c06f95783410d09799828b93f7bb26ac8174354b87f580827c8bcf1f2226b7e",
                    "exe_sha256": "6261bae468ced0b7b1fe0f71d73344cb6feca2d9abf4a1da285ba4f572c546cc", "size": 122845968,
                    "archive": "tar.xz", "binary": "chrome",
                },
                "linux-arm64": {
                    "tag": _LINUX_ARM64["tag"],
                    "asset": _LINUX_ARM64["asset"], "url": _LINUX_ARM64["url"], "sha256": _LINUX_ARM64["sha256"],
                    "exe_sha256": _LINUX_ARM64["exe_sha256"], "size": _LINUX_ARM64["size"],
                    "archive": "tar.xz", "binary": "chrome",
                },
            },
        },
        {
            "major": 158, "version": "158.0.8127.107", "tier": "free", "tag": "v0.1.0-pre.27",
            "platforms": {
                "windows": {
                    "asset": _WINDOWS["asset"], "url": _WINDOWS["url"], "sha256": _WINDOWS["sha256"],
                    "exe_sha256": _WINDOWS["exe_sha256"], "size": _WINDOWS["size"],
                    "archive": "zip", "binary": "chrome.exe",
                },
                "linux": {
                    "asset": _LINUX["asset"], "url": _LINUX["url"], "sha256": _LINUX["sha256"],
                    "exe_sha256": _LINUX["exe_sha256"], "size": _LINUX["size"],
                    "archive": "tar.xz", "binary": "chrome",
                },
            },
        },
    ],
}
