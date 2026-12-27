"""``clearcote report <url>``: one visit to a page with this setup, written to one file for a support request.

A written description of a block ("the site doesn't work") leaves out what we need to reproduce it. This
command opens the page once, with the proxy and options given, and records what happened: the document's
status codes, the title over time, which check services loaded, the text and a picture of the page, what
the page saw of the browser, and everything ``clearcote info`` reports. The result is one JSON file.

It only looks. Nothing on the page is clicked or typed, and every read comes from outside the page's own
JavaScript world (the title, the serialized document, the frame list, and one script in an isolated world),
so the visit behaves like a script that navigates and waits.

Nothing secret is written: the proxy is recorded without its credentials, the licence key is masked by
``clearcote info``, addresses the browser visited are recorded without their query strings (also inside error
messages), and this user's home directory is written as ``~`` in every path. The text
and the picture are the page as a fresh profile sees it; the command says so, and asks to check the file
before sending it.

Mirrors ``sdk/node/src/report.ts`` (same file shape, same rules).
"""
from __future__ import annotations

import base64
import json
import re
import time

SCHEMA = 1

#: Check services, each named by the host or path its scripts load from. ``seen`` means the page loaded
#: something from there, not that it blocked: many sites load one of these on every page.
CHECKS = (
    ("google.com/recaptcha", r"(?:google\.com|recaptcha\.net|gstatic\.com)/recaptcha/"),
    ("challenges.cloudflare.com", r"challenges\.cloudflare\.com|/cdn-cgi/challenge-platform/"),
    ("hcaptcha.com", r"\bhcaptcha\.com"),
    ("captcha-delivery.com", r"captcha-delivery\.com"),
    ("px-cloud.net", r"px-cloud\.net|px-cdn\.net|perimeterx\.net"),
    ("arkoselabs.com", r"arkoselabs\.com|funcaptcha\.com"),
    ("awswaf.com", r"awswaf\.com"),
    ("geetest.com", r"\bgeetest\.com"),
    ("_Incapsula_Resource", r"_Incapsula_Resource"),
)
_CHECKS = tuple((name, re.compile(pat, re.I)) for name, pat in CHECKS)

#: A full-page check that stands in for the page (the marker ``wait_for_challenge`` waits on).
_FULL_PAGE = re.compile(r"<script[^>]+src=[\"'][^\"']*/cdn-cgi/challenge-platform/[^\"']*chl_page", re.I)

ENV_FN = ("() => ({userAgent: navigator.userAgent, languages: navigator.languages, "
          "timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, webdriver: navigator.webdriver, "
          "platform: navigator.platform, cores: navigator.hardwareConcurrency, memory: navigator.deviceMemory, "
          "screen: [screen.width, screen.height], window: [innerWidth, innerHeight], dpr: devicePixelRatio})")


#: The login part of an address, wherever the address stands in a text (an error message quotes the page's).
_CREDENTIALS = re.compile(r"([a-z][a-z0-9+.-]*://)[^/?#\s]*@", re.I)


#: An address's query string or fragment, wherever the address stands in a text.
_URL_TAIL = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s?#'\"]*)[?#][^\s'\"]*", re.I)


def _first_line(e, limit=300):
    """An exception's first line, without the login or the query string of any address it quotes."""
    line = _CREDENTIALS.sub(r"\1", (str(e).splitlines() or [type(e).__name__])[0])
    return _URL_TAIL.sub(r"\1", line)[:limit]


clean_error = _first_line


def strip_url(url):
    """An address without credentials, query string or fragment: what the report keeps of visited pages."""
    url = _CREDENTIALS.sub(r"\1", str(url or ""))
    return re.split(r"[?#]", url, maxsplit=1)[0][:300]


def safe_target(url):
    """The address the user asked for, kept with its query (they typed it) but never with credentials."""
    return _CREDENTIALS.sub(r"\1", str(url or ""))[:500]


def scrub_home(value, home=None):
    """``value`` with this user's home directory written as ``~`` in every string, so the file does not
    carry the account name inside paths (cache, licence file, browser binary)."""
    import os
    home = os.path.expanduser("~") if home is None else home
    if not home or len(home) < 4:
        return value
    forms = {home, home.replace("\\", "/"), home.replace("/", "\\")}
    rx = re.compile("|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)), re.I if "\\" in home else 0)

    def walk(v):
        if isinstance(v, str):
            return rx.sub("~", v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v

    return walk(value)


def checks_in(texts):
    """Names from CHECKS whose pattern occurs in any of ``texts`` (addresses or markup), in CHECKS order."""
    blob = "\n".join(t for t in texts if t)
    return [name for name, rx in _CHECKS if rx.search(blob)]


def full_page_check(html):
    return bool(html and _FULL_PAGE.search(html))


def add_sample(timeline, t, title, url, full_page, seen):
    """Append a sample only when something changed, so a quiet page is one line and a loop is many."""
    entry = {"title": (title or "")[:120], "url": strip_url(url), "fullPageCheck": bool(full_page), "checksSeen": list(seen)}
    if timeline and {k: v for k, v in timeline[-1].items() if k != "t"} == entry:
        return False
    timeline.append({"t": round(t, 1), **entry})
    return True


def visit(page, url, wait_sec=20.0, screenshot=True, sleep=None, now=None):
    """Load ``url`` in ``page`` and watch it for ``wait_sec`` seconds. Returns the report's ``visit`` part.

    ``page`` is a sync Playwright page. ``sleep``/``now`` are injectable for tests.
    """
    now = now or time.time
    sleep = sleep or (lambda s: page.wait_for_timeout(int(s * 1000)))
    started = now()
    documents, seen_urls = [], []

    def on_response(resp):
        try:
            u = resp.url
            req = resp.request
            if req.is_navigation_request() and req.frame == page.main_frame and len(documents) < 20:
                documents.append({"status": resp.status, "url": strip_url(u)})
            if len(seen_urls) < 400 and any(rx.search(u) for _n, rx in _CHECKS):
                seen_urls.append(u)
        except Exception:  # noqa: BLE001 - a response of a page that is going away
            pass

    page.on("response", on_response)
    out = {"ok": True}
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:  # noqa: BLE001
        out["ok"] = False
        out["error"] = _first_line(e)

    timeline, html, ever = [], "", set()
    while True:
        title, cur = "", url
        try:
            title, cur, html = page.title(), page.url, page.content()
        except Exception:  # noqa: BLE001 - mid-navigation: the next sample has it
            pass
        frames = []
        try:
            frames = [f.url for f in page.frames]
        except Exception:  # noqa: BLE001
            pass
        ever.update(checks_in([*seen_urls, *frames, html]))   # cumulative: a check that came and went stays listed
        seen = [name for name, _rx in _CHECKS if name in ever]
        add_sample(timeline, now() - started, title, cur, full_page_check(html), seen)
        if now() - started >= wait_sec:
            break
        sleep(1.0)

    last = timeline[-1]
    out.update({
        "seconds": round(now() - started, 1),
        "documents": documents,
        "finalUrl": last["url"],
        "title": last["title"],
        "fullPageCheckAtEnd": last["fullPageCheck"],
        "checksSeen": last["checksSeen"],
        "timeline": timeline,
        "htmlBytes": len(html.encode("utf-8", "replace")),
    })
    try:
        out["text"] = re.sub(r"\s+", " ", page.locator("body").inner_text(timeout=3000)).strip()[:600]
    except Exception:  # noqa: BLE001
        out["text"] = ""
    try:
        from ._challenge import isolated_evaluate
        out["browser"] = isolated_evaluate(page, ENV_FN)
    except Exception as e:  # noqa: BLE001
        out["browser"] = {"error": _first_line(e, 200)}
    shot = None
    if screenshot:
        try:
            shot = {"type": "image/jpeg", "base64": base64.b64encode(
                page.screenshot(type="jpeg", quality=50, timeout=10000)).decode("ascii")}
        except Exception:  # noqa: BLE001
            shot = None
    return out, shot


def build_report(url, options, info, visit_part, shot, note=None, created_at=None):
    report = {
        "schema": SCHEMA,
        "createdAt": created_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "url": safe_target(url),
        "options": options,
        "visit": visit_part,
        "info": info,
    }
    if note:
        report["note"] = str(note)[:2000]
    if shot:
        report["screenshot"] = shot
    return report


def run_report(url, launch_fn, info_fn, headless=True, proxy=None, proxy_label=None, fingerprint=None,
               platform=None, wait_sec=20.0, screenshot=True, note=None):
    """Launch once with the given options, visit ``url``, and return the whole report (a dict)."""
    options = {"headless": bool(headless), "proxy": proxy_label, "fingerprint": fingerprint, "platform": platform,
               "waitSeconds": wait_sec}
    kw = {"headless": headless, "quiet": True, "cloud": False}
    if proxy:
        kw["proxy"] = proxy
    if fingerprint:
        kw["fingerprint"] = fingerprint
    if platform:
        kw["platform"] = platform
    shot = None
    try:
        browser = launch_fn(**kw)
    except Exception as e:  # noqa: BLE001
        part = {"ok": False, "error": "the browser did not start: " + _first_line(e)}
    else:
        try:
            part, shot = visit(browser.new_page(), url, wait_sec=wait_sec, screenshot=screenshot)
        except Exception as e:  # noqa: BLE001
            part = {"ok": False, "error": _first_line(e)}
        finally:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
    try:
        info = info_fn()
    except Exception as e:  # noqa: BLE001
        info = {"error": _first_line(e)}
    return build_report(url, options, scrub_home(info), scrub_home(part), shot, note=note)


def report_lines(report, path):
    """What the command prints after writing the file."""
    v = report["visit"]
    lines = [f"Page            {report['url']}"]
    if v.get("error"):
        lines.append(f"Visit           FAILED: {v['error']}")
    if v.get("documents"):
        lines.append("Document        " + " -> ".join(str(d["status"]) for d in v["documents"]))
    if "title" in v:
        lines.append(f"Title at end    {v['title'] or '(none)'}")
        lines.append(f"Watched         {v['seconds']:.1f} s, the page changed {len(v['timeline']) - 1} time(s) after loading")
        lines.append("Full-page check " + ("still showing at the end" if v["fullPageCheckAtEnd"] else "not showing at the end"))
        lines.append("Checks seen     " + (", ".join(v["checksSeen"]) or "none"))
    lines.append("Picture         " + ("included" if report.get("screenshot") else "not included"))
    lines.append(f"Written to      {path}")
    lines.append("")
    lines.append("The file holds the page's text and a picture of it as this browser saw it. Proxy credentials and")
    lines.append("the licence key are not in it. Look it over, then attach it to your support request.")
    return lines


def write_report(report, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return path
