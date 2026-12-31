"""The local link the Clearcote browser extension hands a site's login over.

Nothing listens until a user connects the extension: ``connect_extension`` opens the link and returns a one-time code,
which the user types into the extension. Later runs of the server open the link by themselves, because the pairing is
kept (a key and the extension's origin, never a login) in ``~/.clearcote/mcp-extension.json``.

What protects it:
- it listens on 127.0.0.1 only, and answers only requests whose Host is that address (no DNS rebinding) and whose
  Origin is a browser extension (no web page can set that); after pairing, only the extension that paired;
- the code and the key are never sent. Each side proves it knows them with an HMAC over the other side's nonce, and the
  server proves itself FIRST, with its port in the proof: another program that took the port gets no cookie;
- a request is signed over a nonce that works once, for a minute.

It does not protect against a program running as the same user, which can read that user's browser profile anyway.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORTS = range(47610, 47640)     # the first free one; the extension looks at all of them (several servers can run)
CODE_SECONDS = 600
NONCE_SECONDS = 60
MAX_BODY = 8 * 1024 * 1024
MAX_PAIRINGS = 10
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
_CODE_CHARS = 12                                # ~59 bits, for ten minutes
_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}\Z")
_SITE = re.compile(r"(?=.{1,253}\Z)[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})+\Z")
_COUNTRY = re.compile(r"[a-z]{2}\Z")
# Accounts people also use to sign in to other sites (the extension's site.js has the same list): never to the cloud.
_SIGN_IN = {"apple.com", "icloud.com", "facebook.com", "github.com", "linkedin.com", "live.com", "microsoft.com",
            "microsoftonline.com", "office.com", "twitter.com", "x.com"}
_GOOGLE = re.compile(r"google\.(com|[a-z]{2}|com?\.[a-z]{2})\Z")
_SAME_SITE = {"no_restriction": "None", "lax": "Lax", "strict": "Strict"}


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def sign(key: bytes, *parts: str) -> str:
    return hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).hexdigest()


def code_key(code: str) -> bytes:
    """The code as key material: case, spaces and dashes do not matter."""
    return re.sub(r"[^A-Z0-9]", "", code.upper()).encode()


def new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_CHARS))
    return "-".join(raw[i:i + 4] for i in range(0, _CODE_CHARS, 4))


def on_site(host: str, site: str) -> bool:
    host = host.lstrip(".").lower()
    return host == site or host.endswith("." + site)


def opens_other_sites(site: str) -> bool:
    return site in _SIGN_IN or bool(_GOOGLE.match(site))


# ── pairings on disk ─────────────────────────────────────────────────────────
def pairings_path() -> str:
    return (os.environ.get("CLEARCOTE_MCP_EXTENSION_FILE")
            or os.path.join(os.path.expanduser("~"), ".clearcote", "mcp-extension.json"))


def load_pairings() -> list[dict]:
    try:
        with open(pairings_path(), encoding="utf-8") as fh:
            found = json.load(fh)["pairings"]
        return [p for p in found if isinstance(p.get("id"), str) and _ORIGIN.match(p.get("origin", ""))
                and re.fullmatch(r"[0-9a-f]{64}", p.get("key", ""))]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def save_pairings(pairings: list[dict]) -> None:
    path = pairings_path()
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".mcp-extension-")  # mkstemp: readable by this user only
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"pairings": pairings[-MAX_PAIRINGS:]}, fh)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── a login, as the extension sends it ───────────────────────────────────────
def parse_login(data) -> dict:
    """{site, cookies (Playwright's shape), storage: {origin: {key: value}}}. Raises Refused for anything that is not
    a login of exactly that one site."""
    if not isinstance(data, dict):
        raise Refused(400, "not a login")
    site = data.get("site")
    if not isinstance(site, str) or not _SITE.match(site) or site.rsplit(".", 1)[-1].isdigit():
        raise Refused(400, "not a site this can share")
    cookies = []
    for c in data.get("cookies") or []:
        if not isinstance(c, dict) or not all(isinstance(c.get(k), str) for k in ("name", "value", "domain", "path")):
            raise Refused(400, "a cookie is not complete")
        if not on_site(c["domain"], site):
            raise Refused(400, "a cookie belongs to another site")
        host = c["domain"].lstrip(".")
        cookie = {"name": c["name"], "value": c["value"], "path": c["path"],
                  "domain": host if c.get("hostOnly") else "." + host,  # Chrome: no leading dot = this host only
                  "secure": bool(c.get("secure")), "httpOnly": bool(c.get("httpOnly"))}
        if c.get("sameSite") in _SAME_SITE:
            cookie["sameSite"] = _SAME_SITE[c["sameSite"]]
        if isinstance(c.get("expirationDate"), (int, float)):
            cookie["expires"] = float(c["expirationDate"])
        cookies.append(cookie)
    storage = {}
    for entry in data.get("storage") or []:
        origin, items = (entry.get("origin"), entry.get("items")) if isinstance(entry, dict) else (None, None)
        m = re.fullmatch(r"https?://([^/:@?#]+)(:\d{1,5})?", origin or "") if isinstance(origin, str) else None
        if not m or not on_site(m.group(1), site) or not isinstance(items, dict) \
                or not all(isinstance(v, str) for v in items.values()):
            raise Refused(400, "site storage belongs to another site")
        if items:
            storage[origin] = items
    if not cookies and not storage:
        raise Refused(400, "there is no login to share: this site has no cookies or storage here")
    return {"site": site, "cookies": cookies, "storage": storage, "shared_at": int(time.time()),
            "cloud": data.get("cloud") is True}  # where its user agreed to send it


# ── the link ─────────────────────────────────────────────────────────────────
class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # HTTPServer sets SO_REUSEADDR, which on Windows lets a second process take a port that is in use.
    allow_reuse_address = False

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request, client_address):  # a client that hung up: nothing to say on stderr
        pass


class Link:
    """`info()` describes this server to a paired extension; `share(login)`, `remove(site)`, `window(visible)` and
    `place(cloud, country)` do the work. All are called on the link's own threads and may block."""

    def __init__(self, info, share, remove, window, place=None):
        self._info, self._share, self._remove, self._window, self._place = info, share, remove, window, place
        self._server: _Server | None = None
        self._mutex = threading.Lock()
        self._nonces: dict[str, tuple[float, str]] = {}   # server nonce -> (made at, what it is for)
        self._left = False   # the user removed this agent: no answers until it asks for a new code
        self._code: tuple[bytes, float] | None = None     # (key material, valid until)

    @property
    def port(self) -> int | None:
        return self._server.server_port if self._server else None

    def open(self) -> int:
        with self._mutex:
            if self._server is None:
                for port in PORTS:
                    try:
                        self._server = _Server(("127.0.0.1", port), self._handler())
                        break
                    except OSError:
                        continue
                else:
                    raise RuntimeError(f"no free port between {PORTS[0]} and {PORTS[-1]} for the extension")
                threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.2},
                                 name="clearcote-link", daemon=True).start()
            return self._server.server_port

    def close(self) -> None:
        with self._mutex:
            server, self._server = self._server, None
            self._code = None
            self._nonces.clear()
        if server:
            server.shutdown()
            server.server_close()

    def leave(self) -> None:
        """Stop answering at once, and give the port back once the answer that says so is out."""
        self._left = True

        def close():
            if self._left:  # unless a new code was asked for meanwhile
                self.close()
        timer = threading.Timer(0.5, close)
        timer.daemon = True
        timer.start()

    def start_pairing(self) -> str:
        self._left = False
        self.open()
        code = new_code()
        with self._mutex:
            self._code = (code_key(code), time.monotonic() + CODE_SECONDS)
        return code

    # ── nonces ───────────────────────────────────────────────────────────────
    def _new_nonce(self, purpose: str) -> str:
        now = time.monotonic()
        nonce = secrets.token_hex(16)
        with self._mutex:
            self._nonces = {n: v for n, v in self._nonces.items() if now - v[0] < NONCE_SECONDS}
            while len(self._nonces) >= 200:
                self._nonces.pop(next(iter(self._nonces)))
            self._nonces[nonce] = (now, purpose)
        return nonce

    def _use_nonce(self, nonce, purpose: str) -> None:
        with self._mutex:
            made = self._nonces.pop(nonce, None) if isinstance(nonce, str) else None
        if not made or made[1] != purpose or time.monotonic() - made[0] >= NONCE_SECONDS:
            raise Refused(401, "this request is too old: try again")

    # ── requests ─────────────────────────────────────────────────────────────
    def answer(self, path: str, origin: str, body: dict) -> dict:
        if path == "/v1/pair/start":
            return self._pair_start(origin, body)
        if path == "/v1/pair/finish":
            return self._pair_finish(origin, body)
        pairing = next((p for p in load_pairings() if hmac.compare_digest(p["id"].encode(), str(body.get("id")).encode())
                        and p["origin"] == origin), None)
        if pairing is None or self._left:
            raise Refused(401, "not connected")
        key = bytes.fromhex(pairing["key"])
        if path == "/v1/open":
            client = self._client_nonce(body)
            info = json.dumps(self._info())
            nonce = self._new_nonce("open " + pairing["id"])
            return {"nonce": nonce, "info": info, "proof": sign(key, "server", client, nonce, str(self.port), info)}
        payload = body.get("payload")
        if path not in ("/v1/share", "/v1/remove", "/v1/window", "/v1/place", "/v1/leave", "/v1/disconnect") or not isinstance(payload, str):
            raise Refused(404, "unknown request")
        proof = sign(key, "client", str(body.get("nonce")), path, payload)
        if not hmac.compare_digest(proof.encode(), str(body.get("proof")).encode()):
            raise Refused(401, "not connected")
        self._use_nonce(body.get("nonce"), "open " + pairing["id"])
        if path == "/v1/disconnect":
            save_pairings([p for p in load_pairings() if p["id"] != pairing["id"]])
            return {"ok": True}
        if path == "/v1/leave":  # this server only: the pairing stays, for the user's other agents
            for login in list(self._info()["logins"]):
                self._remove(login["site"])
            self.leave()
            return {"ok": True}
        try:
            data = json.loads(payload)
        except ValueError:
            raise Refused(400, "not JSON") from None
        if path == "/v1/share":
            return self._share(parse_login(data))
        if path == "/v1/window":
            if not isinstance(data, dict) or not isinstance(data.get("visible"), bool):
                raise Refused(400, "show or hide?")
            return self._window(data["visible"])
        if path == "/v1/place":
            country = data.get("country") if isinstance(data, dict) else None
            if not isinstance(data, dict) or not isinstance(data.get("cloud"), bool) \
                    or not (country is None or isinstance(country, str) and _COUNTRY.match(country)):
                raise Refused(400, "this computer or the cloud, and which country?")
            return self._place(data["cloud"], country)
        return self._remove(str(data.get("site")) if isinstance(data, dict) else "")

    @staticmethod
    def _client_nonce(body: dict) -> str:
        nonce = body.get("client")
        if not isinstance(nonce, str) or not _NONCE.match(nonce):
            raise Refused(400, "no nonce")
        return nonce

    def _live_code(self) -> bytes:
        with self._mutex:
            if self._code and time.monotonic() < self._code[1]:
                return self._code[0]
            self._code = None
        raise Refused(404, "no code is waiting")

    def _pair_start(self, origin: str, body: dict) -> dict:
        code, client = self._live_code(), self._client_nonce(body)
        nonce = self._new_nonce(f"pair {origin} {client}")
        return {"nonce": nonce, "proof": sign(code, "server", client, nonce, str(self.port))}

    def _pair_finish(self, origin: str, body: dict) -> dict:
        code, client, nonce = self._live_code(), self._client_nonce(body), str(body.get("nonce"))
        if not hmac.compare_digest(sign(code, "client", client, nonce).encode(), str(body.get("proof")).encode()):
            raise Refused(401, "the code is not right")
        self._use_nonce(nonce, f"pair {origin} {client}")
        with self._mutex:
            if not self._code or self._code[0] != code:
                raise Refused(404, "no code is waiting")
            self._code = None  # one extension per code
        pairing = {"id": secrets.token_hex(8), "key": sign(code, "key", client, nonce), "origin": origin}
        save_pairings(load_pairings() + [pairing])
        return {"id": pairing["id"]}

    def _handler(self):
        link = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 15
            server_version, sys_version = "clearcote", ""

            def do_POST(self):
                try:
                    status, out = 200, self._answer()
                except Refused as exc:
                    status, out = exc.status, {"error": str(exc)}
                except Exception as exc:  # noqa: BLE001 -- the extension shows it; never the login's own data
                    status, out = 500, {"error": f"{type(exc).__name__} in the Clearcote MCP server"}
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

            def _answer(self) -> dict:
                if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                    raise Refused(403, "wrong host")
                origin = self.headers.get("Origin") or ""
                if not _ORIGIN.match(origin):
                    raise Refused(403, "only the Clearcote extension can use this")
                length = self.headers.get("Content-Length") or ""
                if not length.isdigit():
                    raise Refused(411, "no length")
                if int(length) > MAX_BODY:
                    raise Refused(413, "this login is too big to share")
                try:
                    body = json.loads(self.rfile.read(int(length)))
                except ValueError:
                    raise Refused(400, "not JSON") from None
                if not isinstance(body, dict):
                    raise Refused(400, "not an object")
                return link.answer(self.path, origin, body)

            def log_message(self, *_a):
                pass

        return Handler
