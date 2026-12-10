// What Google's seed switches ON in Chrome 159 (SC 358, 2026-12-10): navigator.globalPrivacyControl on 7 of 7 used
// Windows profiles. The SDK sends it for a 159+ engine with a Windows claim; the profile manager does the same.
import { describe, expect, it } from "vitest";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { chromeSeedEnableArgs, engineMajorFromExe, mergeFeatureFlags } from "../src/launchopts.js";

const GPC = "--enable-blink-features=GlobalPrivacyControl";

describe("chromeSeedEnableArgs", () => {
  it("goes out for 159+ with a Windows claim only", () => {
    expect(chromeSeedEnableArgs(159, "windows")).toEqual([GPC]);
    expect(chromeSeedEnableArgs(161, "Windows")).toEqual([GPC]);
    expect(chromeSeedEnableArgs(158, "windows")).toEqual([]);
    expect(chromeSeedEnableArgs(undefined, "windows")).toEqual([]);
    for (const p of ["macos", "linux", "android", undefined]) expect(chromeSeedEnableArgs(159, p)).toEqual([]);
  });
  it("leaves it to the caller's own args when they name it", () => {
    expect(chromeSeedEnableArgs(159, "windows", [GPC])).toEqual([]);
    expect(chromeSeedEnableArgs(159, "windows", ["--disable-blink-features=Foo,GlobalPrivacyControl"])).toEqual([]);
    expect(chromeSeedEnableArgs(159, "windows", ["--enable-blink-features=Foo"])).toEqual([GPC]);
  });
});

describe("mergeFeatureFlags with blink features", () => {
  it("keeps one --enable-blink-features with every name, since Chromium honours only the last", () => {
    expect(mergeFeatureFlags([GPC, "--lang=fi", "--enable-blink-features=Foo,GlobalPrivacyControl"])).toEqual(["--lang=fi", "--enable-blink-features=GlobalPrivacyControl,Foo"]);
    expect(mergeFeatureFlags(["--disable-blink-features=A", "--disable-blink-features=B"])).toEqual(["--disable-blink-features=A,B"]);
  });
});

describe("engineMajorFromExe", () => {
  it("reads the version file next to chrome.exe, then the cache folder name", () => {
    const d = mkdtempSync(path.join(os.tmpdir(), "cc-major-"));
    try {
      const a = path.join(d, "a"); mkdirSync(a);
      writeFileSync(path.join(a, "chrome.exe"), ""); writeFileSync(path.join(a, "159.0.8154.59.manifest"), "");
      expect(engineMajorFromExe(path.join(a, "chrome.exe"))).toBe(159);
      const b = path.join(d, "pro-158.0.8127.36-r72", "browser"); mkdirSync(b, { recursive: true });
      writeFileSync(path.join(b, "chrome.exe"), "");
      expect(engineMajorFromExe(path.join(b, "chrome.exe"))).toBe(158);
      const c = path.join(d, "v0.1.0-pre.26", "browser"); mkdirSync(c, { recursive: true });
      expect(engineMajorFromExe(path.join(c, "chrome"))).toBeUndefined();
      expect(engineMajorFromExe(undefined)).toBeUndefined();
    } finally {
      rmSync(d, { recursive: true, force: true });
    }
  });
});
