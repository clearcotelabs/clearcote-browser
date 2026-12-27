// `clearcote report <url>`: one visit to a page with this setup, written to one file for a support request.
//
// A written description of a block ("the site doesn't work") leaves out what we need to reproduce it. This
// command opens the page once, with the proxy and options given, and records what happened: the document's
// status codes, the title over time, which check services loaded, the text and a picture of the page, what
// the page saw of the browser, and everything `clearcote info` reports. The result is one JSON file.
//
// It only looks. Nothing on the page is clicked or typed, and every read comes from outside the page's own
// JavaScript world (the title, the serialized document, the frame list, and one script in an isolated world),
// so the visit behaves like a script that navigates and waits.
//
// Nothing secret is written: the proxy is recorded without its credentials, the licence key is masked by
// `clearcote info`, addresses the browser visited are recorded without their query strings (also inside error
// messages), and this user's home directory is written as `~` in every path. The text
// and the picture are the page as a fresh profile sees it; the command says so, and asks to check the file
// before sending it.
//
// Mirrors sdk/python/clearcote/_report.py (same file shape, same rules).

import { writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { isolatedEvaluate } from "./challenge.js";

export const SCHEMA = 1;

/** Check services, each named by the host or path its scripts load from. "Seen" means the page loaded
 *  something from there, not that it blocked: many sites load one of these on every page. */
export const CHECKS: ReadonlyArray<readonly [string, RegExp]> = [
  ["google.com/recaptcha", /(?:google\.com|recaptcha\.net|gstatic\.com)\/recaptcha\//i],
  ["challenges.cloudflare.com", /challenges\.cloudflare\.com|\/cdn-cgi\/challenge-platform\//i],
  ["hcaptcha.com", /\bhcaptcha\.com/i],
  ["captcha-delivery.com", /captcha-delivery\.com/i],
  ["px-cloud.net", /px-cloud\.net|px-cdn\.net|perimeterx\.net/i],
  ["arkoselabs.com", /arkoselabs\.com|funcaptcha\.com/i],
  ["awswaf.com", /awswaf\.com/i],
  ["geetest.com", /\bgeetest\.com/i],
  ["_Incapsula_Resource", /_Incapsula_Resource/i],
];

/** A full-page check that stands in for the page (the marker `waitForChallenge` waits on). */
const FULL_PAGE = /<script[^>]+src=["'][^"']*\/cdn-cgi\/challenge-platform\/[^"']*chl_page/i;

export const ENV_FN = "() => ({userAgent: navigator.userAgent, languages: navigator.languages, "
  + "timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, webdriver: navigator.webdriver, "
  + "platform: navigator.platform, cores: navigator.hardwareConcurrency, memory: navigator.deviceMemory, "
  + "screen: [screen.width, screen.height], window: [innerWidth, innerHeight], dpr: devicePixelRatio})";

/** The login part of an address, wherever the address stands in a text (an error message quotes the page's). */
const CREDENTIALS = /([a-z][a-z0-9+.-]*:\/\/)[^/?#\s]*@/gi;
/** An address's query string or fragment, wherever the address stands in a text. */
const URL_TAIL = /(\b[a-z][a-z0-9+.-]*:\/\/[^\s?#'"]*)[?#][^\s'"]*/gi;

/** The first line of an error, without the login or the query string of any address it quotes. */
export function cleanError(e: unknown, max = 300): string {
  return (String((e as Error)?.message ?? e).split("\n")[0] || "Error").replace(CREDENTIALS, "$1").replace(URL_TAIL, "$1").slice(0, max);
}
const firstLine = cleanError;

/** `value` with this user's home directory written as `~` in every string, so the file does not carry the
 *  account name inside paths (cache, licence file, browser binary). */
export function scrubHome<T>(value: T, home: string = homedir()): T {
  if (!home || home.length < 4) return value;
  const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const forms = [...new Set([home, home.replace(/\\/g, "/"), home.replace(/\//g, "\\")])].sort((a, b) => b.length - a.length);
  const rx = new RegExp(forms.map(esc).join("|"), home.includes("\\") ? "gi" : "g");
  const walk = (v: unknown): unknown => {
    if (typeof v === "string") return v.replace(rx, "~");
    if (Array.isArray(v)) return v.map(walk);
    if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, walk(x)]));
    return v;
  };
  return walk(value) as T;
}

/** An address without credentials, query string or fragment: what the report keeps of visited pages. */
export function stripUrl(url: string | undefined | null): string {
  return String(url ?? "").replace(CREDENTIALS, "$1").split(/[?#]/, 1)[0].slice(0, 300);
}

/** The address the user asked for, kept with its query (they typed it) but never with credentials. */
export function safeTarget(url: string | undefined | null): string {
  return String(url ?? "").replace(CREDENTIALS, "$1").slice(0, 500);
}

/** Names from CHECKS whose pattern occurs in any of `texts` (addresses or markup), in CHECKS order. */
export function checksIn(texts: ReadonlyArray<string | undefined | null>): string[] {
  const blob = texts.filter(Boolean).join("\n");
  return CHECKS.filter(([, rx]) => rx.test(blob)).map(([name]) => name);
}

export function fullPageCheck(html: string | undefined | null): boolean {
  return !!html && FULL_PAGE.test(html);
}

export interface Sample { t: number; title: string; url: string; fullPageCheck: boolean; checksSeen: string[] }

/** Append a sample only when something changed, so a quiet page is one line and a loop is many. */
export function addSample(timeline: Sample[], t: number, title: string, url: string, full: boolean, seen: string[]): boolean {
  const entry = { title: (title || "").slice(0, 120), url: stripUrl(url), fullPageCheck: !!full, checksSeen: [...seen] };
  const last = timeline[timeline.length - 1];
  if (last && last.title === entry.title && last.url === entry.url && last.fullPageCheck === entry.fullPageCheck
    && JSON.stringify(last.checksSeen) === JSON.stringify(entry.checksSeen)) return false;
  timeline.push({ t: Math.round(t * 10) / 10, ...entry });
  return true;
}

export interface VisitPart {
  ok: boolean;
  error?: string;
  seconds?: number;
  documents?: Array<{ status: number; url: string }>;
  finalUrl?: string;
  title?: string;
  fullPageCheckAtEnd?: boolean;
  checksSeen?: string[];
  timeline?: Sample[];
  htmlBytes?: number;
  text?: string;
  browser?: unknown;
}
export interface Shot { type: "image/jpeg"; base64: string }

interface PageLike {
  on(name: "response", fn: (r: any) => void): unknown;
  goto(url: string, o?: Record<string, unknown>): Promise<unknown>;
  title(): Promise<string>;
  url(): string;
  content(): Promise<string>;
  frames(): Array<{ url(): string }>;
  mainFrame(): unknown;
  locator(sel: string): { innerText(o?: Record<string, unknown>): Promise<string> };
  screenshot(o?: Record<string, unknown>): Promise<Buffer>;
  waitForTimeout(ms: number): Promise<void>;
}

export interface VisitHooks {
  sleep?: (sec: number) => Promise<void>;
  now?: () => number;
  env?: (page: object) => Promise<unknown>;
}

/** Load `url` in `page` and watch it for `waitSec` seconds. Returns the report's `visit` part and the picture. */
export async function visit(
  page: PageLike, url: string, waitSec = 20, screenshot = true, hooks: VisitHooks = {},
): Promise<{ part: VisitPart; shot: Shot | null }> {
  const now = hooks.now ?? (() => Date.now() / 1000);
  const sleep = hooks.sleep ?? ((s: number) => page.waitForTimeout(s * 1000));
  const env = hooks.env ?? ((p: object) => isolatedEvaluate(p, ENV_FN));
  const started = now();
  const documents: Array<{ status: number; url: string }> = [];
  const seenUrls: string[] = [];

  page.on("response", (resp) => {
    try {
      const u: string = resp.url();
      const req = resp.request();
      if (req.isNavigationRequest() && req.frame() === page.mainFrame() && documents.length < 20) {
        documents.push({ status: resp.status(), url: stripUrl(u) });
      }
      if (seenUrls.length < 400 && CHECKS.some(([, rx]) => rx.test(u))) seenUrls.push(u);
    } catch { /* a response of a page that is going away */ }
  });

  const part: VisitPart = { ok: true };
  try {
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
  } catch (e) {
    part.ok = false;
    part.error = firstLine(e);
  }

  const timeline: Sample[] = [];
  const ever = new Set<string>();
  let html = "";
  for (;;) {
    let title = "";
    let cur = url;
    try {
      title = await page.title();
      cur = page.url();
      html = await page.content();
    } catch { /* mid-navigation: the next sample has it */ }
    let frames: string[] = [];
    try { frames = page.frames().map((f) => f.url()); } catch { /* same */ }
    // cumulative: a check that came and went stays listed
    for (const name of checksIn([...seenUrls, ...frames, html])) ever.add(name);
    const seen = CHECKS.map(([name]) => name).filter((name) => ever.has(name));
    addSample(timeline, now() - started, title, cur, fullPageCheck(html), seen);
    if (now() - started >= waitSec) break;
    await sleep(1);
  }

  const last = timeline[timeline.length - 1];
  Object.assign(part, {
    seconds: Math.round((now() - started) * 10) / 10,
    documents,
    finalUrl: last.url,
    title: last.title,
    fullPageCheckAtEnd: last.fullPageCheck,
    checksSeen: last.checksSeen,
    timeline,
    htmlBytes: Buffer.byteLength(html, "utf8"),
  });
  try {
    part.text = (await page.locator("body").innerText({ timeout: 3000 })).replace(/\s+/g, " ").trim().slice(0, 600);
  } catch { part.text = ""; }
  try {
    part.browser = await env(page);
  } catch (e) {
    part.browser = { error: firstLine(e, 200) };
  }
  let shot: Shot | null = null;
  if (screenshot) {
    try {
      shot = { type: "image/jpeg", base64: (await page.screenshot({ type: "jpeg", quality: 50, timeout: 10000 })).toString("base64") };
    } catch { shot = null; }
  }
  return { part, shot };
}

export interface ReportOptions {
  headless: boolean;
  proxy: string | null;
  fingerprint: string | null;
  platform: string | null;
  waitSeconds: number;
}

export interface Report {
  schema: number;
  createdAt: string;
  url: string;
  options: ReportOptions;
  visit: VisitPart;
  info: unknown;
  note?: string;
  screenshot?: Shot;
}

export function buildReport(
  url: string, options: ReportOptions, info: unknown, part: VisitPart, shot: Shot | null, note?: string, createdAt?: string,
): Report {
  const report: Report = {
    schema: SCHEMA,
    createdAt: createdAt ?? new Date().toISOString().replace(/\.\d+Z$/, "Z"),
    url: safeTarget(url),
    options,
    visit: part,
    info,
  };
  if (note) report.note = String(note).slice(0, 2000);
  if (shot) report.screenshot = shot;
  return report;
}

export interface RunReportOptions {
  headless?: boolean;
  proxy?: { server: string; username?: string; password?: string };
  proxyLabel?: string;
  fingerprint?: string;
  platform?: string;
  waitSec?: number;
  screenshot?: boolean;
  note?: string;
  hooks?: VisitHooks;
}

/** Launch once with the given options, visit `url`, and return the whole report. */
export async function runReport(
  url: string,
  launchFn: (o: Record<string, unknown>) => Promise<{ newPage(): Promise<unknown>; close(): Promise<void> }>,
  infoFn: () => Promise<unknown>,
  o: RunReportOptions = {},
): Promise<Report> {
  const headless = o.headless ?? true;
  const waitSec = o.waitSec ?? 20;
  const options: ReportOptions = {
    headless, proxy: o.proxyLabel ?? null, fingerprint: o.fingerprint ?? null, platform: o.platform ?? null, waitSeconds: waitSec,
  };
  const kw: Record<string, unknown> = { headless, quiet: true, cloud: false };
  if (o.proxy) kw.proxy = o.proxy;
  if (o.fingerprint) kw.fingerprint = o.fingerprint;
  if (o.platform) kw.platform = o.platform;
  let part: VisitPart;
  let shot: Shot | null = null;
  let browser: { newPage(): Promise<unknown>; close(): Promise<void> } | undefined;
  try {
    browser = await launchFn(kw);
  } catch (e) {
    part = { ok: false, error: `the browser did not start: ${firstLine(e)}` };
  }
  if (browser) {
    try {
      ({ part, shot } = await visit((await browser.newPage()) as PageLike, url, waitSec, o.screenshot ?? true, o.hooks));
    } catch (e) {
      part = { ok: false, error: firstLine(e) };
    } finally {
      await browser.close().catch(() => undefined);
    }
  }
  let info: unknown;
  try {
    info = await infoFn();
  } catch (e) {
    info = { error: firstLine(e) };
  }
  return buildReport(url, options, scrubHome(info), scrubHome(part!), shot, o.note);
}

/** What the command prints after writing the file. */
export function reportLines(report: Report, path: string): string[] {
  const v = report.visit;
  const lines = [`Page            ${report.url}`];
  if (v.error) lines.push(`Visit           FAILED: ${v.error}`);
  if (v.documents?.length) lines.push(`Document        ${v.documents.map((d) => d.status).join(" -> ")}`);
  if (v.title !== undefined && v.timeline) {
    lines.push(`Title at end    ${v.title || "(none)"}`);
    lines.push(`Watched         ${v.seconds!.toFixed(1)} s, the page changed ${v.timeline.length - 1} time(s) after loading`);
    lines.push(`Full-page check ${v.fullPageCheckAtEnd ? "still showing at the end" : "not showing at the end"}`);
    lines.push(`Checks seen     ${v.checksSeen!.join(", ") || "none"}`);
  }
  lines.push(`Picture         ${report.screenshot ? "included" : "not included"}`);
  lines.push(`Written to      ${path}`);
  lines.push("");
  lines.push("The file holds the page's text and a picture of it as this browser saw it. Proxy credentials and");
  lines.push("the licence key are not in it. Look it over, then attach it to your support request.");
  return lines;
}

export function writeReport(report: Report, path: string): string {
  writeFileSync(path, `${JSON.stringify(report, null, 2)}\n`, "utf8");
  return path;
}

/** `clearcote-report-20261227-141502.json`, in local time like the Python SDK. */
export function defaultReportName(d = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `clearcote-report-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.json`;
}
