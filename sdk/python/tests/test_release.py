import re
import sys

from clearcote.release import PLATFORMS, RELEASE, REPO, SIGNING_KEY_FPR, platform_release


def _check_pin(rel):
    for k in ("tag", "version", "asset", "url", "sha256", "exe_sha256", "size",
              "os", "archive", "binary", "asset_glob"):
        assert k in rel and rel[k] not in (None, ""), k
    assert re.fullmatch(r"[0-9a-f]{64}", rel["sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", rel["exe_sha256"])
    assert rel["size"] > 0
    assert rel["version"] in rel["asset"]
    assert rel["asset_glob"] in rel["asset"]
    assert rel["asset"].endswith(".zip") or rel["asset"].endswith(".tar.xz")
    assert rel["url"] == f"https://github.com/{REPO}/releases/download/{rel['tag']}/{rel['asset']}"
    assert re.match(r"^v\d+\.\d+\.\d+", rel["tag"])
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", rel["version"])


def test_all_platform_pins_wellformed():
    assert set(PLATFORMS) == {"win32", "linux", "linux-arm64", "darwin"}
    for rel in PLATFORMS.values():
        _check_pin(rel)


def test_windows_pin():
    w = PLATFORMS["win32"]
    assert w["os"] == "win32" and w["archive"] == "zip" and w["binary"] == "chrome.exe"
    assert w["asset"].endswith("-windows-x64.zip")


def test_linux_pin():
    ln = PLATFORMS["linux"]
    assert ln["os"] == "linux" and ln["archive"] == "tar.xz" and ln["binary"] == "chrome"
    assert ln["asset"].endswith("-linux-x64.tar.xz")


def test_linux_arm64_pin():
    a = PLATFORMS["linux-arm64"]
    assert a["os"] == "linux" and a["archive"] == "tar.xz" and a["binary"] == "chrome"
    assert a["asset"].endswith("-linux-arm64.tar.xz") and a["asset_glob"] == "linux-arm64"
    # its inner binary has its own label in SHA256SUMS.txt, without a "/" (older SDKs match by file name)
    assert a["sums_binary"] == "linux-arm64-chrome"
    # the arm64 file ships from its own release, so it never shares a <cache>/<tag> folder with x64
    assert a["tag"] != PLATFORMS["linux"]["tag"]
    # there is no open 158 arm64 build: this host keeps the open 151, whatever x64 runs
    assert a["version"].startswith("151.")


def test_macos_pin():
    m = PLATFORMS["darwin"]
    assert m["os"] == "darwin" and m["archive"] == "zip" and m["binary"] == "Chromium"
    assert m["asset"].endswith("-macos-arm64.zip")


def test_platform_release_selects_by_os():
    assert platform_release("win32") is PLATFORMS["win32"]
    assert platform_release("linux", "x86_64") is PLATFORMS["linux"]
    assert platform_release("linux", "aarch64") is PLATFORMS["linux-arm64"]
    assert platform_release("linux", "arm64") is PLATFORMS["linux-arm64"]
    assert platform_release("win32", "arm64") is PLATFORMS["win32"]
    assert platform_release("darwin", "arm64") is PLATFORMS["darwin"]
    assert platform_release("darwin", "x86_64") is None
    # RELEASE is the current platform's pin (Windows fallback on an unsupported OS).
    assert RELEASE is (platform_release(sys.platform) or PLATFORMS["win32"])


def test_signing_key_fpr():
    assert re.fullmatch(r"[0-9A-F]{40}", SIGNING_KEY_FPR)


def test_open_platform_key_only_splits_linux_arm64():
    from clearcote.release import open_platform_key, pro_platform_key
    assert open_platform_key("linux", "aarch64") == "linux-arm64"
    assert open_platform_key("linux", "x86_64") == "linux"
    assert open_platform_key("win32", "amd64") == "windows"
    assert open_platform_key("darwin", "arm64") == "macos"
    # the PRO key is unchanged: there is no PRO arm64 Linux build
    assert pro_platform_key("linux", "aarch64") == "linux"


def test_sums_labels_keep_x64_and_arm64_apart():
    from clearcote.download import _parse_sums
    x64, arm = PLATFORMS["linux"], PLATFORMS["linux-arm64"]
    sums = "".join(f"{h}  {n}\n" for h, n in (
        (x64["sha256"], x64["asset"]), (x64["exe_sha256"], "chrome"),
        (arm["sha256"], arm["asset"]), (arm["exe_sha256"], arm["sums_binary"])))
    assert _parse_sums(sums, x64["asset"], x64.get("sums_binary", x64["binary"])) == {
        "archive": x64["sha256"], "bin": x64["exe_sha256"]}
    assert _parse_sums(sums, arm["asset"], arm["sums_binary"]) == {
        "archive": arm["sha256"], "bin": arm["exe_sha256"]}
