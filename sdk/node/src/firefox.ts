// launch({ browser: "firefox" }): the Firefox-based Clearcote, for Pro licences, on Windows x64. The Python SDK's
// _firefox.py is the same thing; a saved profile made by one opens in the other.
//
// It shares the package, the licence key and the seat count with the Chrome build and nothing else: its own download,
// its own fingerprint request, and Playwright's Firefox client. Every option is either honoured or refused by name.
// The launch stops when the fingerprint service does not answer: a browser without a fingerprint would show this
// machine's own values.

import { execFile } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { firefox, type Browser, type BrowserContext, type BrowserContextOptions, type LaunchOptions as PlaywrightLaunchOptions } from "playwright-core";
import { cachedBinary, defaultCacheRoot, fetchAndVerify, type ResolvedRelease } from "./download.js";
import { cleanAcceptLanguage } from "./fingerprint.js";
import { applyGeoipMode, COUNTRY_LANG, geoipMode, type GeoFillable } from "./geoip.js";
import { acquireLease, LicenseError, licenseUserAgent, proLookupRoute, resolveLicenseKey, withPrimaryFallback, writeFileAtomic, type LeaseSession, type LicenseOptions } from "./license.js";
import type { CloudLaunchOptions } from "./cloud.js";
import { proxiedRequest, toProxySpec, type ProxySpec } from "./net.js";
import { DEFAULT_HOSTS, PersonaServiceError } from "./persona.js";
import { gpuVendorClass } from "./profilelib.js";
import { verifyProManifest, type ProManifestMeta } from "./promanifest.js";

export const PRODUCT = "clearcote-firefox";
export const PERSONA_API_ENV = "CLEARCOTE_FIREFOX_PERSONA_API"; // comma-separated base URLs; tests and self-hosting
export const BINARY_ENV = "CLEARCOTE_FIREFOX_BINARY";
/** In the profile folder: which fingerprint the cookies in it belong to. */
export const PROFILE_FILE = "clearcote-firefox.json";
const CONFIG_ENV = "CLEARCOTE_CONFIG_";

type ProxyOption = string | { server?: string; username?: string; password?: string; bypass?: string };

/** What `launch({ browser: "firefox" })` takes. Any other option is refused by name. */
export interface FirefoxLaunchOptions
  extends Pick<PlaywrightLaunchOptions, "timeout" | "slowMo" | "env" | "downloadsPath" | "tracesDir" | "artifactsDir" | "firefoxUserPrefs" | "handleSIGINT" | "handleSIGTERM" | "handleSIGHUP" | "headless">,
    Pick<LicenseOptions, "licenseKey" | "licenseApiBase"> {
  browser: "firefox";
  /** A fixed fingerprint: the same value gives the same computer. Left out: a new one every launch. */
  fingerprint?: string | number;
  platform?: "windows";
  gpuVendor?: string;
  timezone?: string;
  acceptLanguage?: string;
  /** "latitude,longitude[,accuracy in metres]" */
  location?: string;
  /** Without a proxy only: behind one, pages get no WebRTC address at all. */
  webrtcIp?: string;
  geoip?: boolean;
  /** Default true: the mouse moves like a person's. */
  humanize?: boolean;
  /** Default false: a red marker that follows the mouse, for watching a run. Pages cannot see it. */
  showCursor?: boolean;
  proxy?: ProxyOption;
  quiet?: boolean;
  version?: string;
  cacheDir?: string;
  executablePath?: string;
  licenseThroughProxy?: boolean;
  /** `launch()` only: run it on a cloud browser. Then the options are those of a cloud session. */
  cloud?: CloudLaunchOptions["cloud"];
}

const CONTEXT_KEYS = [
  "acceptDownloads", "baseURL", "bypassCSP", "clientCertificates", "colorScheme", "contrast", "extraHTTPHeaders", "forcedColors",
  "httpCredentials", "ignoreHTTPSErrors", "javaScriptEnabled", "offline", "permissions", "recordHar", "recordVideo", "reducedMotion",
  "serviceWorkers", "strictSelectors", "viewport",
] as const;

/** For launchPersistentContext(): also the options of its one context that say nothing about the computer. */
export type FirefoxPersistentOptions = FirefoxLaunchOptions & Pick<BrowserContextOptions, (typeof CONTEXT_KEYS)[number]>;

const PLAYWRIGHT_KEYS = ["timeout", "slowMo", "env", "downloadsPath", "tracesDir", "artifactsDir", "firefoxUserPrefs", "handleSIGINT", "handleSIGTERM", "handleSIGHUP"];
const SDK_KEYS = [
  "browser", "fingerprint", "platform", "gpuVendor", "timezone", "acceptLanguage", "location", "webrtcIp", "geoip", "humanize", "showCursor", "proxy", "headless",
  "quiet", "version", "cacheDir", "executablePath", "licenseKey", "licenseApiBase", "licenseThroughProxy",
];
const IGNORED = ["cloud", "apiKey", "apiUrl"]; // only ever for the cloud
const OFF_IS_FINE = new Set(["widevine", "crlset", "docker", "proxyPerContext"]); // what Firefox does anyway
const WHY_NOT: Record<string, string> = {
  args: "these are Chrome switches; use firefoxUserPrefs for Firefox preferences",
  ignoreDefaultArgs: "these are Chrome switches",
  channel: "it picks a Chrome channel",
  widevine: "the Firefox build has no Widevine",
  userDataDir: "use launchPersistentContext(userDataDir, { browser: \"firefox\" })",
  profile: "cloud profiles are for the Chrome build; use launchPersistentContext(userDataDir, { browser: \"firefox\" })",
  userAgent: "the fingerprint sets it",
  locale: "use acceptLanguage",
  timezoneId: "use timezone",
  geolocation: "use location",
  screen: "the fingerprint sets it",
  deviceScaleFactor: "the fingerprint sets it",
  hasTouch: "the fingerprint sets it",
  isMobile: "the fingerprint is a desktop computer",
  proxyPerContext: "pass the proxy to launch(), with one launch() per proxy",
  docker: "the Docker image has the Chrome build",
  offlineKey: "there is no offline bundle for Firefox",
  fingerprintProfile: "captured profiles describe Chrome",
};

/** True for Firefox, false for Chrome (the default). */
export function wantsFirefox(options: object | null | undefined): boolean {
  const b = (options as { browser?: unknown } | null | undefined)?.browser;
  if (b === undefined || b === null || b === "chrome") return false;
  if (b === "firefox") return true;
  throw new TypeError(`clearcote: browser must be "chrome" or "firefox", not ${JSON.stringify(b)}`);
}

export const FIREFOX_NO_CLOUD_PROFILE = "clearcote: cloud profiles are for the Chrome build. With browser: \"firefox\" use launch({ cloud: true, browser: \"firefox\" }) and keep the cookies yourself with context.storageState().";

/** Throws for every option Firefox cannot honour, all named in one message. */
export function checkOptions(o: Record<string, unknown>, persistent = false): void {
  if (o.cloud) throw new TypeError(FIREFOX_NO_CLOUD_PROFILE);
  const known = new Set<string>([...SDK_KEYS, ...PLAYWRIGHT_KEYS, ...IGNORED, ...(persistent ? CONTEXT_KEYS : [])]);
  const bad = Object.keys(o).filter((k) => !known.has(k) && o[k] !== undefined && !((o[k] === false || o[k] === null) && OFF_IS_FINE.has(k))).sort();
  if (bad.length) {
    throw new TypeError(`clearcote: browser: "firefox" does not support: ${bad.map((k) => (WHY_NOT[k] ? `${k} (${WHY_NOT[k]})` : k)).join("; ")}.`);
  }
  if (o.platform !== undefined && o.platform !== "windows") throw new TypeError(`clearcote: browser: "firefox" only has platform: "windows", not ${JSON.stringify(o.platform)}.`);
  if (o.humanize !== undefined && typeof o.humanize !== "boolean") throw new TypeError("clearcote: browser: \"firefox\" takes humanize: true or false, no detailed options.");
  if (o.fingerprint === false || o.fingerprint === "off") throw new TypeError("clearcote: browser: \"firefox\" always has a fingerprint; fingerprint: \"off\" is for Chrome.");
  if (o.gpuVendor !== undefined && !["nvidia", "amd", "intel"].includes(String(o.gpuVendor).toLowerCase())) {
    throw new TypeError(`clearcote: browser: "firefox" takes gpuVendor nvidia, amd or intel, not ${JSON.stringify(o.gpuVendor)}.`);
  }
}

/** Playwright's proxy object. Throws for one Firefox cannot use. */
export function proxyForPlaywright(proxy: ProxyOption | null | undefined): (ProxySpec & { bypass?: string }) | null {
  if (!proxy) return null;
  const spec = toProxySpec(proxy);
  if (!spec) throw new TypeError("clearcote: the proxy has no server.");
  const scheme = spec.server.split(":", 1)[0];
  const server = scheme === "socks5h" ? `socks5${spec.server.slice(7)}` : spec.server;
  if (!["http", "https", "socks4", "socks5", "socks5h"].includes(scheme)) throw new TypeError(`clearcote: browser: "firefox" does not support a ${scheme}:// proxy.`);
  if (scheme.startsWith("socks") && spec.username) {
    throw new TypeError("clearcote: browser: \"firefox\" cannot log in to a SOCKS proxy. Use the provider's HTTP proxy address, or a SOCKS proxy that allows this machine's address without a login.");
  }
  const bypass = typeof proxy === "object" ? proxy.bypass : undefined;
  return { ...spec, server, ...(bypass ? { bypass } : {}) };
}

/** The first tag decides the browser's own language and needs a region; the list is kept when there is more than one. */
export function splitLanguage(value?: string): { language: string; region: string; all?: string } {
  const tags = cleanAcceptLanguage(value || "en-US").split(",");
  const m = /^([A-Za-z]{2,3})(?:-([A-Za-z]{2}))?$/.exec(tags[0]);
  if (!m) throw new TypeError(`clearcote: browser: "firefox" needs acceptLanguage like "de-DE", not ${JSON.stringify(value)}.`);
  const language = m[1].toLowerCase();
  const region = m[2]?.toUpperCase() ?? Object.values(COUNTRY_LANG).find((t) => t.split("-")[0] === language)?.split("-")[1];
  if (!region) throw new TypeError(`clearcote: acceptLanguage ${JSON.stringify(value)} needs a region with browser: "firefox", like "de-DE".`);
  return { language, region, ...(tags.length > 1 ? { all: tags.join(", ") } : {}) };
}

/** Playwright's geolocation. A looked-up position is that of a town, so without an accuracy it says 5 km. */
export function splitLocation(value: string): { latitude: number; longitude: number; accuracy: number } {
  const n = String(value).split(",").map((x) => (x.trim() ? Number(x) : NaN));
  if ((n.length !== 2 && n.length !== 3) || !n.every(Number.isFinite) || Math.abs(n[0]) > 90 || Math.abs(n[1]) > 180) {
    throw new TypeError(`clearcote: location must be "latitude,longitude", not ${JSON.stringify(value)}.`);
  }
  return { latitude: n[0], longitude: n[1], accuracy: n[2] ?? 5000 };
}

/** What depends on the connection rather than on the fingerprint. With a proxy the lookup must succeed (unless geoip
 *  is off or the values were given): this machine's own clock behind a proxy elsewhere is what a site compares first. */
async function connectionConfig(o: FirefoxLaunchOptions, proxy: ProxySpec | null) {
  const fp = { timezone: o.timezone, acceptLanguage: o.acceptLanguage, location: o.location, webrtcIp: o.webrtcIp } as GeoFillable & Record<string, string | undefined>;
  let mode = geoipMode(o.geoip);
  if (mode === "auto" && proxy) mode = "strict";
  await applyGeoipMode(fp, proxy, mode, o.quiet);
  const lang = splitLanguage(fp.acceptLanguage);
  const config: Record<string, unknown> = { "locale:language": lang.language, "locale:region": lang.region };
  if (lang.all) config["locale:all"] = lang.all;
  if (fp.timezone) config.timezone = fp.timezone;
  if (o.webrtcIp) config[o.webrtcIp.includes(":") ? "webrtc:ipv6" : "webrtc:ipv4"] = o.webrtcIp;
  return {
    config,
    // Not proxy_only_if_behind_proxy: that looks at the page's own address, and an empty frame a site makes has none,
    // so WebRTC in it told the site the real address.
    prefs: (proxy ? { "media.peerconnection.ice.proxy_only": true } : {}) as Record<string, string | number | boolean>,
    lang: `${lang.language}-${lang.region}`,
    place: fp.location ? splitLocation(fp.location) : undefined,
  };
}

/** The brand of the card the screen is on: pixels drawn by the real card then fit the card's name. */
function hostGpu(): Promise<string> {
  const cmd = "Get-CimInstance Win32_VideoController | Where-Object CurrentHorizontalResolution | ForEach-Object Name";
  return new Promise((resolve) => {
    execFile("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", cmd], { timeout: 15000, windowsHide: true }, (_e, out) => {
      resolve(String(out ?? "").split(/\r?\n/).map((l) => gpuVendorClass(l)).find((v) => ["nvidia", "amd", "intel"].includes(v)) ?? "none");
    });
  });
}

// ---- the browser ----

type FirefoxMeta = ProManifestMeta & { url?: string; asset?: string; binaries?: unknown };

/** The installed Firefox build, downloaded and checked first when needed. */
export async function ensureFirefox(licenseKey: string, o: { apiBase?: string; cacheDir?: string; quiet?: boolean; version?: string } = {}): Promise<string> {
  const query = new URLSearchParams({ platform: "windows", ...(o.version ? { version: o.version } : {}) });
  const root = o.cacheDir || defaultCacheRoot();
  // The last answer, for when the site cannot be reached. Its signature is checked like a fresh one's.
  const keptFile = path.join(root, `firefox-answer-${sha(`${licenseKey}\n${query}`).slice(0, 16)}.json`);
  const asked = withPrimaryFallback(proLookupRoute(o.apiBase), "firefox-meta", async (base) => {
    const res = await fetch(`${base}/api/v1/download/firefox?${query}`, {
      headers: { authorization: `Bearer ${licenseKey}`, "User-Agent": licenseUserAgent() }, signal: AbortSignal.timeout(30_000),
    });
    const said = (await res.json().catch(() => null)) as (FirefoxMeta & { error?: string; code?: string }) | null;
    if (res.ok && said) return said;
    if (said?.error && res.status < 500 && res.status !== 429) throw new LicenseError(`clearcote: no Firefox download: ${said.error}`, said.code);
    throw new Error(`HTTP ${res.status}`);
  });
  let fresh = true;
  const meta = await asked.catch((e: unknown): FirefoxMeta => {
    if (e instanceof LicenseError) throw e;
    try {
      fresh = false;
      return JSON.parse(readFileSync(keptFile, "utf8")) as FirefoxMeta;
    } catch {
      throw new Error(`clearcote: the Firefox build lookup failed (${(e as Error).message}) and no build is installed. Try again in a few minutes.`);
    }
  });
  const signed = verifyProManifest(meta, "windows", null, null, PRODUCT);
  const { binary } = meta;
  if (!meta.url || typeof binary !== "string") throw new Error("clearcote: the download answer names no file.");
  const rel: ResolvedRelease = {
    tag: `firefox-${signed.version}-${signed.revision}`, version: String(signed.version), asset: path.basename(String(meta.asset)), url: meta.url,
    sha256: String(meta.sha256), exeSha256: String(meta.exe_sha256), chromeDllSha256: "", size: Number(meta.size), os: "win32",
    archive: "zip", binary, assetGlob: "windows-x64", unpinned: false,
  };
  const base = path.join(root, rel.tag);
  // Every program file the signed manifest names must be the signed one, on every launch.
  const installed = () => cachedBinary(base, binary, o.quiet, false, undefined, { binary, binarySha256: rel.exeSha256, hashes: signed.binaries });
  let exe = installed();
  if (!exe && fresh) {
    await fetchAndVerify(rel, base, { cacheDir: o.cacheDir, quiet: o.quiet });
    exe = installed();
  }
  if (!exe) {
    throw new Error(fresh ? "clearcote: the downloaded Firefox build is not the one Clearcote signed. Nothing was started."
      : "clearcote: the Firefox build lookup failed and no build is installed. Try again in a few minutes.");
  }
  if (fresh) writeJson(keptFile, meta);
  return exe;
}

/** "162.0" of the build at `exe`, from the application.ini next to it. */
export function buildVersion(exe: string): string {
  let v: string | undefined;
  try {
    v = /^Version=(\d+\.\d+)/m.exec(readFileSync(path.join(path.dirname(exe), "application.ini"), "utf8"))?.[1];
  } catch { /* said below */ }
  if (!v) throw new Error(`clearcote: ${exe} is not a Clearcote Firefox build (no readable application.ini next to it).`);
  return v;
}

// ---- the fingerprint ----

const SEED = /^[\x21-\x7e]{1,128}$/;
const isSet = (v: unknown): v is string | number => v !== undefined && v !== null && v !== "";
const sha = (s: string) => createHash("sha256").update(s, "utf8").digest("hex");

/** The text the service gets: as given when it can be, else a hash of it. A new one when there is none. */
export function seedFor(fingerprint?: string | number | null): string {
  if (!isSet(fingerprint)) return randomUUID().replace(/-/g, "");
  return SEED.test(String(fingerprint)) ? String(fingerprint) : sha(String(fingerprint));
}

const poolPath = (seed: string) => path.join(os.homedir(), ".clearcote", "firefox-pools", `${sha(seed).slice(0, 32)}.json`);

function savedPool(seed: string): string | undefined {
  try {
    const pool = (JSON.parse(readFileSync(poolPath(seed), "utf8")) as { pool?: unknown }).pool;
    return typeof pool === "string" ? pool : undefined;
  } catch {
    return undefined;
  }
}

function writeJson(file: string, value: unknown): void {
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileAtomic(file, JSON.stringify(value));
}

interface Kept { seed: string; pool: string; gpu?: string }

/** The profile folder, made when new, and what it remembers. */
export function openProfile(userDataDir: string, fingerprint?: string | number): { folder: string; kept: Kept | null } {
  const folder = path.resolve(userDataDir);
  const file = path.join(folder, PROFILE_FILE);
  let kept: Kept | null = null;
  if (existsSync(file)) {
    try {
      const k = JSON.parse(readFileSync(file, "utf8")) as Kept;
      if (SEED.test(String(k.seed)) && typeof k.pool === "string") kept = k;
    } catch { /* said below */ }
    // Never guess: a new fingerprint on old cookies is what a saved profile must prevent.
    if (!kept) throw new Error(`clearcote: ${file} is damaged, so the profile's fingerprint is not known. Put the file back, or use a new folder.`);
  } else if (existsSync(path.join(folder, "Local State")) || existsSync(path.join(folder, "Default"))) {
    throw new Error(`clearcote: ${folder} is a Chrome profile. Use another folder for browser: "firefox".`);
  }
  if (kept && isSet(fingerprint) && seedFor(fingerprint) !== kept.seed) {
    throw new Error(`clearcote: the profile in ${folder} was made with another fingerprint. Leave fingerprint out to use the profile's own, or use a new folder.`);
  }
  mkdirSync(folder, { recursive: true });
  return { folder, kept };
}

export interface FirefoxPersona {
  config: Record<string, unknown>;
  prefs: Record<string, string | number | boolean>;
  viewport: { width: number; height: number };
  pool: string;
}

/** The fingerprint for `seed` from the first host that answers; throws PersonaServiceError otherwise. */
export async function fetchFirefoxPersona(ask: { token: string; seed: string; version: string; lang: string; gpu: string; pool?: string }, proxy: ProxySpec | null = null): Promise<FirefoxPersona> {
  const own = (process.env[PERSONA_API_ENV] ?? "").split(",").map((h) => h.trim().replace(/\/+$/, "")).filter(Boolean);
  const failures: string[] = [];
  for (const host of own.length ? own : DEFAULT_HOSTS) {
    let status = 0;
    let a: Partial<FirefoxPersona> & { error?: unknown } = {};
    try {
      const res = await proxiedRequest(`${host}/v1/firefox/persona`, {
        method: "POST", body: JSON.stringify({ ...ask, os: "windows" }), proxy, timeoutMs: 20_000,
        headers: { "content-type": "application/json", "User-Agent": licenseUserAgent() },
      });
      status = res.status;
      a = ((await res.json()) ?? {}) as typeof a;
    } catch (e) {
      failures.push(`${host}: ${status ? `HTTP ${status}` : (e as Error).message}`);
      continue;
    }
    const ua = String(a.config?.["navigator.userAgent"] ?? "");
    const v = a.viewport;
    if (status === 200 && ua.includes(`Firefox/${ask.version.split(".")[0]}.`) && v && v.width > 0 && v.height > 0 && a.prefs && typeof a.pool === "string") {
      return a as FirefoxPersona;
    }
    if (status >= 400 && status < 500 && a.error) {
      throw new PersonaServiceError(`clearcote: the fingerprint service refused this launch: ${String(a.error)}`);
    }
    failures.push(`${host}: ${status === 200 ? "an unusable answer" : `HTTP ${status}`}`);
  }
  throw new PersonaServiceError(`clearcote: no fingerprint service answered (${failures.join("; ")}). Firefox is not started without a fingerprint.`);
}

// ---- the launch ----

/** The browser's environment: the settings as JSON, cut into numbered pieces, and no Clearcote secrets. */
export function configEnv(config: Record<string, unknown>, base: Record<string, string | number | boolean | undefined> = process.env): Record<string, string> {
  const env: Record<string, string> = {};
  for (const [k, v] of Object.entries(base)) {
    if (v !== undefined && !/^CLEARCOTE_(CONFIG_|RUN_TOKEN|LICENSE_KEY$|API_KEY$|OFFLINE_KEY$)/i.test(k)) env[k] = String(v);
  }
  // ASCII only, so a piece never ends inside a character.
  const text = JSON.stringify(config).replace(/[\u0080-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);
  const size = process.platform === "win32" ? 2047 : 32767;
  for (let i = 0; i * size < text.length; i++) env[`${CONFIG_ENV}${i + 1}`] = text.slice(i * size, (i + 1) * size);
  return env;
}

const pick = (o: object, keys: readonly string[]) => Object.fromEntries(Object.entries(o).filter(([k, v]) => keys.includes(k) && v !== undefined));

interface Plan {
  options: PlaywrightLaunchOptions;
  folder?: string;
  release: () => void;
  pageOptions: (o?: BrowserContextOptions) => BrowserContextOptions;
}

async function prepare(o: FirefoxPersistentOptions, sdkVersion: string, userDataDir?: string, runToken?: string): Promise<Plan> {
  const persistent = userDataDir !== undefined;
  checkOptions(o as unknown as Record<string, unknown>, persistent);
  if (process.platform !== "win32" || process.arch !== "x64") throw new Error("clearcote: browser: \"firefox\" is only available on Windows x64 for now.");
  const proxy = proxyForPlaywright(o.proxy);
  if (proxy && o.webrtcIp) throw new TypeError("clearcote: browser: \"firefox\" gives no WebRTC address behind a proxy, so webrtcIp has no effect there. Leave it out.");
  const key = resolveLicenseKey(o.licenseKey);
  if (!key) throw new LicenseError("clearcote: browser: \"firefox\" is part of Clearcote Pro. Set CLEARCOTE_LICENSE_KEY or pass licenseKey.", "FIREFOX_NEEDS_PRO");

  const own = o.executablePath || process.env[BINARY_ENV];
  if (own && !existsSync(own)) throw new Error(`clearcote: there is no Firefox build at ${own}`);
  const exe = own || (await ensureFirefox(key, { apiBase: o.licenseApiBase, cacheDir: o.cacheDir, quiet: o.quiet, version: o.version }));
  const version = buildVersion(exe);
  const { folder, kept } = persistent ? openProfile(userDataDir, o.fingerprint) : { folder: undefined, kept: null };
  const net = await connectionConfig(o, proxy);
  const gpu = String(o.gpuVendor || kept?.gpu || (await hostGpu())).toLowerCase();
  if (kept?.gpu && gpu !== kept.gpu) throw new Error(`clearcote: the profile in ${folder} was made with gpuVendor ${kept.gpu}, which cannot change.`);
  const seed = kept?.seed ?? seedFor(o.fingerprint);
  const fixed = isSet(o.fingerprint);

  // A caller that holds a seat already (the hosted gateway) passes its token: no second seat for the same browser.
  const lease: Pick<LeaseSession, "token" | "stop"> | null = runToken ? { token: runToken, stop: async () => {} } : await acquireLease({
    licenseKey: key, licenseApiBase: o.licenseApiBase, licenseThroughProxy: o.licenseThroughProxy, sdkVersion, quiet: o.quiet, engineVersion: `firefox-${version}`, proxy,
  });
  if (!lease) throw new LicenseError("clearcote: no licence slot for this launch.", "FIREFOX_NEEDS_PRO");
  const release = () => void lease.stop().catch(() => {});
  try {
    const pool = kept?.pool ?? (fixed ? savedPool(seed) : undefined);
    const persona = await fetchFirefoxPersona({ token: lease.token, seed, version, lang: net.lang, gpu, ...(pool ? { pool } : {}) }, o.licenseThroughProxy ? proxy : null);
    // Kept so that a newer set of values at the service never changes this fingerprint.
    if (fixed && !pool) writeJson(poolPath(seed), { pool: persona.pool });
    if (folder && !kept) writeJson(path.join(folder, PROFILE_FILE), { v: 1, seed, pool: persona.pool, gpu });
    const headless = o.headless !== false;
    // A visible window is 13 px wider and up to 7 px taller around the same page than a hidden one.
    const view = { width: persona.viewport.width - (headless ? 0 : 13), height: persona.viewport.height - (headless ? 0 : 7) };
    const proxyId = (p: unknown) => JSON.stringify(toProxySpec(p as ProxyOption));
    return {
      folder,
      release,
      options: {
        ...(pick(o, PLAYWRIGHT_KEYS) as PlaywrightLaunchOptions),
        executablePath: exe,
        headless,
        env: configEnv({ ...persona.config, ...net.config, humanize: o.humanize !== false, showcursor: Boolean(o.showCursor) }, o.env ?? process.env),
        firefoxUserPrefs: { ...persona.prefs, ...o.firefoxUserPrefs, ...net.prefs },
        ...(proxy ? { proxy } : {}),
      },
      pageOptions: ({ proxy: theirs, ...rest } = {}) => {
        if (theirs && proxyId(theirs) !== proxyId(o.proxy)) {
          throw new TypeError("clearcote: with browser: \"firefox\" the proxy belongs to launch(), because the time zone, language and WebRTC follow it. Use one launch({ proxy }) per proxy.");
        }
        return { ...(rest.viewport === undefined ? { viewport: view } : {}), ...(net.place ? { geolocation: net.place } : {}), ...rest };
      },
    };
  } catch (e) {
    release();
    throw e;
  }
}

/**
 * What a Firefox launch needs, for a caller that starts Playwright itself (`firefox.launchServer(plan.options)`):
 * the signed build, the fingerprint and the proxy's place, decided exactly as launch() does. Give every new context
 * `contextOptions`, and call `release()` once the browser is gone.
 */
export async function firefoxLaunchPlan(
  o: FirefoxLaunchOptions, sdkVersion: string, runToken?: string,
): Promise<{ options: PlaywrightLaunchOptions; contextOptions: BrowserContextOptions; release: () => void }> {
  const plan = await prepare(o as FirefoxPersistentOptions, sdkVersion, undefined, runToken);
  return { options: plan.options, contextOptions: plan.pageOptions(), release: plan.release };
}

export async function launchFirefox(o: FirefoxLaunchOptions, sdkVersion: string): Promise<Browser> {
  const plan = await prepare(o as FirefoxPersistentOptions, sdkVersion);
  let browser: Browser;
  try {
    browser = await firefox.launch(plan.options);
  } catch (e) {
    plan.release();
    throw e;
  }
  browser.on("disconnected", plan.release);
  const newPage = browser.newPage.bind(browser);
  const newContext = browser.newContext.bind(browser);
  browser.newPage = async (c) => newPage(plan.pageOptions(c));
  browser.newContext = async (c) => newContext(plan.pageOptions(c));
  return browser;
}

export async function launchFirefoxPersistent(userDataDir: string, o: FirefoxPersistentOptions, sdkVersion: string): Promise<BrowserContext> {
  const plan = await prepare(o, sdkVersion, userDataDir);
  try {
    const context = await firefox.launchPersistentContext(plan.folder as string, { ...plan.options, ...plan.pageOptions(pick(o, CONTEXT_KEYS)) });
    context.on("close", plan.release);
    return context;
  } catch (e) {
    plan.release();
    throw e;
  }
}
