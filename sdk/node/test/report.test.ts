// `clearcote report`: what one visit records, and what never reaches the file (mirrors sdk/python/tests/test_report.py).
import { describe, expect, it } from "vitest";
import {
  buildReport, checksIn, cleanError, fullPageCheck, reportLines, runReport, safeTarget, scrubHome, stripUrl, visit, defaultReportName,
} from "../src/report.js";
import { USAGE, commandUsage, infoForReport } from "../src/cli-commands.js";

const CHECK = '<html><script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=1"></script></html>';
const REAL = "<html><body>shop</body></html>";

interface State { title: string; url: string; html: string; frames?: string[] }

function fakePage(states: State[], responses: Array<[string, number, boolean]> = []) {
  const main = {};
  const handlers: Array<(r: unknown) => void> = [];
  const page = {
    i: 0,
    state: () => states[Math.min(page.i, states.length - 1)],
    on: (_n: string, fn: (r: unknown) => void) => { handlers.push(fn); },
    goto: async (_url: string) => {
      for (const [url, status, nav] of responses) {
        for (const h of handlers) {
          h({ url: () => url, status: () => status, request: () => ({ isNavigationRequest: () => nav, frame: () => (nav ? main : {}) }) });
        }
      }
    },
    title: async () => page.state().title,
    url: () => page.state().url,
    content: async () => page.state().html,
    frames: () => (page.state().frames ?? []).map((u) => ({ url: () => u })),
    mainFrame: () => main,
    locator: () => ({ innerText: async () => "  Access   denied\n\nReference #18.abc  " }),
    screenshot: async () => Buffer.from([0xff, 0xd8, 1, 2]),
    waitForTimeout: async () => undefined,
    evaluate: async () => { throw new Error("the report must not run a script in the page's own world"); },
    waitForFunction: async () => { throw new Error("the report must not run a script in the page's own world"); },
  };
  return page;
}

function hooks(page: { i: number }) {
  let t = 0;
  return { now: () => t, sleep: async (s: number) => { t += s; page.i += 1; }, env: async () => ({ webdriver: false }) };
}

describe("clearcote report", () => {
  it("drops credentials, query and fragment from visited addresses", () => {
    expect(stripUrl("https://u:p@a.test/x/y?token=1#f")).toBe("https://a.test/x/y");
    expect(safeTarget("https://u:p@a.test/x?q=1")).toBe("https://a.test/x?q=1");
    expect(safeTarget("https://u:p@ss@a.test/x?q=1")).toBe("https://a.test/x?q=1");
    expect(safeTarget("https://a.test?mail=me@b.test")).toBe("https://a.test?mail=me@b.test");
  });

  it("names checks by where they load from", () => {
    expect(checksIn(["https://www.google.com/recaptcha/api2/anchor?k=1"])).toEqual(["google.com/recaptcha"]);
    expect(checksIn(["https://x.test/a", "<script src='https://js.hcaptcha.com/1/api.js'>"])).toEqual(["hcaptcha.com"]);
    expect(checksIn(["https://example.com/"])).toEqual([]);
    expect(fullPageCheck(CHECK)).toBe(true);
    expect(fullPageCheck(REAL)).toBe(false);
  });

  it("records the documents, the timeline and the end state of a visit", async () => {
    const page = fakePage(
      [{ title: "Just a moment...", url: "https://shop.test/p?id=7", html: CHECK, frames: ["https://challenges.cloudflare.com/cdn-cgi/x"] },
        { title: "Just a moment...", url: "https://shop.test/p?id=7", html: CHECK },
        { title: "Shop", url: "https://shop.test/p?id=7&s=abc", html: REAL }],
      [["https://shop.test/p?id=7&token=SECRET", 403, true], ["https://shop.test/p?id=7", 200, true], ["https://shop.test/app.js?v=2", 200, false]],
    );
    const { part, shot } = await visit(page as never, "https://user:pw@shop.test/p?id=7&token=SECRET#x", 3, true, hooks(page));
    expect(part.ok).toBe(true);
    expect(part.documents).toEqual([{ status: 403, url: "https://shop.test/p" }, { status: 200, url: "https://shop.test/p" }]);
    expect(part.timeline!.map((s) => s.title)).toEqual(["Just a moment...", "Shop"]); // unchanged samples collapse
    expect(part.timeline![0].fullPageCheck).toBe(true);
    expect(part.fullPageCheckAtEnd).toBe(false);
    expect(part.checksSeen).toEqual(["challenges.cloudflare.com"]); // came and went, stays listed
    expect(part.finalUrl).toBe("https://shop.test/p");
    expect(part.text).toBe("Access denied Reference #18.abc");
    expect(part.browser).toEqual({ webdriver: false });
    expect(shot).toEqual({ type: "image/jpeg", base64: Buffer.from([0xff, 0xd8, 1, 2]).toString("base64") });
    expect(JSON.stringify(part)).not.toMatch(/SECRET|pw@/);
  });

  it("records a failed navigation and still describes the page", async () => {
    const page = fakePage([{ title: "", url: "about:blank", html: "" }]);
    page.goto = async () => { throw new Error("net::ERR_PROXY_CONNECTION_FAILED at https://shop.test\nCall log: ..."); };
    const { part } = await visit(page as never, "https://shop.test/", 1, false, hooks(page));
    expect(part.ok).toBe(false);
    expect(part.error).toMatch(/^net::ERR_PROXY_CONNECTION_FAILED/);
    expect(part.timeline!.length).toBeGreaterThan(0);
    expect(part.checksSeen).toEqual([]);
  });

  it("keeps the login of an address out of an error message", async () => {
    const page = fakePage([{ title: "", url: "about:blank", html: "" }]);
    page.goto = async () => { throw new Error("page.goto: net::ERR_FAILED at https://user:pw@shop.test/p"); };
    const { part } = await visit(page as never, "https://user:pw@shop.test/p", 1, false, hooks(page));
    expect(part.error).toBe("page.goto: net::ERR_FAILED at https://shop.test/p");
  });

  it("passes the options to launch and writes no proxy credentials", async () => {
    const page = fakePage([{ title: "Shop", url: "https://shop.test/", html: REAL }]);
    const seen: { kw?: Record<string, unknown>; closed?: boolean } = {};
    const proxy = { server: "http://gw.test:8080", username: "USER", password: "PASSWORD" };
    const r = await runReport("https://shop.test/", async (kw) => {
      seen.kw = kw;
      return { newPage: async () => page, close: async () => { seen.closed = true; } };
    }, async () => ({ sdk: { version: "x" } }), {
      headless: false, proxy, proxyLabel: "http://gw.test:8080", fingerprint: "user-1", platform: "windows", waitSec: 0,
      note: "my script clicks Login next", hooks: hooks(page),
    });
    expect(seen.kw).toEqual({ headless: false, quiet: true, cloud: false, proxy, fingerprint: "user-1", platform: "windows" });
    expect(seen.closed).toBe(true);
    expect(r.schema).toBe(1);
    expect(r.options.proxy).toBe("http://gw.test:8080");
    expect(r.note).toMatch(/^my script/);
    expect(JSON.stringify(r)).not.toMatch(/PASSWORD|USER/);
  });

  it("still gives a report when the browser does not start", async () => {
    const r = await runReport("https://shop.test/", async () => { throw new Error("no binary installed"); }, async () => ({ sdk: {} }), { waitSec: 0 });
    expect(r.visit).toEqual({ ok: false, error: "the browser did not start: no binary installed" });
    expect(r.screenshot).toBeUndefined();
    expect(reportLines(r, "x.json").some((l) => l.includes("FAILED"))).toBe(true);
  });

  it("prints the same summary lines as the Python SDK", () => {
    const r = buildReport("https://shop.test/p", { headless: true, proxy: null, fingerprint: null, platform: null, waitSeconds: 20 }, {}, {
      ok: true, seconds: 22, documents: [{ status: 403, url: "a" }, { status: 200, url: "a" }], title: "Shop", fullPageCheckAtEnd: false,
      checksSeen: ["google.com/recaptcha"], timeline: [{ t: 0.3, title: "x", url: "a", fullPageCheck: true, checksSeen: [] },
        { t: 5, title: "Shop", url: "a", fullPageCheck: false, checksSeen: [] }],
    }, null);
    expect(reportLines(r, "C:/x.json").slice(0, 8)).toEqual([
      "Page            https://shop.test/p",
      "Document        403 -> 200",
      "Title at end    Shop",
      "Watched         22.0 s, the page changed 1 time(s) after loading",
      "Full-page check not showing at the end",
      "Checks seen     google.com/recaptcha",
      "Picture         not included",
      "Written to      C:/x.json",
    ]);
  });

  it("removes query strings from errors and the home directory from paths", () => {
    const e = new Error("Page.goto: net::ERR_FAILED at https://u:p@shop.test/login?session=SECRET&x=1\nCall log:");
    expect(cleanError(e)).toBe("Page.goto: net::ERR_FAILED at https://shop.test/login");
    const info = { binary: { path: "C:\\Users\\Jane Doe\\AppData\\clearcote\\chrome.exe", cached: [{ path: "c:/users/jane doe/x" }] }, n: 3 };
    expect(scrubHome(info, "C:\\Users\\Jane Doe")).toEqual({ binary: { path: "~\\AppData\\clearcote\\chrome.exe", cached: [{ path: "~/x" }] }, n: 3 });
    expect(scrubHome({ p: "/home/jane/.cache/x", q: "/HOME/JANE" }, "/home/jane")).toEqual({ p: "~/.cache/x", q: "/HOME/JANE" });
    expect(scrubHome({ p: "/x" }, "/")).toEqual({ p: "/x" });
  });

  it("is documented, and does not launch a second time for its info", async () => {
    expect(USAGE).toContain("clearcote report <url>");
    expect(USAGE).toContain("REPORT FLAGS");
    expect(commandUsage("report")).toContain("--no-screenshot");
    const info = await infoForReport(undefined, (async (_f: unknown, launchFn: (o: unknown) => Promise<unknown>) => {
      let launch: unknown;
      try { await launchFn({}); launch = { tested: true, ok: true }; } catch { launch = { tested: true, ok: false, error: "skipped" }; }
      return { launch };
    }) as never);
    expect(info.launch).toEqual({ tested: false, reason: "not run again: the visit in this report is the launch test" });
    expect(defaultReportName(new Date(2026, 11, 27, 14, 5, 9))).toBe("clearcote-report-20261227-140509.json");
  });
});
