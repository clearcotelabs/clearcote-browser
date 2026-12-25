"""LIVE: a page that replaces querySelector sees page.evaluate's lookups and none of
isolated_evaluate's or wait_for_challenge's. Skipped unless CLEARCOTE_LIVE_ENGINE names a Clearcote
binary (and a licence is available for a PRO build).

WHY. A full-page bot check replaces Document.prototype.querySelector while it works. A script
that polled for the check's response field with page.evaluate restarted the check until it gave up
(2026-12-24, r79: 9 of 9 runs); the same read in an isolated world passed. This page does what the
check does and counts the calls. Mirrors sdk/node/test/challenge.live.test.ts.
"""
import os
from urllib.parse import quote

import pytest

LIVE = os.environ.get("CLEARCOTE_LIVE_ENGINE")
pytestmark = pytest.mark.skipif(not LIVE, reason="needs CLEARCOTE_LIVE_ENGINE (a Clearcote build)")

PAGE = """<!doctype html><html><head><title>t</title></head><body>
<input type=hidden name=challenge-response value=tok><h1>Hello</h1>
<script>window.hits = [];
for (const P of [Document.prototype, Element.prototype]) for (const k of ['querySelector', 'querySelectorAll']) {
  const real = P[k];
  P[k] = function (s) { window.hits.push(String(s)); return real.apply(this, arguments); };
}</script></body></html>"""
FIELD = "() => document.querySelector('[name=challenge-response]').value"
HITS = "() => window.hits.length"   # reads a page variable: page world, no lookup


def _url(html):
    return "data:text/html," + quote(html)


def test_the_page_sees_page_evaluate_and_not_the_isolated_read():
    from clearcote import isolated_evaluate, launch, wait_for_challenge

    browser = launch(executable_path=LIVE, headless=True, quiet=True)
    try:
        page = browser.new_page()
        page.goto(_url(PAGE))
        assert page.evaluate(HITS) == 0
        assert isolated_evaluate(page, FIELD) == "tok"
        assert isolated_evaluate(page, "(sel) => document.querySelectorAll(sel).length", "h1") == 1
        assert wait_for_challenge(page, timeout=2000) is True
        assert page.evaluate(HITS) == 0          # nothing the helpers did reached the page
        assert page.evaluate(FIELD) == "tok"
        assert page.evaluate(HITS) == 1          # the page-world read did
        assert isolated_evaluate(page, "() => typeof window.hits") == "undefined"   # the documented limit
    finally:
        browser.close()


def test_wait_reports_a_challenge_page_that_stays():
    from clearcote import launch, wait_for_challenge

    stuck = PAGE.replace("<title>t</title>", "<title>t</title><script src='/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=0'></script>")
    browser = launch(executable_path=LIVE, headless=True, quiet=True)
    try:
        page = browser.new_page()
        page.goto(_url(stuck))
        assert wait_for_challenge(page, timeout=800) is False
        page.goto(_url(PAGE))                   # the world is made again after the navigation
        assert wait_for_challenge(page, timeout=2000) is True
    finally:
        browser.close()
