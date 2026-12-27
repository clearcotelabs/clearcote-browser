using System.Diagnostics;
using System.IO.Compression;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace Clearcote;

/// Options for resolving the free binary.
public class DownloadOptions
{
    /// Override the cache directory (default: per-OS user cache dir).
    public string? CacheDir { get; set; }
    /// Suppress progress logging.
    public bool Quiet { get; set; }
    /// Opt in to downloading the LATEST GitHub release instead of the pinned one (also CLEARCOTE_AUTO_UPDATE=1).
    public bool? AutoUpdate { get; set; }
    /// <see cref="Clearcote.DownloadAsync"/>: a catalog build ("150", "150.0.7871.115", "latest", or a PRO rebuild
    /// "150.0.7871.114-r7" / "r7") instead of the pinned one. Null = CLEARCOTE_BROWSER_VERSION.
    public string? Version { get; set; }
    /// <see cref="Clearcote.DownloadAsync"/>: the PRO release channel. Null = CLEARCOTE_RELEASE_CHANNEL, else stable.
    public ReleaseChannel? ReleaseChannel { get; set; }
    /// <see cref="Clearcote.DownloadAsync"/>: the licence key that selects the PRO build. Null = CLEARCOTE_LICENSE_KEY,
    /// else ~/.clearcote/license.key; none = the free build.
    public string? LicenseKey { get; set; }
    /// <see cref="Clearcote.DownloadAsync"/>: the licence backend base URL for the PRO download.
    public string? LicenseApiBase { get; set; }
}

/// Options for <see cref="Download.ProEnsureBinaryAsync"/>.
public class ProDownloadOptions
{
    /// License API base (default: CLEARCOTE_LICENSE_API env or clearcotelabs.com).
    public string? ApiBase { get; set; }
    /// Override the cache directory (default: per-OS user cache dir).
    public string? CacheDir { get; set; }
    /// Suppress progress logging.
    public bool Quiet { get; set; }
    /// Request a specific PRO major/version; the server returns the newest match.
    public string? Version { get; set; }
    /// Release channel. <see cref="ReleaseChannel.Preview"/> gets the newest build for this platform,
    /// preview or stable. Null = CLEARCOTE_RELEASE_CHANNEL, else stable.
    public ReleaseChannel? ReleaseChannel { get; set; }
}

/// PRO release channel.
public enum ReleaseChannel
{
    /// The default: the newest stable build.
    Stable,
    /// The newest build available for this platform — a newer preview when one exists, otherwise stable.
    Preview,
}

/// A verified browser build in the download cache (<see cref="Download.ListCachedBuilds"/>): its release tag
/// (the cache directory's name) and its executable.
public sealed record CachedBuild(string Tag, string Path);

/// An archive download the server refused; <see cref="RetryAfterSec"/> is its Retry-After, when it sent one.
public sealed class DownloadHttpException : Exception
{
    public DownloadHttpException(string message, int status, int? retryAfterSec) : base(message)
    {
        Status = status;
        RetryAfterSec = retryAfterSec;
    }
    /// The HTTP status the archive URL answered.
    public int Status { get; }
    /// Seconds from its Retry-After header; null when absent or unreadable.
    public int? RetryAfterSec { get; }
}

/// A resolved version plan: a free release to download, or a pro version to fetch via the licensed route.
public sealed record VersionPlan(string Kind, ReleaseInfo? Rel, string? Version);

/// Resolve the Clearcote browser binary: download, verify (SHA-256), extract to a per-version cache,
/// return the chrome path. Ports download.ts.
public static class Download
{
    private static void Log(bool quiet, string msg) { if (!quiet) Console.Error.WriteLine($"[clearcote] {msg}"); }

    /// Whether the LATEST GitHub release is wanted instead of the pinned one: an explicit value wins, else
    /// CLEARCOTE_AUTO_UPDATE=1|true.
    public static bool AutoUpdateRequested(bool? opt)
    {
        if (opt.HasValue) return opt.Value;
        var env = Environment.GetEnvironmentVariable("CLEARCOTE_AUTO_UPDATE");
        return env is "1" or "true";
    }

    /// Per-OS cache root for downloaded browsers (CLEARCOTE_CACHE overrides): %LOCALAPPDATA%\clearcote\Cache,
    /// ~/Library/Caches/clearcote, or $XDG_CACHE_HOME/clearcote (~/.cache/clearcote).
    public static string DefaultCacheRoot() => Native.CacheRoot();

    /// Verified browser builds already in the cache (<paramref name="cacheDir"/>, default <see cref="DefaultCacheRoot"/>),
    /// newest first (by directory mtime). Never downloads and never deletes: unlike the resolve path, a damaged entry
    /// is simply left out of the list.
    public static IReadOnlyList<CachedBuild> ListCachedBuilds(string? cacheDir = null)
    {
        var root = cacheDir ?? DefaultCacheRoot();
        if (!Directory.Exists(root)) return Array.Empty<CachedBuild>();
        var binary = Native.IsWindows ? "chrome.exe" : Native.OsTag == "macos" ? "Chromium" : "chrome";
        var found = new List<(DateTime Mtime, CachedBuild Build)>();
        string[] dirs;
        try { dirs = Directory.GetDirectories(root); } catch { return Array.Empty<CachedBuild>(); }
        foreach (var @base in dirs)
        {
            if (!File.Exists(Path.Combine(@base, ".verified"))) continue;
            var browserDir = Path.Combine(@base, "browser");
            var exe = Directory.Exists(browserDir) ? FindFile(browserDir, binary) : null;
            if (exe is null) continue;
            found.Add((Directory.GetLastWriteTimeUtc(@base), new CachedBuild(Path.GetFileName(@base), exe)));
        }
        return found.OrderByDescending(f => f.Mtime).Select(f => f.Build).ToList();
    }

    /// <c>&lt;X&gt;.app/Contents/MacOS/&lt;name&gt;</c> at the top of <paramref name="dir"/> (or one folder down),
    /// else null. The macOS build is a bundle: the executable is <c>Chromium.app/Contents/MacOS/Chromium</c>,
    /// and the same tree holds <c>Chromium Framework</c> and the <c>Chromium Helper*</c> apps. Looking for the
    /// bundle's own executable first means a name search can never land on one of those.
    private static string? AppBinary(string dir, string name)
    {
        string[] tops;
        try { tops = Directory.GetDirectories(dir).OrderBy(d => d, StringComparer.Ordinal).ToArray(); } catch { return null; }
        var parents = new List<string> { dir };
        parents.AddRange(tops.Where(t => !t.EndsWith(".app", StringComparison.Ordinal)));
        foreach (var parent in parents)
        {
            string[] entries;
            try { entries = parent == dir ? tops : Directory.GetDirectories(parent).OrderBy(d => d, StringComparer.Ordinal).ToArray(); }
            catch { continue; }
            foreach (var e in entries)
            {
                if (!e.EndsWith(".app", StringComparison.Ordinal)) continue;
                var exe = Path.Combine(e, "Contents", "MacOS", name);
                if (File.Exists(exe)) return exe;
            }
        }
        return null;
    }

    private static string? FindFile(string dir, string name)
    {
        if (AppBinary(dir, name) is { } app) return app;
        var stack = new Stack<string>();
        stack.Push(dir);
        while (stack.Count > 0)
        {
            var cur = stack.Pop();
            string[] entries;
            try { entries = Directory.GetFileSystemEntries(cur); } catch { continue; }
            foreach (var e in entries)
            {
                // never descend into a macOS framework: it holds the helper apps, never the browser itself
                if (Directory.Exists(e)) { if (!e.EndsWith(".framework", StringComparison.Ordinal)) stack.Push(e); }
                else if (string.Equals(Path.GetFileName(e), name, StringComparison.OrdinalIgnoreCase)) return e;
            }
        }
        return null;
    }

    /// Name of the file-size snapshot written next to an extracted tree at install time.
    public const string Manifest = ".manifest.json";

    // Files Chromium cannot start without. A tree missing any of these does not fail at launch with
    // a usable error — it CHECK-crashes inside the browser process before Playwright can attach,
    // e.g. a missing icudtl.dat dies with "Invalid file descriptor to ICU data received" / "Check
    // failed: result" and exit code 0xC0000003. Cheap to stat, so this list is checked on EVERY
    // resolve; the full manifest is checked once per process.
    private static readonly string[] CriticalWin =
        { "chrome.exe", "chrome.dll", "chrome_elf.dll", "icudtl.dat", "snapshot_blob.bin", "resources.pak" };
    private static readonly string[] CriticalOther = { "icudtl.dat", "snapshot_blob.bin", "resources.pak" };
    // The macOS PRO build is a Chromium.app bundle: the payload sits inside the framework, reached through
    // its Versions/Current symlink (which the ditto extraction keeps).
    private static readonly string[] CriticalMac =
    {
        "Chromium.app/Contents/MacOS/Chromium", "Chromium.app/Contents/Info.plist",
        "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/Current/Chromium Framework",
    };

    private static string[] CriticalNames() =>
        OperatingSystem.IsWindows() ? CriticalWin : Native.OsTag == "macos" ? CriticalMac : CriticalOther;

    // Browser dirs whose full manifest already verified in this process.
    private static readonly HashSet<string> Scanned = new(StringComparer.OrdinalIgnoreCase);

    /// Snapshot every extracted file's size next to the tree, so a LATER launch can tell a healthy
    /// install from one that antivirus, a full disk, or an interrupted copy has since eaten.
    public static void WriteManifest(string @base, string browserDir)
    {
        var files = new Dictionary<string, long>(StringComparer.Ordinal);
        try
        {
            foreach (var p in Directory.EnumerateFiles(browserDir, "*", SearchOption.AllDirectories))
            {
                try
                {
                    var rel = Path.GetRelativePath(browserDir, p).Replace(Path.DirectorySeparatorChar, '/');
                    files[rel] = new FileInfo(p).Length;
                }
                catch { /* best-effort */ }
            }
            // Written to a temporary file and renamed into place, so no reader ever sees half a manifest.
            var tmp = Path.Combine(@base, $"{Manifest}.tmp-{Convert.ToHexString(RandomNumberGenerator.GetBytes(4)).ToLowerInvariant()}");
            try
            {
                File.WriteAllText(tmp, JsonSerializer.Serialize(new { files }));
                for (var attempt = 0; ; attempt++)
                {
                    try { File.Move(tmp, Path.Combine(@base, Manifest), overwrite: true); return; }
                    catch (Exception e) when (OperatingSystem.IsWindows() && attempt < 9 && e is IOException or UnauthorizedAccessException)
                    {
                        Thread.Sleep(50); // Windows: a reader has the old one open this instant
                    }
                }
            }
            catch { TryDelete(tmp); throw; }
        }
        catch { /* a manifest is an optimisation, never a reason to fail an install */ }
    }

    /// Return "&lt;file&gt; — &lt;problem&gt;" for every missing / truncated entry.
    private static List<string> CheckNames(string browserDir, IEnumerable<string> names,
                                           IReadOnlyDictionary<string, long>? sizes = null)
    {
        var problems = new List<string>();
        foreach (var name in names)
        {
            var p = Path.Combine(browserDir, name.Replace('/', Path.DirectorySeparatorChar));
            long got;
            try
            {
                var info = new FileInfo(p);
                if (!info.Exists) { problems.Add($"{name} — missing"); continue; }
                got = info.Length;
            }
            catch { problems.Add($"{name} — missing"); continue; }

            if (sizes is not null && sizes.TryGetValue(name, out var want))
            {
                if (got != want) problems.Add($"{name} — {got:N0} bytes, expected {want:N0}");
            }
            else if (sizes is null && got == 0)
            {
                problems.Add($"{name} — empty (0 bytes)");
            }
        }
        return problems;
    }

    /// Check an extracted browser tree; returns the problems found (empty when healthy).
    ///
    /// Always checks the critical files (a few stats). When <paramref name="base"/> holds a manifest
    /// written at install time, also checks every recorded file's exact size — once per process per
    /// tree by default, since a full tree is ~700 files; pass <paramref name="full"/> to force it.
    public static List<string> VerifyInstall(string browserDir, string? @base = null, bool? full = null,
        string? binary = null, string? binarySha256 = null, string? chromeDllSha256 = null)
    {
        var problems = CheckNames(browserDir, CriticalNames());
        if (problems.Count > 0) return problems;

        // Never memoise protected-code hashes. Size checks detect damaged installs; these hashes
        // detect same-size edits immediately before a managed launch returns the executable path.
        if (!string.IsNullOrEmpty(binarySha256) && !string.IsNullOrEmpty(binary))
        {
            var file = FindFile(browserDir, binary);
            if (file is null) problems.Add($"{binary} — missing");
            else if (!string.Equals(Sha256File(file), binarySha256, StringComparison.OrdinalIgnoreCase))
                problems.Add($"{binary} — SHA-256 mismatch");
        }
        if (OperatingSystem.IsWindows() && !string.IsNullOrEmpty(chromeDllSha256))
        {
            var dll = FindFile(browserDir, "chrome.dll");
            if (dll is null) problems.Add("chrome.dll — missing");
            else if (!string.Equals(Sha256File(dll), chromeDllSha256, StringComparison.OrdinalIgnoreCase))
                problems.Add("chrome.dll — SHA-256 mismatch");
        }
        if (problems.Count > 0) return problems;

        var manifest = Path.Combine(@base ?? Path.GetDirectoryName(browserDir.TrimEnd(Path.DirectorySeparatorChar))!, Manifest);
        var key = Path.GetFullPath(browserDir);
        bool memoised;
        lock (Scanned) memoised = Scanned.Contains(key);
        if (full == false || (full is null && memoised) || !File.Exists(manifest)) return problems;

        Dictionary<string, long> sizes;
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(manifest));
            sizes = new Dictionary<string, long>(StringComparer.Ordinal);
            if (doc.RootElement.TryGetProperty("files", out var files))
                foreach (var f in files.EnumerateObject()) sizes[f.Name] = f.Value.GetInt64();
        }
        catch { return problems; }

        var found = CheckNames(browserDir, sizes.Keys, sizes);
        if (found.Count == 0) lock (Scanned) Scanned.Add(key);
        return found;
    }

    /// The message a user actually needs when the tree is damaged: what is wrong, and how to fix it
    /// — instead of the browser CHECK-crashing during startup with an ICU stack trace.
    public static Exception BrokenInstallError(string browserDir, IReadOnlyList<string> problems, bool repairable = true)
    {
        var shown = string.Join("\n", problems.Take(8).Select(p => $"    {p}"));
        var more = problems.Count > 8 ? $"\n    ... and {problems.Count - 8} more" : "";
        var fix = repairable
            ? $"Delete the folder and let Clearcote re-download it:\n    {Path.GetDirectoryName(browserDir.TrimEnd(Path.DirectorySeparatorChar))}\n"
            : "Re-create this browser directory from a complete copy (or unset CLEARCOTE_BINARY /\nExecutablePath and let Clearcote download and verify its own build).\n";
        return new Exception(
            $"Clearcote browser install is incomplete or corrupted:\n    {browserDir}\n{shown}{more}\n\n" +
            "The browser cannot start without these files — it would crash during startup with an\n" +
            "ICU / 'Check failed' error before Playwright can attach.\n\n" +
            fix + "\n" +
            "Common causes: antivirus quarantined a file, the disk filled up mid-install, or the\n" +
            "directory was copied by something that did not finish (e.g. a bundled app copying it out\n" +
            "of a packaged-app temp dir). Excluding the Clearcote cache directory from real-time\n" +
            "antivirus scanning prevents a repeat.");
    }

    /// Validate the tree around a caller-supplied binary (ExecutablePath / CLEARCOTE_BINARY — e.g. a
    /// browser bundled into a packaged app). Throws with a clear message when it is damaged.
    ///
    /// Deliberately lenient about LAYOUT, strict about COMPLETENESS: a caller may point at something
    /// that is not a flat Chromium tree at all (installed Google Chrome keeps its DLLs in a versioned
    /// subfolder), and refusing to launch that would be a false alarm. So the check only engages once
    /// the directory looks flat — at least one non-binary payload file sits next to the exe — and then
    /// every other payload file is required. That is exactly the damaged-copy case.
    public static void CheckInstall(string? exe)
    {
        if (string.IsNullOrEmpty(exe) || !File.Exists(exe)) return; // the launcher reports this better
        var browserDir = Path.GetDirectoryName(Path.GetFullPath(exe))!;
        var payload = CriticalNames().Where(n => !n.StartsWith("chrome.ex", StringComparison.OrdinalIgnoreCase));
        if (!payload.Any(n => File.Exists(Path.Combine(browserDir, n)))) return; // not a flat tree
        var problems = VerifyInstall(browserDir);
        if (problems.Count > 0) throw BrokenInstallError(browserDir, problems, repairable: false);
    }

    /// The cached browser path for an install base, or null when absent or damaged.
    ///
    /// A damaged tree returns null (after wiping it) so the caller re-downloads: the ".verified"
    /// marker only records that the archive hashed correctly AT INSTALL TIME, and files can be eaten
    /// afterwards.
    public static string? CachedBinary(string @base, string binary, bool quiet = false) => Cached(@base, binary, quiet, repair: true);

    /// <paramref name="repair"/> also moves a damaged tree out of the way; false when not holding the
    /// install lock, so only the process that will re-install touches it.
    private static string? Cached(string @base, string binary, bool quiet, bool repair, bool? full = null,
        ReleaseInfo? integrity = null)
    {
        if (!File.Exists(Path.Combine(@base, ".verified"))) return null;
        var browserDir = Path.Combine(@base, "browser");
        var cached = FindFile(browserDir, binary);
        // The binary itself can be gone too: antivirus quarantine, or browser/ deleted by hand.
        var problems = cached is not null
            ? VerifyInstall(browserDir, @base, full, integrity?.Binary, integrity?.ExeSha256, integrity?.ChromeDllSha256)
            : new List<string> { $"{binary} — missing" };
        if (cached is not null && problems.Count == 0) return cached;
        if (!repair) return null;

        Log(quiet, $"cached browser is damaged ({problems[0]}) — re-downloading");
        // Moved aside first: if a running browser still holds its files, this stops here with "close it", with
        // the tree still marked, instead of leaving an unmarked tree that no later install can move.
        MoveAside(@base, browserDir);
        TryDelete(Path.Combine(@base, ".verified"));
        TryDelete(Path.Combine(@base, Manifest));
        lock (Scanned) Scanned.Remove(Path.GetFullPath(browserDir));
        return null;
    }

    private static async Task<string> Sha256FileAsync(string file)
    {
        await using var fs = File.OpenRead(file);
        var hash = await SHA256.HashDataAsync(fs).ConfigureAwait(false);
        return Convert.ToHexString(hash).ToLowerInvariant();
    }

    private static string Sha256File(string file)
    {
        using var stream = File.OpenRead(file);
        return Convert.ToHexString(SHA256.HashData(stream)).ToLowerInvariant();
    }

    /// Sent on the archive download, so a server log can tell which SDK fetched a build (it used to send none).
    public static readonly string DownloadUserAgent = $"clearcote-sdk/{Clearcote.Version} (dotnet)";

    /// Seconds from a Retry-After header (delta-seconds or an HTTP date); null when absent or unreadable.
    public static int? RetryAfterSeconds(string? value, DateTimeOffset? now = null)
    {
        var v = (value ?? "").Trim();
        if (v.Length == 0) return null;
        if (Regex.IsMatch(v, @"^\d+$")) return int.TryParse(v, out var sec) ? sec : int.MaxValue;
        if (!DateTimeOffset.TryParse(v, System.Globalization.CultureInfo.InvariantCulture,
                System.Globalization.DateTimeStyles.AssumeUniversal | System.Globalization.DateTimeStyles.AdjustToUniversal, out var at))
            return null;
        return (int)Math.Max(0, Math.Ceiling((at - (now ?? DateTimeOffset.UtcNow)).TotalSeconds));
    }

    private static async Task DownloadToAsync(string url, string dest, long expectedSize, bool quiet)
    {
        using var client = SdkHttp.Create();
        using var req = new HttpRequestMessage(HttpMethod.Get, url);
        req.Headers.TryAddWithoutValidation("User-Agent", DownloadUserAgent);
        using var res = await client.SendAsync(req, HttpCompletionOption.ResponseHeadersRead).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
            throw new DownloadHttpException($"Clearcote download failed: HTTP {(int)res.StatusCode} {res.ReasonPhrase} for {url}",
                (int)res.StatusCode, RetryAfterSeconds(res.Headers.TryGetValues("Retry-After", out var ra) ? ra.FirstOrDefault() : null));
        var total = res.Content.Headers.ContentLength ?? expectedSize;
        await using var input = await res.Content.ReadAsStreamAsync().ConfigureAwait(false);
        await using var output = File.Create(dest);
        var buf = new byte[1 << 20];
        long seen = 0;
        var lastPct = -1;
        int n;
        while ((n = await input.ReadAsync(buf).ConfigureAwait(false)) > 0)
        {
            await output.WriteAsync(buf.AsMemory(0, n)).ConfigureAwait(false);
            seen += n;
            if (!quiet && total > 0)
            {
                var pct = (int)(seen * 100 / total);
                if (pct != lastPct && pct % 5 == 0)
                {
                    lastPct = pct;
                    Console.Error.Write($"\r[clearcote] downloading {pct}% ({seen / 1_000_000}/{total / 1_000_000} MB)");
                }
            }
        }
        if (!quiet) Console.Error.Write("\n");
    }

    private static async Task<string> FetchTextAsync(string url)
    {
        using var client = SdkHttp.Create();
        client.DefaultRequestHeaders.UserAgent.ParseAdd("clearcote-sdk");
        client.Timeout = TimeSpan.FromSeconds(30);
        return await client.GetStringAsync(url).ConfigureAwait(false);
    }

    /// Pull the archive + inner-binary hashes out of a SHA256SUMS.txt body. <paramref name="binary"/> is the label
    /// the inner binary has there: the pin's SumsBinary ("linux-arm64-chrome") or its file name.
    internal static (string? Zip, string? Exe) ParseSums(string text, string assetName, string binary)
    {
        string? zip = null, exe = null;
        foreach (var raw in text.Split('\n'))
        {
            var m = Regex.Match(raw.Trim(), @"^([0-9a-fA-F]{64})\s+[*]?(.+)$");
            if (!m.Success) continue;
            var basename = Regex.Split(m.Groups[2].Value, @"[\\/]").Last();
            if (basename == assetName) zip = m.Groups[1].Value.ToLowerInvariant();
            else if (basename == binary) exe = m.Groups[1].Value.ToLowerInvariant();
        }
        return (zip, exe);
    }

    internal static async Task<ReleaseInfo?> ResolveLatestAsync(bool quiet)
    {
        var pin = Release.PlatformRelease();
        if (pin is null) return null;
        var assetRe = new Regex($@"^clearcote-.*-{Regex.Escape(pin.AssetGlob)}\.(?:zip|tar\.xz)$");
        var verRe = new Regex($@"^clearcote-(.+)-{Regex.Escape(pin.AssetGlob)}\.(?:zip|tar\.xz)$");
        JsonElement list;
        try
        {
            using var client = SdkHttp.Create();
            client.DefaultRequestHeaders.UserAgent.ParseAdd("clearcote-sdk");
            client.DefaultRequestHeaders.Accept.ParseAdd("application/vnd.github+json");
            client.Timeout = TimeSpan.FromSeconds(30);
            var json = await client.GetStringAsync(
                $"https://api.github.com/repos/{Release.Repo}/releases?per_page=30").ConfigureAwait(false);
            list = JsonDocument.Parse(json).RootElement.Clone();
        }
        catch (Exception e)
        {
            Log(quiet, $"auto-update: couldn't reach GitHub ({e.Message}); using pinned {Release.Current.Tag}");
            return null;
        }
        var releases = list.EnumerateArray()
            // Skip drafts AND prereleases: a prerelease can be a one-platform build (pre.24 macOS, pre.26 Linux
            // arm64) that also re-ships the other platforms' archives; auto-update must not move everyone to it.
            .Where(r => r.ValueKind == JsonValueKind.Object
                && !(r.TryGetProperty("draft", out var d) && d.ValueKind == JsonValueKind.True)
                && !(r.TryGetProperty("prerelease", out var pr) && pr.ValueKind == JsonValueKind.True))
            .OrderByDescending(r => r.TryGetProperty("published_at", out var p) ? p.GetString() ?? "" : "");
        foreach (var r in releases)
        {
            if (!r.TryGetProperty("assets", out var assets) || assets.ValueKind != JsonValueKind.Array) continue;
            JsonElement? asset = null, sums = null, asc = null, key = null;
            foreach (var a in assets.EnumerateArray())
            {
                var name = a.GetProperty("name").GetString() ?? "";
                if (asset is null && assetRe.IsMatch(name)) asset = a;
                if (name == "SHA256SUMS.txt") sums = a;
                if (name == "SHA256SUMS.txt.asc") asc = a;
                if (name == "clearcote-signing-key.asc") key = a;
            }
            if (asset is null || sums is null) continue;
            (string? Zip, string? Exe) parsed;
            try { parsed = ParseSums(await FetchTextAsync(sums.Value.GetProperty("browser_download_url").GetString()!),
                asset.Value.GetProperty("name").GetString()!, pin.SumsBinary ?? pin.Binary); }
            catch { continue; }
            if (parsed.Zip is null) continue;
            var assetName = asset.Value.GetProperty("name").GetString()!;
            var vm = verRe.Match(assetName);
            return pin with
            {
                Tag = r.GetProperty("tag_name").GetString()!,
                Version = vm.Success ? vm.Groups[1].Value : r.GetProperty("tag_name").GetString()!,
                Asset = assetName,
                Url = asset.Value.GetProperty("browser_download_url").GetString()!,
                Sha256 = parsed.Zip,
                ExeSha256 = parsed.Exe ?? "",
                Size = asset.Value.TryGetProperty("size", out var sz) ? sz.GetInt64() : 0,
                Unpinned = true,
                AscUrl = asc?.GetProperty("browser_download_url").GetString(),
                KeyUrl = key?.GetProperty("browser_download_url").GetString(),
            };
        }
        return null;
    }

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

    private static int Gpg(string home, string[] args, out string stdout)
    {
        // Run inside the keyring folder with relative names: Git for Windows' newer gpg (2.4) reads "C:\..." as a
        // relative path, so a full Windows path finds no keyring and every release looks badly signed.
        var psi = new ProcessStartInfo("gpg") { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false, WorkingDirectory = home };
        psi.ArgumentList.Add("--homedir"); psi.ArgumentList.Add("."); psi.ArgumentList.Add("--batch");
        foreach (var a in args) psi.ArgumentList.Add(a);
        using var p = Process.Start(psi)!;
        var stderr = p.StandardError.ReadToEndAsync(); // drain both pipes so a chatty gpg cannot block
        stdout = p.StandardOutput.ReadToEnd();
        p.WaitForExit();
        _ = stderr.Result;
        return p.ExitCode;
    }

    /// True when gpg --status-fd output has a VALIDSIG made by <paramref name="fpr"/> (signing subkey or primary key).
    /// Decided on the status line, not the exit code: gpg can exit non-zero over agent noise on a good signature,
    /// and a published key file holding a second key must not be able to sign for us.
    internal static bool ValidSigBy(string statusOut, string fpr)
    {
        foreach (var ln in statusOut.Split('\n'))
        {
            var parts = ln.Trim().Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
            if (parts.Length >= 3 && parts[0] == "[GNUPG:]" && parts[1] == "VALIDSIG"
                && (string.Equals(parts[2], fpr, StringComparison.OrdinalIgnoreCase)
                    || string.Equals(parts[^1], fpr, StringComparison.OrdinalIgnoreCase)))
                return true;
        }
        return false;
    }

    internal static async Task<string> GpgVerifyAsync(ReleaseInfo rel, string sumsBody, string tmp, bool quiet)
    {
        if (rel.AscUrl is null || rel.KeyUrl is null) return "skipped";
        if (!HasGpg()) { Log(quiet, "auto-update: gpg not found — skipping signature check (zip is still SHA-256-verified)"); return "skipped"; }
        var home = Directory.CreateTempSubdirectory("ccgpg-").FullName;
        try
        {
            var keyPath = Path.Combine(home, "key.asc");
            var sumsPath = Path.Combine(home, "SHA256SUMS.txt");
            var ascPath = Path.Combine(home, "SHA256SUMS.txt.asc");
            await File.WriteAllTextAsync(sumsPath, sumsBody).ConfigureAwait(false);
            await File.WriteAllTextAsync(keyPath, await FetchTextAsync(rel.KeyUrl).ConfigureAwait(false)).ConfigureAwait(false);
            await File.WriteAllTextAsync(ascPath, await FetchTextAsync(rel.AscUrl).ConfigureAwait(false)).ConfigureAwait(false);
            // The import's exit code is not used: Git for Windows' gpg exits 2 ("can't connect to the agent")
            // on a throwaway --homedir even though the key IS imported. The fingerprint check below decides.
            Gpg(home, new[] { "--import", "key.asc" }, out _);
            Gpg(home, new[] { "--with-colons", "--fingerprint" }, out var shown);
            var fprs = shown.Split('\n').Where(l => l.StartsWith("fpr:")).Select(l => l.Split(':')[9]);
            if (!fprs.Contains(Release.SigningKeyFpr)) { Log(quiet, $"auto-update: signing key fingerprint mismatch (expected {Release.SigningKeyFpr})"); return "failed"; }
            Gpg(home, new[] { "--status-fd", "1", "--verify", "SHA256SUMS.txt.asc", "SHA256SUMS.txt" }, out var status);
            return ValidSigBy(status, Release.SigningKeyFpr) ? "ok" : "failed";
        }
        catch { return "failed"; }
        finally { try { Directory.Delete(home, true); } catch { } }
    }

    // Install lock. One protocol, the same in Python (download.py), Node (download.ts) and .NET
    // (Download.cs) -- change all three together. Any mix of processes installing one build into
    // <cache>/<tag> takes turns:
    //  1. The lock is the file <tag>/.install-lock, created with O_CREAT|O_EXCL (atomic on every OS and in
    //     all three languages; Node has no flock). It holds JSON: pid, start, host, boot, pidns, nonce, sdk,
    //     created. "start" is the process start time where the SDK can read it ("linux:" from /proc; "win:"
    //     the creation time, Python and .NET), else null; "created" is when the lock was written (ms, Unix).
    //  2. The holder touches the file (mtime) every 5 s while it works, from a thread of its own.
    //  3. Waiters poll every 0.25 s. A record from this machine (same host, boot id and PID namespace) is stale
    //     when its pid is dead, when that pid now belongs to a newer process (another start time; on Windows
    //     created after the lock), or -- only without a boot id (Windows, macOS) -- when it was written before
    //     the machine last started. A pid confirmed to be the holder is never stale, however old its heartbeat.
    //     When that cannot be confirmed, and for any other lock: stale once it (mtime + content) has not changed
    //     for 120 s by the waiter's own clock -- 10 s when not valid JSON or its mtime is over 15 min old -- so
    //     clocks that disagree do not matter. A stale lock is broken while holding <tag>/.install-lock.break
    //     (also O_EXCL; a breaker unchanged for 30 s by the waiter's own clock is removed): if the lock is still
    //     exactly what was judged stale, delete it; then delete the breaker.
    //  4. The holder re-checks the cache and uses a verified build if one is there now; a tree marked
    //     .verified that fails the check (files or the binary gone) is moved aside by the holder and only then
    //     unmarked -- if its files are in use, the install stops at once ("close it and try again"). Otherwise
    //     it downloads and extracts into <tag>/.tmp-<nonce>/. Then, only while the lock is still its own: it
    //     uses a tree that appeared meanwhile and passes the full check, else moves browser/ aside
    //     (<tag>/.trash-*; after taking over a holder not confirmed dead, it waits within the install wait while
    //     that tree is still in use), moves its tree to <tag>/browser, checks the lock and writes .manifest.json
    //     (temporary file, then rename), checks the lock once more and only then writes .verified. A tree that
    //     passes the check is never moved or written over by an install. Leftovers (.tmp-*, .trash-*, a breaker
    //     unchanged throughout the install) are swept.
    //  5. Release deletes the lock only while it still holds our nonce. Waiting gives up after 30 min with an
    //     error that names the holder (pid, host) and the lock file.

    /// Name of the install-lock file inside a build directory.
    public const string InstallLockFile = ".install-lock";

    // Install-lock timings (see the protocol above). Tests may shorten the mutable ones.
    internal static readonly TimeSpan LockPoll = TimeSpan.FromMilliseconds(250);
    internal static TimeSpan LockHeartbeat = TimeSpan.FromSeconds(5);
    internal static TimeSpan LockStaleAfter = TimeSpan.FromSeconds(120);
    internal static TimeSpan LockUnreadableAfter = TimeSpan.FromSeconds(10);
    internal static readonly TimeSpan LockAncientAfter = TimeSpan.FromMinutes(15);
    internal static TimeSpan LockBreakerStaleAfter = TimeSpan.FromSeconds(30);
    internal static TimeSpan InUsePoll = TimeSpan.FromSeconds(1);
    private const long BootMarginMs = 5 * 60_000; // the clock can still be corrected in the first minutes after a start
    private const long ReuseMarginMs = 2_000;
    internal static readonly TimeSpan InstallWait = TimeSpan.FromMinutes(30);

    /// Test seam: called right before an install writes .verified. Left null in production.
    internal static Action? BeforeVerifiedHook;

    /// Test seam: called before each move of a browser tree; may throw, as a move of a tree in use does.
    internal static Action<string, string>? BeforeMoveDirHook;

    private enum LockState { Gone, Busy, Ok, Invalid }

    private sealed record LockRecord(long? Pid, string? Start, string? Host, string? Boot, string? PidNs, string? Nonce, string? Sdk, long? Created);

    /// Another process took the lock over, or changed the build meanwhile: check again under the lock.
    private sealed class LockLostException : Exception { }

    internal static string? BootId()
    {
        try
        {
            var s = File.ReadAllText("/proc/sys/kernel/random/boot_id").Trim();
            return s.Length > 0 ? s : null;
        }
        catch { return null; }
    }

    internal static string? PidNamespace()
    {
        try { return new FileInfo("/proc/self/ns/pid").LinkTarget; }
        catch { return null; }
    }

    /// When this machine last started (ms, Unix time), or null.
    internal static long? BootTimeMs()
    {
        try
        {
            if (OperatingSystem.IsWindows()) return DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - Environment.TickCount64;
            foreach (var line in File.ReadLines("/proc/stat"))
                if (line.StartsWith("btime ", StringComparison.Ordinal)) return long.Parse(line[6..].Trim()) * 1000;
        }
        catch { }
        return null;
    }

    /// A marker that differs once <paramref name="pid"/> belongs to another process: "linux:&lt;start ticks&gt;"
    /// from /proc, or "win:&lt;creation time, ms Unix&gt;" on Windows; null when it cannot be read.
    internal static string? ProcessStart(long pid)
    {
        if (OperatingSystem.IsWindows())
        {
            try
            {
                using var p = Process.GetProcessById((int)pid);
                return $"win:{new DateTimeOffset(p.StartTime.ToUniversalTime()).ToUnixTimeMilliseconds()}";
            }
            catch { return null; }
        }
        try
        {
            var stat = File.ReadAllText($"/proc/{pid}/stat");
            var f = stat[(stat.LastIndexOf(')') + 2)..].Split(' ', StringSplitOptions.RemoveEmptyEntries);
            return f.Length > 19 ? $"linux:{f[19]}" : null;
        }
        catch { return null; }
    }

    private static bool PidAlive(long pid)
    {
        if (pid > int.MaxValue) return false;
        try
        {
            using var p = Process.GetProcessById((int)pid);
            return !p.HasExited;
        }
        catch (ArgumentException) { return false; } // no such process
        catch { return true; }                       // it exists, but cannot be inspected
    }

    private static (LockState State, LockRecord? Rec, DateTime MtimeUtc, string? Raw) ReadLock(string path)
    {
        DateTime mtime;
        string raw;
        try
        {
            var info = new FileInfo(path);
            if (!info.Exists) return (LockState.Gone, null, default, null);
            mtime = info.LastWriteTimeUtc;
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var reader = new StreamReader(fs);
            raw = reader.ReadToEnd();
        }
        catch (Exception e) when (e is FileNotFoundException or DirectoryNotFoundException) { return (LockState.Gone, null, default, null); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return (LockState.Busy, null, default, null); }
        try
        {
            using var doc = JsonDocument.Parse(raw);
            var r = doc.RootElement;
            if (r.ValueKind != JsonValueKind.Object) return (LockState.Invalid, null, mtime, raw);
            string? Str(string k) => r.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
            long? pid = r.TryGetProperty("pid", out var p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt64(out var pv) ? pv : null;
            long? created = r.TryGetProperty("created", out var c) && c.ValueKind == JsonValueKind.Number && c.TryGetInt64(out var cv) ? cv : null;
            return (LockState.Ok, new LockRecord(pid, Str("start"), Str("host"), Str("boot"), Str("pidns"), Str("nonce"), Str("sdk"), created), mtime, raw);
        }
        catch (JsonException) { return (LockState.Invalid, null, mtime, raw); }
    }

    /// The record is from this machine (same host, boot id and PID namespace) and names a usable pid.
    private static bool FromHere(LockRecord rec) =>
        rec.Host is { } host && string.Equals(host, System.Net.Dns.GetHostName(), StringComparison.OrdinalIgnoreCase)
        && rec.Boot == BootId() && rec.PidNs == PidNamespace() && rec.Pid is > 0 and < (1L << 31);

    /// For a record from this machine: its process still runs (and the pid was not reused).
    private enum Owner { Gone, Alive, Unknown }

    /// For a record from this machine: gone, alive (certainly still the holder) or unknown.
    private static Owner OwnerState(LockRecord rec)
    {
        // written before this machine last started (a boot id, where there is one, tells that already)
        if (rec.Boot is null && rec.Created is { } created && BootTimeMs() is { } boot && created < boot - BootMarginMs)
            return Owner.Gone; // written before this machine last started
        var pid = rec.Pid!.Value;
        if (!PidAlive(pid)) return Owner.Gone;
        var now = ProcessStart(pid);
        var start = rec.Start;
        if (now is not null && now.StartsWith("linux:", StringComparison.Ordinal))
        {
            if (start is not null && start.StartsWith("linux:", StringComparison.Ordinal)) return now == start ? Owner.Alive : Owner.Gone;
            return Owner.Unknown;
        }
        if (now is not null && now.StartsWith("win:", StringComparison.Ordinal) && long.TryParse(now[4..], out var createdNow))
        {
            long? reference = start is not null && start.StartsWith("win:", StringComparison.Ordinal) && long.TryParse(start[4..], out var s)
                ? s : rec.Created;
            if (reference is null) return Owner.Unknown;
            return createdNow > reference + ReuseMarginMs ? Owner.Gone : Owner.Alive; // a newer process has the pid
        }
        return Owner.Unknown;
    }

    /// <paramref name="unchangedFor"/>: how long the lock has stayed exactly as it is, by this process's own clock.
    private static bool LockStale(LockRecord? rec, DateTime mtimeUtc, TimeSpan unchangedFor)
    {
        if (rec is not null && FromHere(rec))
        {
            var owner = OwnerState(rec);
            if (owner != Owner.Unknown) return owner == Owner.Gone;
        }
        var quick = rec is null || DateTime.UtcNow - mtimeUtc > LockAncientAfter;
        var needed = quick && LockUnreadableAfter < LockStaleAfter ? LockUnreadableAfter : LockStaleAfter;
        return unchangedFor >= needed;
    }

    /// Delete the lock if it is still exactly what was judged stale, under the breaker file. True when the
    /// lock is gone afterwards.
    private static (DateTime, long)? FileKey(string path)
    {
        try
        {
            var info = new FileInfo(path);
            return info.Exists ? (info.LastWriteTimeUtc, info.Length) : null;
        }
        catch { return null; }
    }

    /// What a breaker file looked like, and since when (this process's own clock).
    private sealed class BreakerWatch
    {
        public (DateTime, long)? Key;
        public long At = Stopwatch.GetTimestamp();
    }

    /// A breaker is held for milliseconds: one that stays exactly the same for the breaker window, by this
    /// process's own clock, was left by a process that died holding it. Its timestamp alone proves nothing.
    private static void ClearStaleBreaker(string breaker, BreakerWatch watch)
    {
        var key = FileKey(breaker);
        if (key is null || key != watch.Key)
        {
            watch.Key = key;
            watch.At = Stopwatch.GetTimestamp();
        }
        else if (Stopwatch.GetElapsedTime(watch.At) >= LockBreakerStaleAfter)
        {
            TryDelete(breaker);
            watch.Key = null;
        }
    }

    private static bool BreakStaleLock(string path, (LockState, DateTime, string?) judged, BreakerWatch watch)
    {
        var breaker = path + ".break";
        try
        {
            using (new FileStream(breaker, FileMode.CreateNew, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete)) { }
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            ClearStaleBreaker(breaker, watch);
            return false;
        }
        try
        {
            var (state, _, mtime, raw) = ReadLock(path);
            if ((state, mtime, raw) == judged)
            {
                File.Delete(path);
                return true;
            }
            return state == LockState.Gone;
        }
        catch { return false; }
        finally { TryDelete(breaker); }
    }

    private static string LockHolder(LockRecord? rec)
    {
        if (rec?.Pid is null or 0) return "a process that left no details";
        var sdk = rec.Sdk switch { "python" => "Python", "node" => "Node", "dotnet" => ".NET", null => "unknown", var s => s };
        return $"process {rec.Pid} on {(string.IsNullOrEmpty(rec.Host) ? "an unknown machine" : rec.Host)} (Clearcote {sdk} SDK)";
    }

    private static string WaitWords(TimeSpan t)
    {
        var (n, unit) = t.TotalSeconds < 120
            ? (Math.Max(1, (int)Math.Round(t.TotalSeconds)), "second")
            : ((int)Math.Round(t.TotalMinutes), "minute");
        return $"{n} {unit}{(n == 1 ? "" : "s")}";
    }

    /// The install lock while this process holds it: heartbeat timer, ownership check, release.
    internal sealed class InstallLock : IDisposable
    {
        public string LockPath { get; }
        public string Nonce { get; }
        private volatile bool _lost;
        private readonly Timer _timer;

        /// Taken over from a holder that was not confirmed dead (it may still hold its files for a while).
        public bool TookOver { get; }

        internal InstallLock(string lockPath, string nonce, bool tookOver = false)
        {
            LockPath = lockPath;
            Nonce = nonce;
            TookOver = tookOver;
            _timer = new Timer(_ => Beat(), null, LockHeartbeat, LockHeartbeat);
        }

        /// False once the lock file no longer carries our nonce (another process took the lock over).
        public bool Held()
        {
            if (_lost) return false;
            var (state, rec, _, _) = ReadLock(LockPath);
            if (state != LockState.Busy && rec?.Nonce != Nonce) _lost = true;
            return !_lost;
        }

        /// Touch the lock file now (the heartbeat timer does this every few seconds too).
        public void Beat()
        {
            if (!Held()) return;
            try { File.SetLastWriteTimeUtc(LockPath, DateTime.UtcNow); } catch { }
        }

        public void Dispose()
        {
            _timer.Dispose();
            for (var i = 0; i < 40; i++) // another process may be reading the file this instant (Windows refuses the delete)
            {
                var (state, rec, _, _) = ReadLock(LockPath);
                if (state == LockState.Gone || (state != LockState.Busy && rec?.Nonce != Nonce)) return;
                if (state == LockState.Ok)
                {
                    try { File.Delete(LockPath); return; }
                    catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
                }
                Thread.Sleep(50);
            }
        }
    }

    /// Wait for, then take, the install lock of build directory <paramref name="base"/> (see the protocol above).
    internal static async Task<InstallLock> AcquireInstallLockAsync(string @base, TimeSpan? timeout = null, bool quiet = true)
    {
        Directory.CreateDirectory(@base);
        var path = Path.Combine(@base, InstallLockFile);
        var nonce = Convert.ToHexString(RandomNumberGenerator.GetBytes(16)).ToLowerInvariant();
        var body = JsonSerializer.SerializeToUtf8Bytes(new
        {
            pid = Environment.ProcessId, start = ProcessStart(Environment.ProcessId), host = System.Net.Dns.GetHostName(),
            boot = BootId(), pidns = PidNamespace(), nonce, sdk = "dotnet", created = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
        });
        var wait = timeout ?? InstallWait;
        var clock = Stopwatch.StartNew(); // our own clock: the lock's mtime may come from a machine whose clock disagrees
        var told = false;
        var refused = 0;
        (LockState, DateTime, string?) seen = default; // the lock as last read, and since when it has looked like that
        var seenAt = TimeSpan.Zero;
        var breakerWatch = new BreakerWatch();
        var tookOver = false;
        while (true)
        {
            FileStream? fs = null;
            Exception? refusal = null;
            try { fs = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete); }
            catch (Exception e) when ((e is IOException && e is not DirectoryNotFoundException) || e is UnauthorizedAccessException)
            {
                refusal = e; // it exists -- or, on Windows, the previous lock file is still being deleted
            }
            if (fs is not null)
            {
                try { using (fs) fs.Write(body); }
                catch { TryDelete(path); throw; }
                return new InstallLock(path, nonce, tookOver);
            }
            tookOver = false;
            var (state, rec, mtime, raw) = ReadLock(path);
            if (state != LockState.Gone) refused = 0;
            else if (++refused > 40) throw refusal!; // no lock file, yet we may not create one: not a race, a real error
            var now = clock.Elapsed;
            if ((state, mtime, raw) != seen)
            {
                seen = (state, mtime, raw);
                seenAt = now;
            }
            if ((state is LockState.Ok or LockState.Invalid) && LockStale(rec, mtime, now - seenAt) && BreakStaleLock(path, seen, breakerWatch))
            {
                Log(quiet, $"removed an abandoned install lock ({LockHolder(rec)})");
                tookOver = !(rec is not null && FromHere(rec) && OwnerState(rec) == Owner.Gone);
                continue;
            }
            if (now >= wait)
            {
                Owner? here = state == LockState.Ok && rec is not null && FromHere(rec) ? OwnerState(rec) : null;
                var note = here switch
                {
                    Owner.Alive => ", which is still running",
                    Owner.Unknown => "; that process number may now belong to another program",
                    _ => "",
                };
                throw new TimeoutException(
                    $"Gave up after {WaitWords(wait)} waiting for another program to finish installing the Clearcote browser in\n    {@base}\n" +
                    $"The other installer is {LockHolder(rec)}{note}. If no Clearcote program is installing this build, delete this file and try again:\n    {path}");
            }
            if (!told && state == LockState.Ok)
            {
                Log(quiet, $"another program is installing this browser build ({LockHolder(rec)}); waiting for it");
                told = true;
            }
            await Task.Delay(LockPoll).ConfigureAwait(false);
        }
    }

    /// Move a directory, retrying on Windows while a scanner holds a file in the fresh tree (also the Widevine install's).
    internal static void MoveDir(string src, string dst)
    {
        for (var attempt = 0; ; attempt++)
        {
            try
            {
                BeforeMoveDirHook?.Invoke(src, dst);
                Directory.Move(src, dst);
                return;
            }
            catch (Exception e) when (OperatingSystem.IsWindows() && attempt < 9
                                      && (e is UnauthorizedAccessException || (e is IOException && e is not DirectoryNotFoundException)))
            {
                Thread.Sleep(200); // Windows: a scanner can hold a file in the fresh tree for a moment
            }
        }
    }

    /// Move a tree that must be replaced out of the way, then delete it if nothing is using it.
    /// A tree that must be moved aside is in use (Windows will not move a folder whose files are open).
    private sealed class InUseException : IOException
    {
        public InUseException(string message, Exception inner) : base(message, inner) { }
    }

    private static void MoveAside(string @base, string browserDir)
    {
        var trash = Path.Combine(@base, ".trash-" + Convert.ToHexString(RandomNumberGenerator.GetBytes(6)).ToLowerInvariant());
        try { MoveDir(browserDir, trash); }
        catch (DirectoryNotFoundException) { return; }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            throw new InUseException(
                $"Clearcote cannot replace the browser files in\n    {browserDir}\nbecause another program is still using them ({e.Message}).\n" +
                "Close every program that uses this Clearcote browser, then try again.", e);
        }
        try { Directory.Delete(trash, recursive: true); } catch { /* what is still in use stays until the next install sweeps it */ }
    }

    /// Move an unverified browser/ aside. After taking over a holder that was not confirmed dead (it was
    /// suspended), its half-installed tree can stay in use until it resumes and finds the lock gone: wait for
    /// that, within the install wait, instead of failing. In any other case an in-use tree fails at once.
    private static async Task MoveAsideWhenFreeAsync(string @base, string browserDir, InstallLock held, bool quiet)
    {
        var started = Stopwatch.GetTimestamp();
        var told = false;
        while (true)
        {
            try
            {
                MoveAside(@base, browserDir);
                return;
            }
            catch (InUseException) when (held.TookOver && Stopwatch.GetElapsedTime(started) < InstallWait)
            {
                if (!held.Held()) throw new LockLostException();
                if (!told)
                {
                    Log(quiet, $"waiting for the installer that lost the lock to let go of {browserDir}");
                    told = true;
                }
            }
            await Task.Delay(InUsePoll).ConfigureAwait(false);
        }
    }

    /// Remove what an install that stopped part-way left behind. Only called by the lock holder.
    /// Returns the breaker file's state now (and when, by this process's clock). Given its state at the start of
    /// the install, removes a breaker that has not changed since, once that is the breaker window or more: one
    /// left by a process killed while it broke a stale lock.
    private static BreakerWatch SweepLeftovers(string @base, string? asset = null, BreakerWatch? breakerSeen = null)
    {
        var breaker = Path.Combine(@base, InstallLockFile + ".break");
        var seen = new BreakerWatch { Key = FileKey(breaker) };
        try
        {
            foreach (var dir in Directory.EnumerateDirectories(@base))
            {
                var name = Path.GetFileName(dir);
                if (name == ".incoming" || name.StartsWith(".tmp-", StringComparison.Ordinal) || name.StartsWith(".trash-", StringComparison.Ordinal))
                    try { Directory.Delete(dir, recursive: true); } catch { /* best-effort */ }
            }
        }
        catch { /* best-effort */ }
        try
        {
            foreach (var file in Directory.EnumerateFiles(@base, Manifest + ".tmp-*")) TryDelete(file);
        }
        catch { /* best-effort */ }
        if (breakerSeen is not null && seen.Key is not null && seen.Key == breakerSeen.Key
            && Stopwatch.GetElapsedTime(breakerSeen.At, seen.At) >= LockBreakerStaleAfter)
            TryDelete(breaker);
        if (asset is not null) TryDelete(Path.Combine(@base, asset)); // where earlier versions downloaded the archive
        return seen;
    }

    /// Download + verify a resolved release into <paramref name="base"/>; return the extracted browser path.
    ///
    /// Holds the build's install lock: a second process that missed the cache at the same moment waits, then
    /// uses the tree the first one finished instead of downloading over it.
    private static async Task<string> FetchAndVerifyAsync(ReleaseInfo rel, string @base, bool quiet)
    {
        for (var attempt = 0; attempt < 3; attempt++)
        {
            using var held = await AcquireInstallLockAsync(@base, null, quiet).ConfigureAwait(false);
            // Holding the lock: may repair. With the release's hashes, as the cache check before it had them, so a
            // tree edited after install is installed again here, not handed back as one "installed meanwhile".
            var cached = Cached(@base, rel.Binary, quiet, repair: true, integrity: rel);
            if (cached is not null)
            {
                Log(quiet, $"installed by another process meanwhile: {cached}");
                return cached;
            }
            try { return await InstallLockedAsync(rel, @base, quiet, held).ConfigureAwait(false); }
            catch (LockLostException) { }
            catch when (!held.Held()) { }
            Log(quiet, "another process took over or changed this install; checking again");
        }
        throw new Exception($"Clearcote could not install {rel.Tag}: other processes kept taking over the install in {@base}");
    }

    /// The install itself; the caller holds the install lock. Everything is written under base/.tmp-&lt;nonce&gt;
    /// first, and the finished tree is moved into place only while the lock is still ours.
    private static async Task<string> InstallLockedAsync(ReleaseInfo rel, string @base, bool quiet, InstallLock held)
    {
        var breakerSeen = SweepLeftovers(@base, rel.Asset);
        var tmp = Path.Combine(@base, ".tmp-" + held.Nonce);
        Directory.CreateDirectory(tmp);
        try { return await InstallIntoAsync(rel, @base, tmp, quiet, held, breakerSeen).ConfigureAwait(false); }
        finally { try { Directory.Delete(tmp, recursive: true); } catch { /* best-effort */ } }
    }

    private static async Task<string> InstallIntoAsync(ReleaseInfo rel, string @base, string tmp, bool quiet, InstallLock held,
                                                       BreakerWatch? breakerSeen = null)
    {
        var browserDir = Path.Combine(@base, "browser");
        var zipPath = Path.Combine(tmp, rel.Asset);

        Log(quiet, $"fetching Clearcote {rel.Version} ({rel.Tag}{(rel.Unpinned ? ", latest" : "")}, ~{rel.Size / 1_000_000} MB)");
        await DownloadToAsync(rel.Url, zipPath, rel.Size, quiet).ConfigureAwait(false);

        Log(quiet, "verifying SHA-256");
        var got = await Sha256FileAsync(zipPath).ConfigureAwait(false);
        if (!string.Equals(got, rel.Sha256, StringComparison.OrdinalIgnoreCase))
        {
            TryDelete(zipPath);
            throw new Exception($"Clearcote archive SHA-256 mismatch — refusing to use it.\n  expected {rel.Sha256}\n  got      {got}");
        }

        if (rel.Unpinned && rel.AscUrl is not null)
        {
            var sumsBody = "";
            try { sumsBody = await FetchTextAsync($"https://github.com/{Release.Repo}/releases/download/{rel.Tag}/SHA256SUMS.txt").ConfigureAwait(false); } catch { }
            if (sumsBody.Length > 0)
            {
                var verdict = await GpgVerifyAsync(rel, sumsBody, @base, quiet).ConfigureAwait(false);
                if (verdict == "failed") { TryDelete(zipPath); throw new Exception($"Clearcote {rel.Tag}: GPG signature verification FAILED against the pinned key {Release.SigningKeyFpr} — refusing to use it."); }
                if (verdict == "ok") Log(quiet, $"auto-update: GPG signature OK (key {Release.SigningKeyFpr})");
            }
        }

        Log(quiet, "extracting");
        // Extract next to the target, then move the finished tree into place, so browser/ only ever appears
        // once fully written (no partial tree a concurrent launch could pick up).
        var incoming = Path.Combine(tmp, "browser");
        Directory.CreateDirectory(incoming);
        if (rel.Asset.EndsWith(".tar.xz") || rel.Archive == "tar.xz")
            UnpackTarXz(zipPath, incoming, quiet); // the system tar, or in-process where it has no xz
        else if (Native.OsTag == "macos")
            ExtractMacBundle(rel.Asset, zipPath, incoming);
        else
            ZipFile.ExtractToDirectory(zipPath, incoming);
        TryDelete(zipPath); // reclaim disk; keep only the extracted tree

        var exe = FindFile(incoming, rel.Binary) ?? throw new Exception($"Clearcote archive verified but {rel.Binary} was not found inside it.");
        if (!string.IsNullOrEmpty(rel.ExeSha256))
        {
            var exeHash = await Sha256FileAsync(exe).ConfigureAwait(false);
            if (!string.Equals(exeHash, rel.ExeSha256, StringComparison.OrdinalIgnoreCase))
                throw new Exception($"Clearcote {rel.Binary} SHA-256 mismatch — refusing to use it.\n  expected {rel.ExeSha256}\n  got      {exeHash}");
        }

        if (!OperatingSystem.IsWindows())
        {
            try { File.SetUnixFileMode(exe, (UnixFileMode)0b111_101_101); } catch { } // 0755
            var sandbox = Path.Combine(Path.GetDirectoryName(exe)!, "chrome-sandbox");
            if (File.Exists(sandbox)) { try { File.SetUnixFileMode(sandbox, (UnixFileMode)0b100_111_101_101); } catch { } } // 4755
        }

        // Move the tree into place only while the lock is still ours, and never over a tree that passes the full
        // check: one that appeared since the cache check (another installer finished it) may already be running,
        // so use it. One marked verified that fails the check is damaged, and moved aside (we hold the lock).
        held.Beat();
        if (!held.Held()) throw new LockLostException();
        var done = Cached(@base, rel.Binary, quiet, repair: true, full: true, integrity: rel);
        if (done is not null)
        {
            Log(quiet, $"installed by another process meanwhile: {done}");
            return done;
        }
        if (File.Exists(Path.Combine(@base, ".verified"))) throw new LockLostException(); // marked verified meanwhile by another process: start over
        TryDelete(Path.Combine(@base, Manifest));
        if (Directory.Exists(browserDir) || File.Exists(browserDir))
            await MoveAsideWhenFreeAsync(@base, browserDir, held, quiet).ConfigureAwait(false); // not verified: an install that stopped part-way
        MoveDir(incoming, browserDir);
        exe = Path.Combine(browserDir, Path.GetRelativePath(incoming, exe));

        if (OperatingSystem.IsWindows())
            WinLaunch.WarmFiles(browserDir); // close the chrome_elf.dll first-launch AV race

        // Record the finished tree BEFORE the .verified marker, so a launch never sees "verified"
        // with no manifest to check it against -- and only while the lock is still ours, so a late manifest
        // never lands on a tree the new holder is putting in place.
        if (!held.Held()) throw new LockLostException();
        WriteManifest(@base, browserDir);
        // Mark it verified only while the lock is still ours: a process that took the lock over meanwhile then
        // finds an unverified tree it may replace, not a verified one it must leave alone.
        BeforeVerifiedHook?.Invoke();
        if (!held.Held()) throw new LockLostException();
        await File.WriteAllTextAsync(Path.Combine(@base, ".verified"), rel.Sha256 + "\n").ConfigureAwait(false);
        SweepLeftovers(@base, breakerSeen: breakerSeen);
        Log(quiet, $"ready: {exe}");
        return exe;
    }

    /// Test seam: the system tar run for a .tar.xz (replaced in tests to act as an image without xz).
    internal static Action<string, string> TarXzRunner = RunTar;

    /// Unpack a .tar.xz with the system <c>tar</c>, falling back to an in-process decoder when that fails.
    /// GNU tar hands .xz to an external <c>xz</c> program, which slim images (Debian/Ubuntu -slim, OpenClaw's
    /// Gateway image) leave out. The fallback starts from an empty folder, so a half-written tree from the
    /// failed tar never mixes in. Same behaviour as the Node SDK's unpackTarXz.
    internal static void UnpackTarXz(string archive, string destDir, bool quiet)
    {
        try
        {
            TarXzRunner(archive, destDir);
            return;
        }
        catch (Exception e)
        {
            var why = e.Message.Split('\n')[0].Trim();
            Log(quiet, $"system tar could not unpack the archive ({(why.Length > 160 ? why[..160] : why)}); unpacking it in-process");
        }
        if (Directory.Exists(destDir)) Directory.Delete(destDir, recursive: true);
        Directory.CreateDirectory(destDir);
        try
        {
            ExtractTarXz(archive, destDir);
        }
        catch (Exception e)
        {
            throw new Exception(
                $"Clearcote could not unpack {Path.GetFileName(archive)}: {e.Message}. " +
                "Installing xz-utils (for example apt-get install xz-utils) lets the system tar do it instead.", e);
        }
    }

    /// Unpack a .tar.xz without the system tar or xz: SharpCompress decodes the xz, System.Formats.Tar
    /// writes the tree (symlinks, hard links, Unix modes; it refuses entries outside <paramref name="destDir"/>).
    internal static void ExtractTarXz(string archive, string destDir)
    {
        using var file = File.OpenRead(archive);
        using var xz = new SharpCompress.Compressors.Xz.XZStream(file);
        System.Formats.Tar.TarFile.ExtractToDirectory(xz, destDir, overwriteFiles: true);
    }

    private static void RunTar(string archive, string destDir)
    {
        var psi = new ProcessStartInfo("tar") { UseShellExecute = false };
        psi.ArgumentList.Add("-xf"); psi.ArgumentList.Add(archive);
        psi.ArgumentList.Add("-C"); psi.ArgumentList.Add(destDir);
        using var p = Process.Start(psi) ?? throw new Exception("Clearcote: failed to start `tar` to extract the archive.");
        p.WaitForExit();
        if (p.ExitCode != 0) throw new Exception($"Clearcote: `tar` extraction failed (exit {p.ExitCode}).");
    }

    /// Test seam: runs a tool for the macOS extraction and returns its exit code; throws
    /// <see cref="System.ComponentModel.Win32Exception"/> when the tool is not there (as Process.Start does).
    internal static Func<string, IReadOnlyList<string>, int> MacToolRunner = RunTool;

    private static int RunTool(string file, IReadOnlyList<string> args)
    {
        var psi = new ProcessStartInfo(file) { UseShellExecute = false, RedirectStandardError = true, RedirectStandardOutput = true };
        foreach (var a in args) psi.ArgumentList.Add(a);
        using var p = Process.Start(psi) ?? throw new System.ComponentModel.Win32Exception($"failed to start {file}");
        p.StandardOutput.ReadToEnd();
        p.StandardError.ReadToEnd();
        p.WaitForExit();
        return p.ExitCode;
    }

    /// Unpack the macOS zip, which holds a <c>Chromium.app</c> bundle. The bundle needs its symlinks
    /// (<c>Versions/Current</c>, <c>Resources</c>, ...) and exec bits; ZipFile keeps no symlinks, so it is
    /// unpacked with <c>ditto</c> (<c>unzip</c> if that is missing) and the quarantine attribute cleared: the
    /// build is unsigned, and Gatekeeper refuses a quarantined bundle.
    internal static void ExtractMacBundle(string asset, string zipPath, string destDir)
    {
        Directory.CreateDirectory(destDir);
        var tools = new (string File, string[] Args)[]
        {
            ("/usr/bin/ditto", new[] { "-x", "-k", zipPath, destDir }),
            ("/usr/bin/unzip", new[] { "-q", "-o", zipPath, "-d", destDir }),
        };
        foreach (var (file, args) in tools)
        {
            int code;
            try { code = MacToolRunner(file, args); }
            catch (System.ComponentModel.Win32Exception) { continue; } // that tool is not on this Mac
            if (code != 0) throw new Exception($"Clearcote could not unpack {asset} with {file} (exit {code}).");
            string[] apps;
            try { apps = Directory.GetDirectories(destDir).Where(d => d.EndsWith(".app", StringComparison.Ordinal)).ToArray(); }
            catch { apps = Array.Empty<string>(); }
            foreach (var app in apps.Length > 0 ? apps : new[] { destDir })
            {
                try { MacToolRunner("/usr/bin/xattr", new[] { "-dr", "com.apple.quarantine", app }); } catch { } // best-effort
            }
            return;
        }
        throw new Exception("Clearcote needs /usr/bin/ditto or /usr/bin/unzip to unpack the macOS build.");
    }

    private static void TryDelete(string path) { try { File.Delete(path); } catch { } }

    /// Resolve the release channel: explicit option &gt; CLEARCOTE_RELEASE_CHANNEL &gt; stable.
    /// Unknown env values throw, so a typo never silently selects a different build.
    public static ReleaseChannel ResolveReleaseChannel(ReleaseChannel? @explicit = null, string? envValue = null)
    {
        if (@explicit is { } e)
        {
            if (!Enum.IsDefined(e)) throw new ArgumentException($"Unknown release channel '{(int)e}'. Use Stable or Preview.");
            return e;
        }
        return ParseReleaseChannel(envValue ?? Environment.GetEnvironmentVariable("CLEARCOTE_RELEASE_CHANNEL"));
    }

    /// Parse "stable" / "preview" (any case, trimmed; empty = stable). Anything else throws.
    public static ReleaseChannel ParseReleaseChannel(string? value)
    {
        var raw = (value ?? "").Trim().ToLowerInvariant();
        if (raw is "" or "stable") return ReleaseChannel.Stable;
        if (raw == "preview") return ReleaseChannel.Preview;
        throw new ArgumentException($"Unknown release channel '{value}'. Use \"stable\" or \"preview\".");
    }

    /// The PRO download URL for a platform, version selector and channel. <c>&amp;channel=preview</c> is
    /// only appended for preview, so older servers see an unchanged request for stable.
    public static string ProDownloadUrl(string baseUrl, string plat, string? version = null, ReleaseChannel channel = ReleaseChannel.Stable)
    {
        var u = $"{baseUrl.TrimEnd('/')}/api/v1/download/pro?platform={plat}";
        if (!string.IsNullOrEmpty(version)) u += $"&version={Uri.EscapeDataString(version)}";
        if (channel == ReleaseChannel.Preview) u += "&channel=preview";
        return u;
    }

    // ── PRO metadata cache ───────────────────────────────────────────────────
    // The PRO route's answer, reused for 10 minutes (per process, and in ~/.clearcote for other processes) to
    // START a build that is installed and passes its checks with it. A download always follows a fresh answer:
    // a cached one's signed url may have expired. The file is the user's to write, so a kept answer is only used
    // after its signed release manifest has passed again (VerifiedProRelease), every time.

    /// How long a PRO metadata answer is reused.
    internal static readonly TimeSpan ProMetaTtl = TimeSpan.FromSeconds(600);
    /// Each process adds its own 0-300 s (as the catalog does), so processes started together do not all ask again
    /// at the same moment.
    internal const double ProMetaTtlSpreadSeconds = 300;
    /// This process's share of the spread, in seconds (tests set it).
    internal static double? ProMetaSpreadSeconds;
    /// When the site can't give an answer (its host's challenge page, a 5xx, a 429, no connection), an answer this
    /// old is still used for the build it names while that build is installed and passes its check. A licence
    /// verdict (the route's own JSON 401/403/...) is never overridden: the lease checkout at launch enforces it too.
    internal static readonly TimeSpan ProMetaStaleMax = TimeSpan.FromDays(7);
    /// <summary>The User-Agent of the download-route (metadata) request: this SDK and its version.</summary>
    public static readonly string ProMetaUserAgent = $"clearcote-sdk-dotnet/{Clearcote.Version}";
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, (double At, string Meta)> ProMetaMemo = new();

    private static double ProMetaTtlSeconds()
    {
        ProMetaSpreadSeconds ??= Random.Shared.NextDouble() * ProMetaTtlSpreadSeconds;
        return ProMetaTtl.TotalSeconds + ProMetaSpreadSeconds.Value;
    }

    /// The PRO answer could not be had for a reason that is not a licence verdict.
    internal sealed class ProSiteBusyException : Exception
    {
        public ProSiteBusyException(string why) : base(why) { }
    }

    /// The route's own refusal (JSON) for a client error, not the host's challenge page or a server error.
    internal static bool IsLicenceVerdict(int status, bool mitigated, string body)
    {
        if (status is 408 or 425 or 429 || status >= 500) return false;
        if (mitigated) return false;
        try
        {
            using var doc = JsonDocument.Parse(body);
            return doc.RootElement.ValueKind == JsonValueKind.Object;
        }
        catch (JsonException) { return false; }
    }

    /// Forget this process's PRO metadata (tests).
    internal static void ForgetProMeta() => ProMetaMemo.Clear();

    // One entry per licence key and request url, so licences, platforms, version pins and channels never mix. The
    // in-process memo is keyed by the file's full path (as download.ts keys it), so it follows a changed home dir.
    private static string ProMetaId(string licenseKey, string proUrl) =>
        Convert.ToHexString(SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(licenseKey + "\n" + proUrl))).ToLowerInvariant()[..16];

    private static string ProMetaPath(string id) => Path.Combine(Native.ClearcoteDir, $"pro-meta-{id}.json");

    /// A metadata answer younger than <paramref name="maxAgeSeconds"/> (default: this process's TTL), or null. An
    /// unreadable file is a miss.
    private static string? RecentProMeta(string id, double? maxAgeSeconds = null)
    {
        var now = NowSec();
        var limit = maxAgeSeconds ?? ProMetaTtlSeconds();
        // A time ahead of this clock is no proof of age: a miss.
        bool Fresh(double at) => now - at >= 0 && now - at < limit;
        if (ProMetaMemo.TryGetValue(ProMetaPath(id), out var memo) && Fresh(memo.At)) return memo.Meta;
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(ProMetaPath(id)));
            var root = doc.RootElement;
            if (root.ValueKind == JsonValueKind.Object
                && root.TryGetProperty("at", out var at) && at.ValueKind == JsonValueKind.Number && Fresh(at.GetDouble())
                && root.TryGetProperty("meta", out var meta) && meta.ValueKind == JsonValueKind.Object)
            {
                ProMetaMemo[ProMetaPath(id)] = (at.GetDouble(), meta.GetRawText());
                return meta.GetRawText();
            }
        }
        catch { /* missing or unreadable */ }
        return null;
    }

    /// Keep a usable metadata answer (<c>{at, meta}</c>, at in epoch seconds as a double, like the other SDKs write
    /// it). Best-effort: written to a temporary file and renamed into place, so another process never reads half of it.
    private static void KeepProMeta(string id, string metaJson)
    {
        var at = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
        ProMetaMemo[ProMetaPath(id)] = (at, metaJson);
        try
        {
            Directory.CreateDirectory(Native.ClearcoteDir);
            var path = ProMetaPath(id);
            var tmp = $"{path}.tmp-{Convert.ToHexString(RandomNumberGenerator.GetBytes(4)).ToLowerInvariant()}";
            File.WriteAllText(tmp, $"{{\"at\":{at.ToString("R", System.Globalization.CultureInfo.InvariantCulture)},\"meta\":{metaJson}}}");
            try { File.Move(tmp, path, overwrite: true); }
            catch { TryDelete(tmp); }
        }
        catch { /* this process still has it */ }
    }

    /// The release a PRO metadata answer names. Throws when it names no usable download.
    private static ReleaseInfo ProRelease(JsonElement meta, string plat)
    {
        string? Get(string k) => meta.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
        var url = Get("url"); var sha = Get("sha256"); var exeSha = Get("exe_sha256");
        var dllSha = Get("chrome_dll_sha256");
        if (string.IsNullOrEmpty(url) || string.IsNullOrEmpty(sha) || string.IsNullOrEmpty(exeSha) ||
            (plat == "windows" && string.IsNullOrEmpty(dllSha)))
            throw new Exception($"Clearcote PRO build is not currently available for {plat} (the server returned no download).");

        var version = Get("version") ?? "";
        return new ReleaseInfo
        {
            Tag = Get("tag") ?? $"pro-{version}",
            Version = version,
            Asset = Get("asset") ?? $"clearcote-pro-{version}-{plat}-{(plat == "macos" ? "arm64" : "x64")}.{(plat == "linux" ? "tar.xz" : "zip")}",
            Url = url!,
            Sha256 = sha!,
            ExeSha256 = exeSha ?? "",
            ChromeDllSha256 = dllSha ?? "",
            Size = meta.TryGetProperty("size", out var s) && s.TryGetInt64(out var sv) ? sv : 0,
            Os = plat,
            Archive = Get("archive") ?? (plat == "linux" ? "tar.xz" : "zip"),
            Binary = Get("binary") ?? (plat == "windows" ? "chrome.exe" : plat == "macos" ? "Chromium" : "chrome"),
            AssetGlob = $"{plat}-{(plat == "macos" ? "arm64" : "x64")}",
            Unpinned = false, // pinned -> sha256-only verify (no GPG), like the free pin
        };
    }

    /// What a version selector pins, for the manifest check: "r7" pins a revision, "150.0.7871.114" a version and
    /// "150.0.7871.114-r7" both. A major ("150"), "latest" or no selector pins neither.
    internal static (string? Revision, string? Version) ProPins(string? selector)
    {
        var sel = (selector ?? "").Trim();
        var rev = Regex.Match(sel, @"(?:^|-)(r\d+)$", RegexOptions.IgnoreCase);
        var ver = Regex.Match(sel, @"^(?:pro-)?(\d+(?:\.\d+){3})(?:-r\d+)?$", RegexOptions.IgnoreCase);
        return (rev.Success ? rev.Groups[1].Value.ToLowerInvariant() : null, ver.Success ? ver.Groups[1].Value : null);
    }

    /// The release a PRO metadata answer names, once its signed release manifest has passed
    /// (<see cref="ProManifest.Verify"/>, docs/PRO-RELEASE-MANIFEST.md): the hashes every later check uses then
    /// equal the signed ones. Throws when the answer names no usable download, and a
    /// <see cref="ProManifestException"/> when the manifest is missing, is not signed by a pinned release key, or
    /// is for another build than the answer (or than the revision / version in <paramref name="selector"/>).
    private static ReleaseInfo VerifiedProRelease(JsonElement meta, string plat, string? selector)
    {
        var rel = ProRelease(meta, plat);
        var (revision, version) = ProPins(selector);
        ProManifest.Verify(meta, plat, revision, version);
        return rel;
    }

    private static void LogResolvedChannel(JsonElement meta, ReleaseChannel channel, string plat, bool quiet)
    {
        string? Get(string k) => meta.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
        var resolvedChannel = Get("resolved_channel");
        if (channel == ReleaseChannel.Preview && !string.IsNullOrEmpty(resolvedChannel) && resolvedChannel != "preview")
            Log(quiet, $"release channel: preview requested, no newer preview for {plat} -> {resolvedChannel} {Get("tag")}".Trim());
    }

    /// Download + verify the PRO (license-gated) browser and return its chrome path. Throws on any
    /// failure — a licensed caller must get the PRO build, never a silent free fall-back. A failed download of
    /// a new PRO build launches the newest installed PRO build of the same Chromium major instead (unless the
    /// caller pinned an exact revision), and pauses that download for a while (see the backoff section below). A
    /// lookup the site can't answer (its host's challenge page, a 5xx, no connection; not a licence verdict)
    /// launches the installed build the last answer (up to a week old) named. Every answer, fresh or kept, is used
    /// only after its signed release manifest has passed (a <see cref="ProManifestException"/> otherwise).
    public static Task<string> ProEnsureBinaryAsync(string licenseKey, ProDownloadOptions? opts = null) =>
        ProEnsureAsync(licenseKey, opts ?? new ProDownloadOptions(), opts?.Version);

    /// <see cref="ProEnsureBinaryAsync"/>. <paramref name="pinned"/> is the version selector the caller wrote: the
    /// manifest is held to the revision / version it pins (<see cref="ProPins"/>). It differs from
    /// <c>opts.Version</c> when the route is asked for what the catalog made of it (<see cref="EnsureVersionAsync"/>:
    /// "158" becomes the catalog's full version, which the caller did not pin).
    private static async Task<string> ProEnsureAsync(string licenseKey, ProDownloadOptions opts, string? pinned)
    {
        // Asked on the licence lease server first and on the website when that gives no answer of its own
        // (License.ProLookupRoute). A base set explicitly (ApiBase, CLEARCOTE_LICENSE_API, CLEARCOTE_LEASE_API) is asked alone.
        var route = License.ProLookupRoute(opts.ApiBase);
        // The website's URL keys the kept answer, whichever host gave it: answers kept by earlier SDKs still count.
        var baseUrl = route.Fallback ?? route.Primary;
        var where = route.Fallback is null ? route.Primary : $"{route.Primary} and {route.Fallback}";
        var plat = Release.ProPlatformKey();   // throws on an Intel Mac: the macOS build is Apple Silicon only
        if (plat is null) throw new Exception("Clearcote PRO ships Windows x64, Linux x64 and macOS arm64 only.");

        var channel = ResolveReleaseChannel(opts.ReleaseChannel);
        var cacheRoot = opts.CacheDir ?? Native.CacheRoot();
        var proUrl = ProDownloadUrl(baseUrl, plat, opts.Version, channel);
        var metaId = ProMetaId(licenseKey, proUrl);
        // Taken before the first look at a kept answer: a peer's answer written between that look and the request
        // below counts as fresh, so this call does not ask again.
        var askedAt = NowSec();

        // The chrome path of the build a kept answer names when its signed manifest passes and the build is
        // installed and passes the cached-build check with it, protected-code hashes included; else null. The kept
        // answer is a file the user can write, so the manifest is checked every time; an answer that fails counts
        // as no answer (keptRefused remembers why, for when the site cannot give a fresh one).
        ProManifestException? keptRefused = null;
        string? Installed(string metaJson)
        {
            try
            {
                using var d = JsonDocument.Parse(metaJson);
                var r = VerifiedProRelease(d.RootElement, plat, pinned);
                return Cached(Path.Combine(cacheRoot, r.Tag), r.Binary, opts.Quiet, repair: false, integrity: r);
            }
            catch (ProManifestException e) { keptRefused = e; return null; }
            catch { return null; }
        }

        // A recent answer saves the request when the build it names is installed. Never used to download (its
        // signed URL may have expired): only for a build already installed.
        if (RecentProMeta(metaId) is { } recent && Installed(recent) is { } hit)
        {
            using var recentDoc = JsonDocument.Parse(recent);
            LogResolvedChannel(recentDoc.RootElement, channel, plat, opts.Quiet);
            return hit;
        }

        // The answer of the host at `b`, its manifest checked; throws ProSiteBusyException when that host gave none of its own.
        async Task<string> AskAt(string b)
        {
            using var client = SdkHttp.Create();
            // Well under the 60 s after which the other launches take the machine's lock over.
            client.Timeout = TimeSpan.FromSeconds(30);
            using var req = new HttpRequestMessage(HttpMethod.Get, ProDownloadUrl(b, plat, opts.Version, channel));
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", licenseKey);
            // Named with the SDK version (clearcote-sdk-dotnet/<v>): since 156-r51 a build can need a minimum
            // client (the persona token), and the route holds back a client that names no version.
            req.Headers.UserAgent.ParseAdd(ProMetaUserAgent);
            HttpResponseMessage? res = null;
            string body;
            try
            {
                res = await client.SendAsync(req).ConfigureAwait(false);
                body = await res.Content.ReadAsStringAsync().ConfigureAwait(false);
            }
            catch (Exception e) when (e is HttpRequestException or OperationCanceledException or IOException)
            {
                // No connection, a timeout, a reset.
                res?.Dispose();
                throw new ProSiteBusyException(string.IsNullOrEmpty(e.Message) ? e.GetType().Name : e.Message);
            }
            using (res)
            {
                if (!res.IsSuccessStatusCode)
                {
                    var status = (int)res.StatusCode;
                    var mitigated = res.Headers.Contains("x-vercel-mitigated");
                    if (IsLicenceVerdict(status, mitigated, body))
                        throw new Exception($"Clearcote PRO download not authorized (HTTP {status}): {body[..Math.Min(body.Length, 200)]}\n" +
                                            "Check your license key and that your plan is active.");
                    var what = mitigated ? "a challenge page from the site's host" : body[..Math.Min(body.Length, 120)];
                    throw new ProSiteBusyException($"HTTP {status}: {what}");
                }
                JsonDocument got;
                try { got = JsonDocument.Parse(body); }
                catch (JsonException e) { throw new ProSiteBusyException(e.Message); }
                using (got)
                {
                    if (got.RootElement.ValueKind != JsonValueKind.Object) throw new ProSiteBusyException("the answer is not a JSON object");
                    // Throws when it names no usable download, or when its signed manifest does not pass: such an
                    // answer is never kept, and nothing is downloaded on it.
                    VerifiedProRelease(got.RootElement, plat, pinned);
                    return got.RootElement.GetRawText();
                }
            }
        }

        async Task<string> Ask()
        {
            // Anything but a usable answer from the lease server (also its licence verdict) is asked of the website
            // once more: the website's answer is the one that counts.
            var raw = await License.WithPrimaryFallbackAsync(route, "pro-meta", AskAt).ConfigureAwait(false);
            KeepProMeta(metaId, raw); // only an answer that names a usable build
            return raw;
        }

        // An answer a peer kept while this call waited. It comes from the same file, so its manifest is checked like
        // any kept answer's; one that fails is no answer, and this call asks for itself.
        string? FromPeer()
        {
            var peer = RecentProMeta(metaId, NowSec() - askedAt);
            if (peer is null) return null;
            try
            {
                using var d = JsonDocument.Parse(peer);
                VerifiedProRelease(d.RootElement, plat, pinned);
                return peer;
            }
            catch { return null; }
        }

        string metaJson;
        try
        {
            // Only an answer a peer got while this call waited counts: a download always follows a fresh answer.
            metaJson = await SingleFlightAsync($"pro-meta-{metaId}", FromPeer, Ask,
                                               e => e is ProSiteBusyException).ConfigureAwait(false);
        }
        catch (Exception e) when (e is ProSiteBusyException or PeerFailedException)
        {
            var why = e is PeerFailedException ? "another launch on this machine just failed to reach it" : e.Message;
            keptRefused = null;
            var stale = RecentProMeta(metaId, ProMetaStaleMax.TotalSeconds);
            if (stale is not null && Installed(stale) is { } kept)
            {
                if (e is not PeerFailedException) // said once per failure, by the launch that asked
                    Console.Error.WriteLine($"[clearcote] the PRO build lookup at {where} failed ({why}); launching the " +
                                            "installed build the last answer named.");
                return kept;
            }
            // The last answer's manifest did not pass and there is no fresh answer to check: say that, and never
            // launch on it.
            if (keptRefused is not null)
                throw new ProManifestException(keptRefused.Reason,
                    $"{keptRefused.Message} (That was the last answer kept on this machine; the build lookup at {where} " +
                    $"failed ({why}), so there is no new one.)", keptRefused);
            throw new Exception($"Clearcote PRO: the build lookup at {where} failed ({why}) and no earlier answer names an " +
                                "installed build. Try again in a few minutes; if it keeps failing, contact support.");
        }

        using var doc = JsonDocument.Parse(metaJson);
        var meta = doc.RootElement;
        LogResolvedChannel(meta, channel, plat, opts.Quiet);
        // Checked here whichever way the answer came, right before it is used: nothing below (the installed-build
        // check, the archive download) runs on an answer whose signed manifest has not passed.
        var rel = VerifiedProRelease(meta, plat, pinned);

        var @base = Path.Combine(cacheRoot, rel.Tag);
        {
            var cached = Cached(@base, rel.Binary, opts.Quiet, repair: false, integrity: rel);
            if (cached is not null) return cached;
        }
        // An exact revision ("r48", "pro-…-r48") is a pin: the caller gets that build or an error, never another.
        var mayFallBack = !IsProRevisionSelector(opts.Version);
        CachedBuild? Fallback() => mayFallBack ? ProFallbackBuild(cacheRoot, rel, opts.Version, opts.Quiet) : null;
        string StandIn(CachedBuild fb, string why, long until)
        {
            // Always said, even when quiet: the caller asked for one build and is getting another.
            Console.Error.WriteLine($"[clearcote] {rel.Tag} is not installed and {why}; launching the installed {fb.Tag} instead " +
                                    $"(the download is tried again after {IsoTime(until)}).");
            return fb.Path;
        }

        var pending = ReadDownloadBackoff(cacheRoot, rel.Tag);
        if (pending is not null)
        {
            if (Fallback() is { } fb) return StandIn(fb, $"its download is paused ({pending.Reason})", pending.Until);
            if (pending.Status == 429)
                throw new Exception($"Clearcote PRO {rel.Tag} is not installed and its download is paused until " +
                                    $"{IsoTime(pending.Until)} ({pending.Reason}). {ProCacheHint}");
        }
        try
        {
            var exe = await FetchAndVerifyAsync(rel, @base, opts.Quiet).ConfigureAwait(false);
            ClearDownloadBackoff(cacheRoot, rel.Tag);
            return exe;
        }
        catch (Exception e)
        {
            var fb = Fallback();
            int? status = e is DownloadHttpException he ? he.Status : null;
            var firstLine = e.Message.Split('\n')[0];
            var reason = status is not null ? $"HTTP {status}" : firstLine[..Math.Min(firstLine.Length, 120)];
            if (status == 429)
                WriteDownloadBackoff(cacheRoot, rel.Tag, ((DownloadHttpException)e).RetryAfterSec ?? 60, 429, "download limit reached (HTTP 429)");
            else if (fb is not null)
                WriteDownloadBackoff(cacheRoot, rel.Tag, DownloadBackoffSec, status, $"download failed: {reason}");
            var pause = ReadDownloadBackoff(cacheRoot, rel.Tag);
            if (fb is not null)
                return StandIn(fb, $"its download failed ({reason})", pause?.Until ?? NowMs() + DownloadBackoffSec * 1000L);
            if (status == 429) throw new Exception($"{e.Message}\n{ProCacheHint}", e);
            throw;
        }
    }

    /// The site's own advice on a 429, kept short here; the route's error text has the full sentence.
    private const string ProCacheHint =
        "Keep the downloaded build: point CLEARCOTE_CACHE at a directory that survives restarts, " +
        "so each machine downloads a new build once instead of on every start.";

    // ── PRO download backoff + fall-back to an installed build ───────────────
    // A new release used to break every launch that could not download it: the SDK asked for "latest", found
    // it missing from the cache, and threw on any failed download -- a 429 from the per-licence download budget
    // included -- while an older build sat verified on disk. A caller that relaunches on failure then hit the
    // route in a tight loop (CR 2026-10-24: one licence, 4,048 attempts in a day). Now a failed download of a
    // newer build launches the newest installed build of the same Chromium major (unless the caller pinned an
    // exact revision), and the failure is remembered in <cache>/.download-backoff-<tag>.json until the server's
    // Retry-After (429) or for 5 minutes (anything else), so the launches in between skip the attempt. Without
    // an installed build to fall back on, a 429 backoff fails the launch at once with the time it ends instead
    // of asking again. The file is shared with the Node and Python SDKs: {until (epoch ms), status, reason}.
    private const int DownloadBackoffSec = 300;
    private const int DownloadBackoffMaxSec = 86_400;

    /// A pending download backoff: <see cref="Until"/> in epoch milliseconds, as download.ts writes it.
    internal sealed record DownloadBackoff(long Until, int? Status, string Reason);

    private static long NowMs() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

    private static string IsoTime(long epochMs) =>
        DateTimeOffset.FromUnixTimeMilliseconds(epochMs).UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", System.Globalization.CultureInfo.InvariantCulture);

    private static string BackoffPath(string cacheRoot, string tag) =>
        Path.Combine(cacheRoot, $".download-backoff-{Regex.Replace(tag, @"[^A-Za-z0-9_.-]", "_")}.json");

    /// The pending backoff for a tag; null when none, expired, or unreadable.
    internal static DownloadBackoff? ReadDownloadBackoff(string cacheRoot, string tag, long? now = null)
    {
        var t = now ?? NowMs();
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(BackoffPath(cacheRoot, tag)));
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object || !root.TryGetProperty("until", out var u) || u.ValueKind != JsonValueKind.Number)
                return null;
            var until = (long)u.GetDouble();
            if (until <= t) return null;
            // A deadline further out than the cap is no proof of anything (a clock jumped, a hand-edited file).
            if (until - t > DownloadBackoffMaxSec * 1000L) return null;
            int? status = root.TryGetProperty("status", out var st) && st.ValueKind == JsonValueKind.Number ? (int)st.GetDouble() : null;
            var reason = root.TryGetProperty("reason", out var r) && r.ValueKind == JsonValueKind.String ? r.GetString() ?? "" : "";
            return new DownloadBackoff(until, status, reason);
        }
        catch { return null; }
    }

    /// Best-effort, like the metadata cache: a backoff file is never a reason to fail a launch. Written to a
    /// temporary file and renamed into place, so another process never reads half of it.
    private static void WriteDownloadBackoff(string cacheRoot, string tag, int seconds, int? status, string reason)
    {
        var path = BackoffPath(cacheRoot, tag);
        var until = NowMs() + Math.Min(Math.Max(seconds, 1), DownloadBackoffMaxSec) * 1000L;
        var tmp = $"{path}.tmp-{Convert.ToHexString(RandomNumberGenerator.GetBytes(4)).ToLowerInvariant()}";
        try
        {
            Directory.CreateDirectory(cacheRoot);
            File.WriteAllText(tmp, JsonSerializer.Serialize(new { until, status, reason }));
            File.Move(tmp, path, overwrite: true);
        }
        catch { TryDelete(tmp); }
    }

    private static void ClearDownloadBackoff(string cacheRoot, string tag) => TryDelete(BackoffPath(cacheRoot, tag));

    /// "pro-155.0.8059.39-r48": the Chromium version and the revision.
    private static readonly Regex ProTagRe = new(@"^pro-(\d+(?:\.\d+){3})-r(\d+)$");

    /// The newest installed, intact PRO build that may stand in for <paramref name="rel"/>: same Chromium major
    /// (same exact version when the caller asked for one), never <paramref name="rel"/> itself, highest revision
    /// first. Null when none. Checked without repair: a damaged tree is skipped, never touched.
    internal static CachedBuild? ProFallbackBuild(string cacheRoot, ReleaseInfo rel, string? selector, bool quiet)
    {
        var m = ProTagRe.Match(rel.Tag);
        var want = m.Success ? m.Groups[1].Value : rel.Version;
        var major = want.Split('.')[0];
        var exact = Regex.IsMatch((selector ?? "").Trim(), @"^\d+(?:\.\d+){3}$");
        if (major.Length == 0 || !Directory.Exists(cacheRoot)) return null;
        var candidates = new List<(string Tag, long Rev)>();
        try
        {
            foreach (var dir in Directory.EnumerateDirectories(cacheRoot))
            {
                var name = Path.GetFileName(dir);
                var t = ProTagRe.Match(name);
                if (name == rel.Tag || !t.Success || !long.TryParse(t.Groups[2].Value, out var rev)) continue;
                var version = t.Groups[1].Value;
                if (version.Split('.')[0] != major || (exact && version != want)) continue;
                candidates.Add((name, rev));
            }
        }
        catch { return null; }
        foreach (var c in candidates.OrderByDescending(c => c.Rev))
        {
            var exe = Cached(Path.Combine(cacheRoot, c.Tag), rel.Binary, quiet, repair: false);
            if (exe is not null) return new CachedBuild(c.Tag, exe);
        }
        return null;
    }

    // ── Version catalog resolver ─────────────────────────────────────────────
    private static readonly JsonSerializerOptions CatalogJsonOpts = new() { PropertyNameCaseInsensitive = true };

    // Catalog platform key for this OS (matches the /download/pro platform param): "windows", "linux",
    // "macos" (Apple Silicon; throws on an Intel Mac), or null.
    private static string? PlatKey() => Release.ProPlatformKey();

    /// Compare version strings numerically: "150.0.7871.115" > "149.0.7827.114".
    private static int VerCmp(string a, string b)
    {
        int[] Parts(string v) => Regex.Matches(v ?? "", @"\d+").Take(4).Select(m => int.Parse(m.Value)).ToArray();
        var x = Parts(a); var y = Parts(b);
        for (var i = 0; i < 4; i++)
        {
            var d = (i < x.Length ? x[i] : 0) - (i < y.Length ? y[i] : 0);
            if (d != 0) return d;
        }
        return 0;
    }

    // ── One request per machine ──────────────────────────────────────────────
    // The site's host (Vercel) answers a burst of requests from one address with a 403 challenge page and keeps
    // challenging that address for minutes (a customer starting ~25 browsers 1-2 s apart was cut off for 3-4
    // minutes; with a PRO licence that failed the launches). Every launch that needs the catalog or the PRO answer
    // and finds none kept first takes ~/.clearcote/<name>.lock: the process holding it asks the site, the others
    // wait (at most FlightWaitSeconds) for the answer it keeps. When the holder's request failed (it leaves
    // <name>.failed), the others do not ask again for FlightFailedQuietSeconds and use their fall-back. The file
    // names and times are the ones the Python and Node SDKs use, so processes of every SDK on a machine share them.

    /// How long a launch waits for the holder's answer before it asks itself (tests shorten it).
    internal static double FlightWaitSeconds = 45;
    /// A lock this old belongs to a process that died while asking: taken over.
    internal const double FlightStaleSeconds = 60;
    /// How long after a failed request the other launches use their fall-back instead of asking again.
    internal const double FlightFailedQuietSeconds = 30;

    /// Another process on this machine just asked and failed: do not ask again right now.
    internal sealed class PeerFailedException : Exception
    {
        public PeerFailedException(string name) : base($"another launch on this machine just failed to ask for {name}") { }
    }

    private static double NowSec() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

    /// True when this process took the lock, false while another process holds a live one. A lock that can't be
    /// made (read-only home) is no reason to fail: true, and this process just asks.
    private static bool FlightTake(string lockPath)
    {
        for (var i = 0; i < 3; i++)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(lockPath)!);
                using var fs = new FileStream(lockPath, FileMode.CreateNew, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete);
                try { fs.Write(System.Text.Encoding.ASCII.GetBytes(Environment.ProcessId.ToString(System.Globalization.CultureInfo.InvariantCulture))); }
                catch { /* the pid is only for a person looking */ }
                return true;
            }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException)
            {
                var lockFile = new FileInfo(lockPath);
                if (!lockFile.Exists) continue; // just released (or it can't be made): try again
                // A file made a moment ago can carry a time a little after this clock's reading: a small negative
                // age is a live lock, not a stale one.
                var age = (DateTime.UtcNow - lockFile.LastWriteTimeUtc).TotalSeconds;
                if (Math.Abs(age) < FlightStaleSeconds) return false;
                TryDelete(lockPath);
            }
            catch { return true; }
        }
        return true;
    }

    private static bool RecentlyFailed(string failedPath)
    {
        var failed = new FileInfo(failedPath);
        if (!failed.Exists) return false;
        var age = (DateTime.UtcNow - failed.LastWriteTimeUtc).TotalSeconds;
        return Math.Abs(age) < FlightFailedQuietSeconds; // a small negative age: just written, as for the lock
    }

    /// <paramref name="readKept"/>() when an answer is kept, else <paramref name="ask"/>() from at most one process
    /// on this machine at a time. Throws <see cref="PeerFailedException"/> when another process asked within
    /// FlightFailedQuietSeconds and failed with an error <paramref name="transient"/> accepts (a licence verdict is
    /// not one: each process hears it for itself).
    internal static async Task<T> SingleFlightAsync<T>(string name, Func<T?> readKept, Func<Task<T>> ask, Func<Exception, bool>? transient = null)
        where T : class
    {
        var @base = Path.Combine(Native.ClearcoteDir, name);
        string lockPath = @base + ".lock", failedPath = @base + ".failed";
        var deadline = DateTime.UtcNow.AddSeconds(FlightWaitSeconds);
        while (true)
        {
            if (FlightTake(lockPath))
            {
                try
                {
                    if (readKept() is { } kept) return kept; // a peer may have finished between the caller's look and the lock
                    if (RecentlyFailed(failedPath)) throw new PeerFailedException(name);
                    T got;
                    try
                    {
                        got = await ask().ConfigureAwait(false);
                    }
                    catch (Exception e) when (transient?.Invoke(e) ?? true)
                    {
                        try
                        {
                            Directory.CreateDirectory(Native.ClearcoteDir);
                            File.WriteAllBytes(failedPath, Array.Empty<byte>());
                            File.SetLastWriteTimeUtc(failedPath, DateTime.UtcNow); // an existing file: its time moves
                        }
                        catch { /* best-effort: the others just ask */ }
                        throw;
                    }
                    TryDelete(failedPath);
                    return got;
                }
                finally
                {
                    TryDelete(lockPath);
                }
            }
            if (readKept() is { } peer) return peer;
            if (DateTime.UtcNow >= deadline) return await ask().ConfigureAwait(false); // the holder is stuck: ask anyway
            await Task.Delay(200 + Random.Shared.Next(0, 300)).ConfigureAwait(false); // timing spread, not a secret
        }
    }

    // ── Version catalog cache ────────────────────────────────────────────────
    // The catalog answer is kept in this process and in ~/.clearcote/catalog.json as {at, url, catalog} (at in
    // epoch seconds), so many launches from one machine ask the site once per CatalogTtl and not once each. A
    // burst of requests from one address is answered by the site's host with a 403 challenge page (25 browsers
    // started together were enough), which used to end in the bundled snapshot.

    /// How long a kept catalog answer is used without asking again.
    internal static readonly TimeSpan CatalogTtl = TimeSpan.FromSeconds(600);
    /// Each process adds its own 0-300 s, so processes started together do not all ask again at the same moment.
    internal const double CatalogTtlSpreadSeconds = 300;
    /// A kept answer this old is still preferred over the bundled snapshot when the catalog can't be reached.
    internal static readonly TimeSpan CatalogStaleMax = TimeSpan.FromDays(7);
    /// This process's share of the spread, in seconds (tests set it).
    internal static double? CatalogSpreadSeconds;
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, (double At, string Url, Catalog Catalog)> CatalogMemo = new();

    /// Forget this process's kept catalog (tests).
    internal static void ForgetCatalog() => CatalogMemo.Clear();

    internal static string CatalogPath() => Path.Combine(Native.ClearcoteDir, "catalog.json");

    private static double CatalogTtlSeconds()
    {
        CatalogSpreadSeconds ??= Random.Shared.NextDouble() * CatalogTtlSpreadSeconds;
        return CatalogTtl.TotalSeconds + CatalogSpreadSeconds.Value;
    }

    private static Catalog? ParseCatalog(string json)
    {
        var cat = JsonSerializer.Deserialize<Catalog>(json, CatalogJsonOpts);
        return cat is { Builds.Count: > 0 } ? cat : null;
    }

    /// The catalog kept for <paramref name="url"/> when younger than <paramref name="maxAgeSeconds"/> (this
    /// process first, then the file another process may have written), or null. An unreadable file is a miss.
    private static Catalog? KeptCatalog(string url, double maxAgeSeconds)
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
        // A time ahead of this clock is no proof of age: a miss.
        bool Young(double at) => now - at >= 0 && now - at < maxAgeSeconds;
        var path = CatalogPath();
        if (CatalogMemo.TryGetValue(path, out var memo) && memo.Url == url && Young(memo.At)) return memo.Catalog;
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(path));
            var root = doc.RootElement;
            if (root.ValueKind == JsonValueKind.Object
                && root.TryGetProperty("at", out var at) && at.ValueKind == JsonValueKind.Number && Young(at.GetDouble())
                && root.TryGetProperty("url", out var u) && u.ValueKind == JsonValueKind.String && u.GetString() == url
                && root.TryGetProperty("catalog", out var c) && c.ValueKind == JsonValueKind.Object
                && ParseCatalog(c.GetRawText()) is { } cat)
            {
                CatalogMemo[path] = (at.GetDouble(), url, cat);
                return cat;
            }
        }
        catch { /* missing or unreadable */ }
        return null;
    }

    /// Keep a usable answer (never a failure). Best-effort: written to a temporary file and renamed into place,
    /// so another process never reads half of it.
    private static void KeepCatalog(string url, Catalog cat, string catalogJson)
    {
        var at = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
        var path = CatalogPath();
        CatalogMemo[path] = (at, url, cat);
        try
        {
            Directory.CreateDirectory(Native.ClearcoteDir);
            var tmp = $"{path}.tmp-{Convert.ToHexString(RandomNumberGenerator.GetBytes(4)).ToLowerInvariant()}";
            File.WriteAllText(tmp, $"{{\"at\":{at.ToString("R", System.Globalization.CultureInfo.InvariantCulture)},\"url\":{JsonSerializer.Serialize(url)},\"catalog\":{catalogJson}}}");
            try { File.Move(tmp, path, overwrite: true); }
            catch { TryDelete(tmp); }
        }
        catch { /* this process still has it */ }
    }

    /// The public version catalog. An answer is reused for about 10-15 minutes, by this process and others on the
    /// machine. When the live catalog is unreachable, the last kept answer (up to a week old) is used; without
    /// one, the bundled snapshot.
    internal static async Task<Catalog> FetchCatalogAsync(bool quiet)
    {
        var url = Release.CatalogUrl;
        if (KeptCatalog(url, CatalogTtlSeconds()) is { } kept) return kept;

        async Task<Catalog> Ask()
        {
            var json = await FetchTextAsync(url).ConfigureAwait(false);
            var cat = ParseCatalog(json) ?? throw new Exception("the catalog answer names no builds");
            KeepCatalog(url, cat, json);
            return cat;
        }

        string why;
        try
        {
            return await SingleFlightAsync("catalog", () => KeptCatalog(url, CatalogTtlSeconds()), Ask).ConfigureAwait(false);
        }
        catch (PeerFailedException)
        {
            if (KeptCatalog(url, CatalogStaleMax.TotalSeconds) is { } peerStale) return peerStale; // said once, by the launch that failed
            why = "another launch on this machine just failed to reach it";
        }
        catch (Exception e)
        {
            why = e.Message;
        }
        var stale = KeptCatalog(url, CatalogStaleMax.TotalSeconds);
        Log(quiet, $"version catalog unreachable ({why}); using {(stale != null ? "the last answer kept on this machine" : "the bundled snapshot")}");
        return stale ?? Release.CatalogFallback;
    }

    /// Resolve a version selector against the public catalog, VALIDATING that it exists (and is
    /// reachable for its tier) BEFORE any download — so a bad request fails fast with a helpful message
    /// instead of getting stuck. <paramref name="selector"/> may be a bare major ("150"), an exact
    /// version, or "latest". Throws when the version doesn't exist for this OS, or when it's a PRO build
    /// and <paramref name="hasLicense"/> is false.
    public static async Task<VersionPlan> ResolveVersionAsync(string selector, bool hasLicense, bool quiet = false)
    {
        var cat = await FetchCatalogAsync(quiet).ConfigureAwait(false);
        return ResolveFromCatalog(cat, selector, hasLicense);
    }

    /// Best-effort resolved browser build (version string) this launch will run, for lease TELEMETRY
    /// only. Never throws (a launch must never fail over telemetry). An exact "X.Y.Z.W" selector is
    /// returned as-is (no network); a bare major / "latest" / empty is resolved against the catalog
    /// (empty -&gt; newest usable, matching the binary path). Any failure falls back to the pinned build.
    public static async Task<string?> ResolvedEngineVersionAsync(string? selector, bool hasLicense, bool quiet = true)
    {
        try
        {
            var sel = (selector ?? "").Trim();
            if (System.Text.RegularExpressions.Regex.IsMatch(sel, @"^\d+(?:\.\d+){3}$")) return sel;
            if (IsProRevisionSelector(sel))
            {
                // "150.0.7871.114-r7" -> the version; bare "r7" -> the pinned baseline version.
                var m = Regex.Match(sel, @"^(\d+(?:\.\d+){3})-r\d+$", RegexOptions.IgnoreCase);
                return m.Success ? m.Groups[1].Value : Release.Current.Version;
            }
            var plan = await ResolveVersionAsync(string.IsNullOrEmpty(sel) ? "latest" : sel, hasLicense, quiet).ConfigureAwait(false);
            return plan.Kind == "pro" ? plan.Version : plan.Rel?.Version;
        }
        catch { return Release.Current.Version; }
    }

    /// <paramref name="builds"/> plus this SDK's pinned open build, when the catalog lists only the PRO build of
    /// that major. For keyless callers only: without it Version = "158" says "PRO build" although the default
    /// launch runs the open 158. With a licence key the catalog is used as it is (Version = "158" stays PRO).
    private static List<CatalogBuild> WithPinnedOpenBuild(List<CatalogBuild> builds, string freePlat)
    {
        var pin = freePlat switch
        {
            "windows" => Release.Windows,
            "macos" => Release.Macos,
            "linux-arm64" => Release.LinuxArm64,
            _ => Release.Linux,
        };
        var major = int.Parse(pin.Version.Split('.')[0]);
        var same = builds.Where(b => b.Major == major).ToList();
        if (same.Count == 0 || same.Any(b => b.Tier == "free")) return builds;
        return builds.Append(new CatalogBuild
        {
            Major = major, Version = pin.Version, Tier = "free", Tag = pin.Tag,
            Platforms = new Dictionary<string, CatalogPlatform>
            {
                [freePlat] = new() { Asset = pin.Asset, Url = pin.Url, Sha256 = pin.Sha256, ExeSha256 = pin.ExeSha256, Size = pin.Size, Archive = pin.Archive, Binary = pin.Binary },
            },
        }).ToList();
    }

    /// Pure validate-first resolution against an in-memory catalog (no I/O).
    public static VersionPlan ResolveFromCatalog(Catalog cat, string selector, bool hasLicense)
    {
        var plat = PlatKey() ?? throw new Exception("Clearcote ships Windows x64, Linux x64/arm64 and macOS arm64 only.");
        // The free builds are looked up under the open key ("linux-arm64" on a Linux arm64 host), the PRO builds
        // under the PRO key, which has no arm64 variant.
        var freePlat = Release.OpenPlatformKey() ?? plat;
        string Key(CatalogBuild b) => b.Tier == "pro" ? plat : freePlat;
        var builds = cat.Builds.Where(b => b.Platforms.ContainsKey(Key(b))).ToList();
        if (!hasLicense) builds = WithPinnedOpenBuild(builds, freePlat);
        var sel = (selector ?? "").Trim();

        List<CatalogBuild> cands;
        if (Regex.IsMatch(sel, "^(latest|newest)$", RegexOptions.IgnoreCase))
            cands = builds.Where(b => b.Tier == "free" || hasLicense).ToList(); // newest ACCESSIBLE
        else if (Regex.IsMatch(sel, @"^\d+$"))
            cands = builds.Where(b => b.Major.ToString() == sel).ToList();       // bare major
        else
            cands = builds.Where(b => b.Version == sel).ToList();                // exact version

        if (cands.Count == 0)
        {
            var avail = string.Join(", ", builds.Select(b => $"{b.Version} ({b.Tier})"));
            throw new Exception($"No Clearcote build matches version '{selector}' for {freePlat}. Available: {(avail.Length > 0 ? avail : "none")}.");
        }
        var pick = cands.Aggregate((a, b) => VerCmp(b.Version, a.Version) > 0 ? b : a);

        if (pick.Tier == "pro" && !hasLicense)
        {
            var free = string.Join(", ", builds.Where(b => b.Tier == "free").Select(b => b.Version));
            throw new Exception(
                $"Clearcote {pick.Version} is a PRO build and isn't public yet — set a license key (CLEARCOTE_LICENSE_KEY, or pass LicenseKey) to use it.\n" +
                $"  Free versions you can use without a key: {(free.Length > 0 ? free : "none")}.");
        }
        if (pick.Tier == "pro") return new VersionPlan("pro", null, pick.Version);

        var p = pick.Platforms[freePlat];
        if (string.IsNullOrEmpty(p.Url) || string.IsNullOrEmpty(p.Sha256))
            throw new Exception($"Clearcote {pick.Version} is marked free but the catalog has no download for {freePlat}.");
        var glob = freePlat == "linux-arm64" ? freePlat : $"{freePlat}-x64";
        var rel = new ReleaseInfo
        {
            // a platform entry names its own release when it ships from another tag than the build
            Tag = !string.IsNullOrEmpty(p.Tag) ? p.Tag : string.IsNullOrEmpty(pick.Tag) ? $"v-{pick.Version}" : pick.Tag,
            Version = pick.Version,
            Asset = p.Asset ?? $"clearcote-{pick.Version}-{glob}.{(p.Archive == "zip" ? "zip" : "tar.xz")}",
            Url = p.Url!,
            Sha256 = p.Sha256!,
            ExeSha256 = p.ExeSha256 ?? "",
            Size = p.Size,
            Os = plat,
            Archive = p.Archive,
            Binary = p.Binary,
            AssetGlob = glob,
            Unpinned = false, // catalog sha256 is the trust anchor -> sha256-only verify, like a pin
        };
        return new VersionPlan("free", rel, null);
    }

    /// True when the selector pins a specific PRO REBUILD, e.g. "r7" or "150.0.7871.114-r7".
    /// Revisions are the same Chromium version rebuilt, so they never appear in the public version
    /// catalog (ResolveFromCatalog would reject them) and are PRO-only. The authenticated download
    /// route (which knows PRO_CATALOG_JSON) resolves the revision; the SDK just recognises the shape.
    public static bool IsProRevisionSelector(string? selector) =>
        Regex.IsMatch((selector ?? "").Trim(), @"(?:^|-)r\d+$", RegexOptions.IgnoreCase);

    /// Resolve a version selector to a downloaded, verified binary path (free from GitHub, pro via the licensed route).
    /// <paramref name="releaseChannel"/> is forwarded to the PRO route (null = CLEARCOTE_RELEASE_CHANNEL)
    /// and validated here, so a typo throws on the pinned-version path too.
    public static async Task<string> EnsureVersionAsync(string selector, string? licenseKey = null,
        string? apiBase = null, string? cacheDir = null, bool quiet = false, ReleaseChannel? releaseChannel = null)
    {
        var channel = ResolveReleaseChannel(releaseChannel);
        // A PRO revision pin ("r7" / "150.0.7871.114-r7") isn't in the public catalog — it's a
        // licensed rebuild. Route it straight to the PRO download (which resolves the revision).
        if (IsProRevisionSelector(selector))
        {
            if (string.IsNullOrEmpty(licenseKey))
                throw new Exception(
                    $"Clearcote '{selector}' is a PRO revision — set a license key (CLEARCOTE_LICENSE_KEY, or pass LicenseKey) to pin it.");
            return await ProEnsureBinaryAsync(licenseKey!,
                new ProDownloadOptions { ApiBase = apiBase, CacheDir = cacheDir, Quiet = quiet, Version = selector, ReleaseChannel = channel }).ConfigureAwait(false);
        }

        var plan = await ResolveVersionAsync(selector, !string.IsNullOrEmpty(licenseKey), quiet).ConfigureAwait(false);
        if (plan.Kind == "pro")
            // The route is asked for the catalog's version; the manifest is held to what the caller wrote.
            return await ProEnsureAsync(licenseKey!,
                new ProDownloadOptions { ApiBase = apiBase, CacheDir = cacheDir, Quiet = quiet, Version = plan.Version, ReleaseChannel = channel },
                selector).ConfigureAwait(false);

        var rel = plan.Rel!;
        var @base = Path.Combine(cacheDir ?? Native.CacheRoot(), rel.Tag);
        {
            var cached = Cached(@base, rel.Binary, quiet, repair: false, integrity: rel);
            if (cached is not null) return cached;
        }
        return await FetchAndVerifyAsync(rel, @base, quiet).ConfigureAwait(false);
    }

    /// Ensure the free Clearcote binary is present and verified; return the chrome path. Cached per tag.
    public static async Task<string> EnsureBinaryAsync(DownloadOptions? opts = null)
    {
        opts ??= new DownloadOptions();
        var cacheRoot = opts.CacheDir ?? Native.CacheRoot();
        if (Release.PlatformRelease() is null)
        {
            // Fail before downloading a build that cannot run here (this used to fetch the ~245 MB Windows
            // zip on a Mac).
            var hint = Native.OsTag == "macos"
                ? "The macOS builds are Apple Silicon only: on an Intel Mac use the Docker image (Docker = true). "
                : "";
            throw new PlatformNotSupportedException(
                $"The free Clearcote build ships Windows x64, Linux x64/arm64 and macOS arm64 binaries — there is none for this '{Native.OsTag}' machine. " +
                $"{hint}Or set ExecutablePath to a compatible binary.");
        }
        var pin = Release.PlatformRelease()!;   // Release.Current, unless a test fakes the OS after start-up

        ReleaseInfo rel;
        if (AutoUpdateRequested(opts.AutoUpdate))
        {
            var latest = await ResolveLatestAsync(opts.Quiet).ConfigureAwait(false);
            rel = latest is not null && latest.Tag == pin.Tag
                ? pin with { Unpinned = false }  // newest IS pinned — use the audited hashes
                : latest ?? pin with { Unpinned = false };
        }
        else
        {
            rel = pin with { Unpinned = false };
        }

        var @base = Path.Combine(cacheRoot, rel.Tag);
        {
            var cached = Cached(@base, rel.Binary, opts.Quiet, repair: false, integrity: rel);
            if (cached is not null) return cached;
        }
        return await FetchAndVerifyAsync(rel, @base, opts.Quiet).ConfigureAwait(false);
    }
}
