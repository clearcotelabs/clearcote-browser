import { describe, it, expect, afterEach } from "vitest";
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { FULL_FONTS, FULL_WINDOWS11_FONTS, WINDOWS_FONTS, readHostFonts, resolveHostFonts, windowsFontList, withHostFonts } from "../src/hostfonts.js";
import { WINDOWS11_FACES } from "../src/profileauto.js";
import { resolveNoPersonaTouch } from "../src/touchmode.js";
import { resolveNoisePerProfile, PROFILE_STATE_FILE } from "../src/noisemode.js";
import { resolvePersonaSchema } from "../src/schemamode.js";
import { fingerprintArgs } from "../src/fingerprint.js";

// Same cases as the Python suite (tests/test_hostfonts.py) and HostFontsTests.cs.
const dirs: string[] = [];
const fresh = () => { const d = mkdtempSync(join(tmpdir(), "cc-fonts-")); dirs.push(d); return d; };
afterEach(() => { for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true }); });
const state = (d: string) => JSON.parse(readFileSync(join(d, PROFILE_STATE_FILE), "utf8"));
const usedByChrome = (d = fresh()) => { writeFileSync(join(d, "Local State"), "{}"); mkdirSync(join(d, "Default"), { recursive: true }); return d; };
const win = { fingerprint: "seed-1", platform: "windows" };
const ask = (fp: Record<string, unknown>, d: string | null, args?: string[], hostPlatform = "win32") =>
  resolveHostFonts(fp, d, { args, quiet: true, hostPlatform });

/** One launch, in the order index.ts resolves things. */
function launch(fp: Record<string, unknown>, d: string | null, args?: string[]): boolean {
  const on = ask(fp, d, args);
  resolveNoPersonaTouch(fp, d, { args, quiet: true });
  resolveNoisePerProfile(undefined, d, { supports: () => true, quiet: true });
  resolvePersonaSchema(fp.personaSchema, d, { args, supports: () => true, quiet: true });
  return on;
}

describe("resolveHostFonts", () => {
  it("marks a new folder and keeps its fonts after the browser's first run", () => {
    const d = join(fresh(), "new");
    expect(launch(win, d)).toBe(true);
    expect(state(d)).toEqual({ hostFonts: true, hostFontsFull: true, noPersonaTouch: true, noise: "per-profile", schema: "10" });
    usedByChrome(d);
    expect(launch(win, d)).toBe(true);
  });

  it.each([[null], [{ schema: "9" }], [{ noise: "per-profile", schema: "9", noPersonaTouch: true }]])("leaves a folder with a history alone (%j)", (s) => {
    const d = usedByChrome();
    if (s) writeFileSync(join(d, PROFILE_STATE_FILE), JSON.stringify(s));
    expect(launch(win, d)).toBe(false);
    expect(launch(win, d)).toBe(false);
    expect(readHostFonts(d)).toBe(false);
  });

  it("a launch without a folder is new", () => expect(ask(win, null)).toBe(true));
  it("seed 0 is a seed", () => expect(ask({ fingerprint: 0, platform: "windows" }, null)).toBe(true));

  it("a pinned schema keeps the earlier fonts, and the folder stays as it was made", () => {
    for (const [fp, args] of [[{ ...win, personaSchema: 9 }, undefined], [win, ["--fingerprint-schema=7"]]] as const) {
      expect(ask(fp, null, args as string[] | undefined)).toBe(false);
      const d = fresh();
      expect(launch(fp, d, args as string[] | undefined)).toBe(false);
      expect(launch(win, d)).toBe(false);
    }
  });

  it.each([
    [{ platform: "windows" }, undefined, "win32"],
    [{ fingerprint: " ", platform: "windows" }, undefined, "win32"],
    [{ fingerprint: "off" }, undefined, "win32"],
    [{ ...win, platform: "linux" }, undefined, "win32"],
    [{ ...win, platform: "android" }, undefined, "win32"],
    [{ ...win, lightStealth: true }, undefined, "win32"],
    [{ ...win, fingerprintProfile: { fonts: { detected: ["Mine"] } } }, undefined, "win32"],
    [win, ["--fingerprint-profile=x"], "win32"],
    [win, undefined, "linux"],
    [win, undefined, "darwin"],
  ])("leaves %j alone (args %j, host %s)", (fp, args, host) => {
    expect(ask(fp as Record<string, unknown>, null, args as string[] | undefined, host)).toBe(false);
  });
});

describe("the font list", () => {
  it("is the Windows + Office set, with the Windows 11 faces for a Windows 11 claim", () => {
    expect(new Set(WINDOWS_FONTS).size).toBe(WINDOWS_FONTS.length);
    expect(WINDOWS_FONTS.length).toBe(224);
    expect(WINDOWS_FONTS).not.toContain("Segoe UI Variable");
    for (const f of ["Agency FB", "Century Gothic", "MS Outlook", "Calibri", "Leelawadee", "Microsoft Uighur"]) expect(WINDOWS_FONTS).toContain(f);
    const first = [...WINDOWS_FONTS, ...WINDOWS11_FACES];
    for (const v of [undefined, "", "19.0.0"]) {
      expect(windowsFontList(v, false)).toEqual(first);
      expect(windowsFontList(v)).toEqual([...first, ...FULL_FONTS, ...FULL_WINDOWS11_FONTS]);
    }
    expect(windowsFontList("10.0.0", false)).toEqual([...WINDOWS_FONTS]);
    expect(windowsFontList("10.0.0")).toEqual([...WINDOWS_FONTS, ...FULL_FONTS]);
    expect(new Set(windowsFontList().map((f) => f.toLowerCase())).size).toBe(242);
    expect(windowsFontList()).toHaveLength(242);
    // What genuine Chrome showed and the first list hid on the same PC (2026-12-17).
    for (const f of ["Sans Serif Collection", "Nirmala Text", "SimSun-ExtG", "MingLiU_MSCS-ExtB", "細明體_MSCS-ExtB"]) expect(windowsFontList()).toContain(f);
  });

  // SDK 0.75 and 0.76 marked a new folder hostFonts only: its fonts must not change under the user.
  it("a folder from the first list keeps it", () => {
    const fonts = (d: string | null) => (withHostFonts(win, true, d) as unknown as { fingerprintProfile: { fonts: { detected: string[] } } }).fingerprintProfile.fonts.detected;
    const old = usedByChrome();
    writeFileSync(join(old, PROFILE_STATE_FILE), JSON.stringify({ hostFonts: true, noise: "per-profile", schema: "9" }));
    expect(launch(win, old)).toBe(true);
    expect(state(old)).not.toHaveProperty("hostFontsFull");
    expect(fonts(old)).toEqual(windowsFontList(undefined, false));
    const made = join(fresh(), "new");
    expect(launch(win, made)).toBe(true);
    expect(fonts(made)).toEqual(windowsFontList());
    expect(fonts(null)).toEqual(windowsFontList());
  });

  it("matches the Python and .NET lists", () => {
    const list = (path: string, start: string, end: string) => {
      const t = readFileSync(join(__dirname, path), "utf8"); const i = t.indexOf(start);
      return [...t.slice(i, t.indexOf(end, i)).matchAll(/"([^"]+)"/g)].map((m) => m[1]);
    };
    expect(list("../../python/clearcote/_hostfonts.py", "WINDOWS_FONTS = (", "\n)")).toEqual([...WINDOWS_FONTS]);
    expect(list("../../dotnet/src/Clearcote/HostFonts.cs", "WindowsFonts = new[]", "};")).toEqual([...WINDOWS_FONTS]);
    expect(list("../../python/clearcote/_hostfonts.py", "FULL_FONTS = (", ")\n")).toEqual([...FULL_FONTS]);
    expect(list("../../dotnet/src/Clearcote/HostFonts.cs", "FullFonts = new[]", "};")).toEqual([...FULL_FONTS]);
    expect(list("../../python/clearcote/_hostfonts.py", "FULL_WINDOWS11_FONTS = (", "\n)")).toEqual([...FULL_WINDOWS11_FONTS]);
    expect(list("../../dotnet/src/Clearcote/HostFonts.cs", "FullWindows11Fonts = new[]", "};")).toEqual([...FULL_WINDOWS11_FONTS]);
  });

  it("goes to the engine only, and changes no other switch", () => {
    expect(withHostFonts(win, false, null)).toBe(win);
    const on = fingerprintArgs(withHostFonts(win, true, null));
    const p = on.filter((a) => a.startsWith("--fingerprint-profile="));
    expect(p).toHaveLength(1);
    expect(JSON.parse(gunzipSync(Buffer.from(p[0].slice(22), "base64")).toString("utf8"))).toEqual({ fonts: { detected: windowsFontList() } });
    expect(on.filter((a) => !a.startsWith("--fingerprint-profile="))).toEqual(fingerprintArgs(win));
    expect(win).not.toHaveProperty("fingerprintProfile");
  });
});
