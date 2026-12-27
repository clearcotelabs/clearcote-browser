"""A mouse reports whole screen pixels: every position humanize sends is on that grid, at the page's scale."""
import asyncio

import pytest

import clearcote._humanize as hz
import clearcote._humanize_async as hza
from clearcote import _pacing
from test_humanize_pacing import AsyncKeyboard, AsyncMouse, Keyboard, Mouse, Page, clock  # noqa: F401 - the fixture


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 1.75, 2.0])
def test_snap_px_lands_on_the_screen_grid(dpr):
    for k in range(400):
        v = k * 0.3717 - 20
        s = _pacing.snap_px(v, dpr)
        assert abs(s * dpr - round(s * dpr)) < 1e-6
        assert abs(s - v) <= 0.5 / dpr + 1e-9


def test_snap_px_in_keeps_an_edge_point_on_the_element():
    assert _pacing.snap_px(10.4) == 10            # one pixel left of an element that starts at 10.4
    assert _pacing.snap_px_in(10.4, 10.4, 50) == 11
    assert _pacing.snap_px_in(49.8, 10.4, 49.9) == 49
    assert _pacing.snap_px_in(30.2, 10.4, 50) == 30
    assert _pacing.snap_px_in(5.6, 10.4, 50) == 6      # asked for outside: plain rounding
    assert _pacing.snap_px_in(10.4, 10.3, 10.45) == 10  # no pixel inside: plain rounding
    assert _pacing.snap_px_in(10.5, 10.5, 50, 1.25) == pytest.approx(11.2)


def test_grid_of():
    assert _pacing.grid_of([800, 600, 1.25, 7, 87]) == (1.25, 7, 87, True)
    for wh in ([800, 600], None, [800, 600, None], [800, 600, 0], [800, 600, float("nan")]):
        assert _pacing.grid_of(wh) == (1.0, 0.0, 0.0, True)
    seen = _pacing.grid_of([800, 600, 1.25, 7, 87, 1])
    guess = _pacing.grid_of([800, 600, 1.25, 8, 80, 0])
    assert guess == (1.25, 8, 80, False)
    assert _pacing.grid_of([800, 600, 1.25, 8, 80, 0], seen) == seen   # measured beats worked out
    assert _pacing.grid_of([800, 600, 1.5, 8, 80, 0], seen)[1:] == (8, 80, False)   # ... at the same scale


def test_the_grid_is_the_screens_not_the_pages():
    # the page's corner at (7, 87) CSS px is at 8.75, 108.75 on a 125 % screen
    for v in (0.1, 33.3, 611.37):
        s = _pacing.snap_px(v, 1.25, 87)
        assert abs((s + 87) * 1.25 - round((s + 87) * 1.25)) < 1e-6
    s = _pacing.snap_px_in(10.5, 10.5, 50, 1.25, 7)
    assert 10.5 <= s < 11.3 and abs((s + 7) * 1.25 - round((s + 7) * 1.25)) < 1e-6


ORIGIN = (7, 87)   # where the page starts on the screen, CSS px


class _World:
    def __init__(self, dpr, is_async):
        self.dpr, self.is_async = dpr, is_async

    def evaluate(self, src, *a, **k):
        v = [1200, 800, self.dpr, *ORIGIN][:5 if "devicePixelRatio" in src else 2] if "innerWidth, innerHeight" in src else None
        if not self.is_async:
            return v

        async def answer():
            return v
        return answer()


def _attached(monkeypatch, clk, dpr, is_async):
    mouse = (AsyncMouse if is_async else Mouse)(clk, 0.0)
    page = Page(mouse, (AsyncKeyboard if is_async else Keyboard)())
    monkeypatch.setattr(hza if is_async else hz, "async_world_for" if is_async else "world_for",
                        lambda p: _World(dpr, is_async))
    return page, mouse


def _on_grid(moves, dpr):
    return all(abs(v * dpr - round(v * dpr)) < 1e-6 for m in moves for v in (m[2] + ORIGIN[0], m[3] + ORIGIN[1]))


def _check(mouse, dpr):
    moves = [m for m in mouse.log if m[0] == "move"]
    assert len(moves) > 10
    assert _on_grid(moves, dpr)
    assert all((a[2], a[3]) != (b[2], b[3]) for a, b in zip(moves, moves[1:])), "a position was sent twice in a row"
    # where the move was aimed, on the nearest pixel
    assert (moves[-1][2], moves[-1][3]) == (_pacing.snap_px(611.37, dpr, 7), _pacing.snap_px(402.81, dpr, 87))


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5])
def test_every_move_is_on_the_grid(monkeypatch, clock, dpr):  # noqa: F811
    page, mouse = _attached(monkeypatch, clock, dpr, False)
    hz.attach_humanize(None, page, humanize=True, seed="px-1")
    page.mouse.move(180.2, 90.7)
    page.mouse.move(611.37, 402.81)
    _check(mouse, dpr)


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5])
def test_every_async_move_is_on_the_grid(monkeypatch, clock, dpr):  # noqa: F811
    page, mouse = _attached(monkeypatch, clock, dpr, True)

    async def run():
        monkeypatch.setattr(asyncio, "sleep", clock.asleep)
        await hza.attach_humanize(None, page, humanize=True, seed="px-2")
        await page.mouse.move(180.2, 90.7)
        await page.mouse.move(611.37, 402.81)
    asyncio.run(run())
    _check(mouse, dpr)
