using System.Text;
using Xunit;

namespace Clearcote.Tests;

/// Unpacking the Linux .tar.xz browser archive without the system xz (Download.UnpackTarXz / ExtractTarXz),
/// on the same fixtures as the Node SDK's untarxz tests.
public class UnpackTarXzTests : IDisposable
{
    private static readonly string Data = Path.Combine(AppContext.BaseDirectory, "untarxz");
    private static readonly string Long = "browser/locales/" + string.Concat(Enumerable.Repeat("very-long-directory-name-", 5)) + "nested/resource-file.pak";
    private readonly string _dir = Directory.CreateTempSubdirectory("cc-untarxz-").FullName;
    private readonly Action<string, string> _realRunner = Download.TarXzRunner;

    public void Dispose()
    {
        Download.TarXzRunner = _realRunner;
        try { Directory.Delete(_dir, recursive: true); } catch { /* best-effort */ }
    }

    private static void ExpectFiles(string dest)
    {
        Assert.Equal("#!/bin/sh\necho clearcote\n", File.ReadAllText(Path.Combine(dest, "browser", "chrome")));
        var pak = File.ReadAllBytes(Path.Combine(dest, "browser", "resources.pak"));
        Assert.Equal(70000, pak.Length);
        Assert.Equal((byte)(69999 * 7 % 251), pak[69999]);
        Assert.Empty(File.ReadAllBytes(Path.Combine(dest, "browser", "empty.txt")));
        Assert.Equal("long name ok\n", File.ReadAllText(Path.Combine(dest, Long)));
        if (!OperatingSystem.IsWindows())
        {
            Assert.Equal(UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute | UnixFileMode.GroupRead |
                         UnixFileMode.GroupExecute | UnixFileMode.OtherRead | UnixFileMode.OtherExecute,
                         File.GetUnixFileMode(Path.Combine(dest, "browser", "chrome")));
        }
    }

    [Fact]
    public void ExtractTarXz_UnpacksFilesLongNamesAndModes()
    {
        Download.ExtractTarXz(Path.Combine(Data, "plain.tar.xz"), _dir);
        ExpectFiles(_dir);
    }

    [Theory]
    [InlineData("pax")]
    [InlineData("gnu")]
    public void ExtractTarXz_UnpacksSymlinksAndHardLinks(string format)
    {
        if (OperatingSystem.IsWindows()) return; // symlinks need a POSIX filesystem (or Developer Mode)
        Download.ExtractTarXz(Path.Combine(Data, $"{format}.tar.xz"), _dir);
        ExpectFiles(_dir);
        var link = new FileInfo(Path.Combine(_dir, "browser", "latest"));
        Assert.Equal("chrome", link.LinkTarget);
        Assert.Equal("#!/bin/sh\necho clearcote\n", File.ReadAllText(Path.Combine(_dir, "browser", "chrome-hard")));
    }

    [Fact]
    public void ExtractTarXz_RefusesAnEntryOutsideTheFolder()
    {
        var dest = Path.Combine(_dir, "out");
        Directory.CreateDirectory(dest);
        Assert.ThrowsAny<IOException>(() => Download.ExtractTarXz(Path.Combine(Data, "escape.tar.xz"), dest));
        Assert.False(File.Exists(Path.Combine(_dir, "escape.txt")));
    }

    [Fact]
    public void UnpackTarXz_FallsBackWhenTheSystemTarHasNoXz()
    {
        var calls = 0;
        Download.TarXzRunner = (_, _) => { calls++; throw new Exception("Clearcote: `tar` extraction failed (exit 2)."); };
        var err = new StringWriter();
        var before = Console.Error;
        Console.SetError(err);
        try { Download.UnpackTarXz(Path.Combine(Data, "plain.tar.xz"), _dir, quiet: false); }
        finally { Console.SetError(before); }
        Assert.Equal(1, calls);
        ExpectFiles(_dir);
        Assert.Contains("unpacking it in-process", err.ToString());
    }

    [Fact]
    public void UnpackTarXz_UsesTheSystemTarWhenItWorks()
    {
        var calls = 0;
        Download.TarXzRunner = (_, _) => calls++;
        Download.UnpackTarXz(Path.Combine(Data, "plain.tar.xz"), _dir, quiet: true);
        Assert.Equal(1, calls);
        Assert.False(Directory.Exists(Path.Combine(_dir, "browser"))); // the stub wrote nothing, and no fallback ran
    }

    [Fact]
    public void UnpackTarXz_NamesXzUtilsWhenTheFallbackFailsToo()
    {
        Download.TarXzRunner = (_, _) => throw new Exception("tar: not found");
        var notXz = Path.Combine(_dir, "not.tar.xz");
        File.WriteAllText(notXz, "plain text, not xz", Encoding.UTF8);
        var e = Assert.ThrowsAny<Exception>(() => Download.UnpackTarXz(notXz, Path.Combine(_dir, "out"), quiet: true));
        Assert.Contains("xz-utils", e.Message);
    }
}
