using System.Diagnostics;
using System.Net;
using System.Text.Json;
using Xunit;

namespace Clearcote.Tests;

// auto_update's GPG check (2026-12-04): publishing v0.1.0-pre.26 (a Linux arm64 prerelease that re-ships the x64
// and Windows archives) moved every AutoUpdate install onto the signature check for the first time, and it failed
// on every Windows host with Git for Windows' gpg on PATH: `gpg --import` exits 2 on a throwaway --homedir
// ("can't connect to the agent") although the key is imported. Uses the real pre.26 SHA256SUMS.txt + .asc + key
// from sdk/testdata/gpg_pre26; the gpg tests return early where no gpg is on PATH.
// Mirrors sdk/python/tests/test_gpg_verify.py and sdk/node/test/gpg-verify.test.ts.
public class GpgVerifyTests
{
    private const string Fpr = "CA96F185F96A693AEDB3AC1FCB00D851B7A86B0F";
    private const string Base = "https://example.invalid/pre26/";

    private static string Data(string name) => File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "gpg_pre26", name));

    private static bool HasGpg()
    {
        try
        {
            using var p = Process.Start(new ProcessStartInfo("gpg", "--version")
            { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false });
            p!.WaitForExit();
            return p.ExitCode == 0;
        }
        catch { return false; }
    }

    private static FakeHandler Serve(Dictionary<string, string> files) => new(req =>
        files.TryGetValue(req.RequestUri!.ToString(), out var body)
            ? new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent(body) }
            : new HttpResponseMessage(HttpStatusCode.NotFound) { Content = new StringContent("nope") });

    private static ReleaseInfo Rel() => Release.Windows with
    {
        AscUrl = Base + "SHA256SUMS.txt.asc",
        KeyUrl = Base + "clearcote-signing-key.asc",
    };

    private static Dictionary<string, string> Files() => new()
    {
        [Base + "SHA256SUMS.txt.asc"] = Data("SHA256SUMS.txt.asc"),
        [Base + "clearcote-signing-key.asc"] = Data("clearcote-signing-key.asc"),
    };

    [Fact]
    public void ValidSigByMatchesPinnedKeyAsSignerOrPrimary()
    {
        var line = $"[GNUPG:] VALIDSIG {Fpr} 2026-12-04 1796379208 0 4 0 22 8 00 {Fpr}";
        Assert.True(Download.ValidSigBy($"[GNUPG:] GOODSIG CB00D851B7A86B0F x\r\n{line}\r\n", Fpr));
        Assert.True(Download.ValidSigBy(line.Replace(Fpr + " 2026", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA 2026"), Fpr));
        Assert.True(Download.ValidSigBy(line.Replace(Fpr, Fpr.ToLowerInvariant()), Fpr));
    }

    [Fact]
    public void ValidSigByRejectsOtherKeysAndBadSignatures()
    {
        var other = new string('B', 40);
        Assert.False(Download.ValidSigBy($"[GNUPG:] VALIDSIG {other} 2026-12-04 1 0 4 0 22 8 00 {other}", Fpr));
        Assert.False(Download.ValidSigBy("[GNUPG:] BADSIG CB00D851B7A86B0F clearcoat release signing", Fpr));
        Assert.False(Download.ValidSigBy("", Fpr));
    }

    [Fact]
    public async Task RealPre26SignatureVerifies()
    {
        if (!HasGpg()) return;
        using var sb = new Sandbox().Http(Serve(Files()));
        var tmp = TestTemp.Create("cc-gpgtest-");
        try { Assert.Equal("ok", await Download.GpgVerifyAsync(Rel(), Data("SHA256SUMS.txt"), tmp, true)); }
        finally { TestTemp.Remove(tmp); }
    }

    [Fact]
    public async Task TamperedSumsFail()
    {
        if (!HasGpg()) return;
        using var sb = new Sandbox().Http(Serve(Files()));
        var body = Data("SHA256SUMS.txt");
        var tampered = new string('0', 64) + body[64..];
        var tmp = TestTemp.Create("cc-gpgtest-");
        try { Assert.Equal("failed", await Download.GpgVerifyAsync(Rel(), tampered, tmp, true)); }
        finally { TestTemp.Remove(tmp); }
    }

    [Fact]
    public async Task ResolveLatestSkipsPrereleases()
    {
        var pin = Release.PlatformRelease();
        if (pin is null) return;
        var asset = $"clearcote-151.0.7922.108-{pin.AssetGlob}.tar.xz";
        var sums = $"{new string('a', 64)}  {asset}\n{new string('b', 64)}  {pin.SumsBinary ?? pin.Binary}\n";
        object Mk(string tag, string published, bool prerelease) => new
        {
            tag_name = tag,
            published_at = published,
            draft = false,
            prerelease,
            assets = new object[]
            {
                new { name = asset, browser_download_url = $"{Base}{tag}/{asset}", size = 1 },
                new { name = "SHA256SUMS.txt", browser_download_url = $"{Base}{tag}/SHA256SUMS.txt" },
            },
        };
        var listing = JsonSerializer.Serialize(new[]
        {
            Mk("v0.1.0-pre.26", "2026-12-04T10:33:45Z", true),
            Mk("v0.1.0-pre.25", "2026-10-28T13:42:05Z", false),
        });
        using var sb = new Sandbox().Http(new FakeHandler(req =>
            new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent(req.RequestUri!.Host == "api.github.com" ? listing : sums),
            }));
        var got = await Download.ResolveLatestAsync(true);
        Assert.Equal("v0.1.0-pre.25", got?.Tag);
    }
}
