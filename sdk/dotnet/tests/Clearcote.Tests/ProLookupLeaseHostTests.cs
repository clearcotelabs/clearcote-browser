using System.Security.Cryptography;
using System.Text;
using Xunit;

namespace Clearcote.Tests;

// The PRO build lookup asks the licence lease server first and the website when the lease server gives no answer
// of its own (2026-12-04: the website's host answered a customer's VPS with a challenge page, and a launch on a
// machine with no build installed failed). The kept answer stays keyed on the website's URL, so answers kept by
// earlier SDKs still count. Two local fakes of the route stand in for the two hosts. Mirrors the Python and Node suites.
public class ProLookupLeaseHostTests : IDisposable
{
    private readonly Sandbox _sandbox = new();
    private readonly string _home;
    private readonly List<string> _temp = new();
    private readonly (string, string, TimeSpan) _seams = (License.DefaultLeaseBase, License.FallbackLeaseBase, License.PrimarySkipFor);

    public ProLookupLeaseHostTests()
    {
        _home = _sandbox.TempHome();
        _sandbox.Env("CLEARCOTE_LICENSE_API", null).Env("CLEARCOTE_LEASE_API", null).Env("CLEARCOTE_RELEASE_CHANNEL", null);
        Download.ForgetProMeta();
        Download.ProMetaSpreadSeconds = 0;
        License.ForgetLeaseServerDown();
    }

    public void Dispose()
    {
        (License.DefaultLeaseBase, License.FallbackLeaseBase, License.PrimarySkipFor) = _seams;
        License.ForgetLeaseServerDown();
        _sandbox.Dispose();
        Download.ForgetProMeta();
        Download.ProMetaSpreadSeconds = null;
        foreach (var dir in _temp) TestTemp.Remove(dir);
    }

    private string Cache()
    {
        var dir = TestTemp.Create("cc-plh-");
        _temp.Add(dir);
        return dir;
    }

    private const string Key = "cc_lic_lease_test";

    private static void Hosts(string lease, string site) => (License.DefaultLeaseBase, License.FallbackLeaseBase) = (lease, site);

    private static Task<string> Ensure(string cache, string? apiBase = null) =>
        Download.ProEnsureBinaryAsync(Key, new ProDownloadOptions { ApiBase = apiBase, CacheDir = cache, Quiet = true });

    [Fact]
    public async Task The_lease_server_answers_and_the_website_is_not_asked()
    {
        if (OperatingSystem.IsMacOS()) return; // the fake build is a Windows/Linux tree
        await using var lease = new FakeBuildServer();
        await using var site = new FakeBuildServer();
        Hosts(lease.Url, site.Url);
        Assert.True(File.Exists(await Ensure(Cache())));
        Assert.Equal((1, 1, 0, 0), (lease.MetaHits, lease.ArchiveHits, site.MetaHits, site.ArchiveHits));
    }

    [Theory]
    [InlineData("challenge")]
    [InlineData("503")]
    [InlineData("401")]
    [InlineData("refused")]
    public async Task No_usable_answer_from_the_lease_server_asks_the_website(string trouble)
    {
        if (OperatingSystem.IsMacOS()) return;
        await using var lease = new FakeBuildServer();
        await using var site = new FakeBuildServer();
        if (trouble == "challenge") lease.MetaChallenge = true;
        else if (trouble != "refused") lease.MetaStatus = int.Parse(trouble);
        Hosts(trouble == "refused" ? "http://127.0.0.1:1" : lease.Url, site.Url);
        Assert.True(File.Exists(await Ensure(Cache())));
        Assert.Equal((1, 1, 0), (site.MetaHits, site.ArchiveHits, lease.ArchiveHits));
    }

    [Fact]
    public async Task A_verdict_from_both_hosts_is_thrown()
    {
        if (OperatingSystem.IsMacOS()) return;
        await using var lease = new FakeBuildServer { MetaStatus = 401 };
        await using var site = new FakeBuildServer { MetaStatus = 401 };
        Hosts(lease.Url, site.Url);
        var e = await Assert.ThrowsAnyAsync<Exception>(() => Ensure(Cache()));
        Assert.Contains("not authorized", e.Message);
    }

    [Fact]
    public async Task Both_down_with_nothing_installed_names_both_hosts()
    {
        if (OperatingSystem.IsMacOS()) return;
        await using var lease = new FakeBuildServer { MetaChallenge = true };
        await using var site = new FakeBuildServer { MetaChallenge = true };
        Hosts(lease.Url, site.Url);
        var e = await Assert.ThrowsAnyAsync<Exception>(() => Ensure(Cache()));
        Assert.Contains(lease.Url, e.Message);
        Assert.Contains(site.Url, e.Message);
        Assert.Contains("no earlier answer names an installed build", e.Message);
    }

    [Fact]
    public async Task The_kept_answer_is_keyed_on_the_website_url()
    {
        if (OperatingSystem.IsMacOS()) return;
        await using var lease = new FakeBuildServer();
        await using var site = new FakeBuildServer();
        Hosts(lease.Url, site.Url);
        var cache = Cache();
        var exe = await Ensure(cache);
        var url = Download.ProDownloadUrl(site.Url, Release.ProPlatformKey()!);
        var id = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(Key + "\n" + url))).ToLowerInvariant()[..16];
        Assert.True(File.Exists(Path.Combine(_home, ".clearcote", $"pro-meta-{id}.json")));
    }

    [Theory]
    [InlineData("ApiBase")]
    [InlineData("CLEARCOTE_LICENSE_API")]
    [InlineData("CLEARCOTE_LEASE_API")]
    public async Task A_base_set_explicitly_is_asked_alone(string how)
    {
        if (OperatingSystem.IsMacOS()) return;
        await using var lease = new FakeBuildServer();
        await using var site = new FakeBuildServer();
        await using var mine = new FakeBuildServer();
        Hosts(lease.Url, site.Url);
        string? apiBase = null;
        if (how == "ApiBase") apiBase = mine.Url;
        else _sandbox.Env(how, mine.Url);
        Assert.True(File.Exists(await Ensure(Cache(), apiBase)));
        mine.MetaChallenge = true;
        Download.ForgetProMeta();
        await Assert.ThrowsAnyAsync<Exception>(() => Ensure(Cache(), apiBase)); // another cache: nothing installed there
        Assert.Equal((2, 0, 0), (mine.MetaHits, lease.MetaHits, site.MetaHits));
    }
}
