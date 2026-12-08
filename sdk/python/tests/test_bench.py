"""`clearcote bench` and the Host section of `clearcote info`: the summary and the printed lines are a
contract shared with the Node SDK (test/bench.test.ts reads the same fixture and expected lines)."""
import json
import os
import sys

from clearcote import _commands
from clearcote._bench import (_secs, bench_lines, browser_tree, container_name, display_kind, drm_adapter, host_info,
                              host_lines, lspci_adapters, persona_env, proxy_label, ram_safe_count, summarize_bench,
                              windows_name)

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "data", "bench_raw.json"), encoding="utf-8") as f:
    RAW = json.load(f)
with open(os.path.join(HERE, "data", "bench_lines.txt"), encoding="utf-8") as f:
    EXPECTED = f.read().replace("\r\n", "\n").rstrip("\n").split("\n")


def host(**over):
    h = {"cpu": {"model": "AMD Ryzen 7 5700G", "threads": 16}, "memory": {"totalMB": 16180, "freeMB": 4096},
         "os": "Microsoft Windows 11 Pro (10.0.26200)", "virtual": None, "remoteSession": False,
         "gpu": {"adapters": ["NVIDIA GeForce RTX 3070"], "software": False}}
    h.update(over)
    return h


def test_prints_the_shared_fixture_lines_exactly():
    assert bench_lines(summarize_bench(RAW)) == EXPECTED


def test_measures_per_browser_from_the_browsers_that_started():
    r = summarize_bench(RAW)
    assert r["launch"] == {"started": 4, "medianMs": 5200,
                           "errors": ["browserType.launchPersistentContext: licence: all 4 seats are in use"]}
    assert r["perBrowser"] == {"cpuThreads": 1.4, "cpuPercentOfMachine": 17.7, "memMB": 611}
    assert r["capacity"] == {"browsers": 3, "limit": "ram", "byCpu": 4, "byRam": 3}
    assert r["machine"] == {"cpuBefore": 61, "cpuDuring": 100, "saturated": True}


def test_json_report_matches_node_shape():
    # Same keys in the same order as the Node SDK's BenchReport.
    assert list(summarize_bench(RAW)) == ["host", "url", "proxy", "headless", "requested", "concurrency",
                                          "durationSec", "launch", "pages", "perBrowser", "machine", "capacity",
                                          "advice"]


def test_blames_the_browsers_only_when_they_caused_most_of_the_rise():
    assert summarize_bench(RAW)["advice"][0].startswith("The CPU was full during the test: 5 browsers at once")
    idle = dict(RAW, browsers=[dict(b, cpuMs=b["cpuMs"] / 10) for b in RAW["browsers"]])
    assert "these browsers used only 7.2 % of it: other programs" in summarize_bench(idle)["advice"][0]
    assert summarize_bench(dict(RAW, machineDuring=70))["machine"]["saturated"] is False


def test_rounds_ties_like_the_node_sdk():
    # Python's format gives "0.2" for 0.25, JS toFixed "0.3": both SDKs round half-up first.
    assert _secs(250) == "0.3 s"
    assert _secs(1250) == "1.3 s"
    assert _secs(None) == "-"


def test_caps_by_free_ram():
    assert ram_safe_count(1386) == 2
    assert ram_safe_count(100) == 1
    assert ram_safe_count(16000) == 30


def test_never_prints_proxy_credentials():
    assert proxy_label("http://user:pa%40ss@gw.example:7777") == "http://gw.example:7777"
    assert proxy_label("socks5://gw.example:1080") == "socks5://gw.example:1080"


def test_browser_tree_follows_the_profile_dir():
    d = "C:\\Temp\\clearcote-bench-abc"
    table = [
        {"pid": 1, "ppid": 0, "cmd": f"chrome.exe --user-data-dir={d} --headless", "cpuMs": 10, "memMB": 100},
        {"pid": 2, "ppid": 1, "cmd": "chrome.exe --type=renderer", "cpuMs": 20, "memMB": 200},
        {"pid": 3, "ppid": 2, "cmd": "chrome.exe --type=utility", "cpuMs": 1, "memMB": 5},
        {"pid": 4, "ppid": 1, "cmd": f"chrome.exe --type=gpu-process --user-data-dir={d}", "cpuMs": 5, "memMB": 50},
        {"pid": 9, "ppid": 0, "cmd": "chrome.exe --user-data-dir=C:\\Other", "cpuMs": 99, "memMB": 999},
        {"pid": 10, "ppid": 9, "cmd": "chrome.exe --type=renderer", "cpuMs": 99, "memMB": 999},
    ]
    assert sorted(browser_tree(table, d)) == [1, 2, 3, 4]


def test_host_lines():
    assert host_lines(host()) == [
        "Host            AMD Ryzen 7 5700G, 16 threads, 15.8 GB RAM (4.0 GB free)",
        "                Microsoft Windows 11 Pro (10.0.26200), physical machine",
        "GPU             NVIDIA GeForce RTX 3070",
    ]
    assert host_lines(host(virtual="container", gpu={"adapters": [], "software": True})) == [
        "Host            AMD Ryzen 7 5700G, 16 threads, 15.8 GB RAM (4.0 GB free)",
        "                Microsoft Windows 11 Pro (10.0.26200), container",
        "GPU             none found: Chromium draws every page on the CPU",
    ]
    assert host_lines(host(gpu={"adapters": ["ASPEED Graphics Family"], "software": True}))[2] == (
        "GPU             ASPEED Graphics Family (no 3D acceleration: Chromium draws every page on the CPU)")


def test_host_is_read_once_per_process_and_handed_out_as_copies():
    a = host_info()
    a["gpu"]["adapters"].append("changed by the caller")
    a["cpu"]["model"] = "changed"
    b = host_info()
    assert b["cpu"]["model"] != "changed"
    assert "changed by the caller" not in b["gpu"]["adapters"]
    assert b["memory"]["totalMB"] == a["memory"]["totalMB"]
    assert b["memory"]["freeMB"] > 0


def test_names_windows_11_although_its_product_name_says_10():
    assert windows_name("Windows 10 Pro", "10", "0", "26200") == "Windows 11 Pro (10.0.26200)"
    assert windows_name("Windows 10 Home", "10", "0", "19045") == "Windows 10 Home (10.0.19045)"
    assert windows_name("Windows Server 2022 Datacenter", "10", "0", "20348") == "Windows Server 2022 Datacenter (10.0.20348)"
    assert windows_name("", "", "", "") == "Windows (10.0.?)"


def test_documented_with_its_flags():
    u = _commands.usage()
    for s in ("clearcote bench", "BENCH FLAGS", "--concurrency", "--duration"):
        assert s in u
    assert "--force" in _commands.command_usage("bench")
    assert "seats" in _commands.command_usage("bench")


def test_bench_flags_match_node():
    node_src = os.path.join(HERE, "..", "..", "node", "src", "cli-commands.ts")
    if not os.path.exists(node_src):  # an sdist without the Node tree
        return
    with open(node_src, encoding="utf-8") as f:
        src = f.read()
    u = _commands.usage()

    def section(text):
        start = text.index("BENCH FLAGS")
        return text[start:text.index("ENVIRONMENT", start)]

    assert section(u) == section(src)


def test_bench_rejects_a_bad_concurrency(capsys):
    assert _commands.main(["bench", "--concurrency", "0"]) == 2
    assert "--concurrency must be a whole number of at least 1" in capsys.readouterr().err


# ── Host facts for blocked-site reports (container, display, persona variables, GPU probe fallbacks) ──

def test_host_lines_with_container_display_and_persona_env():
    h = host(os="Debian GNU/Linux 12 (bookworm) (kernel 6.1.0-18-amd64)", virtual="virtual machine (QEMU Standard PC)",
             container="Docker (Clearcote image)", display="none", personaEnv={"CC_PLATFORM": "windows"},
             gpu={"adapters": ["QEMU standard VGA [1234:1111]"], "software": True})
    assert host_lines(h) == [
        "Host            AMD Ryzen 7 5700G, 16 threads, 15.8 GB RAM (4.0 GB free)",
        "                Debian GNU/Linux 12 (bookworm) (kernel 6.1.0-18-amd64), virtual machine (QEMU Standard PC)",
        "Container       Docker (Clearcote image)",
        "Display         no display (headless or Xvfb needed)",
        "Persona env     CC_PLATFORM=windows",
        "GPU             QEMU standard VGA [1234:1111] (no 3D acceleration: Chromium draws every page on the CPU)",
    ]
    assert host_lines(host(display="x11"))[2] == "Display         DISPLAY is set: a headed browser can open"
    assert host_lines(host(display="wayland"))[2] == "Display         WAYLAND_DISPLAY is set: a headed browser can open"


def test_host_lines_quick_and_unknown():
    lines = host_lines(host(gpu=None, cpu={"model": "unknown", "threads": 4}, memory={"totalMB": 0, "freeMB": 0},
                            os="unknown", container=None, display=None, personaEnv={}))
    assert lines == [
        "Host            unknown, 4 threads, RAM unknown",
        "                unknown, physical machine",
        "GPU             not checked (--quick)",
    ]


def test_lspci_adapters():
    out = ("00:00.0 Host bridge: Intel Corporation 440FX - 82441FX PMC [Natoma] (rev 02)\n"
           "00:02.0 VGA compatible controller: Cirrus Logic GD 5446\n"
           "01:00.0 3D controller: NVIDIA Corporation GA102GL [A10] (rev a1)\n"
           "02:00.0 Display controller: Advanced Micro Devices, Inc. [AMD/ATI] Device 1234\n")
    assert lspci_adapters(out) == ["Cirrus Logic GD 5446", "NVIDIA Corporation GA102GL [A10] (rev a1)",
                                   "Advanced Micro Devices, Inc. [AMD/ATI] Device 1234"]
    assert lspci_adapters("") == []
    assert lspci_adapters(None) == []


def test_drm_adapter_names_the_vendor():
    assert drm_adapter("0x10de\n", "0x2484\n") == "NVIDIA [10de:2484]"
    assert drm_adapter("0x1af4", "0x1050") == "virtio GPU [1af4:1050]"
    assert drm_adapter("0xabcd", "") == "PCI vendor [abcd:?]"
    # virtio / QEMU / ASPEED cards cannot draw 3D
    from clearcote._bench import SOFTWARE_GPU
    assert SOFTWARE_GPU.search(drm_adapter("0x1af4", "0x1050"))
    assert SOFTWARE_GPU.search(drm_adapter("0x1a03", "0x2000"))
    assert not SOFTWARE_GPU.search(drm_adapter("0x10de", "0x2484"))


def test_container_name():
    assert container_name() is None
    assert container_name(dockerenv=True) == "Docker"
    assert container_name(containerenv=True) == "Podman"
    assert container_name(cgroup="0::/kubepods/besteffort/pod1/abc") == "Kubernetes"
    assert container_name(kubernetes=True) == "Kubernetes"
    assert container_name(cgroup="12:pids:/docker/0123abcd") == "Docker"
    assert container_name(cgroup="0::/lxc/web01") == "LXC"
    assert container_name(cgroup="0::/init.scope") is None
    assert container_name(dockerenv=True, clearcote_image=True) == "Docker (Clearcote image)"
    assert container_name(clearcote_image=True) == "Docker (Clearcote image)"


def test_display_kind_and_persona_env_report_only_what_they_name():
    assert display_kind({"DISPLAY": ":99"}) == "x11"
    assert display_kind({"WAYLAND_DISPLAY": "wayland-0"}) == "wayland"
    assert display_kind({"DISPLAY": ""}) == "none"
    env = {"CC_PLATFORM": "windows", "CC_HEADLESS": "1", "CC_PROXY": "http://u:secret@gw:1",
           "CLEARCOTE_LICENSE_KEY": "cc_lic_secret", "HOSTNAME": "box", "CC_PLATFORM_VERSION": " "}
    assert persona_env(env) == {"CC_PLATFORM": "windows", "CC_HEADLESS": "1"}
    assert persona_env({"CC_PLATFORM": "x" * 99})["CC_PLATFORM"] == "x" * 40


def test_host_info_keys_and_quick_skips_the_gpu_probe(monkeypatch):
    from clearcote import _bench
    assert list(host_info(quick=True)) == ["cpu", "memory", "os", "virtual", "remoteSession", "gpu", "container",
                                           "display", "personaEnv"]
    assert host_info(quick=True)["gpu"] is None
    monkeypatch.setenv("CC_PLATFORM", "macos")
    assert host_info(quick=True)["personaEnv"] == {"CC_PLATFORM": "macos"}
    calls = []
    monkeypatch.setattr(_bench, "_GPU_ONCE", [])
    probe = {"win32": "_windows_gpu", "darwin": "_mac_gpu"}.get(sys.platform, "_linux_gpu")
    monkeypatch.setattr(_bench, probe, lambda: calls.append(1) or {"adapters": ["X"], "software": False})
    host_info(quick=True)
    assert calls == []
    assert host_info()["gpu"] == {"adapters": ["X"], "software": False}
    assert host_info()["gpu"] == {"adapters": ["X"], "software": False}
    assert calls == [1]


def test_a_failing_probe_reports_unknown_instead_of_raising(monkeypatch):
    from clearcote import _bench

    def boom():
        raise OSError("no access")

    monkeypatch.setattr(_bench, "_HOST_ONCE", [])
    monkeypatch.setattr(_bench, "_GPU_ONCE", [])
    for name in ("_windows_host", "_linux_host", "_mac_host", "_windows_gpu", "_linux_gpu", "_mac_gpu", "_free_mb"):
        monkeypatch.setattr(_bench, name, boom)
    h = host_info()
    assert h["cpu"]["model"] == "unknown" and h["os"] == "unknown" and h["memory"]["totalMB"] == 0
    assert h["gpu"] == {"adapters": [], "software": True}
    assert host_lines(h)[0].endswith("RAM unknown")
    assert host_info()["memory"]["freeMB"] == 0


def test_info_quick_report_has_the_host_without_gpu():
    r = _commands.build_info(quick=True)
    assert r["host"]["gpu"] is None and r["host"]["cpu"]["threads"] >= 1
    assert "GPU probe" in _commands.command_usage("info")
