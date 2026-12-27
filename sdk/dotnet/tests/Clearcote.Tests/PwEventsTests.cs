using System.Net;
using System.Text;
using Xunit;

namespace Clearcote.Tests;

/// <summary>
/// PwEvents: Playwright's page events get names a page cannot listen for. Same subject as the Node suite
/// (test/pwevents.test.ts) and the Python suite (tests/test_pwevents.py), which also compares the driver script.
/// </summary>
[Collection("Console")]
public class PwEventsTests
{
    private static string? LiveExe => Environment.GetEnvironmentVariable("CLEARCOTE_LIVE_ENGINE");

    [Fact]
    public void TheScriptFileIsWrittenOnceAndRepaired()
    {
        var dir = Directory.CreateTempSubdirectory("cc-pwevents-").FullName;
        try
        {
            var path = PwEvents.DriverScriptPath(dir)!;
            Assert.EndsWith(".cjs", path); // a .js file fails below a package.json with "type": "module"
            Assert.Equal(PwEvents.DriverScript, File.ReadAllText(path));
            File.WriteAllText(path, "broken");
            Assert.Equal(path, PwEvents.DriverScriptPath(dir));
            Assert.Equal(PwEvents.DriverScript, File.ReadAllText(path));
            Assert.Single(Directory.GetFiles(dir));
        }
        finally { Directory.Delete(dir, recursive: true); }
    }

    [Fact]
    public void TheCallersNodeOptionsAreKeptInFront()
    {
        Assert.Equal("--require \"/a b/x.js\"", PwEvents.NodeOptions(null, "/a b/x.js"));
        Assert.Equal("--max-old-space-size=512 --require \"/x.js\"", PwEvents.NodeOptions(" --max-old-space-size=512 ", "/x.js"));
    }

    [Fact]
    public async Task OnlyTheStartOfTheDriverSeesTheOption()
    {
        var before = Environment.GetEnvironmentVariable("NODE_OPTIONS");
        var during = await PwEvents.StartAsync(() => Task.FromResult(Environment.GetEnvironmentVariable("NODE_OPTIONS")));
        Assert.Contains("pw-driver-", during);
        Assert.Equal(before, Environment.GetEnvironmentVariable("NODE_OPTIONS"));
        await Assert.ThrowsAsync<InvalidOperationException>(() => PwEvents.StartAsync<int>(() => throw new InvalidOperationException()));
        Assert.Equal(before, Environment.GetEnvironmentVariable("NODE_OPTIONS"));

        Environment.SetEnvironmentVariable(PwEvents.KeepVariable, "1");
        try { Assert.Equal(before, await PwEvents.StartAsync(() => Task.FromResult(Environment.GetEnvironmentVariable("NODE_OPTIONS")))); }
        finally { Environment.SetEnvironmentVariable(PwEvents.KeepVariable, null); }
    }

    /// Skipped unless CLEARCOTE_LIVE_ENGINE points at a chrome binary.
    [Fact]
    public async Task Live_APageSeesNoneOfTheEvents()
    {
        if (string.IsNullOrEmpty(LiveExe)) return;
        const string html = "<!doctype html><h1 id=h>Shop</h1><button id=b>b</button><input id=i><script>window.seen=[];"
            + "for(const n of ['__playwright_mark_target__','__playwright_unmark_target__','__playwright_reset_targets__','__playwright_global_listeners_check__'])"
            + "addEventListener(n,(e)=>seen.push(e.type),true)</script>";
        var port = new Random().Next(20000, 40000);
        using var server = new HttpListener();
        server.Prefixes.Add($"http://127.0.0.1:{port}/");
        server.Start();
        _ = Task.Run(async () =>
        {
            while (server.IsListening)
            {
                HttpListenerContext c;
                try { c = await server.GetContextAsync(); } catch (Exception) { return; }
                c.Response.ContentType = "text/html";
                c.Response.Close(Encoding.UTF8.GetBytes(html), willBlock: true);
            }
        });
        var browser = await Clearcote.LaunchAsync(new LaunchOptions { ExecutablePath = LiveExe, Args = new[] { "--no-sandbox" }, Quiet = true });
        try
        {
            var page = await browser.NewPageAsync();
            await page.GotoAsync($"http://127.0.0.1:{port}/");
            await page.Locator("#b").ClickAsync();
            await page.Locator("#b").HoverAsync();
            await page.Locator("#i").FillAsync("x");
            Assert.Equal("Shop", await page.Locator("#h").InnerTextAsync());
            Assert.Equal("x", await page.Locator("#i").InputValueAsync());
            Assert.Empty(await page.EvaluateAsync<string[]>("seen"));
        }
        finally { await browser.CloseAsync(); }
    }
}
