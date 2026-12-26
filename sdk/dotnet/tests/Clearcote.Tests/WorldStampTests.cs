using System.Reflection;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.Playwright;
using Xunit;

namespace Clearcote.Tests;

// A navigation into a new renderer process restarts context ids, so the id kept from the old document
// can name a live context that is not ours (measured 2026-12-26 on r79: a child frame's MAIN world).
// Nothing errors there; the stamp is what notices. Mirrors the Python and Node tests.
public class WorldStampTests
{
    private static JsonElement? J(string json) => JsonDocument.Parse(json).RootElement.Clone();

    [Fact]
    public void Guards_a_call_in_its_argument_and_a_node_function_in_its_body()
    {
        var st = new WorldStamp();
        Assert.Matches("^__cc[0-9a-f]{16}$", st.Key);
        Assert.NotEqual(st.Key, new WorldStamp().Key);
        var fresh = st.Call("() => 1", "null");
        Assert.Equal($"(() => 1)((globalThis[\"{st.Key}\"]=1,null))", fresh);
        Assert.Equal("(() => 1)(null)", WorldStamp.Unstamped(fresh));
        const string fn = "function (a) { return 1 }";
        Assert.Equal(fn, WorldStamp.Unstamped(st.Function(fn)));
        Assert.False(st.Settle(J("{\"exceptionDetails\":{}}")));   // nothing proven: still new
        Assert.False(st.Placed);
        Assert.False(st.Settle(J("{\"result\":{\"value\":1}}")));
        Assert.True(st.Placed);
        var later = st.Call("(s) => s", "\"#q\"");
        Assert.Equal($"((s) => s)(globalThis[\"{st.Key}\"]===1?\"#q\":(()=>{{throw \"{st.Mark}\"}})())", later);
        Assert.Equal("((s) => s)(\"#q\")", WorldStamp.Unstamped(later));
        Assert.Equal($"function(a){{if(globalThis[\"{st.Key}\"]!==1)return \"{st.Mark}\";return({fn}).call(this,a)}}", st.Function(fn));
        Assert.Equal(fn, WorldStamp.Unstamped(st.Function(fn)));
        Assert.True(st.Settle(J($"{{\"result\":{{\"value\":\"{st.Mark}\"}}}}")));
        Assert.True(st.Settle(J($"{{\"exceptionDetails\":{{\"exception\":{{\"type\":\"string\",\"value\":\"{st.Mark}\"}}}}}}")));
        Assert.False(st.Settle(null));
        Assert.Equal("(() => 2)(null)", WorldStamp.Unstamped("(() => 2)(null)"));
    }

    /// Context 8 is ours until Navigate(); after it id 8 is someone else's and a new world gets id 9.
    public class ReusedIdCdp : DispatchProxy
    {
        public List<(string Method, Dictionary<string, object>? Args)> Calls { get; } = new();
        public Queue<string> Values { get; } = new();
        public List<string> RanInForeign { get; } = new();
        private readonly Dictionary<int, string> _keys = new();
        private int _nextCtx = 7, _resolvedIn;

        public void Navigate() => _keys.Clear();

        private bool Owns(int ctx, string script)
        {
            var key = Regex.Match(script, "globalThis\\[\"(__cc[0-9a-f]{16})\"\\]").Groups[1].Value;
            if (script.Contains($"globalThis[\"{key}\"]=1", StringComparison.Ordinal)) { _keys[ctx] = key; return true; }
            return _keys.TryGetValue(ctx, out var k) && k == key;
        }

        protected override object? Invoke(MethodInfo? method, object?[]? args)
        {
            if (method?.Name != "SendAsync") return Task.CompletedTask;
            var name = (string)args![0]!;
            var p = args.Length > 1 ? args[1] as Dictionary<string, object> : null;
            Calls.Add((name, p));
            string json;
            switch (name)
            {
                case "Page.getFrameTree": json = "{\"frameTree\":{\"frame\":{\"id\":\"MAIN\"}}}"; break;
                case "Page.createIsolatedWorld": json = $"{{\"executionContextId\":{++_nextCtx}}}"; break;
                case "DOM.resolveNode": _resolvedIn = (int)p!["executionContextId"]; json = "{\"object\":{\"objectId\":\"obj-1\"}}"; break;
                case "Runtime.releaseObject": json = "{}"; break;
                default:
                    var isEval = name == "Runtime.evaluate";
                    var script = (string)p![isEval ? "expression" : "functionDeclaration"];
                    var ctx = isEval ? (int)p["contextId"] : _resolvedIn;
                    if (Owns(ctx, script)) { json = $"{{\"result\":{{\"value\":{Values.Dequeue()}}}}}"; break; }
                    RanInForeign.Add(script);
                    var mark = Regex.Match(script, "clearcote-stale-world:__cc[0-9a-f]{16}").Value;
                    json = isEval
                        ? $"{{\"exceptionDetails\":{{\"text\":\"Uncaught\",\"exception\":{{\"type\":\"string\",\"value\":\"{mark}\"}}}}}}"
                        : $"{{\"result\":{{\"value\":\"{mark}\"}}}}";
                    break;
            }
            return Task.FromResult<JsonElement?>(JsonDocument.Parse(json).RootElement.Clone());
        }
    }

    private static (IPage Page, ReusedIdCdp Cdp) Make(params string[] values)
    {
        var cdp = DispatchProxy.Create<ICDPSession, ReusedIdCdp>();
        var fake = (ReusedIdCdp)(object)cdp;
        foreach (var v in values) fake.Values.Enqueue(v);
        var ctx = DispatchProxy.Create<IBrowserContext, IsolatedWorldTests.FakeContext>();
        ((IsolatedWorldTests.FakeContext)(object)ctx).Cdp = cdp;
        var page = DispatchProxy.Create<IPage, IsolatedWorldTests.FakePage>();
        ((IsolatedWorldTests.FakePage)(object)page).Context = ctx;
        return (page, fake);
    }

    [Fact]
    public async Task Evaluate_notices_a_reused_context_id_and_makes_the_world_again()
    {
        var (page, cdp) = Make("\"first\"", "\"second\"");
        var w = IsolatedWorld.For(page);
        Assert.Equal("first", (await w.EvaluateAsync("() => document.title"))!.Value.GetString());
        cdp.Navigate();
        Assert.Equal("second", (await w.EvaluateAsync("() => document.title"))!.Value.GetString());
        Assert.Equal(2, cdp.Calls.Count(c => c.Method == "Page.createIsolatedWorld"));
        Assert.Equal(new[] { 8, 8, 9 }, cdp.Calls.Where(c => c.Method == "Runtime.evaluate").Select(c => (int)c.Args!["contextId"]));
        Assert.Single(cdp.RanInForeign);   // only the guard reached the other context
    }

    [Fact]
    public async Task IsolatedEvaluate_never_hands_back_the_other_contexts_answer()
    {
        var (page, cdp) = Make("\"first\"", "\"second\"");
        Assert.Equal("first", await page.IsolatedEvaluateAsync<string>("() => 1"));
        cdp.Navigate();
        Assert.Equal("second", await page.IsolatedEvaluateAsync<string>("() => 1"));
    }

    [Fact]
    public async Task CallOnNode_notices_it_too()
    {
        var (page, cdp) = Make("\"first\"", "\"second\"");
        var w = IsolatedWorld.For(page);
        Assert.Equal("first", (await w.EvaluateAsync("() => 1"))!.Value.GetString());
        cdp.Navigate();
        Assert.Equal("second", (await w.CallOnNodeAsync(42, "function () { return this.tagName }"))!.Value.GetString());
        Assert.Single(cdp.RanInForeign);
        Assert.Equal(new[] { 8, 9 }, cdp.Calls.Where(c => c.Method == "DOM.resolveNode").Select(c => (int)c.Args!["executionContextId"]));
    }
}
