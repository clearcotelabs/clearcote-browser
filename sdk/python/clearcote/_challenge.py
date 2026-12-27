"""Read a page without the page seeing it, and wait for a full-page bot check to finish.

``page.evaluate`` runs in the page's own JavaScript world, so every DOM call in it goes through
functions the page can replace. A full-page bot check (the interstitial shown before a site loads)
can do exactly that while it works: it swaps in its own ``querySelector`` / ``querySelectorAll``. A
script that polls for the check's response field there
(``document.querySelector('[name=challenge-response]')``) is seen, and the check restarts until it
gives up. Measured 2026-12-24 on engine r79: that poll looped 9 of 9 runs; the same read in an
isolated world passed 3 of 3, and a page that is only waited on passed 9 of 9. Stock Playwright on
genuine Chrome behaves the same way.

``isolated_evaluate(page, fn, arg)`` runs ``fn`` in an isolated world (clearcote._isolated): the same
DOM, its own untouched prototypes. ``wait_for_challenge(page)`` waits there until the challenge page
is gone. Neither clicks anything: a check that asks for a click still asks for it.

Limits of an isolated world: it does not see the page's own JavaScript variables (``window.foo`` set
by a page script), only the DOM; the main frame only; ``arg`` and the result are JSON values.

Mirrors sdk/node/src/challenge.ts and sdk/dotnet/src/Clearcote/Challenge.cs.
"""

import asyncio
import json
import time

from ._isolated import async_world_for, world_for

# 'c' the challenge page is showing, 'l' the document is still loading, 'n' neither.
# The marker is the challenge page's own loader script, which no passed page carries.
CHALLENGE_STATE = (
    "() => document.querySelector('script[src*=\"/cdn-cgi/challenge-platform/\"][src*=\"chl_page\"]')"
    " ? 'c' : (document.readyState === 'loading' ? 'l' : 'n')"
)
DEFAULT_TIMEOUT_MS = 30000.0
POLL_MS = 250.0
CLEAR_READS = 2   # this many 'n' in a row: the reload after a pass shows an empty document first


class IsolatedEvaluateError(RuntimeError):
    """``isolated_evaluate`` could not run the function, or the function threw."""


def _params(fn_source, arg, ctx, stamp=None):
    if not isinstance(fn_source, str) or not fn_source.strip():
        raise ValueError("isolated_evaluate: fn must be the source of a JavaScript function, "
                         "for example \"() => document.title\"")
    try:
        encoded = json.dumps(arg)
    except (TypeError, ValueError):
        raise ValueError("isolated_evaluate: arg must be a JSON value") from None
    return {"expression": stamp.call(fn_source, encoded) if stamp else "(%s)(%s)" % (fn_source, encoded),
            "contextId": ctx, "returnByValue": True, "awaitPromise": True}


def _thrown(result):
    """The message of a script exception in a Runtime.evaluate answer, or None."""
    details = result.get("exceptionDetails") if isinstance(result, dict) else None
    if not details:
        return None
    exc = details.get("exception") or {}
    return str(exc.get("description") or exc.get("value") or details.get("text") or "script error")


def _stale(error):
    """A navigation destroyed the world between creating it and using it."""
    text = str(error)
    return "Cannot find context" in text or "context was destroyed" in text.lower()


def timeout_ms(timeout):
    """The caller's timeout in milliseconds (0 = one check, no waiting)."""
    if timeout is None:
        return DEFAULT_TIMEOUT_MS
    try:
        t = float(timeout)
    except (TypeError, ValueError):
        raise ValueError("wait_for_challenge: timeout must be a number of milliseconds") from None
    if t != t or t < 0:
        raise ValueError("wait_for_challenge: timeout must be zero or a positive number of milliseconds")
    return t


def isolated_evaluate(page, fn, arg=None):
    """Run ``(fn)(arg)`` in an isolated world of ``page``'s main frame and return its JSON value.

    ``fn`` is the source of a JavaScript function (it may be async); ``arg`` is one JSON value.
    Raises ``IsolatedEvaluateError`` when the function throws or the page cannot be reached."""
    world, last = world_for(page), None
    for _ in range(2):  # a world a navigation destroyed is made again once
        try:
            world._ensure()
            stamp = world._stamp
            result = world._cdp.send("Runtime.evaluate", _params(fn, arg, world._ctx, stamp))
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001
            world._ctx, last = None, e
            continue
        if stamp.settle(result):   # the id named another context (see _isolated._Stamp)
            world._ctx, last = None, RuntimeError("the isolated world was replaced by a navigation")
            continue
        thrown = _thrown(result)
        if thrown is not None:
            raise IsolatedEvaluateError("isolated_evaluate: the function threw: " + thrown)
        return (result.get("result") or {}).get("value")
    raise IsolatedEvaluateError("isolated_evaluate: the page could not be reached: %s" % last) from last


async def isolated_evaluate_async(page, fn, arg=None):
    """Async ``isolated_evaluate``."""
    world, last = async_world_for(page), None
    for _ in range(2):
        try:
            await world._ensure()
            stamp = world._stamp
            result = await world._cdp.send("Runtime.evaluate", _params(fn, arg, world._ctx, stamp))
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001
            world._ctx, last = None, e
            continue
        if stamp.settle(result):
            world._ctx, last = None, RuntimeError("the isolated world was replaced by a navigation")
            continue
        thrown = _thrown(result)
        if thrown is not None:
            raise IsolatedEvaluateError("isolated_evaluate: the function threw: " + thrown)
        return (result.get("result") or {}).get("value")
    raise IsolatedEvaluateError("isolated_evaluate: the page could not be reached: %s" % last) from last


class _Waiter:
    """The pure part of wait_for_challenge: feed it each reading, it says when to stop."""

    def __init__(self, timeout, now):
        self.deadline = now + timeout_ms(timeout) / 1000.0
        self.clear = 0

    def done(self, state, now):
        """True: no challenge page. False: timed out. None: read again."""
        self.clear = self.clear + 1 if state == "n" else 0
        if self.clear >= CLEAR_READS:
            return True
        if now >= self.deadline:
            return False
        return None


def wait_for_challenge(page, timeout=None):
    """Wait until ``page`` is not showing a full-page bot check.

    Returns True as soon as no challenge page is showing (also when there never was one), False when
    one is still showing after ``timeout`` ms (default 30000). Reads only in an isolated world and
    clicks nothing. Call it after ``page.goto`` and before the first ``page.evaluate``."""
    world, waiter = world_for(page), _Waiter(timeout, time.monotonic())
    while True:
        verdict = waiter.done(world.evaluate(CHALLENGE_STATE), time.monotonic())
        if verdict is not None:
            return verdict
        page.wait_for_timeout(POLL_MS)


async def wait_for_challenge_async(page, timeout=None):
    """Async ``wait_for_challenge``."""
    world, waiter = async_world_for(page), _Waiter(timeout, time.monotonic())
    while True:
        verdict = waiter.done(await world.evaluate(CHALLENGE_STATE), time.monotonic())
        if verdict is not None:
            return verdict
        await asyncio.sleep(POLL_MS / 1000.0)
