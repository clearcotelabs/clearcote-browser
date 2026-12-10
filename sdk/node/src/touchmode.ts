// No touch screen on NEW profile folders with a Windows claim; profiles that already have a history keep their touch.
//
// Measured 2026-12-10 (SESSION-CONTEXT 358): a persona that draws touch reports 10 touch points, but the engine (r73)
// never sends a touch event (9 of 9), which a detection page flags every time; 0 touch points removed the flag. About
// 6 in 300 new Windows personas draw touch (all with a laptop GPU). Switching an EXISTING profile would change its
// navigator.maxTouchPoints under the user, so the choice is made once per folder, at the same "new folder" moment as
// the persona schema and the noise mode, and remembered in <userDataDir>/clearcote.json (key "noPersonaTouch"):
//   - new folder (missing, empty, or no Chrome data yet, and nothing remembered by an earlier SDK): marked.
//   - any other folder: never marked, so it launches exactly as before.
// A launch from a marked folder sends --fingerprint-max-touch-points=0 when it claims Windows with a seed persona and
// the caller has not decided touch: no maxTouchPoints, no realComputer touch, no --fingerprint-max-touch-points in
// args, no fingerprintProfile (a captured device brings its own touch) and no lightStealth (which sets 0 itself).
// Launches without a folder (launch()'s throwaway profile, serve() without a folder) are left alone: a seed is an
// identity a caller may reuse across launches, and there is nowhere to remember when it was first used. A
// pass-through launch (fingerprint: "off") is left alone. The real fix (the engine sends touch events) is r74.
// The Profile Manager does the same for its new Windows profiles (noPersonaTouch). Python (_touchmode.py) and .NET
// (TouchMode.cs) match this file.

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { PROFILE_STATE_FILE, hasChromeData, readNoiseMode } from "./noisemode.js";
import { readSchema } from "./schemamode.js";
import { personaPlatform, isFingerprintPassthrough } from "./fingerprint.js";
import { realComputerParts } from "./realcomputer.js";

export const NO_TOUCH_KEY = "noPersonaTouch";
const TOUCH_SWITCH = "--fingerprint-max-touch-points=";

/** True when the folder carries the no-touch marker. */
export function readNoPersonaTouch(userDataDir: string): boolean {
  try {
    const s = JSON.parse(readFileSync(join(userDataDir, PROFILE_STATE_FILE), "utf8"));
    return !!s && typeof s === "object" && s[NO_TOUCH_KEY] === true;
  } catch {
    return false;
  }
}

/** Mark the folder, keeping any other keys in the file. Throws on an unwritable folder. */
export function writeNoPersonaTouch(userDataDir: string): void {
  const file = join(userDataDir, PROFILE_STATE_FILE);
  let s: Record<string, unknown> = {};
  try {
    const cur = JSON.parse(readFileSync(file, "utf8"));
    if (cur && typeof cur === "object" && !Array.isArray(cur)) s = cur;
  } catch { /* missing or unreadable: start over */ }
  if (s[NO_TOUCH_KEY] === true) return;
  s[NO_TOUCH_KEY] = true;
  writeFileSync(file, JSON.stringify(s, null, 1) + "\n", "utf8");
}

/** A folder no SDK and no browser has used yet. Must be asked BEFORE the noise mode and schema are remembered. */
export function isNewProfileFolder(userDataDir: string): boolean {
  return readNoiseMode(userDataDir) === null && readSchema(userDataDir) === null && !hasChromeData(userDataDir);
}

/** True when the caller decided touch for this launch. */
export function callerSetTouch(fp: Record<string, unknown>, args: readonly string[] | undefined): boolean {
  const v = fp.maxTouchPoints;
  if (v !== undefined && v !== null && v !== "") return true;
  if (realComputerParts(fp.realComputer).touch) return true;
  return (args ?? []).some((a) => typeof a === "string" && a.startsWith(TOUCH_SWITCH));
}

/**
 * Remember the no-touch marker for a new folder (fail-soft) and say whether THIS launch gets 0 touch points. Call it
 * before resolveNoisePerProfile / resolvePersonaSchema, which write the same file. `userDataDir` null = no folder:
 * nothing is written and the launch is left alone.
 */
export function resolveNoPersonaTouch(
  fp: Record<string, unknown>,
  userDataDir: string | null,
  o: { args?: readonly string[]; quiet?: boolean } = {},
): boolean {
  if (!userDataDir || isFingerprintPassthrough(fp.fingerprint)) return false;
  let marked = readNoPersonaTouch(userDataDir);
  if (!marked && isNewProfileFolder(userDataDir)) {
    marked = true;
    try {
      mkdirSync(userDataDir, { recursive: true });
      writeNoPersonaTouch(userDataDir);
    } catch (e) {
      if (!o.quiet) process.stderr.write(`[clearcote] could not remember the touch choice in ${userDataDir} (continuing): ${String(e)}\n`);
    }
  }
  if (!marked) return false;
  const seed = fp.fingerprint;
  if (seed === undefined || seed === null || String(seed).trim() === "") return false;  // no seed persona
  if (fp.lightStealth || fp.fingerprintProfile) return false;
  if (personaPlatform(fp as { platform?: string; fingerprint?: unknown }) !== "windows") return false;
  return !callerSetTouch(fp, o.args);
}
