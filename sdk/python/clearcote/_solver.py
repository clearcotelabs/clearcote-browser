"""Hand a challenge on a page (a check it shows before it lets you go on) to a solver the caller installed and named. Off unless one is named.

Clearcote ships no challenge solver and no model. ``solve_challenge(page)`` only calls a solver package that
you installed yourself, on the page you pass, when you call it: nothing here runs by itself. Name the
solver in ``CLEARCOTE_CHALLENGE_SOLVER`` as ``package.module:ClassName``, or pass it as ``solver=``.

A solver is any object with ``solve(page)``, taking the Playwright page. ``ClassName()`` is created with
no arguments, so the solver reads its own key or model endpoint from its own settings. Its answer counts
as solved when it is true, or has a true ``is_solved``.

What to know before you use one:
  * A solver that uses a hosted model sends pictures of the page to that service. On a page that shows
    account data, that data is in the picture.
  * Use it only where you are allowed to automate: your own sites and tests, or sites whose terms permit it.

Python only for now: the Node and .NET SDKs have no counterpart yet.
"""

import asyncio
import importlib
import inspect
import os
import re

ENV = "CLEARCOTE_CHALLENGE_SOLVER"
_SPEC = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")


class ChallengeSolverError(RuntimeError):
    """No solver is named, it cannot be loaded, or it is not a solver."""


def load_solver(solver=None):
    """The solver object for ``solver``: an object with ``solve``, a ``package.module:ClassName`` string, or
    None for the one named in CLEARCOTE_CHALLENGE_SOLVER."""
    if solver is not None and not isinstance(solver, str):
        if not callable(getattr(solver, "solve", None)):
            raise ChallengeSolverError("solver has no solve(page) method")
        return solver
    spec = (solver or os.environ.get(ENV) or "").strip()
    if not spec:
        raise ChallengeSolverError(
            f"no challenge solver is set. Clearcote ships none: install one and name it in {ENV} as "
            "package.module:ClassName, or pass solver=")
    if not _SPEC.match(spec):
        raise ChallengeSolverError(f"{ENV} must look like package.module:ClassName, got {spec!r}")
    module, name = spec.split(":")
    try:
        cls = getattr(importlib.import_module(module), name)
    except ImportError as exc:
        raise ChallengeSolverError(f"the solver module {module!r} is not installed: {exc}") from None
    except AttributeError:
        raise ChallengeSolverError(f"the module {module!r} has no {name!r}") from None
    made = cls()
    if not callable(getattr(made, "solve", None)):
        raise ChallengeSolverError(f"{spec} has no solve(page) method")
    return made


def _solved(answer):
    return bool(getattr(answer, "is_solved", answer))


def solve_challenge(page, solver=None):
    """Ask the solver to solve the challenge on ``page`` (a sync Playwright page). True when it says it did.
    It has no time limit of its own: the solver's settings decide how long it tries."""
    answer = load_solver(solver).solve(page)
    if inspect.isawaitable(answer):
        if hasattr(answer, "close"):
            answer.close()
        raise ChallengeSolverError("this solver is async: use solve_challenge_async with an async page")
    return _solved(answer)


async def solve_challenge_async(page, solver=None, timeout=120.0):
    """The same for an async Playwright page, with a time limit in seconds (None for no limit). Name the
    solver's async class. Raises asyncio.TimeoutError when the limit runs out."""
    made = load_solver(solver)
    answer = made.solve(page)
    if not inspect.isawaitable(answer):
        raise ChallengeSolverError("this solver is not async: name its async class, or use solve_challenge")
    return _solved(await asyncio.wait_for(answer, timeout))
