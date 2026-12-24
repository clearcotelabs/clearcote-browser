import { describe, it, expect, vi, afterEach } from "vitest";
import { attachHumanize } from "../src/humanize.js";
import { ISO_PLATFORM, ISO_VIEWPORT, ISO_VIEWPORT_GRID } from "../src/isolated.js";
import { gridOf, snapPx, snapPxIn } from "../src/pacing.js";

// A mouse reports whole screen pixels: every position humanize sends is on that grid, at the page's scale
// (mirrors tests/test_humanize_pixels.py).
const onGrid = (v: number, dpr: number) => Math.abs(v * dpr - Math.round(v * dpr)) < 1e-6;

describe("snapPx", () => {
  it.each([1, 1.25, 1.5, 1.75, 2])("lands on the screen grid at %s", (dpr) => {
    for (let k = 0; k < 400; k++) {
      const v = k * 0.3717 - 20, s = snapPx(v, dpr);
      expect(onGrid(s, dpr)).toBe(true);
      expect(Math.abs(s - v)).toBeLessThanOrEqual(0.5 / dpr + 1e-9);
    }
  });
  it("snapPxIn keeps an edge point on the element", () => {
    expect(snapPx(10.4)).toBe(10); // one pixel left of an element that starts at 10.4
    expect(snapPxIn(10.4, 10.4, 50)).toBe(11);
    expect(snapPxIn(49.8, 10.4, 49.9)).toBe(49);
    expect(snapPxIn(30.2, 10.4, 50)).toBe(30);
    expect(snapPxIn(5.6, 10.4, 50)).toBe(6); // asked for outside: plain rounding
    expect(snapPxIn(10.4, 10.3, 10.45)).toBe(10); // no pixel inside: plain rounding
    expect(snapPxIn(10.5, 10.5, 50, 1.25)).toBeCloseTo(11.2, 9);
  });
  it("gridOf", () => {
    expect(gridOf([800, 600, 1.25, 7, 87])).toEqual({ dpr: 1.25, x: 7, y: 87, measured: true });
    const seen = gridOf([800, 600, 1.25, 7, 87, 1]);
    expect(gridOf([800, 600, 1.25, 8, 80, 0])).toEqual({ dpr: 1.25, x: 8, y: 80, measured: false });
    expect(gridOf([800, 600, 1.25, 8, 80, 0], seen)).toBe(seen); // measured beats worked out
    expect(gridOf([800, 600, 1.5, 8, 80, 0], seen).x).toBe(8); // ... at the same scale
    for (const wh of [[800, 600], null, undefined, [800, 600, 0], [800, 600, NaN], [800, 600, null]]) {
      expect(gridOf(wh as any)).toEqual({ dpr: 1, x: 0, y: 0, measured: true });
    }
  });
  it("the grid is the screen's, not the page's", () => {
    // the page's corner at (7, 87) CSS px is at 8.75, 108.75 on a 125 % screen
    for (const v of [0.1, 33.3, 611.37]) expect(onGrid(snapPx(v, 1.25, 87) + 87, 1.25)).toBe(true);
    const s = snapPxIn(10.5, 10.5, 50, 1.25, 7);
    expect(s).toBeGreaterThanOrEqual(10.5);
    expect(s).toBeLessThan(11.3);
    expect(onGrid(s + 7, 1.25)).toBe(true);
  });
});

const fakePage = (dpr: number) => {
  const log: { x: number; y: number }[] = [];
  const noop = async () => undefined;
  const cdp = {
    send: async (method: string, params?: any): Promise<any> => {
      if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "MAIN" } } };
      if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
      if (method === "Runtime.evaluate") {
        if (params.expression.startsWith(`(${ISO_PLATFORM})`)) return { result: { value: "Win32" } };
        if (params.expression.startsWith(`(${ISO_VIEWPORT_GRID})`)) return { result: { value: [1200, 800, dpr, 7, 87] } };
        if (params.expression.startsWith(`(${ISO_VIEWPORT})`)) return { result: { value: [1200, 800] } };
        return { result: { value: null } };
      }
      throw new Error(method);
    },
  };
  const proto = Object.fromEntries(["fill", "click", "type", "dblclick", "hover", "press", "pressSequentially", "clear",
    "tap", "check", "uncheck", "dragTo"].map((k) => [k, noop]));
  const page = {
    mouse: { move: async (x: number, y: number) => { log.push({ x, y }); }, down: noop, up: noop, click: noop, wheel: noop, dblclick: noop },
    keyboard: { type: noop, press: noop, down: noop, up: noop, insertText: noop },
    click: noop, hover: noop, dblclick: noop, fill: noop, press: noop, type: noop, focus: noop, on: () => undefined,
    mainFrame: () => ({}), waitForTimeout: noop, viewportSize: () => ({ width: 1200, height: 800 }),
    context: () => ({ newCDPSession: async () => cdp }), locator: () => Object.create({ ...proto, page: () => null }),
  };
  return { page: page as any, log };
};

describe("humanized moves", () => {
  afterEach(() => { vi.useRealTimers(); });
  it.each([1, 1.25, 1.5])("are all on the grid at %s, none sent twice in a row", async (dpr) => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance", "Date"] });
    const drive = async (p: Promise<unknown>) => {
      let done = false;
      const q = p.finally(() => { done = true; });
      for (let i = 0; !done && i < 60_000; i++) await vi.advanceTimersByTimeAsync(1);
      await q;
    };
    const { page, log } = fakePage(dpr);
    await drive(attachHumanize({} as never, page, { humanize: true, seed: "px-1" }));
    await drive(page.mouse.move(180.2, 90.7));
    await drive(page.mouse.move(611.37, 402.81));
    expect(log.length).toBeGreaterThan(10);
    expect(log.every((m) => onGrid(m.x + 7, dpr) && onGrid(m.y + 87, dpr))).toBe(true);
    expect(log.some((m, i) => i > 0 && m.x === log[i - 1].x && m.y === log[i - 1].y)).toBe(false);
    expect(log[log.length - 1]).toEqual({ x: snapPx(611.37, dpr, 7), y: snapPx(402.81, dpr, 87) });
  });
});
