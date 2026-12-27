"""isolated_evaluate and wait_for_challenge read in an isolated world, never the page's
(clearcote._challenge). Mirrors sdk/node/test/challenge.test.ts."""
import json

import pytest

import clearcote
from clearcote import async_api
from clearcote._challenge import (
    CHALLENGE_STATE, CLEAR_READS, IsolatedEvaluateError, _Waiter, isolated_evaluate,
    isolated_evaluate_async, timeout_ms, wait_for_challenge, wait_for_challenge_async,
)


class _FakeCdp:
    def __init__(self, values=None, stale_once=False, thrown=None):
        self.calls, self.values, self.stale_once, self.thrown, self.next_ctx = [], list(values or []), stale_once, thrown, 7

    def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "MAIN"}}}
        if method == "Page.createIsolatedWorld":
            self.next_ctx += 1
            return {"executionContextId": self.next_ctx}
        if method == "Runtime.evaluate":
            if self.stale_once:
                self.stale_once = False
                raise RuntimeError("Cannot find context with specified id")
            if self.thrown:
                return {"exceptionDetails": {"text": "Uncaught", "exception": {"description": self.thrown}}}
            return {"result": {"value": self.values.pop(0) if self.values else None}}
        raise AssertionError(method)


class _FakePage:
    def __init__(self, cdp):
        self.cdp, self.waits = cdp, []
        self.context = type("C", (), {"new_cdp_session": lambda s, p: cdp})()

    def evaluate(self, *a, **k):
        raise AssertionError("must not evaluate in the page's world")

    def title(self):
        raise AssertionError("must not read through Playwright")

    def wait_for_timeout(self, ms):
        self.waits.append(ms)


class _AsyncPage:
    def __init__(self, cdp):
        class ACdp:
            async def send(self, method, params=None):
                return cdp.send(method, params)

        acdp = ACdp()

        class ACtx:
            async def new_cdp_session(self, page):
                return acdp

        self.context = ACtx()


def test_both_helpers_are_public_in_the_sync_and_async_modules():
    for mod in (clearcote, async_api):
        for name in ("isolated_evaluate", "wait_for_challenge", "IsolatedEvaluateError"):
            assert name in mod.__all__ and hasattr(mod, name)
    assert async_api.isolated_evaluate is isolated_evaluate_async
    assert async_api.wait_for_challenge is wait_for_challenge_async


def test_isolated_evaluate_runs_the_function_in_an_isolated_world():
    cdp = _FakeCdp(values=["Example"])
    fn = "(sel) => document.querySelector(sel).textContent"
    page = _FakePage(cdp)
    assert isolated_evaluate(page, fn, "h1") == "Example"
    methods = [m for m, _ in cdp.calls]
    assert methods == ["Page.getFrameTree", "Page.createIsolatedWorld", "Runtime.evaluate"]
    ev = cdp.calls[-1][1]
    assert ev == {"expression": '(%s)((globalThis["%s"]=1,%s))' % (fn, page._cc_isolated_world._stamp.key, json.dumps("h1")),
                  "contextId": 8, "returnByValue": True, "awaitPromise": True}
    assert "Runtime.enable" not in methods


def test_isolated_evaluate_makes_the_world_again_after_a_navigation():
    cdp = _FakeCdp(values=[3], stale_once=True)
    assert isolated_evaluate(_FakePage(cdp), "() => 3") == 3
    assert [m for m, _ in cdp.calls].count("Page.createIsolatedWorld") == 2


def test_isolated_evaluate_raises_what_the_function_threw():
    with pytest.raises(IsolatedEvaluateError, match="TypeError: x is null"):
        isolated_evaluate(_FakePage(_FakeCdp(thrown="TypeError: x is null")), "() => x.y")


def test_isolated_evaluate_raises_when_the_page_cannot_be_reached_and_never_uses_the_page_world():
    class NoCdp(_FakePage):
        def __init__(self):
            self.context = type("C", (), {"new_cdp_session": lambda s, p: (_ for _ in ()).throw(RuntimeError("closed"))})()

    with pytest.raises(IsolatedEvaluateError, match="could not be reached"):
        isolated_evaluate(NoCdp(), "() => 1")


@pytest.mark.parametrize("fn", [None, "", "   ", 5])
def test_isolated_evaluate_refuses_a_missing_function(fn):
    with pytest.raises(ValueError, match="source of a JavaScript function"):
        isolated_evaluate(_FakePage(_FakeCdp()), fn)


def test_isolated_evaluate_refuses_an_argument_that_is_not_json():
    with pytest.raises(ValueError, match="JSON value"):
        isolated_evaluate(_FakePage(_FakeCdp()), "(a) => a", object())


def test_wait_returns_at_once_when_no_challenge_page_is_showing():
    cdp = _FakeCdp(values=["n", "n"])
    page = _FakePage(cdp)
    assert wait_for_challenge(page) is True
    assert len(page.waits) == CLEAR_READS - 1
    assert all(p["expression"].startswith("(" + CHALLENGE_STATE + ")(") for m, p in cdp.calls if m == "Runtime.evaluate")


def test_wait_sits_through_the_challenge_the_reload_and_a_loading_document():
    # challenge, challenge, navigation (unreadable), an empty document, loading, then the real page
    cdp = _FakeCdp(values=["c", "c", None, "n", "l", "n", "n"])
    page = _FakePage(cdp)
    assert wait_for_challenge(page) is True
    assert len(page.waits) == 6


def test_wait_gives_up_after_the_timeout_and_says_so():
    page = _FakePage(_FakeCdp(values=["c"]))
    assert wait_for_challenge(page, timeout=0) is False
    assert page.waits == []


def test_waiter_needs_consecutive_clear_reads():
    w = _Waiter(1000, now=0.0)
    assert w.done("n", 0.1) is None
    assert w.done("c", 0.2) is None      # a new challenge page: the count starts over
    assert w.done("n", 0.3) is None
    assert w.done("n", 0.4) is True
    late = _Waiter(1000, now=0.0)
    assert late.done("c", 1.0) is False
    assert late.done("n", 1.5) is False  # one clear read after the deadline is not enough


@pytest.mark.parametrize("bad", ["soon", -1, float("nan")])
def test_timeout_must_be_a_number_of_milliseconds(bad):
    with pytest.raises(ValueError, match="wait_for_challenge: timeout"):
        timeout_ms(bad)


def test_timeout_default_and_zero():
    assert timeout_ms(None) == 30000.0 and timeout_ms(0) == 0.0 and timeout_ms("1500") == 1500.0


async def test_async_helpers():
    assert await isolated_evaluate_async(_AsyncPage(_FakeCdp(values=[{"a": 1}])), "() => ({a: 1})") == {"a": 1}
    with pytest.raises(IsolatedEvaluateError, match="boom"):
        await isolated_evaluate_async(_AsyncPage(_FakeCdp(thrown="Error: boom")), "() => { throw new Error('boom') }")
    assert await wait_for_challenge_async(_AsyncPage(_FakeCdp(values=["n", "n"]))) is True
    assert await wait_for_challenge_async(_AsyncPage(_FakeCdp(values=["c"])), timeout=0) is False


def test_isolated_evaluate_never_answers_from_a_context_that_is_not_its_world():
    # The id kept from before a navigation now names another context: it answers the stamp's mark.
    # isolated_evaluate makes the world again and returns the real value, never the mark.
    class _Reused(_FakeCdp):
        def send(self, method, params=None):
            if method == "Runtime.evaluate" and params["contextId"] == 8 and "]===1?" in params["expression"]:
                self.calls.append((method, params))
                mark = params["expression"].rsplit('throw "', 1)[1].split('"')[0]
                return {"exceptionDetails": {"text": "Uncaught", "exception": {"type": "string", "value": mark}}}
            return super().send(method, params)

    cdp = _Reused(values=["one", "two"])
    page = _FakePage(cdp)
    assert isolated_evaluate(page, "() => 1") == "one"
    assert isolated_evaluate(page, "() => 1") == "two"
    assert page._cc_isolated_world._ctx == 9
    assert [m for m, _ in cdp.calls].count("Page.createIsolatedWorld") == 2
