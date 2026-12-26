using Microsoft.Playwright;
using Xunit;

namespace Clearcote.Tests;

/// LIVE: a page that replaces querySelector sees page.EvaluateAsync's lookups and none of
/// IsolatedEvaluateAsync's or WaitForChallengeAsync's (mirrors sdk/node/test/challenge.live.test.ts and
/// sdk/python/tests/test_challenge_live.py). Skipped (a no-op) unless CLEARCOTE_LIVE_ENGINE names a
/// Clearcote binary.
///
/// WHY. A full-page bot check replaces Document.prototype.querySelector while it works. A script
/// that polled for the check's response field in the page's world restarted the check until it gave up
/// (2026-12-24, r79: 9 of 9 runs); the same read in an isolated world passed. This page does what the
/// check does and counts the calls.
public class ChallengeLiveTests
{
    private static string? LiveExe => Environment.GetEnvironmentVariable("CLEARCOTE_LIVE_ENGINE");

    private const string Page = @"<!doctype html><html><head><title>t</title></head><body>
<input type=hidden name=challenge-response value=tok><h1>Hello</h1>
<script>window.hits = [];
for (const P of [Document.prototype, Element.prototype]) for (const k of ['querySelector', 'querySelectorAll']) {
  const real = P[k];
  P[k] = function (s) { window.hits.push(String(s)); return real.apply(this, arguments); };
}</script></body></html>";
    private const string Field = "() => document.querySelector('[name=challenge-response]').value";
    private const string Hits = "() => window.hits.length";   // reads a page variable: page world, no lookup

    private static string Url(string html) => "data:text/html," + Uri.EscapeDataString(html);

    private static Task<IBrowser> LaunchAsync() => Clearcote.LaunchAsync(new LaunchOptions
    {
        ExecutablePath = LiveExe, Headless = true, Args = new[] { "--no-sandbox" }, Quiet = true,
    });

    [Fact]
    public async Task The_page_sees_page_evaluate_and_not_the_isolated_read()
    {
        if (string.IsNullOrEmpty(LiveExe)) return;
        var browser = await LaunchAsync();
        try
        {
            var page = await browser.NewPageAsync();
            await page.GotoAsync(Url(Page));
            Assert.Equal(0, await page.EvaluateAsync<int>(Hits));
            Assert.Equal("tok", await page.IsolatedEvaluateAsync<string>(Field));
            Assert.Equal(1, await page.IsolatedEvaluateAsync<int>("(sel) => document.querySelectorAll(sel).length", "h1"));
            Assert.True(await page.WaitForChallengeAsync(2000));
            Assert.Equal(0, await page.EvaluateAsync<int>(Hits));   // nothing the helpers did reached the page
            Assert.Equal("tok", await page.EvaluateAsync<string>(Field));
            Assert.Equal(1, await page.EvaluateAsync<int>(Hits));   // the page-world read did
            Assert.Equal("undefined", await page.IsolatedEvaluateAsync<string>("() => typeof window.hits"));   // the documented limit
        }
        finally { await browser.CloseAsync(); }
    }

    [Fact]
    public async Task Wait_reports_a_challenge_page_that_stays()
    {
        if (string.IsNullOrEmpty(LiveExe)) return;
        var stuck = Page.Replace("<title>t</title>",
            "<title>t</title><script src='/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=0'></script>");
        var browser = await LaunchAsync();
        try
        {
            var page = await browser.NewPageAsync();
            await page.GotoAsync(Url(stuck));
            Assert.False(await page.WaitForChallengeAsync(800));
            await page.GotoAsync(Url(Page));   // the world is made again after the navigation
            Assert.True(await page.WaitForChallengeAsync(2000));
        }
        finally { await browser.CloseAsync(); }
    }

    // --- a context id reused after a cross-site navigation (2026-12-26) ---------------------------
    // Site B carries the challenge marker in its own document and same-site frames whose page world
    // counts lookups. Before the fix the id kept from site A named a frame's MAIN world there: the read
    // answered from the frame, the frame counted it, and WaitForChallengeAsync said "cleared".

    private const string Frame = "<title>frame</title><script>window.bar=1;window.hits=0;"
        + "for(const k of ['querySelector','querySelectorAll']){const o=Document.prototype[k];"
        + "Document.prototype[k]=function(){window.hits++;return o.apply(this,arguments)}}</script><h2>frame</h2>";
    private const string SiteB = "<!doctype html><title>B</title><h1>B</h1>"
        + "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script>"
        + "<iframe src='/f'></iframe><iframe src='/f'></iframe><iframe src='/f'></iframe>";

    /// A minimal HTTP server on 127.0.0.1 (no HttpListener: that needs a URL reservation for some prefixes).
    private static (System.Net.Sockets.TcpListener Listener, int Port) Serve(CancellationToken stop)
    {
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        _ = Task.Run(async () =>
        {
            while (!stop.IsCancellationRequested)
            {
                System.Net.Sockets.TcpClient client;
                try { client = await listener.AcceptTcpClientAsync(stop); } catch { return; }
                _ = Task.Run(async () =>
                {
                    using (client)
                    {
                        try
                        {
                            var stream = client.GetStream();
                            var reader = new StreamReader(stream);
                            var first = await reader.ReadLineAsync() ?? "";
                            string? line;
                            while (!string.IsNullOrEmpty(line = await reader.ReadLineAsync())) { }
                            var path = first.Split(' ').ElementAtOrDefault(1) ?? "/";
                            var body = path == "/b" ? SiteB : path == "/f" ? Frame : path.StartsWith("/cdn", StringComparison.Ordinal) ? "" : "<title>A</title>";
                            var bytes = System.Text.Encoding.UTF8.GetBytes(body);
                            var head = System.Text.Encoding.ASCII.GetBytes(
                                $"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {bytes.Length}\r\nConnection: close\r\n\r\n");
                            await stream.WriteAsync(head);
                            await stream.WriteAsync(bytes);
                            await stream.FlushAsync();
                        }
                        catch (Exception) { /* the browser went away */ }
                    }
                });
            }
        });
        return (listener, ((System.Net.IPEndPoint)listener.LocalEndpoint).Port);
    }

    [Fact]
    public async Task A_cross_site_navigation_does_not_leave_the_helpers_in_a_frame()
    {
        if (string.IsNullOrEmpty(LiveExe)) return;
        using var stop = new CancellationTokenSource();
        var (a, portA) = Serve(stop.Token);
        var (b, portB) = Serve(stop.Token);
        var browser = await LaunchAsync();
        try
        {
            // two different sites, so the navigation moves the page to a new renderer process
            var page = await browser.NewPageAsync();
            await page.GotoAsync($"http://localhost:{portA}/a");
            Assert.Equal("A", await page.IsolatedEvaluateAsync<string>("() => document.title"));   // the world, and its id, exist
            await page.GotoAsync($"http://127.0.0.1:{portB}/b");
            Assert.Equal(new[] { "B", "/b", "undefined" },
                await page.IsolatedEvaluateAsync<string[]>("() => [document.title, location.pathname, typeof window.bar]"));
            var world = IsolatedWorld.For(page);
            var node = await world.NodeAtAsync(30, 20);
            var onNode = await world.CallOnNodeAsync(node!.Value, "function () { return [this.ownerDocument.title, typeof window.bar] }");
            Assert.Equal(new[] { "B", "undefined" }, onNode!.Value.EnumerateArray().Select(e => e.GetString()));
            Assert.False(await page.WaitForChallengeAsync(800));   // site B's own marker is still there
            var counted = new List<int>();
            foreach (var f in page.Frames.Skip(1)) counted.Add(await f.EvaluateAsync<int>("() => window.hits"));
            Assert.Equal(new[] { 0, 0, 0 }, counted);
        }
        finally
        {
            await browser.CloseAsync();
            stop.Cancel();
            a.Stop();
            b.Stop();
        }
    }
}
