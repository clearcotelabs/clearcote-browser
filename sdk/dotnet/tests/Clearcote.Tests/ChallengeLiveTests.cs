using Microsoft.Playwright;
using Xunit;

namespace Clearcote.Tests;

/// LIVE: a page that replaces querySelector sees page.EvaluateAsync's lookups and none of
/// IsolatedEvaluateAsync's or WaitForChallengeAsync's (mirrors sdk/node/test/challenge.live.test.ts and
/// sdk/python/tests/test_challenge_live.py). Skipped (a no-op) unless CLEARCOTE_LIVE_ENGINE names a
/// Clearcote binary.
///
/// WHY. A full-page bot check replaces Document.prototype.querySelector while it works. A script
/// that polled for the check's response field in the page's world restarted the check until it gave up
/// (2026-12-24, r79: 9 of 9 runs); the same read in an isolated world passed. This page does what the
/// check does and counts the calls.
public class ChallengeLiveTests
{
    private static string? LiveExe => Environment.GetEnvironmentVariable("CLEARCOTE_LIVE_ENGINE");

    private const string Page = @"<!doctype html><html><head><title>t</title></head><body>
<input type=hidden name=challenge-response value=tok><h1>Hello</h1>
<script>window.hits = [];
for (const P of [Document.prototype, Element.prototype]) for (const k of ['querySelector', 'querySelectorAll']) {
  const real = P[k];
  P[k] = function (s) { window.hits.push(String(s)); return real.apply(this, arguments); };
}</script></body></html>";
    private const string Field = "() => document.querySelector('[name=challenge-response]').value";
    private const string Hits = "() => window.hits.length";   // reads a page variable: page world, no lookup

    private static string Url(string html) => "data:text/html," + Uri.EscapeDataString(html);

    private static Task<IBrowser> LaunchAsync() => Clearcote.LaunchAsync(new LaunchOptions
    {
        ExecutablePath = LiveExe, Headless = true, Args = new[] { "--no-sandbox" }, Quiet = true,
    });

    [Fact]
    public async Task The_page_sees_page_evaluate_and_not_the_isolated_read()
    {
        if (string.IsNullOrEmpty(LiveExe)) return;
        var browser = await LaunchAsync();
        try
        {
            var page = await browser.NewPageAsync();
            await page.GotoAsync(Url(Page));
            Assert.Equal(0, await page.EvaluateAsync<int>(Hits));
            Assert.Equal("tok", await page.IsolatedEvaluateAsync<string>(Field));
            Assert.Equal(1, await page.IsolatedEvaluateAsync<int>("(sel) => document.querySelectorAll(sel).length", "h1"));
            Assert.True(await page.WaitForChallengeAsync(2000));
            Assert.Equal(0, await page.EvaluateAsync<int>(Hits));   // nothing the helpers did reached the page
            Assert.Equal("tok", await page.EvaluateAsync<string>(Field));
            Assert.Equal(1, await page.EvaluateAsync<int>(Hits));   // the page-world read did
            Assert.Equal("undefined", await page.IsolatedEvaluateAsync<string>("() => typeof window.hits"));   // the documented limit
        }
        finally { await browser.CloseAsync(); }
    }

    [Fact]
    public async Task Wait_reports_a_challenge_page_that_stays()
    {
        if (string.IsNullOrEmpty(LiveExe)) return;
        var stuck = Page.Replace("<title>t</title>",
            "<title>t</title><script src='/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=0'></script>");
        var browser = await LaunchAsync();
        try
        {
            var page = await browser.NewPageAsync();
            await page.GotoAsync(Url(stuck));
            Assert.False(await page.WaitForChallengeAsync(800));
            await page.GotoAsync(Url(Page));   // the world is made again after the navigation
            Assert.True(await page.WaitForChallengeAsync(2000));
        }
        finally { await browser.CloseAsync(); }
    }
}
