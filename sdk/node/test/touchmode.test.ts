import { describe, it, expect, afterEach } from "vitest";
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync, existsSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { resolveNoPersonaTouch, readNoPersonaTouch, isNewProfileFolder } from "../src/touchmode.js";
import { resolveNoisePerProfile, PROFILE_STATE_FILE } from "../src/noisemode.js";
import { resolvePersonaSchema } from "../src/schemamode.js";
import { fingerprintArgs } from "../src/fingerprint.js";

const dirs: string[] = [];
const fresh = () => { const d = mkdtempSync(join(tmpdir(), "cc-touch-")); dirs.push(d); return d; };
afterEach(() => { for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true }); });
const state = (d: string) => JSON.parse(readFileSync(join(d, PROFILE_STATE_FILE), "utf8"));
const chromeProfile = (d = fresh()) => { writeFileSync(join(d, "Local State"), "{}"); mkdirSync(join(d, "Default")); return d; };
const win = { fingerprint: "seed-1", platform: "windows" };
const q = { quiet: true };

/** What a launch from this folder would send, in the order index.ts resolves things. */
function launchArgs(fp: Record<string, unknown>, d: string | null, args: string[] = []): string[] {
  const o: Record<string, unknown> = { ...fp };
  if (resolveNoPersonaTouch(o, d, { args, quiet: true })) o.maxTouchPoints = 0;
  o.noisePerProfile = resolveNoisePerProfile(o.noisePerProfile as boolean | undefined, d, { supports: () => true, quiet: true });
  const ps = resolvePersonaSchema(o.personaSchema, d, { args, supports: () => true, quiet: true });
  if (ps !== undefined) o.personaSchema = ps;
  return fingerprintArgs(o);
}
const touchOf = (a: string[]) => a.filter((x) => x.startsWith("--fingerprint-max-touch-points="));

describe("resolveNoPersonaTouch", () => {
  it("a new folder is marked and a Windows seed launch gets 0 touch points, now and after the browser's first run", () => {
    const d = fresh();
    expect(touchOf(launchArgs(win, d))).toEqual(["--fingerprint-max-touch-points=0"]);
    expect(state(d)).toEqual({ noPersonaTouch: true, noise: "per-profile", schema: "10" });
    chromeProfile(d);
    expect(touchOf(launchArgs(win, d))).toEqual(["--fingerprint-max-touch-points=0"]);
  });

  it("a folder that does not exist yet is created and marked", () => {
    const d = join(fresh(), "new-profile");
    expect(resolveNoPersonaTouch(win, d, q)).toBe(true);
    expect(readNoPersonaTouch(d)).toBe(true);
  });

  it("the host's platform counts as the claim when none is given", () => {
    const d = fresh();
    expect(resolveNoPersonaTouch({ fingerprint: "s" }, d, q)).toBe(process.platform === "win32");
    expect(readNoPersonaTouch(d)).toBe(true);
  });

  it("existing folders are never marked and launch exactly as before", () => {
    const made8 = chromeProfile();
    writeFileSync(join(made8, PROFILE_STATE_FILE), JSON.stringify({ noise: "per-profile", schema: "8" }));
    const before070 = chromeProfile();
    const made9NoChromeData = fresh();  // SDK 0.72.5 wrote its state, the browser never ran
    writeFileSync(join(made9NoChromeData, PROFILE_STATE_FILE), JSON.stringify({ noise: "per-profile", schema: "9" }));
    const noiseOnly = fresh();  // SDK 0.70.5
    writeFileSync(join(noiseOnly, PROFILE_STATE_FILE), JSON.stringify({ noise: "per-site" }));
    for (const d of [made8, before070, made9NoChromeData, noiseOnly]) {
      expect(isNewProfileFolder(d)).toBe(false);
      expect(touchOf(launchArgs(win, d))).toEqual([]);
      expect(readNoPersonaTouch(d)).toBe(false);
      expect(touchOf(launchArgs(win, d))).toEqual([]);
    }
    expect(state(made8)).toEqual({ noise: "per-profile", schema: "8" });
  });

  it("a launch without a folder is left alone and writes nothing", () => {
    expect(resolveNoPersonaTouch(win, null, q)).toBe(false);
    expect(touchOf(launchArgs(win, null))).toEqual([]);
  });

  it("the caller's touch wins: maxTouchPoints, realComputer touch, or the switch in args", () => {
    const d = fresh();
    expect(touchOf(launchArgs({ ...win, maxTouchPoints: 5 }, d))).toEqual(["--fingerprint-max-touch-points=5"]);
    expect(readNoPersonaTouch(d)).toBe(true);  // marked anyway: a later launch without it gets 0
    expect(resolveNoPersonaTouch({ ...win, realComputer: true }, d, q)).toBe(false);
    expect(resolveNoPersonaTouch({ ...win, realComputer: { touch: true } }, d, q)).toBe(false);
    expect(resolveNoPersonaTouch({ ...win, realComputer: { screen: true } }, d, q)).toBe(true);
    expect(resolveNoPersonaTouch(win, d, { args: ["--fingerprint-max-touch-points=10"], quiet: true })).toBe(false);
    expect(resolveNoPersonaTouch(win, d, q)).toBe(true);
  });

  it("only a Windows claim with a seed persona: not macOS, Linux, Android, no seed, a captured profile or lightStealth", () => {
    const d = fresh();
    resolveNoPersonaTouch(win, d, q);
    for (const platform of ["macos", "linux", "android"]) expect(resolveNoPersonaTouch({ ...win, platform }, d, q)).toBe(false);
    expect(resolveNoPersonaTouch({ platform: "windows" }, d, q)).toBe(false);
    expect(resolveNoPersonaTouch({ ...win, fingerprintProfile: "p.json" }, d, q)).toBe(false);
    expect(resolveNoPersonaTouch({ ...win, lightStealth: true }, d, q)).toBe(false);
    expect(resolveNoPersonaTouch({ ...win, platform: " Windows " }, d, q)).toBe(true);
  });

  it("pass-through is left alone and writes nothing", () => {
    const d = fresh();
    expect(resolveNoPersonaTouch({ fingerprint: "off", platform: "windows" }, d, q)).toBe(false);
    expect(existsSync(join(d, PROFILE_STATE_FILE))).toBe(false);
  });

  it("keeps the other keys of clearcote.json", () => {
    const d = fresh();
    writeFileSync(join(d, PROFILE_STATE_FILE), JSON.stringify({ other: 1 }));
    expect(resolveNoPersonaTouch(win, d, q)).toBe(true);
    expect(state(d)).toEqual({ other: 1, noPersonaTouch: true });
  });
});
