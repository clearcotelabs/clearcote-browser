using Microsoft.Playwright;

namespace Clearcote;

/// Options for <see cref="Clearcote.LaunchAsync"/> / <see cref="Clearcote.LaunchPersistentContextAsync"/>.
/// Combines the persona (<see cref="FingerprintOptions"/>), the license options, binary-resolution
/// options, and the Playwright pass-through knobs the SDK understands.
public partial class LaunchOptions : FingerprintOptions
{
    // ── license (opt-in PRO) ─────────────────────────────────────────────────
    /// License key ("cc_lic_..."). Resolved from this &gt; CLEARCOTE_LICENSE_KEY env &gt; ~/.clearcote/license.key.
    public string? LicenseKey { get; set; }
    /// License backend base URL, used alone for every licence call (default: CLEARCOTE_LICENSE_API env; else the
    /// lease calls use CLEARCOTE_LEASE_API env or lease.clearcotelabs.com, with www.clearcotelabs.com as its fallback,
    /// and the PRO download uses www.clearcotelabs.com).
    public string? LicenseApiBase { get; set; }
    /// Send the licence calls (lease checkout / heartbeat / check-in) through <see cref="Proxy"/>
    /// instead of directly from this machine. Off by default. Null = CLEARCOTE_LICENSE_THROUGH_PROXY.
    /// No effect without a proxy.
    public bool? LicenseThroughProxy { get; set; }
    /// Offline mode: path to an Offline Key file (Platform Licence). Null = CLEARCOTE_OFFLINE_KEY. No licence
    /// calls and no download are made; set <see cref="ExecutablePath"/> (or CLEARCOTE_BINARY) to the offline
    /// bundle's PRO binary. See <see cref="Offline"/>.
    public string? OfflineKey { get; set; }
    /// PRO release channel. <c>Preview</c> selects the newest build for
    /// this platform (a newer preview when one exists, otherwise stable). An exact <see cref="Version"/>
    /// pin overrides it. Null = CLEARCOTE_RELEASE_CHANNEL ("stable" | "preview"; anything else throws),
    /// else stable.
    public ReleaseChannel? ReleaseChannel { get; set; }

    // ── geoip ────────────────────────────────────────────────────────────────
    /// On by default (since 0.66.0): fill unset Timezone / AcceptLanguage / Location / WebrtcIp from the
    /// region of the egress IP, looked up THROUGH <see cref="Proxy"/> (HTTP or SOCKS5), or this machine's own
    /// public IP when no proxy is set.
    /// <list type="bullet">
    /// <item><c>null</c> (unset, the default): the lookup runs within 10 s (CLEARCOTE_GEOIP_TIMEOUT_SECONDS when
    /// set) and is skipped when all four fields are set already; a no-proxy answer is reused in-process for 10
    /// minutes. A lookup that fails warns once on stderr and launches without filling anything. An open-build
    /// launch (no licence) through a proxy keeps no WebRTC IP from this default lookup: the open build would
    /// send WebRTC UDP outside the proxy. CLEARCOTE_GEOIP=0/false/no/off turns the default off.</item>
    /// <item><c>true</c>: always looked up (bounded by CLEARCOTE_GEOIP_TIMEOUT_SECONDS, default 20) and fails
    /// closed with <see cref="GeoipException"/> before any browser starts, unless both Timezone and
    /// AcceptLanguage were set explicitly (then it warns and launches). CLEARCOTE_GEOIP=0 does not turn it off.</item>
    /// <item><c>false</c>: no lookup.</item>
    /// </list>
    public bool? Geoip { get; set; }

    // ── saved persona / profile "auto" (local launches) ──────────────────────
    /// A saved persona (<see cref="global::Clearcote.Profile"/>): a name (under CLEARCOTE_PROFILE_DIR), a path, or a
    /// Profile instance. Its saved options fill every option left unset here (explicit options win). The Node SDK's
    /// <c>profile</c> option; a separate property because <see cref="Profile"/> is the cloud's cookie store.
    ///
    /// <para><c>"auto"</c> is special: instead of a saved option set, it resolves a REAL CAPTURED FINGERPRINT for this
    /// machine — the licensed profile service first, a local imported directory as backup — and applies it as
    /// <see cref="FingerprintOptions.FingerprintProfile"/> with NO seed. With no <c>--fingerprint</c> the farbling
    /// machinery never engages and canvas/WebGL/audio readbacks are byte-identical to an unmodified browser, which is
    /// why the profile path survives strict anti-bot scoring where a synthetic seed does not. It may launch the engine
    /// once, headless and with no persona, to measure this host's GPU and display (cached per binary for 30 days). An
    /// engine before 150 cannot apply a profile: it gets a stable seed persona instead, with a note. Tune it with
    /// <see cref="ProfileSelect"/>. <c>Profile = "auto"</c> means the same on a local launch.</para>
    ///
    /// <para>Local launches only: a cloud or Docker launch refuses it.</para>
    public LocalProfile? LocalProfile { get; set; }
    /// Selection + source options for <c>LocalProfile = "auto"</c> (see <see cref="ProfileAuto"/>).
    public AutoOptions? ProfileSelect { get; set; }

    // ── engine behaviour switches (engine 152 r22+; dropped with a warning on older engines) ──
    /// Third-party cookies. Allowed by default (null or true), as in stock Chrome: embedded
    /// reCAPTCHA, SSO sign-in and payment challenges rely on them. <c>false</c> blocks them. Since
    /// 0.45.0; before that they were blocked unless this was true, because the de-Googled base blocks
    /// them (engine 152 r22 to r35; from 154 r36 the engine allows them on its own). An engine before
    /// 152 r22 always blocks them.
    public bool? AllowThirdPartyCookies { get; set; }
    /// Hide proxy use from origins and pages: send <c>Connection</c> instead of
    /// <c>Proxy-Connection</c> on plain-HTTP requests through an HTTP proxy, and report proxied
    /// connection timing like a reused connection. Requires <see cref="Proxy"/>.
    public bool? TransparentProxy { get; set; }
    /// Chromium's own DevTools Runtime behaviour (engine r32+, <c>--disable-runtime-suppression</c>): Playwright's
    /// Console and PageError events, SetContentAsync, and ExposeFunctionAsync / ExposeBindingAsync after a
    /// navigation work as in stock Chromium.
    ///
    /// <para>Off by default, because pages can observe some of the restored behaviour. Null follows
    /// CLEARCOTE_STOCK_RUNTIME (1/true/yes/on); an explicit value wins over it. An engine without the switch
    /// launches without it, with one warning per process. Local and Docker launches only: a cloud launch says once
    /// that it was not applied. A normal browser argument, never part of the persona payload.</para>
    public bool? StockRuntime { get; set; }
    /// Runtime.addBinding bindings across navigations (engine r54+, <c>--enable-runtime-bindings</c>): only the
    /// bindings part of <see cref="StockRuntime"/>, so Playwright's ExposeFunctionAsync / ExposeBindingAsync (and any
    /// CDP <c>Runtime.addBinding</c>) keep working after GotoAsync or a reload, while console events stay suppressed.
    ///
    /// <para>Off by default. A launch that adds no binding looks the same to a page; one that does shows the page that
    /// binding's global, as Chrome does. Null follows CLEARCOTE_RUNTIME_BINDINGS (1/true/yes/on); an explicit value
    /// wins over it. An engine without the switch launches without it, with one warning per process; next to
    /// StockRuntime it is not passed (that already restores bindings). Local and Docker launches only: a cloud launch
    /// says once that it was not applied. A normal browser argument, never part of the persona payload.</para>
    public bool? RuntimeBindings { get; set; }
    /// Google's Widevine CDM, so DRM/EME works (<c>requestMediaKeySystemAccess('com.widevine.alpha')</c>
    /// resolves) and the EME surface matches a real Chrome instead of being a no-Widevine tell.
    ///
    /// <para>Null (the default) follows CLEARCOTE_WIDEVINE (1/true/yes/on: on, 0/false/no/off: off); otherwise it is
    /// ON for a licensed launch (a licence key resolved: the PRO build, which claims the Google Chrome brand) on an
    /// engine with <c>--widevine-cdm-path</c> (r32+), since 0.48.0, and off for a free one. The CDM is downloaded from
    /// Google's component server on first use and cached (CLEARCOTE_WIDEVINE_DIR, else ~/.clearcote/WidevineCdm); later
    /// launches use the cache with no network. When the first download cannot be had within
    /// CLEARCOTE_WIDEVINE_TIMEOUT_SECONDS (default 15) the launch goes on without it and warns once. False turns it off;
    /// true turns it on for any launch, and a persistent context also gets it seeded into its profile (for an engine
    /// without the switch). An explicit value wins over the environment. Local launches only: a hosted browser loads
    /// its own (false is accepted, and ignored, by cloud and Docker launches; true is refused there). See
    /// <see cref="global::Clearcote.Widevine"/>.</para>
    public bool? Widevine { get; set; }
    /// Chrome's certificate revocation list (CRLSet), which the engine never downloads, so revoked or distrusted
    /// CA keys stay trusted without it. OPT-IN, persistent and ephemeral-profile launches only.
    ///
    /// <para>True seeds the current CRLSet into the profile (fetched from Google's component updater on first use,
    /// cached in CLEARCOTE_CRLSET_DIR, else ~/.clearcote/crlset, refreshed every 6 h) and the launch waits, a few
    /// seconds, until the engine has it live. False turns it off. Null (the default) follows CLEARCOTE_CRLSET
    /// (1/true/on/yes: on, nowait: on without waiting, anything else: off). Never fails a launch: a problem is
    /// said once on stderr and the launch goes on. See <see cref="global::Clearcote.Crlset"/>.</para>
    public bool? Crlset { get; set; }
    /// Seed this CRLSet (a crl-set file, or a component directory such as Chrome's CertificateRevocation) instead
    /// of the cached one; turns the CRLSet on unless <see cref="Crlset"/> is false.
    public string? CrlsetPath { get; set; }
    /// True: seed the CRLSet without waiting for it (live once the first tab has been idle for a moment); turns the
    /// CRLSet on unless <see cref="Crlset"/> is false.
    public bool? CrlsetNoWait { get; set; }
    /// The longest the launch waits for the CRLSet to be live, in seconds. Null = CLEARCOTE_CRLSET_TIMEOUT, else 15.
    public double? CrlsetTimeout { get; set; }

    // ── binary resolution ────────────────────────────────────────────────────
    /// Explicit chrome binary path (wins over everything, incl. CLEARCOTE_BINARY and the auto-download).
    public string? ExecutablePath { get; set; }
    /// Override the download cache dir.
    public string? CacheDir { get; set; }
    /// Resolve + download the LATEST GitHub release instead of the pinned one (free build only).
    public bool? AutoUpdate { get; set; }
    /// Select a specific browser build from the catalog: a bare major ("150"), an exact version
    /// ("150.0.7871.115"), or "latest". Validated before download; PRO-tier versions need a license.
    /// Pin a specific PRO rebuild with "150.0.7871.114-r7" (or bare "r7"), which also needs a license.
    /// Also set via CLEARCOTE_BROWSER_VERSION.
    public string? Version { get; set; }
    /// Suppress SDK progress/warning logging.
    public bool Quiet { get; set; }

    // ── Playwright pass-through / SDK arg knobs ──────────────────────────────
    /// Headless mode. Null = Playwright default (headless). Set false for a headed window.
    public bool? Headless { get; set; }
    /// Proxy. Credentials go to the engine's own switches (SOCKS5 always; http(s) on an engine with
    /// --proxy-auth, r19+), and Playwright's request API (context.APIRequest / page.APIRequest) then reaches
    /// the proxy through a local credential-less forwarder (see RequestProxy). QUIC is disabled when a proxy is set.
    public ProxyOptions? Proxy { get; set; }
    /// Extra Chromium args appended last (after the SDK's persona + default args).
    public IReadOnlyList<string>? Args { get; set; }
    /// Unpacked extension dirs (--load-extension + --disable-extensions-except).
    public IReadOnlyList<string>? Extensions { get; set; }
    /// Set true to DISABLE the Privacy-Sandbox features (Topics/FLEDGE/Shared Storage/Fenced Frames).
    /// Default false since 0.23.0: real Google Chrome ships all of them, and the default persona
    /// claims to be Google Chrome, so disabling them was a coherence tell rather than a privacy win.
    /// Set true only when the persona genuinely is de-Googled Chromium.
    public bool? DisablePrivacySandbox { get; set; }
    /// Environment variables for the browser process (the SDK adds CLEARCOTE_RUN_TOKEN when licensed).
    public IDictionary<string, string>? Env { get; set; }

    /// Report ANGLE's translated shader in this dialect for
    /// <c>WEBGL_debug_shaders.getTranslatedShaderSource()</c>. Only "hlsl" is understood.
    ///
    /// <para>Makes a Windows persona on a Linux host report HLSL, matching the Direct3D renderer
    /// string it already advertises — without it the Vulkan backend answers with SPIR-V and the two
    /// values contradict each other. Rendering is unaffected.</para>
    ///
    /// <para>ON by default for a Windows claim on a non-Windows host (since 0.39.0); set "off" to
    /// turn it off. A shader the HLSL translator rejects falls back to the backend's own output, the
    /// state every launch was in before. Needs a PRO engine 151 r15+; older engines ignore it.</para>
    public string? ShaderDialect { get; set; }
    /// Linux: directories of your own fonts, typically a copy of a Windows machine's Fonts folder.
    ///
    /// <para>The bundled fonts are self-contained, so fonts installed on the host are otherwise invisible
    /// to the browser. These are listed ahead of the bundle, and every family they provide renders as
    /// itself instead of its metric-compatible lookalike (Arial instead of Arimo, Segoe UI instead of
    /// Selawik, ...); the CSS generics follow (sans-serif -> Arial, system-ui -> Segoe UI, ...). Added to the
    /// CLEARCOTE_FONT_DIRS environment variable. A path that is not a directory throws. Ignored on Windows
    /// and macOS, which have their own fonts.</para>
    public IReadOnlyList<string>? FontDirs { get; set; }
    /// Relay WebRTC's UDP through the SOCKS5 proxy using UDP ASSOCIATE, instead of letting it
    /// egress on the host's own path.
    ///
    /// <para>By default clearcote denies non-proxied UDP, which keeps UDP from leaking around the
    /// proxy but also means peer connections that need UDP never establish — stock Chromium cannot
    /// proxy a datagram. Turn this on to get working UDP that still leaves from the proxy's
    /// address.</para>
    ///
    /// <para>Applies only to a socks5:// proxy; ignored otherwise. Needs a PRO engine 151 r17+, and
    /// a proxy that actually permits the ASSOCIATE command.</para>
    public bool Socks5Udp { get; set; }
    /// Use a proxy per context: keeps this machine's IP out of WebRTC, which gives no address then, so each
    /// <c>NewContextAsync(new() { Proxy = ... })</c> can run on its own proxy.
    ///
    /// <para>Without it such a call on a browser launched without a proxy throws, because WebRTC would show this
    /// machine's own IP in that context too. Timezone and language stay the launch's: set TimezoneId and Locale
    /// per context. With ServeAsync it does the same for WebRTC.</para>
    public bool ProxyPerContext { get; set; }
    /// Keep the HTTP disk cache (scripts, styles, images) in this folder across runs, while the profile itself
    /// stays fresh: cookies and storage are new every run, only cached files carry over, so a site's assets come
    /// from disk instead of through the proxy again (measured: about 8 MB of proxy traffic per run down to about
    /// 0.4 MB on script-heavy pages).
    ///
    /// <para>Browsers running at the same time each get their own slot inside the folder (<c>slot-0</c>,
    /// <c>slot-1</c>, ...), because Chromium lets only one browser use a cache at once. Node and Python use the
    /// same layout, so the three SDKs can share one folder.</para>
    ///
    /// <para>Only share a folder between runs that may look like the same visitor: a site can link two sessions
    /// through what they have cached. Use one folder per identity (persona, proxy, account) when that matters.
    /// Needs a profile: use <see cref="Clearcote.LaunchEphemeralProfileAsync"/> (a fresh profile per run),
    /// <see cref="Clearcote.LaunchPersistentContextAsync(string, LaunchOptions?)"/> or <see cref="Clearcote.ServeAsync"/>;
    /// <see cref="Clearcote.LaunchAsync"/> starts without one (its cache stays in memory) and throws.
    /// Local launches only; a cloud or Docker launch refuses it. Combining it with your own
    /// <c>--disk-cache-dir</c> in <see cref="Args"/> throws.</para>
    public string? HttpCacheDir { get; set; }
    /// Keep the persona switches (the seed, every persona override, proxy credentials, the
    /// canvas-bridge token) off the browser's command line, which any local user can read, on an engine
    /// that implements <c>--persona-from-env</c> (engine patch 1021): they travel in the
    /// CLEARCOTE_PERSONA_ARGS environment variable instead.
    ///
    /// <para>Null = on unless CLEARCOTE_PERSONA_ENV is 0/false/off/no; an explicit value wins over it.
    /// An engine without the switch, a persona too large for the variable, or Args that already carry
    /// <c>--persona-from-env</c> or <c>--disable-persona-env-transport</c> keep the command line as
    /// before. An SDK option only: it never reaches Playwright. A Docker launch hands it to the image's
    /// entrypoint, which does the same for the container's browser.</para>
    public bool? PersonaEnv { get; set; }
    /// Browser channel (e.g. "chrome") passed to Playwright, if any.
    public string? Channel { get; set; }
    /// Slow down operations by N ms (Playwright slowMo).
    public float? SlowMo { get; set; }
    /// Playwright timeout in ms (0 = no limit). For a local launch, how long to wait for the browser
    /// to start (Playwright's default 30 000); for a cloud launch, how long to wait for the connect
    /// (default 120 000 there: the hosted browser starts as you connect).
    public float? Timeout { get; set; }
    /// Override the default strip of Playwright's <c>--enable-automation</c>,
    /// <c>--enable-unsafe-swiftshader</c>, <c>--hide-scrollbars</c> and <c>--disable-popup-blocking</c> (Playwright ignoreDefaultArgs). See <see cref="LaunchOpts.DefaultIgnoredArgs"/>.
    public IReadOnlyList<string>? IgnoreDefaultArgs { get; set; }
    /// Emulated viewport for the context. Leave unset to take the SDK's default: NoViewport when
    /// headed or when a persona owns the screen, otherwise a screen-fitted viewport (see
    /// <see cref="Geometry"/>). Setting either this or <see cref="ScreenSize"/> turns the default off
    /// entirely and passes both through as given.
    public ViewportSize? ViewportSize { get; set; }
    /// Emulated screen size (CDP screenWidth/screenHeight) for the context. See
    /// <see cref="ViewportSize"/> for how it interacts with the SDK default.
    public ScreenSize? ScreenSize { get; set; }
    /// The <c>prefers-color-scheme</c> Playwright emulates in the context. Leave unset to take the
    /// SDK's default: no emulation (<see cref="Microsoft.Playwright.ColorScheme.Null"/>) on an engine
    /// that picks the colour scheme from the persona (r32+), so the page, <c>matchMedia</c> and the
    /// <c>Sec-CH-Prefers-Color-Scheme</c> header agree; Playwright's own default (light) on an older
    /// engine. Applies to the persistent and ephemeral-profile launches.
    public ColorScheme? ColorScheme { get; set; }

    // ── profile portability + the rest of Playwright's launch options ─────────
    // Local launches only: a cloud or Docker launch refuses them by name.

    /// Keep the cookie encryption key in the profile, so the user data directory is portable between
    /// machines (<c>--portable-profile</c>). Opt-in: the cookie database is then effectively unencrypted at rest.
    public bool? PortableProfile { get; set; }
    /// Derive the profile encryption key from this secret instead (<c>--profile-encryption-key</c>), writing
    /// nothing to disk. Preferred when the profile is synced to shared storage; wins over <see cref="PortableProfile"/>.
    public string? EncryptionKey { get; set; }
    /// The rest of Playwright's launch options for <see cref="Clearcote.LaunchAsync"/> (ChromiumSandbox,
    /// DownloadsPath, TracesDir, HandleSIGINT/SIGTERM/SIGHUP, IgnoreAllDefaultArgs, ...). Copied, then the SDK
    /// fills its own fields on the copy. The fields this class already has (ExecutablePath, Args, Env, Headless,
    /// Channel, SlowMo, Timeout, IgnoreDefaultArgs, Proxy) must be set here instead: setting one on this object
    /// throws, naming it. Devtools = true gets the same warning as <c>--auto-open-devtools-for-tabs</c>.
    public BrowserTypeLaunchOptions? PlaywrightLaunchOptions { get; set; }
    /// The rest of Playwright's persistent-context options for <see cref="Clearcote.LaunchPersistentContextAsync(string, LaunchOptions?)"/>
    /// and <see cref="Clearcote.LaunchEphemeralProfileAsync"/> (Locale, UserAgent, Geolocation, Permissions,
    /// RecordVideoDir, IgnoreHTTPSErrors, AcceptDownloads, ExtraHTTPHeaders, ChromiumSandbox, DownloadsPath, ...).
    /// Copied, then the SDK fills its own fields on the copy. The fields this class already has (those of
    /// <see cref="PlaywrightLaunchOptions"/>, plus ViewportSize, ScreenSize and ColorScheme) must be set here
    /// instead: setting one on this object throws, naming it. A UserAgent gets the custom-user-agent warning:
    /// it replaces only the User-Agent string, not the rest of the persona.
    public BrowserTypeLaunchPersistentContextOptions? PlaywrightContextOptions { get; set; }

    // ── humanize (local, Docker and cloud launches; an SDK option, never sent to the browser) ──
    /// Attach a motor persona to every page the launch makes: each page of the browser or context, every page a
    /// new context opens, and every popup (window.open, target=_blank), seeded from <see cref="FingerprintOptions.Fingerprint"/>
    /// so an identity moves the same way on every launch and in every SDK (no fingerprint: a random persona per
    /// launch). The .NET input methods stay explicit (<c>HumanClickAsync</c> beside <c>ClickAsync</c>, see
    /// <see cref="global::Clearcote.Humanize"/>); this gives them the identity's persona and <see cref="HumanizeOptions"/>.
    /// True turns it on, false off. Null: off for a local or Docker launch, on for a cloud launch (where the SDK
    /// humanizes and the hosted browser's own mouse humanizer is switched off: <c>humanize: false</c> in the session).
    /// Python/Node <c>humanize=</c>.
    public bool? Humanize { get; set; }
    /// The humanize options every page is attached with (preset, strict, engine, ambient, ...); setting it turns
    /// <see cref="Humanize"/> on unless that is false. A bad value throws before anything starts. A cloud launch also
    /// sends them as the session's <c>humanizeOptions</c>.
    public HumanizeOptions? HumanizeOptions { get; set; }
    /// Show a red cursor dot that follows the pointer on every page (a visualization: <see cref="global::Clearcote.Humanize.CursorOverlay"/>).
    /// Python <c>show_cursor</c>, Node <c>showCursor</c>.
    public bool? ShowCursor { get; set; }

    // ── Intel Mac: the Clearcote Docker image ────────────────────────────────
    // The native macOS builds (PRO with a licence key, the open pin without) are Apple Silicon only, so
    // LaunchAsync on an Intel Mac runs the Clearcote Docker image and connects to it (see Clearcote.LaunchAsync).

    /// Run Clearcote in its Docker image. Null: on an Intel Mac, unless ExecutablePath / CLEARCOTE_BINARY names
    /// a binary (an Apple Silicon Mac runs a native build); CLEARCOTE_DOCKER=0/1 decides when this is null.
    /// False turns it off; true uses the image on any OS.
    public bool? Docker { get; set; }
    /// The image to run. Default CLEARCOTE_DOCKER_IMAGE, else teamflatearth/clearcote:sdk-&lt;SDK version&gt;.
    public string? DockerImage { get; set; }

    // ── local or cloud ───────────────────────────────────────────────────────
    // A cloud launch takes the persona options that also exist for a hosted browser (Fingerprint,
    // Platform, Brand, Timezone, AcceptLanguage, LightStealth, Geoip, Headless, Proxy, Version) plus the
    // ones below, and refuses every option only a browser on this machine can take, naming it. A local
    // launch ignores everything in this section, so code that always sets ApiKey switches with nothing
    // but Cloud (or CLEARCOTE_CLOUD).

    /// True runs the browser on Clearcote's servers and returns the same Playwright types. Null follows
    /// CLEARCOTE_CLOUD (1, true or yes means cloud); an explicit value always wins over it.
    public bool? Cloud { get; set; }
    /// A configured <see cref="global::Clearcote.Cloud"/> client to launch with (implies cloud unless
    /// <see cref="Cloud"/> is false). Otherwise one is made from <see cref="ApiKey"/> / <see cref="ApiUrl"/>.
    public Cloud? CloudClient { get; set; }
    /// Cloud API key; defaults to CLEARCOTE_API_KEY.
    public string? ApiKey { get; set; }
    /// Cloud API base URL; defaults to CLEARCOTE_API_URL, then https://www.clearcotelabs.com.
    public string? ApiUrl { get; set; }
    /// Cloud: a stable device label; the same identity gets the same device on every session.
    public string? Identity { get; set; }
    /// Cloud: the exit country of the included residential connection (ISO code, e.g. "us").
    public string? Country { get; set; }
    /// Cloud: the exit region within <see cref="Country"/>.
    public string? State { get; set; }
    /// Cloud: the exit city within <see cref="Country"/>.
    public string? City { get; set; }
    /// Cloud: keep the same exit IP across sessions that share this label.
    public string? ProxySession { get; set; }
    /// Cloud: the longest the session may run, in seconds.
    public int? TimeoutSec { get; set; }
    /// Cloud: end the session after this many seconds without a client.
    public int? IdleTimeoutSec { get; set; }
    /// Cloud: stop the session once it has used this much traffic.
    public double? MaxGb { get; set; }
    /// Cloud: a named cookie store on the server. A name loads it; <c>Persist = true</c> also saves it
    /// back when the session ends (LaunchPersistentContextAsync does that by default). A local launch ignores it,
    /// except <c>"auto"</c>, which there means <c>LocalProfile = "auto"</c> (a saved persona is <see cref="LocalProfile"/>).
    public CloudProfile? Profile { get; set; }
    /// Cloud: the page the session opens on.
    public string? Url { get; set; }
    /// Cloud: block ads and trackers on the hosted browser.
    public bool? Adblock { get; set; }
    /// Cloud: drag slide-to-verify challenges automatically (the server's default is on); false turns it off.
    public bool? SolveSliders { get; set; }
    /// Cloud: click "verify you are human" checkboxes automatically (the server's default is on); false turns it off.
    public bool? SolveCheckboxes { get; set; }
    /// Cloud: hold "press and hold" verification buttons automatically (the server's default is on); false turns it off.
    public bool? SolvePressHold { get; set; }
    /// Cloud: the challenge service (default off): <c>true</c>, or what it may do (categories, sites, your key
    /// or ours, report mode, maxSolves, maxSpendEur).
    public CloudChallengeService? ChallengeService { get; set; }
    /// Cloud: keep the session running after this client disconnects; stop it with
    /// <c>cloud.Browsers.StopAsync(id)</c>.
    public bool? KeepAlive { get; set; }
    /// Cloud: record the session (see <c>cloud.Browsers.DownloadRecordingAsync</c>).
    public bool? Record { get; set; }
    /// Cloud: a free-text note shown with the session in the dashboard and in Browsers.ListAsync.
    public string? Note { get; set; }
    /// Cloud: run on this worker.
    public string? Worker { get; set; }
}

/// Options for <see cref="Clearcote.ServeAsync"/> — a standing, stealthy CDP endpoint.
public class ServeOptions : LaunchOptions
{
    /// CDP port. Default: a free ephemeral port.
    public int? Port { get; set; }
    /// Bind address. Default "127.0.0.1".
    public string? Host { get; set; }
    /// --remote-allow-origins value. Default: loopback origins only.
    public string? AllowOrigins { get; set; }
    /// Profile dir. Default: a fresh temp dir, removed on close.
    public string? UserDataDir { get; set; }
    /// How long to wait for the CDP endpoint to come up, in ms. Default 30000.
    public int ReadyTimeoutMs { get; set; } = 30000;
    /// Headless: the outer window size in CSS px (100-10000), clamped to the display's work area so
    /// the window can never be larger than its screen. Default: the whole work area (a maximized
    /// window). Ignored when headed, and when Args carries a window or display switch (the caller then
    /// owns geometry).
    public ViewportSize? WindowSize { get; set; }
}
