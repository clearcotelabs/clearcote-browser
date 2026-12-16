/**
 * Playwright's own page events, under names a page cannot listen for (mirrors sdk/python/clearcote/_pwevents.py).
 *
 * Before many actions (click, fill, hover, text and attribute reads) Playwright's injected script dispatches
 * `__playwright_reset_targets__` on the document and `__playwright_mark_target__` on the element, for its trace
 * recorder. DOM events cross JavaScript worlds, so any page can `addEventListener` those fixed names and learn
 * that Playwright drives the browser. `__playwright_global_listeners_check__` does the same on `window` when the
 * page replaces its `<html>` element.
 *
 * The names only have to match between Playwright's own scripts, so each browser the SDK returns gets random ones:
 * tracing keeps working, and a page has nothing to listen for. Playwright runs in this process here, so the rename
 * happens on that browser's own connection as a script leaves for the browser. A browser the caller launches with
 * `playwright-core` directly is left alone. `CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS=1` turns it off.
 */
import { randomBytes } from "node:crypto";

const NAMES = /__playwright_(?:mark_target|unmark_target|reset_targets|(?:snapshotter_)?global_listeners_check)__/g;

/** Playwright's two scripts that use the names: the injected script and the trace recorder's snapshotter. A
 * caller's own script that mentions a name is sent as written. */
const OWN_SCRIPT = /_setupGlobalListenersRemovalDetection|__playwright_snapshotter_global_listeners_check__/;

/** One random name per event, the same for every script of one browser. */
export function eventRenamer(): (text: string) => string {
  const base = randomBytes(8).toString("hex").replace(/[0-9]/g, (d) => "ghijklmnop"[Number(d)]!);
  const renamed = new Map<string, string>();
  return (text) => {
    if (!OWN_SCRIPT.test(text)) return text;
    return text.replace(NAMES, (name) => {
      if (!renamed.has(name)) renamed.set(name, base + "qrstuvwxyz"[renamed.size]);
      return renamed.get(name)!;
    });
  };
}

type Params = Record<string, unknown> | undefined;
interface Wire { _rawSend?: (sessionId: string, method: string, params: Params) => number; }

/** The server-side CDP connection behind a Browser or BrowserContext (null for an unknown Playwright). */
function wireOf(target: unknown): Wire | null {
  const toImpl = (target as { _connection?: { toImpl?: (x: unknown) => unknown } })._connection?.toImpl;
  const impl = toImpl?.(target) as { _connection?: Wire; _browser?: { _connection?: Wire } } | undefined;
  const wire = impl?._connection ?? impl?._browser?._connection;
  return typeof wire?._rawSend === "function" ? wire : null;
}

const done = new WeakSet<object>();
let warned = false;

/** Rename Playwright's page events for this browser. Call it before anything runs in a page. Returns whether the
 * browser is covered; a failure is reported once and never stops a launch. */
export function quietPlaywrightEvents(target: unknown, env: NodeJS.ProcessEnv = process.env): boolean {
  if (!["", "0", undefined].includes(env.CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS)) return false;
  let wire: Wire | null = null;
  try { wire = wireOf(target); } catch { /* reported below */ }
  if (!wire) {
    if (!warned && !env.CLEARCOTE_NO_WARN) {
      warned = true;
      console.warn("clearcote: Playwright's page events keep their own names, which a page can listen for: this Playwright version is built in a way the SDK does not know");
    }
    return false;
  }
  if (done.has(wire)) return true;
  done.add(wire);
  const rename = eventRenamer();
  const send = wire._rawSend!;
  wire._rawSend = function (this: Wire, sessionId, method, params) {
    const key = method === "Runtime.evaluate" ? "expression" : method === "Page.addScriptToEvaluateOnNewDocument" ? "source" : null;
    const text = key && params ? params[key] : undefined;
    return send.call(this, sessionId, method, typeof text === "string" ? { ...params, [key!]: rename(text) } : params);
  };
  return true;
}
