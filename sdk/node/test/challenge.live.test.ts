/**
 * LIVE: a page that replaces querySelector sees page.evaluate's lookups and none of isolatedEvaluate's
 * or waitForChallenge's. Skipped unless CLEARCOTE_LIVE_ENGINE names a Clearcote binary (and a licence
 * is available for a PRO build).
 *
 * WHY. A full-page bot check replaces Document.prototype.querySelector while it works. A script
 * that polled for the check's response field with page.evaluate restarted the check until it gave up
 * (2026-12-24, r79: 9 of 9 runs); the same read in an isolated world passed. This page does what the
 * check does and counts the calls. Mirrors sdk/python/tests/test_challenge_live.py.
 */
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import http from "node:http";
import type { AddressInfo } from "node:net";
import type { Browser } from "playwright-core";
import { isolatedEvaluate, launch, waitForChallenge } from "../src/index.js";
import { worldFor } from "../src/isolated.js";

const LIVE = process.env.CLEARCOTE_LIVE_ENGINE;

const PAGE = `<!doctype html><html><head><title>t</title></head><body>
<input type=hidden name=challenge-response value=tok><h1>Hello</h1>
<script>window.hits = [];
for (const P of [Document.prototype, Element.prototype]) for (const k of ['querySelector', 'querySelectorAll']) {
  const real = P[k];
  P[k] = function (s) { window.hits.push(String(s)); return real.apply(this, arguments); };
}</script></body></html>`;
const FIELD = "() => document.querySelector('[name=challenge-response]').value";
const hits = () => (window as any).hits.length as number; // reads a page variable: page world, no lookup
const field = () => (document.querySelector("[name=challenge-response]") as HTMLInputElement).value;
const url = (html: string) => "data:text/html," + encodeURIComponent(html);

describe.skipIf(!LIVE)("isolatedEvaluate / waitForChallenge on a real page", () => {
  let browser: Browser;
  beforeAll(async () => { browser = await launch({ executablePath: LIVE, headless: true, quiet: true }); }, 120_000);
  afterAll(async () => { await browser?.close(); });

  it("the page sees page.evaluate and not the isolated read", async () => {
    const page = await browser.newPage();
    await page.goto(url(PAGE));
    expect(await page.evaluate(hits)).toBe(0);
    expect(await isolatedEvaluate(page, FIELD)).toBe("tok");
    expect(await isolatedEvaluate(page, (sel: string) => document.querySelectorAll(sel).length, "h1")).toBe(1);
    expect(await waitForChallenge(page, { timeout: 2000 })).toBe(true);
    expect(await page.evaluate(hits)).toBe(0); // nothing the helpers did reached the page
    expect(await page.evaluate(field)).toBe("tok");
    expect(await page.evaluate(hits)).toBe(1); // the page-world read did
    expect(await isolatedEvaluate(page, "() => typeof window.hits")).toBe("undefined"); // the documented limit
    await page.close();
  }, 60_000);

  it("reports a challenge page that stays", async () => {
    const stuck = PAGE.replace("<title>t</title>",
      "<title>t</title><script src='/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=0'></script>");
    const page = await browser.newPage();
    await page.goto(url(stuck));
    expect(await waitForChallenge(page, { timeout: 800 })).toBe(false);
    await page.goto(url(PAGE)); // the world is made again after the navigation
    expect(await waitForChallenge(page, { timeout: 2000 })).toBe(true);
    await page.close();
  }, 60_000);
});


// A context id reused after a cross-site navigation (2026-12-26). Site B carries the challenge marker
// in its own document and same-site frames whose page world counts lookups. Before the fix the id
// kept from site A named a frame's MAIN world there: the read answered from the frame, the frame
// counted it, and waitForChallenge said "cleared". Mirrors the Python live test.
const FRAME = "<title>frame</title><script>window.bar=1;window.hits=0;" +
  "for(const k of ['querySelector','querySelectorAll']){const o=Document.prototype[k];" +
  "Document.prototype[k]=function(){window.hits++;return o.apply(this,arguments)}}</script><h2>frame</h2>";
const SITE_B = "<!doctype html><title>B</title><h1>B</h1>" +
  "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script>" +
  "<iframe src='/f'></iframe><iframe src='/f'></iframe><iframe src='/f'></iframe>";

describe.skipIf(!LIVE)("the helpers after a cross-site navigation", () => {
  let browser: Browser;
  const servers: http.Server[] = [];
  const serve = () => new Promise<number>((resolve) => {
    const s = http.createServer((req, res) => {
      const body = req.url === "/b" ? SITE_B : req.url === "/f" ? FRAME : req.url!.startsWith("/cdn") ? "" : "<title>A</title>";
      res.writeHead(200, { "content-type": "text/html" }).end(body);
    });
    servers.push(s);
    s.listen(0, "127.0.0.1", () => resolve((s.address() as AddressInfo).port));
  });
  beforeAll(async () => { browser = await launch({ executablePath: LIVE, headless: true, quiet: true }); }, 60_000);
  afterAll(async () => { await browser?.close(); for (const s of servers) s.close(); });

  it("read the main document, not a frame's page world", async () => {
    // two different sites, so the navigation moves the page to a new renderer process
    const siteA = `http://localhost:${await serve()}/a`, siteB = `http://127.0.0.1:${await serve()}/b`;
    const page = await browser.newPage();
    await page.goto(siteA);
    expect(await isolatedEvaluate(page, () => document.title)).toBe("A");   // the world, and its id, exist
    await page.goto(siteB);
    expect(await isolatedEvaluate(page, () => [document.title, location.pathname, typeof (window as any).bar]))
      .toEqual(["B", "/b", "undefined"]);
    const world = worldFor(page);
    const node = await world.nodeAt(30, 20);
    expect(await world.callOnNode(node!, "function () { return [this.ownerDocument.title, typeof window.bar] }"))
      .toEqual(["B", "undefined"]);
    expect(await waitForChallenge(page, { timeout: 800 })).toBe(false);     // site B's own marker is still there
    const counted: number[] = [];
    for (const f of page.frames().slice(1)) counted.push(await f.evaluate(() => (window as any).hits));
    expect(counted).toEqual([0, 0, 0]);
    await page.close();
  }, 60_000);
});
