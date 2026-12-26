import { describe, expect, it } from "vitest";
import { WorldStamp, unstamped } from "../src/isolated.js";

describe("WorldStamp", () => {
  it("guards a call in its argument, a node function in its body, and can be read back", () => {
    const st = new WorldStamp();
    expect(st.key).toMatch(/^__cc[0-9a-f]{16}$/);
    expect(st.key).not.toBe(new WorldStamp().key);
    const fresh = st.call("() => 1", "null");
    expect(fresh).toBe(`(() => 1)((globalThis["${st.key}"]=1,null))`);
    expect(unstamped(fresh)).toBe("(() => 1)(null)");
    const fn = "function (a) { return 1 }";
    expect(unstamped(st.function(fn))).toBe(fn);
    expect(st.settle({ exceptionDetails: {} })).toBe(false);   // nothing proven: still new
    expect(st.placed).toBe(false);
    expect(st.settle({ result: { value: 1 } })).toBe(false);
    expect(st.placed).toBe(true);
    const later = st.call("(s) => s", '"#q"');
    expect(later).toBe(`((s) => s)(globalThis["${st.key}"]===1?"#q":(()=>{throw "${st.mark}"})())`);
    expect(unstamped(later)).toBe('((s) => s)("#q")');
    expect(st.function(fn)).toBe(`function(a){if(globalThis["${st.key}"]!==1)return "${st.mark}";return(${fn}).call(this,a)}`);
    expect(unstamped(st.function(fn))).toBe(fn);
    expect(st.settle({ result: { value: st.mark } })).toBe(true);
    expect(st.settle({ exceptionDetails: { exception: { type: "string", value: st.mark } } })).toBe(true);
    expect(st.settle(undefined)).toBe(false);
    expect(unstamped("(() => 2)(null)")).toBe("(() => 2)(null)");
  });

  it("the guard really stops a foreign context, and runs in its own", () => {
    const st = new WorldStamp();
    // eslint-disable-next-line no-eval
    expect((0, eval)(st.call("(a) => a + 1", "1"))).toBe(2);          // first use places the key
    st.settle({ result: { value: 2 } });
    expect((0, eval)(st.call("(a) => a + 1", "2"))).toBe(3);          // our world: runs
    delete (globalThis as any)[st.key];                                // a context without the key
    let ran = false; (globalThis as any).__ran = () => { ran = true; };
    expect(() => (0, eval)(st.call("() => globalThis.__ran()", "null"))).toThrow(st.mark);
    expect(ran).toBe(false);                                           // the caller's function never ran
    const f = (0, eval)(`(${st.function("function () { globalThis.__ran(); return 1 }")})`);
    expect(f.call({}, null)).toBe(st.mark);
    expect(ran).toBe(false);
    delete (globalThis as any).__ran;
  });
});
