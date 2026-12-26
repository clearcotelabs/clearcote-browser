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


# --- a context id reused after a cross-site navigation (2026-12-26) -------------------------------
# Site B carries the challenge marker in its own document and same-site frames whose page world
# counts lookups. Before the fix the id kept from site A named a frame's MAIN world there: the read
# answered from the frame, the frame counted it, and wait_for_challenge said "cleared".

FRAME = ("<title>frame</title><script>window.bar=1;window.hits=0;"
         "for(const k of ['querySelector','querySelectorAll']){const o=Document.prototype[k];"
         "Document.prototype[k]=function(){window.hits++;return o.apply(this,arguments)}}</script><h2>frame</h2>")
SITE_B = ("<!doctype html><title>B</title><h1>B</h1>"
          "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script>"
          "<iframe src='/f'></iframe><iframe src='/f'></iframe><iframe src='/f'></iframe>")


def _two_sites():
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = {"/b": SITE_B, "/f": FRAME}.get(self.path, "" if self.path.startswith("/cdn") else "<title>A</title>").encode()
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    # two different sites, so the navigation moves the page to a new renderer process
    return servers, "http://localhost:%d/a" % servers[0].server_address[1], "http://127.0.0.1:%d/b" % servers[1].server_address[1]


def test_a_cross_site_navigation_does_not_leave_the_helpers_in_a_frame():
    from clearcote import isolated_evaluate, launch, wait_for_challenge
    from clearcote._isolated import world_for

    servers, site_a, site_b = _two_sites()
    browser = launch(executable_path=LIVE, headless=True, quiet=True)
    try:
        page = browser.new_page()
        page.goto(site_a)
        assert isolated_evaluate(page, "() => document.title") == "A"   # the world, and its id, exist
        page.goto(site_b)
        seen = isolated_evaluate(page, "() => [document.title, location.pathname, typeof window.bar]")
        assert seen == ["B", "/b", "undefined"]                  # the main document, not a frame's world
        world = world_for(page)
        node = world.node_at(30, 20)
        assert world.call_on_node(node, "function () { return [this.ownerDocument.title, typeof window.bar] }") == ["B", "undefined"]
        assert wait_for_challenge(page, timeout=800) is False    # site B's own marker is still there
        assert [f.evaluate("() => window.hits") for f in page.frames[1:]] == [0, 0, 0]
    finally:
        browser.close()
        for s in servers:
            s.shutdown()
