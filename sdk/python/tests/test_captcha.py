"""solve_captcha hands a page to a solver the caller named, and does nothing without one (clearcote._captcha)."""
import asyncio
import sys
import types

import pytest

import clearcote
from clearcote._captcha import ENV, CaptchaSolverError, load_solver, solve_captcha, solve_captcha_async


class _Result:
    def __init__(self, ok):
        self.is_solved = ok


@pytest.fixture
def solvers(monkeypatch):
    """A stand-in solver package: sync and async classes that record the page they were given."""
    seen = []
    mod = types.ModuleType("fake_solver_pkg")

    class Sync:
        def solve(self, page):
            seen.append(page)
            return _Result(page != "unsolvable")

    class Async:
        async def solve(self, page):
            seen.append(page)
            if page == "slow":
                await asyncio.sleep(5)
            return page != "unsolvable"

    class NotOne:
        pass

    mod.Sync, mod.Async, mod.NotOne = Sync, Async, NotOne
    monkeypatch.setitem(sys.modules, "fake_solver_pkg", mod)
    monkeypatch.delenv(ENV, raising=False)
    return seen


def test_it_is_exported():
    assert clearcote.solve_captcha is solve_captcha and clearcote.solve_captcha_async is solve_captcha_async


def test_without_a_named_solver_nothing_runs(solvers):
    with pytest.raises(CaptchaSolverError, match="no captcha solver is set"):
        solve_captcha("page")
    assert solvers == []


def test_the_named_solver_gets_the_page(solvers, monkeypatch):
    monkeypatch.setenv(ENV, "fake_solver_pkg:Sync")
    assert solve_captcha("page") is True
    assert solve_captcha("unsolvable") is False
    assert solvers == ["page", "unsolvable"]


def test_a_solver_passed_in_wins_over_the_setting(solvers, monkeypatch):
    monkeypatch.setenv(ENV, "nowhere:Nothing")
    assert solve_captcha("page", solver="fake_solver_pkg:Sync") is True
    assert solve_captcha("page", solver=sys.modules["fake_solver_pkg"].Sync()) is True


@pytest.mark.parametrize("spec, says", [
    ("fake_solver_pkg", "must look like"),
    ("os:system('x')", "must look like"),
    ("fake_solver_pkg:Sync:extra", "must look like"),
    ("no_such_solver_pkg:Thing", "is not installed"),
    ("fake_solver_pkg:Missing", "has no 'Missing'"),
    ("fake_solver_pkg:NotOne", "has no solve"),
])
def test_a_bad_name_is_refused_before_anything_runs(solvers, spec, says):
    with pytest.raises(CaptchaSolverError, match=says):
        load_solver(spec)
    assert solvers == []


def test_an_object_without_solve_is_refused(solvers):
    with pytest.raises(CaptchaSolverError, match="no solve"):
        load_solver(object())


def test_sync_and_async_solvers_are_not_mixed_up(solvers):
    with pytest.raises(CaptchaSolverError, match="is async"):
        solve_captcha("page", solver="fake_solver_pkg:Async")
    with pytest.raises(CaptchaSolverError, match="not async"):
        asyncio.run(solve_captcha_async("page", solver="fake_solver_pkg:Sync"))


def test_the_async_one_solves_and_keeps_to_its_time_limit(solvers):
    assert asyncio.run(solve_captcha_async("page", solver="fake_solver_pkg:Async")) is True
    assert asyncio.run(solve_captcha_async("unsolvable", solver="fake_solver_pkg:Async")) is False
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(solve_captcha_async("slow", solver="fake_solver_pkg:Async", timeout=0.05))
