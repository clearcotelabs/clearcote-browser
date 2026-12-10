using Xunit;

namespace Clearcote.Tests;

/// What Google's seed switches ON in Chrome 159 (2026-12-10): navigator.globalPrivacyControl on 7 of 7
/// used Windows profiles. Sent for a 159+ engine with a Windows claim, as the Node and Python SDKs do.
public class ChromeSeedEnableTests
{
    private const string Gpc = "--enable-blink-features=GlobalPrivacyControl";

    [Fact]
    public void Only_159_plus_with_a_windows_claim()
    {
        Assert.Equal(new[] { Gpc }, LaunchOpts.ChromeSeedEnableArgs(159, "windows"));
        Assert.Equal(new[] { Gpc }, LaunchOpts.ChromeSeedEnableArgs(161, "Windows"));
        Assert.Empty(LaunchOpts.ChromeSeedEnableArgs(158, "windows"));
        Assert.Empty(LaunchOpts.ChromeSeedEnableArgs(null, "windows"));
        foreach (var p in new[] { "macos", "linux", "android", null }) Assert.Empty(LaunchOpts.ChromeSeedEnableArgs(159, p));
    }

    [Fact]
    public void The_callers_own_args_decide()
    {
        Assert.Empty(LaunchOpts.ChromeSeedEnableArgs(159, "windows", new[] { Gpc }));
        Assert.Empty(LaunchOpts.ChromeSeedEnableArgs(159, "windows", new[] { "--disable-blink-features=Foo, GlobalPrivacyControl" }));
        Assert.Equal(new[] { Gpc }, LaunchOpts.ChromeSeedEnableArgs(159, "windows", new[] { "--enable-blink-features=Foo" }));
    }

    [Fact]
    public void MergeFeatureFlags_keeps_one_blink_switch_of_each()
    {
        Assert.Equal(new[] { "--lang=fi", "--enable-blink-features=GlobalPrivacyControl,Foo" },
            LaunchOpts.MergeFeatureFlags(new[] { Gpc, "--lang=fi", "--enable-blink-features=Foo,GlobalPrivacyControl" }));
        Assert.Equal(new[] { "--disable-blink-features=A,B" },
            LaunchOpts.MergeFeatureFlags(new[] { "--disable-blink-features=A", "--disable-blink-features=B" }));
    }

    [Fact]
    public void EngineMajorFromExe_reads_the_version_file_then_the_cache_folder()
    {
        var d = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cc-major-" + System.Guid.NewGuid().ToString("N"));
        try
        {
            var a = System.IO.Path.Combine(d, "a");
            System.IO.Directory.CreateDirectory(a);
            System.IO.File.WriteAllText(System.IO.Path.Combine(a, "chrome.exe"), "");
            System.IO.File.WriteAllText(System.IO.Path.Combine(a, "159.0.8154.59.manifest"), "");
            Assert.Equal(159, LaunchOpts.EngineMajorFromExe(System.IO.Path.Combine(a, "chrome.exe")));
            var b = System.IO.Path.Combine(d, "pro-158.0.8127.36-r72", "browser");
            System.IO.Directory.CreateDirectory(b);
            Assert.Equal(158, LaunchOpts.EngineMajorFromExe(System.IO.Path.Combine(b, "chrome.exe")));
            var c = System.IO.Path.Combine(d, "v0.1.0-pre.26", "browser");
            System.IO.Directory.CreateDirectory(c);
            Assert.Null(LaunchOpts.EngineMajorFromExe(System.IO.Path.Combine(c, "chrome")));
            Assert.Null(LaunchOpts.EngineMajorFromExe(null));
        }
        finally
        {
            if (System.IO.Directory.Exists(d)) System.IO.Directory.Delete(d, true);
        }
    }
}
