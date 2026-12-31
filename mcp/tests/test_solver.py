"""solve_challenge is off unless the user names a solver, and keeps to its limits. No browser: the SDK's
solve_challenge_async is stood in for, since the server only passes the page on to it."""
import importlib

import clearcote
import pytest

from clearcote_mcp import server as S

ENV = "CLEARCOTE_CHALLENGE_SOLVER"


class Browser:
    cloud = False
    current_url = "https://shop.example.com/checkout"

    def is_healthy(self):
        return True

    async def solve_challenge(self, solve, timeout):
        return {"status": "ok", "url": self.current_url, "solved": await solve("the page", timeout=timeout)}


@pytest.fixture
def server(monkeypatch):
    asked = []

    async def solve(page, solver=None, timeout=None):
        asked.append((page, timeout))
        return True

    monkeypatch.setattr(clearcote, "solve_challenge_async", solve, raising=False)
    monkeypatch.setattr(S, "_lock", None)
    monkeypatch.setattr(S, "_browser", Browser())
    monkeypatch.setattr(S, "_challenge_calls", 0)
    for name in ("CLEARCOTE_CHALLENGE_ON_SHARED_LOGINS", "CLEARCOTE_CHALLENGE_MAX_CALLS"):
        monkeypatch.delenv(name, raising=False)
    S._logins.clear()
    yield asked
    S._logins.clear()


async def _tool_names():
    return {t.name for t in await S.mcp.list_tools()}


@pytest.mark.asyncio
async def test_the_tool_exists_only_when_a_solver_is_named(monkeypatch):
    try:
        monkeypatch.delenv(ENV, raising=False)
        importlib.reload(S)
        assert "solve_challenge" not in await _tool_names()
        monkeypatch.setenv(ENV, "some_solver:AsyncSolver")
        importlib.reload(S)
        assert "solve_challenge" in await _tool_names()
    finally:
        monkeypatch.delenv(ENV, raising=False)
        importlib.reload(S)


@pytest.mark.asyncio
async def test_it_hands_the_current_page_to_the_solver_with_a_time_limit(server):
    answer = await S._safe(S.solve_challenge)()
    assert answer == {"status": "ok", "url": "https://shop.example.com/checkout", "solved": True}
    assert server == [("the page", S._CHALLENGE_TIMEOUT)]


@pytest.mark.asyncio
async def test_a_site_whose_login_was_shared_is_refused_until_the_user_allows_it(server, monkeypatch):
    S._logins["example.com"] = {"site": "example.com"}
    answer = await S._safe(S.solve_challenge)()
    assert answer["status"] == "error" and "shared their login" in answer["error"] and server == []
    monkeypatch.setenv("CLEARCOTE_CHALLENGE_ON_SHARED_LOGINS", "1")
    assert (await S._safe(S.solve_challenge)())["solved"] is True


@pytest.mark.asyncio
async def test_calls_stop_at_the_limit(server, monkeypatch):
    monkeypatch.setenv("CLEARCOTE_CHALLENGE_MAX_CALLS", "2")
    assert [(await S._safe(S.solve_challenge)())["status"] for _ in range(3)] == ["ok", "ok", "error"]
    assert len(server) == 2


@pytest.mark.asyncio
async def test_cloud_mode_is_refused(server, monkeypatch):
    monkeypatch.setattr(S._browser, "cloud", True, raising=False)
    answer = await S._safe(S.solve_challenge)()
    assert answer["status"] == "error" and "cloud mode" in answer["error"] and server == []


@pytest.mark.asyncio
async def test_an_older_sdk_says_what_to_install(server, monkeypatch):
    monkeypatch.delattr(clearcote, "solve_challenge_async")
    answer = await S._safe(S.solve_challenge)()
    assert answer["status"] == "error" and "newer clearcote" in answer["error"]
