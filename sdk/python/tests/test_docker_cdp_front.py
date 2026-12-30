"""docker/cdp_front.py: clients in other containers reach the CDP endpoint by name, and Chrome's own check of the
Host header still decides about every name a public web page could have. Loaded from the repository's docker/
directory; skipped when the tree does not have it."""
import importlib.util
import os
import socket
import threading

import pytest

PATH = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "docker",
                                     "cdp_front.py"))
pytestmark = pytest.mark.skipif(not os.path.exists(PATH), reason="no docker/cdp_front.py in this tree")


@pytest.fixture(scope="module")
def front():
    spec = importlib.util.spec_from_file_location("cdp_front", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("host", ["clearcote", "clearcote:9222", "my_project-browser-1:9222", "CLEARCOTE:9222",
                                  "host.docker.internal:9222"])
def test_private_names_are_answered(front, host):
    assert front.is_private_name(host)


@pytest.mark.parametrize("host", ["evil.example:9222", "evil.example", "127.0.0.1.evil.example:9222", "internal.evil.example",
                                  "evil.example.", "clearcote.", "a b", "", ":9222", "clearcote:9222:1", "x@evil.example",
                                  "clearcote/evil.example", "127.0.0.1:9222", "localhost:9222", "[::1]:9222"])
def test_everything_else_is_left_to_chrome(front, host):
    assert not front.is_private_name(host)


def test_listed_names_are_answered_exactly(front):
    allowed = front.parse_allowed(" browser.ns.svc.cluster.local , B.example ")
    assert front.is_private_name("browser.ns.svc.cluster.local:9222", allowed)
    assert front.is_private_name("b.example", allowed)
    assert not front.is_private_name("x.b.example", allowed)
    assert front.parse_allowed(None) == frozenset()


class FakeChrome:
    """Answers like Chrome's DevTools server: 500 for a name, else the Host inside the WebSocket address; an
    Upgrade is answered and then echoes."""

    def __init__(self):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.heads = []
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            conn, _ = self.sock.accept()
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        buf = b""
        while True:
            while b"\r\n\r\n" not in buf:
                data = conn.recv(4096)
                if not data:
                    return conn.close()
                buf += data
            head, buf = buf.split(b"\r\n\r\n", 1)
            self.heads.append(head)
            host = [x for x in head.split(b"\r\n") if x.lower().startswith(b"host:")][0][5:].strip()
            if b"upgrade:" in head.lower():
                conn.sendall(b"HTTP/1.1 101 Switching\r\nUpgrade: websocket\r\n\r\n" + buf)
                while True:
                    data = conn.recv(65536)
                    if not data:
                        return conn.close()
                    conn.sendall(data)
            ok = host.split(b":")[0] in (b"127.0.0.1", b"localhost")
            body = b'{"webSocketDebuggerUrl": "ws://%s/devtools/browser/1"}' % host if ok else b"Host header is wrong"
            conn.sendall(b"HTTP/1.1 %s\r\nContent-Length:%d\r\n\r\n%s" % (b"200 OK" if ok else b"500 No", len(body), body))


@pytest.fixture()
def pair(front):
    chrome = FakeChrome()
    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=front.serve, args=(listener, chrome.port), daemon=True).start()
    client = socket.create_connection(listener.getsockname(), timeout=5)
    yield chrome, client
    client.close()


def _ask(client, host, split=False):
    raw = b"GET /json/version HTTP/1.1\r\nHost: %s\r\nAccept: */*\r\n\r\n" % host
    for part in ([raw[:20], raw[20:]] if split else [raw]):
        client.sendall(part)
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += client.recv(4096)
    head, body = buf.split(b"\r\n\r\n", 1)
    size = int([x for x in head.split(b"\r\n") if x.lower().startswith(b"content-length")][0].split(b":")[1])
    while len(body) < size:
        body += client.recv(4096)
    assert len(body) == size
    return head.split(b"\r\n")[0], body


@pytest.mark.parametrize("split", [False, True])
def test_a_name_gets_an_address_with_that_name_on_a_reused_connection(pair, split):
    _, client = pair
    for _ in range(3):
        status, body = _ask(client, b"a-longer-name-than-the-address:19222", split)
        assert b"200" in status
        assert body == b'{"webSocketDebuggerUrl": "ws://a-longer-name-than-the-address:19222/devtools/browser/1"}'


def test_a_public_name_reaches_chrome_unchanged_and_is_refused(pair):
    chrome, client = pair
    status, body = _ask(client, b"evil.example:9222")
    assert b"500" in status and b"Host header" in body
    assert b"Host: evil.example:9222" in chrome.heads[0]


def test_an_address_is_passed_on_unchanged(pair):
    chrome, client = pair
    status, body = _ask(client, b"127.0.0.1:9222")
    assert b"200" in status and b"ws://127.0.0.1:9222/" in body
    assert chrome.heads[0].endswith(b"Accept: */*")


@pytest.mark.parametrize("host", [b"clearcote:9222", b"127.0.0.1:9222"])
def test_websocket_bytes_pass_untouched(pair, host):
    chrome, client = pair
    early = b"\x81\x00early"
    client.sendall(b"GET /devtools/browser/1 HTTP/1.1\r\nHost: " + host + b"\r\nUpgrade: websocket\r\n\r\n" + early)
    payload = os.urandom(3_000_000) + b"127.0.0.1:%d clearcote:9222" % chrome.port
    threading.Thread(target=client.sendall, args=(payload,), daemon=True).start()
    want = b"HTTP/1.1 101 Switching\r\nUpgrade: websocket\r\n\r\n" + early + payload
    got = bytearray()
    while len(got) < len(want):
        data = client.recv(262144)
        assert data
        got += data
    assert bytes(got) == want


def test_the_entrypoint_and_the_image_use_it():
    docker = os.path.dirname(PATH)
    with open(os.path.join(docker, "serve.py"), encoding="utf-8") as fh:
        assert "cdp_front.py" in fh.read()
    with open(os.path.join(docker, "Dockerfile"), encoding="utf-8") as fh:
        copy = [line for line in fh if line.startswith("COPY serve.py")][0]
    assert "cdp_front.py" in copy
