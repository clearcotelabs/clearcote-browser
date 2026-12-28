import { describe, expect, it } from "vitest";
import type { Browser, BrowserContext } from "playwright-core";
import { asBrowserLike, installContextProxyGuard, launch } from "../src/index.js";

// launch() keeps one profile and newContext() returns that context: a proxy given there must not be
// dropped, or the site sees this machine's own IP.
const start = (launchProxy?: unknown) => {
  const context = { newPage: async () => "page" } as unknown as BrowserContext;
  return { context, browser: asBrowserLike(context, launchProxy) };
};
const LOGIN = { server: "http://p.test:8080", username: "u", password: "a@b" };

describe("newContext({ proxy }) on a profile launch", () => {
  it.each([undefined, { server: "http://other.test:8080" }])("refuses another proxy (launched with %o)", async (launchProxy) => {
    const { browser } = start(launchProxy);
    const proxy = { server: "http://user:hunter2@p.test:8080" };
    const error = await browser.newContext({ proxy }).catch((e: Error) => e);
    expect(String(error)).toContain("launch({ proxy })");
    expect(String(error)).not.toContain("hunter2");
    await expect(browser.newPage({ proxy })).rejects.toThrow("newPage({ proxy })");
  });

  it("treats another login as another exit", async () => {
    await expect(start(LOGIN).browser.newContext({ proxy: { ...LOGIN, username: "u2" } })).rejects.toThrow("launch({ proxy })");
  });

  it.each([LOGIN, { ...LOGIN, server: "P.test:8080" }, { server: "http://u:a%40b@p.test:8080" }])("accepts the launch proxy again: %o", async (proxy) => {
    const { browser, context } = start(LOGIN);
    expect(await browser.newContext({ proxy })).toBe(context);
  });

  it("without a proxy returns the context and opens pages as before", async () => {
    const { browser, context } = start(LOGIN);
    expect(await browser.newContext()).toBe(context);
    expect(await browser.newContext({ locale: "nl-NL" })).toBe(context);
    expect(await browser.newPage()).toBe("page");
  });

  it("knows the default port, and refuses a server it cannot read", async () => {
    const { browser, context } = start({ server: "http://p.test" });
    expect(await browser.newContext({ proxy: { server: "p.test:80" } })).toBe(context);
    await expect(browser.newContext({ proxy: { server: "http://p.test:notaport" } })).rejects.toThrow("clearcote");
  });
});

// Separate contexts: WebRTC carries the launch's address into every one of them.
describe("a context proxy while WebRTC shows this machine's IP", () => {
  it.each(["newContext", "newPage"] as const)("%s refuses it, and passes everything else on", async (method) => {
    const browser = { newContext: async (o?: unknown) => o, newPage: async (o?: unknown) => o } as unknown as Browser;
    installContextProxyGuard(browser);
    const error = await browser[method]({ proxy: { server: "http://user:hunter2@p.test:8080" } }).catch((e: Error) => e);
    expect(String(error)).toContain("proxyPerContext: true");
    expect(String(error)).not.toContain("hunter2");
    expect(await browser[method]({ locale: "nl-NL" })).toEqual({ locale: "nl-NL" });
    expect(await browser[method]()).toBeUndefined();
  });
});

it("proxyPerContext refuses a saved profile", async () => {
  await expect(launch({ cloud: false, docker: false, proxyPerContext: true, userDataDir: "p" } as never)).rejects.toThrow(/userDataDir/);
});
