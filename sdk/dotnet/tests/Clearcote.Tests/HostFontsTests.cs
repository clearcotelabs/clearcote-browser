using System.Text.Json.Nodes;
using Xunit;

namespace Clearcote.Tests;

/// <summary>
/// HostFonts: a new Windows profile on a Windows host shows the Microsoft fonts the PC has. Same cases as the Node suite
/// (test/hostfonts.test.ts) and the Python suite (tests/test_hostfonts.py).
/// </summary>
[Collection("Console")]
public class HostFontsTests : IDisposable
{
    private readonly List<string> _dirs = new();

    public void Dispose()
    {
        foreach (var d in _dirs) try { Directory.Delete(d, recursive: true); } catch (IOException) { }
    }

    private string Fresh()
    {
        var d = Directory.CreateTempSubdirectory("cc-fonts-").FullName;
        _dirs.Add(d);
        return d;
    }

    private static LaunchOptions Win() => new() { Fingerprint = "seed-1", Platform = "windows", Quiet = true };

    private static bool Ask(LaunchOptions o, string? d, string[]? args = null, bool windowsHost = true)
        => HostFonts.Resolve(o, d, args, quiet: true, windowsHost: windowsHost);

    /// One launch, in the order Clearcote.cs resolves things.
    private static bool Launch(LaunchOptions o, string? d, string[]? args = null)
    {
        var on = Ask(o, d, args);
        TouchMode.Resolve(o, d, args, quiet: true);
        SchemaMode.Resolve(o.PersonaSchema, d, args: args, quiet: true, supports: _ => true);
        return on;
    }

    private static void UsedByChrome(string d)
    {
        File.WriteAllText(Path.Combine(d, "Local State"), "{}");
        Directory.CreateDirectory(Path.Combine(d, "Default"));
    }

    [Fact]
    public void NewFolder_IsMarked_AndKeepsItsFonts()
    {
        var d = Path.Combine(Fresh(), "new");
        Assert.True(Launch(Win(), d));
        var s = JsonNode.Parse(File.ReadAllText(Path.Combine(d, NoiseMode.ProfileStateFile)))!;
        Assert.True((bool)s["hostFonts"]!);
        Assert.True((bool)s["noPersonaTouch"]!);
        UsedByChrome(d);
        Assert.True(Launch(Win(), d));
    }

    [Theory]
    [InlineData(null)]
    [InlineData("{\"schema\": \"9\"}")]
    [InlineData("{\"noise\": \"per-profile\", \"schema\": \"9\", \"noPersonaTouch\": true}")]
    public void FolderWithAHistory_IsLeftAlone(string? state)
    {
        var d = Fresh();
        UsedByChrome(d);
        if (state is not null) File.WriteAllText(Path.Combine(d, NoiseMode.ProfileStateFile), state);
        Assert.False(Launch(Win(), d));
        Assert.False(Launch(Win(), d));
        Assert.False(HostFonts.Read(d));
    }

    [Fact]
    public void LaunchWithoutAFolder_IsNew() => Assert.True(Ask(Win(), null));

    [Fact]
    public void PinnedSchema_KeepsTheEarlierFonts()
    {
        var pinned = Win();
        pinned.PersonaSchema = 9;
        Assert.False(Ask(pinned, null));
        Assert.False(Ask(Win(), null, new[] { "--fingerprint-schema=7" }));
        var d = Fresh();
        Assert.False(Launch(pinned, d));
        Assert.False(Launch(Win(), d));
    }

    [Fact]
    public void LeftAlone()
    {
        Assert.False(Ask(new LaunchOptions { Platform = "windows" }, null));
        Assert.False(Ask(new LaunchOptions { Fingerprint = " ", Platform = "windows" }, null));
        Assert.False(Ask(new LaunchOptions { Fingerprint = "off" }, null));
        Assert.False(Ask(new LaunchOptions { Fingerprint = "s", Platform = "linux" }, null));
        Assert.False(Ask(new LaunchOptions { Fingerprint = "s", Platform = "windows", LightStealth = true }, null));
        Assert.False(Ask(new LaunchOptions { Fingerprint = "s", Platform = "windows", FingerprintProfile = "{}" }, null));
        Assert.False(Ask(Win(), null, new[] { "--fingerprint-profile=x" }));
        Assert.False(Ask(Win(), null, windowsHost: false));
    }

    [Fact]
    public void TheList()
    {
        Assert.Equal(224, HostFonts.WindowsFonts.Count);
        Assert.Equal(224, HostFonts.WindowsFonts.Distinct().Count());
        Assert.DoesNotContain("Segoe UI Variable", HostFonts.WindowsFonts);
        Assert.Equal(ProfileAuto.Windows11Faces, HostFonts.WindowsFontList().TakeLast(4));
        Assert.Equal(HostFonts.WindowsFonts, HostFonts.WindowsFontList("10.0.0"));
    }

    [Fact]
    public void GoesToTheEngineOnly_AndChangesNoOtherSwitch()
    {
        var o = Win();
        var off = Agent.WithPersona(o);
        var on = Agent.WithPersona(o, hostFonts: true);
        Assert.Single(on, a => a.StartsWith("--fingerprint-profile="));
        Assert.Equal(off, on.Where(a => !a.StartsWith("--fingerprint-profile=")));
        Assert.Null(o.FingerprintProfile);
    }
}
