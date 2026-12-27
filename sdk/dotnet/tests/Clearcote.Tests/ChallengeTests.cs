using System.Reflection;
using System.Text.Json;
using Microsoft.Playwright;
using Xunit;

namespace Clearcote.Tests;

// IsolatedEvaluateAsync and WaitForChallengeAsync read in an isolated world, never the page's (mirrors
// sdk/python/tests/test_challenge.py and sdk/node/test/challenge.test.ts).
public class ChallengeTests
{
    public class FakeCdp : DispatchProxy
    {
        public List<(string Method, Dictionary<string, object>? Args)> Calls { get; } = new();
        public Queue<string> Values { get; } = new();   // JSON of each Runtime.evaluate result value
        public bool StaleOnce { get; set; }
        public string? Thrown { get; set; }
        private int _nextCtx = 7;

        protected override object? Invoke(MethodInfo? method, object?[]? args)
        {
            if (method?.Name != "SendAsync") return Task.CompletedTask;
            var name = (string)args![0]!;
            Calls.Add((name, args.Length > 1 ? args[1] as Dictionary<string, object> : null));
            if (name == "Runtime.evaluate" && StaleOnce)
            {
                StaleOnce = false;
                return Task.FromException<JsonElement?>(new PlaywrightException("Cannot find context with specified id"));
            }
            string json = name switch
            {
                "Page.getFrameTree" => "{\"frameTree\":{\"frame\":{\"id\":\"MAIN\"}}}",
                "Page.createIsolatedWorld" => $"{{\"executionContextId\":{++_nextCtx}}}",
                "Runtime.evaluate" when Thrown is not null =>
                    $"{{\"exceptionDetails\":{{\"text\":\"Uncaught\",\"exception\":{{\"description\":{JsonSerializer.Serialize(Thrown)}}}}}}}",
                "Runtime.evaluate" when Values.Count > 0 && Values.Peek() == "UNREADABLE" => Unreadable(),
                "Runtime.evaluate" => $"{{\"result\":{{\"value\":{(Values.Count > 0 ? Values.Dequeue() : "null")}}}}}",
                _ => throw new InvalidOperationException(name),
            };
            return Task.FromResult<JsonElement?>(JsonDocument.Parse(json).RootElement.Clone());
        }

        private string Unreadable() { Values.Dequeue(); return "{\"result\":{}}"; }
    }

    private static (IPage Page, FakeCdp Cdp) Make(bool withCdp = true)
    {
        var cdp = DispatchProxy.Create<ICDPSession, FakeCdp>();
        var ctx = DispatchProxy.Create<IBrowserContext, IsolatedWorldTests.FakeContext>();
        var page = DispatchProxy.Create<IPage, IsolatedWorldTests.FakePage>();   // its Evaluate* throw: page world
        ((IsolatedWorldTests.FakeContext)(object)ctx).Cdp = withCdp ? cdp : null;
        ((IsolatedWorldTests.FakePage)(object)page).Context = ctx;
        return (page, (FakeCdp)(object)cdp);
    }

    [Fact]
    public async Task Runs_the_function_in_an_isolated_world()
    {
        var (page, cdp) = Make();
        cdp.Values.Enqueue("\"Example\"");
        const string fn = "(sel) => document.querySelector(sel).textContent";
        Assert.Equal("Example", await page.IsolatedEvaluateAsync<string>(fn, "h1"));
        Assert.Equal(new[] { "Page.getFrameTree", "Page.createIsolatedWorld", "Runtime.evaluate" },
            cdp.Calls.Select(c => c.Method).ToArray());
        var ev = cdp.Calls[2].Args!;
        Assert.Equal($"({fn})(\"h1\")", WorldStamp.Unstamped((string)ev["expression"]));
        Assert.Matches("^\\(\\(sel\\) => .*\\)\\(\\(globalThis\\[\"__cc[0-9a-f]{16}\"\\]=1,\"h1\"\\)\\)$", (string)ev["expression"]);
        Assert.Equal(8, ev["contextId"]);
        Assert.Equal(true, ev["returnByValue"]);
        Assert.Equal(true, ev["awaitPromise"]);
    }

    [Fact]
    public async Task Returns_typed_values_and_default_for_undefined()
    {
        var (page, cdp) = Make();
        cdp.Values.Enqueue("[1,2]");
        cdp.Values.Enqueue("UNREADABLE");
        Assert.Equal(new[] { 1, 2 }, await page.IsolatedEvaluateAsync<int[]>("() => [1, 2]"));
        Assert.Null(await page.IsolatedEvaluateAsync<string>("() => undefined"));
    }

    [Fact]
    public async Task Makes_the_world_again_after_a_navigation()
    {
        var (page, cdp) = Make();
        cdp.StaleOnce = true;
        cdp.Values.Enqueue("3");
        Assert.Equal(3, await page.IsolatedEvaluateAsync<int>("() => 3"));
        Assert.Equal(2, cdp.Calls.Count(c => c.Method == "Page.createIsolatedWorld"));
    }

    [Fact]
    public async Task Throws_what_the_function_threw()
    {
        var (page, cdp) = Make();
        cdp.Thrown = "TypeError: x is null";
        var e = await Assert.ThrowsAsync<IsolatedEvaluateException>(() => page.IsolatedEvaluateAsync<string>("() => x.y"));
        Assert.Contains("the function threw: TypeError: x is null", e.Message);
    }

    [Fact]
    public async Task Throws_when_the_page_cannot_be_reached_and_never_uses_the_page_world()
    {
        var (page, _) = Make(withCdp: false);
        var e = await Assert.ThrowsAsync<IsolatedEvaluateException>(() => page.IsolatedEvaluateAsync<int>("() => 1"));
        Assert.Contains("could not be reached: no cdp", e.Message);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("   ")]
    public async Task Refuses_a_missing_function(string? fn)
    {
        var (page, _) = Make();
        var e = await Assert.ThrowsAsync<ArgumentException>(() => page.IsolatedEvaluateAsync<int>(fn!));
        Assert.Contains("source of a JavaScript function", e.Message);
    }

    [Fact]
    public async Task Wait_returns_at_once_when_no_challenge_page_is_showing()
    {
        var (page, cdp) = Make();
        cdp.Values.Enqueue("\"n\"");
        cdp.Values.Enqueue("\"n\"");
        Assert.True(await page.WaitForChallengeAsync());
        var evals = cdp.Calls.Where(c => c.Method == "Runtime.evaluate").ToList();
        Assert.Equal(Challenge.ClearReads, evals.Count);
        Assert.All(evals, c => Assert.StartsWith("(" + Challenge.State, (string)c.Args!["expression"]));
    }

    [Fact]
    public async Task Wait_sits_through_the_challenge_the_reload_and_a_loading_document()
    {
        var (page, cdp) = Make();
        foreach (var v in new[] { "\"c\"", "\"c\"", "null", "\"n\"", "\"l\"", "\"n\"", "\"n\"" }) cdp.Values.Enqueue(v);
        Assert.True(await page.WaitForChallengeAsync());
        Assert.Equal(7, cdp.Calls.Count(c => c.Method == "Runtime.evaluate"));
    }

    [Fact]
    public async Task Wait_gives_up_after_the_timeout_and_says_so()
    {
        var (page, cdp) = Make();
        cdp.Values.Enqueue("\"c\"");
        Assert.False(await page.WaitForChallengeAsync(0));
    }

    [Fact]
    public void Waiter_needs_consecutive_clear_reads()
    {
        var w = new Challenge.Waiter(1000, 0);
        Assert.Null(w.Done("n", 100));
        Assert.Null(w.Done("c", 200));     // a new challenge page: the count starts over
        Assert.Null(w.Done("n", 300));
        Assert.True(w.Done("n", 400));
        var late = new Challenge.Waiter(1000, 0);
        Assert.False(late.Done("c", 1000));
        Assert.False(late.Done("n", 1500)); // one clear read after the deadline is not enough
    }

    [Fact]
    public void Timeout_is_a_number_of_milliseconds()
    {
        Assert.Equal(30000, Challenge.TimeoutMs(null));
        Assert.Equal(0, Challenge.TimeoutMs(0));
        Assert.Throws<ArgumentException>(() => Challenge.TimeoutMs(-1));
        Assert.Throws<ArgumentException>(() => Challenge.TimeoutMs(double.NaN));
    }
}
