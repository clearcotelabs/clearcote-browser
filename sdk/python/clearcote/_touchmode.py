"""No touch screen on NEW profile folders with a Windows claim; profiles that already have a history keep their touch.
Matches sdk/node/src/touchmode.ts and TouchMode.cs.

Measured 2026-12-10 (SESSION-CONTEXT 358): a persona that draws touch reports 10 touch points, but the engine (r73)
never sends a touch event (9 of 9), which a detection page flags every time; 0 touch points removed the flag. About 6
in 300 new Windows personas draw touch (all with a laptop GPU). Switching an EXISTING profile would change its
navigator.maxTouchPoints under the user, so the choice is made once per folder, at the same "new folder" moment as the
persona schema and the noise mode, and remembered in ``<user_data_dir>/clearcote.json`` (key ``noPersonaTouch``):

- new folder (missing, empty, or no Chrome data yet, and nothing remembered by an earlier SDK): marked.
- any other folder: never marked, so it launches exactly as before.

A launch from a marked folder sends ``--fingerprint-max-touch-points=0`` when it claims Windows with a seed persona and
the caller has not decided touch: no ``max_touch_points``, no ``real_computer`` touch, no
``--fingerprint-max-touch-points`` in ``args``, no ``fingerprint_profile`` (a captured device brings its own touch) and
no ``light_stealth`` (which sets 0 itself). Launches without a folder (a throwaway profile, serve() without a folder) are
left alone: a seed is an identity a caller may reuse across launches, and there is nowhere to remember when it was first
used. A pass-through launch (fingerprint="off") is left alone. The real fix (the engine sends touch events) is r74.
"""
import json
import os
import sys

from ._fingerprint import is_fingerprint_passthrough, persona_platform
from ._noisemode import PROFILE_STATE_FILE, has_chrome_data, read_noise_mode
from ._realcomputer import real_computer_parts
from ._schemamode import read_schema

NO_TOUCH_KEY = "noPersonaTouch"
_TOUCH_SWITCH = "--fingerprint-max-touch-points="


def read_no_persona_touch(user_data_dir):
    """True when the folder carries the no-touch marker."""
    try:
        with open(os.path.join(user_data_dir, PROFILE_STATE_FILE), encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(s, dict) and s.get(NO_TOUCH_KEY) is True


def write_no_persona_touch(user_data_dir):
    """Mark the folder, keeping any other keys in the file. Raises OSError on an unwritable folder."""
    path = os.path.join(user_data_dir, PROFILE_STATE_FILE)
    s = {}
    try:
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
        if isinstance(cur, dict):
            s = cur
    except (OSError, ValueError):
        pass
    if s.get(NO_TOUCH_KEY) is True:
        return
    s[NO_TOUCH_KEY] = True
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(s, indent=1) + "\n")


def is_new_profile_folder(user_data_dir, had_chrome_data=None):
    """A folder no SDK and no browser has used yet. Must be asked BEFORE the noise mode and schema are remembered.
    ``had_chrome_data``: the folder's state before this launch touched it; None reads it now."""
    chrome = has_chrome_data(user_data_dir) if had_chrome_data is None else had_chrome_data
    return read_noise_mode(user_data_dir) is None and read_schema(user_data_dir) is None and not chrome


def caller_set_touch(fp, args=None):
    """True when the caller decided touch for this launch."""
    if fp.get("max_touch_points") not in (None, ""):
        return True
    if real_computer_parts(fp.get("real_computer"))["touch"]:
        return True
    return any(isinstance(a, str) and a.startswith(_TOUCH_SWITCH) for a in (args or ()))


def resolve_no_persona_touch(fp, user_data_dir, args=None, quiet=False, had_chrome_data=None):
    """Remember the no-touch marker for a new folder (fail-soft) and say whether THIS launch gets 0 touch points.

    Call it before resolve_noise_per_profile / resolve_persona_schema, which write the same file. ``user_data_dir``
    None = no folder: nothing is written and the launch is left alone."""
    if not user_data_dir or is_fingerprint_passthrough(fp.get("fingerprint")):
        return False
    marked = read_no_persona_touch(user_data_dir)
    if not marked and is_new_profile_folder(user_data_dir, had_chrome_data):
        marked = True
        try:
            os.makedirs(user_data_dir, exist_ok=True)
            write_no_persona_touch(user_data_dir)
        except OSError as e:
            if not quiet:
                sys.stderr.write(f"[clearcote] could not remember the touch choice in {user_data_dir} (continuing): {e}\n")
    if not marked:
        return False
    seed = fp.get("fingerprint")
    if seed is None or str(seed).strip() == "":
        return False  # no seed persona
    if fp.get("light_stealth") or fp.get("fingerprint_profile"):
        return False
    if persona_platform(fp) != "windows":
        return False
    return not caller_set_touch(fp, args)
