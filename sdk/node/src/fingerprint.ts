// Maps the SDK's fingerprint options to the Clearcote Chromium command-line switches.
// Switch names mirror components/ungoogled/ungoogled_switches.cc (see patches/000-fingerprint-switches.patch).

import { gzipSync } from "node:zlib";
import { existsSync, readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { resolveLanguages } from "./languages.js";
import { captureForEngine } from "./angledeviceid.js";

export interface FingerprintOptions {
  /**
   * Master fingerprint seed (the per-eTLD+1 farbling root). Same seed => the same stable
   * identity across launches; different seeds => unlinkable identities. Any string or number
   * is accepted (non-numeric seeds are hashed engine-side — they will not crash the renderer).
   *
   * `"off"` is pass-through, for telling whether a problem comes from the persona or from the
   * environment: no persona, the host's own GPU and voices, and no timezone, language or location
   * taken from the IP address (only the ones set here; `geoip: true` still looks them up). The WebRTC
   * IP is still looked up, so WebRTC gathers candidates as Chrome does; `geoip: false` skips that too.
   * What the engine does on every launch stays, e.g. Chromium's brand list and a 48 kHz audio sample
   * rate on a host with no audio output device. Engine 152 r22+.
   */
  fingerprint?: string | number;
  /**
   * `false` keeps the host machine's real speech-synthesis voices while a persona is active, instead
   * of the persona's voice table. Use it when a target reacts badly to the persona's voice list.
   * Default (unset/`true`) keeps the persona's voices. Engine 152 r22+.
   */
  fingerprintVoices?: boolean;
  /**
   * Spoofed OS family for UA / UA-CH / navigator.platform. `"android"` is a best-effort **mobile**
   * persona (seed-selected from a Pixel/Galaxy device pool): Android UA + `Sec-CH-UA-Mobile: ?1`,
   * touch (`maxTouchPoints`), `pointer:coarse`/`hover:none`, mobile screen/DPR, Mali/Adreno WebGL,
   * `plugins=0`, and a mobile viewport (auto-sets a phone `--window-size`). On a desktop engine the
   * GPU *render* and fine page geometry stay desktop (documented residual tells) — pair with
   * `canvasBridge` for render coherence.
   */
  platform?: "windows" | "linux" | "macos" | "android";
  /** Spoofed platform version (UA-CH high-entropy). */
  platformVersion?: string;
  /** Browser brand for UA / UA-CH. */
  brand?: "Chrome" | "Edge" | "Opera" | "Vivaldi" | (string & {});
  /** Brand version. */
  brandVersion?: string;
  /**
   * TLS network persona — keep the TLS ClientHello coherent with the persona's claimed Chrome
   * version, so the network layer follows the UA instead of always emitting the build's native TLS.
   * Only the version-variant ClientHello fields change (post-quantum key-share group, ALPS
   * codepoint); the cipher list, version bounds, and per-connection extension permutation stay
   * exactly real-Chrome. Chromium-core only (Chrome/Edge/Brave/Opera share the ClientHello; brand
   * differs in headers/UA-CH, not TLS).
   *
   * - `"match-persona"` (default) / `"auto"`: follow `brandVersion`'s major; with no `brandVersion`
   *   the persona claims the browser's native version, so this is a no-op (native TLS).
   * - `"native"` / `"off"`: leave the build's native TLS unchanged.
   * - `"chrome-<major>"` or a number (e.g. `120`): pin the TLS shape to that Chromium major.
   */
  tlsProfile?: "match-persona" | "auto" | "native" | "off" | `chrome-${number}` | (string & {}) | number;
  /** WebGL UNMASKED_VENDOR string. */
  gpuVendor?: string;
  /** WebGL UNMASKED_RENDERER string. */
  gpuRenderer?: string;
  /** navigator.hardwareConcurrency. */
  hardwareConcurrency?: number;
  /** navigator.deviceMemory in GB (spec-clamps to 8 — larger values report as 8). */
  deviceMemory?: number;
  /**
   * screen.width in CSS px. NOTE: spoofing screen dimensions is a reliable block trigger on strict
   * anti-bots (a faked screen cannot be reconciled with the real window/render surface), so this is
   * opt-in and is NOT part of the `lightStealth` preset.
   * - With `fingerprint` (a seed) or `fingerprintProfile`, leave it unset: the persona already carries
   *   a coherent screen. Up to PRO r35 and on the free builds, the CSS `device-width`/`device-height`
   *   media features keep the persona's size, so an override makes `screen.width` and `matchMedia`
   *   disagree, even when it matches the host's real display.
   * - Without a persona (e.g. `lightStealth`), it stays coherent only when it equals the host's real
   *   display in CSS px at the reported `devicePixelRatio` (physical px / DPR).
   */
  screenWidth?: number;
  /** screen.height in CSS px (see the caveat on `screenWidth`). */
  screenHeight?: number;
  /** screen.availWidth in CSS px (see the caveat on `screenWidth`). */
  availWidth?: number;
  /** screen.availHeight in CSS px (see the caveat on `screenWidth`). */
  availHeight?: number;
  /** screen.colorDepth (e.g. 24). */
  colorDepth?: number;
  /** window.devicePixelRatio (e.g. 1, 1.25, 1.5). */
  devicePixelRatio?: number;
  /** navigator.maxTouchPoints (0 on a mouse-only desktop). */
  maxTouchPoints?: number;
  /**
   * Show parts of THIS computer instead of the persona's generated values, for one identity per real desktop.
   * `true` = all three parts, or pick them: `{ screen: true, touch: true, languages: true }`.
   * - `screen`: the primary display (size, work area, devicePixelRatio), read from the operating system.
   * - `touch`: navigator.maxTouchPoints as this computer reports it (Windows; 0 on macOS; Linux keeps the persona's).
   * - `languages`: the system display language, expanded the way Chrome writes it (en-GB -> en-GB,en-US,en). Behind a
   *   proxy with geoip on, the proxy's exit keeps deciding the languages.
   * A value you set yourself (screenWidth, maxTouchPoints, acceptLanguage) always wins. Off by default: every profile
   * on one computer then shares these values, which links profiles more easily, and servers and containers have no
   * real display (the launch then keeps the generated value and says so once). Not available for cloud or Docker
   * launches. Measured on a detection service's tampering score: this computer's touch value lowered it in 25 of 27
   * paired runs and its real monitor in 16 of 16 (see ./realcomputer.ts).
   */
  realComputer?: boolean | { screen?: boolean; touch?: boolean; languages?: boolean };
  /**
   * Light-stealth preset: spoof a coherent, seed-derived bundle of the metadata axes that SURVIVE
   * strict anti-bot checks — hardwareConcurrency, deviceMemory, colorDepth, devicePixelRatio,
   * maxTouchPoints — applied via the native override switches ONLY (never the `--fingerprint`
   * persona machinery / farbling that strict anti-bots detect). Rendering (canvas/WebGL/audio/fonts),
   * TLS, and the real Chrome version are all left untouched, so the identity stays coherent and
   * passes. Screen dimensions are deliberately NOT spoofed (a faked screen is a reliable block
   * trigger) — pass screenWidth/etc. explicitly to opt in. An explicit field wins over the preset.
   * The lightest identity variation that still passes strict detection.
   */
  lightStealth?: boolean;
  /** Geolocation as "lat,lng" (only returned when the page is granted permission). */
  location?: string;
  /** IANA timezone, e.g. "America/New_York". */
  timezone?: string;
  /**
   * Accept-Language / navigator.languages, e.g. "en-US,en". Sets BOTH the server-side
   * Accept-Language header and navigator.language(s) coherently (Chromium `--accept-lang`).
   * Set this to match the timezone/proxy region — or let `geoip` fill it automatically.
   */
  acceptLanguage?: string;
  /** WebRTC egress IP to report (typically your proxy's public IP). */
  webrtcIp?: string;
  /**
   * WebRTC host-candidate mDNS concealment. Real Chrome hides local host candidates behind an
   * `<uuid>.local` mDNS name so a page opening an RTCPeerConnection cannot read the LAN address;
   * that is the default here too. Set `"off"` only if you need routable raw host candidates
   * (LAN/P2P) — it re-exposes the private IP to every page.
   *
   * Requires an engine built with `enable_mdns=true`; with it off the responder is never compiled,
   * concealment cannot happen, and the LAN IP leaks regardless of this option. (Builds before
   * 150.0.7871.114-r4 were in exactly that state.)
   */
  webrtcMdns?: "on" | "off";
  /**
   * Present the machine's **real GPU** instead of a spoofed one. WebGL `UNMASKED_VENDOR`/`RENDERER`,
   * the `getParameter` table, and the canvas/WebGL render all report the genuine host backend. This
   * is the most coherent setting against strict browser-tampering classifiers: the GPU string and
   * the actually-rendered pixels match, so there is no GPU spoof to catch (the same reason a stock
   * browser passes). Composes with `fingerprintProfile` — the profile still supplies
   * screen/fonts/audio/hardware, but the **real host GPU is kept** instead of the profile's GPU
   * (which the host cannot actually render, and would otherwise be a string-vs-render mismatch).
   * Pair with `fingerprintNoise: false` so the canvas/WebGL readback isn't perturbed either.
   *
   * Trade-off: every persona on one physical machine then shares the same canvas/WebGL identity, so
   * a tracker can link them by GPU hash. Best for single-identity / one-persona-per-host use; for
   * multi-account-on-one-machine, keep this off and instead match the profile's GPU to the host.
   */
  disableGpuFingerprint?: boolean;
  /**
   * Persona schema version: which derivation a seed gets. Unset = the current default: 7 since
   * 2026-10-26 (served by the persona service to r51+ engines), 5 on r45 to r50, 4 on 154 r37 to 155 r44,
   * 3 on r36, 2 on 153 r29 to 154 r35. Pin one to keep identities across upgrades:
   * 1 = the frozen original derivation; 2 = tier-coupled screen/GPU class + RAM-sized heap limit;
   * 3 = schema 2 plus a GPU model drawn from a per-vendor pool (154 r36); 4 = schema 3 with the pool
   * re-drawn from real Windows Chrome traffic and Intel or AMD integrated graphics on a host without
   * a GPU vendor (154 r37); 5 = the identities of r45 to r51 (frozen); 7 = the machine model, where the
   * graphics card sets device class, processor, threads, memory and screen (r51+ engines, via the persona
   * service); 8 = the machine model re-weighted on the 2026-11 corpus (screens and scaling, memory, CPU/memory
   * pairs, touchscreens; Windows personas, persona service gen-156-s8b+); 9 = the machine model re-weighted on the
   * 2026-12 corpus for Windows, macOS and Linux (threads, memory, screens, GPU mix, Linux and Apple Silicon audio
   * rates, macOS versions, Ice Lake Mac WebGPU; persona service gen-156-s9b+); 10 = schema 9 with more NVIDIA
   * graphics cards in the shares real Windows computers show and the real share of screens without a taskbar (Windows
   * personas). There is no schema 6. A seed's identity
   * under a given schema never changes; each higher schema is a separate identity space. Unset (since 0.79.0; 9 from
   * 0.72.5, 8 from 0.70.6): 10 for a new profile (a throwaway launch, or a profile folder's first launch on an r51+ engine), the
   * folder's own schema for a profile made earlier (7, so its machine does not change); the folder remembers
   * it in `clearcote.json`, and setting this option changes it.
   */
  personaSchema?: 1 | 2 | 3 | 4 | 5 | 7 | 8 | 9 | 10;
  /**
   * Declare that this host renders with a real GPU (or a canvas bridge backs the pixels), so a
   * schema-2 persona may claim a discrete GPU class. Off by default: on a software rasteriser the
   * persona stays on the iGPU claim whatever its tier. Inert on schema 1.
   */
  realGpuHost?: boolean;
  /**
   * Set `false` to turn OFF the per-eTLD+1 farbling NOISE (canvas and WebGL readback; audio and client
   * rects never get noise), so those surfaces return their natural, unperturbed values. Use when a site's anti-bot ML scores
   * the noise pattern as "tampered". Identity spoofs (UA/screen/GPU/persona)
   * stay on. Default (unset/`true`) keeps the noise.
   */
  fingerprintNoise?: boolean;
  /**
   * `false` reports the machine's REAL WebGL UNMASKED_VENDOR/RENDERER and changes nothing else --
   * the getParameter limit table, the extension list, getShaderPrecisionFormat and the readPixels
   * farble all stay on the persona. The GPU-STRING half of `disableGpuFingerprint` on its own, for
   * hosts that rasterise in software. Note `navigator.gpu` still follows the wide flag, so with
   * this alone WebGPU describes the persona while WebGL reports the real device.
   * Requires engine >= Chromium 150 r12; inert on older builds.
   */
  gpuStringSpoof?: boolean;
  /**
   * `false` turns off the per-eTLD+1 farble on CANVAS 2D readback only (`getImageData`, and
   * `toDataURL` of a 2D canvas). WebGL readPixels and every other farbled surface are unchanged --
   * unlike `fingerprintNoise: false`, which is the process-wide off switch. `toBlob()` is gated by
   * neither. Requires engine >= Chromium 150 r12; inert on older builds.
   */
  canvasNoise?: boolean;
  /**
   * `false` turns off the noise on WebGL readback only: `readPixels` (also into a pixel-pack buffer), a
   * WebGL canvas's `toDataURL`/`toBlob`, and a WebGL canvas copied into a 2D canvas. Those then return
   * what the graphics card rendered. Canvas 2D noise stays: this is the other half of
   * `canvasNoise: false`, and both off equals `fingerprintNoise: false`. Default keeps the noise. Needs
   * engine r70; on an older engine it is dropped with a warning, because that engine would quietly keep
   * the WebGL noise.
   */
  webglNoise?: boolean;
  /**
   * Noise style for canvas and WebGL readback. From engine r57 a pixel that equals one of its four
   * neighbours is never changed, so flat areas (a solid shape, a filled block) read back exactly as
   * drawn, as on real hardware; noise lands on edges, text and gradients only. `true` restores the
   * r56 style, where flat areas inside a read are noised too (checkers that hash a solid shape, such as
   * PixelScan's, then report masking). Applies to every exit at once (getImageData, toDataURL/toBlob,
   * WebGL readPixels), so two reads of one canvas still agree. Default `false`. Engines before r57
   * always noise flat areas; the option is dropped there.
   */
  flatAreaNoise?: boolean;
  /**
   * A partial WebGL `readPixels` of the canvas (a rectangle smaller than the canvas) reads a one-pixel
   * margin around it, one extra GPU read-back, so its edge pixels get exactly the noise a full read
   * gives them. `false` skips that extra read: partial reads are slightly cheaper, but 1-2 edge pixels
   * per read can then differ from a full read of the same canvas. Default `true`. Has no effect with
   * `flatAreaNoise: true` or with the noise off. Needs engine r57; dropped on older engines.
   */
  webglReadMargin?: boolean;
  /**
   * `true` gives canvas and WebGL noise ONE seed per profile instead of one per site (eTLD+1), on every
   * farbled exit (getImageData, toDataURL/toBlob/convertToBlob, WebGL readPixels), so a profile gives
   * the same canvas/WebGL result on every site, as a real device does; `false` gives a different noise
   * result per site. Unset (since 0.70.5): `true` for a new profile (a throwaway launch, or a profile
   * folder's first launch on engine r60+), `false` for a folder that already had a profile, so its
   * canvas does not change. The folder remembers its mode in `clearcote.json`; setting this option
   * changes it. No effect with the noise off (`fingerprintNoise: false`). Needs engine r60; set
   * explicitly on an older engine it is dropped with a warning, because that engine would quietly keep
   * per-site noise.
   */
  noisePerProfile?: boolean;
  /**
   * Import a real captured fingerprint so the browser presents *that machine's* identity instead
   * of the synthetic seed-derived one. Accepts a path to a `.json` profile, a profile object, or a
   * JSON string (capture one with `tools/fingerprint-collect`). Fields present in the profile
   * override the seed-derived persona; absent fields fall back to the seed, so partial profiles
   * stay coherent.
   */
  fingerprintProfile?: string | Record<string, unknown>;
  /**
   * `navigator.storage.estimate().quota` in **megabytes**. A tiny/ephemeral quota reads as a test
   * machine or incognito; set a realistic on-disk value (e.g. `250000` for ~244 GB).
   */
  storageQuota?: number;
  /**
   * Canvas bridge — forward canvas/WebGL readbacks to a remote real-GPU host so the pixels a page
   * hashes are coherent with the GPU your persona claims. Setting `url` enables it and auto-adds
   * `--no-sandbox` (the bridge opens its socket from the renderer process).
   *
   * Latency note: a synchronous readback over the bridge is a network round-trip on the renderer
   * thread (a timing signal vs latency-aware detectors). Mitigations are built in — the engine
   * prefetches+caches so deferred/animated/repeated reads don't block — and you can tune behavior
   * here: `mode` restricts bridging to the origins where canvas coherence is actually scored, and
   * `fallback: "local"` makes a cold cache miss serve the fast local render instead of stalling.
   */
  canvasBridge?: {
    /** Bridge endpoint, "ws://host:port[/path]". Required to enable the bridge. */
    url: string;
    /** HTTP Basic credentials "user:secret"; must match the server. */
    auth?: string;
    /** Per-origin policy: "off" | "all" (default) | "allow" | "deny". */
    mode?: "off" | "all" | "allow" | "deny";
    /** eTLD+1 list bridged when mode="allow". */
    allow?: string[];
    /** eTLD+1 list NOT bridged when mode="deny". */
    deny?: string[];
    /** Cold cache-miss behavior: "block" (default) | "local" (never stall; render locally). */
    fallback?: "block" | "local";
  };
}

export const FINGERPRINT_KEYS: (keyof FingerprintOptions)[] = [
  "fingerprint",
  "fingerprintVoices",
  "platform",
  "platformVersion",
  "brand",
  "brandVersion",
  "gpuVendor",
  "gpuRenderer",
  "hardwareConcurrency",
  "deviceMemory",
  "screenWidth",
  "screenHeight",
  "availWidth",
  "availHeight",
  "colorDepth",
  "devicePixelRatio",
  "maxTouchPoints",
  "realComputer",
  "lightStealth",
  "personaSchema",
  "realGpuHost",
  "location",
  "timezone",
  "acceptLanguage",
  "webrtcIp",
  "webrtcMdns",
  "disableGpuFingerprint",
  "fingerprintNoise",
  "gpuStringSpoof",
  "canvasNoise",
  "webglNoise",
  "flatAreaNoise",
  "webglReadMargin",
  "noisePerProfile",
  "fingerprintProfile",
  "storageQuota",
  "canvasBridge",
  "tlsProfile",
];

/** Split an options object into its fingerprint half and the remaining (Playwright) half. */
export function splitFingerprintOptions<T extends FingerprintOptions>(
  options: T
): { fingerprint: FingerprintOptions; rest: Omit<T, keyof FingerprintOptions> } {
  const fingerprint: FingerprintOptions = {};
  const rest: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(options)) {
    if ((FINGERPRINT_KEYS as string[]).includes(k)) {
      (fingerprint as Record<string, unknown>)[k] = v;
    } else {
      rest[k] = v;
    }
  }
  return { fingerprint, rest: rest as Omit<T, keyof FingerprintOptions> };
}

/** Normalize an Accept-Language value for Chromium's `--accept-lang`: a plain comma-separated
 * tag list with NO `;q=` weights or spaces (Chromium adds the q-weights to the header itself; a
 * `;` in the switch value trips a DCHECK and crashes the renderer). */
export function cleanAcceptLanguage(v: string): string {
  return String(v)
    .split(",")
    .map((t) => t.split(";")[0].trim())
    .filter(Boolean)
    .join(",");
}

/** Encode a captured clearcote-profile for the `--fingerprint-profile` switch. `value` may be a
 * path to a `.json` file, a profile object, or a JSON string. gzip+base64 keeps the full capture
 * (~40 KB) within Chromium's command-line length limit (gzip ~6x); the engine gunzips + parses it. */
export function encodeProfile(value: string | Record<string, unknown>): string {
  let raw: Buffer;
  if (typeof value === "object") {
    raw = Buffer.from(JSON.stringify(value));
  } else if (existsSync(value)) {
    raw = readFileSync(value);
  } else {
    raw = Buffer.from(value); // assume a JSON string
  }
  // A capture from Chrome up to 117 has no device id in its WebGL renderer, a string 156 cannot print:
  // add the one real captures of that card print (angledeviceid.ts). The caller's object is not touched.
  return gzipSync(captureForEngine(raw), { level: 9 }).toString("base64");
}

/** An imported profile's own thread count and memory (top-level `hardware_concurrency` / `device_memory`), when it
 * has them (path / object / JSON string). A profile applied WITHOUT a `fingerprint` seed (`profile: "auto"`, a
 * profile on its own, lightStealth) needs them as explicit switches: the persona service puts them in the persona,
 * but the engine applies a persona's hardware_concurrency / device_memory only when the launch has a --fingerprint
 * seed, so a profile-only launch reported the REAL machine's values (measured 2026-10-31 with r54: a 24-thread 8 GB
 * profile showed 16 / 16 on a 16-thread 16 GB PC and 32 / 32 on a 32-thread server). */
export function profileHardware(value: string | Record<string, unknown>): { hardwareConcurrency?: number; deviceMemory?: number } {
  let obj: Record<string, unknown> | undefined;
  try {
    if (typeof value === "object") obj = value;
    else if (existsSync(value)) obj = JSON.parse(readFileSync(value, "utf8"));
    else obj = JSON.parse(value);
  } catch {
    return {};
  }
  const pos = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v > 0 ? v : undefined);
  const hc = pos(obj?.hardware_concurrency);
  return {
    hardwareConcurrency: hc !== undefined && Number.isInteger(hc) ? hc : undefined,
    deviceMemory: pos(obj?.device_memory),
  };
}

/** Best-effort: derive an Accept-Language from an imported profile's navigator.languages
 * (path / object / JSON string), so an imported identity keeps the donor's language order. */
export function profileAcceptLanguage(value: string | Record<string, unknown>): string | undefined {
  let obj: Record<string, unknown> | undefined;
  try {
    if (typeof value === "object") obj = value;
    else if (existsSync(value)) obj = JSON.parse(readFileSync(value, "utf8"));
    else obj = JSON.parse(value);
  } catch {
    return undefined;
  }
  const nav = obj?.navigator as Record<string, unknown> | undefined;
  const langs = nav?.languages;
  if (Array.isArray(langs) && langs.length) return langs.map(String).join(",");
  return undefined;
}

// Coherent Windows-plausible desktop/laptop metadata bundles, indexed by a hash of the seed:
// [screen_w, screen_h, avail_w, avail_h, dpr, color_depth, device_memory_gb, hw_concurrency].
// lightStealth uses ONLY dpr/color_depth/device_memory/hw_concurrency from each row (screen stays
// real — see the note on `lightStealth`). The screen columns are retained so an explicit opt-in
// screen spoof can reuse a coherent row.
const LIGHT_STEALTH_PROFILES: readonly (readonly [number, number, number, number, number, number, number, number])[] = [
  [1920, 1080, 1920, 1040, 1.0, 24, 8, 8],
  [1920, 1080, 1920, 1040, 1.0, 24, 16, 12],
  [1920, 1080, 1920, 1040, 1.0, 24, 16, 16],
  [2560, 1440, 2560, 1400, 1.0, 24, 16, 16],
  [2560, 1440, 2560, 1400, 1.5, 24, 16, 12],
  [1536, 864, 1536, 824, 1.25, 24, 8, 8],
  [1536, 864, 1536, 824, 1.25, 24, 16, 12],
  [1366, 768, 1366, 728, 1.0, 24, 8, 4],
  [1366, 768, 1366, 728, 1.0, 24, 4, 4],
  [1440, 900, 1440, 860, 1.0, 24, 8, 8],
  [1600, 900, 1600, 860, 1.0, 24, 8, 8],
  [1680, 1050, 1680, 1010, 1.0, 24, 8, 8],
  [1920, 1200, 1920, 1160, 1.0, 24, 16, 12],
  [3840, 2160, 3840, 2120, 1.0, 24, 32, 16],
];

/**
 * Deterministic, coherent metadata bundle for `lightStealth`, applied via the NATIVE override
 * switches only (never `--fingerprint`). Spoofs ONLY the axes that survive strict anti-bot checks:
 * hardwareConcurrency, deviceMemory, colorDepth, devicePixelRatio, maxTouchPoints. It deliberately
 * does NOT spoof screen/avail dimensions (a faked screen is a reliable block trigger). Presents the
 * browser's REAL version (no brandVersion spoof — a version lie desyncs UA-CH + TLS from the real
 * binary). The seed->row mapping matches the Python SDK (full sha256 digest as a big integer mod N).
 */
export function lightStealthValues(seed?: string | number): Partial<FingerprintOptions> {
  const row = lightStealthRow(seed);
  return {
    devicePixelRatio: row[4],
    colorDepth: row[5],
    deviceMemory: row[6],
    hardwareConcurrency: row[7],
    maxTouchPoints: 0,
    brand: "chrome",
  };
}

function lightStealthRow(seed?: string | number) {
  const key = seed === undefined || seed === null || String(seed) === "" ? "clearcote-light-stealth" : String(seed);
  const hex = createHash("sha256").update(key, "utf8").digest("hex");
  return LIGHT_STEALTH_PROFILES[Number(BigInt("0x" + hex) % BigInt(LIGHT_STEALTH_PROFILES.length))];
}

/**
 * The display of the same `lightStealth` row {@link lightStealthValues} draws its DPR from, so a
 * seed's screen and devicePixelRatio stay a pair (1536x864 comes with 1.25: a 1080p laptop at 125%).
 * Never spoofed through the `--fingerprint-screen-*` switches (see `lightStealth`): `serve()` makes
 * it the headless display itself, which the page, media queries and the window all agree on.
 */
export function lightStealthScreen(seed?: string | number): { width: number; height: number; availWidth: number; availHeight: number } {
  const row = lightStealthRow(seed);
  return { width: row[0], height: row[1], availWidth: row[2], availHeight: row[3] };
}

/**
 * True when `fingerprint` asks for PASS-THROUGH debug mode: "off", "false", "0", "no", "disable",
 * "disabled" (any case).
 *
 * Pass-through runs the browser with NO persona, so a caller can tell whether a problem comes from
 * the spoofing or from their environment. The SDK never sends `--fingerprint=off` itself: an engine
 * older than 152 r22 would read "off" as an ordinary seed and build a persona from it, the opposite
 * of what was asked.
 */
/** The persona platform name for the machine we are running on. */
export function hostPersonaPlatform(): string {
  return (
    ({ win32: "windows", linux: "linux", darwin: "macos" } as Record<string, string>)[process.platform] ?? "windows"
  );
}

/**
 * The platform this launch CLAIMS to be: the explicit persona platform, else the host's own.
 * Pass-through sends no persona switches, so the engine presents the real host OS.
 * Switches that depend on what the page will BELIEVE must read this, not process.platform.
 */
export function personaPlatform(o: { platform?: string; fingerprint?: unknown }): string {
  if (isFingerprintPassthrough(o.fingerprint)) return hostPersonaPlatform();
  return (o.platform ?? hostPersonaPlatform()).trim().toLowerCase();
}

export function isFingerprintPassthrough(value: unknown): boolean {
  // Only the string "off". Seeds such as 0, "0", "no" or "false" stay seeds: a caller looping
  // `fingerprint: i` from 0 must still get a persona for i = 0.
  return typeof value === "string" && value.trim().toLowerCase() === "off";
}

/**
 * What a pass-through launch sends besides `--fingerprint-passthrough`, so the page reads the host's own
 * GPU (WebGL strings and parameters, the WebGPU adapter) and the host's own speech voices. From engine r51
 * every launch carries a persona token, pass-through included (a selector with no seed gets the default
 * persona), and the engine serves that persona's GPU and voice list unless these two switches say
 * otherwise: measured on r60, a Windows host with an RTX 3070 answered "GTX 1660 ... OpenGL 4.5.0" and no
 * voices without them. Both are selector switches, so the token is issued for them. The GPU switch is in
 * every engine; the voices switch is gated like `fingerprintVoices: false` (see gateEngineSwitches).
 */
export const PASSTHROUGH_HOST_SWITCHES: readonly string[] = ["--disable-gpu-fingerprint", "--disable-fingerprint-voices"];

/**
 * `fpArgs` without the {@link PASSTHROUGH_HOST_SWITCHES} the caller already passed in their own `args`:
 * a switch goes on the command line once.
 */
export function withoutCallerRepeats(fpArgs: string[], userArgs: readonly string[]): string[] {
  const own = new Set(userArgs.map((a) => String(a).split("=")[0]));
  return fpArgs.filter((a) => !(PASSTHROUGH_HOST_SWITCHES.includes(a) && own.has(a)));
}

/** Build the Chromium switches for a set of fingerprint options. */
/** Parse the leading integer (the major) out of a version string like "120.0.6099.109" -> 120. */
function majorFromVersion(value?: string): number | undefined {
  if (value === undefined || value === null) return undefined;
  const head = String(value).trim().split(".")[0];
  return /^\d+$/.test(head) ? Number(head) : undefined;
}

/**
 * Resolve `tlsProfile` to a concrete `--fingerprint-tls-profile` value, or undefined (native TLS).
 * "match-persona"/"auto" (default) follows `brandVersion`; "native"/"off"/undefined -> native;
 * "chrome-<major>" or a number -> pinned. Unrecognized values -> native (never break the handshake).
 * Always resolves to `chrome-<major>` (Chromium-core; the brand lives in headers, not the ClientHello).
 */
export function resolveTlsProfile(
  value: FingerprintOptions["tlsProfile"],
  o: FingerprintOptions
): string | undefined {
  if (value === undefined || value === null || value === "" || value === "native" || value === "off") {
    return undefined;
  }
  if (value === "match-persona" || value === "auto") {
    const major = majorFromVersion(o.brandVersion);
    return major ? `chrome-${major}` : undefined;
  }
  if (typeof value === "number") return `chrome-${value}`;
  const text = String(value).trim().toLowerCase();
  if (/^chrome-\d+$/.test(text)) return text;
  if (/^\d+$/.test(text)) return `chrome-${text}`;
  return undefined;
}

// Primary Accept-Language tag -> a plausible IANA timezone, so the default persona's timezone is
// coherent with its locale instead of leaking the host's (often UTC on servers/containers). Not
// geo-truth — set geoip=true (resolve the proxy exit-IP) or an explicit timezone for accuracy.
const LOCALE_TZ: Record<string, string> = {
  "en-US": "America/New_York", "en-CA": "America/Toronto", "en-GB": "Europe/London",
  "en-AU": "Australia/Sydney", "en-NZ": "Pacific/Auckland", "en-IE": "Europe/Dublin",
  "de-DE": "Europe/Berlin", "de-AT": "Europe/Vienna", "fr-FR": "Europe/Paris",
  "es-ES": "Europe/Madrid", "es-MX": "America/Mexico_City", "it-IT": "Europe/Rome",
  "nl-NL": "Europe/Amsterdam", "pt-BR": "America/Sao_Paulo", "pt-PT": "Europe/Lisbon",
  "pl-PL": "Europe/Warsaw", "sv-SE": "Europe/Stockholm", "ja-JP": "Asia/Tokyo",
  "ko-KR": "Asia/Seoul", "zh-CN": "Asia/Shanghai", "zh-TW": "Asia/Taipei",
  "ru-RU": "Europe/Moscow", "tr-TR": "Europe/Istanbul", "ar-SA": "Asia/Riyadh",
  "hi-IN": "Asia/Kolkata", "id-ID": "Asia/Jakarta",
  "en-IN": "Asia/Kolkata", "en-ZA": "Africa/Johannesburg", "en-SG": "Asia/Singapore",
  "en-PH": "Asia/Manila", "fil-PH": "Asia/Manila", "de-CH": "Europe/Zurich",
  "fr-CH": "Europe/Zurich", "it-CH": "Europe/Zurich", "fr-CA": "America/Toronto",
  "fr-BE": "Europe/Brussels", "nl-BE": "Europe/Brussels", "es-AR": "America/Argentina/Buenos_Aires",
  "es-CL": "America/Santiago", "es-CO": "America/Bogota", "es-US": "America/Los_Angeles",
  "uk-UA": "Europe/Kyiv", "nb-NO": "Europe/Oslo", "da-DK": "Europe/Copenhagen",
  "fi-FI": "Europe/Helsinki", "cs-CZ": "Europe/Prague", "ro-RO": "Europe/Bucharest",
  "hu-HU": "Europe/Budapest", "el-GR": "Europe/Athens", "he-IL": "Asia/Jerusalem",
  "ar-AE": "Asia/Dubai", "ar-EG": "Africa/Cairo", "zh-HK": "Asia/Hong_Kong",
  "zh-SG": "Asia/Singapore", "th-TH": "Asia/Bangkok", "vi-VN": "Asia/Ho_Chi_Minh",
  "ms-MY": "Asia/Kuala_Lumpur", "bg-BG": "Europe/Sofia", "hr-HR": "Europe/Zagreb",
  "sk-SK": "Europe/Bratislava", "sl-SI": "Europe/Ljubljana", "sr-RS": "Europe/Belgrade",
  "lt-LT": "Europe/Vilnius", "lv-LV": "Europe/Riga", "et-EE": "Europe/Tallinn",
  "ca-ES": "Europe/Madrid", "es-419": "America/Mexico_City",
};

/**
 * A plausible IANA timezone for a primary Accept-Language tag (`en-US` -> `America/New_York`), so the
 * default persona's timezone is coherent with its locale rather than leaking the host's UTC. Falls
 * back by language subtag, then to America/New_York (matching the en-US Accept-Language default).
 */
export function defaultTimezone(primaryLang: string): string | undefined {
  if (!primaryLang) return undefined;
  let tag = primaryLang.trim().replace(/_/g, "-");
  const parts = tag.split("-");
  if (parts.length >= 2 && parts[parts.length - 1].length === 2) {
    tag = `${parts[0].toLowerCase()}-${parts[parts.length - 1].toUpperCase()}`; // de-at / de_AT / zh-Hant-TW -> de-AT / zh-TW
  }
  if (LOCALE_TZ[tag]) return LOCALE_TZ[tag];
  const lang = tag.split("-")[0].toLowerCase();
  for (const [key, tz] of Object.entries(LOCALE_TZ)) {
    if (key.toLowerCase().startsWith(lang + "-")) return tz;
  }
  return "America/New_York";
}

// ── GPU vendor ─────────────────────────────────────────────────────────────────────────────────

const GPU_MAKER_NAMES: Record<string, string> = {
  intel: "Intel", nvidia: "NVIDIA", amd: "AMD", apple: "Apple", qualcomm: "Qualcomm", arm: "ARM", microsoft: "Microsoft", google: "Google",
};

/** The GPU maker a vendor or renderer string names ("intel", "nvidia", "amd", ...), or null. An ANGLE renderer
 * ("ANGLE (AMD, AMD Radeon(TM) Graphics ...)") and a Chrome vendor ("Google Inc. (Intel)") name it first. */
export function gpuMaker(s: string): string | null {
  const m = /^ANGLE \(([^,]+),/.exec(s) ?? /^Google Inc\. \((.+)\)$/.exec(s.trim());
  const t = (m ? m[1] : s).trim().toLowerCase();
  if (t === "google inc." || t === "webkit") return null;   // older Chrome's bare vendor and the masked one name no maker
  if (t.includes("nvidia")) return "nvidia";
  if (/\bamd\b|advanced micro|\bati\b|radeon/.test(t)) return "amd";
  if (t.includes("intel")) return "intel";
  if (t.includes("apple")) return "apple";
  if (/qualcomm|adreno/.test(t)) return "qualcomm";
  if (/\barm\b|mali/.test(t)) return "arm";
  if (t.includes("microsoft")) return "microsoft";
  if (/google|swiftshader/.test(t)) return "google";
  return null;
}

/**
 * The UNMASKED_VENDOR_WEBGL string to send for `gpuVendor`. Chrome reports "Google Inc. (<maker>)" ("Google Inc.
 * (Intel Inc.)" for an Intel Mac); a short name ("intel", "NVIDIA", "Intel Inc.") went out verbatim, a string no
 * Chrome reports (measured 2026-10-28, SC 295), so it is rewritten to Chrome's form. A string that names no known
 * maker goes out as given. Throws when `gpuRenderer` names another maker: a page reads both, and "intel" next to an
 * AMD renderer is a contradiction no real machine shows.
 */
export function gpuVendorFor(vendor: string, renderer?: string, platform?: string): string {
  const maker = gpuMaker(vendor);
  const rmaker = renderer ? gpuMaker(renderer) : null;
  if (maker && rmaker && maker !== rmaker) {
    throw new Error(`gpuVendor '${vendor}' names ${GPU_MAKER_NAMES[maker]} but gpuRenderer names ${GPU_MAKER_NAMES[rmaker]} ` +
      `('${renderer}'): a page reads both, and a real machine never reports two makers. Pass a matching pair.`);
  }
  if (!maker || /^Google Inc\. \(.+\)$/.test(vendor.trim())) return vendor;
  return `Google Inc. (${maker === "intel" && platform === "macos" ? "Intel Inc." : GPU_MAKER_NAMES[maker]})`;
}

export function fingerprintArgs(o: FingerprintOptions): string[] {
  const args: string[] = [];
  o = { ...o }; // never mutate the caller's options
  if (isFingerprintPassthrough(o.fingerprint)) {
    // Pass-through: no persona switches at all — not even the platform/brand/accept-language defaults
    // the SDK normally adds for coherence. Only what the caller set explicitly for locale and network
    // survives, mirroring the engine, which keeps timezone / accept-lang / webrtc-ip in this mode.
    // `--fingerprint-passthrough` also makes a 152 r22+ engine strip persona switches passed in `args`.
    // PASSTHROUGH_HOST_SWITCHES: an r51+ engine still gets a persona token, and serves its GPU and
    // voices unless told to show the host's.
    args.push("--fingerprint-passthrough", ...PASSTHROUGH_HOST_SWITCHES);
    if (o.timezone) args.push(`--timezone=${o.timezone}`);
    if (o.acceptLanguage) {
      const [accept, uiLocale] = resolveLanguages(cleanAcceptLanguage(String(o.acceptLanguage)));
      args.push(`--accept-lang=${accept}`);
      if (uiLocale) args.push(`--lang=${uiLocale}`);
    }
    if (o.webrtcIp) args.push(`--webrtc-ip=${o.webrtcIp}`);
    return args;
  }
  if (o.fingerprintProfile && (!o.fingerprint || o.lightStealth)) {
    // A profile with no seed: its own threads and memory go out as switches (see profileHardware), before the
    // lightStealth preset so a captured device's values win over the seed's preset. A caller's own value wins.
    const hw = profileHardware(o.fingerprintProfile);
    if (o.hardwareConcurrency === undefined || o.hardwareConcurrency === null) o.hardwareConcurrency = hw.hardwareConcurrency;
    if (o.deviceMemory === undefined || o.deviceMemory === null) o.deviceMemory = hw.deviceMemory;
  }
  if (o.lightStealth) {
    // Fill in the coherent metadata bundle via native override switches. An explicit caller field
    // (e.g. deviceMemory: 16) wins over the preset. CRITICAL: never emit --fingerprint, so the
    // persona machinery / farbling never engages; each value then takes the C++ flag > real path.
    const preset = lightStealthValues(o.fingerprint) as Record<string, unknown>;
    for (const [k, v] of Object.entries(preset)) {
      const cur = (o as Record<string, unknown>)[k];
      if (cur === undefined || cur === null || cur === "") (o as Record<string, unknown>)[k] = v;
    }
    delete o.fingerprint;
  }
  const set = (flag: string, value: unknown) => {
    if (value !== undefined && value !== null && value !== "") {
      args.push(`--${flag}=${value}`);
    }
  };
  set("fingerprint", o.fingerprint);
  // Default the persona platform to the HOST OS so it's coherent with the binary the SDK ships for
  // this machine (Windows binary -> windows, Linux binary -> linux). Override via
  // platform: "windows" | "linux" | "macos".
  set("fingerprint-platform", o.platform ?? hostPersonaPlatform());
  set("fingerprint-platform-version", o.platformVersion);
  // clearcote presents as Google Chrome (its UA says "Chrome/<v>"); default the UA-CH brand to
  // "chrome" so navigator.userAgentData advertises "Google Chrome", not bare "Chromium" (a
  // UA/UA-CH mismatch some bot detectors flag). Override via brand: "Edge" etc.
  set("fingerprint-brand", o.brand ?? "chrome");
  set("fingerprint-brand-version", o.brandVersion);
  set("fingerprint-gpu-vendor", o.gpuVendor ? gpuVendorFor(o.gpuVendor, o.gpuRenderer, o.platform ?? hostPersonaPlatform()) : o.gpuVendor);
  set("fingerprint-gpu-renderer", o.gpuRenderer);
  set("fingerprint-hardware-concurrency", o.hardwareConcurrency);
  // Native metadata overrides (flag > persona > real). Read directly by the getters — no
  // --fingerprint persona machinery — so they are safe to spoof individually or via lightStealth.
  //
  // Emit each EXACTLY ONCE. These were previously set in two separate blocks, so every override
  // went out twice. Chromium takes the last occurrence and the values were identical, so nothing
  // misbehaved — but a command line carrying `--fingerprint-device-memory` twice is a shape no
  // real browser produces, and the engine exposes the command line over CDP
  // (BrowserHandler::GetBrowserCommandLine), so it was a free tell.
  //
  // `set` compares strictly against undefined, so a numeric 0 is emitted rather than dropped —
  // that matters for maxTouchPoints, where 0 is a real value (a non-touch desktop), not "unset".
  set("fingerprint-device-memory", o.deviceMemory);
  set("fingerprint-screen-width", o.screenWidth);
  set("fingerprint-screen-height", o.screenHeight);
  set("fingerprint-avail-width", o.availWidth);
  set("fingerprint-avail-height", o.availHeight);
  set("fingerprint-color-depth", o.colorDepth);
  set("fingerprint-device-pixel-ratio", o.devicePixelRatio);
  set("fingerprint-max-touch-points", o.maxTouchPoints);
  // A touchscreen also means touch feature detection ('ontouchstart' in window / document,
  // TouchEvent handlers), which Chromium turns on from the host's digitizer -- absent on a server
  // or a mouse-only desktop, so a touch persona without it was a contradiction real Chrome never
  // shows (SESSION-CONTEXT/233). Chromium's own switch flips it; an r43+ engine also derives it
  // from the persona (pro-r43-20). 0 is a real "no touch" and leaves the stock value.
  if (typeof o.maxTouchPoints === "number" && o.maxTouchPoints > 0) args.push("--touch-events=enabled");
  set("fingerprint-location", o.location);
  set("fingerprint-storage-quota", o.storageQuota);
  set("timezone", o.timezone);
  // Always send a coherent Accept-Language. Without --accept-lang Chromium falls back to the
  // build/OS locale, which can leak a language that mismatches the proxy's country/timezone
  // (e.g. en-GB on a US IP) — a geo-inconsistency tell. Prefer an explicit value, then an imported
  // profile's languages, then en-US (the common Chrome default; set acceptLanguage or geoip to
  // match the proxy region).
  const acceptLanguage =
    o.acceptLanguage ||
    (o.fingerprintProfile ? profileAcceptLanguage(o.fingerprintProfile) : undefined) ||
    "en-US";
  const cleanLang = cleanAcceptLanguage(String(acceptLanguage));
  // One tag is an OS locale and becomes Chrome's own default list for it (de-AT ->
  // de-DE,de,en-US,en); a list is kept as given. See ./languages.ts resolveLanguages.
  const [accept, uiLocale] = resolveLanguages(cleanLang);
  args.push(`--accept-lang=${accept}`);
  // Also pin the UI locale (--lang), which Chrome resolves the way it resolves the OS locale and
  // which drives Intl.DateTimeFormat / NumberFormat / Collator (main thread AND workers). Without it,
  // Chromium falls back to the build/OS locale (e.g. en-GB on an en-US persona) — a
  // locale-incoherence tell. Genuine Chrome's Intl is the UI locale: "de", not "de-DE".
  if (uiLocale) args.push(`--lang=${uiLocale}`);
  // The timezone default keys off the caller's own first tag: de-AT -> Europe/Vienna.
  const primaryLang = cleanLang.split(",")[0];
  // Default the timezone to one coherent with the persona locale when none is set (and geoip didn't
  // resolve one), so a server/container run doesn't leak the host's UTC (a datacenter tell) while
  // navigator.language says e.g. en-US. geoip=True or an explicit timezone= override this.
  if (!o.timezone) {
    const tz = defaultTimezone(primaryLang);
    if (tz) args.push(`--timezone=${tz}`);
  }
  set("webrtc-ip", o.webrtcIp);
  // Only "off" is meaningful — concealment ON is both the Chromium default and real Chrome's
  // behaviour, so there is nothing to emit for "on".
  //
  // This uses Chromium's OWN feature flag rather than a clearcote switch. The mDNS responder is
  // created in PeerConnectionDependencyFactory behind `kWebRtcHideLocalIpsWithMdns`; disabling
  // the feature means no responder is built and host candidates are signalled as raw IPs.
  // Verified end-to-end: with the flag, host candidates come back as 192.168.x.x; without it,
  // as <uuid>.local. mergeFeatureFlags folds this into any other --disable-features value.
  if (o.webrtcMdns === "off") args.push("--disable-features=WebRtcHideLocalIpsWithMdns");
  if (o.disableGpuFingerprint) args.push("--disable-gpu-fingerprint");
  // fingerprintNoise=false turns OFF the per-eTLD+1 farbling noise (canvas and WebGL readback; audio
  // and client rects never get noise) so those surfaces return natural values — for sites whose ML flags the noise as "tampered".
  // Identity spoofs (UA/screen/GPU/persona) stay on. Default keeps the noise.
  if (o.fingerprintNoise === false) args.push("--disable-fingerprint-noise");
  // The two INDEPENDENT halves of the bundles above (engine >= Chromium 150 r12).
  if (o.gpuStringSpoof === false) args.push("--disable-gpu-string-spoof");
  if (o.canvasNoise === false) args.push("--disable-canvas-noise");
  // r70+: WebGL readback noise off on its own. Dropped WITH a warning on older engines by
  // gateEngineSwitches (they would silently keep the WebGL noise).
  if (o.webglNoise === false) args.push("--disable-webgl-noise");
  // r57+: dropped without a warning on older engines by gateEngineSwitches (they already noise flat
  // areas and have no read margin to turn off).
  if (o.flatAreaNoise === true) args.push("--fingerprint-noise-flat-areas");
  if (o.webglReadMargin === false) args.push("--fingerprint-webgl-no-read-margin");
  // r60+: one noise seed per profile instead of per site. Dropped WITH a warning on older engines by
  // gateEngineSwitches (they would silently keep per-site noise, the opposite of what was asked).
  if (o.noisePerProfile === true) args.push("--fingerprint-noise-per-profile");
  // fingerprintVoices=false keeps the host's own speech voices under a persona (engine 152 r22+).
  if (o.fingerprintVoices === false) args.push("--disable-fingerprint-voices");
  // Persona schema (see FingerprintOptions.personaSchema); the real-GPU declaration gates a
  // schema-2 persona's discrete-GPU draw and is inert on schema 1.
  set("fingerprint-schema", o.personaSchema);
  if (o.realGpuHost) args.push("--fingerprint-gpu-backend-real");
  // fingerprintProfile imports a real captured fingerprint (path/object/JSON) — see
  // tools/fingerprint-collect. Its fields override the seed-derived persona; absent fields fall
  // back to the seed, so partial profiles stay coherent.
  if (o.fingerprintProfile) args.push(`--fingerprint-profile=${encodeProfile(o.fingerprintProfile)}`);
  // Canvas bridge: forward canvas/WebGL readbacks to a remote real-GPU host. Enabling it
  // (url set) requires --no-sandbox (the bridge opens its socket from the renderer process).
  if (o.canvasBridge?.url) {
    const cb = o.canvasBridge;
    args.push(`--canvas-bridge-url=${cb.url}`);
    if (cb.auth) args.push(`--canvas-bridge-auth=${cb.auth}`);
    if (cb.mode) args.push(`--canvas-bridge-mode=${cb.mode}`);
    if (cb.allow?.length) args.push(`--canvas-bridge-allow=${cb.allow.join(",")}`);
    if (cb.deny?.length) args.push(`--canvas-bridge-deny=${cb.deny.join(",")}`);
    if (cb.fallback) args.push(`--canvas-bridge-fallback=${cb.fallback}`);
    if (!args.includes("--no-sandbox")) args.push("--no-sandbox");
  }
  // tlsProfile keeps the TLS ClientHello coherent with the persona's claimed Chrome version (the
  // network layer follows the UA). Default "match-persona" follows brandVersion; "chrome-<major>"
  // pins it; "native"/off/unset leaves native TLS. Only version-variant fields change.
  const tlsSwitch = resolveTlsProfile(o.tlsProfile ?? "match-persona", o);
  if (tlsSwitch) args.push(`--fingerprint-tls-profile=${tlsSwitch}`);
  // The Android persona lays the page out as a mobile viewport, which needs a phone-sized window
  // (Chromium's ~500px minimum width floor still applies). Auto-set one; a caller-supplied
  // --window-size in `args` overrides this (Chromium takes the last --window-size).
  if (o.platform === "android") {
    args.push("--window-size=412,915");
  }
  return args;
}
