"""The environment serve() gives the browser it starts.

By default the browser inherits this process's whole environment, as any child process does. An
application that embeds the SDK (an AI agent, a CI job) may hold API keys and other credentials in
its environment that a browser has no use for, so ``serve(inherit_env=False)`` passes only the
variables a browser needs to run: system paths, the user's home and temp folders, display, locale
and font settings. The SDK's own variables (run token, fonts, persona) are added after this, and a
caller's ``env={...}`` on top of that, so nothing the browser needs from the SDK is lost.
"""
from __future__ import annotations

import os

#: Variables a browser needs, by exact name (compared case-insensitively: Windows names are).
BROWSER_ENV_NAMES = frozenset(name.upper() for name in (
    # every OS
    "PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TMP", "TEMP", "TZ", "LANG", "LANGUAGE",
    # Linux: display, session bus, fonts, Chromium's sandbox helper, bundled libraries
    "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "FONTCONFIG_FILE",
    "FONTCONFIG_PATH", "CHROME_DEVEL_SANDBOX", "LD_LIBRARY_PATH",
    # macOS
    "__CF_USER_TEXT_ENCODING",
    # Windows: without SystemRoot a process cannot even open a socket
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "USERNAME", "USERDOMAIN",
    "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER", "OS",
))

#: Variables a browser needs, by prefix: locale categories, XDG folders, Mesa / GL driver settings.
BROWSER_ENV_PREFIXES = ("LC_", "XDG_", "MESA_", "LIBGL_", "__GLX_")

#: A run token in the parent's environment is a licence: the engine and the persona step both read it.
RUN_TOKEN_NAMES = ("CLEARCOTE_RUN_TOKEN", "CLEARCOTE_RUN_TOKEN_FILE")


def is_browser_env_name(name: str) -> bool:
    upper = name.upper()
    return upper in BROWSER_ENV_NAMES or upper.startswith(BROWSER_ENV_PREFIXES)


def browser_env(environ=None) -> dict:
    """The part of ``environ`` (default ``os.environ``) a browser needs; everything else is left out."""
    source = os.environ if environ is None else environ
    return {k: v for k, v in source.items() if is_browser_env_name(k)}


def check_env_options(inherit_env, env):
    """Raise on a bad ``inherit_env`` / ``env`` before a lease or a temp folder exists."""
    if not isinstance(inherit_env, bool):
        raise TypeError("inherit_env must be True or False")
    if env is not None:
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise TypeError("env must be a dict of str to str")


def serve_base_env(inherit_env=True, env=None, keep_run_token=True, environ=None) -> dict:
    """The environment serve() starts from, before the SDK adds its own variables.

    ``inherit_env``    True: all of ``environ``. False: only :func:`browser_env`.
    ``env``            the caller's own variables, added last (they win).
    ``keep_run_token`` False drops a run token inherited from ``environ`` (``license_fallback=False``):
                       the browser then runs on the licence the caller passed, or on none.
    """
    source = os.environ if environ is None else environ
    base = dict(source) if inherit_env else browser_env(source)
    if not keep_run_token:
        for name in list(base):
            if name.upper() in RUN_TOKEN_NAMES:
                del base[name]
    if env:
        base.update(env)
    return base
