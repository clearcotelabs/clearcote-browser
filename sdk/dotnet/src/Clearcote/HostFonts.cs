// Windows persona on a Windows host: the page sees the Microsoft fonts this PC really has.
//
// A seeded Windows persona used to get a font set of its own (drawn with the seed, or from a local profile directory),
// which could leave out fonts the host has (SESSION-CONTEXT 363).
// Listing every font Windows and Office install follows the PC, and it can never over-claim: the engine shows a
// font only when it is in the list AND installed, so a PC without Office still shows none.
// The cost: profiles on one PC now share one font set, as several browsers on one real PC do.
//
// Fonts of an EXISTING profile must not change under the user, so the choice is made once per folder, at the same "new
// folder" moment as the touch choice, and remembered in <user data dir>/clearcote.json (key "hostFonts"):
//   - new folder (missing, empty, or no Chrome data yet, and nothing remembered by an earlier SDK): marked.
//   - any other folder: never marked, so it launches exactly as before.
//   - a launch without a folder is new by definition, as for the persona schema.
// The list grew after SDK 0.76: FullFonts and FullWindows11Fonts hold fonts that genuine Chrome shows on the same PC and
// the first list left out. The same rule holds: a new folder also gets the key "hostFontsFull", and a folder marked without
// it keeps the first list.
// Left alone: a caller's own profile, light stealth, pass-through, no seed, a persona that does not claim Windows, a host
// that is not Windows (its fonts are stand-ins), and a new launch that pins the persona schema (the caller asks for a
// known earlier identity).
//
// Matches sdk/node/src/hostfonts.ts and sdk/python/clearcote/_hostfonts.py.

using System.Text.Json;
using System.Text.Json.Nodes;

namespace Clearcote;

public static class HostFonts
{
    public const string HostFontsKey = "hostFonts";
    public const string FullListKey = "hostFontsFull";

    /// Every family Windows 10/11 and Microsoft Office install, less <see cref="Windows11Faces"/> (added for a Windows 11
    /// claim). The bare "Segoe UI Variable" is absent on purpose: genuine Chrome on Windows 11 reports it missing.
    public static readonly IReadOnlyList<string> WindowsFonts = new[]
    {
        "Agency FB", "Algerian", "Arial", "Arial Black", "Arial Narrow", "Arial Rounded MT Bold", "Bahnschrift",
        "Bahnschrift Light", "Bahnschrift SemiBold", "Bahnschrift SemiLight", "Baskerville Old Face", "Bauhaus 93",
        "Bell MT", "Berlin Sans FB", "Bernard MT Condensed", "Blackadder ITC", "Bodoni MT", "Bodoni MT Black",
        "Bodoni MT Condensed", "Bodoni MT Poster Compressed", "Book Antiqua", "Bookman Old Style",
        "Bookshelf Symbol 7", "Bradley Hand ITC", "Britannic Bold", "Broadway", "Brush Script MT", "Calibri",
        "Calibri Light", "Californian FB", "Calisto MT", "Cambria", "Cambria Math", "Candara", "Candara Light",
        "Cascadia Code", "Cascadia Mono", "Castellar", "Centaur", "Century", "Century Gothic", "Century Schoolbook",
        "Chiller", "Colonna MT", "Comic Sans MS", "Consolas", "Constantia", "Cooper Black", "Copperplate Gothic",
        "Copperplate Gothic Light", "Corbel", "Corbel Light", "Courier", "Courier New", "Curlz MT", "Ebrima",
        "Edwardian Script ITC", "Elephant", "Engravers MT", "Eras Bold ITC", "Eras Demi ITC", "Eras Light ITC",
        "Eras Medium ITC", "Felix Titling", "Footlight MT Light", "Forte", "Franklin Gothic",
        "Franklin Gothic Book", "Franklin Gothic Demi", "Franklin Gothic Demi Cond", "Franklin Gothic Heavy",
        "Franklin Gothic Medium", "Franklin Gothic Medium Cond", "Freestyle Script", "French Script MT", "Gabriola",
        "Gadugi", "Garamond", "Georgia", "Gigi", "Gill Sans MT", "Gill Sans MT Condensed",
        "Gill Sans MT Ext Condensed Bold", "Gill Sans Ultra Bold", "Gill Sans Ultra Bold Condensed",
        "Gloucester MT Extra Condensed", "Goudy Old Style", "Goudy Stout", "Haettenschweiler",
        "Harlow Solid Italic", "Harrington", "High Tower Text", "HoloLens MDL2 Assets", "Impact",
        "Imprint MT Shadow", "Informal Roman", "Ink Free", "Javanese Text", "Jokerman", "Juice ITC", "Kristen ITC",
        "Kunstler Script", "Leelawadee", "Leelawadee UI", "Lucida Bright", "Lucida Calligraphy", "Lucida Console",
        "Lucida Fax", "Lucida Handwriting", "Lucida Sans", "Lucida Sans Typewriter", "Lucida Sans Unicode",
        "Magneto", "Maiandra GD", "Malgun Gothic", "Marlett", "Matura MT Script Capitals", "Microsoft Himalaya",
        "Microsoft JhengHei", "Microsoft JhengHei Light", "Microsoft JhengHei UI", "Microsoft JhengHei UI Light",
        "Microsoft New Tai Lue", "Microsoft PhagsPa", "Microsoft Sans Serif", "Microsoft Tai Le",
        "Microsoft Uighur", "Microsoft YaHei", "Microsoft YaHei Light", "Microsoft YaHei UI",
        "Microsoft YaHei UI Light", "Microsoft Yi Baiti", "MingLiU-ExtB", "MingLiU_HKSCS-ExtB", "Mistral",
        "Modern No. 20", "Mongolian Baiti", "Monotype Corsiva", "MS Gothic", "MS Outlook", "MS PGothic",
        "MS Reference Sans Serif", "MS Reference Specialty", "MS Sans Serif", "MS Serif", "MS UI Gothic",
        "MT Extra", "MV Boli", "Myanmar Text", "Niagara Engraved", "Niagara Solid", "Nirmala UI", "NSimSun",
        "OCR A Extended", "Old English Text MT", "Onyx", "Palace Script MT", "Palatino Linotype", "Papyrus",
        "Papyrus Condensed", "Parchment", "Perpetua", "Perpetua Titling MT", "Perpetua Titling MT Light",
        "Playbill", "PMingLiU-ExtB", "Poor Richard", "Pristina", "Rage Italic", "Ravie", "Rockwell",
        "Rockwell Condensed", "Rockwell Extra Bold", "Script MT Bold", "Segoe MDL2 Assets", "Segoe Print",
        "Segoe Script", "Segoe UI", "Segoe UI Black", "Segoe UI Emoji", "Segoe UI Historic", "Segoe UI Light",
        "Segoe UI Semibold", "Segoe UI Symbol", "Showcard Gothic", "SimSun", "SimSun-ExtB", "Sitka Banner",
        "Sitka Display", "Sitka Heading", "Sitka Small", "Sitka Subheading", "Sitka Text", "Snap ITC", "Stencil",
        "Sylfaen", "Symbol", "Tahoma", "Tempus Sans ITC", "Times", "Times New Roman", "Trebuchet MS", "Tw Cen MT",
        "Tw Cen MT Condensed", "Tw Cen MT Condensed Extra Bold", "Verdana", "Viner Hand ITC", "Vivaldi",
        "Vladimir Script", "Webdings", "Wide Latin", "Wingdings", "Wingdings 2", "Wingdings 3", "Yu Gothic",
        "Yu Gothic Light", "Yu Gothic Medium", "Yu Gothic UI", "Yu Gothic UI Light", "Yu Gothic UI Semibold", "宋体",
        "微软雅黑", "ＭＳ ゴシック", "ＭＳ Ｐゴシック",
    };

    /// Added to the list after SDK 0.76, for profiles made since.
    public static readonly IReadOnlyList<string> FullFonts = new[]
    {
        "Copperplate Gothic Bold", "Dubai", "Dubai Light", "Dubai Medium",
    };

    /// Likewise, for a persona that claims Windows 11.
    public static readonly IReadOnlyList<string> FullWindows11Fonts = new[]
    {
        "MingLiU_MSCS-ExtB", "細明體_MSCS-ExtB", "Nirmala Text", "Nirmala Text Semilight", "Sans Serif Collection",
        "Segoe UI Variable Display Light", "Segoe UI Variable Small Light", "Segoe UI Variable Text Light",
        "Segoe UI Variable Text Semibold", "SimSun-ExtG",
    };

    /// The font list of a Windows persona that claims this UA-CH platformVersion (null = Windows 11).
    public static string[] WindowsFontList(string? platformVersion = null) => WindowsFontList(platformVersion, full: true);

    /// <paramref name="full"/> false = the first list, for a profile made before the fonts above were added.
    public static string[] WindowsFontList(string? platformVersion, bool full)
    {
        var win11 = string.IsNullOrWhiteSpace(platformVersion) || ProfileAuto.ClaimsWindows11(platformVersion);
        IEnumerable<string> list = WindowsFonts;
        if (win11) list = list.Concat(ProfileAuto.Windows11Faces);
        if (full) list = list.Concat(FullFonts);
        if (full && win11) list = list.Concat(FullWindows11Fonts);
        return list.ToArray();
    }

    /// True when the folder carries the host-fonts marker.
    public static bool Read(string userDataDir) => Marked(userDataDir, HostFontsKey);

    /// True when the folder shows the full list. No folder = a new launch, so it does.
    public static bool ReadsFullList(string? userDataDir)
        => string.IsNullOrEmpty(userDataDir) || Marked(userDataDir, FullListKey);

    private static bool Marked(string userDataDir, string key)
    {
        try
        {
            var node = JsonNode.Parse(File.ReadAllText(Path.Combine(userDataDir, NoiseMode.ProfileStateFile))) as JsonObject;
            return node?[key] is JsonValue v && v.TryGetValue<bool>(out var b) && b;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            return false;
        }
    }

    /// Mark a new folder, full list included, keeping any other keys in the file. Throws on an unwritable folder.
    public static void Write(string userDataDir)
    {
        var path = Path.Combine(userDataDir, NoiseMode.ProfileStateFile);
        JsonObject s = new();
        try { if (JsonNode.Parse(File.ReadAllText(path)) is JsonObject cur) s = cur; }
        catch (Exception e) when (e is FileNotFoundException or DirectoryNotFoundException or JsonException) { }
        if (s[HostFontsKey] is JsonValue v && v.TryGetValue<bool>(out var old) && old) return;
        s[HostFontsKey] = true;
        s[FullListKey] = true;
        File.WriteAllText(path, s.ToJsonString(new JsonSerializerOptions { WriteIndented = true }) + "\n");
    }

    /// <summary>Remember the marker for a new folder (fail-soft) and say whether THIS launch shows the host's fonts.
    /// Call it before <see cref="NoiseMode"/> and <see cref="SchemaMode"/>, which write the same file, and before
    /// PersonaSchema is filled in. <paramref name="userDataDir"/> null = no folder: nothing is written, and the launch is
    /// new.</summary>
    public static bool Resolve(FingerprintOptions o, string? userDataDir, IEnumerable<string>? args = null, bool quiet = false,
        bool? windowsHost = null)
    {
        if (Fingerprint.IsFingerprintPassthrough(o.Fingerprint)) return false;
        var pinned = o.PersonaSchema is not null || SchemaMode.SchemaInArgs(args) is not null;
        bool marked;
        if (string.IsNullOrEmpty(userDataDir)) marked = !pinned;
        else
        {
            marked = Read(userDataDir);
            if (!marked && !pinned && TouchMode.IsNewProfileFolder(userDataDir))
            {
                marked = true;
                try
                {
                    Directory.CreateDirectory(userDataDir);
                    Write(userDataDir);
                }
                catch (Exception e) when (e is IOException or UnauthorizedAccessException)
                {
                    if (!quiet) Console.Error.WriteLine($"[clearcote] could not remember the font choice in {userDataDir} (continuing): {e.Message}");
                }
            }
        }
        if (!marked || !(windowsHost ?? OperatingSystem.IsWindows())) return false;
        if (string.IsNullOrWhiteSpace(o.Fingerprint)) return false;  // no seed persona
        if (o.LightStealth == true || o.FingerprintProfile is not null) return false;
        foreach (var a in args ?? Array.Empty<string>())
            if (a is not null && a.StartsWith("--fingerprint-profile=", StringComparison.Ordinal)) return false;
        return Fingerprint.PersonaPlatform(o) == "windows";
    }

    /// <see cref="Resolve"/> for the prepared copy of the options.
    internal static bool ForLaunch(LaunchOptions o, string? userDataDir) => Resolve(o, userDataDir, o.Args, o.Quiet);

    /// A copy of the options with the folder's font list (null = no folder) when <paramref name="on"/>. Used for
    /// the engine arguments only: the coherence warnings judge what the caller asked for, and a font list the SDK added is not a captured profile.
    internal static FingerprintOptions With(FingerprintOptions o, bool on, string? userDataDir)
    {
        if (!on) return o;
        var copy = o.Clone();
        copy.FingerprintProfile = new { fonts = new { detected = WindowsFontList(o.PlatformVersion, ReadsFullList(userDataDir)) } };
        return copy;
    }
}
