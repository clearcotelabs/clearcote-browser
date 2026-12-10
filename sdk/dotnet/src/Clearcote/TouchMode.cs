// No touch screen on NEW profile folders with a Windows claim; profiles that already have a history keep their touch.
// Matches sdk/node/src/touchmode.ts and sdk/python/clearcote/_touchmode.py.
//
// Measured 2026-12-10 (SESSION-CONTEXT 358): a persona that draws touch reports 10 touch points, but the engine (r73)
// never sends a touch event (9 of 9), which a detection page flags every time; 0 touch points removed the flag. About
// 6 in 300 new Windows personas draw touch (all with a laptop GPU). Switching an EXISTING profile would change its
// navigator.maxTouchPoints under the user, so the choice is made once per folder, at the same "new folder" moment as
// the persona schema and the noise mode, and remembered in <UserDataDir>/clearcote.json (key "noPersonaTouch"):
//   - new folder (missing, empty, or no Chrome data yet, and nothing remembered by an earlier SDK): marked.
//   - any other folder: never marked, so it launches exactly as before.
// A launch from a marked folder sends --fingerprint-max-touch-points=0 when it claims Windows with a seed persona and
// the caller has not decided touch: no MaxTouchPoints, no RealComputer touch, no --fingerprint-max-touch-points in
// Args, no FingerprintProfile (a captured device brings its own touch) and no LightStealth (which sets 0 itself).
// Launches without a folder (LaunchAsync's throwaway profile, ServeAsync without a folder) are left alone: a seed is an
// identity a caller may reuse across launches, and there is nowhere to remember when it was first used. A pass-through
// launch (Fingerprint = "off") is left alone. The real fix (the engine sends touch events) is r74.

using System.Text.Json;
using System.Text.Json.Nodes;

namespace Clearcote;

public static class TouchMode
{
    public const string NoTouchKey = "noPersonaTouch";
    const string TouchSwitch = "--fingerprint-max-touch-points=";

    /// True when the folder carries the no-touch marker.
    public static bool Read(string userDataDir)
    {
        try
        {
            var node = JsonNode.Parse(File.ReadAllText(Path.Combine(userDataDir, NoiseMode.ProfileStateFile))) as JsonObject;
            return node?[NoTouchKey] is JsonValue v && v.TryGetValue<bool>(out var b) && b;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            return false;
        }
    }

    /// Mark the folder, keeping any other keys in the file. Throws on an unwritable folder.
    public static void Write(string userDataDir)
    {
        var path = Path.Combine(userDataDir, NoiseMode.ProfileStateFile);
        JsonObject s = new();
        try { if (JsonNode.Parse(File.ReadAllText(path)) is JsonObject cur) s = cur; }
        catch (Exception e) when (e is FileNotFoundException or DirectoryNotFoundException or JsonException) { }
        if (s[NoTouchKey] is JsonValue v && v.TryGetValue<bool>(out var old) && old) return;
        s[NoTouchKey] = true;
        File.WriteAllText(path, s.ToJsonString(new JsonSerializerOptions { WriteIndented = true }) + "\n");
    }

    /// A folder no SDK and no browser has used yet. Must be asked BEFORE the noise mode and schema are remembered.
    public static bool IsNewProfileFolder(string userDataDir) =>
        NoiseMode.Read(userDataDir) is null && SchemaMode.Read(userDataDir) is null && !NoiseMode.HasChromeData(userDataDir);

    /// True when the caller decided touch for this launch.
    public static bool CallerSetTouch(FingerprintOptions o, IEnumerable<string>? args)
    {
        if (o.MaxTouchPoints is not null) return true;
        if (o.RealComputer is { Touch: true }) return true;
        foreach (var a in args ?? Array.Empty<string>())
            if (a is not null && a.StartsWith(TouchSwitch, StringComparison.Ordinal)) return true;
        return false;
    }

    /// <summary>Remember the no-touch marker for a new folder (fail-soft) and say whether THIS launch gets 0 touch
    /// points. Call it before <see cref="NoiseMode"/> and <see cref="SchemaMode"/>, which write the same file.
    /// <paramref name="userDataDir"/> null = no folder: nothing is written and the launch is left alone.</summary>
    public static bool Resolve(FingerprintOptions o, string? userDataDir, IEnumerable<string>? args = null, bool quiet = false)
    {
        if (string.IsNullOrEmpty(userDataDir) || Fingerprint.IsFingerprintPassthrough(o.Fingerprint)) return false;
        var marked = Read(userDataDir);
        if (!marked && IsNewProfileFolder(userDataDir))
        {
            marked = true;
            try
            {
                Directory.CreateDirectory(userDataDir);
                Write(userDataDir);
            }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException)
            {
                if (!quiet) Console.Error.WriteLine($"[clearcote] could not remember the touch choice in {userDataDir} (continuing): {e.Message}");
            }
        }
        if (!marked) return false;
        if (string.IsNullOrWhiteSpace(o.Fingerprint)) return false;  // no seed persona
        if (o.LightStealth == true || o.FingerprintProfile is not null) return false;
        if (Fingerprint.PersonaPlatform(o) != "windows") return false;
        return !CallerSetTouch(o, args);
    }

    /// Set <see cref="FingerprintOptions.MaxTouchPoints"/> to 0 on the prepared copy of the options when
    /// <see cref="Resolve"/> says so. Runs before <see cref="NoiseMode.Apply"/>.
    internal static void Apply(LaunchOptions o, string? userDataDir)
    {
        if (Resolve(o, userDataDir, o.Args, o.Quiet)) o.MaxTouchPoints = 0;
    }
}
