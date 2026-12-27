using Xunit;

namespace Clearcote.Tests;

// Version selector: LaunchAsync(new(){ Version = "150" }) resolves against the catalog, VALIDATING the
// build exists (and is reachable for its tier) BEFORE downloading — so a bad request fails fast with a
// helpful message instead of getting stuck. Deterministic: uses the pure ResolveFromCatalog (no I/O).
public class VersionTests
{
    private static Catalog TestCatalog() => new()
    {
        Schema = 1,
        Builds = new List<CatalogBuild>
        {
            new()
            {
                Major = 149, Version = "149.0.7827.114", Tier = "free", Tag = "v0.1.0-pre.22",
                Platforms = new Dictionary<string, CatalogPlatform>
                {
                    ["windows"] = new() { Asset = "cc-149-win.zip", Url = "https://x/cc-149-win.zip", Sha256 = new string('a', 64), Archive = "zip", Binary = "chrome.exe" },
                    ["linux"] = new() { Asset = "cc-149-linux.tar.xz", Url = "https://x/cc-149-linux.tar.xz", Sha256 = new string('b', 64), Archive = "tar.xz", Binary = "chrome" },
                },
            },
            new()
            {
                Major = 150, Version = "150.0.7871.115", Tier = "pro", Tag = "pro-150.0.7871.115",
                Platforms = new Dictionary<string, CatalogPlatform>
                {
                    ["windows"] = new() { Archive = "zip", Binary = "chrome.exe" },
                    ["linux"] = new() { Archive = "tar.xz", Binary = "chrome" },
                },
            },
        },
    };

    [Fact]
    public void Free_major_resolves_without_license()
    {
        var plan = Download.ResolveFromCatalog(TestCatalog(), "149", hasLicense: false);
        Assert.Equal("free", plan.Kind);
        Assert.Equal("149.0.7827.114", plan.Rel!.Version);
        Assert.False(string.IsNullOrEmpty(plan.Rel.Url));
        Assert.False(string.IsNullOrEmpty(plan.Rel.Sha256));
    }

    [Fact]
    public void Exact_free_version_resolves()
    {
        var plan = Download.ResolveFromCatalog(TestCatalog(), "149.0.7827.114", hasLicense: false);
        Assert.Equal("free", plan.Kind);
        Assert.Equal("149.0.7827.114", plan.Rel!.Version);
    }

    [Fact]
    public void Pro_version_without_license_errors_clearly()
    {
        var ex = Assert.Throws<Exception>(() => Download.ResolveFromCatalog(TestCatalog(), "150", hasLicense: false));
        Assert.Contains("PRO build", ex.Message);
        Assert.Contains("license", ex.Message);
    }

    [Fact]
    public void Pro_version_with_license_routes_to_pro()
    {
        var plan = Download.ResolveFromCatalog(TestCatalog(), "150", hasLicense: true);
        Assert.Equal("pro", plan.Kind);
        Assert.Equal("150.0.7871.115", plan.Version);
    }

    [Fact]
    public void Unknown_version_lists_whats_available()
    {
        var ex = Assert.Throws<Exception>(() => Download.ResolveFromCatalog(TestCatalog(), "151", hasLicense: true));
        Assert.Contains("No Clearcote build matches version '151'", ex.Message);
        Assert.Contains("Available", ex.Message);
    }

    [Fact]
    public void Latest_is_newest_accessible_build()
    {
        var noLic = Download.ResolveFromCatalog(TestCatalog(), "latest", hasLicense: false);
        Assert.Equal("free", noLic.Kind);
        Assert.Equal("149.0.7827.114", noLic.Rel!.Version); // newest FREE
        var lic = Download.ResolveFromCatalog(TestCatalog(), "latest", hasLicense: true);
        Assert.Equal("pro", lic.Kind);
        Assert.Equal("150.0.7871.115", lic.Version);        // newest overall
    }

    [Fact]
    public async Task Explicit_executable_path_wins_over_version()
    {
        // backwards compat: an explicit ExecutablePath short-circuits before any version/catalog work.
        var p = await Clearcote.ExecutablePathAsync(new LaunchOptions { ExecutablePath = "/opt/x/chrome", Version = "150" });
        Assert.Equal("/opt/x/chrome", p);
    }

    [Fact]
    public void Bundled_fallback_lists_only_downloadable_builds()
    {
        var byVer = Release.CatalogFallback.Builds.ToDictionary(b => b.Version);
        Assert.Equal("free", byVer["149.0.7827.114"].Tier);
        Assert.False(string.IsNullOrEmpty(byVer["149.0.7827.114"].Platforms["linux"].Url)); // free carries a url
        // 150 PRO is NOT advertised until its binary is live (else a licensed Version="150" would 404).
        Assert.False(byVer.ContainsKey("150.0.7871.115"));
        // every listed build must actually be downloadable (have a url per platform).
        foreach (var b in Release.CatalogFallback.Builds)
            foreach (var p in b.Platforms.Values)
                Assert.False(string.IsNullOrEmpty(p.Url));
    }
    [Fact]
    public void A_major_with_a_pro_and_a_pinned_open_build_depends_on_the_licence()
    {
        _ = Release.Current;   // fix Release.Current on the real OS before faking one
        using var sb = new Sandbox();
        sb.Os("linux");
        Native.ArchOverride = "x64";
        try
        {
            var pin = Release.Linux;
            var major = int.Parse(pin.Version.Split('.')[0]);
            var cat = new Catalog
            {
                Schema = 1,
                Builds = new List<CatalogBuild>
                {
                    new()
                    {
                        Major = major, Version = $"{major}.0.1.1", Tier = "pro", Tag = "pro-x",
                        Platforms = new Dictionary<string, CatalogPlatform> { ["linux"] = new() { Archive = "tar.xz", Binary = "chrome" } },
                    },
                },
            };
            foreach (var sel in new[] { major.ToString(), pin.Version, "latest" })
            {
                var plan = Download.ResolveFromCatalog(cat, sel, hasLicense: false);
                Assert.Equal("free", plan.Kind);
                Assert.Equal((pin.Tag, pin.Url, pin.Sha256, pin.ExeSha256),
                    (plan.Rel!.Tag, plan.Rel.Url, plan.Rel.Sha256, plan.Rel.ExeSha256));
            }
            foreach (var sel in new[] { major.ToString(), "latest" })
            {
                var pro = Download.ResolveFromCatalog(cat, sel, hasLicense: true);
                Assert.Equal(("pro", $"{major}.0.1.1"), (pro.Kind, pro.Version));
            }
        }
        finally { Native.ArchOverride = null; }
    }
    [Fact]
    public void Linux_arm64_free_build_comes_from_its_own_entry_and_tag()
    {
        _ = Release.Current;   // fix Release.Current on the real OS before faking one
        using var sb = new Sandbox();
        sb.Os("linux");
        Native.ArchOverride = "arm64";
        try
        {
            var plan = Download.ResolveFromCatalog(Release.CatalogFallback, "151", hasLicense: false);
            var arm = Release.LinuxArm64;
            Assert.Equal("free", plan.Kind);
            Assert.Equal((arm.Asset, arm.Sha256, arm.ExeSha256, arm.Tag, "linux-arm64", "linux"),
                (plan.Rel!.Asset, plan.Rel.Sha256, plan.Rel.ExeSha256, plan.Rel.Tag, plan.Rel.AssetGlob, plan.Rel.Os));

            // a catalog without a linux-arm64 entry never hands out an x64 build ...
            var ex = Assert.Throws<Exception>(() => Download.ResolveFromCatalog(TestCatalog(), "149", hasLicense: false));
            Assert.Contains("for linux-arm64", ex.Message);
            // ... and PRO builds are still looked up under the unchanged linux key
            var pro = Download.ResolveFromCatalog(TestCatalog(), "150", hasLicense: true);
            Assert.Equal("pro", pro.Kind);
        }
        finally { Native.ArchOverride = null; }
    }
}
