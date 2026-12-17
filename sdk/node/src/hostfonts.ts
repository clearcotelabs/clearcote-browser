// Windows persona on a Windows host: the page sees the Microsoft fonts this PC really has.
//
// A seeded Windows persona used to get a font set of its own (drawn with the seed, or from a local profile directory),
// which could leave out fonts the host has (SESSION-CONTEXT 363).
// Listing every font Windows and Office install follows the PC, and it can never over-claim: the engine shows a
// font only when it is in the list AND installed, so a PC without Office still shows none.
// The cost: profiles on one PC now share one font set, as several browsers on one real PC do.
//
// Fonts of an EXISTING profile must not change under the user, so the choice is made once per folder, at the same "new
// folder" moment as the touch choice, and remembered in <user data dir>/clearcote.json (key "hostFonts"):
//   - new folder (missing, empty, or no Chrome data yet, and nothing remembered by an earlier SDK): marked.
//   - any other folder: never marked, so it launches exactly as before.
//   - a launch without a folder is new by definition, as for the persona schema.
// The list grew after SDK 0.76: FULL_FONTS and FULL_WINDOWS11_FONTS hold fonts that genuine Chrome shows on the same PC and
// the first list left out. The same rule holds: a new folder also gets the key "hostFontsFull", and a folder marked without
// it keeps the first list.
// Left alone: a caller's own profile, light stealth, pass-through, no seed, a persona that does not claim Windows, a host
// that is not Windows (its fonts are stand-ins), and a new launch that pins the persona schema (the caller asks for a
// known earlier identity).
//
// Python (_hostfonts.py) and .NET (HostFonts.cs) match this file.

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { PROFILE_STATE_FILE } from "./noisemode.js";
import { schemaInArgs } from "./schemamode.js";
import { isNewProfileFolder } from "./touchmode.js";
import { WINDOWS11_FACES } from "./profileauto.js";
import { personaPlatform, isFingerprintPassthrough } from "./fingerprint.js";

export const HOST_FONTS_KEY = "hostFonts";
export const FULL_LIST_KEY = "hostFontsFull";

/** Every family Windows 10/11 and Microsoft Office install, less WINDOWS11_FACES (added for a Windows 11 claim).
 * The bare "Segoe UI Variable" is absent on purpose: genuine Chrome on Windows 11 reports it missing. */
export const WINDOWS_FONTS: readonly string[] = [
  "Agency FB", "Algerian", "Arial", "Arial Black", "Arial Narrow", "Arial Rounded MT Bold", "Bahnschrift",
  "Bahnschrift Light", "Bahnschrift SemiBold", "Bahnschrift SemiLight", "Baskerville Old Face", "Bauhaus 93",
  "Bell MT", "Berlin Sans FB", "Bernard MT Condensed", "Blackadder ITC", "Bodoni MT", "Bodoni MT Black",
  "Bodoni MT Condensed", "Bodoni MT Poster Compressed", "Book Antiqua", "Bookman Old Style", "Bookshelf Symbol 7",
  "Bradley Hand ITC", "Britannic Bold", "Broadway", "Brush Script MT", "Calibri", "Calibri Light", "Californian FB",
  "Calisto MT", "Cambria", "Cambria Math", "Candara", "Candara Light", "Cascadia Code", "Cascadia Mono",
  "Castellar", "Centaur", "Century", "Century Gothic", "Century Schoolbook", "Chiller", "Colonna MT",
  "Comic Sans MS", "Consolas", "Constantia", "Cooper Black", "Copperplate Gothic", "Copperplate Gothic Light",
  "Corbel", "Corbel Light", "Courier", "Courier New", "Curlz MT", "Ebrima", "Edwardian Script ITC", "Elephant",
  "Engravers MT", "Eras Bold ITC", "Eras Demi ITC", "Eras Light ITC", "Eras Medium ITC", "Felix Titling",
  "Footlight MT Light", "Forte", "Franklin Gothic", "Franklin Gothic Book", "Franklin Gothic Demi",
  "Franklin Gothic Demi Cond", "Franklin Gothic Heavy", "Franklin Gothic Medium", "Franklin Gothic Medium Cond",
  "Freestyle Script", "French Script MT", "Gabriola", "Gadugi", "Garamond", "Georgia", "Gigi", "Gill Sans MT",
  "Gill Sans MT Condensed", "Gill Sans MT Ext Condensed Bold", "Gill Sans Ultra Bold",
  "Gill Sans Ultra Bold Condensed", "Gloucester MT Extra Condensed", "Goudy Old Style", "Goudy Stout",
  "Haettenschweiler", "Harlow Solid Italic", "Harrington", "High Tower Text", "HoloLens MDL2 Assets", "Impact",
  "Imprint MT Shadow", "Informal Roman", "Ink Free", "Javanese Text", "Jokerman", "Juice ITC", "Kristen ITC",
  "Kunstler Script", "Leelawadee", "Leelawadee UI", "Lucida Bright", "Lucida Calligraphy", "Lucida Console",
  "Lucida Fax", "Lucida Handwriting", "Lucida Sans", "Lucida Sans Typewriter", "Lucida Sans Unicode", "Magneto",
  "Maiandra GD", "Malgun Gothic", "Marlett", "Matura MT Script Capitals", "Microsoft Himalaya",
  "Microsoft JhengHei", "Microsoft JhengHei Light", "Microsoft JhengHei UI", "Microsoft JhengHei UI Light",
  "Microsoft New Tai Lue", "Microsoft PhagsPa", "Microsoft Sans Serif", "Microsoft Tai Le", "Microsoft Uighur",
  "Microsoft YaHei", "Microsoft YaHei Light", "Microsoft YaHei UI", "Microsoft YaHei UI Light",
  "Microsoft Yi Baiti", "MingLiU-ExtB", "MingLiU_HKSCS-ExtB", "Mistral", "Modern No. 20", "Mongolian Baiti",
  "Monotype Corsiva", "MS Gothic", "MS Outlook", "MS PGothic", "MS Reference Sans Serif", "MS Reference Specialty",
  "MS Sans Serif", "MS Serif", "MS UI Gothic", "MT Extra", "MV Boli", "Myanmar Text", "Niagara Engraved",
  "Niagara Solid", "Nirmala UI", "NSimSun", "OCR A Extended", "Old English Text MT", "Onyx", "Palace Script MT",
  "Palatino Linotype", "Papyrus", "Papyrus Condensed", "Parchment", "Perpetua", "Perpetua Titling MT",
  "Perpetua Titling MT Light", "Playbill", "PMingLiU-ExtB", "Poor Richard", "Pristina", "Rage Italic", "Ravie",
  "Rockwell", "Rockwell Condensed", "Rockwell Extra Bold", "Script MT Bold", "Segoe MDL2 Assets", "Segoe Print",
  "Segoe Script", "Segoe UI", "Segoe UI Black", "Segoe UI Emoji", "Segoe UI Historic", "Segoe UI Light",
  "Segoe UI Semibold", "Segoe UI Symbol", "Showcard Gothic", "SimSun", "SimSun-ExtB", "Sitka Banner",
  "Sitka Display", "Sitka Heading", "Sitka Small", "Sitka Subheading", "Sitka Text", "Snap ITC", "Stencil",
  "Sylfaen", "Symbol", "Tahoma", "Tempus Sans ITC", "Times", "Times New Roman", "Trebuchet MS", "Tw Cen MT",
  "Tw Cen MT Condensed", "Tw Cen MT Condensed Extra Bold", "Verdana", "Viner Hand ITC", "Vivaldi",
  "Vladimir Script", "Webdings", "Wide Latin", "Wingdings", "Wingdings 2", "Wingdings 3", "Yu Gothic",
  "Yu Gothic Light", "Yu Gothic Medium", "Yu Gothic UI", "Yu Gothic UI Light", "Yu Gothic UI Semibold", "宋体",
  "微软雅黑", "ＭＳ ゴシック", "ＭＳ Ｐゴシック",
];

/** Added to the list after SDK 0.76, for profiles made since. */
export const FULL_FONTS: readonly string[] = ["Copperplate Gothic Bold", "Dubai", "Dubai Light", "Dubai Medium"];

/** Likewise, for a persona that claims Windows 11. */
export const FULL_WINDOWS11_FONTS: readonly string[] = [
  "MingLiU_MSCS-ExtB", "細明體_MSCS-ExtB", "Nirmala Text", "Nirmala Text Semilight", "Sans Serif Collection",
  "Segoe UI Variable Display Light", "Segoe UI Variable Small Light", "Segoe UI Variable Text Light",
  "Segoe UI Variable Text Semibold", "SimSun-ExtG",
];

/** The font list of a Windows persona that claims this UA-CH platformVersion (unset = Windows 11). `full` false = the
 * first list, for a profile made before the fonts above were added. */
export function windowsFontList(platformVersion?: unknown, full = true): string[] {
  const v = platformVersion === undefined || platformVersion === null ? "" : String(platformVersion).trim();
  const win11 = v === "" || (/^\d+$/.test(v.split(".")[0]) && Number(v.split(".")[0]) >= 13);
  return [
    ...WINDOWS_FONTS, ...(win11 ? WINDOWS11_FACES : []),
    ...(full ? FULL_FONTS : []), ...(full && win11 ? FULL_WINDOWS11_FONTS : []),
  ];
}

function readState(userDataDir: string): Record<string, unknown> {
  try {
    const s = JSON.parse(readFileSync(join(userDataDir, PROFILE_STATE_FILE), "utf8"));
    return s && typeof s === "object" && !Array.isArray(s) ? s : {};
  } catch {
    return {};
  }
}

/** True when the folder carries the host-fonts marker. */
export function readHostFonts(userDataDir: string): boolean {
  return readState(userDataDir)[HOST_FONTS_KEY] === true;
}

/** True when the folder shows the full list. No folder = a new launch, so it does. */
export function readsFullList(userDataDir: string | null): boolean {
  return !userDataDir || readState(userDataDir)[FULL_LIST_KEY] === true;
}

/** Mark a new folder, full list included, keeping any other keys in the file. Throws on an unwritable folder. */
export function writeHostFonts(userDataDir: string): void {
  const s = readState(userDataDir);
  if (s[HOST_FONTS_KEY] === true) return;
  s[HOST_FONTS_KEY] = true;
  s[FULL_LIST_KEY] = true;
  writeFileSync(join(userDataDir, PROFILE_STATE_FILE), JSON.stringify(s, null, 1) + "\n", "utf8");
}

/**
 * Remember the marker for a new folder (fail-soft) and say whether THIS launch shows the host's fonts. Call it before
 * resolveNoisePerProfile / resolvePersonaSchema, which write the same file, and before personaSchema is filled in.
 * `userDataDir` null = no folder: nothing is written, and the launch is new.
 */
export function resolveHostFonts(
  fp: Record<string, unknown>,
  userDataDir: string | null,
  o: { args?: readonly string[]; quiet?: boolean; hostPlatform?: string } = {},
): boolean {
  if (isFingerprintPassthrough(fp.fingerprint)) return false;
  const ps = fp.personaSchema;
  const pinned = (ps !== undefined && ps !== null && ps !== "") || schemaInArgs(o.args) !== null;
  let marked: boolean;
  if (!userDataDir) {
    marked = !pinned;
  } else {
    marked = readHostFonts(userDataDir);
    if (!marked && !pinned && isNewProfileFolder(userDataDir)) {
      marked = true;
      try {
        mkdirSync(userDataDir, { recursive: true });
        writeHostFonts(userDataDir);
      } catch (e) {
        if (!o.quiet) process.stderr.write(`[clearcote] could not remember the font choice in ${userDataDir} (continuing): ${String(e)}\n`);
      }
    }
  }
  if (!marked || (o.hostPlatform ?? process.platform) !== "win32") return false;
  const seed = fp.fingerprint;
  if (seed === undefined || seed === null || String(seed).trim() === "") return false;  // no seed persona
  if (fp.lightStealth || (fp.fingerprintProfile !== undefined && fp.fingerprintProfile !== null)) return false;
  if ((o.args ?? []).some((a) => typeof a === "string" && a.startsWith("--fingerprint-profile="))) return false;
  return personaPlatform(fp as { platform?: string; fingerprint?: unknown }) === "windows";
}

/** `fp` with the folder's font list (null = no folder) when `on`. Applied to the engine arguments only, after the
 * coherence warnings: those judge what the caller asked for, and a font list the SDK added is not a captured profile. */
export function withHostFonts<T extends object>(fp: T, on: boolean, userDataDir: string | null): T {
  if (!on) return fp;
  const version = (fp as { platformVersion?: unknown }).platformVersion;
  return { ...fp, fingerprintProfile: { fonts: { detected: windowsFontList(version, readsFullList(userDataDir)) } } };
}
