using Xunit;

namespace Clearcote.Tests;

public class ReleaseTests
{
    private static void CheckPin(ReleaseInfo p)
    {
        foreach (var v in new[] { p.Tag, p.Version, p.Asset, p.Url, p.Sha256, p.ExeSha256, p.Os, p.Archive, p.Binary, p.AssetGlob })
            Assert.False(string.IsNullOrEmpty(v));
        Assert.Matches("^[0-9a-f]{64}$", p.Sha256);
        Assert.Matches("^[0-9a-f]{64}$", p.ExeSha256);
        Assert.True(p.Size > 0);
        Assert.Contains(p.Version, p.Asset);
        Assert.Contains(p.AssetGlob, p.Asset);
        Assert.True(p.Asset.EndsWith(".zip") || p.Asset.EndsWith(".tar.xz"));
        Assert.Equal($"https://github.com/{Release.Repo}/releases/download/{p.Tag}/{p.Asset}", p.Url);
        Assert.Matches(@"^v\d+\.\d+\.\d+", p.Tag);
        Assert.Matches(@"^\d+\.\d+\.\d+\.\d+$", p.Version);
    }

    [Fact]
    public void All_pins_are_well_formed()
    {
        Assert.Equal(new HashSet<string> { "windows", "linux", "linux-arm64", "macos" }, Release.Platforms.Keys.ToHashSet());
        foreach (var p in Release.Platforms.Values) CheckPin(p);
    }

    [Fact]
    public void Windows_pin_shape()
    {
        Assert.Equal("windows", Release.Windows.Os);
        Assert.Equal("zip", Release.Windows.Archive);
        Assert.Equal("chrome.exe", Release.Windows.Binary);
        Assert.EndsWith("-windows-x64.zip", Release.Windows.Asset);
    }

    [Fact]
    public void Macos_pin_shape()
    {
        Assert.Equal("macos", Release.Macos.Os);
        Assert.Equal("zip", Release.Macos.Archive);
        Assert.Equal("Chromium", Release.Macos.Binary);
        Assert.EndsWith("-macos-arm64.zip", Release.Macos.Asset);
    }

    [Fact]
    public void Linux_pin_shape()
    {
        Assert.Equal("linux", Release.Linux.Os);
        Assert.Equal("tar.xz", Release.Linux.Archive);
        Assert.Equal("chrome", Release.Linux.Binary);
        Assert.EndsWith("-linux-x64.tar.xz", Release.Linux.Asset);
    }

    [Fact]
    public void Linux_arm64_pin_shape()
    {
        var a = Release.LinuxArm64;
        Assert.Equal("linux", a.Os);
        Assert.Equal("tar.xz", a.Archive);
        Assert.Equal("chrome", a.Binary);
        Assert.Equal("linux-arm64", a.AssetGlob);
        Assert.EndsWith("-linux-arm64.tar.xz", a.Asset);
        // its own SHA256SUMS.txt label, without a "/" (older SDKs match that line by file name)
        Assert.Equal("linux-arm64-chrome", a.SumsBinary);
        // never shares a <cache>/<tag> folder with the x64 build
        Assert.NotEqual(Release.Linux.Tag, a.Tag);
        // there is no open 158 arm64 build: this host keeps the open 151, whatever x64 runs
        Assert.StartsWith("151.", a.Version);
    }

    [Fact]
    public void Sums_labels_keep_x64_and_arm64_apart()
    {
        var x64 = Release.Linux;
        var arm = Release.LinuxArm64;
        var sums = $"{x64.Sha256}  {x64.Asset}\n{x64.ExeSha256}  chrome\n{arm.Sha256}  {arm.Asset}\n{arm.ExeSha256}  {arm.SumsBinary}\n";
        Assert.Equal((x64.Sha256, x64.ExeSha256), Download.ParseSums(sums, x64.Asset, x64.SumsBinary ?? x64.Binary));
        Assert.Equal((arm.Sha256, arm.ExeSha256), Download.ParseSums(sums, arm.Asset, arm.SumsBinary!));
    }

    [Fact]
    public void Open_platform_key_splits_only_linux_arm64()
    {
        Assert.Equal("linux-arm64", Release.OpenPlatformKey("linux", "arm64"));
        Assert.Equal("linux", Release.OpenPlatformKey("linux", "x64"));
        Assert.Equal("windows", Release.OpenPlatformKey("windows", "arm64"));
        Assert.Equal("linux", Release.ProPlatformKey("linux", "arm64")); // no PRO arm64 Linux build
    }

    [Fact]
    public void PlatformRelease_selects_by_os()
    {
        Assert.Same(Release.Windows, Release.PlatformRelease("windows"));
        Assert.Same(Release.Linux, Release.PlatformRelease("linux", "x64"));
        Assert.Same(Release.LinuxArm64, Release.PlatformRelease("linux", "arm64"));
        Assert.Same(Release.Windows, Release.PlatformRelease("windows", "arm64"));
        Assert.Null(Release.PlatformRelease("darwin"));
        Assert.Same(Release.Macos, Release.PlatformRelease("macos", "arm64"));
        Assert.Null(Release.PlatformRelease("macos", "x64"));
        Assert.Same(Release.PlatformRelease() ?? Release.Windows, Release.Current);
    }

    [Fact]
    public void Signing_key_fingerprint_is_40_hex_upper()
        => Assert.Matches("^[0-9A-F]{40}$", Release.SigningKeyFpr);
}
