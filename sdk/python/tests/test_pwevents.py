"""Playwright's page events get names a page cannot listen for (_pwevents.py).
Same subject as sdk/node/test/pwevents.test.ts and PwEventsTests.cs."""
import http.server
import json
import os
import re
import subprocess
import threading
from pathlib import Path

import pytest

import clearcote
from clearcote import _pwevents
from clearcote._pwevents import DRIVER_SCRIPT, driver_script_path, node_options, quiet_driver

NAMES = ["__playwright_mark_target__", "__playwright_unmark_target__", "__playwright_reset_targets__",
         "__playwright_target__", "__playwright_global_listeners_check__", "__playwright_snapshotter_global_listeners_check__"]
LIVE = os.environ.get("CLEARCOTE_LIVE_ENGINE")


def _node():
    import playwright
    driver = Path(playwright.__file__).parent / "driver"
    bundled = driver / ("node.exe" if os.name == "nt" else "node")
    return os.environ.get("PLAYWRIGHT_NODEJS_PATH") or str(bundled)


def _run(tmp_path, source, options=None, folder="lib"):
    """Load `source` the way the driver loads Playwright, with the script in; its exports and NODE_OPTIONS after."""
    lib = tmp_path / "with space" / folder
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "core.js").write_text(source, encoding="utf-8")
    main = tmp_path / "main.js"
    main.write_text("console.log(JSON.stringify([require(%s), process.env.NODE_OPTIONS ?? null]))"
                    % json.dumps(str(lib / "core.js")), encoding="utf-8")
    script = driver_script_path(str(tmp_path / "home 'x"))
    env = {**os.environ, "NODE_OPTIONS": node_options(options, script)}
    return json.loads(subprocess.run([_node(), str(main)], env=env, capture_output=True, text=True, check=True).stdout)


def test_the_driver_script_renames_the_events_consistently(tmp_path):
    source = "module.exports = %s;" % json.dumps({
        "dispatch": "new CustomEvent(\"__playwright_mark_target__\"); new CustomEvent('__playwright_reset_targets__')",
        "listen": "addEventListener('__playwright_mark_target__')",
        "older": "new CustomEvent(\"__playwright_target__\"); x.setAttribute('__playwright_target__', id)",
        "check": "__playwright_global_listeners_check__ __playwright_snapshotter_global_listeners_check__",
        "other": "__playwright_selected_ __playwright__binding__",
    })
    out, options = _run(tmp_path, source)
    assert options is None
    mark, reset = re.findall(r"CustomEvent\(.([a-z]+)", out["dispatch"])
    assert mark != reset and out["listen"] == "addEventListener('%s')" % mark
    assert "CustomEvent(\"__playwright_target__" not in out["older"]
    assert "setAttribute('__playwright_target__'" in out["older"]  # the trace viewer looks this one up
    assert "__playwright" not in out["check"] and len(set(out["check"].split())) == 2
    assert out["other"] == "__playwright_selected_ __playwright__binding__"
    assert _run(tmp_path, source)[0]["listen"] != out["listen"]  # new names for every driver


def test_the_callers_node_options_survive_and_do_not_grow(tmp_path):
    assert _run(tmp_path, "module.exports = 1", "--max-old-space-size=512") == [1, "--max-old-space-size=512"]


def test_a_file_outside_a_lib_folder_is_left_alone(tmp_path):
    assert _run(tmp_path, "module.exports = '__playwright_mark_target__'", folder="src")[0] == NAMES[0]


def test_the_script_file_is_written_once_and_repaired(tmp_path):
    path = driver_script_path(str(tmp_path))
    assert Path(path).read_bytes() == DRIVER_SCRIPT.encode()
    Path(path).write_text("broken")
    assert driver_script_path(str(tmp_path)) == path and Path(path).read_bytes() == DRIVER_SCRIPT.encode()
    assert [p.name for p in tmp_path.iterdir()] == [Path(path).name]
    (tmp_path / "file").write_text("")
    assert driver_script_path(str(tmp_path / "file")) is None


def test_the_script_loads_below_a_package_json_that_says_module(tmp_path):
    """A "type": "module" package.json in the home folder used to stop every launch."""
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    path = driver_script_path(str(tmp_path / ".clearcote"))
    env = dict(os.environ, NODE_OPTIONS=_pwevents.node_options("", path))
    out = subprocess.run([_node(), "-e", "console.log('up')"], env=env, capture_output=True, text=True, timeout=60)
    assert (out.returncode, out.stdout.strip()) == (0, "up"), out.stderr


def test_only_a_driver_started_inside_gets_it(monkeypatch):
    monkeypatch.delenv("CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS", raising=False)
    modules = _pwevents._transport_modules()
    assert modules, "this Playwright version has no known place for the driver's environment"
    before = [m.get_driver_env for m in modules]
    with quiet_driver():
        with quiet_driver():
            pass
        assert all(m.get_driver_env()["NODE_OPTIONS"].count("--require") == 1 for m in modules)
    assert [m.get_driver_env for m in modules] == before
    assert "pw-driver-" not in os.environ.get("NODE_OPTIONS", "")
    monkeypatch.setenv("CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS", "1")
    with quiet_driver():
        assert [m.get_driver_env for m in modules] == before


def test_a_failure_never_stops_the_launch(monkeypatch, capsys):
    monkeypatch.delenv("CLEARCOTE_NO_WARN", raising=False)
    monkeypatch.delenv("CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS", raising=False)
    monkeypatch.setattr(_pwevents, "_warned", False)
    monkeypatch.setattr(_pwevents, "driver_script_path", lambda: None)
    for _ in range(2):
        with quiet_driver():
            pass
    assert capsys.readouterr().err.count("page events keep their own names") == 1


def test_the_installed_playwright_has_no_event_name_the_script_misses():
    """A new Playwright that adds or renames a page event fails here."""
    import playwright
    lib = Path(playwright.__file__).parent / "driver" / "package" / "lib"
    found = set()
    for path in lib.rglob("*.js"):
        if "vite" not in path.parts:
            found |= set(re.findall(r"(?:CustomEvent\(|customEventName = )\\*[\"'](__playwright_\w+?__)\\*[\"']",
                                    path.read_text(encoding="utf-8", errors="replace")))
    assert found and found <= set(NAMES)


def test_the_net_sdk_uses_the_same_script():
    cs = Path(__file__).parents[2] / "dotnet" / "src" / "Clearcote" / "PwEvents.cs"
    if not cs.exists():
        pytest.skip("not in the repository")
    text = cs.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text.split('DriverScript = """\n', 1)[1].split('\n"""', 1)[0] + "\n" == DRIVER_SCRIPT


PAGE = b"""<!doctype html><h1 id=h>Shop</h1><button id=b>b</button><input id=i><script>
window.seen = []; for (const n of %s) addEventListener(n, (e) => seen.push(e.type), true);
</script>""" % json.dumps(NAMES).encode()


@pytest.mark.skipif(not LIVE, reason="CLEARCOTE_LIVE_ENGINE not set")
def test_live_a_page_sees_none_of_the_events():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = clearcote.launch(executable_path=LIVE, args=["--no-sandbox"], quiet=True, geoip=False)
    try:
        page = browser.new_page()
        page.goto("http://127.0.0.1:%d/" % server.server_port)
        page.locator("#b").click()
        page.locator("#b").hover()
        page.locator("#i").fill("x")
        assert page.locator("#h").inner_text() == "Shop" and page.locator("#i").input_value() == "x"
        assert page.evaluate("seen") == []
    finally:
        browser.close()
        server.shutdown()
