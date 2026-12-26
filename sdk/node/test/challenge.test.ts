import { describe, it, expect, vi, afterEach } from "vitest";
import { unstamped } from "../src/isolated.js";
import * as sdk from "../src/index.js";
import {
  CHALLENGE_STATE, CLEAR_READS, ChallengeWaiter, IsolatedEvaluateError, challengeTimeoutMs, isolatedEvaluate,
  isolatedExpression, waitForChallenge,
} from "../src/challenge.js";

// isolatedEvaluate and waitForChallenge read in an isolated world, never the page's (mirrors
// sdk/python/tests/test_challenge.py).
class FakeCdp {
  calls: [string, any][] = [];
  nextCtx = 7;
  constructor(public values: unknown[] = [], public staleOnce = false, public thrown = "") {}
  async send(method: string, params?: any): Promise<any> {
    this.calls.push([method, params]);
    if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "MAIN" } } };
    if (method === "Page.createIsolatedWorld") return { executionContextId: ++this.nextCtx };
    if (method === "Runtime.evaluate") {
      if (this.staleOnce) { this.staleOnce = false; throw new Error("Cannot find context with specified id"); }
      if (this.thrown) return { exceptionDetails: { text: "Uncaught", exception: { description: this.thrown } } };
      return { result: { value: this.values.shift() } };
    }
    throw new Error(method);
  }
}

const fakePage = (cdp: FakeCdp) => ({
  context: () => ({ newCDPSession: async () => cdp }),
  evaluate: () => { throw new Error("must not evaluate in the page's world"); },
  title: () => { throw new Error("must not read through Playwright"); },
});

afterEach(() => { vi.useRealTimers(); });

describe("isolatedEvaluate", () => {
  it("is public, with waitForChallenge and the error", () => {
    expect(sdk.isolatedEvaluate).toBe(isolatedEvaluate);
    expect(sdk.waitForChallenge).toBe(waitForChallenge);
    expect(sdk.IsolatedEvaluateError).toBe(IsolatedEvaluateError);
  });

  it("runs the function in an isolated world, without Runtime.enable", async () => {
    const cdp = new FakeCdp(["Example"]);
    const fn = "(sel) => document.querySelector(sel).textContent";
    expect(await isolatedEvaluate(fakePage(cdp), fn, "h1")).toBe("Example");
    expect(cdp.calls.map(([m]) => m)).toEqual(["Page.getFrameTree", "Page.createIsolatedWorld", "Runtime.evaluate"]);
    const sent = cdp.calls[2][1];
    expect({ ...sent, expression: unstamped(sent.expression) }).toEqual({
      expression: `(${fn})(${JSON.stringify("h1")})`, contextId: 8, returnByValue: true, awaitPromise: true,
    });
    expect(sent.expression).toMatch(/^\(\(sel\) => [\s\S]*\)\(\(globalThis\["__cc[0-9a-f]{16}"\]=1,"h1"\)\)$/);
  });

  it("takes a function as well as its source", () => {
    const f = (n: number) => n + 1;
    expect(isolatedExpression(f, 2)).toBe(`(${String(f)})(2)`);
    expect(isolatedExpression("() => 1", undefined)).toBe("(() => 1)(null)");
  });

  it("makes the world again after a navigation", async () => {
    const cdp = new FakeCdp([3], true);
    expect(await isolatedEvaluate(fakePage(cdp), "() => 3")).toBe(3);
    expect(cdp.calls.filter(([m]) => m === "Page.createIsolatedWorld").length).toBe(2);
  });

  it("rejects with what the function threw", async () => {
    const p = isolatedEvaluate(fakePage(new FakeCdp([], false, "TypeError: x is null")), "() => x.y");
    await expect(p).rejects.toBeInstanceOf(IsolatedEvaluateError);
    await expect(p).rejects.toThrow("the function threw: TypeError: x is null");
  });

  it("rejects when the page cannot be reached, and never uses the page world", async () => {
    const noCdp = { context: () => ({ newCDPSession: async () => { throw new Error("closed"); } }),
      evaluate: () => { throw new Error("must not fall back to page.evaluate"); } };
    await expect(isolatedEvaluate(noCdp, "() => 1")).rejects.toThrow("could not be reached: closed");
  });

  it("refuses a missing function and an argument that is not JSON", async () => {
    for (const fn of [undefined, "", "   ", 5]) {
      await expect(isolatedEvaluate(fakePage(new FakeCdp()), fn as any)).rejects.toThrow("fn must be a function or the source of one");
    }
    const loop: any = {}; loop.self = loop;
    await expect(isolatedEvaluate(fakePage(new FakeCdp()), "(a) => a", loop)).rejects.toThrow("arg must be a JSON value");
  });
});

describe("waitForChallenge", () => {
  it("returns at once when no challenge page is showing", async () => {
    const cdp = new FakeCdp(["n", "n"]);
    expect(await waitForChallenge(fakePage(cdp))).toBe(true);
    const evals = cdp.calls.filter(([m]) => m === "Runtime.evaluate");
    expect(evals.length).toBe(CLEAR_READS);
    expect(evals.every(([, p]) => p.expression.startsWith(`(${CHALLENGE_STATE}`))).toBe(true);
  });

  it("sits through the challenge, the reload and a loading document", async () => {
    vi.useFakeTimers();
    const cdp = new FakeCdp(["c", "c", undefined, "n", "l", "n", "n"]);
    const p = waitForChallenge(fakePage(cdp));
    await vi.runAllTimersAsync();
    expect(await p).toBe(true);
    expect(cdp.calls.filter(([m]) => m === "Runtime.evaluate").length).toBe(7);
  });

  it("gives up after the timeout and says so", async () => {
    expect(await waitForChallenge(fakePage(new FakeCdp(["c"])), { timeout: 0 })).toBe(false);
  });

  it("needs consecutive clear reads", () => {
    const w = new ChallengeWaiter(1000, 0);
    expect(w.done("n", 100)).toBeUndefined();
    expect(w.done("c", 200)).toBeUndefined(); // a new challenge page: the count starts over
    expect(w.done("n", 300)).toBeUndefined();
    expect(w.done("n", 400)).toBe(true);
    const late = new ChallengeWaiter(1000, 0);
    expect(late.done("c", 1000)).toBe(false);
    expect(late.done("n", 1500)).toBe(false); // one clear read after the deadline is not enough
  });

  it("takes a timeout in milliseconds only", () => {
    expect(challengeTimeoutMs(undefined)).toBe(30000);
    expect(challengeTimeoutMs(0)).toBe(0);
    for (const bad of ["soon", -1, Number.NaN]) expect(() => challengeTimeoutMs(bad)).toThrow("waitForChallenge: timeout");
  });
});
