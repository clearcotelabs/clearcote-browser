import { describe, it, expect, vi, afterEach } from "vitest";
import { createRequire } from "node:module";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { eventRenamer, quietPlaywrightEvents } from "../src/pwevents.js";
import { launch } from "../src/index.js";

// Same subject as the Python suite (tests/test_pwevents.py) and PwEventsTests.cs.
const NAMES = ["__playwright_mark_target__", "__playwright_unmark_target__", "__playwright_reset_targets__", "__playwright_global_listeners_check__", "__playwright_snapshotter_global_listeners_check__"];
const INJECTED = "_setupGlobalListenersRemovalDetection __playwright_mark_target__ __playwright_reset_targets__ __playwright_global_listeners_check__ __playwright_selected_";
const SNAPSHOTTER = "__playwright_snapshotter_global_listeners_check__ __playwright_mark_target__ __playwright_target__";
afterEach(() => vi.restoreAllMocks());

function fakeBrowser() {
  const sent: { method: string; params?: Record<string, unknown> }[] = [];
  const wire = { _rawSend(_s: string, method: string, params?: Record<string, unknown>) { sent.push({ method, params }); return sent.length; } };
  return { sent, wire, browser: { _connection: { toImpl: () => ({ _connection: wire }) } }, context: { _connection: { toImpl: () => ({ _browser: { _connection: wire } }) } } };
}

describe("Playwright's page events", () => {
  it("get one random name each, the same in both of Playwright's scripts", () => {
    const rename = eventRenamer();
    const [, mark, reset, check, other] = rename(INJECTED).split(" ");
    expect(new Set([mark, reset, check]).size).toBe(3);
    for (const n of [mark, reset, check]) expect(n).toMatch(/^[a-z]{17}$/);
    expect(other).toBe("__playwright_selected_");
    const [own, sameMark, attribute] = rename(SNAPSHOTTER).split(" ");
    expect(own).toMatch(/^[a-z]{17}$/);
    expect(sameMark).toBe(mark);
    expect(attribute).toBe("__playwright_target__"); // the trace viewer looks this one up
    expect(eventRenamer()(INJECTED)).not.toBe(rename(INJECTED));
  });

  it("are renamed on the way to the browser, once, and a caller's own script is sent as written", () => {
    const { sent, wire, browser, context } = fakeBrowser();
    expect(quietPlaywrightEvents(browser, {})).toBe(true);
    const wrapped = wire._rawSend;
    expect(quietPlaywrightEvents(context, {})).toBe(true);
    expect(wire._rawSend).toBe(wrapped);
    const params = { expression: INJECTED, contextId: 3 };
    expect(wire._rawSend("s", "Runtime.evaluate", params)).toBe(1);
    wire._rawSend("s", "Page.addScriptToEvaluateOnNewDocument", { source: SNAPSHOTTER });
    wire._rawSend("s", "Page.addScriptToEvaluateOnNewDocument", { source: `addEventListener("${NAMES[0]}", f)` });
    wire._rawSend("s", "Page.enable", undefined);
    expect(params.expression).toBe(INJECTED);
    expect(sent[0]!.params).toMatchObject({ contextId: 3 });
    expect(String(sent[0]!.params!.expression)).not.toMatch(/mark_target|reset_targets|listeners_check/);
    expect(String(sent[1]!.params!.source)).not.toMatch(/mark_target|listeners_check/);
    expect(sent[2]!.params!.source).toContain(NAMES[0]);
    expect(sent[3]).toEqual({ method: "Page.enable", params: undefined });
  });

  it("stay as they are when asked, and an unknown Playwright only warns", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { wire, browser } = fakeBrowser();
    const before = wire._rawSend;
    expect(quietPlaywrightEvents(browser, { CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS: "1" })).toBe(false);
    expect(wire._rawSend).toBe(before);
    expect(warn).not.toHaveBeenCalled();
    for (const unknown of [{}, { _connection: {} }, { _connection: { toImpl: () => { throw new Error("x"); } } }])
      expect(quietPlaywrightEvents(unknown, {})).toBe(false);
    expect(warn).toHaveBeenCalledTimes(1);
  });

  it("have no name in the installed Playwright that the rename misses", () => {
    const lib = join(dirname(createRequire(import.meta.url).resolve("playwright-core/package.json")), "lib");
    const found = new Set<string>();
    for (const f of readdirSync(lib, { recursive: true }) as string[]) {
      if (!f.endsWith(".js") || f.includes("vite")) continue;
      for (const m of readFileSync(join(lib, f), "utf8").matchAll(/(?:CustomEvent\(|customEventName = )\\*["'](__playwright_\w+?__)\\*["']/g)) found.add(m[1]!);
    }
    expect(found.size).toBeGreaterThan(0);
    expect(NAMES).toEqual(expect.arrayContaining([...found]));
  });

  it.skipIf(!process.env.CLEARCOTE_LIVE_ENGINE)("are not seen by a page (live)", async () => {
    const server = createServer((_q, r) => { r.setHeader("content-type", "text/html"); r.end(`<!doctype html><h1 id=h>Shop</h1><button id=b>b</button><input id=i><script>window.seen=[];for(const n of ${JSON.stringify(NAMES)})addEventListener(n,(e)=>seen.push(e.type),true)</script>`); });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const browser = await launch({ executablePath: process.env.CLEARCOTE_LIVE_ENGINE, args: ["--no-sandbox"], quiet: true, geoip: false });
    try {
      const page = await browser.newPage();
      await page.goto(`http://127.0.0.1:${(server.address() as AddressInfo).port}/`);
      await page.locator("#b").click();
      await page.locator("#b").hover();
      await page.locator("#i").fill("x");
      expect(await page.locator("#h").innerText()).toBe("Shop");
      expect(await page.locator("#i").inputValue()).toBe("x");
      expect(await page.evaluate("seen")).toEqual([]);
    } finally { await browser.close(); server.close(); }
  }, 60_000);
});
