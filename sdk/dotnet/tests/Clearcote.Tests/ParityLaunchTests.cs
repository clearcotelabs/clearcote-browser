using System.Net;
using System.Text;
using Xunit;

namespace Clearcote.Tests;

// Launch-behaviour parity with the Node SDK (test/parity-launch.test.ts): GPU defaults, new
// engine-switch gating, fingerprint pass-through, voices, third-party cookies, transparent proxy,
// release channel, serve as root.
public class ParityLaunchTests : IDisposable
{
    private readonly List<string> _dirs = new();

    public void Dispose()
    {
        foreach (var d in _dirs) TestTemp.Remove(d);
    }

    /// A fake engine binary containing exactly these NUL-delimited switch literals.
    private string FakeEngine(IEnumerable<string> switches, int padding = 0)
    {
        var d = TestTemp.Create("cc-fake-engine-");
        _dirs.Add(d);
        var exe = Path.Combine(d, Native.IsWindows ? "chrome.exe" : "chrome");
        var body = new List<byte>(Encoding.Latin1.GetBytes("MZ\0padding\0"));
        body.AddRange(new byte[padding]);
        foreach (var s in switches) body.AddRange(Encoding.Latin1.GetBytes($"\0{s}\0"));
        body.AddRange(Encoding.Latin1.GetBytes("\0end"));
        File.WriteAllBytes(exe, body.ToArray());
        if (Native.IsWindows) File.WriteAllBytes(Path.Combine(d, "chrome.dll"), body.ToArray());
        return exe;
    }

    private static readonly string[] AllGated = LaunchOpts.GatedEngineSwitches.Keys.ToArray();

    // ── GPU launch defaults ──────────────────────────────────────────────────

    [Fact]
    public void Strips_automation_AND_swiftshader_defaults()
        => Assert.Equal(new[] { "--enable-automation", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--disable-popup-blocking", "--disable-ipc-flooding-protection", "--use-angle" }, LaunchOpts.DefaultIgnoredArgs);

    [Fact]
    public void Gpu_blocklist_when_headed_on_any_os_and_always_on_windows()
    {
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBlocklistArgs(true, "linux"));
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBlocklistArgs(true, "windows"));
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBlocklistArgs(false, "windows"));
        Assert.Empty(LaunchOpts.GpuBlocklistArgs(false, "linux"));
        Assert.Empty(LaunchOpts.GpuBlocklistArgs(true, "linux", new[] { "--ignore-gpu-blocklist" }));
    }

    // GPU backend per claimed platform. A remote-style DISPLAY is trusted without a socket probe and
    // ":4242" has no socket on any test host, so these stay host-independent.
    [Fact]
    public void Gpu_backend_follows_the_claim_on_a_linux_host()
    {
        // Windows claim: SwiftShader, headed and headless (GL clamps VUV to 1024 under a D3D11 label).
        Assert.Equal(new[] { "--use-angle=swiftshader-webgl" }, LaunchOpts.GpuBackendArgs("windows", true, "linux"));
        Assert.Equal(new[] { "--use-angle=swiftshader-webgl" }, LaunchOpts.GpuBackendArgs("windows", false, "linux"));
        // Linux claim: Mesa over EGL in BOTH modes whenever the host has it, display or not. Real Linux
        // Chrome shows the "OpenGL ES 3.2" (EGL) form 4:1 over desktop GL, and gl-egl renders headed under
        // Xvfb too (SC 180), so one backend serves both modes: one WebGL surface, headless or headed.
        foreach (var display in new[] { "remotehost:0", ":4242" })
        {
            Assert.Equal(new[] { "--use-angle=gl-egl", "--ignore-gpu-blocklist" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", null, display, true));
            // headed: GpuBlocklistArgs already carries the override
            Assert.Equal(new[] { "--use-angle=gl-egl" }, LaunchOpts.GpuBackendArgs("linux", true, "linux", null, display, true));
        }
        // No EGL: a reachable X display still gives Mesa (desktop GL, the rarer real form) ...
        Assert.Equal(new[] { "--use-angle=gl", "--ignore-gpu-blocklist" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", null, "remotehost:0", false));
        Assert.Equal(new[] { "--use-angle=gl" }, LaunchOpts.GpuBackendArgs("linux", true, "linux", null, "remotehost:0", false));
        // ... another vendor's libEGL (NVIDIA) and no display: the engine picks its own backend ...
        Assert.Empty(LaunchOpts.GpuBackendArgs("linux", false, "linux", null, ":4242", false, true));
        Assert.Empty(LaunchOpts.GpuBackendArgs("linux", true, "linux", null, ":4242", false, true));
        // ... and with no libEGL at all, SwiftShader (measured 2026-12-30: with no switch the page has no WebGL).
        Assert.Equal(new[] { "--use-angle=swiftshader-webgl" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", null, ":4242", false, false, quiet: true));
        Assert.Contains("apt-get install -y libegl1", LaunchOpts.WebglFallbackWarning);
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--use-angle=vulkan" }, ":4242", false, false));
        Assert.Equal(new[] { "--use-angle=gl-egl" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--ignore-gpu-blocklist" }, ":4242", true));
        Assert.Equal(new[] { "--use-angle=swiftshader-webgl" }, LaunchOpts.GpuBackendArgs("windows", false, "linux", null, ":4242", true));
    }

    [Fact]
    public void Mesa_egl_needs_libegl_the_mesa_vendor_and_a_software_rasterizer()
    {
        var root = TestTemp.Create("cc-egl-");
        _dirs.Add(root);
        string[] Libs(string dir, params string[] names)
        {
            foreach (var n in names)
            {
                var p = Path.Combine(root, dir, n);
                Directory.CreateDirectory(Path.GetDirectoryName(p)!);
                File.WriteAllBytes(p, Array.Empty<byte>());
            }
            return new[] { Path.Combine(root, dir) };
        }
        Assert.True(LaunchOpts.MesaEglAvailable(Libs("debian", "libEGL.so.1", "libEGL_mesa.so.0", "dri/swrast_dri.so")));
        Assert.True(LaunchOpts.MesaEglAvailable(Libs("kms", "libEGL.so.1", "libEGL_mesa.so.0", "dri/kms_swrast_dri.so")));
        // Mesa 24.2+ keeps its drivers in libgallium-<version>.so
        Assert.True(LaunchOpts.MesaEglAvailable(Libs("gallium", "libEGL.so.1", "libEGL_mesa.so.0", "libgallium-24.2.8.so")));
        // libEGL missing (no WebGL at all under gl-egl), no Mesa vendor, no rasterizer
        Assert.False(LaunchOpts.MesaEglAvailable(Libs("nolib", "libEGL_mesa.so.0", "dri/swrast_dri.so")));
        Assert.False(LaunchOpts.MesaEglAvailable(Libs("novendor", "libEGL.so.1", "dri/swrast_dri.so")));
        Assert.False(LaunchOpts.MesaEglAvailable(Libs("nodriver", "libEGL.so.1", "libEGL_mesa.so.0")));
        // the pieces may sit in different directories (multiarch dir + /usr/lib)
        Assert.True(LaunchOpts.MesaEglAvailable(Libs("a", "libEGL.so.1").Concat(Libs("b", "libEGL_mesa.so.0", "dri/swrast_dri.so"))));
        Assert.False(LaunchOpts.MesaEglAvailable(new[] { Path.Combine(root, "missing") }));
    }

    [Fact]
    public void Gpu_backend_never_overrides_the_caller_other_hosts_or_passthrough()
    {
        Assert.Empty(LaunchOpts.GpuBackendArgs("windows", true, "linux", new[] { "--use-angle=vulkan" }));
        // A caller's own backend is kept; headless on a GPU-less host it still needs the blocklist override
        // (measured: without it a headless launch with the caller's gl-egl or gl had no WebGL context at all).
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--use-gl=egl" }, "remotehost:0"));
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--use-angle=gl-egl" }, ":4242", true));
        Assert.Equal(new[] { "--ignore-gpu-blocklist" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--use-angle=swiftshader" }, ":4242", true));
        Assert.Empty(LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--use-angle=gl", "--ignore-gpu-blocklist" }, "remotehost:0"));
        Assert.Empty(LaunchOpts.GpuBackendArgs("linux", true, "linux", new[] { "--use-angle=gl" }, "remotehost:0"));   // headed has it already
        Assert.Equal(new[] { "--use-angle=gl" }, LaunchOpts.GpuBackendArgs("linux", false, "linux", new[] { "--ignore-gpu-blocklist" }, "remotehost:0", false));
        Assert.Empty(LaunchOpts.GpuBackendArgs("windows", true, "windows"));
        Assert.Empty(LaunchOpts.GpuBackendArgs("windows", true, "macos"));
        Assert.Empty(LaunchOpts.GpuBackendArgs(null, false, "linux", null, "remotehost:0"));
        Assert.Empty(LaunchOpts.GpuBackendArgs("android", false, "linux", null, "remotehost:0"));
        Assert.False(LaunchOpts.XDisplayAvailable(":abc"));
        Assert.True(LaunchOpts.XDisplayAvailable("remotehost:0"));
    }

    // ── capability probe + gating ────────────────────────────────────────────

    [Fact]
    public void Probe_matches_only_the_NUL_delimited_literal()
    {
        var exe = FakeEngine(new[] { "allow-third-party-cookies-extra", "xtransparent-proxy", "proxy-auth" });
        Assert.True(LaunchOpts.EngineSupportsSwitch(exe, "proxy-auth"));
        Assert.False(LaunchOpts.EngineSupportsSwitch(exe, "allow-third-party-cookies"));
        Assert.False(LaunchOpts.EngineSupportsSwitch(exe, "transparent-proxy"));
        Assert.False(LaunchOpts.EngineSupportsSwitch(null, "proxy-auth"));
        Assert.False(LaunchOpts.EngineSupportsSwitch(Path.Combine(Path.GetTempPath(), "no-such-chrome-" + Guid.NewGuid()), "proxy-auth"));
    }

    [Fact]
    public void Probe_finds_a_literal_straddling_the_8MB_read_boundary()
    {
        // "MZ\0padding\0" is 11 bytes; this puts "\0transparent-proxy\0" across the chunk edge.
        var exe = FakeEngine(new[] { "transparent-proxy" }, padding: 8 * 1024 * 1024 - 11 - 6);
        Assert.True(LaunchOpts.EngineSupportsSwitch(exe, "transparent-proxy"));
        Assert.False(LaunchOpts.EngineSupportsSwitch(exe, "allow-third-party-cookies"));
    }

    [Fact]
    public void Gate_keeps_every_new_switch_on_an_engine_that_implements_them()
    {
        var exe = FakeEngine(AllGated.Select(s => s[2..]));
        using var err = new StderrCapture();
        var (args, warnings) = LaunchOpts.GateEngineSwitches(exe, new[] { "--foo" }.Concat(AllGated), quiet: false);
        Assert.Equal(new[] { "--foo" }.Concat(AllGated), args);
        Assert.Empty(warnings);
        Assert.Equal("", err.Text);
    }

    [Fact]
    public void Gate_drops_each_unsupported_switch_with_a_warning_keeping_everything_else()
    {
        var exe = FakeEngine(new[] { "proxy-auth" });
        using var err = new StderrCapture();
        var (args, warnings) = LaunchOpts.GateEngineSwitches(exe,
            new[] { "--foo=1", "--transparent-proxy", "--disable-fingerprint-voices" }, quiet: false);
        Assert.Equal(new[] { "--foo=1" }, args);
        Assert.Equal(2, warnings.Count);
        Assert.Contains("clearcote: TransparentProxy = true needs engine 152 r22 or newer; this engine ignores it, so it was not applied.", warnings);
        Assert.Contains("clearcote: FingerprintVoices = false needs engine 152 r22 or newer; this engine ignores it, so it was not applied.", warnings);
        Assert.Equal(2, err.Text.Split('\n', StringSplitOptions.RemoveEmptyEntries).Length);
    }

    [Fact]
    public void Gate_passthrough_on_an_older_engine_warns_once_for_it()
    {
        // ...and not for the voices switch a pass-through launch brings along.
        var exe = FakeEngine(new[] { "proxy-auth" });
        using var err = new StderrCapture();
        var (args, warnings) = LaunchOpts.GateEngineSwitches(exe,
            new[] { "--foo=1", "--transparent-proxy", "--disable-fingerprint-voices", "--fingerprint-passthrough" }, quiet: false);
        Assert.Equal(new[] { "--foo=1" }, args);
        Assert.Equal(2, warnings.Count);
        Assert.Contains("clearcote: TransparentProxy = true needs engine 152 r22 or newer; this engine ignores it, so it was not applied.", warnings);
        Assert.Contains(warnings, w => w.StartsWith("clearcote: Fingerprint = \"off\" (pass-through debug mode) needs engine 152 r22"));
        Assert.Equal(2, err.Text.Split('\n', StringSplitOptions.RemoveEmptyEntries).Length);
    }

    [Fact]
    public void Gate_passthrough_alone_on_an_older_engine_keeps_the_gpu_switch()
    {
        using var err = new StderrCapture();
        var (args, warnings) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "disable-gpu-fingerprint" }),
            Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" }), quiet: false);
        Assert.Equal(new[] { "--disable-gpu-fingerprint" }, args);
        Assert.Single(warnings);
        var (kept, none) = LaunchOpts.GateEngineSwitches(
            FakeEngine(new[] { "fingerprint-passthrough", "disable-fingerprint-voices", "disable-gpu-fingerprint" }),
            Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" }), quiet: false);
        Assert.Equal(new[] { "--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices" }, kept);
        Assert.Empty(none);
        // the voices switch pass-through brings along never gets a warning of its own
        var (half, quiet) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "fingerprint-passthrough", "disable-gpu-fingerprint" }),
            Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" }), quiet: false);
        Assert.Equal(new[] { "--fingerprint-passthrough", "--disable-gpu-fingerprint" }, half);
        Assert.Empty(quiet);
    }

    [Fact]
    public void Gate_drops_third_party_cookie_switches_without_a_warning()
    {
        // Every launch carries one of them, so a warning would fire on every launch of an old build.
        using var err = new StderrCapture();
        var (old, warnings) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "proxy-auth" }),
            new[] { "--foo", "--allow-third-party-cookies", "--block-third-party-cookies" }, quiet: false);
        Assert.Equal(new[] { "--foo" }, old);
        Assert.Empty(warnings);
        Assert.Equal("", err.Text);
        // r22..r35 know allow but not block (they block by default, so dropping block keeps its meaning).
        var (r35, _) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "allow-third-party-cookies" }),
            new[] { "--allow-third-party-cookies", "--block-third-party-cookies" }, quiet: true);
        Assert.Equal(new[] { "--allow-third-party-cookies" }, r35);
        var (r36, _) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "allow-third-party-cookies", "block-third-party-cookies" }),
            new[] { "--block-third-party-cookies" }, quiet: true);
        Assert.Equal(new[] { "--block-third-party-cookies" }, r36);
    }

    [Fact]
    public void Gate_drops_r57_noise_style_switches_quietly_on_an_old_engine()
    {
        var both = new[] { "--fingerprint-noise-flat-areas", "--fingerprint-webgl-no-read-margin" };
        using var err = new StderrCapture();
        var (r56, warnings) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "proxy-auth" }),
            new[] { "--foo" }.Concat(both), quiet: false);
        Assert.Equal(new[] { "--foo" }, r56);
        Assert.Empty(warnings);
        Assert.Equal("", err.Text);
        var (r57, _) = LaunchOpts.GateEngineSwitches(
            FakeEngine(new[] { "fingerprint-noise-flat-areas", "fingerprint-webgl-no-read-margin" }), both, quiet: true);
        Assert.Equal(both, r57);
    }

    [Fact]
    public void Gate_drops_NoisePerProfile_before_r60_with_a_warning_naming_r60()
    {
        using var err = new StderrCapture();
        var (old, warnings) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "fingerprint-noise-flat-areas", "transparent-proxy" }),
            new[] { "--foo", "--fingerprint-noise-per-profile", "--fingerprint-noise-flat-areas" }, quiet: false);
        Assert.Equal(new[] { "--foo", "--fingerprint-noise-flat-areas" }, old);
        Assert.Equal(new[] { "clearcote: NoisePerProfile = true needs engine r60 or newer; this engine ignores it, so it was not applied." }, warnings);
        Assert.Single(err.Text.Split('\n', StringSplitOptions.RemoveEmptyEntries));
        // The 152 r22 switches keep their own wording.
        var (_, w22) = LaunchOpts.GateEngineSwitches(FakeEngine(Array.Empty<string>()), new[] { "--transparent-proxy" }, quiet: true);
        Assert.Contains("needs engine 152 r22 or newer", w22[0]);
        var (r60, w60) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "fingerprint-noise-per-profile" }),
            new[] { "--fingerprint-noise-per-profile" }, quiet: true);
        Assert.Equal(new[] { "--fingerprint-noise-per-profile" }, r60);
        Assert.Empty(w60);
    }

    [Fact]
    public void Gate_drops_WebglNoise_before_r70_with_a_warning_naming_r70()
    {
        var (old, warnings) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "disable-canvas-noise" }),
            new[] { "--foo", "--disable-webgl-noise", "--disable-canvas-noise" }, quiet: true);
        Assert.Equal(new[] { "--foo", "--disable-canvas-noise" }, old);
        Assert.Equal(new[] { "clearcote: WebglNoise = false needs engine r70 or newer; this engine ignores it, so it was not applied." }, warnings);
        var (r70, w70) = LaunchOpts.GateEngineSwitches(FakeEngine(new[] { "disable-webgl-noise" }), new[] { "--disable-webgl-noise" }, quiet: true);
        Assert.Equal(new[] { "--disable-webgl-noise" }, r70);
        Assert.Empty(w70);
    }

    [Fact]
    public void Gate_is_silent_under_quiet_but_still_reports()
    {
        var exe = FakeEngine(Array.Empty<string>());
        using var err = new StderrCapture();
        var (args, warnings) = LaunchOpts.GateEngineSwitches(exe, new[] { "--transparent-proxy" }, quiet: true);
        Assert.Empty(args);
        Assert.Single(warnings);
        Assert.Equal("", err.Text);
    }

    // ── engine extras ────────────────────────────────────────────────────────

    [Fact]
    public void Third_party_cookies_are_allowed_unless_AllowThirdPartyCookies_is_false()
    {
        Assert.Equal(new[] { "--allow-third-party-cookies" }, LaunchOpts.EngineExtrasArgs(null, null, null));
        Assert.Equal(new[] { "--allow-third-party-cookies" }, LaunchOpts.EngineExtrasArgs(true, null, null));
        Assert.Equal(new[] { "--block-third-party-cookies" }, LaunchOpts.EngineExtrasArgs(false, null, null));
    }

    [Fact]
    public void TransparentProxy_needs_a_proxy_else_dropped_with_a_note()
    {
        using var err = new StderrCapture();
        Assert.Contains("--transparent-proxy",
            LaunchOpts.EngineExtrasArgs(null, true, new ProxyOptions { Server = "http://p:8080" }));
        Assert.Equal("", err.Text);
        Assert.DoesNotContain("--transparent-proxy", LaunchOpts.EngineExtrasArgs(null, true, null));
        Assert.Contains("clearcote: transparentProxy has no effect without a proxy; ignored.", err.Text);
    }

    [Fact]
    public void AssembleArgs_adds_extras_and_gates_them_on_the_engine_that_runs()
    {
        var userArgs = new[] { "--allow-third-party-cookies" };  // gated wherever it came from
        var proxy = new ProxyOptions { Server = "http://127.0.0.1:3128" };
        // A 154 r36+ engine: every gated switch and both cookie switches.
        var newExe = FakeEngine(AllGated.Concat(LaunchOpts.QuietGatedEngineSwitches).Select(s => s[2..]));
        var oldExe = FakeEngine(new[] { "proxy-auth" });
        using var err = new StderrCapture();

        var onNew = Clearcote.AssembleArgs(Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" }), new(), new(), null, null,
            userArgs, proxy, false, new Clearcote.EngineExtras(newExe, true, true, true, true));
        Assert.Contains("--fingerprint-passthrough", onNew);
        Assert.Contains("--transparent-proxy", onNew);
        Assert.Contains("--ignore-gpu-blocklist", onNew);
        Assert.Contains("--allow-third-party-cookies", onNew);

        var onOld = Clearcote.AssembleArgs(Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" }), new(), new(), null, null,
            userArgs, proxy, false, new Clearcote.EngineExtras(oldExe, false, true, true, true));
        Assert.DoesNotContain(onOld, a => AllGated.Contains(a.Split('=')[0]) || LaunchOpts.QuietGatedEngineSwitches.Contains(a.Split('=')[0]));
        Assert.DoesNotContain(onOld, a => a.StartsWith("--fingerprint"));
        Assert.Contains("--disable-quic", onOld);
        Assert.Equal(Native.IsWindows, onOld.Contains("--ignore-gpu-blocklist"));

        // Without extras (legacy call shape) nothing is added or gated.
        var legacy = Clearcote.AssembleArgs(new(), new(), new(), null, null, userArgs, null, false);
        Assert.Contains("--allow-third-party-cookies", legacy);
        Assert.DoesNotContain("--ignore-gpu-blocklist", legacy);
    }

    // ── Playwright's --disable-features (2026-10-06) ─────────────────────────
    // Playwright disables ThirdPartyStoragePartitioning. Measured on r30 vs genuine Chrome 154: a
    // cross-site iframe then read the top-level site's storage, or got a SecurityError from
    // localStorage with third-party cookies blocked; genuine gives it an empty partition either way.

    private static string[] OnlyDisableFeatures(List<string> args)
    {
        var found = args.Where(a => a.StartsWith("--disable-features=", StringComparison.Ordinal)).ToList();
        Assert.Single(found);
        return found[0]["--disable-features=".Length..].Split(',');
    }

    [Theory]
    [InlineData("windows")]
    [InlineData("linux")]
    public void Launch_enables_fedcm_as_stock_chrome_has_it(string platform)
    {
        var exe = FakeEngine(AllGated.Select(s => s[2..]));
        var args = Clearcote.AssembleArgs(Fingerprint.Args(new FingerprintOptions { Fingerprint = "s1", Platform = platform }),
            new(), new(), null, null, Array.Empty<string>(), null, false,
            new Clearcote.EngineExtras(exe, false, true, null, null, ViaPlaywright: true));
        var enables = args.Where(a => a.StartsWith("--enable-features=", StringComparison.Ordinal)).ToList();
        Assert.Single(enables);
        Assert.Contains("FedCm", enables[0]["--enable-features=".Length..].Split(','));
    }

    [Fact]
    public void Launch_leaves_fedcm_off_when_the_caller_disables_it()
    {
        var exe = FakeEngine(AllGated.Select(s => s[2..]));
        var args = Clearcote.AssembleArgs(Fingerprint.Args(new FingerprintOptions { Fingerprint = "s1", Platform = "windows" }),
            new(), new(), null, null, new[] { "--disable-features=FedCm" }, null, false,
            new Clearcote.EngineExtras(exe, false, true, null, null, ViaPlaywright: true));
        var enabled = args.Where(a => a.StartsWith("--enable-features=", StringComparison.Ordinal))
            .SelectMany(a => a["--enable-features=".Length..].Split(','));
        Assert.DoesNotContain("FedCm", enabled);
        Assert.Contains("FedCm", OnlyDisableFeatures(args));
    }

    [Theory]
    [InlineData("windows")]
    [InlineData("linux")]
    public void Launch_replaces_playwrights_list_without_partitioning(string platform)
    {
        var exe = FakeEngine(AllGated.Select(s => s[2..]));
        var args = Clearcote.AssembleArgs(Fingerprint.Args(new FingerprintOptions { Fingerprint = "s1", Platform = platform }),
            new(), new(), null, null, Array.Empty<string>(), null, false,
            new Clearcote.EngineExtras(exe, false, true, null, null, ViaPlaywright: true));
        var feats = OnlyDisableFeatures(args);
        foreach (var f in new[] { "ThirdPartyStoragePartitioning", "AcceptCHFrame", "HttpsUpgrades", "LazyFrameLoading" })
            Assert.DoesNotContain(f, feats);  // what a page or a server can observe stays as in genuine Chrome
        foreach (var f in new[] { "Translate", "PaintHolding" }) Assert.Contains(f, feats);
        Assert.DoesNotContain("MediaRouter", feats);  // PresentationRequest reconnect message (measured 2026-11-01)
        Assert.Equal(platform == "linux", feats.Contains("WebBluetooth"));
    }

    [Fact]
    public void Override_re_enables_only_what_a_site_can_observe_and_needs_the_exact_switch_to_skip()
    {
        var pw = new[] { "AcceptCHFrame", "LazyFrameLoading", "PaintHolding", "MediaRouter", "ThirdPartyStoragePartitioning", "Translate",
                         "AvoidCorsURLLoaderRestartOnRedirect", "OptimizationHints" };
        // AvoidCorsURLLoaderRestartOnRedirect off sends Sec-Fetch-Storage-Access: active on same-origin
        // requests in cross-site iframes, which genuine Chrome omits (measured 2026-10-28, Chrome 156).
        // OptimizationHints off makes the built-in AI APIs answer "unavailable", where genuine Chrome
        // answers "downloadable" (measured 2026-10-29, Chrome 156). MediaRouter off makes
        // PresentationRequest(["cast:"]).reconnect() reject "Error joining route: No matching route" where
        // genuine Chrome says "Route not found"; fingerprint.com flags it (measured 2026-11-01, r56 + Chrome 156).
        Assert.Equal(new[] { "--disable-features=PaintHolding,Translate" },
            LaunchOpts.PlaywrightFeatureOverrideArgs(null, pw, screenshotSurface: false));
        Assert.Empty(LaunchOpts.PlaywrightFeatureOverrideArgs(new[] { "--disable-features=" + string.Join(",", pw) }, pw, false));
        // Playwright drops only an EXACT match, so a different value still needs the replacement.
        Assert.NotEmpty(LaunchOpts.PlaywrightFeatureOverrideArgs(new[] { "--disable-features=MediaRouter" }, pw, false));
        Assert.Equal(new[] { "--disable-features=PaintHolding", "--enable-features=CDPScreenshotNewSurface" },
            LaunchOpts.PlaywrightFeatureOverrideArgs(null, new[] { "PaintHolding" }, true));
    }

    [Fact]
    public void Dropping_the_disable_switch_keeps_the_screenshot_switch_and_parse_is_robust()
    {
        var pw = new[] { "PaintHolding", "Translate" };
        Assert.Equal(new[] { "--enable-features=CDPScreenshotNewSurface" },
            LaunchOpts.PlaywrightFeatureOverrideArgs(new[] { "--disable-features=PaintHolding,Translate" }, pw, true));
        Assert.Equal(new[] { "--disable-features=PaintHolding,Translate" },
            LaunchOpts.PlaywrightFeatureOverrideArgs(new[] { "--enable-features=CDPScreenshotNewSurface" }, pw, true));
        Assert.Equal(new[] { "MediaRouter", "Translate" }, LaunchOpts.ParsePlaywrightDisabledFeatures(
            "const disabledFeatures = [\n // see ] here\n \"MediaRouter\",\n \"Translate\"\n];"));
        Assert.Null(LaunchOpts.ParsePlaywrightDisabledFeatures("disabledFeatures = [\"SomethingElse\"];"));
        Assert.Null(LaunchOpts.ParsePlaywrightDisabledFeatures("const disabledFeatures2 = [\"MediaRouter\"];"));
    }

    [Fact]
    public void Parses_every_Playwright_release_shape_and_reads_the_installed_driver()
    {
        Assert.Equal(new[] { "AcceptCHFrame", "MediaRouter" }, LaunchOpts.ParsePlaywrightDisabledFeatures(
            "const disabledFeatures = (assistantMode) => [\n  // c\n  \"AcceptCHFrame\",\n  \"MediaRouter\",\n  assistantMode ? \"AutomationControlled\" : \"\"\n].filter(Boolean);"));
        Assert.Equal(new[] { "LazyFrameLoading", "MediaRouter" }, LaunchOpts.ParsePlaywrightDisabledFeatures(
            "['--disable-features=LazyFrameLoading,MediaRouter', '--no-first-run']"));
        Assert.Null(LaunchOpts.ParsePlaywrightDisabledFeatures(""));
        // Drift guard: the driver this test project ships must be readable.
        var installed = LaunchOpts.InstalledPlaywrightDisabledFeatures();
        Assert.NotNull(installed);
        Assert.Contains("MediaRouter", installed!);
    }

    [Fact]
    public void No_copy_of_playwrights_list_for_serve_or_when_the_caller_dropped_it()
    {
        var exe = FakeEngine(AllGated.Select(s => s[2..]));
        var fp = Fingerprint.Args(new FingerprintOptions { Fingerprint = "s1", Platform = "windows" });
        var served = Clearcote.AssembleArgs(fp, new(), new(), null, null, Array.Empty<string>(), null, false,
            new Clearcote.EngineExtras(exe, false, true, null, null, ViaPlaywright: false));
        Assert.DoesNotContain(served, a => a.Contains("PaintHolding") || a.Contains("ThirdPartyStoragePartitioning"));
        var exact = "--disable-features=" + string.Join(",", LaunchOpts.InstalledPlaywrightDisabledFeatures() ?? LaunchOpts.PlaywrightDisabledFeatures);
        var dropped = Clearcote.AssembleArgs(fp, new(), new(), null, null, Array.Empty<string>(), null, false,
            new Clearcote.EngineExtras(exe, false, true, null, null, ViaPlaywright: true, IgnoreDefaultArgs: new[] { exact }));
        Assert.DoesNotContain(dropped, a => a.Contains("PaintHolding"));
    }

    // ── fingerprint pass-through ─────────────────────────────────────────────

    [Theory]
    [InlineData("off")] [InlineData("OFF")] [InlineData("Off")] [InlineData(" off ")]
    public void Recognises_passthrough(string v) => Assert.True(Fingerprint.IsFingerprintPassthrough(v));

    [Theory]
    [InlineData("seed-1")] [InlineData("offline")] [InlineData("0x1")] [InlineData("")] [InlineData("1")] [InlineData(null)]
    // Ordinary seeds, not pass-through: only "off" is.
    [InlineData("0")] [InlineData("no")] [InlineData("false")] [InlineData("disable")] [InlineData("disabled")]
    public void Does_not_treat_as_passthrough(string? v) => Assert.False(Fingerprint.IsFingerprintPassthrough(v));

    [Fact]
    public void Former_passthrough_words_are_plain_seeds_again()
    {
        var args = Fingerprint.Args(new FingerprintOptions { Fingerprint = "0" });
        Assert.Contains("--fingerprint=0", args);
        Assert.DoesNotContain("--fingerprint-passthrough", args);
    }

    [Fact]
    public void Passthrough_emits_no_persona_switches_and_never_fingerprint_off()
    {
        var args = Fingerprint.Args(new FingerprintOptions
        {
            Fingerprint = "off", Platform = "windows", Brand = "Edge", GpuVendor = "X", LightStealth = true, FingerprintVoices = false,
        });
        // The two switches that show the host's own GPU and voices are not persona switches: from engine r51 a
        // pass-through launch still carries a persona token, and the engine serves that token's GPU and voices
        // without them (measured on r60: "GTX 1660 ... OpenGL 4.5.0" and no voices on an RTX 3070 host).
        Assert.Equal(new[] { "--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices" }, args);
        Assert.DoesNotContain(args, a => a.StartsWith("--fingerprint="));
        Assert.Equal(new[] { "--disable-gpu-fingerprint", "--disable-fingerprint-voices" }, Fingerprint.PassthroughHostSwitches);
        foreach (var s in Fingerprint.PassthroughHostSwitches) Assert.Contains(s[2..], PersonaToken.SelectorSwitches);
        // the options that send the same switches under a persona add no second copy
        Assert.Equal(args, Fingerprint.Args(new FingerprintOptions { Fingerprint = "off", DisableGpuFingerprint = true, FingerprintVoices = false }));
    }

    [Fact]
    public void Passthrough_host_switches_go_on_the_command_line_once()
    {
        var fp = new List<string> { "--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices", "--timezone=Europe/Berlin" };
        Assert.Equal(fp, Fingerprint.WithoutCallerRepeats(fp, Array.Empty<string>()));
        Assert.Equal(fp, Fingerprint.WithoutCallerRepeats(fp, null));
        Assert.Equal(new[] { "--fingerprint-passthrough", "--disable-fingerprint-voices", "--timezone=Europe/Berlin" },
            Fingerprint.WithoutCallerRepeats(fp, new[] { "--disable-gpu-fingerprint" }));
        Assert.Equal(new[] { "--fingerprint-passthrough", "--timezone=Europe/Berlin" },
            Fingerprint.WithoutCallerRepeats(fp, new[] { "--disable-fingerprint-voices", "--disable-gpu-fingerprint", "--timezone=UTC", "--fingerprint-passthrough" }));

        var exe = FakeEngine(new[] { "fingerprint-passthrough", "disable-fingerprint-voices", "disable-gpu-fingerprint" });
        var off = Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" });
        foreach (var userArgs in new[] { Array.Empty<string>(), new[] { "--disable-gpu-fingerprint", "--disable-fingerprint-voices" } })
        {
            var args = Clearcote.AssembleArgs(off, new(), new(), null, null, userArgs, null, false,
                new Clearcote.EngineExtras(exe, true, true, null, null));
            foreach (var s in new[] { "--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices" })
                Assert.Single(args, a => a == s);
        }
    }

    [Fact]
    public void Passthrough_keeps_only_explicit_locale_and_network_values()
    {
        Assert.Equal(new[]
        {
            "--fingerprint-passthrough", "--disable-gpu-fingerprint", "--disable-fingerprint-voices",
            "--timezone=Europe/Berlin", "--accept-lang=de-DE,de", "--lang=de", "--webrtc-ip=1.2.3.4",
        }, Fingerprint.Args(new FingerprintOptions
        {
            Fingerprint = "off", Timezone = "Europe/Berlin", AcceptLanguage = "de-DE,de;q=0.9", WebrtcIp = "1.2.3.4",
        }));
        var bare = string.Join(" ", Fingerprint.Args(new FingerprintOptions { Fingerprint = "off" }));
        Assert.DoesNotMatch("accept-lang|timezone|fingerprint-platform|fingerprint-brand", bare);
    }

    // ── voices ───────────────────────────────────────────────────────────────

    [Fact]
    public void FingerprintVoices_false_emits_its_switch_unset_or_true_does_not()
    {
        Assert.Contains("--disable-fingerprint-voices", Fingerprint.Args(new FingerprintOptions { Fingerprint = "s", FingerprintVoices = false }));
        Assert.DoesNotContain("--disable-fingerprint-voices", Fingerprint.Args(new FingerprintOptions { Fingerprint = "s", FingerprintVoices = true }));
        Assert.DoesNotContain("--disable-fingerprint-voices", Fingerprint.Args(new FingerprintOptions { Fingerprint = "s" }));
    }

    // ── release channel ──────────────────────────────────────────────────────

    [Fact]
    public void Release_channel_defaults_to_stable_option_beats_env_and_typos_throw()
    {
        using var s = new Sandbox().Env("CLEARCOTE_RELEASE_CHANNEL", null);
        Assert.Equal(ReleaseChannel.Stable, Download.ResolveReleaseChannel());
        s.Env("CLEARCOTE_RELEASE_CHANNEL", "preview");
        Assert.Equal(ReleaseChannel.Preview, Download.ResolveReleaseChannel());
        Assert.Equal(ReleaseChannel.Stable, Download.ResolveReleaseChannel(ReleaseChannel.Stable));
        Assert.Equal(ReleaseChannel.Preview, Download.ParseReleaseChannel(" Preview "));
        s.Env("CLEARCOTE_RELEASE_CHANNEL", "beta");
        var e = Assert.Throws<ArgumentException>(() => Download.ResolveReleaseChannel());
        Assert.Contains("Unknown release channel 'beta'", e.Message);
        Assert.Throws<ArgumentException>(() => Download.ResolveReleaseChannel((ReleaseChannel)7));
    }

    [Fact]
    public void Channel_preview_is_appended_to_the_pro_url_only_for_preview()
    {
        Assert.Equal("https://x.test/api/v1/download/pro?platform=linux", Download.ProDownloadUrl("https://x.test/", "linux"));
        Assert.Equal("https://x.test/api/v1/download/pro?platform=windows&version=152",
            Download.ProDownloadUrl("https://x.test", "windows", "152", ReleaseChannel.Stable));
        Assert.Equal("https://x.test/api/v1/download/pro?platform=windows&version=152.0.7977.82-r21&channel=preview",
            Download.ProDownloadUrl("https://x.test", "windows", "152.0.7977.82-r21", ReleaseChannel.Preview));
    }

    [Fact]
    public async Task ProEnsureBinary_sends_the_channel_from_the_option_or_env()
    {
        var fake = FakeHandler.Json(HttpStatusCode.OK, "{}");  // no url -> "not available" after the request
        using var s = new Sandbox().Http(fake).Env("CLEARCOTE_RELEASE_CHANNEL", null);
        await Assert.ThrowsAnyAsync<Exception>(() => Download.ProEnsureBinaryAsync("k", new ProDownloadOptions { ApiBase = "http://t.local", ReleaseChannel = ReleaseChannel.Preview, Quiet = true }));
        await Assert.ThrowsAnyAsync<Exception>(() => Download.ProEnsureBinaryAsync("k", new ProDownloadOptions { ApiBase = "http://t.local", Quiet = true }));
        s.Env("CLEARCOTE_RELEASE_CHANNEL", "preview");
        await Assert.ThrowsAnyAsync<Exception>(() => Download.ProEnsureBinaryAsync("k", new ProDownloadOptions { ApiBase = "http://t.local", Quiet = true }));
        s.Env("CLEARCOTE_RELEASE_CHANNEL", "nightly");
        await Assert.ThrowsAsync<ArgumentException>(() => Download.ProEnsureBinaryAsync("k", new ProDownloadOptions { ApiBase = "http://t.local", Quiet = true }));
        var urls = fake.Requests.Select(r => r.RequestUri!.Query).ToList();
        Assert.Equal(3, urls.Count);  // the typo threw before any request
        Assert.EndsWith("&channel=preview", urls[0]);
        Assert.DoesNotContain("channel", urls[1]);
        Assert.EndsWith("&channel=preview", urls[2]);
    }

    [Fact]
    public async Task Channel_is_honoured_on_the_pinned_version_path_too()
    {
        var fake = FakeHandler.Json(HttpStatusCode.OK, "{}");
        using var s = new Sandbox().Http(fake).Env("CLEARCOTE_RELEASE_CHANNEL", null).Env("CLEARCOTE_BINARY", null)
            .Env("CLEARCOTE_BROWSER_VERSION", null).Env("CLEARCOTE_LICENSE_KEY", null);
        s.TempHome();
        // PRO revision pin: straight to the PRO route, which must carry the channel.
        await Assert.ThrowsAnyAsync<Exception>(() => Download.EnsureVersionAsync("r7", "k", "http://t.local", quiet: true, releaseChannel: ReleaseChannel.Preview));
        // Through the launch entry point with a pinned Version and the channel from the env.
        s.Env("CLEARCOTE_RELEASE_CHANNEL", "preview");
        await Assert.ThrowsAnyAsync<Exception>(() => Clearcote.ExecutablePathAsync(new LaunchOptions
        {
            Version = "152.0.7977.82-r21", LicenseKey = "k", LicenseApiBase = "http://t.local", Quiet = true,
        }));
        var queries = fake.Requests.Select(r => r.RequestUri!.Query).ToList();
        Assert.Equal(2, queries.Count);
        Assert.All(queries, q => Assert.EndsWith("&channel=preview", q));
        Assert.Contains("version=r7", queries[0]);
        Assert.Contains("version=152.0.7977.82-r21", queries[1]);

        // A typo is rejected on every download path, before any request — free, pinned or PRO.
        s.Env("CLEARCOTE_RELEASE_CHANNEL", "beta");
        await Assert.ThrowsAsync<ArgumentException>(() => Clearcote.ExecutablePathAsync(new LaunchOptions { Quiet = true }));
        await Assert.ThrowsAsync<ArgumentException>(() => Clearcote.ExecutablePathAsync(new LaunchOptions { Version = "150", Quiet = true }));
        await Assert.ThrowsAsync<ArgumentException>(() => Download.EnsureVersionAsync("r7", "k", "http://t.local", quiet: true));
        Assert.Equal(2, fake.Requests.Count);
    }

    // ── serve as root ────────────────────────────────────────────────────────

    [Fact]
    public void Serve_adds_no_sandbox_only_for_root_on_linux_and_never_twice()
    {
        Assert.True(LaunchOpts.ServeNeedsNoSandbox("linux", 0, Array.Empty<string>()));
        Assert.False(LaunchOpts.ServeNeedsNoSandbox("linux", 1000, Array.Empty<string>()));
        Assert.False(LaunchOpts.ServeNeedsNoSandbox("linux", 0, new[] { "--no-sandbox" }));
        Assert.False(LaunchOpts.ServeNeedsNoSandbox("windows", null, Array.Empty<string>()));
        if (!Native.IsWindows) Assert.NotNull(LaunchOpts.EffectiveUid());
    }

    [Fact]
    public void ServeSandboxRetry_OnlyWhenLinuxSaysTheSandboxFailed()
    {
        const string suid = "The SUID sandbox helper binary was found, but is not configured correctly.";
        var none = Array.Empty<string>();
        Assert.True(LaunchOpts.ServeSandboxRetry("linux", none, suid));
        Assert.True(LaunchOpts.ServeSandboxRetry("linux", none, "No usable sandbox! Update your kernel"));
        Assert.True(LaunchOpts.ServeSandboxRetry("linux", none, "Failed to move to new namespace: errno = 1"));
        Assert.False(LaunchOpts.ServeSandboxRetry("linux", none, "error while loading shared libraries: libnss3.so"));
        Assert.False(LaunchOpts.ServeSandboxRetry("linux", none, ""));
        Assert.False(LaunchOpts.ServeSandboxRetry("linux", new[] { "--no-sandbox" }, suid));
        Assert.False(LaunchOpts.ServeSandboxRetry("windows", none, suid));
        Assert.False(LaunchOpts.ServeSandboxRetry("macos", none, suid));
    }

    [Fact]
    public void ServeExitMessage_NamesTheExitAndTheLastLines()
    {
        var msg = ServeStderrTail.ExitMessage(1, "127.0.0.1", 9222, "a\nb\nchrome: libnss3.so");
        Assert.Contains("exited with code 1", msg);
        Assert.EndsWith("libnss3.so", msg);
        Assert.DoesNotContain("did not come up", msg);
        Assert.EndsWith("(it printed nothing)", ServeStderrTail.ExitMessage(1, "127.0.0.1", 9222, ""));
    }

    // ── serve: the "unsupported command-line flag" infobar ───────────────────

    [Fact]
    public void Serve_headless_always_disables_infobars_and_never_twice()
    {
        Assert.Equal(new[] { "--disable-infobars" }, LaunchOpts.ServeInfobarArgs(true, Array.Empty<string>()));
        Assert.Equal(new[] { "--disable-infobars" }, LaunchOpts.ServeInfobarArgs(true, new[] { "--no-sandbox" }));
        Assert.Empty(LaunchOpts.ServeInfobarArgs(true, new[] { "--disable-infobars" }));
    }

    [Fact]
    public void Serve_headed_adds_test_type_only_with_no_sandbox_and_never_twice()
    {
        Assert.Empty(LaunchOpts.ServeInfobarArgs(false, Array.Empty<string>()));
        Assert.Empty(LaunchOpts.ServeInfobarArgs(false, new[] { "--ignore-certificate-errors" }));
        Assert.Equal(new[] { "--test-type" }, LaunchOpts.ServeInfobarArgs(false, new[] { "--no-sandbox" }));
        Assert.Empty(LaunchOpts.ServeInfobarArgs(false, new[] { "--no-sandbox", "--test-type=browser" }));
    }

    // ── software WebGPU under a desktop claim (engine r47+, pro-r47-04) ─────────────────────────────

    [Fact]
    public void EngineRevision_reads_the_PRO_tag_from_the_path()
    {
        Assert.Equal(47, LaunchOpts.EngineRevision("/home/u/.clearcote/pro-155.0.8059.39-r47/chrome"));
        Assert.Equal(46, LaunchOpts.EngineRevision(@"C:\Users\u\.clearcote\pro-155.0.8059.39-r46\chrome.exe"));
        Assert.Equal(48, LaunchOpts.EngineRevision("/Users/u/.clearcote/pro-155.0.8059.39-r48/Chromium.app/Contents/MacOS/Chromium"));
        Assert.Equal(47, LaunchOpts.EngineRevision("/x/other-r3/pro-155.0.8059.39-r47/chrome"));   // the deepest component wins
        Assert.Null(LaunchOpts.EngineRevision("/opt/clearcote/chrome"));   // a binary the caller named: no revision there
        Assert.Null(LaunchOpts.EngineRevision(""));
        Assert.Null(LaunchOpts.EngineRevision(null));
    }

    [Fact]
    public void SoftwareWebgpuArgs_only_for_an_engine_that_can_dress_the_adapter()
    {
        var three = new[] { "--use-webgpu-adapter=swiftshader", "--enable-unsafe-webgpu", "--enable-unsafe-swiftshader" };
        const string r47 = "/x/pro-155.0.8059.39-r47/chrome";
        const string r46 = "/x/pro-155.0.8059.39-r46/chrome";
        Assert.Equal(three, LaunchOpts.SoftwareWebgpuSwitches);
        Assert.Equal(three, LaunchOpts.SoftwareWebgpuArgs(r47, "windows", "linux"));
        Assert.Equal(three, LaunchOpts.SoftwareWebgpuArgs(r47, "macos", "linux"));
        Assert.Equal(three, LaunchOpts.SoftwareWebgpuArgs(r47, "Windows ", "linux"));
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(r46, "windows", "linux"));   // r46: a raw SwiftShader adapter would show
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs("/opt/cc/chrome", "windows", "linux"));   // no revision, no marker switch
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(r47, "linux", "linux"));   // a Linux claim renders through Mesa
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(r47, null, "linux"));   // pass-through: no persona
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(r47, "windows", "windows"));
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(r47, "windows", "macos"));
        // the r48 marker switch stands in for the revision
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(FakeEngine(new[] { "fingerprint-platform" }), "windows", "linux"));
        Assert.Equal(three, LaunchOpts.SoftwareWebgpuArgs(FakeEngine(new[] { "fingerprint-software-webgpu" }), "windows", "linux"));
        // never a switch twice
        Assert.Equal(three[..2], LaunchOpts.SoftwareWebgpuArgs(r47, "windows", "linux", new[] { "--enable-unsafe-swiftshader" }));
        Assert.Empty(LaunchOpts.SoftwareWebgpuArgs(r47, "windows", "linux", three));
        // Playwright's own --enable-unsafe-swiftshader reaches the line only when the launch keeps it
        Assert.False(LaunchOpts.PlaywrightKeepsUnsafeSwiftshader(null));   // the SDK's default strip
        Assert.True(LaunchOpts.PlaywrightKeepsUnsafeSwiftshader(new[] { "--enable-automation" }));
        Assert.False(LaunchOpts.PlaywrightKeepsUnsafeSwiftshader(new[] { "--enable-automation", "--enable-unsafe-swiftshader" }));
    }
}
