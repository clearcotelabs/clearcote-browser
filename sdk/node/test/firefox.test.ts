import { afterEach, beforeEach, describe, expect, it } from "vitest";
import http from "node:http";
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import * as fx from "../src/firefox.js";
import { API_KEY, startFakeCloud } from "./helpers/fake-cloud.js";
import { launch, launchPersistentContext } from "../src/index.js";

let dir: string;
beforeEach(() => { dir = mkdtempSync(path.join(os.tmpdir(), "cc-fx-")); });
afterEach(() => { rmSync(dir, { recursive: true, force: true }); delete process.env[fx.PERSONA_API_ENV]; });

describe("options", () => {
  it("picks the browser by name", () => {
    expect(fx.wantsFirefox({})).toBe(false);
    expect(fx.wantsFirefox({ browser: "chrome" })).toBe(false);
    expect(fx.wantsFirefox({ browser: "firefox" })).toBe(true);
    expect(() => fx.wantsFirefox({ browser: "safari" })).toThrow(/chrome/);
  });
  it("in the cloud: asks for it, and ends the session it cannot join", async () => {
    const api = await startFakeCloud();
    api.connectUrl = "ws://127.0.0.1:9/v1/connect/x"; // nobody there: the session must not be left running
    try {
      const o = { cloud: true, browser: "firefox", apiKey: API_KEY, apiUrl: api.url, timeout: 3000, fingerprint: "a", humanize: false, acceptLanguage: "de-DE", widevine: false };
      await expect(launch(o as never)).rejects.toThrow(/connect|ECONNREFUSED/i);
      expect(api.log.find((r) => r.method === "POST")?.body).toEqual({ browser: "firefox", fingerprint: "a", humanize: false, locale: "de-DE" });
      expect(api.log.filter((r) => r.method === "DELETE")).toHaveLength(1);
    } finally {
      await api.close();
    }
  });
  it("in the cloud: refuses what only the SDK can know, and cloud profiles", async () => {
    for (const [bad, name] of [[{ showCursor: true }, /showCursor/], [{ humanize: { preset: "careful" } }, /humanize/], [{ args: ["--x"] }, /args/]] as const) {
      await expect(launch({ cloud: true, browser: "firefox", apiKey: "k", apiUrl: "http://127.0.0.1:9", ...bad } as never)).rejects.toThrow(name);
    }
    await expect(launchPersistentContext({ cloud: true, browser: "firefox", profile: "x" } as never)).rejects.toThrow(/cloud profiles/);
    await expect(launchPersistentContext("x", { cloud: true, browser: "firefox" } as never)).rejects.toThrow(/cloud profiles/);
  });
  it("names every option it cannot honour, and none that is off anyway", () => {
    expect(() => fx.checkOptions({ browser: "firefox", args: ["--x"], widevine: true, nonsense: 1 })).toThrow(/args \(.*nonsense; widevine \(/s);
    expect(() => fx.checkOptions({ browser: "firefox", widevine: false, cloud: false, apiKey: "x", headless: false })).not.toThrow();
    expect(() => fx.checkOptions({ browser: "firefox", cloud: true })).toThrow(/cloud/);
    expect(() => fx.checkOptions({ browser: "firefox", platform: "macos" })).toThrow(/windows/);
    expect(() => fx.checkOptions({ browser: "firefox", fingerprint: "off" })).toThrow(/always has/);
  });
  it("takes context options for a saved profile only", () => {
    expect(() => fx.checkOptions({ colorScheme: "dark" }, true)).not.toThrow();
    expect(() => fx.checkOptions({ colorScheme: "dark" })).toThrow(/colorScheme/);
  });
  it("reaches launch() before anything is started", async () => {
    await expect(launch({ browser: "firefox", args: ["--x"] } as never)).rejects.toThrow(/does not support: args/);
    await expect(launchPersistentContext(dir, { browser: "firefox", locale: "de" } as never)).rejects.toThrow(/use acceptLanguage/);
  });
});

it("proxies: HTTP with a login, SOCKS without", () => {
  expect(fx.proxyForPlaywright("http://u:p@h:1")).toMatchObject({ server: "http://h:1", username: "u", password: "p" });
  expect(fx.proxyForPlaywright("socks5h://h:1")).toMatchObject({ server: "socks5://h:1" });
  expect(() => fx.proxyForPlaywright("socks5://u:p@h:1")).toThrow(/cannot log in/);
  expect(fx.proxyForPlaywright(undefined)).toBeNull();
});

it("language and position", () => {
  expect(fx.splitLanguage("de")).toEqual({ language: "de", region: "DE" });
  expect(fx.splitLanguage("de-DE,en")).toMatchObject({ language: "de", region: "DE", all: "de-DE, en" });
  expect(fx.splitLocation("1,2")).toEqual({ latitude: 1, longitude: 2, accuracy: 5000 });
  for (const bad of ["", "1", "1,", "91,0"]) expect(() => fx.splitLocation(bad)).toThrow(/latitude/);
});

it("the settings travel whole, without Clearcote's secrets", () => {
  const config = { a: "é".repeat(3000) };
  const env = fx.configEnv(config, { PATH: "x", CLEARCOTE_LICENSE_KEY: "s", CLEARCOTE_RUN_TOKEN: "t", CLEARCOTE_CONFIG_9: "old" });
  const parts = Object.keys(env).filter((k) => k.startsWith("CLEARCOTE_"));
  expect(env.PATH).toBe("x");
  expect(JSON.parse(parts.map((_, i) => env[`CLEARCOTE_CONFIG_${i + 1}`]).join(""))).toEqual(config);
});

describe("saved profiles", () => {
  it("keep their fingerprint and refuse another one, a damaged file and a Chrome folder", () => {
    expect(fx.openProfile(dir).kept).toBeNull();
    writeFileSync(path.join(dir, fx.PROFILE_FILE), JSON.stringify({ v: 1, seed: "a", pool: "p", gpu: "intel" }));
    expect(fx.openProfile(dir, "a").kept?.pool).toBe("p");
    expect(() => fx.openProfile(dir, "b")).toThrow(/another fingerprint/);
    writeFileSync(path.join(dir, fx.PROFILE_FILE), "{");
    expect(() => fx.openProfile(dir)).toThrow(/damaged/);
    const chrome = path.join(dir, "c");
    mkdirSync(path.join(chrome, "Default"), { recursive: true });
    expect(() => fx.openProfile(chrome)).toThrow(/Chrome profile/);
  });
  it("a seed the service cannot take is hashed, and no seed is a new one", () => {
    expect(fx.seedFor(42)).toBe("42");
    expect(fx.seedFor("two words")).toMatch(/^[0-9a-f]{64}$/);
    expect(fx.seedFor()).not.toBe(fx.seedFor());
  });
});

describe("the fingerprint service", () => {
  const ask = { token: "t", seed: "s", version: "162.0", lang: "en-US", gpu: "intel" };
  const good = { config: { "navigator.userAgent": "Firefox/162.0" }, prefs: {}, viewport: { width: 1, height: 1 }, pool: "p" };
  const serve = (status: number, body: unknown) => new Promise<{ url: string; close: () => void }>((ok) => {
    const s = http.createServer((_q, r) => r.writeHead(status).end(JSON.stringify(body)));
    s.listen(0, "127.0.0.1", () => ok({ url: `http://127.0.0.1:${(s.address() as { port: number }).port}`, close: () => s.close() }));
  });
  it("tries the next host when one fails, stops at a refusal, and takes no other version", async () => {
    const down = await serve(500, {}), ok = await serve(200, good), no = await serve(403, { error: "pro only" });
    const old = await serve(200, { ...good, config: { "navigator.userAgent": "Firefox/161.0" } });
    const via = (...h: { url: string }[]) => { process.env[fx.PERSONA_API_ENV] = h.map((x) => x.url).join(","); return fx.fetchFirefoxPersona(ask); };
    expect((await via(down, ok)).pool).toBe("p");
    await expect(via(no, ok)).rejects.toThrow(/pro only/);
    await expect(via(old)).rejects.toThrow(/unusable/);
    for (const s of [down, ok, no, old]) s.close();
  });
});

it("keeps nothing in a folder it refused", () => {
  expect(existsSync(path.join(dir, fx.PROFILE_FILE))).toBe(false);
});

it("an installed Firefox build is found again, without Chrome's files", async () => {
  const { cachedBinary } = await import("../src/download.js");
  const { createHash } = await import("node:crypto");
  mkdirSync(path.join(dir, "browser", "clearcote"), { recursive: true });
  for (const f of ["clearcote.exe", "xul.dll"]) writeFileSync(path.join(dir, "browser", "clearcote", f), f);
  writeFileSync(path.join(dir, ".verified"), "x");
  const hashes = Object.fromEntries(["clearcote.exe", "xul.dll"].map((f) => [f, createHash("sha256").update(f).digest("hex")]));
  const find = () => cachedBinary(dir, "clearcote.exe", true, false, undefined, { binary: "clearcote.exe", binarySha256: hashes["clearcote.exe"], hashes });
  expect(find()).toMatch(/clearcote\.exe$/);
  writeFileSync(path.join(dir, "browser", "clearcote", "xul.dll"), "edited!");
  expect(find()).toBeNull();
  rmSync(path.join(dir, "browser", "clearcote", "xul.dll"));
  expect(find()).toBeNull();
});
