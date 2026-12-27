/**
 * Read a page without the page seeing it, and wait for a full-page bot check to finish.
 *
 * `page.evaluate` runs in the page's own JavaScript world, so every DOM call in it goes through
 * functions the page can replace. A full-page bot check (the interstitial shown before a site loads)
 * can do exactly that while it works: it swaps in its own `querySelector` / `querySelectorAll`. A
 * script that polls for the check's response field there
 * (`document.querySelector('[name=challenge-response]')`) is seen, and the check restarts until it
 * gives up. Measured 2026-12-24 on engine r79: that poll looped 9 of 9 runs; the same read in an
 * isolated world passed 3 of 3, and a page that is only waited on passed 9 of 9. Stock Playwright on
 * genuine Chrome behaves the same way.
 *
 * `isolatedEvaluate(page, fn, arg)` runs `fn` in an isolated world (isolated.ts): the same DOM, its
 * own untouched prototypes. `waitForChallenge(page)` waits there until the challenge page is gone.
 * Neither clicks anything: a check that asks for a click still asks for it.
 *
 * Limits of an isolated world: it does not see the page's own JavaScript variables (`window.foo` set
 * by a page script), only the DOM; the main frame only; `arg` and the result are JSON values.
 *
 * Mirrors sdk/python/clearcote/_challenge.py and sdk/dotnet/src/Clearcote/Challenge.cs.
 */
import { worldFor } from "./isolated.js";

/** @internal 'c' the challenge page is showing, 'l' the document is still loading, 'n' neither. The
 *  marker is the challenge page's own loader script, which no passed page carries. */
export const CHALLENGE_STATE =
  "() => document.querySelector('script[src*=\"/cdn-cgi/challenge-platform/\"][src*=\"chl_page\"]')" +
  " ? 'c' : (document.readyState === 'loading' ? 'l' : 'n')";
/** @internal */
export const DEFAULT_TIMEOUT_MS = 30000;
/** @internal */
export const POLL_MS = 250;
/** @internal This many 'n' in a row: the reload after a pass shows an empty document first. */
export const CLEAR_READS = 2;

/** `isolatedEvaluate` could not run the function, or the function threw. */
export class IsolatedEvaluateError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = "IsolatedEvaluateError";
  }
}

export interface WaitForChallengeOptions {
  /** How long to wait, in milliseconds. Default 30000; 0 checks once without waiting. */
  timeout?: number;
}

/** @internal The function source and the JSON text of the argument that isolatedEvaluate sends. */
export function isolatedParts(fn: unknown, arg: unknown): [string, string] {
  const source = typeof fn === "function" ? String(fn) : fn;
  if (typeof source !== "string" || !source.trim()) {
    throw new TypeError("isolatedEvaluate: fn must be a function or the source of one, for example \"() => document.title\"");
  }
  let encoded: string | undefined;
  try { encoded = JSON.stringify(arg ?? null); } catch { encoded = undefined; }
  if (encoded === undefined) throw new TypeError("isolatedEvaluate: arg must be a JSON value");
  return [source, encoded];
}

/** @internal `(fn)(arg)` as text, before the isolated world adds its own check. */
export function isolatedExpression(fn: unknown, arg: unknown): string {
  const [source, encoded] = isolatedParts(fn, arg);
  return `(${source})(${encoded})`;
}

/** @internal The message of a script exception in a Runtime.evaluate answer, or undefined. */
export function thrownText(result: any): string | undefined {
  const d = result && typeof result === "object" ? result.exceptionDetails : undefined;
  if (!d) return undefined;
  return String(d.exception?.description ?? d.exception?.value ?? d.text ?? "script error");
}

/** @internal The caller's timeout in milliseconds. */
export function challengeTimeoutMs(timeout: unknown): number {
  if (timeout === undefined || timeout === null) return DEFAULT_TIMEOUT_MS;
  const t = typeof timeout === "number" ? timeout : Number.NaN;
  if (Number.isNaN(t)) throw new TypeError("waitForChallenge: timeout must be a number of milliseconds");
  if (t < 0) throw new TypeError("waitForChallenge: timeout must be zero or a positive number of milliseconds");
  return t;
}

/** @internal The pure part of waitForChallenge: feed it each reading, it says when to stop. */
export class ChallengeWaiter {
  private clear = 0;
  private readonly deadline: number;
  constructor(timeout: unknown, now: number) { this.deadline = now + challengeTimeoutMs(timeout); }
  /** true: no challenge page. false: timed out. undefined: read again. */
  done(state: unknown, now: number): boolean | undefined {
    this.clear = state === "n" ? this.clear + 1 : 0;
    if (this.clear >= CLEAR_READS) return true;
    if (now >= this.deadline) return false;
    return undefined;
  }
}

/**
 * Run `fn(arg)` in an isolated world of the page's main frame and resolve to its JSON value.
 * `fn` is a function (its source is sent; it cannot use variables from your code, pass them in
 * `arg`) or the source of one, and may be async. Rejects with `IsolatedEvaluateError` when the
 * function throws or the page cannot be reached.
 */
export async function isolatedEvaluate<T = unknown>(page: object, fn: string | ((arg: any) => unknown), arg?: unknown): Promise<T> {
  const [source, encoded] = isolatedParts(fn, arg);
  let result: any;
  try {
    result = await worldFor(page).evaluateRaw(source, encoded);
  } catch (err) {
    throw new IsolatedEvaluateError(`isolatedEvaluate: the page could not be reached: ${(err as Error)?.message ?? err}`, { cause: err });
  }
  const thrown = thrownText(result);
  if (thrown !== undefined) throw new IsolatedEvaluateError(`isolatedEvaluate: the function threw: ${thrown}`);
  return result?.result?.value as T;
}

/**
 * Wait until the page is not showing a full-page bot check.
 * Resolves to true as soon as no challenge page is showing (also when there never was one), false
 * when one is still showing after `timeout` ms. Reads only in an isolated world and clicks nothing.
 * Call it after `page.goto` and before the first `page.evaluate`.
 */
export async function waitForChallenge(page: object, options: WaitForChallengeOptions = {}): Promise<boolean> {
  const world = worldFor(page);
  const waiter = new ChallengeWaiter(options?.timeout, Date.now());
  for (;;) {
    const verdict = waiter.done(await world.evaluate(CHALLENGE_STATE), Date.now());
    if (verdict !== undefined) return verdict;
    await new Promise((r) => setTimeout(r, POLL_MS));
  }
}
