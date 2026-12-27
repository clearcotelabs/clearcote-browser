using System.Security.Cryptography;
using System.Text;

namespace Clearcote;

/// Playwright's own page events, under names a page cannot listen for (mirrors sdk/python/clearcote/_pwevents.py).
///
/// Before many actions (click, fill, hover, text and attribute reads) Playwright's injected script dispatches
/// __playwright_reset_targets__ on the document and __playwright_mark_target__ on the element, for its trace
/// recorder; __playwright_global_listeners_check__ goes to window when the page replaces its &lt;html&gt; element. Any
/// page can listen for those fixed names and learn that Playwright drives the browser. The driver the SDK starts
/// gets random ones: a small script, loaded into it with NODE_OPTIONS --require, renames them in Playwright's
/// source as it is loaded. Nothing in the Playwright package is changed, and a driver the caller starts with
/// Playwright.CreateAsync() is left alone. CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS=1 turns it off.
internal static class PwEvents
{
    internal const string KeepVariable = "CLEARCOTE_KEEP_PLAYWRIGHT_EVENTS";
    private const string NodeOptionsVariable = "NODE_OPTIONS";
    private static int _warned;

    /// Kept identical to DRIVER_SCRIPT in the Python SDK's _pwevents.py (its tests check).
    internal static readonly string DriverScript = """
'use strict';
// Written by the Clearcote SDK and loaded into the Playwright driver it starts. Playwright's page events get
// random names, so a page cannot listen for them. Nothing in the Playwright package is changed on disk.
const Module = require('module');
const names = /__playwright_(?:mark_target|unmark_target|reset_targets|(?:snapshotter_)?global_listeners_check)__/g;
// Up to 1.46 the event was called __playwright_target__, which is also the name of a trace attribute that must stay.
const older = /((?:CustomEvent|addEventListener)\(\s*\\*["'])__playwright_target__/g;
const base = require('crypto').randomBytes(8).toString('hex').replace(/[0-9]/g, (d) => 'ghijklmnop'[d]);
const renamed = new Map();
const rename = (name) => {
  if (!renamed.has(name)) renamed.set(name, base + 'qrstuvwxyz'[renamed.size]);
  return renamed.get(name);
};
const compile = Module.prototype._compile;
Module.prototype._compile = function (content, filename, ...rest) {
  if (typeof content === 'string' && /[\\/]lib[\\/]/.test(String(filename)) && content.includes('__playwright_'))
    content = content.replace(names, rename).replace(older, (_, call) => call + rename('__playwright_target__'));
  return compile.call(this, content, filename, ...rest);
};
// This option was for the driver alone: the browser and anything else it starts get the caller's own value.
const options = process.env.NODE_OPTIONS || '';
const own = options.lastIndexOf('--require "');
if (own > 0) process.env.NODE_OPTIONS = options.slice(0, own).trimEnd();
else if (own === 0) delete process.env.NODE_OPTIONS;
""".ReplaceLineEndings("\n") + "\n";

    internal static bool Enabled() => Environment.GetEnvironmentVariable(KeepVariable) is null or "" or "0";

    private static void Warn(string reason)
    {
        if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("CLEARCOTE_NO_WARN"))) return;
        if (Interlocked.Exchange(ref _warned, 1) == 0)
            Console.Error.WriteLine($"clearcote: Playwright's page events keep their own names, which a page can listen for: {reason}");
    }

    /// The script as a file (~/.clearcote/pw-driver-&lt;hash&gt;.cjs), written once per version; null when it can be
    /// neither found nor written.
    internal static string? DriverScriptPath(string? folder = null)
    {
        folder ??= Native.ClearcoteDir;
        var data = Encoding.UTF8.GetBytes(DriverScript);
        // .cjs: Node reads a .js file as an ES module, and the driver dies, when a package.json in the home folder
        // or above it says "type": "module".
        var path = Path.Combine(folder, $"pw-driver-{Convert.ToHexString(SHA256.HashData(data))[..12].ToLowerInvariant()}.cjs");
        bool Written()
        {
            try { return File.Exists(path) && File.ReadAllBytes(path).AsSpan().SequenceEqual(data); }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return false; }
        }
        if (Written()) return path;
        var tmp = $"{path}.{Guid.NewGuid():N}.tmp";
        try
        {
            Directory.CreateDirectory(folder);
            File.WriteAllBytes(tmp, data);
            File.Move(tmp, path, overwrite: true);   // whole or not at all, for a launch reading it at the same time
            return path;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            try { File.Delete(tmp); } catch (Exception x) when (x is IOException or UnauthorizedAccessException) { }
            return Written() ? path : null;
        }
    }

    /// The caller's NODE_OPTIONS plus the script. Inside the quotes Node reads a backslash as an escape.
    internal static string NodeOptions(string? current, string path)
    {
        var quoted = OperatingSystem.IsWindows() ? path.Replace('\\', '/') : path.Replace("\\", "\\\\").Replace("\"", "\\\"");
        return $"{(current ?? "").Trim()} --require \"{quoted}\"".Trim();
    }

    /// Start a driver that has the script. Microsoft.Playwright takes no environment for its driver, which inherits
    /// this process's, so NODE_OPTIONS is set for the length of the start and then put back (callers hold PwLock).
    internal static async Task<T> StartAsync<T>(Func<Task<T>> start)
    {
        if (!Enabled()) return await start().ConfigureAwait(false);
        var path = DriverScriptPath();
        if (path is null)
        {
            Warn("could not write to ~/.clearcote");
            return await start().ConfigureAwait(false);
        }
        var before = Environment.GetEnvironmentVariable(NodeOptionsVariable);
        Environment.SetEnvironmentVariable(NodeOptionsVariable, NodeOptions(before, path));
        try { return await start().ConfigureAwait(false); }
        finally { Environment.SetEnvironmentVariable(NodeOptionsVariable, before); }
    }
}
