"""Windows persona on a Windows host: the page sees the Microsoft fonts this PC really has.

A seeded Windows persona used to get a font set of its own (drawn with the seed, or from a local profile directory),
which could leave out fonts the host has (SESSION-CONTEXT 363).
Listing every font Windows and Office install follows the PC, and it can never over-claim: the engine shows a
font only when it is in the list AND installed, so a PC without Office still shows none.
The cost: profiles on one PC now share one font set, as several browsers on one real PC do.

Fonts of an EXISTING profile must not change under the user, so the choice is made once per folder, at the same "new
folder" moment as the touch choice, and remembered in <user data dir>/clearcote.json (key "hostFonts"):
  - new folder (missing, empty, or no Chrome data yet, and nothing remembered by an earlier SDK): marked.
  - any other folder: never marked, so it launches exactly as before.
  - a launch without a folder is new by definition, as for the persona schema.
The list grew after SDK 0.76: FULL_FONTS and FULL_WINDOWS11_FONTS hold fonts that genuine Chrome shows on the same PC and
the first list left out. The same rule holds: a new folder also gets the key "hostFontsFull", and a folder marked without
it keeps the first list.
Left alone: a caller's own profile, light stealth, pass-through, no seed, a persona that does not claim Windows, a host
that is not Windows (its fonts are stand-ins), and a new launch that pins the persona schema (the caller asks for a
known earlier identity).

Matches sdk/node/src/hostfonts.ts and HostFonts.cs.
"""
import json
import os
import sys

from ._fingerprint import is_fingerprint_passthrough, persona_platform
from ._fontpersona import WINDOWS11_FACES, claims_windows11, profile_fonts
from ._noisemode import PROFILE_STATE_FILE
from ._schemamode import schema_in_args
from ._touchmode import is_new_profile_folder

HOST_FONTS_KEY = "hostFonts"
FULL_LIST_KEY = "hostFontsFull"

#: Every family Windows 10/11 and Microsoft Office install, less WINDOWS11_FACES (added for a Windows 11 claim).
#: The bare "Segoe UI Variable" is absent on purpose: genuine Chrome on Windows 11 reports it missing.
WINDOWS_FONTS = (
    "Agency FB", "Algerian", "Arial", "Arial Black", "Arial Narrow", "Arial Rounded MT Bold", "Bahnschrift",
    "Bahnschrift Light", "Bahnschrift SemiBold", "Bahnschrift SemiLight", "Baskerville Old Face", "Bauhaus 93",
    "Bell MT", "Berlin Sans FB", "Bernard MT Condensed", "Blackadder ITC", "Bodoni MT", "Bodoni MT Black",
    "Bodoni MT Condensed", "Bodoni MT Poster Compressed", "Book Antiqua", "Bookman Old Style", "Bookshelf Symbol 7",
    "Bradley Hand ITC", "Britannic Bold", "Broadway", "Brush Script MT", "Calibri", "Calibri Light",
    "Californian FB", "Calisto MT", "Cambria", "Cambria Math", "Candara", "Candara Light", "Cascadia Code",
    "Cascadia Mono", "Castellar", "Centaur", "Century", "Century Gothic", "Century Schoolbook", "Chiller",
    "Colonna MT", "Comic Sans MS", "Consolas", "Constantia", "Cooper Black", "Copperplate Gothic",
    "Copperplate Gothic Light", "Corbel", "Corbel Light", "Courier", "Courier New", "Curlz MT", "Ebrima",
    "Edwardian Script ITC", "Elephant", "Engravers MT", "Eras Bold ITC", "Eras Demi ITC", "Eras Light ITC",
    "Eras Medium ITC", "Felix Titling", "Footlight MT Light", "Forte", "Franklin Gothic", "Franklin Gothic Book",
    "Franklin Gothic Demi", "Franklin Gothic Demi Cond", "Franklin Gothic Heavy", "Franklin Gothic Medium",
    "Franklin Gothic Medium Cond", "Freestyle Script", "French Script MT", "Gabriola", "Gadugi", "Garamond",
    "Georgia", "Gigi", "Gill Sans MT", "Gill Sans MT Condensed", "Gill Sans MT Ext Condensed Bold",
    "Gill Sans Ultra Bold", "Gill Sans Ultra Bold Condensed", "Gloucester MT Extra Condensed", "Goudy Old Style",
    "Goudy Stout", "Haettenschweiler", "Harlow Solid Italic", "Harrington", "High Tower Text",
    "HoloLens MDL2 Assets", "Impact", "Imprint MT Shadow", "Informal Roman", "Ink Free", "Javanese Text",
    "Jokerman", "Juice ITC", "Kristen ITC", "Kunstler Script", "Leelawadee", "Leelawadee UI", "Lucida Bright",
    "Lucida Calligraphy", "Lucida Console", "Lucida Fax", "Lucida Handwriting", "Lucida Sans",
    "Lucida Sans Typewriter", "Lucida Sans Unicode", "Magneto", "Maiandra GD", "Malgun Gothic", "Marlett",
    "Matura MT Script Capitals", "Microsoft Himalaya", "Microsoft JhengHei", "Microsoft JhengHei Light",
    "Microsoft JhengHei UI", "Microsoft JhengHei UI Light", "Microsoft New Tai Lue", "Microsoft PhagsPa",
    "Microsoft Sans Serif", "Microsoft Tai Le", "Microsoft Uighur", "Microsoft YaHei", "Microsoft YaHei Light",
    "Microsoft YaHei UI", "Microsoft YaHei UI Light", "Microsoft Yi Baiti", "MingLiU-ExtB", "MingLiU_HKSCS-ExtB",
    "Mistral", "Modern No. 20", "Mongolian Baiti", "Monotype Corsiva", "MS Gothic", "MS Outlook", "MS PGothic",
    "MS Reference Sans Serif", "MS Reference Specialty", "MS Sans Serif", "MS Serif", "MS UI Gothic", "MT Extra",
    "MV Boli", "Myanmar Text", "Niagara Engraved", "Niagara Solid", "Nirmala UI", "NSimSun", "OCR A Extended",
    "Old English Text MT", "Onyx", "Palace Script MT", "Palatino Linotype", "Papyrus", "Papyrus Condensed",
    "Parchment", "Perpetua", "Perpetua Titling MT", "Perpetua Titling MT Light", "Playbill", "PMingLiU-ExtB",
    "Poor Richard", "Pristina", "Rage Italic", "Ravie", "Rockwell", "Rockwell Condensed", "Rockwell Extra Bold",
    "Script MT Bold", "Segoe MDL2 Assets", "Segoe Print", "Segoe Script", "Segoe UI", "Segoe UI Black",
    "Segoe UI Emoji", "Segoe UI Historic", "Segoe UI Light", "Segoe UI Semibold", "Segoe UI Symbol",
    "Showcard Gothic", "SimSun", "SimSun-ExtB", "Sitka Banner", "Sitka Display", "Sitka Heading", "Sitka Small",
    "Sitka Subheading", "Sitka Text", "Snap ITC", "Stencil", "Sylfaen", "Symbol", "Tahoma", "Tempus Sans ITC",
    "Times", "Times New Roman", "Trebuchet MS", "Tw Cen MT", "Tw Cen MT Condensed",
    "Tw Cen MT Condensed Extra Bold", "Verdana", "Viner Hand ITC", "Vivaldi", "Vladimir Script", "Webdings",
    "Wide Latin", "Wingdings", "Wingdings 2", "Wingdings 3", "Yu Gothic", "Yu Gothic Light", "Yu Gothic Medium",
    "Yu Gothic UI", "Yu Gothic UI Light", "Yu Gothic UI Semibold", "宋体", "微软雅黑", "ＭＳ ゴシック", "ＭＳ Ｐゴシック",
)

#: Added to the list after SDK 0.76, for profiles made since.
FULL_FONTS = ("Copperplate Gothic Bold", "Dubai", "Dubai Light", "Dubai Medium")

#: Likewise, for a persona that claims Windows 11.
FULL_WINDOWS11_FONTS = (
    "MingLiU_MSCS-ExtB", "細明體_MSCS-ExtB", "Nirmala Text", "Nirmala Text Semilight", "Sans Serif Collection",
    "Segoe UI Variable Display Light", "Segoe UI Variable Small Light", "Segoe UI Variable Text Light",
    "Segoe UI Variable Text Semibold", "SimSun-ExtG",
)


def windows_font_list(platform_version=None, full=True):
    """The font list of a Windows persona that claims this UA-CH platformVersion (None = Windows 11). ``full`` False =
    the first list, for a profile made before the fonts above were added."""
    win11 = claims_windows11(platform_version)
    out = list(WINDOWS_FONTS) + (list(WINDOWS11_FACES) if win11 else [])
    return out + list(FULL_FONTS) + (list(FULL_WINDOWS11_FONTS) if win11 else []) if full else out


def _read_state(user_data_dir):
    try:
        with open(os.path.join(user_data_dir, PROFILE_STATE_FILE), encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return {}
    return s if isinstance(s, dict) else {}


def read_host_fonts(user_data_dir):
    """True when the folder carries the host-fonts marker."""
    return _read_state(user_data_dir).get(HOST_FONTS_KEY) is True


def reads_full_list(user_data_dir):
    """True when the folder shows the full list. No folder = a new launch, so it does."""
    return not user_data_dir or _read_state(user_data_dir).get(FULL_LIST_KEY) is True


def write_host_fonts(user_data_dir):
    """Mark a new folder, full list included, keeping any other keys in the file. Raises OSError on an unwritable folder."""
    s = _read_state(user_data_dir)
    if s.get(HOST_FONTS_KEY) is True:
        return
    s[HOST_FONTS_KEY] = s[FULL_LIST_KEY] = True
    with open(os.path.join(user_data_dir, PROFILE_STATE_FILE), "w", encoding="utf-8") as f:
        f.write(json.dumps(s, indent=1) + "\n")


def resolve_host_fonts(fp, user_data_dir, args=None, quiet=False, had_chrome_data=None, host_platform=None):
    """Remember the marker for a new folder (fail-soft) and say whether THIS launch shows the host's fonts.

    Call it before resolve_noise_per_profile / resolve_persona_schema, which write the same file, and before
    persona_schema is filled in. ``user_data_dir`` None = no folder: nothing is written, and the launch is new."""
    if is_fingerprint_passthrough(fp.get("fingerprint")):
        return False
    pinned = fp.get("persona_schema") not in (None, "") or schema_in_args(args) is not None
    if not user_data_dir:
        marked = not pinned
    else:
        marked = read_host_fonts(user_data_dir)
        if not marked and not pinned and is_new_profile_folder(user_data_dir, had_chrome_data):
            marked = True
            try:
                os.makedirs(user_data_dir, exist_ok=True)
                write_host_fonts(user_data_dir)
            except OSError as e:
                if not quiet:
                    sys.stderr.write(f"[clearcote] could not remember the font choice in {user_data_dir} (continuing): {e}\n")
    if not marked or (host_platform or sys.platform) != "win32":
        return False
    seed = fp.get("fingerprint")
    if seed is None or str(seed).strip() == "":
        return False  # no seed persona
    if fp.get("light_stealth") or fp.get("fingerprint_profile") is not None:
        return False
    if any(isinstance(a, str) and a.startswith("--fingerprint-profile=") for a in (args or ())):
        return False
    return persona_platform(fp) == "windows"


def add_host_fonts(fp, user_data_dir=None):
    """Put the folder's font list (None = no folder) on ``fp`` in place, keeping whatever a local profile directory
    already gave this seed (ensure_persona_fonts): those extra families are ones this persona may show when the host has them."""
    fonts = profile_fonts(fp["fingerprint_profile"]) if fp.get("fingerprint_profile") is not None else []
    have = {f.lower() for f in fonts}
    fonts += [f for f in windows_font_list(fp.get("platform_version"), reads_full_list(user_data_dir)) if f.lower() not in have]
    fp["fingerprint_profile"] = {"fonts": {"detected": fonts}}
