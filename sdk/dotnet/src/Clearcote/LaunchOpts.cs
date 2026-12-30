using System.Text.RegularExpressions;
namespace Clearcote;

/// Proxy descriptor (mirrors the Playwright proxy shape the Node SDK reads).
public sealed class ProxyOptions
{
    public string? Server { get; set; }
    public string? Username { get; set; }
    public string? Password { get; set; }
    public string? Bypass { get; set; }
}

/// Default/always-on Chromium arg helpers (ports launchopts.ts).
public static class LaunchOpts
{
    /// Privacy-Sandbox features Clearcote disables by default (a stock, un-enrolled Chrome profile).
    /// WebUSB is deliberately excluded: it is a device API, not a Privacy Sandbox feature, and it
    /// ships alongside Web Serial/WebHID/Web Bluetooth under identical gating. Disabling only
    /// WebUSB produced a device-API family split no real Chromium exhibits.
    public static readonly string[] PrivacySandboxFeatures =
    {
        "BrowsingTopics", "BrowsingTopicsDocumentAPI", "Fledge", "InterestGroupStorage",
        "PrivateAggregationApi", "SharedStorageAPI", "FencedFrames",
    };

    /// Features Google turns OFF in Chrome from its servers (the variations seed), which a build that
    /// never fetches a seed keeps ON. Genuine Chrome has them only in the first session of a new
    /// profile, before the seed arrives. Measured 2026-11-21 on genuine Chrome 157.0.8103.79: after
    /// the seed (studies TopicsDeprecation, AttributionReportingDeprecation, FencedFramesDeprecation)
    /// Chrome enumerates 26 fewer web names (document.browsingTopics, attributionSrc, window.fence,
    /// HTMLFencedFrameElement, ...); with this list off, r61 equals that Chrome name for name.
    /// Runtime base::Features, so no rebuild; a name a later Chromium has removed is ignored.
    public static readonly string[] ChromeSeedDisabledFeatures =
    {
        "BrowsingTopics", "ConversionMeasurement", "FencedFrames", "FencedFramesAPIChanges",
        "FencedFramesAutomaticBeaconCredentials", "FencedFramesCrossOriginAutomaticBeaconData",
        "FencedFramesCrossOriginEventReporting", "FencedFramesLocalUnpartitionedDataAccess",
        "FencedFramesReportEventHeaderChanges", "FencedFramesSrcPermissionsPolicy",
    };

    /// <c>--disable-features</c> for <see cref="ChromeSeedDisabledFeatures"/>, on every launch. A
    /// feature the caller turns on themselves (<c>--enable-features=BrowsingTopics</c>) is left out.
    public static List<string> ChromeSeedArgs(IEnumerable<string>? userArgs = null)
    {
        var wanted = new HashSet<string>(StringComparer.Ordinal);
        foreach (var a in userArgs ?? Array.Empty<string>())
        {
            if (!a.StartsWith("--enable-features=", StringComparison.Ordinal)) continue;
            foreach (var f in a.Substring("--enable-features=".Length).Split(','))
                wanted.Add(f.Split(':', '<')[0]);
        }
        var off = ChromeSeedDisabledFeatures.Where(f => !wanted.Contains(f)).ToList();
        return off.Count > 0 ? new List<string> { $"--disable-features={string.Join(",", off)}" } : new List<string>();
    }

    /// Web features Google's servers switch ON in Chrome after its first session, which a build that
    /// never fetches a seed keeps off. Measured 2026-12-10 on genuine Chrome 159.0.8154.59 on Windows: a
    /// brand-new profile has 71 navigator properties and no navigator.globalPrivacyControl; after the seed
    /// and a restart, 7 of 7 profiles had 72 and globalPrivacyControl === false. r73 with this switch
    /// equalled that Chrome name for name. Chrome 158 was split, and macOS / Linux Chrome are not
    /// measured yet, so it goes out only for an engine of 159+ with a Windows claim.
    public static readonly string[] ChromeSeedEnabledBlinkFeatures = { "GlobalPrivacyControl" };
    public const int ChromeSeedEnabledMinMajor = 159;
    public static readonly string[] ChromeSeedEnabledPlatforms = { "windows" };

    /// The Chromium major of the engine at <paramref name="exe"/>, or null when it cannot be told: a
    /// Windows build keeps <c>&lt;version&gt;.manifest</c> (or a <c>&lt;version&gt;</c> folder) next to
    /// chrome.exe; otherwise the SDK's cache folder names it (<c>pro-159.0.8154.59-r73</c>).
    public static int? EngineMajorFromExe(string? exe)
    {
        if (string.IsNullOrEmpty(exe)) return null;
        try
        {
            var dir = System.IO.Path.GetDirectoryName(exe);
            if (dir is not null && System.IO.Directory.Exists(dir))
                foreach (var full in System.IO.Directory.EnumerateFileSystemEntries(dir))
                {
                    var m = System.Text.RegularExpressions.Regex.Match(System.IO.Path.GetFileName(full), @"^(\d{2,3})\.\d+\.\d+\.\d+(?:\.manifest)?$");
                    if (m.Success) return int.Parse(m.Groups[1].Value, System.Globalization.CultureInfo.InvariantCulture);
                }
        }
        catch (Exception) { /* fall through to the path */ }
        var p = System.Text.RegularExpressions.Regex.Match(exe, @"(?:^|[\\/])pro-(\d{2,3})\.\d+\.\d+\.\d+");
        return p.Success ? int.Parse(p.Groups[1].Value, System.Globalization.CultureInfo.InvariantCulture) : null;
    }

    /// <c>--enable-blink-features</c> for <see cref="ChromeSeedEnabledBlinkFeatures"/>: only with a known
    /// engine of 159 or newer and a claimed platform measured for it. A feature the caller's own args name,
    /// in <c>--enable-blink-features</c> or <c>--disable-blink-features</c>, is left to them.
    public static List<string> ChromeSeedEnableArgs(int? engineMajor, string? platform, IEnumerable<string>? userArgs = null)
    {
        if (engineMajor is null || engineMajor < ChromeSeedEnabledMinMajor) return new List<string>();
        if (platform is null || !ChromeSeedEnabledPlatforms.Contains(platform.ToLowerInvariant())) return new List<string>();
        var named = new HashSet<string>(StringComparer.Ordinal);
        foreach (var a in userArgs ?? Array.Empty<string>())
        {
            var m = System.Text.RegularExpressions.Regex.Match(a, "^--(?:enable|disable)-blink-features=(.*)$");
            if (m.Success) foreach (var f in m.Groups[1].Value.Split(',')) named.Add(f.Trim());
        }
        var on = ChromeSeedEnabledBlinkFeatures.Where(f => !named.Contains(f)).ToList();
        return on.Count > 0 ? new List<string> { $"--enable-blink-features={string.Join(",", on)}" } : new List<string>();
    }

    public static List<string> PrivacySandboxArgs()
        => new() { $"--disable-features={string.Join(",", PrivacySandboxFeatures)}" };

    /// Playwright puts its own <c>--disable-features</c> list on every launch, BEFORE the caller's
    /// args, and Chromium keeps only the last <c>--disable-features</c> on the line — so the SDK
    /// re-emits that list itself, merged into its own single switch, minus
    /// <see cref="PageVisiblePlaywrightFeatures"/> (see <see cref="PlaywrightFeatureOverrideArgs"/>).
    /// The list differs between Playwright releases, so the driver the app ships
    /// (<c>.playwright/package</c>) is read at launch; this copy — Microsoft.Playwright 1.49, the
    /// version this package references — is only the fallback.
    public static readonly string[] PlaywrightDisabledFeatures =
    {
        "ImprovedCookieControls", "LazyFrameLoading", "GlobalMediaControls", "DestroyProfileOnBrowserClose",
        "MediaRouter", "DialMediaRouteProvider", "AcceptCHFrame", "AutoExpandDetailsElement",
        "CertificateTransparencyComponentUpdater", "AvoidUnnecessaryBeforeUnloadCheckSync", "Translate",
        "HttpsUpgrades", "PaintHolding", "ThirdPartyStoragePartitioning", "LensOverlay", "PlzDedicatedWorker",
    };

    /// Entries of Playwright's list that a web page or server can observe, kept ENABLED as in genuine
    /// Chrome (all default on). The rest stay off: they keep Playwright's automation stable
    /// or only touch browser UI and background services.
    /// ThirdPartyStoragePartitioning: every Chrome since 115 partitions third-party storage, whatever
    /// the user's cookie settings; with it off a cross-site iframe reads the storage its site wrote as
    /// a top-level page, or — with third-party cookies blocked, the engine default — gets a
    /// SecurityError from localStorage. Measured 2026-10-06 (r30, genuine Chrome 154.0.8037.98 on the
    /// same host): genuine gives the iframe an empty partition with cookies allowed AND blocked, and
    /// genuine launched with Playwright's defaults reproduces both clearcote results exactly.
    /// AcceptCHFrame: ACCEPT_CH client hints reach the server on the first request. HttpsUpgrades: an
    /// http:// navigation is tried over https first (a route handler for http:// can now see the
    /// https:// attempt; Args "--disable-features=HttpsUpgrades" turns it back off). LazyFrameLoading:
    /// loading="lazy" iframes load lazily — it no longer exists in Chromium 154, so re-enabling it
    /// is a no-op there, as are 1.49's PlzDedicatedWorker, AutoExpandDetailsElement and
    /// ImprovedCookieControls. AvoidCorsURLLoaderRestartOnRedirect (newer Playwright,
    /// microsoft/playwright#43242): with it off, a same-origin request inside a cross-site iframe goes
    /// out with credentials mode "include", so the server gets Sec-Fetch-Storage-Access: active, which
    /// genuine Chrome never sends there (measured 2026-10-28, genuine Chrome 156.0.8078.48 launched
    /// plainly vs by Playwright 1.64.1). Playwright disables it because Chromium 155 aborts a
    /// preflighted cross-origin redirect while route interception is on; Args
    /// "--disable-features=AvoidCorsURLLoaderRestartOnRedirect" turns it back off. OptimizationHints:
    /// with it off, the built-in AI APIs (LanguageModel, Summarizer, LanguageDetector) answer
    /// availability() "unavailable" at once, where genuine Chrome on desktop hardware answers
    /// "downloadable" (measured 2026-10-29, genuine Chrome 156.0.8078.73 plain vs launched by
    /// Playwright; a bisect of Playwright's switches pins it to this feature). MediaRouter: with it
    /// off, new PresentationRequest(["cast:"]).reconnect(id) rejects with "Error joining route: No
    /// matching route" where genuine Chrome says "Route not found", and fingerprint.com's agent reads
    /// that message: bot "bad" (chromium_automation). Measured 2026-11-01 (r56, genuine Chrome
    /// 156.0.8078.76): plain Chrome not detected; r56, or plain Chrome, with only this feature disabled
    /// detected every run; r56 with it enabled not detected. DialMediaRouteProvider (DIAL discovery on
    /// the local network) stays off.
    public static readonly IReadOnlySet<string> PageVisiblePlaywrightFeatures = new HashSet<string>(StringComparer.Ordinal)
        { "ThirdPartyStoragePartitioning", "AcceptCHFrame", "HttpsUpgrades", "LazyFrameLoading",
          "AvoidCorsURLLoaderRestartOnRedirect", "OptimizationHints", "MediaRouter" };

    private static readonly Regex PwAssign = new(@"\bdisabledFeatures\s*=", RegexOptions.Compiled);
    private static readonly Regex PwArray = new(@"^\s*(?:\([^)]*\)\s*=>\s*)?\[([\s\S]*?)\]", RegexOptions.Compiled);
    // A parse must contain one of these to be trusted; a reshaped source falls back to the copy.
    private static readonly string[] PwKnown = { "MediaRouter", "Translate", "ThirdPartyStoragePartitioning", "DestroyProfileOnBrowserClose" };
    private static readonly Regex PwLiteral = new(@"[""'`]--disable-features=([A-Za-z0-9_,]+)[""'`]", RegexOptions.Compiled);
    private static readonly Regex PwTernary = new(@"\w+\s*\?\s*[""'][^""']*[""']\s*:\s*[""'][^""']*[""']", RegexOptions.Compiled);
    private static readonly Regex PwComment = new(@"//[^\n]*", RegexOptions.Compiled);
    private static readonly Regex PwName = new(@"[""']([A-Za-z0-9_]+)[""']", RegexOptions.Compiled);

    /// The <c>--disable-features</c> list in a Playwright chromiumSwitches source (array form, bundled
    /// or not, or the older literal-string form); null when it is not there.
    internal static string[]? ParsePlaywrightDisabledFeatures(string? source)
    {
        if (string.IsNullOrEmpty(source)) return null;
        var names = Array.Empty<string>();
        var assign = PwAssign.Match(source);
        if (assign.Success)
        {
            // Strip comments BEFORE looking for the closing bracket: a "]" in a comment must not end it.
            var start = assign.Index + assign.Length;
            var tail = PwComment.Replace(source.Substring(start, Math.Min(6000, source.Length - start)), "");
            var arr = PwArray.Match(tail);
            if (arr.Success)
                names = PwName.Matches(PwTernary.Replace(arr.Groups[1].Value, "")).Select(m => m.Groups[1].Value).ToArray();
        }
        if (names.Length == 0)
        {
            var lit = PwLiteral.Match(source);
            if (lit.Success) names = lit.Groups[1].Value.Split(',', StringSplitOptions.RemoveEmptyEntries);
        }
        return names.Any(n => PwKnown.Contains(n)) ? names : null;
    }

    private static readonly Lazy<(string[]? Features, bool ScreenshotSurface)> InstalledPw = new(() =>
    {
        try
        {
            foreach (var root in new[] { AppContext.BaseDirectory, Path.GetDirectoryName(typeof(Microsoft.Playwright.IPlaywright).Assembly.Location) })
            {
                if (string.IsNullOrEmpty(root)) continue;
                var lib = Path.Combine(root, ".playwright", "package", "lib");
                foreach (var rel in new[] { Path.Combine("server", "chromium", "chromiumSwitches.js"), "coreBundle.js" })
                {
                    var path = Path.Combine(lib, rel);
                    if (!File.Exists(path)) continue;
                    var src = File.ReadAllText(path);
                    return (ParsePlaywrightDisabledFeatures(src), src.Contains("CDPScreenshotNewSurface", StringComparison.Ordinal));
                }
            }
        }
        catch { /* unreadable: the 1.49 copy is used */ }
        return (null, false);
    });

    /// The list the app's Playwright driver puts on a Chromium launch, or null when it cannot be read.
    internal static string[]? InstalledPlaywrightDisabledFeatures() => InstalledPw.Value.Features;

    /// Switches that replace Playwright's own <c>--disable-features</c> without
    /// <see cref="PageVisiblePlaywrightFeatures"/>. Only for launches Playwright starts (Launch /
    /// LaunchPersistentContext); Serve starts Chromium itself and never carries Playwright's list.
    /// Nothing is re-emitted for a switch the caller's IgnoreDefaultArgs drops (Playwright drops only
    /// exact matches, so any other value leaves its list in place and it still needs replacing). Also
    /// re-emits Playwright's <c>--enable-features=CDPScreenshotNewSurface</c> when its driver passes
    /// it (unless PLAYWRIGHT_LEGACY_SCREENSHOT is set), since the SDK's own --enable-features would
    /// otherwise replace that too.
    public static List<string> PlaywrightFeatureOverrideArgs(IReadOnlyList<string>? ignoreDefaultArgs = null,
        IReadOnlyList<string>? playwrightFeatures = null, bool? screenshotSurface = null)
    {
        var features = (playwrightFeatures ?? InstalledPlaywrightDisabledFeatures() ?? PlaywrightDisabledFeatures).ToArray();
        var ignored = ignoreDefaultArgs ?? Array.Empty<string>();
        var outList = new List<string>();
        if (!ignored.Contains($"--disable-features={string.Join(",", features)}"))
        {
            var keep = features.Where(f => !PageVisiblePlaywrightFeatures.Contains(f)).ToArray();
            if (keep.Length > 0) outList.Add($"--disable-features={string.Join(",", keep)}");
        }
        const string screenshotSwitch = "--enable-features=CDPScreenshotNewSurface";
        var surface = screenshotSurface ?? (InstalledPw.Value.ScreenshotSurface
            && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PLAYWRIGHT_LEGACY_SCREENSHOT")));
        if (surface && !ignored.Contains(screenshotSwitch)) outList.Add(screenshotSwitch);
        return outList;
    }

    /// Chromium keeps only the LAST --enable-features / --disable-features; collapse all occurrences
    /// into one of each (order-preserving for the rest, de-duped values).
    public static List<string> MergeFeatureFlags(IEnumerable<string> args)
    {
        var enabled = new List<string>();
        var disabled = new List<string>();
        // --enable-blink-features / --disable-blink-features have the same last-one-wins rule.
        var blinkOn = new List<string>();
        var blinkOff = new List<string>();
        var rest = new List<string>();
        static IEnumerable<string> Names(string s) => s.Split(',').Select(x => x.Trim()).Where(x => x.Length > 0);
        foreach (var a in args)
        {
            if (a.StartsWith("--enable-features=")) enabled.AddRange(Names(a["--enable-features=".Length..]));
            else if (a.StartsWith("--disable-features=")) disabled.AddRange(Names(a["--disable-features=".Length..]));
            else if (a.StartsWith("--enable-blink-features=")) blinkOn.AddRange(Names(a["--enable-blink-features=".Length..]));
            else if (a.StartsWith("--disable-blink-features=")) blinkOff.AddRange(Names(a["--disable-blink-features=".Length..]));
            else rest.Add(a);
        }
        if (enabled.Count > 0) rest.Add($"--enable-features={string.Join(",", enabled.Distinct())}");
        if (disabled.Count > 0) rest.Add($"--disable-features={string.Join(",", disabled.Distinct())}");
        if (blinkOn.Count > 0) rest.Add($"--enable-blink-features={string.Join(",", blinkOn.Distinct())}");
        if (blinkOff.Count > 0) rest.Add($"--disable-blink-features={string.Join(",", blinkOff.Distinct())}");
        return rest;
    }

    /// PRO r54+: the engine carries HTTP/3 through the SOCKS5 UDP relay; this switch is meant to turn that off, but
    /// measured 2026-12-09: on r72 and r73 (12-10, 6 of 6 runs) it changed nothing and pages still used HTTP/3 through the relay. --disable-quic does turn QUIC off. The SDK only looks for its name to tell an engine with the relay.
    public const string QuicRelaySwitch = "disable-socks5-udp-quic";

    /// Disable QUIC/HTTP-3 when a proxy is set (a SOCKS5/HTTP proxy carries only TCP; no UDP around it).
    /// PRO r54+: with socks5Udp and a socks5:// proxy, an engine that implements
    /// --disable-socks5-udp-quic keeps HTTP/3 on through the proxy's UDP relay (the proxy resolves the site).
    public static List<string> QuicArgs(ProxyOptions? proxy, bool socks5Udp = false, string? exe = null)
    {
        if (proxy is null || string.IsNullOrEmpty(proxy.Server)) return new();
        if (socks5Udp && proxy.Server.Trim().StartsWith("socks5", StringComparison.OrdinalIgnoreCase)
            && exe is not null && EngineSupportsSwitch(exe, QuicRelaySwitch))
            return new();
        return new() { "--disable-quic" };
    }

    private static readonly Regex Socks5Url = new(@"^(socks5h?://)([^/?#]*)(.*)$", RegexOptions.IgnoreCase | RegexOptions.Singleline);

    private static readonly Dictionary<int, string> Socks5Replies = new()
    {
        [1] = "general failure", [2] = "not allowed by the proxy's rules", [3] = "network unreachable", [4] = "host unreachable",
        [5] = "connection refused", [6] = "TTL expired", [7] = "command not supported", [8] = "address type not supported",
    };

    /// Asks a <c>socks5://</c> proxy for a UDP association (RFC 1928 section 7) and reads its answer: the reason when
    /// the proxy refuses the ASSOCIATE command, null otherwise. Only a clear refusal counts: no answer, a network
    /// error, or a login the proxy rejects (a launch problem of its own) all return null.
    public static async Task<string?> Socks5UdpRefusedAsync(ProxyOptions? proxy, int timeoutMs = 6000)
    {
        var m = Regex.Match((proxy?.Server ?? "").Trim(), @"^socks5h?://(?:([^@/?#]*)@)?([^/?#]+)", RegexOptions.IgnoreCase);
        if (!m.Success) return null;
        var hostport = m.Groups[2].Value;
        var v6 = Regex.Match(hostport, @"^\[([^\]]+)\](?::(\d+))?$");
        string host; int port;
        if (v6.Success) { host = v6.Groups[1].Value; port = v6.Groups[2].Success ? int.Parse(v6.Groups[2].Value) : 1080; }
        else
        {
            var colon = hostport.LastIndexOf(':');
            host = colon < 0 ? hostport : hostport.Substring(0, colon);
            port = colon < 0 ? 1080 : int.Parse(hostport.Substring(colon + 1));
        }
        var urlInfo = m.Groups[1].Success ? m.Groups[1].Value.Split(new[] { ':' }, 2) : Array.Empty<string>();
        var user = proxy?.Username ?? (urlInfo.Length > 0 ? Uri.UnescapeDataString(urlInfo[0]) : "");
        var pass = proxy?.Password ?? (urlInfo.Length > 1 ? Uri.UnescapeDataString(urlInfo[1]) : "");
        try
        {
            using var cts = new System.Threading.CancellationTokenSource(timeoutMs);
            using var tcp = new System.Net.Sockets.TcpClient();
            await tcp.ConnectAsync(host, port, cts.Token).ConfigureAwait(false);
            var s = tcp.GetStream();
            async Task<byte[]> Read(int n)
            {
                var b = new byte[n];
                for (var got = 0; got < n;)
                {
                    var r = await s.ReadAsync(b.AsMemory(got, n - got), cts.Token).ConfigureAwait(false);
                    if (r == 0) throw new System.IO.IOException("closed");
                    got += r;
                }
                return b;
            }
            var login = user.Length > 0 || pass.Length > 0;
            await s.WriteAsync(login ? new byte[] { 5, 2, 0, 2 } : new byte[] { 5, 1, 0 }, cts.Token).ConfigureAwait(false);
            var method = (await Read(2).ConfigureAwait(false))[1];
            if (method == 2)
            {
                var u = System.Text.Encoding.UTF8.GetBytes(user); var p = System.Text.Encoding.UTF8.GetBytes(pass);
                var auth = new List<byte> { 1, (byte)u.Length }; auth.AddRange(u); auth.Add((byte)p.Length); auth.AddRange(p);
                await s.WriteAsync(auth.ToArray(), cts.Token).ConfigureAwait(false);
                if ((await Read(2).ConfigureAwait(false))[1] != 0) return null;
            }
            else if (method != 0) return null;
            await s.WriteAsync(new byte[] { 5, 3, 0, 1, 0, 0, 0, 0, 0, 0 }, cts.Token).ConfigureAwait(false);
            var rep = (await Read(2).ConfigureAwait(false))[1];
            return rep == 0 ? null : $"reply {rep}, {(Socks5Replies.TryGetValue(rep, out var why) ? why : "unknown")}";
        }
        catch (Exception)
        {
            return null;
        }
    }

    /// With <c>Socks5Udp</c> and a <c>socks5://</c> proxy, whether this launch keeps the UDP relay. The proxy is
    /// asked for a UDP association before the browser starts; a proxy that refuses it (common among cheap
    /// residential pools) gets no relay, with a warning, so the browser runs as without <c>Socks5Udp</c> (WebRTC's
    /// public address filled in, HTTP/3 off) instead of with a relay that closes every UDP socket at once. Asking
    /// first also pins a sticky session to its UDP-capable exit before geoip looks the exit up: residential vendors
    /// move the session at its first association (CR-LYJSFW).
    public static async Task<bool> UdpRelayOrFallbackAsync(ProxyOptions? proxy, bool socks5Udp, bool quiet = false,
        Func<ProxyOptions?, Task<string?>>? probe = null)
    {
        if (!socks5Udp || !Regex.IsMatch((proxy?.Server ?? "").Trim(), @"^socks5h?://", RegexOptions.IgnoreCase)) return socks5Udp;
        var refused = await (probe ?? (px => Socks5UdpRefusedAsync(px)))(proxy).ConfigureAwait(false);
        if (refused is null) return true;
        if (!quiet && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("CLEARCOTE_NO_WARN")))
            Console.Error.WriteLine($"clearcote: warning: socks5Udp: the proxy refused a UDP association ({refused}), so UDP is " +
                                    "not relayed on this launch: WebRTC and HTTP/3 behave as without Socks5Udp. Use a proxy plan that carries UDP.");
        return false;
    }

    /// With socks5Udp and a socks5:// proxy given by host name, the same proxy with that name looked up to an
    /// IPv4 address. The engine relays UDP (WebRTC, and HTTP/3 on PRO r54+) only through a proxy given as an
    /// IP address: it opens the UDP association without a host lookup of its own, so a provider gateway given
    /// by name was never relayed. Looked up once here, every connection of this browser (TCP and UDP) goes to
    /// the same address. Anything else is returned unchanged, and so is a name that does not resolve (with a
    /// warning: UDP is then not relayed, as before).
    public static ProxyOptions? RelayProxyByIp(ProxyOptions? proxy, bool socks5Udp, bool quiet = false, Func<string, string>? lookup = null)
    {
        if (!socks5Udp || proxy?.Server is null) return proxy;
        var m = Socks5Url.Match(proxy.Server.Trim());
        if (!m.Success) return proxy;
        var authority = m.Groups[2].Value;
        var at = authority.LastIndexOf('@');
        var userinfo = authority.Substring(0, at + 1);
        var hostport = authority.Substring(at + 1);
        if (hostport.StartsWith("[", StringComparison.Ordinal)) return proxy;  // an IPv6 literal
        var colon = hostport.IndexOf(':');
        var host = colon < 0 ? hostport : hostport.Substring(0, colon);
        if (host.Length == 0 || System.Net.IPAddress.TryParse(host, out _)) return proxy;
        string ip;
        try
        {
            ip = (lookup ?? LookupIpv4)(host);
        }
        catch (Exception e)
        {
            if (!quiet && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("CLEARCOTE_NO_WARN")))
                Console.Error.WriteLine($"clearcote: warning: socks5Udp: could not look up the proxy host {host} ({e.Message}); " +
                                        "UDP is relayed only through a proxy given as an IP address, so it is not relayed on this launch.");
            return proxy;
        }
        return new ProxyOptions
        {
            Server = m.Groups[1].Value + userinfo + ip + hostport.Substring(host.Length) + m.Groups[3].Value,
            Username = proxy.Username, Password = proxy.Password, Bypass = proxy.Bypass,
        };
    }

    private static string LookupIpv4(string host) =>
        System.Linq.Enumerable.First(System.Net.Dns.GetHostAddresses(host),
            a => a.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork).ToString();

    /// Carry WebRTC's UDP through the SOCKS5 proxy with UDP ASSOCIATE (RFC 1928 section 7) instead
    /// of letting it egress on the host's own path.
    ///
    /// <para>This is the transport <see cref="WebrtcDefaultDenyArgs"/> asks for. That default sets
    /// disable_non_proxied_udp, which on stock Chromium means "no UDP at all" because stock
    /// Chromium cannot proxy a datagram — so peer connections that genuinely need UDP simply fail.
    /// With this option the engine opens a UDP association through the proxy and relays every
    /// datagram over it, so UDP works AND still leaves from the proxy's address. The two compose:
    /// measured against the proxy's own log, the association is established with the deny policy in
    /// force, so enabling this does not require weakening the policy.</para>
    ///
    /// <para>Emitted only for a socks5:// proxy. UDP ASSOCIATE is a SOCKS5 command — SOCKS4 has no
    /// equivalent and an HTTP proxy carries only TCP — so with any other scheme the switch would be
    /// accepted and silently do nothing, which is worse than not sending it.</para>
    ///
    /// <para>Needs a PRO engine 151 r17+; older binaries ignore the switch.</para>
    public static List<string> Socks5UdpArgs(bool socks5Udp, ProxyOptions? proxy)
    {
        if (!socks5Udp) return new();
        var server = proxy?.Server?.Trim() ?? string.Empty;
        return server.StartsWith("socks5", StringComparison.OrdinalIgnoreCase)
            ? new() { "--socks5-udp" }
            : new();
    }

    /// Default WebRTC to deny non-proxied UDP, so no UDP can egress around the proxy.
    ///
    /// This used to be skipped whenever a webrtcIp was set, on the theory that the engine's srflx
    /// fabrication already covered WebRTC. It does not — fabrication rewrites what the browser
    /// reports (beating a page that reads the candidate), while this policy stops UDP leaving the
    /// machine (beating a server that watches where packets arrive from). A page using
    /// iceTransportPolicy: "relay" forces TURN, TURN prefers UDP, and an HTTP/SOCKS proxy carries
    /// only TCP — so the UDP left on the host's own path and the TURN server read the real public
    /// address off the packet. Only an explicit caller policy suppresses this now.
    ///
    /// Trade-off, not a free win: peer connections that genuinely need UDP will not establish.
    /// Callers who need working WebRTC through a proxy want a transport that carries UDP (SOCKS5
    /// with UDP ASSOCIATE, or a full tunnel) and can set their own policy to opt out.
    /// webrtcIp is accepted and ignored, for call-site compatibility.
    /// <summary>Switches to expose <c>navigator.bluetooth</c>, matching the platform the page is
    /// TOLD it is (empty off Linux, and empty under a Linux claim).</summary>
    /// <remarks>
    /// Web Bluetooth is compiled into the engine but its *default* follows the build platform:
    /// Chromium's runtime_enabled_features.json5 gives WebBluetooth status "stable" on Win/Mac/Android/
    /// ChromeOS and lets Linux fall through to "default": "experimental", and content_features.cc
    /// declares kWebBluetooth FEATURE_DISABLED_BY_DEFAULT. So the same persona is a tell in opposite
    /// directions depending on which build is running: a Linux build serving a Windows persona
    /// reports navigator.usb, navigator.serial and navigator.hid but NOT navigator.bluetooth - a
    /// combination no real Windows Chrome produces - while a Windows build serving a Linux claim
    /// reports navigator.bluetooth, which genuine Chrome on Linux does not have.
    ///
    /// Hence the switch is derived from the CLAIM alone and the host is never consulted: whichever
    /// way the build's default falls, one of the two switches lands the page on the right answer,
    /// and the one that agrees with the default is a no-op. Reading the host OS here was the
    /// original bug, and reading it to decide whether to bother was the half-fix: skipping the
    /// disable off Linux left a Windows host serving a Linux persona exposing the API (measured on
    /// the r30 Windows build).
    ///
    /// Verified against Chromium 150's bluetooth.idl: getDevices() is gated on WebBluetoothGetDevices
    /// and requestLEScan()/onadvertisementreceived on WebBluetoothScanning, both "experimental", so
    /// real stable Chrome exposes exactly {constructor, getAvailability, requestDevice} - which is what
    /// the enable switch produces. getAvailability() resolves false and requestDevice() rejects
    /// NotFoundError on a machine with no adapter, matching a real desktop without Bluetooth hardware.
    /// </remarks>
    /// <summary>Platforms whose stable Chrome ships Web Bluetooth.</summary>
    public static readonly string[] WebBluetoothPlatforms =
        { "windows", "macos", "mac", "android", "chromeos" };

    public static List<string> WebBluetoothArgs(string? claimedPlatform = null)
    {
        // Gate on the CLAIMED platform, never the host.
        var claimed = (claimedPlatform ?? Fingerprint.HostPlatform).Trim().ToLowerInvariant();
        if (System.Array.IndexOf(WebBluetoothPlatforms, claimed) >= 0)
            return new List<string> { "--enable-features=WebBluetooth" };
        // A Linux claim has no navigator.bluetooth on genuine Chrome, whatever this build defaults to.
        return new List<string> { "--disable-features=WebBluetooth" };
    }

    /// <summary>Chromium's feature name for FedCM, the browser's own "Sign in with ..." prompt.</summary>
    public const string FedCmFeature = "FedCm";

    /// <summary>FedCM back on, as in stock Chrome.</summary>
    /// <remarks>
    /// The de-Googled base the engine is built on switches the <c>FedCm</c> feature off. A page's
    /// passive <c>navigator.credentials.get({identity})</c> then fetches nothing from the identity
    /// provider and the console says "FedCM was disabled in flags." Page JavaScript cannot tell (the
    /// same rejection as a dismissed prompt), but the provider's server can: stock Chrome fetches
    /// /.well-known/web-identity, the config, the accounts and the client metadata, and the engine
    /// fetched none of them, on every profile and every site. Measured 2026-11-28 on r68 against
    /// Chrome 158 with a local identity provider: with this switch the engine matched stock in
    /// 9 steps x 3 runs. <c>FedCm</c> is Chromium's own feature name, so nothing is gated on the engine.
    /// Nothing when the caller's own args switch the feature off (<c>--disable-features=FedCm</c>):
    /// the caller's switch wins. Measured on r68, that switch makes the call reject at once with
    /// NotSupportedError ("FedCM is not supported."), which no stock Chrome does, so it is not a way
    /// to look like a Chrome whose user blocked "Third-party sign-in".
    /// </remarks>
    public static List<string> FedCmArgs(IEnumerable<string>? userArgs = null)
    {
        const string prefix = "--disable-features=";
        foreach (var a in userArgs ?? System.Array.Empty<string>())
        {
            if (a is null || !a.StartsWith(prefix, System.StringComparison.Ordinal)) continue;
            foreach (var f in a[prefix.Length..].Split(','))
                if (f.Trim() == FedCmFeature) return new List<string>();
        }
        return new List<string> { "--enable-features=" + FedCmFeature };
    }

    public static List<string> WebrtcDefaultDenyArgs(IEnumerable<string> args, string? webrtcIp = null)
    {
        if (args.Any(a => a.StartsWith("--webrtc-ip-handling-policy")
                          || a.StartsWith("--force-webrtc-ip-handling-policy")))
            return new();
        return new() { "--webrtc-ip-handling-policy=disable_non_proxied_udp" };
    }

    /// --load-extension + --disable-extensions-except (both needed), only when paths are given.
    public static List<string> ExtensionArgs(IReadOnlyList<string>? paths)
    {
        if (paths is null || paths.Count == 0) return new();
        var joined = string.Join(",", paths);
        return new() { $"--load-extension={joined}", $"--disable-extensions-except={joined}" };
    }

    /// The credentials a proxy descriptor carries, and its server with any userinfo removed.
    /// socks5://user:pass@host:1080 is the shape most proxy providers hand out, so credentials
    /// written into the URL count exactly like <see cref="ProxyOptions.Username"/> /
    /// <see cref="ProxyOptions.Password"/> (which win when both are given, as in
    /// <see cref="ProxySpec.From(ProxyOptions?)"/>). Userinfo is percent-decoded, like a browser
    /// reads it, and split at the LAST '@' of the authority, like a URL parser, so an unescaped '@'
    /// in a password survives.
    public static (string Server, string Username, string Password) ProxyCredentials(ProxyOptions proxy)
    {
        var raw = proxy.Server?.Trim() ?? string.Empty;
        string server = raw, urlUser = string.Empty, urlPass = string.Empty;
        var m = Regex.Match(raw, "^([a-zA-Z][a-zA-Z0-9+.-]*://)([^/?#]*)(.*)$", RegexOptions.Singleline);
        var at = m.Success ? m.Groups[2].Value.LastIndexOf('@') : -1;
        if (at >= 0)
        {
            var info = m.Groups[2].Value[..at];
            var colon = info.IndexOf(':');
            urlUser = Uri.UnescapeDataString(colon < 0 ? info : info[..colon]);
            urlPass = colon < 0 ? string.Empty : Uri.UnescapeDataString(info[(colon + 1)..]);
            server = m.Groups[1].Value + m.Groups[2].Value[(at + 1)..] + m.Groups[3].Value;
        }
        return (server,
            string.IsNullOrEmpty(proxy.Username) ? urlUser : proxy.Username,
            string.IsNullOrEmpty(proxy.Password) ? urlPass : proxy.Password);
    }

    /// Playwright rejects credentials in its SOCKS proxy descriptor, so a
    /// socks5://user:pass@host:port proxy is routed through --proxy-server instead and the
    /// credentials handed to the engine via --socks5-credentials. Clearcote implements RFC 1929
    /// username/password authentication, which stock Chromium does not, so no local relay is
    /// needed. Credentials count wherever they were written (see <see cref="ProxyCredentials"/>):
    /// reading only the fields used to hand a URL-credentialed SOCKS5 proxy to Playwright, which
    /// rebuilds the server as scheme://host:port, and the browser offered the proxy no
    /// authentication at all. Everything else passes through, minus any userinfo in the server.
    /// <para>An http:// / https:// proxy WITH credentials takes the same route via <c>--proxy-auth</c>
    /// when <paramref name="engineSupportsProxyAuth"/> (the engine answers the proxy's 407 itself, r19+;
    /// see <see cref="EngineSupportsSwitch"/>). Credentials given to Playwright make its driver enable
    /// Fetch interception and Network.setCacheDisabled for the whole context, a transport tell unrelated
    /// to the persona. An older engine keeps Playwright's handling: routing blindly would hand the
    /// credentials to a switch it ignores, and every request would get a 407.</para>
    /// Returns the extra args + the (possibly nulled) proxy to hand to Playwright.
    public static (List<string> Args, ProxyOptions? Proxy) ResolveProxy(ProxyOptions? proxy, bool engineSupportsProxyAuth = false)
    {
        if (proxy is null) return (new(), null);
        var (server, user, pass) = ProxyCredentials(proxy);
        var isSocks = server.StartsWith("socks", StringComparison.OrdinalIgnoreCase);
        // http(s) credentials go to the engine only when it implements --proxy-auth (r19+).
        var isHttp = engineSupportsProxyAuth && Regex.IsMatch(server, "^https?://", RegexOptions.IgnoreCase);
        var hasCreds = user.Length > 0 || pass.Length > 0;
        if (server.Length > 0 && hasCreds && (isSocks || isHttp))
        {
            // `server` has no userinfo; the engine takes it via its own switch. Userinfo left in
            // --proxy-server is rejected by Chromium's proxy parser and the entry dropped: every
            // request then fails with ERR_NO_SUPPORTED_PROXIES (measured on r27).
            var args = new List<string> { $"--proxy-server={server}", $"{(isSocks ? "--socks5-credentials=" : "--proxy-auth=")}{user}:{pass}" };
            if (!string.IsNullOrWhiteSpace(proxy.Bypass)) args.Add($"--proxy-bypass-list={proxy.Bypass.Trim()}");
            return (args, null);
        }
        // Left to Playwright. It drops userinfo from the server, so credentials written there are
        // handed over as the fields it reads (an http proxy on an engine without --proxy-auth).
        if (server != (proxy.Server?.Trim() ?? string.Empty))
            return (new(), new ProxyOptions
            {
                Server = server,
                Username = user.Length > 0 ? user : null,
                Password = pass.Length > 0 ? pass : null,
                Bypass = proxy.Bypass,
            });
        return (new(), proxy);
    }

    /// Keep the profile's cookie encryption key with the profile instead of the OS keystore, so the
    /// whole user data directory can be copied to another machine. `encryptionKey` derives the key
    /// from a caller-supplied secret and writes nothing to disk; `portableProfile` generates one and
    /// stores it in the profile.
    public static List<string> PortableArgs(bool portableProfile = false, string? encryptionKey = null)
    {
        if (!string.IsNullOrEmpty(encryptionKey)) return new() { $"--profile-encryption-key={encryptionKey}" };
        return portableProfile ? new() { "--portable-profile" } : new();
    }

    // ── GPU launch defaults ──────────────────────────────────────────────────

    /// Playwright launch defaults the SDK removes.
    ///
    /// <para><c>--enable-automation</c> keeps the engine's AutomationControlled feature off.
    /// <c>--enable-unsafe-swiftshader</c> is added by Playwright (1.49+) to every Chromium launch; it lets
    /// WebGL fall back to SwiftShader software rendering, which real Chrome no longer does for WebGL.
    /// Stripping it on its own is NOT safe: on a GPU-less Linux host a HEADED launch then has no WebGL
    /// at all, so it is only removed together with <see cref="GpuBlocklistArgs"/>.
    /// <c>--hide-scrollbars</c> is added by Playwright to every HEADLESS launch; with it the page measures
    /// 0 px scrollbars, while genuine Chrome shows 15 px on Windows -- headed OR plain <c>--headless=new</c>
    /// (measured on Chrome 154). Stripping it only restores Chrome's own default; it is a no-op headed.
    /// <c>--disable-popup-blocking</c> is added by Playwright to every launch; with it a page script's
    /// <c>window.open</c> without a user gesture opens a popup, while genuine Chrome blocks it (measured
    /// 2026-10-28: real Chrome 155/156 without the switch blocked, r53 with it opened). Stripping it restores
    /// Chrome's blocker; popups opened by a click or from EvaluateAsync (a user gesture) still open.
    /// <c>--disable-ipc-flooding-protection</c> is added by Playwright to every launch; with it all 300 of 300
    /// rapid <c>history.replaceState()</c> calls take effect, where genuine Chrome ignores those past 200 within
    /// 10 s, which a page can count (measured 2026-11-02: r56 through the SDK 300/300 every run; r56 without the
    /// switch 200, as plain Chrome; plain Chrome with the switch 300). Note for automation: a script that changes
    /// the URL more than 200 times in 10 s now sees the extra calls ignored, as in Chrome;
    /// Args "--disable-ipc-flooding-protection" turns the protection back off.
    /// <c>--use-angle</c> (bare, no value) is added by Playwright 1.51 and older to every HEADLESS launch on
    /// macOS (a workaround for Chromium bug 1407025); the engine reads it as an empty ANGLE backend and starts
    /// the GPU process with --use-gl=disabled, so the page gets NO WebGL (measured 2026-12-10 on an M2 Pro:
    /// r67 and r73 macOS, playwright-core 1.49.1, getContext('webgl') null; stripped, ANGLE Metal as the
    /// persona claims; the Python driver 1.65 and playwright-core 1.52+ never add it). Only the bare form is
    /// listed, so a <c>--use-angle=&lt;backend&gt;</c> from the SDK or the caller is untouched, and it is a no-op
    /// elsewhere.
    /// A caller's own IgnoreDefaultArgs always wins.</para>
    public static readonly IReadOnlyList<string> DefaultIgnoredArgs = new[] { "--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle" };

    /// <c>--ignore-gpu-blocklist</c> for headed launches and for every launch on Windows.
    ///
    /// <para>Headed on a host without a usable GPU (a VPS under Xvfb), Chromium's blocklist disables
    /// WebGL once the SwiftShader fallback flag is gone; this lets WebGL run anyway. On Windows the
    /// blocklist also refuses WebGPU on the Microsoft Basic Render Driver of GPU-less VMs. Headless
    /// Linux already renders WebGL through SwiftShader, so nothing is added there. Never duplicated
    /// when the caller already passes it.</para>
    /// The switch <see cref="MacosKeychainArgs"/> adds.
    public const string MockKeychainSwitch = "--use-mock-keychain";

    /// <c>--use-mock-keychain</c> on macOS: the native build is unsigned, so Chromium asks for the
    /// "Chromium Safe Storage" keychain item on every launch. Denying is harmless, but the prompt blocks an
    /// unattended run. Nothing elsewhere, and nothing when the caller already passes it.
    public static List<string> MacosKeychainArgs(string? osTag = null, IEnumerable<string>? userArgs = null)
    {
        if ((osTag ?? Native.OsTag) != "macos" || (userArgs ?? Array.Empty<string>()).Contains(MockKeychainSwitch)) return new();
        return new() { MockKeychainSwitch };
    }

    public static List<string> GpuBlocklistArgs(bool headed, string? osTag = null, IEnumerable<string>? userArgs = null)
    {
        var isWindows = (osTag ?? Native.OsTag) == "windows";
        if (!headed && !isWindows) return new();
        if (userArgs?.Contains("--ignore-gpu-blocklist") == true) return new();
        return new() { "--ignore-gpu-blocklist" };
    }

    /// Whether <c>DISPLAY</c> names an X server this process can reach. ANGLE's OpenGL backend opens
    /// an X display even for a headless browser: measured on a GPU-less Linux host,
    /// <c>--use-angle=gl</c> without one leaves WebGL disabled ("Could not open the default X
    /// display"); with one (an Xvfb) it renders through Mesa. A local <c>:N</c> display is checked
    /// for its socket; a <c>host:N</c> display is trusted.
    public static bool XDisplayAvailable(string? display = null)
    {
        var disp = (display ?? System.Environment.GetEnvironmentVariable("DISPLAY") ?? "").Trim();
        if (disp.Length == 0) return false;
        if (disp.StartsWith(':'))
        {
            var num = disp[1..].Split('.')[0];
            return num.Length > 0 && num.All(char.IsAsciiDigit) && System.IO.File.Exists("/tmp/.X11-unix/X" + num);
        }
        return true;
    }

    /// Library directories searched for Mesa's EGL (Debian/Ubuntu multiarch, Fedora/RHEL lib64, Arch).
    public static readonly IReadOnlyList<string> EglLibDirs = new[]
    {
        "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
        "/usr/lib64", "/lib64", "/usr/lib", "/lib",
    };

    /// Whether Mesa can render WebGL over EGL with no X display (<c>--use-angle=gl-egl</c>). Measured
    /// on a GPU-less Linux host: with no display, <c>gl-egl</c> renders through
    /// Mesa's llvmpipe with the same limits as the X display path (16384 textures, 1024 vertex uniform
    /// vectors), and genuine Chrome on that path reports the same. It needs the system
    /// <c>libEGL.so.1</c>, Mesa's EGL vendor library and a software rasterizer driver. Without libEGL
    /// the browser has no WebGL at all, not even the SwiftShader fallback, so this answers true only
    /// when all three are present.
    public static bool MesaEglAvailable(IEnumerable<string>? libDirs = null)
    {
        var dirs = (libDirs ?? EglLibDirs).ToList();
        bool Has(string name) => dirs.Any(d => System.IO.File.Exists(System.IO.Path.Combine(d, name)));
        if (!Has("libEGL.so.1") || !Has("libEGL_mesa.so.0")) return false;
        if (Has("dri/swrast_dri.so") || Has("dri/kms_swrast_dri.so")) return true;
        // Mesa 24.2+ keeps its drivers in libgallium-<version>.so
        return dirs.Any(d =>
        {
            try { return System.IO.Directory.Exists(d) && System.IO.Directory.EnumerateFiles(d, "libgallium-*.so").Any(); }
            catch (System.Exception) { return false; }
        });
    }

    /// Whether the system <c>libEGL.so.1</c> is here, of any vendor (Mesa, NVIDIA), also through LD_LIBRARY_PATH.
    public static bool EglLibraryAvailable(IEnumerable<string>? libDirs = null, string? ldLibraryPath = null)
    {
        var own = (ldLibraryPath ?? System.Environment.GetEnvironmentVariable("LD_LIBRARY_PATH") ?? "")
            .Split(':', StringSplitOptions.RemoveEmptyEntries);
        return own.Concat(libDirs ?? EglLibDirs).Any(d => System.IO.File.Exists(System.IO.Path.Combine(d, "libEGL.so.1")));
    }

    /// The warning <see cref="GpuBackendArgs"/> gives when a Linux persona has to render WebGL on SwiftShader.
    public const string WebglFallbackWarning =
        "this machine has no EGL library (libEGL.so.1) and no X display, so a Linux persona cannot render WebGL " +
        "through Mesa and pages would get no WebGL at all. WebGL runs on SwiftShader instead, whose limits differ from " +
        "a real Linux Chrome's. Install Mesa's EGL for a closer match (Debian/Ubuntu: apt-get install -y libegl1), or " +
        "run under Xvfb.";

    /// The ANGLE backend whose WebGL surface matches the platform the page is TOLD it is, on a Linux
    /// host (mirrors Python's gpu_backend_args; measured 2026-10-06 and 2026-10-08 on a GPU-less Linux
    /// host against real captures). A Windows claim names Direct3D11: ANGLE's OpenGL backend (Mesa)
    /// clamps MAX_VERTEX_UNIFORM_VECTORS to 1024, which no real Direct3D11 Intel machine reports (they
    /// report 4096), so it gets <c>--use-angle=swiftshader-webgl</c> (4096; the HLSL shader dialect
    /// makes its translations match). A Linux claim names Mesa: real Linux Chrome shows the
    /// <c>OpenGL ES 3.2</c> form of the renderer string four to one over desktop <c>OpenGL 4.x</c>
    /// (63 vs 16 decontaminated captures, SC 180), and Mesa over EGL (<c>--use-angle=gl-egl</c>)
    /// reproduces that form, its extension set (an exact match for 60 of 63 captures) and its limits,
    /// with or without an X display, headed or headless (measured under Xvfb). So a Linux claim gets
    /// <c>gl-egl</c> whenever the host has Mesa's EGL (<see cref="MesaEglAvailable"/>), in BOTH modes,
    /// so headless and headed show one WebGL surface. Without EGL but with an X display,
    /// <c>--use-angle=gl</c> (desktop GL, the rarer real form).
    /// With no display and no <c>libEGL.so.1</c> at all a Linux claim had NO WebGL context (measured 2026-12-30,
    /// headless on Debian 12: Playwright's install-deps does not add libegl1), so it gets
    /// <c>--use-angle=swiftshader-webgl</c>, which renders there, and a warning once per process that names the
    /// package. A libEGL without Mesa's vendor library (an NVIDIA driver) is left to the engine, so a real GPU
    /// is never swapped for software.
    /// Mesa needs <c>--ignore-gpu-blocklist</c> on a GPU-less host or Chromium disables WebGL outright:
    /// headed launches already carry it (<see cref="GpuBlocklistArgs"/>), headless ones get it here.
    /// That holds for a caller's OWN <c>--use-angle=</c> / <c>--use-gl=</c> too: measured, a headless
    /// launch with the caller's <c>gl-egl</c> or <c>gl</c> and no blocklist override had NO WebGL
    /// context at all, a louder tell than any backend. Their backend choice is kept; only the override
    /// is added. A null claim (pass-through) or a host other than Linux adds nothing.
    /// <paramref name="mesaEgl"/> and <paramref name="eglLibrary"/> null probe this host; tests pass true/false.
    public static List<string> GpuBackendArgs(string? claimedPlatform, bool headed, string? osTag = null,
                                              IEnumerable<string>? userArgs = null, string? display = null,
                                              bool? mesaEgl = null, bool? eglLibrary = null, bool quiet = false)
    {
        if (claimedPlatform is null || (osTag ?? Native.OsTag) != "linux") return new();
        var user = userArgs?.ToList() ?? new List<string>();
        var blocklist = headed || user.Contains("--ignore-gpu-blocklist")
            ? new List<string>()
            : new List<string> { "--ignore-gpu-blocklist" };
        if (user.Any(a => a.StartsWith("--use-angle=", StringComparison.Ordinal) || a.StartsWith("--use-gl=", StringComparison.Ordinal)))
            return blocklist;   // the caller chose the backend; Mesa still needs the blocklist override
        var claim = claimedPlatform.Trim().ToLowerInvariant();
        if (claim == "windows") return new() { "--use-angle=swiftshader-webgl" };
        if (claim == "linux")
        {
            string backend;
            if (mesaEgl ?? MesaEglAvailable()) backend = "--use-angle=gl-egl";
            else if (XDisplayAvailable(display)) backend = "--use-angle=gl";
            else if (eglLibrary ?? EglLibraryAvailable()) return new();   // another vendor's EGL: the engine picks its own backend
            else
            {
                LaunchWarnings.EmitOnce(new[] { new LaunchWarnings.Warning(LaunchWarnings.WebglNoEgl, WebglFallbackWarning) }, quiet);
                return new() { "--use-angle=swiftshader-webgl" };
            }
            return new List<string> { backend }.Concat(blocklist).ToList();
        }
        return new();
    }

    // ── engine capability probe ─────────────────────────────────────────────

    private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, bool> SwitchCache = new();

    /// Whether the engine binary implements a command-line switch, by searching it for the
    /// NUL-delimited literal <c>"\0name\0"</c> (a switch constant in the string table). The delimiters
    /// keep it from matching a longer literal. On Windows the switches live in chrome.dll next to the
    /// launcher, on macOS in the bundle's framework (<see cref="MacosFrameworkBinary"/>); elsewhere in the
    /// executable. Cached per (path, size, mtime). Any failure answers false.
    ///
    /// WHERE A NAME WAS FOUND IS REMEMBERED (<see cref="SwitchPositions"/>), as in the Node and Python SDKs. A
    /// launch asks for about seven names, and each search used to read the binary from its start: the names sit
    /// together near the end of a 290 MB chrome.dll. Now a name found before is checked where it was found (its
    /// bytes are read again, so the answer never comes from the file of positions alone), and a new name is
    /// searched from just before the names already found, then in the rest of the file. A name the binary lacks
    /// still costs one full read, as before.
    /// For a macOS bundle executable (<c>X.app/Contents/MacOS/X</c>), the framework binary that holds the
    /// engine (<c>X.app/Contents/Frameworks/X Framework.framework/Versions/Current/X Framework</c>); null for
    /// anything else. The executable itself is a small launcher with no switch strings.
    public static string? MacosFrameworkBinary(string exe)
    {
        var macosDir = Path.GetDirectoryName(exe);
        var contents = macosDir is null ? null : Path.GetDirectoryName(macosDir);
        if (macosDir is null || contents is null || Path.GetFileName(macosDir) != "MacOS" || Path.GetFileName(contents) != "Contents")
            return null;
        var frameworks = Path.Combine(contents, "Frameworks");
        string[] names;
        try
        {
            names = Directory.GetDirectories(frameworks).Select(Path.GetFileName).OfType<string>()
                .Where(n => n.EndsWith(" Framework.framework", StringComparison.Ordinal))
                .OrderBy(n => n, StringComparer.Ordinal).ToArray();
        }
        catch { return null; }
        foreach (var fw in names)
        {
            var stem = fw[..^".framework".Length];
            foreach (var rel in new[] { Path.Combine("Versions", "Current", stem), stem })
            {
                var file = Path.Combine(frameworks, fw, rel);
                if (File.Exists(file)) return file;
            }
        }
        return null;
    }

    public static bool EngineSupportsSwitch(string? exe, string name)
    {
        try
        {
            if (string.IsNullOrEmpty(exe)) return false;
            var file = exe;
            if (Native.IsWindows)
            {
                var dll = Path.Combine(Path.GetDirectoryName(exe) ?? "", "chrome.dll");
                if (File.Exists(dll)) file = dll;
            }
            file = MacosFrameworkBinary(file) ?? file;
            var fi = new FileInfo(file);
            if (!fi.Exists) return false;
            var size = fi.Length;
            var key = $"{fi.FullName}|{name}|{size}|{fi.LastWriteTimeUtc.Ticks}";
            if (SwitchCache.TryGetValue(key, out var cached)) return cached;
            var needle = System.Text.Encoding.Latin1.GetBytes($"\0{name}\0");
            // Positions are kept for real engine binaries only: a small file is read whole in no time.
            var known = size >= SwitchPositions.MinSize ? KnownPositionsFor(fi.FullName, size, fi.LastWriteTimeUtc) : null;
            long at;
            using (var fh = File.OpenHandle(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                long before = -1, start = 0;
                if (known is not null)
                {
                    lock (known)
                    {
                        if (!known.At.TryGetValue(name, out before)) before = -1;
                        start = SearchStart(known.At, size);
                    }
                }
                if (before >= 0 && NeedleAt(fh, needle, before, size))
                {
                    at = before;
                }
                else
                {
                    at = FindInFile(fh, needle, start, size);
                    if (at < 0 && start > 0) at = FindInFile(fh, needle, 0, Math.Min(size, start + needle.Length - 1));
                }
            }
            if (known is not null && at >= 0)
            {
                bool changed;
                lock (known)
                {
                    changed = !known.At.TryGetValue(name, out var had) || had != at;
                    if (changed) known.At[name] = at;
                }
                if (changed) SavePositions(known);
            }
            SwitchCache[key] = at >= 0;
            return at >= 0;
        }
        catch { return false; }
    }

    private const int ProbeChunk = 8 * 1024 * 1024;

    /// Where the probe keeps the offsets of the names it found, per binary (path, size, mtime in seconds; the
    /// Node and Python SDKs read and write the same file). Offsets of switch names only, nothing secret: no
    /// answer is taken from it without reading the binary at that offset, and a missing, stale or damaged file
    /// only makes a probe search again. <c>MinSize</c>: binaries below it are not remembered (tests use small
    /// stand-ins, and searching them costs nothing). <c>LookBack</c>: how far before the first known name a
    /// search for a new one starts. Tests change these; nothing else does.
    internal static class SwitchPositions
    {
        internal static Func<string> FilePath = () => Path.Combine(Native.ClearcoteDir, "engine-switches.json");
        internal static long MinSize = 2L * ProbeChunk;
        internal static long LookBack = 4L * ProbeChunk;
        /// Binaries remembered at once; the oldest entry goes first.
        internal static int MaxFiles = 8;
    }

    private sealed class KnownPositions
    {
        public readonly string Key;
        public readonly Dictionary<string, long> At = new(StringComparer.Ordinal);
        public KnownPositions(string key) => Key = key;
    }

    private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, KnownPositions> PositionsByFile = new();

    /// Bytes the probe read from engine binaries on this thread (tests measure a probe with it).
    [ThreadStatic] internal static long ProbeBytesRead;

    /// Tests: forget every probe answer and position held in memory (the file stays).
    internal static void ResetSwitchProbe()
    {
        SwitchCache.Clear();
        PositionsByFile.Clear();
    }

    private static System.Text.Json.Nodes.JsonObject ReadPositionsFile()
    {
        try
        {
            if (System.Text.Json.Nodes.JsonNode.Parse(File.ReadAllText(SwitchPositions.FilePath())) is System.Text.Json.Nodes.JsonObject all
                && all["files"] is System.Text.Json.Nodes.JsonObject files)
            {
                all.Remove("files"); // detach, so it can be written back under a new root
                return files;
            }
        }
        catch { /* none yet, or unreadable: search again */ }
        return new System.Text.Json.Nodes.JsonObject();
    }

    /// The offsets known for this binary: from memory, else from the positions file (read once per binary).
    private static KnownPositions KnownPositionsFor(string fullPath, long size, DateTime mtimeUtc)
    {
        var key = $"{fullPath}|{size}|{new DateTimeOffset(DateTime.SpecifyKind(mtimeUtc, DateTimeKind.Utc)).ToUnixTimeSeconds()}";
        return PositionsByFile.GetOrAdd(key, k =>
        {
            var known = new KnownPositions(k);
            try
            {
                if (ReadPositionsFile()[k] is System.Text.Json.Nodes.JsonObject stored)
                {
                    foreach (var (n, v) in stored)
                    {
                        if (v is System.Text.Json.Nodes.JsonValue jv && jv.TryGetValue<long>(out var off) && off >= 0 && off < size)
                            known.At[n] = off;
                    }
                }
            }
            catch { /* a damaged entry: search again */ }
            return known;
        });
    }

    /// Best effort: written whole to a temporary file and renamed into place; a failure only costs a later search.
    private static void SavePositions(KnownPositions known)
    {
        string? tmp = null;
        try
        {
            var path = SwitchPositions.FilePath();
            var files = ReadPositionsFile();
            files.Remove(known.Key);
            var mine = new System.Text.Json.Nodes.JsonObject();
            lock (known)
            {
                foreach (var (n, off) in known.At) mine[n] = off;
            }
            files[known.Key] = mine; // last = newest
            var keys = files.Select(kv => kv.Key).ToList();
            foreach (var old in keys.Take(Math.Max(0, keys.Count - SwitchPositions.MaxFiles))) files.Remove(old);
            var dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            tmp = $"{path}.{Environment.ProcessId}.{Environment.CurrentManagedThreadId}.tmp";
            File.WriteAllText(tmp, new System.Text.Json.Nodes.JsonObject { ["v"] = 1, ["files"] = files }.ToJsonString());
            File.Move(tmp, path, overwrite: true);
        }
        catch
        {
            // read-only home, a concurrent writer on Windows: nothing depends on it
            try { if (tmp is not null) File.Delete(tmp); } catch { /* nothing was written */ }
        }
    }

    /// Whether the bytes at <paramref name="offset"/> are <paramref name="needle"/>.
    private static bool NeedleAt(Microsoft.Win32.SafeHandles.SafeFileHandle fh, byte[] needle, long offset, long size)
    {
        if (offset < 0 || offset + needle.Length > size) return false;
        var got = new byte[needle.Length];
        var n = ReadFully(fh, got, offset);
        ProbeBytesRead += n;
        return n == needle.Length && got.AsSpan().SequenceEqual(needle);
    }

    /// Reads until <paramref name="into"/> is full or the file ends; the number of bytes read.
    private static int ReadFully(Microsoft.Win32.SafeHandles.SafeFileHandle fh, Span<byte> into, long offset)
    {
        var total = 0;
        while (total < into.Length)
        {
            var n = RandomAccess.Read(fh, into[total..], offset + total);
            if (n <= 0) break;
            total += n;
        }
        return total;
    }

    /// Where a search for a new name starts: <c>LookBack</c> before the first name already found, on a chunk boundary.
    private static long SearchStart(Dictionary<string, long> at, long size)
    {
        if (at.Count == 0) return 0;
        var first = at.Values.Min();
        if (!(first >= 0 && first < size)) return 0;
        var from = first - SwitchPositions.LookBack;
        return from <= 0 ? 0 : from / ProbeChunk * ProbeChunk;
    }

    /// The offset of the first <paramref name="needle"/> that lies wholly in [from, to), or -1.
    private static long FindInFile(Microsoft.Win32.SafeHandles.SafeFileHandle fh, byte[] needle, long from, long to)
    {
        var keep = needle.Length - 1;
        var buf = new byte[keep + ProbeChunk];
        var carry = 0; // bytes kept from the end of the previous read, at buf[0..carry)
        for (var pos = from; pos < to;)
        {
            var n = ReadFully(fh, buf.AsSpan(carry, (int)Math.Min(ProbeChunk, to - pos)), pos);
            if (n <= 0) break;
            ProbeBytesRead += n;
            var len = carry + n;
            var i = buf.AsSpan(0, len).IndexOf(needle);
            if (i >= 0) return pos - carry + i;
            pos += n;
            carry = Math.Min(keep, len);
            Buffer.BlockCopy(buf, len - carry, buf, 0, carry);
        }
        return -1;
    }

    // ── software WebGPU under a desktop claim (155 r47+) ─────────────────────

    /// What the engine's pro-r47-04 patch needs to let a software WebGPU adapter wear the persona:
    /// Chromium's own WebGPU-on-SwiftShader opt-ins. Playwright adds the last one itself (and the SDK
    /// strips it again, <see cref="DefaultIgnoredArgs"/>), so it may already be on the line.
    public static readonly IReadOnlyList<string> SoftwareWebgpuSwitches =
        new[] { "--use-webgpu-adapter=swiftshader", "--enable-unsafe-webgpu", "--enable-unsafe-swiftshader" };
    /// The marker switch engine r48 introduces.
    public const string SoftwareWebgpuSwitch = "fingerprint-software-webgpu";
    /// pro-r47-04: the first engine whose software adapter wears the persona.
    public const int SoftwareWebgpuMinRevision = 47;
    private static readonly Regex ProRevision = new(@"-r(\d+)(?!\d)");

    /// The PRO revision of the engine at <paramref name="exe"/>, read from its path, or null when the
    /// path does not carry one. An auto-downloaded engine lives in a directory named after its tag
    /// (<c>pro-155.0.8059.39-r47</c>); a binary the caller named by any other path answers null, and
    /// the engine's own switches decide (<see cref="EngineSupportsSwitch"/>).
    public static int? EngineRevision(string? exe)
    {
        int? found = null;
        foreach (var part in (exe ?? "").Split('\\', '/'))
        {
            var m = ProRevision.Match(part);
            if (m.Success) found = int.Parse(m.Groups[1].Value, System.Globalization.CultureInfo.InvariantCulture);   // the deepest component wins
        }
        return found;
    }

    /// Whether Playwright's own <c>--enable-unsafe-swiftshader</c> reaches the command line. It does
    /// unless the launch ignores it: the SDK's default strip (<c>IgnoreDefaultArgs</c> unset ->
    /// <see cref="DefaultIgnoredArgs"/>) or a caller's list that names it.
    public static bool PlaywrightKeepsUnsafeSwiftshader(IEnumerable<string>? ignoreDefaultArgs)
        => ignoreDefaultArgs is not null && !ignoreDefaultArgs.Contains("--enable-unsafe-swiftshader");

    /// The switches that give a Windows or macOS claim on a Linux host a WebGPU adapter in the persona's
    /// name, on an engine that can dress one (pro-r47-04, engine r47+; mirrors Python's
    /// software_webgpu_args). Without that patch the same three switches expose a raw SwiftShader adapter
    /// (<c>isFallbackAdapter</c> true, architecture "swiftshader") under the persona's NVIDIA/Intel
    /// renderer string, which is worse than no adapter at all, so they are gated: the engine's revision
    /// from its path (<see cref="EngineRevision"/>) at or past 47, or the marker switch the r48 engine
    /// carries (<c>--fingerprint-software-webgpu</c>, <see cref="EngineSupportsSwitch"/>).
    /// <paramref name="present"/> lists the switches already on the line (the caller's, the SDK's and
    /// Playwright's own <c>--enable-unsafe-swiftshader</c> when it is kept); none is added twice. A
    /// Linux claim renders through Mesa (<see cref="GpuBackendArgs"/>) and a pass-through launch has no
    /// persona: nothing for either, nor on any host but Linux.
    public static List<string> SoftwareWebgpuArgs(string? exe, string? claimedPlatform, string? osTag = null,
                                                  IEnumerable<string>? present = null)
    {
        if (claimedPlatform is null || (osTag ?? Native.OsTag) != "linux") return new();
        var claim = claimedPlatform.Trim().ToLowerInvariant();
        if (claim != "windows" && claim != "macos") return new();
        var rev = EngineRevision(exe);
        if (!((rev is int r && r >= SoftwareWebgpuMinRevision) || EngineSupportsSwitch(exe, SoftwareWebgpuSwitch))) return new();
        var have = new HashSet<string>(present ?? Enumerable.Empty<string>(), StringComparer.Ordinal);
        return SoftwareWebgpuSwitches.Where(a => !have.Contains(a)).ToList();
    }

    /// A string literal only engines from 154 r37 carry: the persona schema-4 GPU pool's Intel Arc row. Pool tables
    /// are frozen with their schema (3 keeps r36's rows, which name this chip "Arc(TM) Pro"), so the literal stays in
    /// every later engine, and <see cref="EngineSupportsSwitch"/>'s NUL-delimited search finds it like a switch name.
    /// <summary>Only an engine that takes its persona from the persona service (156 r51+) answers this switch.</summary>
    public const string PersonaServiceMarker = "cc-persona-host-facts";
    public const string Schema4EngineMarker = "ANGLE (Intel, Intel(R) Arc(TM) Graphics (0x00007D55) Direct3D11 vs_5_0 ps_5_0, D3D11)";

    /// Warn (never throw) for each option the resolved engine cannot honour: Chromium ignores an unknown
    /// switch, so an older engine launches fine -- but silently, which is worse than a warning. Returns the
    /// warnings; prints them to stderr unless <paramref name="quiet"/>.
    public static List<string> WarnUnsupportedEngineOptions(string? exe, FingerprintOptions? fingerprint, ProxyOptions? proxy, bool quiet = false)
    {
        var outList = new List<string>();
        try
        {
            // Each schema arrived with an engine: 2 with 151 r19 (--fingerprint-schema itself), 3 with 154 r36 (which
            // also introduced --block-third-party-cookies), 4 with 154 r37 (Schema4EngineMarker), 5 with 155 r45 and 7
            // with the persona service (156 r51, PersonaServiceMarker). An engine knows nothing of a schema past its own
            // newest and derives that one instead, silently. r45 left no marker, so 5 is only caught before r37.
            var schema = fingerprint?.PersonaSchema?.ToString(System.Globalization.CultureInfo.InvariantCulture) ?? "";
            if (schema == "2" && !EngineSupportsSwitch(exe, "fingerprint-schema"))
                outList.Add("clearcote: PersonaSchema = 2 (engine r19+) is not supported by this engine build and is ignored; upgrade the engine to use it.");
            if (schema == "3" && !EngineSupportsSwitch(exe, "block-third-party-cookies"))
                outList.Add("clearcote: PersonaSchema = 3 (engine 154 r36+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (schema == "4" && !EngineSupportsSwitch(exe, Schema4EngineMarker))
                outList.Add("clearcote: PersonaSchema = 4 (engine 154 r37+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (schema == "5" && !EngineSupportsSwitch(exe, Schema4EngineMarker))
                outList.Add("clearcote: PersonaSchema = 5 (engine 155 r45+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (schema == "7" && !EngineSupportsSwitch(exe, PersonaServiceMarker))
                outList.Add("clearcote: PersonaSchema = 7 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (schema == "8" && !EngineSupportsSwitch(exe, PersonaServiceMarker))
                outList.Add("clearcote: PersonaSchema = 8 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (schema == "9" && !EngineSupportsSwitch(exe, PersonaServiceMarker))
                outList.Add("clearcote: PersonaSchema = 9 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (schema == "10" && !EngineSupportsSwitch(exe, PersonaServiceMarker))
                outList.Add("clearcote: PersonaSchema = 10 (engine 156 r51+) is not supported by this engine build, which derives its own newest identity model instead; upgrade the engine to use it.");
            if (fingerprint?.RealGpuHost == true && !EngineSupportsSwitch(exe, "fingerprint-gpu-backend-real"))
                outList.Add("clearcote: RealGpuHost (engine r19+) is not supported by this engine build and is ignored; upgrade the engine to use it.");
            var (server, user, pass) = proxy is null ? ("", "", "") : ProxyCredentials(proxy);
            if (server.Length > 0 && server.StartsWith("socks", StringComparison.OrdinalIgnoreCase) && (user.Length > 0 || pass.Length > 0)
                && !EngineSupportsSwitch(exe, "socks5-credentials"))
                outList.Add("clearcote: this engine build cannot authenticate to a SOCKS5 proxy (needs r17+); the proxy will reject the connection.");
            if (!quiet) foreach (var m in outList) Console.Error.WriteLine(m);
        }
        catch { /* never block a launch over a warning */ }
        return outList;
    }

    // ── new engine switches (152 r22+) ───────────────────────────────────────

    /// Switches introduced in engine 152 r22 or later, with the option that asked for each. Gated per
    /// binary; the engine each one needs is in <see cref="GatedEngineSwitchMinimum"/> (152 r22 when not listed).
    public static readonly IReadOnlyDictionary<string, string> GatedEngineSwitches = new Dictionary<string, string>
    {
        ["--fingerprint-passthrough"] = "Fingerprint = \"off\" (pass-through debug mode)",
        ["--disable-fingerprint-voices"] = "FingerprintVoices = false",
        ["--transparent-proxy"] = "TransparentProxy = true",
        // r60: one canvas/WebGL noise seed per profile. Warned, not quiet: an older engine would keep
        // per-site noise, the opposite of what was asked.
        ["--fingerprint-noise-per-profile"] = "NoisePerProfile = true",
        // r70: WebGL readback noise off on its own. Warned: an older engine would keep the WebGL noise.
        ["--disable-webgl-noise"] = "WebglNoise = false",
    };

    /// The engine a <see cref="GatedEngineSwitches"/> entry needs, named in its warning, when it is not 152 r22.
    public static readonly IReadOnlyDictionary<string, string> GatedEngineSwitchMinimum = new Dictionary<string, string>
    {
        ["--fingerprint-noise-per-profile"] = "r60",
        ["--disable-webgl-noise"] = "r70",
    };

    /// Third-party cookie switches, dropped WITHOUT a warning on an engine that lacks them. Every
    /// launch sends one (cookies are allowed unless <c>AllowThirdPartyCookies = false</c>), so a
    /// warning would fire on every launch of an older build, and dropping them keeps that build's
    /// own behaviour: an engine before 152 r22 cannot allow them, and one before 154 r36 blocks by
    /// default, which is what the block switch asks for anyway.
    public static readonly IReadOnlyList<string> QuietGatedEngineSwitches = new[]
    {
        "--allow-third-party-cookies", "--block-third-party-cookies",
        // r57 noise style: an older engine already noises flat areas and has no read margin.
        "--fingerprint-noise-flat-areas", "--fingerprint-webgl-no-read-margin",
    };

    /// Drop any 152 r22+ switch (r60+ for NoisePerProfile, r70+ for WebglNoise) the engine that will run does not implement, with a warning.
    /// Chromium ignores unknown switches silently, so an older engine would otherwise launch without
    /// the feature and without saying so.
    public static (List<string> Args, List<string> Warnings) GateEngineSwitches(string? exe, IEnumerable<string> args, bool quiet = false)
    {
        var warnings = new List<string>();
        var outArgs = new List<string>();
        var all = args.ToList();
        // A pass-through launch sends --disable-fingerprint-voices itself (Fingerprint.PassthroughHostSwitches): an
        // engine without it drops it with no warning, which would name an option the caller never set. Both switches
        // arrived with 152 r22, so that engine already gets the warning about pass-through.
        var passthrough = all.Contains("--fingerprint-passthrough");
        foreach (var a in all)
        {
            var name = a.Split('=', 2)[0];
            if (QuietGatedEngineSwitches.Contains(name))
            {
                if (EngineSupportsSwitch(exe, name[2..])) outArgs.Add(a);
                continue;
            }
            if (!GatedEngineSwitches.TryGetValue(name, out var what) || EngineSupportsSwitch(exe, name[2..]))
            {
                outArgs.Add(a);
                continue;
            }
            if (name == "--disable-fingerprint-voices" && passthrough) continue;
            var min = GatedEngineSwitchMinimum.TryGetValue(name, out var m) ? m : "152 r22";
            warnings.Add($"clearcote: {what} needs engine {min} or newer; this engine ignores it, so it was not applied.");
        }
        if (!quiet) foreach (var w in warnings) Console.Error.WriteLine(w);
        return (outArgs, warnings);
    }

    /// Launch switches for the non-fingerprint engine options. Third-party cookies are allowed, as in
    /// stock Chrome, unless <c>allowThirdPartyCookies</c> is <c>false</c>: the engine allows them on its
    /// own from 154 r36, 152 r22 to r35 block by default and allow only with
    /// <c>--allow-third-party-cookies</c>, so that switch goes on every launch that does not block, and
    /// <c>false</c> sends <c>--block-third-party-cookies</c> (154 r36+; older builds already block).
    /// <c>TransparentProxy</c> is only meaningful with a proxy (it hides the <c>Proxy-Connection</c>
    /// header and proxy-shaped timing); without one it is dropped with a note.
    public static List<string> EngineExtrasArgs(bool? allowThirdPartyCookies, bool? transparentProxy, ProxyOptions? proxy, bool quiet = false)
    {
        var args = new List<string>();
        args.Add(allowThirdPartyCookies == false ? "--block-third-party-cookies" : "--allow-third-party-cookies");
        if (transparentProxy == true)
        {
            if (!string.IsNullOrEmpty(proxy?.Server)) args.Add("--transparent-proxy");
            else if (!quiet) Console.Error.WriteLine("clearcote: transparentProxy has no effect without a proxy; ignored.");
        }
        return args;
    }

    // ── stock DevTools Runtime behaviour (engine r32+) ───────────────────────

    /// The engine holds back part of what V8 reports to a DevTools client (patch 110), so with Playwright
    /// SetContentAsync times out, the Console / PageError events receive nothing, and ExposeFunctionAsync /
    /// ExposeBindingAsync stop working after a navigation. Engine r32 (patch 1043) restores stock Chromium for
    /// these with this switch. Off by default: pages can observe some of the restored Runtime behaviour.
    public const string StockRuntimeSwitch = "--disable-runtime-suppression";
    /// The environment variable <see cref="LaunchOptions.StockRuntime"/> = null follows.
    public const string StockRuntimeEnv = "CLEARCOTE_STOCK_RUNTIME";
    private static readonly string[] StockRuntimeOn = { "1", "true", "yes", "on" };

    /// <see cref="LaunchOptions.StockRuntime"/>: an explicit value wins; null follows CLEARCOTE_STOCK_RUNTIME
    /// (on for 1/true/yes/on, off otherwise).
    public static bool StockRuntimeWanted(bool? value) => OptionOn(value, StockRuntimeEnv);

    /// An on/off SDK option: an explicit value wins; null follows the environment variable <paramref name="env"/>
    /// (on for 1/true/yes/on, off otherwise).
    private static bool OptionOn(bool? value, string env)
        => value ?? StockRuntimeOn.Contains((Environment.GetEnvironmentVariable(env) ?? "").Trim().ToLowerInvariant());

    /// <c>[--disable-runtime-suppression]</c> when StockRuntime is on and the engine that will run has the switch;
    /// else nothing. A normal browser argument, not a persona switch (<see cref="PersonaEnv"/> leaves it on the
    /// command line). An engine without it (r31, open builds) would ignore it without a word, so it is not passed
    /// and the SDK says so once per process (Quiet and CLEARCOTE_NO_WARN silence it without using it up). Args
    /// that already carry it get it once.
    public static List<string> StockRuntimeArgs(string? exe, bool? enabled, IEnumerable<string> userArgs, bool quiet = false)
    {
        if (!StockRuntimeWanted(enabled)) return new();
        if (!EngineSupportsSwitch(exe, StockRuntimeSwitch[2..]))
        {
            LaunchWarnings.EmitOnce(new[] { new LaunchWarnings.Warning(LaunchWarnings.StockRuntimeUnsupported,
                "StockRuntime (CLEARCOTE_STOCK_RUNTIME) is on, but this engine does not support it (it needs an engine " +
                "from r32 on), so the browser starts without it.") }, quiet);
            return new();
        }
        return userArgs.Contains(StockRuntimeSwitch) ? new() : new() { StockRuntimeSwitch };
    }

    /// Engine r54+ (pro-r54-06): <c>--webrtc-direct-stun</c> for a launch with no proxy whose WebRTC IP is this
    /// machine's own (<see cref="GeoIp.DirectStunEligible"/>). The browser then sends real STUN binding requests
    /// instead of fabricating the server-reflexive candidate, so a page's own STUN server sees the request the
    /// candidate came from, as with stock Chrome. The engine re-checks that no proxy is set; a proxy in the
    /// caller's own args skips it here too. Older engines never get the switch.
    public static List<string> WebrtcDirectStunArgs(string? exe, bool eligible, IEnumerable<string> userArgs)
    {
        if (!eligible || userArgs.Any(a => a.StartsWith("--proxy-server", StringComparison.Ordinal)
                                           || a.StartsWith("--proxy-pac-url", StringComparison.Ordinal))) return new();
        return EngineSupportsSwitch(exe, "webrtc-direct-stun") ? new() { "--webrtc-direct-stun" } : new();
    }

    /// Whether this launch's browser runs with <see cref="StockRuntimeSwitch"/>: <paramref name="args"/> (the SDK's
    /// own and the caller's) carry it and the engine implements it. The coherence notes leave the one about
    /// console events out then.
    public static bool StockRuntimeRunning(string? exe, IEnumerable<string> args)
        => args.Contains(StockRuntimeSwitch) && EngineSupportsSwitch(exe, StockRuntimeSwitch[2..]);

    /// A cloud browser does not take StockRuntime: say so once per process when it is on.
    public static void WarnStockRuntimeCloud(bool? enabled, bool quiet = false)
    {
        if (!StockRuntimeWanted(enabled)) return;
        LaunchWarnings.EmitOnce(new[] { new LaunchWarnings.Warning(LaunchWarnings.StockRuntimeCloud,
            "StockRuntime (CLEARCOTE_STOCK_RUNTIME) only applies to local and Docker launches; a cloud browser does " +
            "not take it, so it was not applied.") }, quiet);
    }

    // ── Runtime.addBinding bindings across navigations (engine r54+) ─────────

    /// Patch 110 also keeps Runtime.addBinding bindings out of documents created after the binding was added, so
    /// with Playwright ExposeFunctionAsync / ExposeBindingAsync fail after GotoAsync or a reload
    /// (clearcote-browser#43). Engine r54 (pro-r54-04) restores only that with this switch and leaves the rest of the
    /// suppression on. Off by default. A binding exists only when the client adds one, so a launch that adds none
    /// looks the same to a page; one that does shows the page that binding's global (Playwright:
    /// __playwright__binding__), as stock Chrome does. <see cref="StockRuntimeSwitch"/> already includes it.
    public const string RuntimeBindingsSwitch = "--enable-runtime-bindings";
    /// The environment variable <see cref="LaunchOptions.RuntimeBindings"/> = null follows.
    public const string RuntimeBindingsEnv = "CLEARCOTE_RUNTIME_BINDINGS";

    /// <see cref="LaunchOptions.RuntimeBindings"/>: an explicit value wins; null follows CLEARCOTE_RUNTIME_BINDINGS
    /// (on for 1/true/yes/on, off otherwise).
    public static bool RuntimeBindingsWanted(bool? value) => OptionOn(value, RuntimeBindingsEnv);

    /// <c>[--enable-runtime-bindings]</c> when RuntimeBindings is on and the engine that will run has the switch;
    /// else nothing. <paramref name="present"/> is the command line so far (the SDK's and the caller's): with
    /// <see cref="StockRuntimeSwitch"/> on it the bindings are already restored, and a switch the caller wrote is
    /// not added twice. A normal browser argument, not a persona switch. An engine without it would ignore it
    /// without a word, so it is not passed and the SDK says so once per process (Quiet and CLEARCOTE_NO_WARN
    /// silence it without using it up).
    public static List<string> RuntimeBindingsArgs(string? exe, bool? enabled, IEnumerable<string> present, bool quiet = false)
    {
        if (!RuntimeBindingsWanted(enabled)) return new();
        var line = present.ToList();
        if (line.Contains(StockRuntimeSwitch)) return new();
        if (!EngineSupportsSwitch(exe, RuntimeBindingsSwitch[2..]))
        {
            LaunchWarnings.EmitOnce(new[] { new LaunchWarnings.Warning(LaunchWarnings.RuntimeBindingsUnsupported,
                "RuntimeBindings (CLEARCOTE_RUNTIME_BINDINGS) is on, but this engine does not support it (it needs an " +
                "engine from r54 on), so ExposeFunctionAsync and ExposeBindingAsync stop working after a navigation. " +
                "StockRuntime = true (engine r32+) also restores them.") }, quiet);
            return new();
        }
        return line.Contains(RuntimeBindingsSwitch) ? new() : new() { RuntimeBindingsSwitch };
    }

    /// Whether this launch's browser runs with <see cref="RuntimeBindingsSwitch"/>: <paramref name="args"/> (the
    /// SDK's own and the caller's) carry it and the engine implements it. The coherence notes leave the one about
    /// bindings out then.
    public static bool RuntimeBindingsRunning(string? exe, IEnumerable<string> args)
        => args.Contains(RuntimeBindingsSwitch) && EngineSupportsSwitch(exe, RuntimeBindingsSwitch[2..]);

    /// A cloud browser does not take RuntimeBindings: say so once per process when it is on.
    public static void WarnRuntimeBindingsCloud(bool? enabled, bool quiet = false)
    {
        if (!RuntimeBindingsWanted(enabled)) return;
        LaunchWarnings.EmitOnce(new[] { new LaunchWarnings.Warning(LaunchWarnings.RuntimeBindingsCloud,
            "RuntimeBindings (CLEARCOTE_RUNTIME_BINDINGS) only applies to local and Docker launches; a cloud browser " +
            "does not take it, so it was not applied.") }, quiet);
    }

    /// Serve as root on Linux needs --no-sandbox (unless the caller already passed it): serve spawns
    /// the binary itself, so Playwright's own --no-sandbox is missing and Chromium refuses to start.
    public static bool ServeNeedsNoSandbox(string osTag, uint? uid, IEnumerable<string> args)
        => osTag == "linux" && uid == 0 && !args.Contains("--no-sandbox");

    /// What Chromium prints when its Linux sandbox cannot start: the setuid helper is not root-owned
    /// 4755 ("The SUID sandbox helper binary was found, but is not configured correctly"), there is no
    /// sandbox at all ("No usable sandbox!"), or the namespace sandbox was refused ("Failed to move to
    /// new namespace").
    static readonly Regex SandboxFailure = new("sandbox|namespace", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    /// True when a served browser that EXITED before its CDP endpoint came up should get one more start
    /// with --no-sandbox: Linux, the caller did not pass --no-sandbox, and the browser's last output
    /// names Chromium's sandbox.
    ///
    /// ServeNeedsNoSandbox covers root. A normal user hits the same wall where the namespace sandbox
    /// cannot start and the setuid helper next to a user-space download is not root-owned 4755: in
    /// Docker under the default seccomp profile (the Hermes Agent image runs as user hermes), or on a
    /// host with unprivileged user namespaces switched off (Ubuntu 24's AppArmor rule). Chromium aborts
    /// at once, and serve used to report a timeout. Only a failed start is retried, so a host where the
    /// sandbox works keeps it, Clearcote's own Docker image with its seccomp profile among them.
    public static bool ServeSandboxRetry(string osTag, IEnumerable<string> args, string stderrTail)
        => osTag == "linux" && !args.Contains("--no-sandbox") && SandboxFailure.IsMatch(stderrTail ?? "");

    /// The switch that keeps the engine's "unsupported command-line flag" warning bar off a served
    /// browser. Any flag on Chromium's list raises it, --no-sandbox among them (which serve adds as
    /// root on Linux), and it lands on the first tab: 56px off that tab's innerHeight, a frame
    /// (outer - inner) no other tab and no real Chrome has. Launch never shows it: Playwright starts
    /// that browser without a startup window, and passes --disable-infobars to a persistent context.
    /// Headless: --disable-infobars, the same switch. Chromium honours it only in headless, where it
    /// suppresses infobars and nothing else, so every headless serve gets it.
    /// Headed: Chromium ignores --disable-infobars. The one switch that drops the warning is
    /// --test-type, which also turns on test-harness behaviour (chrome.test in extension pages, no
    /// component extensions with background pages, no OS integration for installed web apps), none of
    /// it visible to a page. So only with --no-sandbox, the flag root on Linux cannot run without, and
    /// bare: --test-type=webdriver would also waive Payment Request's user-interaction check.
    public static IReadOnlyList<string> ServeInfobarArgs(bool headless, IEnumerable<string> args)
    {
        var all = args.ToList();
        bool Has(string sw) => all.Any(a => a == sw || a.StartsWith(sw + "=", StringComparison.Ordinal));
        if (headless) return Has("--disable-infobars") ? Array.Empty<string>() : new[] { "--disable-infobars" };
        return Has("--no-sandbox") && !Has("--test-type") ? new[] { "--test-type" } : Array.Empty<string>();
    }

    [System.Runtime.InteropServices.DllImport("libc", EntryPoint = "geteuid")]
    private static extern uint GetEuid();

    /// Effective uid on Unix, null elsewhere or when it cannot be read.
    internal static uint? EffectiveUid()
    {
        if (Native.IsWindows) return null;
        try { return GetEuid(); } catch { return null; }
    }
}
