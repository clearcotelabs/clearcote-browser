using System.Net;
using System.Net.Sockets;
using System.Reflection;
using Microsoft.Playwright;
using Xunit;

namespace Clearcote.Tests;

/// <summary>
/// A browser launched without a proxy shows this machine's own IP over WebRTC in every context, so a context or
/// page with its own proxy is refused unless ProxyPerContext took that address away. The last test runs a real
/// browser: skipped unless CLEARCOTE_LIVE_ENGINE points at one.
/// </summary>
public class ContextProxyTests
{
    private const string OwnIp = "198.51.100.7";
    private static readonly Proxy PageProxy = new() { Server = "http://p.test:8080", Username = "user", Password = "hunter2" };
    private static readonly GeoIp.GeoipApplied Looked = new(null, true, Task.CompletedTask, OwnIp);

    /// Stands in for Playwright's browser: answers every call with a failed task that names the method.
    public class FakeBrowser : DispatchProxy
    {
        protected override object? Invoke(MethodInfo? m, object?[]? args) => m!.Name switch
        {
            "NewContextAsync" => Task.FromException<IBrowserContext>(new NotSupportedException("reached " + m.Name)),
            "NewPageAsync" => Task.FromException<IPage>(new NotSupportedException("reached " + m.Name)),
            "get_Version" => "159",
            _ => throw new NotSupportedException(m.Name),
        };
    }

    private static IBrowser Guarded() => ContextProxyGuard.Wrap(DispatchProxy.Create<IBrowser, FakeBrowser>());

    [Fact]
    public async Task Refuses_a_context_or_page_proxy_and_never_prints_its_login()
    {
        var b = Guarded();
        var c = await Assert.ThrowsAsync<InvalidOperationException>(() => b.NewContextAsync(new() { Proxy = PageProxy }));
        var p = await Assert.ThrowsAsync<InvalidOperationException>(() => b.NewPageAsync(new() { Proxy = PageProxy }));
        foreach (var e in new[] { c, p })
        {
            Assert.Contains("ProxyPerContext = true", e.Message);
            Assert.DoesNotContain("hunter2", e.Message);
        }
    }

    [Fact]
    public async Task Passes_everything_else_to_the_browser()
    {
        var b = Guarded();
        Assert.Equal("159", b.Version);
        Assert.Equal("reached NewContextAsync", (await Assert.ThrowsAsync<NotSupportedException>(() => b.NewContextAsync())).Message);
        Assert.Equal("reached NewPageAsync", (await Assert.ThrowsAsync<NotSupportedException>(() => b.NewPageAsync(new() { Locale = "nl-NL" }))).Message);
    }

    [Fact]
    public void Applies_only_when_WebRTC_shows_the_looked_up_IP_and_there_is_no_proxy()
    {
        Assert.True(ContextProxyGuard.Applies(new LaunchOptions { WebrtcIp = OwnIp }, Looked));
        Assert.False(ContextProxyGuard.Applies(new LaunchOptions { WebrtcIp = OwnIp, Proxy = new ProxyOptions { Server = "http://p.test:8080" } }, Looked));
        Assert.False(ContextProxyGuard.Applies(new LaunchOptions { WebrtcIp = "203.0.113.9" }, GeoIp.GeoipApplied.None));
        Assert.False(ContextProxyGuard.Applies(new LaunchOptions(), Looked));
    }

    [Fact]
    public void ProxyPerContext_drops_the_looked_up_IP_and_real_STUN_but_keeps_one_the_caller_set()
    {
        var o = new LaunchOptions { WebrtcIp = OwnIp, ProxyPerContext = true, Quiet = true };
        Clearcote.DropAutoWebrtcIp(o, Looked);
        Assert.Null(o.WebrtcIp);
        Assert.False(GeoIp.DirectStunEligible(o, Looked, null));
        Assert.False(ContextProxyGuard.Applies(o, Looked));

        var set = new LaunchOptions { WebrtcIp = "203.0.113.9", ProxyPerContext = true, Quiet = true };
        Clearcote.DropAutoWebrtcIp(set, GeoIp.GeoipApplied.None);
        Assert.Equal("203.0.113.9", set.WebrtcIp);

        var off = new LaunchOptions { WebrtcIp = OwnIp, Quiet = true };
        Clearcote.DropAutoWebrtcIp(off, Looked);
        Assert.Equal(OwnIp, off.WebrtcIp);
    }

    [Fact]
    public async Task Live_a_context_on_its_own_proxy_sends_no_STUN_from_this_machine()
    {
        var exe = Environment.GetEnvironmentVariable("CLEARCOTE_LIVE_ENGINE");
        if (string.IsNullOrEmpty(exe)) return;
        using var route = new UdpClient("192.0.2.1", 9);   // connect() only picks a route: this machine's address
        var here = ((IPEndPoint)route.Client.LocalEndPoint!).Address;
        using var stun = new UdpClient(new IPEndPoint(here, 0));
        var packets = 0;
        _ = Task.Run(async () => { while (true) { await stun.ReceiveAsync(); Interlocked.Increment(ref packets); } });
        using var web = new TcpListener(IPAddress.Loopback, 0);
        web.Start();
        _ = Task.Run(async () =>
        {
            while (true)
            {
                using var c = await web.AcceptTcpClientAsync();
                var s = c.GetStream();
                _ = await s.ReadAsync(new byte[8192]);
                await s.WriteAsync("HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"u8.ToArray());
            }
        });
        var origin = $"http://127.0.0.1:{((IPEndPoint)web.LocalEndpoint).Port}";
        var proxy = new Proxy { Server = origin };
        var js = "async s => { const p = new RTCPeerConnection({iceServers:[{urls:s}]}); p.createDataChannel('x'); " +
                 "await p.setLocalDescription(await p.createOffer()); await new Promise(r => setTimeout(r, 2500)); p.close(); }";
        var stunUrl = $"stun:{here}:{((IPEndPoint)stun.Client.LocalEndPoint!).Port}";
        // Geoip = true: the suite turns the default lookup off (NoGeoip), and the looked-up address is what leaks.
        LaunchOptions Options(bool perContext) => new()
        {
            ExecutablePath = exe, Headless = true, Quiet = true, Fingerprint = "cp1", Args = new[] { "--no-sandbox" }, Geoip = true, ProxyPerContext = perContext,
        };

        var plain = await Clearcote.LaunchAsync(Options(false));
        try
        {
            await Assert.ThrowsAsync<InvalidOperationException>(() => plain.NewContextAsync(new() { Proxy = proxy }));
            var page = await plain.NewPageAsync();
            await page.GotoAsync(origin);
            await page.EvaluateAsync(js, stunUrl);
            Assert.True(Volatile.Read(ref packets) > 0, "control: without a proxy STUN leaves from this machine");
        }
        finally { await plain.CloseAsync(); }

        Interlocked.Exchange(ref packets, 0);
        var browser = await Clearcote.LaunchAsync(Options(true));
        try
        {
            var page = await (await browser.NewContextAsync(new() { Proxy = proxy })).NewPageAsync();
            await page.GotoAsync("http://site.test/");   // only the proxy can answer this name
            await page.EvaluateAsync(js, stunUrl);
            Assert.Equal(0, Volatile.Read(ref packets));
        }
        finally { await browser.CloseAsync(); }
    }
}
