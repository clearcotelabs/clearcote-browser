using System.Net;
using System.Text;
using Xunit;

namespace Clearcote.Tests;

/// How the geoip database is opened (GeoIp.OpenReader), against a tiny database built here.
///
/// On Linux it must map the cached file and not copy it into shared memory: Docker's default /dev/shm is 64 MB,
/// the real database is ~124 MB, and the copy killed the process with SIGBUS (exit 135) on the first launch.
public sealed class GeoipReaderTests : IDisposable
{
    private readonly string _dir = Directory.CreateTempSubdirectory("cc-geoip-reader-").FullName;

    public void Dispose() => Directory.Delete(_dir, recursive: true);

    /// A MaxMind DB with one node: every IPv4 address maps to {"country": {"iso_code": country}}.
    private static byte[] Mmdb(string country)
    {
        var b = new List<byte>();
        void Str(string s) { b.Add((byte)(0x40 | s.Length)); b.AddRange(Encoding.ASCII.GetBytes(s)); }   // lengths < 29 only
        void U16(string key, byte v) { Str(key); b.Add(0xA1); b.Add(v); }

        b.AddRange(new byte[] { 0, 0, 17, 0, 0, 17 });   // both records: 1 node + 16 separator bytes + data offset 0
        b.AddRange(new byte[16]);
        b.Add(0xE1); Str("country"); b.Add(0xE1); Str("iso_code"); Str(country);

        b.AddRange(new byte[] { 0xAB, 0xCD, 0xEF }); b.AddRange(Encoding.ASCII.GetBytes("MaxMind.com"));
        b.Add(0xE9);
        Str("node_count"); b.Add(0xC1); b.Add(1);
        U16("record_size", 24);
        U16("ip_version", 4);
        Str("database_type"); Str("Test");
        Str("languages"); b.Add(0x00); b.Add(0x04);      // empty array
        U16("binary_format_major_version", 2);
        U16("binary_format_minor_version", 0);
        Str("build_epoch"); b.Add(0x01); b.Add(0x02); b.Add(1);
        Str("description"); b.Add(0xE0);                 // empty map
        return b.ToArray();
    }

    private static string? Country(MaxMind.Db.Reader r)
        => r.Find<Dictionary<string, object>>(IPAddress.Parse("203.0.113.7")) is { } rec
           && rec["country"] is Dictionary<string, object> c ? c["iso_code"] as string : null;

    [Fact]
    public void A_refreshed_download_replaces_the_database_while_it_is_open()
    {
        var file = Path.Join(_dir, "geoip.mmdb");
        var part = file + ".part";
        File.WriteAllBytes(file, Mmdb("NL"));
        using var open = GeoIp.OpenReader(file);
        Assert.Equal("NL", Country(open));

        File.WriteAllBytes(part, Mmdb("DE"));
        File.Move(part, file, overwrite: true);   // what DownloadMmdbAsync does

        Assert.Equal("NL", Country(open));        // the open reader keeps its own version
        using var fresh = GeoIp.OpenReader(file);
        Assert.Equal("DE", Country(fresh));
    }

    [Fact]
    public void On_Linux_the_database_is_mapped_from_the_file_and_not_copied_to_shared_memory()
    {
        if (!OperatingSystem.IsLinux()) return;
        var file = Path.Join(_dir, "mapped.mmdb");
        File.WriteAllBytes(file, Mmdb("NL"));
        using var reader = GeoIp.OpenReader(file);
        Assert.Equal("NL", Country(reader));
        Assert.Contains(File.ReadLines("/proc/self/maps"), l => l.EndsWith(file, StringComparison.Ordinal));
    }
}
