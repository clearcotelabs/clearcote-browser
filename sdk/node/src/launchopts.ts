// Launch-time option helpers that are NOT fingerprint switches: unpacked-extension loading and
// proxy resolution. Pure (input -> switches / cleaned proxy) so they're unit-testable and mirror
// the Python SDK exactly.

import { hostPersonaPlatform } from "./fingerprint.js";
import { warnOnce } from "./warnings.js";
import { closeSync, existsSync, mkdirSync, openSync, readdirSync, readFileSync, readSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { lookup as dnsLookup } from "node:dns/promises";
import { createRequire } from "node:module";
import { isIP } from "node:net";
import { homedir } from "node:os";
import { basename, dirname, join, resolve as resolvePath } from "node:path";
import { threadId } from "node:worker_threads";

/** A Playwright proxy descriptor. */
export interface PwProxy {
  server?: string;
  username?: string;
  password?: string;
  bypass?: string;
}

/** Privacy Sandbox + intrusive web APIs a de-Googled stealth build should not expose (a build that
 * claims de-Googled while still answering document.browsingTopics()/navigator.runAdAuction is a
 * self-contradictory, pivotable fingerprint). All are runtime base::Features, so disabling needs
 * no rebuild.
 *
 * WebUSB is deliberately NOT in this list. It is not a Privacy Sandbox feature - it is a device
 * API that ships alongside Web Serial, WebHID and Web Bluetooth under identical secure-context
 * gating. Disabling only WebUSB left navigator.usb absent while serial/hid/bluetooth stayed
 * present, a combination no real Chromium produces; measured against stock Chrome on the same
 * host, that split was the single flagged difference in the device-API family. Presence leaks
 * nothing on its own - the API is permission-gated and enumerates no device without a user
 * gesture - so exposing it costs no privacy and removes a hard coherence tell. */
export const PRIVACY_SANDBOX_FEATURES = [
  "BrowsingTopics", "BrowsingTopicsDocumentAPI", "Fledge", "InterestGroupStorage",
  "PrivateAggregationApi", "SharedStorageAPI", "FencedFrames",
] as const;

/** Chromium honors only the LAST --enable-features / --disable-features on the command line (they
 * do NOT concatenate), so multiple occurrences clobber each other. Collapse all of each into a
 * single flag (order-preserving, de-duped) so defaults from different layers + the user's own flags
 * coexist. */
export function mergeFeatureFlags(args: string[]): string[] {
  const enabled: string[] = [];
  const disabled: string[] = [];
  const rest: string[] = [];
  // --enable-blink-features / --disable-blink-features have the same last-one-wins rule.
  const blinkOn: string[] = [];
  const blinkOff: string[] = [];
  const list = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
  for (const a of args) {
    if (a.startsWith("--enable-features=")) enabled.push(...list(a.slice(18)));
    else if (a.startsWith("--disable-features=")) disabled.push(...list(a.slice(19)));
    else if (a.startsWith("--enable-blink-features=")) blinkOn.push(...list(a.slice(24)));
    else if (a.startsWith("--disable-blink-features=")) blinkOff.push(...list(a.slice(25)));
    else rest.push(a);
  }
  const dedupe = (xs: string[]) => [...new Set(xs)];
  if (enabled.length) rest.push(`--enable-features=${dedupe(enabled).join(",")}`);
  if (disabled.length) rest.push(`--disable-features=${dedupe(disabled).join(",")}`);
  if (blinkOn.length) rest.push(`--enable-blink-features=${dedupe(blinkOn).join(",")}`);
  if (blinkOff.length) rest.push(`--disable-blink-features=${dedupe(blinkOff).join(",")}`);
  return rest;
}

/** Playwright puts its own `--disable-features` list on every launch, BEFORE the caller's args, and
 * Chromium keeps only the last `--disable-features` on the line — so the SDK re-emits that list
 * itself, merged into its own single switch, minus {@link PAGE_VISIBLE_PLAYWRIGHT_FEATURES} (see
 * {@link playwrightFeatureOverrideArgs}). The list differs between Playwright releases (1.49 also
 * disables LazyFrameLoading and PlzDedicatedWorker; 1.61 drops AcceptCHFrame and adds
 * BoundaryEventDispatchTracksNodeRemoval), so the installed playwright-core's own list is read at
 * launch ({@link installedPlaywrightDisabledFeatures}); this copy (1.57) is only the fallback. */
export const PLAYWRIGHT_DISABLED_FEATURES = [
  "AcceptCHFrame", "AvoidUnnecessaryBeforeUnloadCheckSync", "DestroyProfileOnBrowserClose",
  "DialMediaRouteProvider", "GlobalMediaControls", "HttpsUpgrades", "LensOverlay", "MediaRouter",
  "PaintHolding", "ThirdPartyStoragePartitioning", "Translate", "AutoDeElevate", "RenderDocument",
  "OptimizationHints",
] as const;

/** Entries of Playwright's list that a web page or server can observe, kept ENABLED as in genuine
 * Chrome (all default on). The rest stay off: they keep Playwright's automation stable
 * (beforeunload, frame tracking, paint timing for screenshots) or only touch browser UI and
 * background services.
 *
 * - ThirdPartyStoragePartitioning: every Chrome since 115 partitions third-party storage, whatever
 *   the user's cookie settings. With it off, a cross-site iframe reads the storage its site wrote as
 *   a top-level page, or — with third-party cookies blocked, the engine default — gets a
 *   SecurityError from localStorage. Measured 2026-10-06 (r30, genuine Chrome 154.0.8037.98 on the
 *   same host): genuine gives the iframe an empty partition (null, no error) with third-party
 *   cookies allowed AND blocked; genuine launched with Playwright's defaults reproduces both
 *   clearcote results exactly.
 * - AcceptCHFrame: client hints requested in the TLS/HTTP2 ACCEPT_CH frame reach the server on the
 *   first request.
 * - HttpsUpgrades: an http:// navigation is tried over https first — the server sees which. Note
 *   for automation: a page.route("http://...") handler can now see the https:// attempt, and an
 *   http-only site pays the upgrade-and-fallback; `args: ["--disable-features=HttpsUpgrades"]` (or
 *   AcceptCHFrame) turns one back off, as the merge keeps the caller's entries.
 * - LazyFrameLoading (Playwright <= 1.49): loading="lazy" iframes load lazily, as the page expects.
 *   It no longer exists in Chromium 154, so re-enabling it is a no-op there.
 * - AvoidCorsURLLoaderRestartOnRedirect (Playwright 1.6x, microsoft/playwright#43242): with it off,
 *   a same-origin request inside a cross-site iframe (a challenge widget's XHR POST) goes out with
 *   credentials mode "include", so the server gets `Sec-Fetch-Storage-Access: active`, which genuine
 *   Chrome never sends there. Measured 2026-10-28 (genuine Chrome 156.0.8078.48, Windows): plain
 *   Chrome omits it; the same binary launched by Playwright 1.64.1, or plain with only this feature
 *   disabled, sends it. Note for automation: Playwright disables it because Chromium 155 aborts a
 *   preflighted cross-origin redirect with net::ERR_ABORTED while page.route() interception is on;
 *   `args: ["--disable-features=AvoidCorsURLLoaderRestartOnRedirect"]` turns it back off.
 * - OptimizationHints: with it off, the built-in AI APIs (LanguageModel, Summarizer,
 *   LanguageDetector) answer availability() "unavailable" at once, where genuine Chrome on desktop
 *   hardware answers "downloadable". Measured 2026-10-29 (genuine Chrome 156.0.8078.73, Windows,
 *   RTX 3070): plain Chrome "downloadable" for all three; launched by Playwright "unavailable"; a
 *   bisect of Playwright's switches pins it to this one feature. On r53 re-enabling it brings
 *   LanguageDetector back; LanguageModel/Summarizer stay "unavailable" for an engine reason.
 * - MediaRouter: with it off, `new PresentationRequest(["cast:"]).reconnect(id)` rejects with
 *   "Error joining route: No matching route" where genuine Chrome says "Route not found", and
 *   fingerprint.com's agent reads that message: bot "bad" (chromium_automation). Measured 2026-11-01
 *   (r56, genuine Chrome 156.0.8078.76, Windows): plain Chrome not detected; r56, or plain Chrome,
 *   with only this feature disabled detected every run; r56 with it enabled not detected. A bisect of
 *   Playwright's switches pins it to this one feature. DialMediaRouteProvider (DIAL discovery on the
 *   local network) stays off.
 *
 * Deliberately left off although a page could observe it: BoundaryEventDispatchTracksNodeRemoval
 * (Playwright 1.61, microsoft/playwright#38568), which Playwright's own pointer actions rely on. */
export const PAGE_VISIBLE_PLAYWRIGHT_FEATURES: ReadonlySet<string> = new Set([
  "ThirdPartyStoragePartitioning", "AcceptCHFrame", "HttpsUpgrades", "LazyFrameLoading",
  "AvoidCorsURLLoaderRestartOnRedirect", "OptimizationHints", "MediaRouter",
]);

/** The `--disable-features` list in a Playwright chromiumSwitches source (1.5x/1.6x array form,
 * bundled or not, or the older literal-string form); undefined when it is not there. A conditional
 * entry (`assistantMode ? "AutomationControlled" : ""`) is not part of the default. */
/** A parse must contain one of these to be trusted — a reshaped source then falls back to the copy
 * instead of silently re-enabling whatever a truncated parse cut off. */
const PW_KNOWN = ["MediaRouter", "Translate", "ThirdPartyStoragePartitioning", "DestroyProfileOnBrowserClose"];

export function parsePlaywrightDisabledFeatures(source: string | undefined): string[] | undefined {
  if (!source) return undefined;
  let names: string[] = [];
  const assign = /\bdisabledFeatures\s*=/.exec(source);
  if (assign) {
    // strip comments BEFORE looking for the closing bracket: a "]" in a comment must not end it
    const tail = source.slice(assign.index + assign[0].length, assign.index + assign[0].length + 6000)
      .replace(/\/\/[^\n]*/g, "");
    const arr = /^\s*(?:\([^)]*\)\s*=>\s*)?\[([\s\S]*?)\]/.exec(tail);
    if (arr) {
      const body = arr[1].replace(/\w+\s*\?\s*["'][^"']*["']\s*:\s*["'][^"']*["']/g, "");
      names = [...body.matchAll(/["']([A-Za-z0-9_]+)["']/g)].map((m) => m[1]);
    }
  }
  if (!names.length) {
    const lit = /["'`]--disable-features=([A-Za-z0-9_,]+)["'`]/.exec(source);
    if (lit) names = lit[1].split(",").filter(Boolean);
  }
  return PW_KNOWN.some((k) => names.includes(k)) ? names : undefined;
}

let installedPw: { features?: string[]; screenshotSurface: boolean } | undefined;

function installedPlaywright(): { features?: string[]; screenshotSurface: boolean } {
  if (installedPw) return installedPw;
  let source: string | undefined;
  try {
    const lib = join(dirname(createRequire(import.meta.url).resolve("playwright-core/package.json")), "lib");
    for (const rel of [join("server", "chromium", "chromiumSwitches.js"), "coreBundle.js"]) {
      const path = join(lib, rel);
      if (existsSync(path)) { source = readFileSync(path, "utf8"); break; }
    }
  } catch { /* unreadable: the 1.57 copy is used */ }
  installedPw = { features: parsePlaywrightDisabledFeatures(source), screenshotSurface: !!source && source.includes("CDPScreenshotNewSurface") };
  return installedPw;
}

/** The list the installed playwright-core puts on a Chromium launch (read once per process), or
 * undefined when it cannot be read. */
export function installedPlaywrightDisabledFeatures(): string[] | undefined {
  return installedPlaywright().features;
}

/** Switches that replace Playwright's own `--disable-features` without the page-visible entries.
 *
 * Only for launches Playwright starts (launch / launchPersistentContext); serve() starts Chromium
 * itself and never carries Playwright's list. mergeFeatureFlags then folds this into the SDK's single
 * `--disable-features`, which Playwright places after its own.
 *
 * `playwrightFeatures` defaults to the installed playwright-core's list (the 1.57 copy when
 * unreadable). Nothing is re-emitted for a switch Playwright did not put on the line:
 * `ignoreDefaultArgs: true` drops them all, and a list drops exactly the switches it names
 * (Playwright matches exactly, so any other value leaves its list in place and it still needs
 * replacing).
 *
 * Also re-emits Playwright's `--enable-features=CDPScreenshotNewSurface` (unless
 * PLAYWRIGHT_LEGACY_SCREENSHOT is set), because the SDK's own `--enable-features` — e.g. WebBluetooth
 * for a Windows claim — would otherwise replace it the same way. */
export function playwrightFeatureOverrideArgs(
  ignoreDefaultArgs?: string[] | boolean,
  playwrightFeatures?: readonly string[],
  screenshotSurface?: boolean,
): string[] {
  if (ignoreDefaultArgs === true) return [];
  const ignored = Array.isArray(ignoreDefaultArgs) ? ignoreDefaultArgs : [];
  const features = [...(playwrightFeatures ?? installedPlaywrightDisabledFeatures() ?? PLAYWRIGHT_DISABLED_FEATURES)];
  const out: string[] = [];
  if (!ignored.includes(`--disable-features=${features.join(",")}`)) {
    const keep = features.filter((f) => !PAGE_VISIBLE_PLAYWRIGHT_FEATURES.has(f));
    if (keep.length) out.push(`--disable-features=${keep.join(",")}`);
  }
  const surface = screenshotSurface ?? (installedPlaywright().screenshotSurface && !process.env.PLAYWRIGHT_LEGACY_SCREENSHOT);
  const screenshotSwitch = "--enable-features=CDPScreenshotNewSurface";
  if (surface && !ignored.includes(screenshotSwitch)) out.push(screenshotSwitch);
  return out;
}

/** Features Google turns OFF in Chrome from its servers (the variations seed), which a build that
 * never fetches a seed keeps ON. Genuine Chrome has them only in the first session of a new profile,
 * before the seed arrives; from the next start on they are gone.
 *
 * Measured 2026-11-21 on genuine Chrome 157.0.8103.79: a fresh profile and Clearcote r61 enumerate the
 * same 16,188 web names; after the seed (studies TopicsDeprecation, AttributionReportingDeprecation,
 * FencedFramesDeprecation) Chrome has 26 fewer — document.browsingTopics, attributionSrc on
 * a/area/img/script, XMLHttpRequest.setAttributionReporting, window.fence, HTMLFencedFrameElement,
 * FencedFrameConfig and the browsing-topics / interest-cohort permissions policies. With this list
 * off, r61 equals that Chrome name for name (0 of 16,162 differ); r62 loses the same 26.
 *
 * Runtime base::Features, so no rebuild; a name a later Chromium has removed is ignored. */
export const CHROME_SEED_DISABLED_FEATURES = [
  "BrowsingTopics", "ConversionMeasurement", "FencedFrames", "FencedFramesAPIChanges",
  "FencedFramesAutomaticBeaconCredentials", "FencedFramesCrossOriginAutomaticBeaconData",
  "FencedFramesCrossOriginEventReporting", "FencedFramesLocalUnpartitionedDataAccess",
  "FencedFramesReportEventHeaderChanges", "FencedFramesSrcPermissionsPolicy",
] as const;

/** `--disable-features` for {@link CHROME_SEED_DISABLED_FEATURES}, on every launch. A feature the
 * caller turns on themselves (`args: ["--enable-features=BrowsingTopics"]`) is left out, so their
 * switch decides. */
export function chromeSeedArgs(userArgs: readonly string[] = []): string[] {
  const wanted = new Set<string>();
  for (const a of userArgs) {
    if (a.startsWith("--enable-features=")) for (const f of a.slice(18).split(",")) wanted.add(f.split(/[:<]/)[0]);
  }
  const off = CHROME_SEED_DISABLED_FEATURES.filter((f) => !wanted.has(f));
  return off.length ? [`--disable-features=${off.join(",")}`] : [];
}

/**
 * Web features Google's servers switch ON in Chrome after its first session, which a build that never fetches a seed
 * keeps off. Measured 2026-12-10 on genuine Chrome 159.0.8154.59 on Windows: a brand-new profile has 71 navigator
 * properties and no navigator.globalPrivacyControl; after the seed and a restart, 7 of 7 profiles had 72 and
 * globalPrivacyControl === false. r73 with this switch equalled that Chrome name for name (navigator 72, window 1242,
 * Document 250, permissions-policy features 79). Chrome 158 was split, and macOS / Linux Chrome are not measured yet,
 * so it goes out only for an engine of 159+ with a Windows claim. The profile manager's CHROME_SEED_ENABLED_BLINK_FEATURES.
 */
export const CHROME_SEED_ENABLED_BLINK_FEATURES = ["GlobalPrivacyControl"] as const;
export const CHROME_SEED_ENABLED_MIN_MAJOR = 159;
export const CHROME_SEED_ENABLED_PLATFORMS: readonly string[] = ["windows"];

/**
 * The Chromium major of the engine at `exe`, or undefined when it cannot be told. A Windows build keeps
 * `<version>.manifest` (or a `<version>` folder, as Chrome does) next to chrome.exe; otherwise the SDK's own cache
 * folder names the version (`pro-159.0.8154.59-r73`, `v0.1.0-pre.26` has none).
 */
export function engineMajorFromExe(exe: string | undefined): number | undefined {
  if (!exe) return undefined;
  try {
    for (const n of readdirSync(dirname(exe))) {
      const m = /^(\d{2,3})\.\d+\.\d+\.\d+(?:\.manifest)?$/.exec(n);
      if (m) return Number(m[1]);
    }
  } catch {
    /* fall through to the path */
  }
  const m = /(?:^|[\\/])pro-(\d{2,3})\.\d+\.\d+\.\d+/.exec(exe);
  return m ? Number(m[1]) : undefined;
}

/** `--enable-blink-features` for {@link CHROME_SEED_ENABLED_BLINK_FEATURES}: only with a known engine of 159 or newer
 * and a claimed platform measured for it. A feature the caller's own args name, in `--enable-blink-features` or
 * `--disable-blink-features`, is left to them. */
export function chromeSeedEnableArgs(engineMajor: number | undefined, platform: string | undefined, userArgs: readonly string[] = []): string[] {
  if (!engineMajor || engineMajor < CHROME_SEED_ENABLED_MIN_MAJOR) return [];
  if (!platform || !CHROME_SEED_ENABLED_PLATFORMS.includes(platform.toLowerCase())) return [];
  const named = new Set<string>();
  for (const a of userArgs) {
    const m = /^--(?:enable|disable)-blink-features=(.*)$/.exec(a);
    if (m) for (const f of m[1].split(",")) named.add(f.trim());
  }
  const on = CHROME_SEED_ENABLED_BLINK_FEATURES.filter((f) => !named.has(f));
  return on.length ? [`--enable-blink-features=${on.join(",")}`] : [];
}

/** Disable Privacy Sandbox + intrusive APIs (runtime, no rebuild). */
export function privacySandboxArgs(): string[] {
  return [`--disable-features=${PRIVACY_SANDBOX_FEATURES.join(",")}`];
}

/** Behind a proxy, real Chrome cannot use QUIC/HTTP3 (a SOCKS5/HTTP proxy carries only TCP), so it
 * falls back to TCP. Disable QUIC when a proxy is configured so no HTTP/3 UDP is attempted —
 * coherent with proxied Chrome, and a guarantee no UDP egresses around the proxy. No proxy -> leave
 * QUIC on (real Chrome uses it). */
export function quicArgs(proxy: PwProxy | undefined, socks5Udp?: boolean, exe?: string): string[] {
  if (!proxy || !proxy.server) return [];
  // PRO r54+: with socks5Udp and a socks5:// proxy, an engine that carries QUIC through the proxy's
  // UDP relay (it implements --disable-socks5-udp-quic) keeps HTTP/3 on; the proxy resolves the site.
  if (socks5Udp === true && /^socks5/i.test(proxy.server.trim()) && exe && engineSupportsSwitch(exe, QUIC_RELAY_SWITCH)) return [];
  return ["--disable-quic"];
}

/** PRO r54+: the engine carries HTTP/3 through the SOCKS5 UDP relay; this switch is meant to turn that off, but
 * measured 2026-12-09: on r72 and r73 (12-10, 6 of 6 runs) it changed nothing and pages still used HTTP/3 through the relay. --disable-quic does turn QUIC off. The SDK only looks for its name to tell an engine with the relay. */
export const QUIC_RELAY_SWITCH = "disable-socks5-udp-quic";

/** Carry WebRTC's UDP through the SOCKS5 proxy with UDP ASSOCIATE (RFC 1928 §7) instead of letting
 * it egress on the host's own path.
 *
 * This is the transport the {@link webrtcDefaultDenyArgs} note asks for. That default sets
 * `disable_non_proxied_udp`, which on stock Chromium means "no UDP at all", because stock Chromium
 * has no way to proxy a datagram — so peer connections that genuinely need UDP simply fail. With
 * this option the engine opens a UDP association through the proxy and relays every datagram over
 * it, so UDP works AND still leaves from the proxy's address. The two compose: measured against the
 * proxy's own log, the association is established with the deny policy in force, so enabling this
 * does not require weakening the policy.
 *
 * Emitted only for a `socks5://` proxy. UDP ASSOCIATE is a SOCKS5 command — SOCKS4 has no
 * equivalent, and an HTTP proxy carries only TCP — so with any other scheme the switch would be
 * accepted and silently do nothing, which is worse than not sending it.
 *
 * Needs a PRO engine 151 r17+; older binaries ignore the switch. Off by default: it is a real
 * behaviour change (UDP starts flowing where the deny policy previously stopped it), and a proxy
 * that advertises SOCKS5 but refuses ASSOCIATE — common among cheap residential pools — leaves the
 * connection no worse off but no better either. */
export function socks5UdpArgs(socks5Udp: boolean | undefined, proxy: PwProxy | undefined): string[] {
  if (socks5Udp !== true) return [];
  const server = (proxy?.server ?? "").trim();
  return /^socks5/i.test(server) ? ["--socks5-udp"] : [];
}

/** With `socks5Udp` and a `socks5://` proxy given by host name, the same proxy with that name looked
 * up to an IPv4 address. The engine relays UDP (WebRTC, and HTTP/3 on PRO r54+) only through a proxy
 * given as an IP address: it opens the UDP association without a host lookup of its own, so a provider
 * gateway given by name was never relayed. Looked up once here, every connection of this browser (TCP
 * and UDP) goes to the same address. Anything else is returned unchanged, and so is a name that does not
 * resolve (with a warning: UDP is then not relayed, as before). */
export async function relayProxyByIp(
  proxy: PwProxy | undefined,
  socks5Udp: boolean | undefined,
  quiet?: boolean,
  lookup: (host: string) => Promise<string> = async (host) => (await dnsLookup(host, { family: 4 })).address,
): Promise<PwProxy | undefined> {
  if (socks5Udp !== true || !proxy?.server) return proxy;
  const m = /^(socks5h?:\/\/)([^/?#]*)(.*)$/is.exec(proxy.server.trim());
  if (!m) return proxy;
  const at = m[2].lastIndexOf("@");
  const userinfo = m[2].slice(0, at + 1);
  const hostport = m[2].slice(at + 1);
  if (hostport.startsWith("[")) return proxy;  // an IPv6 literal
  const colon = hostport.indexOf(":");
  const host = colon < 0 ? hostport : hostport.slice(0, colon);
  if (!host || isIP(host)) return proxy;
  try {
    const ip = await lookup(host);
    return { ...proxy, server: `${m[1]}${userinfo}${ip}${hostport.slice(host.length)}${m[3]}` };
  } catch (e) {
    warnOnce("socks5-udp-proxy-lookup", `socks5Udp: could not look up the proxy host ${host} (${(e as Error)?.message ?? e}); ` +
      "UDP is relayed only through a proxy given as an IP address, so it is not relayed on this launch.", quiet);
    return proxy;
  }
}

const SOCKS5_REPLIES: Record<number, string> = {
  1: "general failure", 2: "not allowed by the proxy's rules", 3: "network unreachable", 4: "host unreachable",
  5: "connection refused", 6: "TTL expired", 7: "command not supported", 8: "address type not supported",
};

/** Asks a `socks5://` proxy for a UDP association (RFC 1928 §7) and reads its answer: the reason when
 * the proxy refuses the ASSOCIATE command, `null` otherwise. Only a clear refusal counts: no answer, a
 * network error, or a login the proxy rejects (a launch problem of its own) all return `null`. */
export async function socks5UdpRefused(proxy: PwProxy | undefined, timeoutMs = 6000): Promise<string | null> {
  const m = /^socks5h?:\/\/(?:([^@/?#]*)@)?([^/?#]+)/i.exec((proxy?.server ?? "").trim());
  if (!m) return null;
  const hostport = m[2];
  const v6 = /^\[([^\]]+)\](?::(\d+))?$/.exec(hostport);
  const colon = hostport.lastIndexOf(":");
  const host = v6 ? v6[1] : colon < 0 ? hostport : hostport.slice(0, colon);
  const port = Number(v6 ? v6[2] ?? 1080 : colon < 0 ? 1080 : hostport.slice(colon + 1));
  const [urlUser, urlPass] = m[1] ? m[1].split(":").map((s) => decodeURIComponent(s)) : [];
  const user = proxy?.username ?? urlUser ?? "";
  const pass = proxy?.password ?? urlPass ?? "";
  const { Socket } = await import("node:net");
  return await new Promise<string | null>((resolve) => {
    const sock = new Socket();
    let buf = Buffer.alloc(0);
    let step = 0;
    const done = (r: string | null) => { sock.destroy(); resolve(r); };
    sock.setTimeout(timeoutMs, () => done(null));
    sock.on("error", () => done(null));
    const associate = () => { step = 2; sock.write(Buffer.from([5, 3, 0, 1, 0, 0, 0, 0, 0, 0])); };
    sock.on("data", (d) => {
      buf = Buffer.concat([buf, d]);
      if (buf.length < 2) return;
      const b = buf; buf = Buffer.alloc(0);
      if (step === 0) {
        if (b[1] === 0) return associate();
        if (b[1] !== 2) return done(null);
        const u = Buffer.from(user), p = Buffer.from(pass);
        step = 1;
        sock.write(Buffer.concat([Buffer.from([1, u.length]), u, Buffer.from([p.length]), p]));
      } else if (step === 1) {
        return b[1] === 0 ? associate() : done(null);
      } else {
        done(b[1] === 0 ? null : `reply ${b[1]}, ${SOCKS5_REPLIES[b[1]] ?? "unknown"}`);
      }
    });
    sock.connect(port, host, () => sock.write(Buffer.from(user || pass ? [5, 2, 0, 2] : [5, 1, 0])));
  });
}

/** With `socks5Udp` and a `socks5://` proxy, whether this launch keeps the UDP relay. The proxy is asked
 * for a UDP association before the browser starts; a proxy that refuses it (common among cheap
 * residential pools) gets no relay, with a warning, so the browser runs as without `socks5Udp` (WebRTC's
 * public address filled in, HTTP/3 off) instead of with a relay that closes every UDP socket at once.
 * Asking first also pins a sticky session to its UDP-capable exit before geoip looks the exit up:
 * residential vendors move the session at its first association (CR-LYJSFW). */
export async function udpRelayOrFallback(
  proxy: PwProxy | undefined,
  socks5Udp: boolean | undefined,
  quiet?: boolean,
  probe: (proxy: PwProxy | undefined) => Promise<string | null> = socks5UdpRefused,
): Promise<boolean | undefined> {
  if (socks5Udp !== true || !/^socks5h?:\/\//i.test((proxy?.server ?? "").trim())) return socks5Udp;
  const refused = await probe(proxy);
  if (!refused) return true;
  warnOnce("socks5-udp-refused", `socks5Udp: the proxy refused a UDP association (${refused}), so UDP is not ` +
    "relayed on this launch: WebRTC and HTTP/3 behave as without socks5Udp. Use a proxy plan that carries UDP.", quiet);
  return false;
}

/** Default WebRTC to disable_non_proxied_udp, so no UDP can egress around the proxy.
 *
 * This used to be skipped whenever `webrtcIp` was set, on the theory that the engine's srflx
 * fabrication already covered WebRTC. It does not — the two defend different things:
 *
 *   - fabrication rewrites what the browser *reports*, which beats a page that reads the candidate;
 *   - this policy stops UDP *leaving the machine*, which beats a server that watches where packets
 *     arrive from.
 *
 * A page that sets `iceTransportPolicy: "relay"` forces the browser to talk to its own TURN server.
 * TURN prefers UDP and an HTTP/SOCKS proxy carries only TCP, so that UDP left on the host's own
 * path and the TURN server read the real public address straight off the packet — no candidate
 * involved, so fabricating one changed nothing. Reported by a customer whose session was flagged
 * for location spoofing with an otherwise perfectly coherent persona.
 *
 * Worse, `geoip: true` sets `webrtcIp` for you, so the more carefully a caller configured for
 * coherence the more likely they had silently lost this. Now only an explicit policy from the
 * caller suppresses it.
 *
 * Note this is a real trade-off, not a free win: denying non-proxied UDP means peer connections
 * that genuinely need UDP will not establish. Callers who need working WebRTC through a proxy want
 * a transport that actually carries UDP (SOCKS5 with UDP ASSOCIATE, or a full tunnel) and can set
 * their own policy to opt out. */
/**
 * Switch to make `navigator.bluetooth` match the platform the page is TOLD it is.
 *
 * Web Bluetooth is compiled into the engine but its *default* follows the build platform:
 * Chromium's runtime_enabled_features.json5 gives WebBluetooth status "stable" on Win/Mac/Android/
 * ChromeOS and lets Linux fall through to "default": "experimental", and content_features.cc
 * declares kWebBluetooth FEATURE_DISABLED_BY_DEFAULT. So the same persona is a tell in opposite
 * directions depending on which build is running, and neither is what the page should see:
 *   - a Linux build serving a WINDOWS (or macOS/Android) persona reports navigator.usb, serial and
 *     hid but NOT navigator.bluetooth, which no real Windows Chrome produces.
 *   - a Windows build serving a LINUX claim reports navigator.bluetooth, which genuine Chrome on
 *     Linux does not have. Measured 2026-10-04 against genuine Chrome 154 on Linux:
 *     `'bluetooth' in navigator` is false (and ours answered getAvailability() === false, i.e.
 *     "API present, no adapter", a state genuine Linux Chrome cannot produce).
 * Hence the switch is derived from the CLAIM alone and the host is never consulted: whichever way
 * the build's default falls, one of the two switches lands the page on the right answer, and the
 * one that agrees with the default is a no-op. Reading process.platform here was the original bug,
 * and reading it to decide whether to bother was the half-fix: skipping the disable off Linux left
 * a Windows host serving a Linux persona exposing the API (measured on the r30 Windows build).
 *
 * Verified against Chromium 150's bluetooth.idl: getDevices() is gated on WebBluetoothGetDevices
 * and requestLEScan()/onadvertisementreceived on WebBluetoothScanning, both "experimental", so
 * real stable Chrome exposes exactly {constructor, getAvailability, requestDevice} - which is what
 * the enable switch produces. getAvailability() resolves false and requestDevice() rejects
 * NotFoundError on a machine with no adapter, matching a real desktop without Bluetooth hardware.
 */
/** Platforms whose stable Chrome ships Web Bluetooth. */
export const WEB_BLUETOOTH_PLATFORMS = ["windows", "macos", "mac", "android", "chromeos"];

export function webBluetoothArgs(claimedPlatform?: string): string[] {
  const claimed = (claimedPlatform ?? hostPersonaPlatform()).trim().toLowerCase();
  if (WEB_BLUETOOTH_PLATFORMS.includes(claimed)) return ["--enable-features=WebBluetooth"];
  // a Linux claim has no navigator.bluetooth on genuine Chrome, whatever this build's default is
  return ["--disable-features=WebBluetooth"];
}

/**
 * FedCM (the browser's own "Sign in with ..." prompt) back on, as in stock Chrome.
 *
 * The de-Googled base the engine is built on switches the `FedCm` feature off. A page's passive
 * `navigator.credentials.get({identity})` then fetches nothing from the identity provider and the
 * console says "FedCM was disabled in flags." Page JavaScript cannot tell (the same rejection as a
 * dismissed prompt), but the provider's server can: stock Chrome fetches /.well-known/web-identity,
 * the config, the accounts and the client metadata, and the engine fetched none of them, on every
 * profile and every site. Measured 2026-11-28 on r68 against Chrome 158 with a local identity
 * provider: with this switch the engine matched stock in 9 steps x 3 runs (same requests, headers,
 * promise results, console text and account chooser).
 *
 * `FedCm` is Chromium's own feature name, so there is nothing to gate on the engine: a build whose
 * default is already "on" takes it as a no-op.
 *
 * Nothing when the caller's own args switch the feature off (`--disable-features=FedCm`): the
 * caller's switch wins. Measured on r68, that switch makes the call reject at once with
 * NotSupportedError ("FedCM is not supported."), which no stock Chrome does, so it is not a way to
 * look like a Chrome whose user blocked "Third-party sign-in".
 */
export const FEDCM_FEATURE = "FedCm";

export function fedcmArgs(userArgs: readonly string[] = []): string[] {
  const prefix = "--disable-features=";
  const off = userArgs.some(
    (a) => typeof a === "string" && a.startsWith(prefix) && a.slice(prefix.length).split(",").some((f) => f.trim() === FEDCM_FEATURE),
  );
  return off ? [] : [`--enable-features=${FEDCM_FEATURE}`];
}

export function webrtcDefaultDenyArgs(args: string[], _webrtcIp?: unknown): string[] {
  if (args.some((a) => a.startsWith("--webrtc-ip-handling-policy") || a.startsWith("--force-webrtc-ip-handling-policy"))) {
    return [];
  }
  return ["--webrtc-ip-handling-policy=disable_non_proxied_udp"];
}

/** Switches to load unpacked extensions. Chromium needs BOTH --load-extension=<dirs> and
 * --disable-extensions-except=<dirs> (the latter keeps the listed extensions enabled while
 * everything else stays off). `paths` is a list of unpacked-extension directories. */
/** Switches that keep the cookie encryption key with the PROFILE rather than the OS keystore, so
 * the whole user data directory can be copied to another machine and still decrypt.
 *
 * `encryptionKey` derives the key from a caller-supplied secret and writes nothing to disk — prefer
 * it when the profile is synced to shared storage. `portableProfile` generates a key and stores it
 * in the profile, which is convenient but means the cookie database is effectively unencrypted at
 * rest (inherent to portability, not a flaw in it). */
export function portableArgs(portableProfile?: boolean, encryptionKey?: string): string[] {
  if (encryptionKey) return [`--profile-encryption-key=${encryptionKey}`];
  return portableProfile ? ["--portable-profile"] : [];
}

export function extensionArgs(paths?: string[]): string[] {
  if (!paths || paths.length === 0) return [];
  const joined = paths.join(",");
  return [`--load-extension=${joined}`, `--disable-extensions-except=${joined}`];
}

/** Resolve a Playwright proxy descriptor. Playwright rejects credentials in its proxy descriptor
 * for SOCKS schemes, so a socks5://user:pass@host:port proxy (the most common residential-proxy
 * shape) makes launch() fail outright. Route such a proxy through the --proxy-server engine switch
 * so the launch proceeds, and drop it from the Playwright options.
 *
 * The credentials are forwarded to the engine as --socks5-credentials: clearcote implements RFC
 * 1929 username/password authentication, which stock Chromium does not, so no local relay is
 * needed. Everything else (http/https, or SOCKS without credentials) is left to Playwright. */
const switchCache = new Map<string, boolean>();

/**
 * Whether the engine binary that will run implements the command-line switch `name`.
 *
 * Chromium switch names are NUL-terminated C-string literals in the binary, so a NUL-delimited
 * search is a capability probe that cannot collide with header names (HPACK's `proxy-authenticate`
 * is not `\0proxy-auth\0`). On Windows the switches live in chrome.dll next to the launcher, on
 * macOS in the bundle's framework (macosFrameworkBinary); elsewhere in the executable. Cached per (path, size, mtime). Any failure answers false, which
 * selects the legacy (Playwright) path — slower, never silently broken.
 *
 * WHERE A NAME WAS FOUND IS REMEMBERED ({@link switchPositions}). A launch asks for about seven names, and
 * each search used to read the binary from its start: the names sit together near the end of a 290 MB
 * chrome.dll, so one launch read about 1.8 GB (measured on r60: 7 probes, 130 to 185 ms each, 1.0 of the
 * 2.0 s a first launch took). Now a name found before is checked where it was found (its bytes are read
 * again, so the answer never comes from the file of positions alone), and a new name is searched from just
 * before the names already found, then in the rest of the file. A name the binary lacks still costs one
 * full read, as before.
 */
/**
 * Engine r54+ (pro-r54-06): `--webrtc-direct-stun` for a launch with no proxy whose WebRTC IP is this
 * machine's own (see directStunEligible in ./geoip.ts). The browser then sends real STUN binding
 * requests instead of fabricating the server-reflexive candidate, so a page's own STUN server sees the
 * request the candidate came from, as with stock Chrome. The engine re-checks that no proxy is set; a
 * proxy in the caller's own args skips it here too. Older engines never get the switch.
 */
export function webrtcDirectStunArgs(exe: string | undefined, eligible: boolean, userArgs: string[]): string[] {
  if (!eligible || userArgs.some((a) => a.startsWith("--proxy-server") || a.startsWith("--proxy-pac-url"))) return [];
  return engineSupportsSwitch(exe, "webrtc-direct-stun") ? ["--webrtc-direct-stun"] : [];
}

/**
 * For a macOS bundle executable (`X.app/Contents/MacOS/X`), the framework binary that holds the engine
 * (`X.app/Contents/Frameworks/X Framework.framework/Versions/Current/X Framework`); null for anything
 * else. The executable itself is a small launcher with no switch strings.
 */
export function macosFrameworkBinary(exe: string): string | null {
  const macosDir = dirname(exe);
  const contents = dirname(macosDir);
  if (basename(macosDir) !== "MacOS" || basename(contents) !== "Contents") return null;
  const frameworks = join(contents, "Frameworks");
  let names: string[];
  try {
    names = readdirSync(frameworks).filter((n) => n.endsWith(" Framework.framework")).sort();
  } catch {
    return null;
  }
  for (const fw of names) {
    const stem = fw.slice(0, -".framework".length);
    for (const rel of [join("Versions", "Current", stem), stem]) {
      const file = join(frameworks, fw, rel);
      try {
        if (statSync(file).isFile()) return file;
      } catch {
        /* next candidate */
      }
    }
  }
  return null;
}

export function engineSupportsSwitch(exe: string | undefined, name: string): boolean {
  try {
    if (!exe) return false;
    let file = exe;
    if (process.platform === "win32") {
      const dll = join(dirname(exe), "chrome.dll");
      if (existsSync(dll)) file = dll;
    } else {
      file = macosFrameworkBinary(exe) ?? exe;
    }
    const st = statSync(file);
    const key = `${file}|${name}|${st.size}|${Math.floor(st.mtimeMs)}`;
    const cached = switchCache.get(key);
    if (cached !== undefined) return cached;
    const needle = Buffer.from(`\0${name}\0`, "latin1");
    // Positions are kept for real engine binaries only: a small file is read whole in no time.
    const known = st.size >= switchPositions.minSize ? knownPositions(file, st.size, st.mtimeMs) : null;
    const fd = openSync(file, "r");
    let at = -1;
    try {
      const before = known?.at.get(name);
      if (before !== undefined && needleAt(fd, needle, before, st.size)) {
        at = before;
      } else {
        const start = known ? searchStart(known.at, st.size) : 0;
        at = findInFile(fd, needle, start, st.size);
        if (at < 0 && start > 0) at = findInFile(fd, needle, 0, Math.min(st.size, start + needle.length - 1));
      }
    } finally {
      closeSync(fd);
    }
    if (known && at >= 0 && known.at.get(name) !== at) {
      known.at.set(name, at);
      savePositions(known);
    }
    switchCache.set(key, at >= 0);
    return at >= 0;
  } catch {
    return false;
  }
}

const PROBE_CHUNK = 8 * 1024 * 1024;

/**
 * Where the probe keeps the offsets of the names it found, per binary (path, size, mtime in seconds; the
 * Python SDK reads and writes the same file). Offsets of switch names only, nothing secret: no
 * answer is taken from it without reading the binary at that offset, and a missing, stale or damaged file
 * only makes a probe search again. `minSize`: binaries below it are not remembered (tests use small
 * stand-ins, and searching them costs nothing). `lookBack`: how far before the first known name a search
 * for a new one starts. Tests change these; nothing else does.
 */
export const switchPositions = {
  file: (): string => join(homedir(), ".clearcote", "engine-switches.json"),
  minSize: 2 * PROBE_CHUNK,
  lookBack: 4 * PROBE_CHUNK,
  /** Binaries remembered at once; the oldest entry goes first. */
  maxFiles: 8,
};

interface KnownPositions { key: string; at: Map<string, number> }
const positionsByFile = new Map<string, KnownPositions>();

/** @internal tests: forget every probe answer and position held in memory (the file stays). */
export function resetSwitchProbe(): void {
  switchCache.clear();
  positionsByFile.clear();
}

function readPositionsFile(): Record<string, Record<string, unknown>> {
  try {
    const all = JSON.parse(readFileSync(switchPositions.file(), "utf8")) as { files?: unknown };
    if (all && typeof all.files === "object" && all.files !== null && !Array.isArray(all.files)) return all.files as Record<string, Record<string, unknown>>;
  } catch { /* none yet, or unreadable: search again */ }
  return {};
}

/** The offsets known for this binary: from memory, else from the positions file (read once per binary). */
function knownPositions(file: string, size: number, mtimeMs: number): KnownPositions {
  const key = `${resolvePath(file)}|${size}|${Math.floor(mtimeMs / 1000)}`;
  let known = positionsByFile.get(key);
  if (!known) {
    known = { key, at: new Map() };
    const stored = readPositionsFile()[key];
    if (stored && typeof stored === "object") {
      for (const [n, off] of Object.entries(stored)) {
        if (typeof off === "number" && Number.isInteger(off) && off >= 0 && off < size) known.at.set(n, off);
      }
    }
    positionsByFile.set(key, known);
  }
  return known;
}

/** Best effort: written whole to a temporary file and renamed into place; a failure only costs a later search. */
function savePositions(known: KnownPositions): void {
  let tmp: string | undefined;
  try {
    const path = switchPositions.file();
    const files = readPositionsFile();
    delete files[known.key];
    files[known.key] = Object.fromEntries(known.at);  // last = newest
    const keys = Object.keys(files);
    for (const k of keys.slice(0, Math.max(0, keys.length - switchPositions.maxFiles))) delete files[k];
    mkdirSync(dirname(path), { recursive: true });
    tmp = `${path}.${process.pid}.${threadId}.tmp`;  // per thread, as in Python and .NET: two workers never share one
    writeFileSync(tmp, JSON.stringify({ v: 1, files }));
    renameSync(tmp, path);
  } catch {
    // read-only home, a concurrent writer on Windows: nothing depends on it
    try { if (tmp) rmSync(tmp, { force: true }); } catch { /* nothing was written */ }
  }
}

/** Whether the bytes at `offset` are `needle`. */
function needleAt(fd: number, needle: Buffer, offset: number, size: number): boolean {
  if (offset < 0 || offset + needle.length > size) return false;
  const got = Buffer.alloc(needle.length);
  return readSync(fd, got, 0, needle.length, offset) === needle.length && got.equals(needle);
}

/** Where a search for a new name starts: `lookBack` before the first name already found, on a chunk boundary. */
function searchStart(at: Map<string, number>, size: number): number {
  if (at.size === 0) return 0;
  let first = Infinity;
  for (const off of at.values()) if (off < first) first = off;  // no spread: a huge entry must not throw
  if (!(first >= 0 && first < size)) return 0;
  return Math.max(0, Math.floor((first - switchPositions.lookBack) / PROBE_CHUNK) * PROBE_CHUNK);
}

/** The offset of the first `needle` that lies wholly in [from, to), or -1. */
function findInFile(fd: number, needle: Buffer, from: number, to: number): number {
  const keep = needle.length - 1;
  const buf = Buffer.allocUnsafe(keep + PROBE_CHUNK);
  let carry = 0;  // bytes kept from the end of the previous read, at buf[0..carry)
  for (let pos = from; pos < to;) {
    const n = readSync(fd, buf, carry, Math.min(PROBE_CHUNK, to - pos), pos);
    if (n <= 0) break;
    const len = carry + n;
    const i = buf.subarray(0, len).indexOf(needle);
    if (i !== -1) return pos - carry + i;
    pos += n;
    carry = Math.min(keep, len);
    buf.copy(buf, 0, len - carry, len);
  }
  return -1;
}

/**
 * A string literal only engines from 154 r37 carry: the persona schema-4 GPU pool's Intel Arc row. Pool tables are
 * frozen with their schema (3 keeps r36's rows, which name this chip "Arc(TM) Pro"), so the literal stays in every
 * later engine, and {@link engineSupportsSwitch}'s NUL-delimited search finds it like a switch name.
 */
/** Only an engine that takes its persona from the persona service (156 r51+) answers this switch. */
export const PERSONA_SERVICE_MARKER = "cc-persona-host-facts";
export const SCHEMA4_ENGINE_MARKER = "ANGLE (Intel, Intel(R) Arc(TM) Graphics (0x00007D55) Direct3D11 vs_5_0 ps_5_0, D3D11)";

/**
 * Warn (never throw) for each option the resolved engine cannot honour: Chromium ignores an
 * unknown switch, so an older engine launches fine — but silently, which is worse than a warning.
 */
export function warnUnsupportedEngineOptions(exe: string | undefined, fingerprint: Record<string, unknown>, proxy: PwProxy | undefined, quiet?: boolean): string[] {
  const out: string[] = [];
  try {
    // Each schema arrived with an engine: 2 with 151 r19 (--fingerprint-schema itself), 3 with 154 r36 (which also
    // introduced --block-third-party-cookies), 4 with 154 r37 (SCHEMA4_ENGINE_MARKER), 5 with 155 r45 and 7 with the
    // persona service (156 r51, PERSONA_SERVICE_MARKER). An engine knows nothing of a schema past its own newest and
    // derives that one instead, silently. r45 left no marker, so 5 is only caught on engines before r37.
    const schema = String(fingerprint.personaSchema ?? "");
    if (schema === "2" && !engineSupportsSwitch(exe, "fingerprint-schema"))
      out.push("clearcote: personaSchema: 2 (engine r19+) is not supported by this engine build and is ignored; upgrade the engine to use it.");
    if (schema === "3" && !engineSupportsSwitch(exe, "block-third-party-cookies"))
      out.push("clearcote: personaSchema: 3 (engine 154 r36+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (schema === "4" && !engineSupportsSwitch(exe, SCHEMA4_ENGINE_MARKER))
      out.push("clearcote: personaSchema: 4 (engine 154 r37+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (schema === "5" && !engineSupportsSwitch(exe, SCHEMA4_ENGINE_MARKER))
      out.push("clearcote: personaSchema: 5 (engine 155 r45+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (schema === "7" && !engineSupportsSwitch(exe, PERSONA_SERVICE_MARKER))
      out.push("clearcote: personaSchema: 7 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (schema === "8" && !engineSupportsSwitch(exe, PERSONA_SERVICE_MARKER))
      out.push("clearcote: personaSchema: 8 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (schema === "9" && !engineSupportsSwitch(exe, PERSONA_SERVICE_MARKER))
      out.push("clearcote: personaSchema: 9 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (schema === "10" && !engineSupportsSwitch(exe, PERSONA_SERVICE_MARKER))
      out.push("clearcote: personaSchema: 10 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
    if (fingerprint.realGpuHost && !engineSupportsSwitch(exe, "fingerprint-gpu-backend-real"))
      out.push("clearcote: realGpuHost (engine r19+) is not supported by this engine build and is ignored; upgrade the engine to use it.");
    const { server, username, password } = proxy ? proxyCredentials(proxy) : { server: "", username: "", password: "" };
    if (server && /^socks/i.test(server) && (username || password) && !engineSupportsSwitch(exe, "socks5-credentials"))
      out.push("clearcote: this engine build cannot authenticate to a SOCKS5 proxy (needs r17+); the proxy will reject the connection.");
    if (!quiet) for (const m of out) console.warn(m);
  } catch { /* never block a launch over a warning */ }
  return out;
}

function decodeUserinfo(s: string): string {
  try { return decodeURIComponent(s); } catch { return s; } // malformed %-escape: take it literally
}

/**
 * The credentials a proxy descriptor carries, and its server with any userinfo removed.
 *
 * `socks5://user:pass@host:1080` is the shape most proxy providers hand out, so credentials written
 * into the URL count exactly like the `username`/`password` fields (which win when both are given,
 * as in {@link toProxySpec}). Userinfo is percent-decoded, like a browser reads it, and split at the
 * LAST '@' of the authority, like the WHATWG URL parser, so an unescaped '@' in a password survives.
 */
export function proxyCredentials(proxy: PwProxy): { server: string; username: string; password: string } {
  const raw = (proxy.server ?? "").trim();
  let server = raw;
  let urlUser = "";
  let urlPass = "";
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*:\/\/)([^/?#]*)(.*)$/s.exec(raw);
  const at = m ? m[2].lastIndexOf("@") : -1;
  if (m && at >= 0) {
    const info = m[2].slice(0, at);
    const colon = info.indexOf(":");
    urlUser = decodeUserinfo(colon < 0 ? info : info.slice(0, colon));
    urlPass = colon < 0 ? "" : decodeUserinfo(info.slice(colon + 1));
    server = m[1] + m[2].slice(at + 1) + m[3];
  }
  return { server, username: proxy.username || urlUser, password: proxy.password || urlPass };
}

export function resolveProxy(proxy: PwProxy | undefined, engineSupportsProxyAuth = false): { args: string[]; proxy: PwProxy | undefined } {
  if (!proxy || typeof proxy !== "object") return { args: [], proxy };
  // Credentials count wherever they were written. Reading only the fields used to send a
  // socks5://user:pass@host proxy to Playwright, which rebuilds the server as scheme://host:port:
  // the browser then offered the proxy no authentication at all.
  const { server, username, password } = proxyCredentials(proxy);
  const hasCreds = !!(username || password);
  const isSocks = /^socks/i.test(server);
  // http(s) credentials go to the engine only when it implements --proxy-auth (r19+). Older
  // engines keep Playwright's handling: it works, at the cost of the interception side effects.
  // Routing blindly would strip the credentials from Playwright and hand them to a switch the
  // engine ignores: every request 407s.
  const isHttp = /^https?:\/\//i.test(server) && engineSupportsProxyAuth;
  if (server && hasCreds && (isSocks || isHttp)) {
    // `server` has no userinfo; the engine takes it via its own switch. Userinfo left in
    // --proxy-server is rejected by Chromium's proxy parser and the entry dropped: every request
    // then fails with ERR_NO_SUPPORTED_PROXIES (measured on r27).
    // An http(s) proxy WITH credentials also goes to the engine (--proxy-auth, clearcote r19+):
    // credentials given to Playwright make its driver enable Fetch interception and
    // Network.setCacheDisabled for the whole context -- a transport tell unrelated to the persona.
    const args = [`--proxy-server=${server}`, `${isSocks ? "--socks5-credentials=" : "--proxy-auth="}${username}:${password}`];
    const bypass = (proxy.bypass ?? "").trim();
    if (bypass) args.push(`--proxy-bypass-list=${bypass}`);
    return { args, proxy: undefined };
  }
  // Left to Playwright. It drops userinfo from the server, so credentials written there are handed
  // over as the fields it reads (an http proxy on an engine without --proxy-auth).
  if (server !== (proxy.server ?? "").trim()) {
    return { args: [], proxy: { ...proxy, server, ...(username ? { username } : {}), ...(password ? { password } : {}) } };
  }
  return { args: [], proxy };
}

// ── GPU launch defaults ─────────────────────────────────────────────────────────────────────────

/**
 * Playwright launch defaults the SDK removes.
 *
 * `--enable-automation` keeps the engine's AutomationControlled feature off. `--enable-unsafe-swiftshader`
 * is added by Playwright (1.49+) to every Chromium launch; it lets WebGL fall back to SwiftShader
 * software rendering, which real Chrome no longer does for WebGL. Stripping it on its own is NOT
 * safe: measured on a GPU-less Linux host, a HEADED launch then has no WebGL at all. It is only
 * removed together with {@link gpuBlocklistArgs}, which restores WebGL through the normal GPU path.
 * `--hide-scrollbars` is added by Playwright to every HEADLESS launch; with it the page measures 0 px
 * scrollbars, while genuine Chrome shows 15 px on Windows -- headed OR plain `--headless=new` (measured on
 * Chrome 154). Stripping it only restores Chrome's own default; it is a no-op headed.
 * `--disable-popup-blocking` is added by Playwright to every launch; with it a page script's `window.open`
 * without a user gesture opens a popup, while genuine Chrome blocks it (measured 2026-10-28: real Chrome
 * 155/156 without the switch blocked, r53 with it opened). Stripping it restores Chrome's blocker; popups
 * opened by a click or from `page.evaluate` (a user gesture) still open.
 * `--disable-ipc-flooding-protection` is added by Playwright to every launch; with it all 300 of 300 rapid
 * `history.replaceState()` calls take effect, where genuine Chrome ignores those past 200 within 10 s, which a
 * page can count (measured 2026-11-02: r56 through the SDK 300/300 every run; r56 without the switch 200,
 * as plain Chrome; plain Chrome with the switch 300). Note for automation: a script that changes the URL more
 * than 200 times in 10 s now sees the extra calls ignored, as in Chrome; `args: ["--disable-ipc-flooding-protection"]`
 * turns the protection back off.
 * `--use-angle` (bare, no value) is added by Playwright 1.51 and older to every HEADLESS launch on macOS (a
 * workaround for Chromium bug 1407025); the engine reads it as an empty ANGLE backend and starts the GPU
 * process with --use-gl=disabled, so the page gets NO WebGL (measured 2026-12-10 on an M2 Pro: r67 and r73
 * macOS, playwright-core 1.49.1, getContext('webgl') null; stripped, ANGLE Metal as the persona claims; the
 * Python driver 1.65 and playwright-core 1.52+ never add it). Only the bare form is listed, so a
 * `--use-angle=<backend>` from the SDK or the caller is untouched, and it is a no-op elsewhere.
 * A caller's own `ignoreDefaultArgs` always wins.
 */
export const DEFAULT_IGNORED_ARGS: readonly string[] = ["--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle"];

/**
 * `--ignore-gpu-blocklist` for headed launches and for every launch on Windows.
 *
 * Headed on a host without a usable GPU (a VPS under Xvfb), Chromium's blocklist disables WebGL
 * outright once the SwiftShader fallback flag is gone; this flag lets WebGL run anyway. On Windows,
 * the blocklist also refuses WebGPU on the Microsoft Basic Render Driver found on GPU-less VMs.
 * Headless Linux already renders WebGL through SwiftShader regardless (measured), so nothing is
 * added there. Not added when the caller already passes it.
 */
export const MOCK_KEYCHAIN_SWITCH = "--use-mock-keychain";

/**
 * `--use-mock-keychain` on macOS: the native build is unsigned, so Chromium asks for the "Chromium Safe
 * Storage" keychain item on every launch. Denying is harmless, but the prompt blocks an unattended run.
 * Nothing elsewhere, and nothing when the caller already passes it.
 */
export function macosKeychainArgs(platform: string = process.platform, userArgs: readonly string[] = []): string[] {
  if (platform !== "darwin" || userArgs.includes(MOCK_KEYCHAIN_SWITCH)) return [];
  return [MOCK_KEYCHAIN_SWITCH];
}

export function gpuBlocklistArgs(headed: boolean, platform: NodeJS.Platform = process.platform, userArgs: readonly string[] = []): string[] {
  if (!headed && platform !== "win32") return [];
  if (userArgs.includes("--ignore-gpu-blocklist")) return [];
  return ["--ignore-gpu-blocklist"];
}

/**
 * Whether `DISPLAY` names an X server this process can reach. ANGLE's OpenGL backend opens an X
 * display even for a headless browser: measured on a GPU-less Linux host, `--use-angle=gl` without
 * one leaves WebGL disabled ("Could not open the default X display"); with one (an Xvfb) it renders
 * through Mesa. A local `:N` display is checked for its socket; a `host:N` display is trusted.
 */
export function xDisplayAvailable(env: NodeJS.ProcessEnv = process.env): boolean {
  const disp = (env.DISPLAY ?? "").trim();
  if (!disp) return false;
  if (disp.startsWith(":")) {
    const num = disp.slice(1).split(".")[0];
    return /^\d+$/.test(num) && existsSync(`/tmp/.X11-unix/X${num}`);
  }
  return true;
}

/** Library directories searched for Mesa's EGL (Debian/Ubuntu multiarch, Fedora/RHEL lib64, Arch). */
export const EGL_LIB_DIRS: readonly string[] = [
  "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
  "/usr/lib64", "/lib64", "/usr/lib", "/lib",
];

/**
 * Whether Mesa can render WebGL over EGL with no X display (`--use-angle=gl-egl`). Measured on a
 * GPU-less Linux host: with no display, `gl-egl` renders through Mesa's llvmpipe
 * with the same limits as the X display path (16384 textures, 1024 vertex uniform vectors), and genuine
 * Chrome on that path reports the same. It needs the system `libEGL.so.1`, Mesa's EGL vendor library and
 * a software rasterizer driver. Without libEGL the browser has no WebGL at all, not even the SwiftShader
 * fallback, so this answers true only when all three are present.
 */
export function mesaEglAvailable(libDirs: readonly string[] = EGL_LIB_DIRS): boolean {
  const has = (name: string) => libDirs.some((d) => existsSync(join(d, name)));
  if (!has("libEGL.so.1") || !has("libEGL_mesa.so.0")) return false;
  if (has("dri/swrast_dri.so") || has("dri/kms_swrast_dri.so")) return true;
  // Mesa 24.2+ keeps its drivers in libgallium-<version>.so
  return libDirs.some((d) => {
    try {
      return readdirSync(d).some((f) => /^libgallium-.*\.so$/.test(f));
    } catch {
      return false;
    }
  });
}

/** Whether the system `libEGL.so.1` is here, of any vendor (Mesa, NVIDIA), also through LD_LIBRARY_PATH. */
export function eglLibraryAvailable(libDirs: readonly string[] = EGL_LIB_DIRS, env: NodeJS.ProcessEnv = process.env): boolean {
  const own = (env.LD_LIBRARY_PATH ?? "").split(":").filter(Boolean);
  return [...own, ...libDirs].some((d) => existsSync(join(d, "libEGL.so.1")));
}

export const WEBGL_FALLBACK_WARNING =
  "this machine has no EGL library (libEGL.so.1) and no X display, so a Linux persona cannot render WebGL " +
  "through Mesa and pages would get no WebGL at all. WebGL runs on SwiftShader instead, whose limits differ from " +
  "a real Linux Chrome's. Install Mesa's EGL for a closer match (Debian/Ubuntu: apt-get install -y libegl1), or " +
  "run under Xvfb.";

/**
 * The ANGLE backend whose WebGL surface matches the platform the page is TOLD it is, on a Linux host
 * (mirrors Python's gpu_backend_args; measured 2026-10-06 and 2026-10-08 on a GPU-less Linux host
 * against real captures).
 *
 * A persona's renderer string names a GPU and an API; the limits, the API suffix and the extension
 * list the page reads next to it come from whichever backend actually renders (the engine only ever
 * lowers limits).
 *
 * - A **Windows** claim names Direct3D11. ANGLE's OpenGL backend (Mesa) clamps
 *   MAX_VERTEX_UNIFORM_VECTORS to 1024, which no real Direct3D11 Intel machine reports (0 of 129
 *   captures; they report 4096). SwiftShader reports 4096, and the HLSL shader dialect makes its
 *   translations match: `--use-angle=swiftshader-webgl`, the engine's own headless default.
 * - A **Linux** claim names Mesa. Real Linux Chrome shows the `OpenGL ES 3.2` form of the renderer
 *   string four to one over desktop `OpenGL 4.x` (63 vs 16 decontaminated captures, SC 180), and Mesa
 *   over EGL (`--use-angle=gl-egl`) reproduces that form, its extension set (an exact match for 60 of
 *   63 captures) and its limits — with or without an X display, headed or headless (measured under
 *   Xvfb). So a Linux claim gets `gl-egl` whenever the host has Mesa's EGL (mesaEglAvailable), in
 *   BOTH modes, so headless and headed show one WebGL surface. Without EGL but with an X display,
 *   `--use-angle=gl` (desktop GL, the rarer real form).
 * - A Linux claim with no display and no `libEGL.so.1` at all had NO WebGL context (measured 2026-12-30,
 *   headless on Debian 12: Playwright's install-deps does not add libegl1). It gets
 *   `--use-angle=swiftshader-webgl`, which renders there, and a warning once per process that names the
 *   package. A libEGL without Mesa's vendor library (an NVIDIA driver) is left to the engine, so a real
 *   GPU is never swapped for software.
 * - Mesa needs `--ignore-gpu-blocklist` on a GPU-less host or Chromium disables WebGL outright.
 *   Headed launches already carry it (gpuBlocklistArgs); headless ones get it here. That holds for
 *   a caller's OWN `--use-angle=` / `--use-gl=` too: measured, a headless launch with the caller's
 *   `gl-egl` or `gl` and no blocklist override had NO WebGL context at all, a louder tell than any
 *   backend. Their backend choice is kept; only the override is added.
 *
 * `claimedPlatform` undefined (pass-through: no persona) adds nothing, nor does a host other than
 * Linux. `mesaEgl` and `eglLibrary` undefined probe this host; tests pass true/false.
 */
export function gpuBackendArgs(
  claimedPlatform: string | undefined,
  headed: boolean,
  platform: NodeJS.Platform = process.platform,
  userArgs: readonly string[] = [],
  env: NodeJS.ProcessEnv = process.env,
  mesaEgl?: boolean,
  eglLibrary?: boolean,
  quiet?: boolean,
): string[] {
  if (claimedPlatform === undefined || platform !== "linux") return [];
  const blocklist = headed || userArgs.includes("--ignore-gpu-blocklist") ? [] : ["--ignore-gpu-blocklist"];
  if (userArgs.some((a) => a.startsWith("--use-angle=") || a.startsWith("--use-gl="))) {
    return blocklist;  // the caller chose the backend; Mesa still needs the blocklist override
  }
  const claim = claimedPlatform.trim().toLowerCase();
  if (claim === "windows") return ["--use-angle=swiftshader-webgl"];
  if (claim === "linux") {
    let backend: string;
    if (mesaEgl ?? mesaEglAvailable()) backend = "--use-angle=gl-egl";
    else if (xDisplayAvailable(env)) backend = "--use-angle=gl";
    else if (eglLibrary ?? eglLibraryAvailable(EGL_LIB_DIRS, env)) return []; // another vendor's EGL: the engine picks its own backend
    else {
      warnOnce("webgl-no-egl", WEBGL_FALLBACK_WARNING, quiet);
      return ["--use-angle=swiftshader-webgl"];
    }
    return [backend, ...blocklist];
  }
  return [];
}

// ── software WebGPU under a desktop claim (155 r47+) ────────────────────────────────────────────

/** What the engine's pro-r47-04 patch needs to let a software WebGPU adapter wear the persona: Chromium's
 * own WebGPU-on-SwiftShader opt-ins. Playwright adds the last one itself (and the SDK strips it again,
 * DEFAULT_IGNORED_ARGS), so it may already be on the line. */
export const SOFTWARE_WEBGPU_ARGS: readonly string[] = ["--use-webgpu-adapter=swiftshader", "--enable-unsafe-webgpu", "--enable-unsafe-swiftshader"];
/** The marker switch engine r48 introduces. */
export const SOFTWARE_WEBGPU_SWITCH = "fingerprint-software-webgpu";
/** pro-r47-04: the first engine whose software adapter wears the persona. */
export const SOFTWARE_WEBGPU_MIN_REVISION = 47;
const PRO_REVISION = /-r(\d+)(?!\d)/;

/**
 * The PRO revision of the engine at `exe`, read from its path, or undefined when the path does not
 * carry one. An auto-downloaded engine lives in a directory named after its tag
 * (`pro-155.0.8059.39-r47`); a binary the caller named by any other path answers undefined, and the
 * engine's own switches decide ({@link engineSupportsSwitch}).
 */
export function engineRevision(exe: string | null | undefined): number | undefined {
  let found: number | undefined;
  for (const part of String(exe ?? "").split(/[\\/]+/)) {
    const m = PRO_REVISION.exec(part);
    if (m) found = Number(m[1]);  // the deepest component wins
  }
  return found;
}

/**
 * Whether Playwright's own `--enable-unsafe-swiftshader` reaches the command line. It does unless the
 * launch ignores it: the SDK's default strip (`ignoreDefaultArgs` unset -> DEFAULT_IGNORED_ARGS),
 * `ignoreDefaultArgs: true` (every default dropped) or a caller's list that names it.
 */
export function playwrightKeepsUnsafeSwiftshader(ignoreDefaultArgs: string[] | boolean | null | undefined): boolean {
  if (ignoreDefaultArgs == null || ignoreDefaultArgs === true) return false;
  if (ignoreDefaultArgs === false) return true;
  return !ignoreDefaultArgs.includes("--enable-unsafe-swiftshader");
}

/**
 * The switches that give a Windows or macOS claim on a Linux host a WebGPU adapter in the persona's
 * name, on an engine that can dress one (pro-r47-04, engine r47+; mirrors Python's software_webgpu_args).
 *
 * Without that patch the same three switches expose a raw SwiftShader adapter (`isFallbackAdapter`
 * true, architecture "swiftshader") under the persona's NVIDIA/Intel renderer string, which is worse
 * than no adapter at all, so they are gated: the engine's revision from its path
 * ({@link engineRevision}) at or past 47, or the marker switch the r48 engine carries
 * (`--fingerprint-software-webgpu`, engineSupportsSwitch). `present` lists the switches already on the
 * line (the caller's, the SDK's and Playwright's own `--enable-unsafe-swiftshader` when it is kept);
 * none is added twice. A Linux claim renders through Mesa (gpuBackendArgs) and a pass-through launch
 * has no persona: nothing for either, nor on any host but Linux.
 */
export function softwareWebgpuArgs(
  exe: string | null | undefined,
  claimedPlatform: string | undefined,
  platform: NodeJS.Platform = process.platform,
  present: readonly string[] = [],
): string[] {
  if (claimedPlatform === undefined || platform !== "linux") return [];
  const claim = claimedPlatform.trim().toLowerCase();
  if (claim !== "windows" && claim !== "macos") return [];
  const rev = engineRevision(exe);
  if (!((rev !== undefined && rev >= SOFTWARE_WEBGPU_MIN_REVISION) || engineSupportsSwitch(exe ?? undefined, SOFTWARE_WEBGPU_SWITCH))) return [];
  return SOFTWARE_WEBGPU_ARGS.filter((a) => !present.includes(a));
}

// ── new engine switches (152 r22+) ──────────────────────────────────────────────────────────────

/** Switches introduced in engine 152 r22 or later, with what the caller asked for. Gated per binary;
 * the engine each one needs is in {@link GATED_ENGINE_SWITCH_MINIMUM} (152 r22 when not listed). */
export const GATED_ENGINE_SWITCHES: Readonly<Record<string, string>> = {
  "--fingerprint-passthrough": "fingerprint: \"off\" (pass-through debug mode)",
  "--disable-fingerprint-voices": "fingerprintVoices: false",
  "--transparent-proxy": "transparentProxy: true",
  // r60: one canvas/WebGL noise seed per profile. Warned, not quiet: an older engine would keep
  // per-site noise, the opposite of what was asked.
  "--fingerprint-noise-per-profile": "noisePerProfile: true",
  // r70: WebGL readback noise off on its own. Warned: an older engine would keep the WebGL noise.
  "--disable-webgl-noise": "webglNoise: false",
};

/** The engine a {@link GATED_ENGINE_SWITCHES} entry needs, named in its warning, when it is not 152 r22. */
export const GATED_ENGINE_SWITCH_MINIMUM: Readonly<Record<string, string>> = {
  "--fingerprint-noise-per-profile": "r60",
  "--disable-webgl-noise": "r70",
};

/**
 * Third-party cookie switches, dropped WITHOUT a warning on an engine that lacks them. Every launch
 * sends one (cookies are allowed unless `allowThirdPartyCookies: false`), so a warning would fire on
 * every launch of an older build, and dropping them keeps that build's own behaviour: an engine
 * before 152 r22 cannot allow them, and one before 154 r36 blocks by default, which is what the
 * block switch asks for anyway.
 */
export const QUIET_GATED_ENGINE_SWITCHES: readonly string[] = [
  "--allow-third-party-cookies", "--block-third-party-cookies",
  // r57 noise style (flatAreaNoise / webglReadMargin): an older engine already noises flat areas and
  // has no read margin, so dropping them keeps exactly what was asked for or what that engine does.
  "--fingerprint-noise-flat-areas", "--fingerprint-webgl-no-read-margin",
];

/**
 * Drop any 152 r22+ switch (r60+ for noisePerProfile, r70+ for webglNoise) the engine that will run does not implement, with a warning.
 *
 * Chromium ignores unknown switches silently, so an older engine would launch without the feature
 * and without saying so. Detection is the same NUL-delimited literal probe as {@link engineSupportsSwitch}.
 */
export function gateEngineSwitches(exe: string | undefined, args: string[], quiet?: boolean): { args: string[]; warnings: string[] } {
  const warnings: string[] = [];
  // A pass-through launch sends --disable-fingerprint-voices itself (PASSTHROUGH_HOST_SWITCHES): an engine
  // without it drops it with no warning, which would name an option the caller never set. Both switches
  // arrived with 152 r22, so that engine already gets the warning about pass-through.
  const passthrough = args.includes("--fingerprint-passthrough");
  const out = args.filter((a) => {
    const name = a.split("=")[0];
    if (QUIET_GATED_ENGINE_SWITCHES.includes(name)) return engineSupportsSwitch(exe, name.slice(2));
    const what = GATED_ENGINE_SWITCHES[name];
    if (!what) return true;
    if (engineSupportsSwitch(exe, name.slice(2))) return true;
    if (name === "--disable-fingerprint-voices" && passthrough) return false;
    const min = GATED_ENGINE_SWITCH_MINIMUM[name] ?? "152 r22";
    warnings.push(`clearcote: ${what} needs engine ${min} or newer; this engine ignores it, so it was not applied.`);
    return false;
  });
  if (!quiet) for (const w of warnings) console.warn(w);
  return { args: out, warnings };
}

/**
 * Launch switches for the non-fingerprint engine options.
 *
 * Third-party cookies are allowed, as in stock Chrome, unless `allowThirdPartyCookies: false`. The
 * engine allows them on its own from 154 r36; 152 r22 to r35 block by default and allow only with
 * `--allow-third-party-cookies`, so that switch goes on every launch that does not block, and
 * `false` sends `--block-third-party-cookies` (154 r36+; older builds already block). Exactly one.
 *
 * `transparentProxy` is only meaningful with a proxy: it removes what an origin or page can observe
 * about the proxy (the `Proxy-Connection` header on plain-HTTP requests, and proxy-shaped
 * DNS/connect/TLS timing). Without a proxy it is dropped with a note.
 */
export function engineExtrasArgs(
  o: { allowThirdPartyCookies?: boolean; transparentProxy?: boolean },
  proxy: PwProxy | undefined,
  quiet?: boolean,
): string[] {
  const args: string[] = [];
  args.push(o.allowThirdPartyCookies === false ? "--block-third-party-cookies" : "--allow-third-party-cookies");
  if (o.transparentProxy === true) {
    if (proxy?.server) args.push("--transparent-proxy");
    else if (!quiet) console.warn("clearcote: transparentProxy has no effect without a proxy; ignored.");
  }
  return args;
}

// ── stock DevTools Runtime behaviour (engine r32+) ─────────────────────────────────────────────────

/** The engine holds back part of what V8 reports to a DevTools client (patch 110), so with Playwright
 * setContent() times out, page.on("console") / page.on("pageerror") receive nothing, and exposeFunction() /
 * exposeBinding() stop working after a navigation. Engine r32 (patch 1043) restores stock Chromium for these
 * with this switch. Off by default: pages can observe some of the restored Runtime behaviour. */
export const STOCK_RUNTIME_SWITCH = "--disable-runtime-suppression";
export const STOCK_RUNTIME_ENV = "CLEARCOTE_STOCK_RUNTIME";
const STOCK_RUNTIME_ON = ["1", "true", "yes", "on"];

/** The `stockRuntime` option: an explicit value wins; unset follows CLEARCOTE_STOCK_RUNTIME (on for
 * 1/true/yes/on, off otherwise). */
export function stockRuntimeWanted(value?: unknown): boolean {
  return optionOn(value, STOCK_RUNTIME_ENV);
}

/** An on/off SDK option: an explicit value wins; unset follows the environment variable `env` (on for
 * 1/true/yes/on, off otherwise). */
function optionOn(value: unknown, env: string): boolean {
  if (value === undefined || value === null) return STOCK_RUNTIME_ON.includes((process.env[env] ?? "").trim().toLowerCase());
  if (typeof value === "string") return STOCK_RUNTIME_ON.includes(value.trim().toLowerCase()); // "0" from a config file is off
  return !!value;
}

/**
 * `[--disable-runtime-suppression]` when `stockRuntime` is on and the engine that will run has the switch; else
 * nothing. It is a normal browser argument, not a persona switch (personaenv.ts leaves it on the command line). An
 * engine without it (r31, open builds) would ignore it without a word, so it is not passed and the SDK says so once
 * per process (quiet and CLEARCOTE_NO_WARN silence it without using it up). A caller who already put it in `args`
 * gets it once.
 */
export function stockRuntimeArgs(exe: string | undefined, enabled: unknown, userArgs: readonly string[], quiet?: boolean): string[] {
  if (!stockRuntimeWanted(enabled)) return [];
  if (!engineSupportsSwitch(exe, STOCK_RUNTIME_SWITCH.slice(2))) {
    warnOnce("stock-runtime-unsupported",
      "stockRuntime (CLEARCOTE_STOCK_RUNTIME) is on, but this engine does not support it (it needs an engine from " +
      "r32 on), so the browser starts without it.", quiet);
    return [];
  }
  return userArgs.includes(STOCK_RUNTIME_SWITCH) ? [] : [STOCK_RUNTIME_SWITCH];
}

/** Whether a browser launched from `exe` with `args` has the switch in effect (the console note is left out then). */
export function stockRuntimeOn(exe: string | undefined, args: readonly string[]): boolean {
  return args.includes(STOCK_RUNTIME_SWITCH) && engineSupportsSwitch(exe, STOCK_RUNTIME_SWITCH.slice(2));
}

/** A cloud browser does not take `stockRuntime`: say so once per process when it is on. */
export function warnStockRuntimeCloud(enabled: unknown, quiet?: boolean): void {
  if (!stockRuntimeWanted(enabled)) return;
  warnOnce("stock-runtime-cloud",
    "stockRuntime (CLEARCOTE_STOCK_RUNTIME) only applies to local and Docker launches; a cloud browser does not " +
    "take it, so it was not applied.", quiet);
}

// ── Runtime.addBinding bindings across navigations (engine r54+) ───────────────────────────────────

/** Patch 110 also keeps Runtime.addBinding bindings out of documents created after the binding was added, so with
 * Playwright exposeFunction() / exposeBinding() fail after page.goto() or a reload (clearcote-browser#43). Engine
 * r54 (pro-r54-04) restores only that with this switch and leaves the rest of the suppression on. Off by default. A
 * binding exists only when the client adds one, so a launch that adds none looks the same to a page; one that does
 * shows the page that binding's global (Playwright: __playwright__binding__), as stock Chrome does. stockRuntime
 * already includes it. */
export const RUNTIME_BINDINGS_SWITCH = "--enable-runtime-bindings";
export const RUNTIME_BINDINGS_ENV = "CLEARCOTE_RUNTIME_BINDINGS";

/** The `runtimeBindings` option: an explicit value wins; unset follows CLEARCOTE_RUNTIME_BINDINGS. */
export function runtimeBindingsWanted(value?: unknown): boolean {
  return optionOn(value, RUNTIME_BINDINGS_ENV);
}

/**
 * `[--enable-runtime-bindings]` when `runtimeBindings` is on and the engine that will run has the switch; else
 * nothing. `present` is the command line so far (the SDK's and the caller's): with stockRuntime's switch on it the
 * bindings are already restored, and a switch the caller wrote is not added twice. Not a persona switch
 * (personaenv.ts leaves it on the command line). An engine without it would ignore it without a word, so it is not
 * passed and the SDK says so once per process (quiet and CLEARCOTE_NO_WARN silence it without using it up).
 */
export function runtimeBindingsArgs(exe: string | undefined, enabled: unknown, present: readonly string[] = [], quiet?: boolean): string[] {
  if (!runtimeBindingsWanted(enabled)) return [];
  const have = present.map(String);
  if (have.includes(STOCK_RUNTIME_SWITCH)) return [];
  if (!engineSupportsSwitch(exe, RUNTIME_BINDINGS_SWITCH.slice(2))) {
    warnOnce("runtime-bindings-unsupported",
      "runtimeBindings (CLEARCOTE_RUNTIME_BINDINGS) is on, but this engine does not support it (it needs an engine " +
      "from r54 on), so exposeFunction() and exposeBinding() stop working after a navigation. stockRuntime: true " +
      "(engine r32+) also restores them.", quiet);
    return [];
  }
  return have.includes(RUNTIME_BINDINGS_SWITCH) ? [] : [RUNTIME_BINDINGS_SWITCH];
}

/** Whether a browser launched from `exe` with `args` has the switch in effect (the bindings note is left out then). */
export function runtimeBindingsOn(exe: string | undefined, args: readonly string[]): boolean {
  return args.includes(RUNTIME_BINDINGS_SWITCH) && engineSupportsSwitch(exe, RUNTIME_BINDINGS_SWITCH.slice(2));
}

/** A cloud browser does not take `runtimeBindings`: say so once per process when it is on. */
export function warnRuntimeBindingsCloud(enabled: unknown, quiet?: boolean): void {
  if (!runtimeBindingsWanted(enabled)) return;
  warnOnce("runtime-bindings-cloud",
    "runtimeBindings (CLEARCOTE_RUNTIME_BINDINGS) only applies to local and Docker launches; a cloud browser does " +
    "not take it, so it was not applied.", quiet);
}
