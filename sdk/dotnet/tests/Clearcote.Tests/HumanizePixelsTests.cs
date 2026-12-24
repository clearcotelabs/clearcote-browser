using System.Reflection;
using Microsoft.Playwright;
using Xunit;

namespace Clearcote.Tests;

// A mouse reports whole screen pixels: every position humanize sends is on that grid, at the page's scale
// (mirrors tests/test_humanize_pixels.py and test/humanize-pixels.test.ts).
public class HumanizePixelsTests
{
    private const BindingFlags Private = BindingFlags.NonPublic | BindingFlags.Static;

    private static bool OnGrid(double v, double dpr) => Math.Abs(v * dpr - Math.Round(v * dpr)) < 1e-3;   // sent as float

    [Theory]
    [InlineData(1.0)]
    [InlineData(1.25)]
    [InlineData(1.5)]
    [InlineData(1.75)]
    [InlineData(2.0)]
    public void SnapPx_lands_on_the_screen_grid(double dpr)
    {
        for (int k = 0; k < 400; k++)
        {
            double v = k * 0.3717 - 20, s = Pacing.SnapPx(v, dpr);
            Assert.True(OnGrid(s, dpr));
            Assert.True(Math.Abs(s - v) <= 0.5 / dpr + 1e-9);
        }
    }

    [Fact]
    public void SnapPxIn_keeps_an_edge_point_on_the_element()
    {
        Assert.Equal(10, Pacing.SnapPx(10.4));                  // one pixel left of an element that starts at 10.4
        Assert.Equal(11, Pacing.SnapPxIn(10.4, 10.4, 50));
        Assert.Equal(49, Pacing.SnapPxIn(49.8, 10.4, 49.9));
        Assert.Equal(30, Pacing.SnapPxIn(30.2, 10.4, 50));
        Assert.Equal(6, Pacing.SnapPxIn(5.6, 10.4, 50));        // asked for outside: plain rounding
        Assert.Equal(10, Pacing.SnapPxIn(10.4, 10.3, 10.45));   // no pixel inside: plain rounding
        Assert.Equal(11.2, Pacing.SnapPxIn(10.5, 10.5, 50, 1.25), 9);
    }

    [Theory]
    [InlineData(1.0)]
    [InlineData(1.25)]
    [InlineData(1.5)]
    public async Task Every_move_of_a_glide_is_on_the_grid(double dpr)
    {
        var mouse = DispatchProxy.Create<IMouse, HumanizePacingTests.Mouse>();
        var log = ((HumanizePacingTests.Mouse)(object)mouse).Log;
        var page = DispatchProxy.Create<IPage, HumanizeShiftTests.Recorder>();
        ((HumanizeShiftTests.Recorder)(object)page).Mouse = mouse;
        var st = typeof(Humanize).GetMethod("StateFor", Private)!.Invoke(null, new object[] { page })!;
        void Set(string field, object v) => st.GetType().GetField(field)!.SetValue(st, v);
        Set("X", 180.2); Set("Y", 90.7); Set("Known", true); Set("Grid", (dpr, 7.0, 87.0));
        var glide = typeof(Humanize).GetMethod("GlideAsync", Private)!;
        await (Task)glide.Invoke(null, new object?[] { page, Motion.MakePersona("px-net"), st, 611.37, 402.81, 24.0, false, false })!;

        Assert.True(log.Count > 10);
        Assert.All(log, e => Assert.True(OnGrid(e.X + 7, dpr) && OnGrid(e.Y + 87, dpr), $"({e.X}, {e.Y}) is between two pixels"));
        for (int k = 1; k < log.Count; k++) Assert.NotEqual((log[k - 1].X, log[k - 1].Y), (log[k].X, log[k].Y));
        Assert.Equal(((float)Pacing.SnapPx(611.37, dpr, 7), (float)Pacing.SnapPx(402.81, dpr, 87)), (log[^1].X, log[^1].Y));
    }
}
