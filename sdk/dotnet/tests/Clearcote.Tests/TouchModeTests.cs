using System.Text.Json.Nodes;
using Xunit;

namespace Clearcote.Tests;

/// <summary>
/// TouchMode: no touch screen on a new profile folder that claims Windows; folders with a history keep their touch.
/// Same cases as the Node suite (test/touchmode.test.ts) and the Python suite (tests/test_touchmode.py).
/// </summary>
[Collection("Console")]
public class TouchModeTests : IDisposable
{
    private readonly List<string> _dirs = new();
    private readonly StringWriter _err = new();
    private readonly TextWriter _stderr = Console.Error;

    public TouchModeTests() => Console.SetError(_err);

    public void Dispose()
    {
        Console.SetError(_stderr);
        foreach (var d in _dirs) try { Directory.Delete(d, recursive: true); } catch (IOException) { }
    }

    private string Fresh()
    {
        var d = Directory.CreateTempSubdirectory("cc-touch-").FullName;
        _dirs.Add(d);
        return d;
    }

    private static string ChromeProfile(string d)
    {
        File.WriteAllText(Path.Combine(d, "Local State"), "{}");
        Directory.CreateDirectory(Path.Combine(d, "Default"));
        return d;
    }

    private static JsonObject State(string d)
        => (JsonObject)JsonNode.Parse(File.ReadAllText(Path.Combine(d, NoiseMode.ProfileStateFile)))!;

    private static LaunchOptions Win() => new() { Fingerprint = "seed-1", Platform = "windows", Quiet = true };

    /// What a launch from this folder would send, in the order Clearcote.cs resolves things.
    private static List<string> TouchArgs(LaunchOptions o, string? d)
    {
        TouchMode.Apply(o, d);
        var npp = NoiseMode.Resolve(o.NoisePerProfile, d, quiet: true, supports: _ => true);
        if (npp is not null) o.NoisePerProfile = npp;
        var ps = SchemaMode.Resolve(o.PersonaSchema, d, args: o.Args, quiet: true, supports: _ => true);
        if (ps is not null) o.PersonaSchema = ps;
        return Fingerprint.Args(o).Where(a => a.StartsWith("--fingerprint-max-touch-points=", StringComparison.Ordinal)).ToList();
    }

    [Fact]
    public void NewFolderIsMarkedAndAWindowsSeedGetsZeroTouchPoints()
    {
        var d = Fresh();
        Assert.Equal(new[] { "--fingerprint-max-touch-points=0" }, TouchArgs(Win(), d));
        var s = State(d);
        Assert.True((bool)s["noPersonaTouch"]!);
        Assert.Equal("10", (string)s["schema"]!);
        ChromeProfile(d);  // after the browser's first run
        Assert.Equal(new[] { "--fingerprint-max-touch-points=0" }, TouchArgs(Win(), d));
    }

    [Fact]
    public void FolderThatDoesNotExistYetIsCreatedAndMarked()
    {
        var d = Path.Combine(Fresh(), "new-profile");
        Assert.True(TouchMode.Resolve(Win(), d, quiet: true));
        Assert.True(TouchMode.Read(d));
    }

    [Fact]
    public void HostPlatformIsTheClaimWhenNoneIsGiven()
    {
        var d = Fresh();
        Assert.Equal(OperatingSystem.IsWindows(), TouchMode.Resolve(new LaunchOptions { Fingerprint = "s" }, d, quiet: true));
        Assert.True(TouchMode.Read(d));
    }

    [Fact]
    public void ExistingFoldersAreNeverMarkedAndLaunchAsBefore()
    {
        var made8 = ChromeProfile(Fresh());
        File.WriteAllText(Path.Combine(made8, NoiseMode.ProfileStateFile), "{\"noise\":\"per-profile\",\"schema\":\"8\"}");
        var before070 = ChromeProfile(Fresh());
        var made9NoChromeData = Fresh();  // SDK 0.72.5 wrote its state, the browser never ran
        File.WriteAllText(Path.Combine(made9NoChromeData, NoiseMode.ProfileStateFile), "{\"noise\":\"per-profile\",\"schema\":\"9\"}");
        var noiseOnly = Fresh();  // SDK 0.70.5
        File.WriteAllText(Path.Combine(noiseOnly, NoiseMode.ProfileStateFile), "{\"noise\":\"per-site\"}");
        foreach (var d in new[] { made8, before070, made9NoChromeData, noiseOnly })
        {
            Assert.False(TouchMode.IsNewProfileFolder(d));
            Assert.Empty(TouchArgs(Win(), d));
            Assert.False(TouchMode.Read(d));
            Assert.Empty(TouchArgs(Win(), d));
        }
        Assert.Null(State(made8)["noPersonaTouch"]);
    }

    [Fact]
    public void NoFolderIsLeftAlone()
    {
        Assert.False(TouchMode.Resolve(Win(), null, quiet: true));
        Assert.Empty(TouchArgs(Win(), null));
    }

    [Fact]
    public void TheCallersTouchWins()
    {
        var d = Fresh();
        var o = Win();
        o.MaxTouchPoints = 5;
        Assert.Equal(new[] { "--fingerprint-max-touch-points=5" }, TouchArgs(o, d));
        Assert.True(TouchMode.Read(d));  // marked anyway: a later launch without it gets 0
        o = Win(); o.RealComputer = true;
        Assert.False(TouchMode.Resolve(o, d, quiet: true));
        o = Win(); o.RealComputer = new RealComputer { Touch = true };
        Assert.False(TouchMode.Resolve(o, d, quiet: true));
        o = Win(); o.RealComputer = new RealComputer { Screen = true };
        Assert.True(TouchMode.Resolve(o, d, quiet: true));
        Assert.False(TouchMode.Resolve(Win(), d, new[] { "--fingerprint-max-touch-points=10" }, quiet: true));
        o = Win(); o.Args = new[] { "--fingerprint-max-touch-points=10" };
        TouchMode.Apply(o, d);
        Assert.Null(o.MaxTouchPoints);
        Assert.True(TouchMode.Resolve(Win(), d, quiet: true));
    }

    [Fact]
    public void OnlyAWindowsClaimWithASeedPersona()
    {
        var d = Fresh();
        TouchMode.Resolve(Win(), d, quiet: true);
        foreach (var p in new[] { "macos", "linux", "android" })
        {
            var o = Win(); o.Platform = p;
            Assert.False(TouchMode.Resolve(o, d, quiet: true));
        }
        Assert.False(TouchMode.Resolve(new LaunchOptions { Platform = "windows" }, d, quiet: true));
        var prof = Win(); prof.FingerprintProfile = "p.json";
        Assert.False(TouchMode.Resolve(prof, d, quiet: true));
        var ls = Win(); ls.LightStealth = true;
        Assert.False(TouchMode.Resolve(ls, d, quiet: true));
        var spaced = Win(); spaced.Platform = " Windows ";
        Assert.True(TouchMode.Resolve(spaced, d, quiet: true));
    }

    [Fact]
    public void PassthroughIsLeftAloneAndWritesNothing()
    {
        var d = Fresh();
        Assert.False(TouchMode.Resolve(new LaunchOptions { Fingerprint = "off", Platform = "windows" }, d, quiet: true));
        Assert.False(File.Exists(Path.Combine(d, NoiseMode.ProfileStateFile)));
    }

    [Fact]
    public void KeepsOtherKeys()
    {
        var d = Fresh();
        File.WriteAllText(Path.Combine(d, NoiseMode.ProfileStateFile), "{\"other\":1}");
        Assert.True(TouchMode.Resolve(Win(), d, quiet: true));
        var s = State(d);
        Assert.Equal(1, (int)s["other"]!);
        Assert.True((bool)s["noPersonaTouch"]!);
    }
}
