"""Playwright's own page events, under names a page cannot listen for.

Before many actions (click, fill, hover, text and attribute reads) Playwright's injected script dispatches
``__playwright_reset_targets__`` on the document and ``__playwright_mark_target__`` on the element, for its
trace recorder. DOM events cross JavaScript worlds, so any page can ``addEventListener`` those fixed names and
learn that Playwright drives the browser. ``__playwright_global_listeners_check__`` does the same on ``window``
when the page replaces its ``<html>`` element.

The names only have to match between Playwright's own scripts, so each driver the SDK starts gets random ones:
tracing keeps working, and a page has nothing to listen for. The driver is a Node.js process; a small script,
loaded into it with ``NODE_OPTIONS --require``, renames the events in Playwright's source as it is loaded. No file
of the installed Playwright is changed, and a driver the caller starts with ``sync_playwright()`` is left alone.

``CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS=1`` turns it off. The Node SDK (pwevents.ts) renames the same events in its own
process; the .NET SDK (PwEvents.cs) uses the same driver script.
"""

import contextlib
import hashlib
import os
import sys
import threading
import uuid

# Kept identical to DriverScript in the .NET SDK's PwEvents.cs (tests/test_pwevents.py checks).
DRIVER_SCRIPT = r"""'use strict';
// Written by the Clearcote SDK and loaded into the Playwright driver it starts. Playwright's page events get
// random names, so a page cannot listen for them. Nothing in the Playwright package is changed on disk.
const Module = require('module');
const names = /__playwright_(?:mark_target|unmark_target|reset_targets|(?:snapshotter_)?global_listeners_check)__/g;
// Up to 1.46 the event was called __playwright_target__, which is also the name of a trace attribute that must stay.
const older = /((?:CustomEvent|addEventListener)\(\s*\\*["'])__playwright_target__/g;
const base = require('crypto').randomBytes(8).toString('hex').replace(/[0-9]/g, (d) => 'ghijklmnop'[d]);
const renamed = new Map();
const rename = (name) => {
  if (!renamed.has(name)) renamed.set(name, base + 'qrstuvwxyz'[renamed.size]);
  return renamed.get(name);
};
const compile = Module.prototype._compile;
Module.prototype._compile = function (content, filename, ...rest) {
  if (typeof content === 'string' && /[\\/]lib[\\/]/.test(String(filename)) && content.includes('__playwright_'))
    content = content.replace(names, rename).replace(older, (_, call) => call + rename('__playwright_target__'));
  return compile.call(this, content, filename, ...rest);
};
// This option was for the driver alone: the browser and anything else it starts get the caller's own value.
const options = process.env.NODE_OPTIONS || '';
const own = options.lastIndexOf('--require "');
if (own > 0) process.env.NODE_OPTIONS = options.slice(0, own).trimEnd();
else if (own === 0) delete process.env.NODE_OPTIONS;
"""

_lock = threading.RLock()
_starting = 0
_originals = []
_warned = False


def enabled(env=None):
    return (os.environ if env is None else env).get("CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS", "") in ("", "0")


def _warn(reason):
    global _warned
    if _warned or os.environ.get("CLEARCOTE_NO_WARN"):
        return
    _warned = True
    print("clearcote: Playwright's page events keep their own names, which a page can listen for: %s" % reason,
          file=sys.stderr)


def driver_script_path(folder=None):
    """The script as a file (``~/.clearcote/pw-driver-<hash>.cjs``), written once per version; None when it can
    be neither found nor written. ``.cjs``: Node reads a ``.js`` file as an ES module, and the driver dies, when a
    package.json in the home folder or above it says ``"type": "module"``."""
    folder = folder or os.path.join(os.path.expanduser("~"), ".clearcote")
    data = DRIVER_SCRIPT.encode("utf-8")
    path = os.path.join(folder, "pw-driver-%s.cjs" % hashlib.sha256(data).hexdigest()[:12])

    def written():
        try:
            with open(path, "rb") as handle:
                return handle.read() == data
        except OSError:
            return False

    if written():
        return path
    tmp = "%s.%s.tmp" % (path, uuid.uuid4().hex)
    try:
        os.makedirs(folder, exist_ok=True)
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)  # whole or not at all, for a launch reading it at the same time
        return path
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return path if written() else None


def node_options(current, path):
    """``current`` NODE_OPTIONS plus the script. Inside the quotes Node reads a backslash as an escape."""
    quoted = path.replace("\\", "/") if os.name == "nt" else path.replace("\\", "\\\\").replace('"', '\\"')
    return ('%s --require "%s"' % ((current or "").strip(), quoted)).strip()


def _transport_modules():
    """The module that builds the driver's environment (its name differs between Playwright versions)."""
    import importlib

    found = []
    for name in ("playwright._impl._transport", "playwright._impl.transport"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        if callable(getattr(module, "get_driver_env", None)):
            found.append(module)
    return found


def _with_script(original, path):
    def get_driver_env(*args, **kwargs):
        env = original(*args, **kwargs)
        env["NODE_OPTIONS"] = node_options(env.get("NODE_OPTIONS"), path)
        return env

    return get_driver_env


@contextlib.contextmanager
def quiet_driver():
    """Around the start of a Playwright driver: that driver gets the script. A failure here never stops a
    launch; it is reported once and Playwright starts as it always did."""
    global _starting
    entered = False
    if enabled():
        try:
            with _lock:
                if _starting == 0:
                    path, modules = driver_script_path(), _transport_modules()
                    if not path:
                        _warn("could not write to ~/.clearcote")
                    elif not modules:
                        _warn("this Playwright version starts its driver in a way the SDK does not know")
                    else:
                        for module in modules:
                            _originals.append((module, module.get_driver_env))
                            module.get_driver_env = _with_script(module.get_driver_env, path)
                _starting += 1
                entered = True
        except Exception as exc:  # noqa: BLE001
            _warn(str(exc))
    try:
        yield
    finally:
        if entered:
            with _lock:
                _starting -= 1
                if _starting == 0:
                    while _originals:
                        module, original = _originals.pop()
                        module.get_driver_env = original
